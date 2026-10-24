# -*- coding: utf-8 -*-
"""小分块 + 工作窃取的多连接 HTTP 下载器（yt-dlp 原生下载器替换件）。

为什么需要它（本机实测，2026-11）：
    B 站 CDN 对**长命连接会降速**——新建连接前 30 秒能跑满约 220 Mbit/s，
    之后掉到 100~160 并继续下滑。所以"一条连接拉完整个文件"必然越下越慢。
    把文件切成小块、用 N 条短命连接轮流取，每条连接只活几秒，始终停在
    "刚建立"的快区：实测全程维持 222 Mbit/s 不衰减。

为什么有"分块台账"（2026-11 事故的教训，别改回去）：
    旧实现开局 `f.truncate(total)` 把 `.part` 预撑成满长度，并拿
    "长度 == 总长"当"已下完"。于是任何一次中断（驱动超时杀进程、某块最终
    失败）都会留下一个**满长度、未写区域全是洞**的 `.part`；下一轮据此
    **一块不取**就 rename 出成品，`real_download` 还返回 True。实测交付过：

        [fast] 多连接下载 8 路 x 64 MB | 68.2 MB / 0.0s = 95309830.4 Mbit/s
        成品能播，但 ffmpeg 报 445 行 Invalid NAL unit size

    ⇒ 现在**长度只用来补齐文件，绝不用来判定完成**：只有台账里记着
    "数据已 fsync 落盘"的块才算下过。台账缺失 / 不属于本文件（URL、总长、
    块大小任一不符）/ **文件比台账描述的小** ⇒ 全部重下；
    校验没过 ⇒ 清理半成品再回退，绝不交付。

落盘与清场的纪律（2026-11-16 独立审核后补，别简化掉）：
    1. **数据 fsync 成功才算取到块**：`fsync` 抛错一律当失败重试，
       不能"写进页缓存就当落盘"（否则断电后台账会替不存在的数据作证）。
    2. **台账先写盘、再更新内存态**，且台账 fsync 失败必须抛出。
    3. **交给原生 HttpFD 之前，目标路径上必须什么都不剩**：原生不只在启动时按 `.part`
       长度续传（http.py:59-64），**它自己重试时也会**（http.py:237-246 重设
       `resume_len = getsize(tmpfilename)`，:79-86 切 `open_mode='ab'` 并发
       `Range: bytes=<残骸长度>-`）。带洞残骸被追加尾部 ⇒ 大小对、哈希错、无异常。
       所有残骸（`.part` 或 `--no-part` 的成品名）一律挪到唯一的 `.stale-<ts>`；
       `continuedl=False` 只是第一道防线。
    4. **`finished` 钩子必须在 rename 之后发**——与原生 HttpFD 同序
       （http.py:343 再 :349），否则回调里目标文件还不存在。
    5. **`-` / 非字符串 filename 一律交回原生**：自己处理会把 `-` 落成名为 `-`
       的文件（第二轮审核实测：12.5 MB 写进名为 `-` 的文件、stdout 0 字节）。
    6. **`nopart=True` 时 `temp_name()` 返回原名**：那个文件就是**成品本体**，
       回退时同样挪到唯一的 `.stale-<ts>`（不删、也不许就地覆盖）。
    7. **删掉残骸之后必须重建**：只删不建会让随后的 `getsize` 抛 FileNotFoundError
       直传给 yt-dlp（N1，是修复过程中自己引入的回归）；文件准备整段都在 try 里，
       被外部占用时转成干净回退（N6）。
    8. **"不删不挪"是错的**：回退时把残骸留在原地，会被 yt-dlp 自己的重试续传进去
       （S1）——所以**任何**残骸都得离开那条路径，见第 3 条。

接入方式（不改 yt-dlp 一行代码）：
    yt_dlp/downloader/__init__.py 的 _get_suitable_downloader 末尾是
        return PROTOCOL_MAP.get(protocol, default)      # default = HttpFD
    而 PROTOCOL_MAP 里没有 'http'/'https' 键。因此在构造 YoutubeDL **之前**
    写入这两个键即可生效：

        import yt_dlp.downloader as _dl
        from parallel_http_fd import ParallelHttpFD
        _dl.PROTOCOL_MAP['http'] = ParallelHttpFD
        _dl.PROTOCOL_MAP['https'] = ParallelHttpFD

    对端不支持 Range、或文件太小、或分块失败时，自动回退到原生 HttpFD，
    绝不比原来更差——但**回退前先清场并禁止原生续传**（见 `_fallback`）。
"""
import hashlib
import json
import os
import queue
import re
import threading
import time
import urllib.request

from yt_dlp.downloader.common import FileDownloader
from yt_dlp.downloader.http import HttpFD

#: 单块大小**上限**（默认 64 MB）。选它的唯一标准不是"越大越快"——实测
#: 16/64/256 MB 三者速率差异 <1%——而是"**必须保证一条连接在几秒内跑完**"，
#: 否则会撞进 B 站约 30 秒的长连接降速区。64 MB 的适用下限约 18 Mbit/s
#: （64MB / 18Mbps ≈ 28s，已接近 30s 降速线）；更慢的线路上请改用
#: DSH_PARALLEL_BLOCK_MB=16（16 MB 在 20 Mbit/s 下仅需 6.4 秒）。
#: 块大小**按文件自适应**：block = clamp(ceil(total/连接数), 1 MB, 上限)。
DEFAULT_BLOCK = 64 * 1024 * 1024
DEFAULT_CONNECTIONS = 8
#: 低于此体积不值得起多线程，直接交给原生下载器。
MIN_PARALLEL_BYTES = 8 * 1024 * 1024
#: 单块下限：再小就只剩建连开销了。
MIN_BLOCK = 1024 * 1024
#: 少于这么多块就不值得并发（块比文件还大＝只有探测与建连开销，
#: 实测 21.7 MB 文件上比原生慢 0.7 s）。
MIN_BLOCKS = 2
#: Range 探测重试次数：对端偶发不认 Range 是真实的，一次就放弃会白丢并发。
PROBE_ATTEMPTS = 3
#: 墙钟短于这个秒数就**不报速率**——`68.2 MB / 0.0s = 95309830.4 Mbit/s`
#: 这种荒谬值只会掩盖异常，不该出现在日志里。
RATE_MIN_SECONDS = 0.2

_RANGE_RE = re.compile(r'bytes\s+(\d+)-(\d+)/(\d+|\*)')


class _ChunkLedger:
    """分块完成台账，落在 `<下载文件>.chunks`。

    格式：第一行是表头 JSON（URL 指纹 + 总长 + 块大小），其后每行一个
    **数据已 fsync 落盘**的块号。表头不符 ⇒ 整个台账作废，全部重下。

    写入顺序不能反：先 fsync 数据、再登记块号；登记时也先写盘、再更新内存态。
    这样台账里的每一块都真的在盘上，断点续传才是可信的。

    信任边界（已知且已写进文档）：台账只有块号、**没有校验和**。
    若第三方在保留台账的情况下等长改写文件内容，本下载器察觉不到
    （yt-dlp 的提取器通常不给 md5）；那种情况请用 ffmpeg 数解码错误行复核。
    """

    def __init__(self, path, url, total, block):
        self.path = path
        self.header = {
            'url': hashlib.sha1(url.encode('utf-8', 'replace')).hexdigest()[:16],
            'total': total,
            'block': block,
        }
        self.done = set()
        self.valid = False
        self._fh = None
        # 多个 worker 线程会并发 mark()：write→flush→fsync 不是事务，
        # GIL 也不覆盖整段 I/O，所以自己加锁（独立审核点：并发安全原本无法证实）。
        self._lock = threading.Lock()

    def load(self):
        """只有表头匹配才认账；任何不确定（缺失、坏行、不匹配）都当没下过。"""
        self.done = set()
        self.valid = False
        if not os.path.exists(self.path):
            return False
        try:
            with open(self.path, 'r', encoding='utf-8', errors='replace') as fh:
                head = json.loads(fh.readline() or '{}')
                if head != self.header:
                    return False
                self.done = {int(tok) for tok in fh.read().split()}
        except (OSError, ValueError):
            return False
        self.valid = True
        return True

    def open(self, append):
        """建立台账。写不成（权限/磁盘满）必须抛出——调用方据此清场回退。"""
        self._fh = open(self.path, 'a' if append else 'w', encoding='utf-8')
        if not append:
            self.done = set()
            self._fh.write(json.dumps(self.header, sort_keys=True) + '\n')
            self._sync()

    def mark(self, index):
        """块数据 fsync 落盘之后才调用——顺序不能反。

        先写盘再更新内存态：反过来会出现"内存有账、磁盘没账"，一旦进程被杀，
        本轮结束时的集合校验就和台账文件不是一回事了。
        """
        with self._lock:
            self._fh.write('%d\n' % index)
            self._sync()
            self.done.add(index)

    def _sync(self):
        self._fh.flush()
        os.fsync(self._fh.fileno())     # 不吞异常：写不成台账＝不能声明完成

    def close(self):
        if self._fh is not None:
            try:
                self._fh.close()
            finally:
                self._fh = None

    def discard(self):
        self.close()
        try:
            os.remove(self.path)
        except OSError:
            pass


class ParallelHttpFD(FileDownloader):
    """把单个 HTTP(S) 资源切成小块并发取回。"""

    def _hdr(self, info_dict):
        # 和原生 HttpFD 一样关掉压缩：被压缩过的响应体，字节数与
        # Content-Range 就对不上了。
        h = {'Accept-Encoding': 'identity'}
        h.update(info_dict.get('http_headers') or {})
        if 'User-Agent' not in h:
            ua = self.params.get('user_agent')
            if ua:
                h['User-Agent'] = ua
        return h

    def _probe(self, url, headers):
        """返回总字节数；对端不支持 Range 或反复失败时返回 None（调用方回退原生）。

        `Range: bytes=0-0` 只要一个字节，代价约一次 RTT。对端忽略 Range（HTTP 200）
        时**不重试**——那不是抖动，是它就不支持分块。
        """
        last = '未知'
        for attempt in range(PROBE_ATTEMPTS):
            try:
                req = urllib.request.Request(url, headers={**headers, 'Range': 'bytes=0-0'})
                with urllib.request.urlopen(req, timeout=30) as r:
                    cr = r.headers.get('Content-Range') or ''
                    if r.status == 206 and '/' in cr:
                        total = int(cr.rsplit('/', 1)[-1])
                        if total > 0:
                            return total
                        last = 'Content-Range 总长为 0'
                    elif r.status == 200:
                        self.to_screen('[parallel] 对端忽略 Range（HTTP 200，Content-Length=%s），'
                                       '本文件改用原生下载器' % (r.headers.get('Content-Length') or '?'))
                        return None
                    else:
                        last = 'HTTP %s / Content-Range=%r' % (r.status, cr)
            except Exception as exc:
                last = '%s: %s' % (type(exc).__name__, exc)
            time.sleep(0.4 * (attempt + 1))
        self.to_screen('[parallel] Range 探测未通过（%s），本文件改用原生下载器' % last)
        return None

    def _fetch(self, url, headers, lo, hi, path, counter, lock, retries=4):
        """取 [lo, hi] 并写进 path 的对应偏移。

        四处必须守住（都踩过坑）：
          1. **每条线程用自己的文件句柄**——共用句柄时 seek+write 非原子，
             别的线程会把它 seek 好的位置用掉，数据写错位并把文件撑大。
          2. **必须校验 Content-Range**——对端若忽略 Range 返回整个文件，
             整份会被写到该偏移处，同样把文件撑大；缺头、起点或终点不符一律失败。
          3. **数据必须 fsync 成功才算取到**——fsync 抛错当失败重试，
             否则台账会替没落盘的数据作证（审核实测：fsync 一直被吞仍返回 True）。
          4. **失败块要把已计入的字节扣回去**，否则速率与计数就是假的。
        """
        want = hi - lo + 1
        last = '未知'
        for attempt in range(retries):
            done = 0
            synced = False
            try:
                req = urllib.request.Request(
                    url, headers={**headers, 'Range': 'bytes=%d-%d' % (lo, hi)})
                with urllib.request.urlopen(req, timeout=40) as r:
                    cr = r.headers.get('Content-Range') or ''
                    m = _RANGE_RE.match(cr)
                    if not m or int(m.group(1)) != lo or int(m.group(2)) != hi:
                        raise ValueError('Range 未被尊重: 求 %d-%d 得 %r' % (lo, hi, cr))
                    fh = open(path, 'r+b')
                    try:
                        fh.seek(lo)
                        while done < want:
                            b = r.read(262144)
                            if not b:
                                break
                            if done + len(b) > want:
                                b = b[:want - done]
                            fh.write(b)
                            done += len(b)
                            with lock:
                                counter[0] += len(b)
                        if done == want:
                            fh.flush()
                            os.fsync(fh.fileno())
                            synced = True
                    finally:
                        fh.close()
            except Exception as exc:
                last = '%s: %s' % (type(exc).__name__, exc)
            if synced:
                return
            if done == want:
                last = '数据未落盘（fsync 失败）'
            elif done:
                last = last if 'Range 未被尊重' in last else '只取到 %d/%d 字节' % (done, want)
            with lock:
                counter[0] -= done      # 这块要重来，别把它算进"本次取回"
            time.sleep(1.0 * (attempt + 1))
        raise IOError('分块失败 bytes=%d-%d（%s）' % (lo, hi, last))

    def real_download(self, filename, info_dict):
        if not isinstance(filename, str) or filename == '-':
            # stdout（'-'）/ 文件对象：我们没有安全的落盘语义，交回原生，
            # 它会把 '-' 流式写进 sys.stdout。**别让 '-' 落成名为 '-' 的文件。**
            return self._fallback(filename, info_dict)

        url = info_dict['url']
        headers = self._hdr(info_dict)
        conn = max(1, int(self.params.get('parallel_connections')
                           or getattr(self, 'DEFAULT_CONN', None) or DEFAULT_CONNECTIONS))
        max_block = max(MIN_BLOCK, int(self.params.get('parallel_block')
                                       or getattr(self, 'DEFAULT_BLOCK', None) or DEFAULT_BLOCK))

        total = self._probe(url, headers)
        if total is None or total < MIN_PARALLEL_BYTES:
            return self._fallback(filename, info_dict)

        # 块大小随文件自适应：块比文件还大时整份只有一个块，8 条线程里 7 条空转，
        # 只剩下探测与建连开销（实测 21.7 MB 上比原生慢 0.7 s）。
        block = max(MIN_BLOCK, min(max_block, -(-total // conn)))
        if -(-total // block) < MIN_BLOCKS:
            return self._fallback(filename, info_dict)

        tgt = self.temp_name(filename)          # 与原生 HttpFD 同样的 .part 约定
        blocks = [(lo, min(lo + block - 1, total - 1)) for lo in range(0, total, block)]
        ledger = _ChunkLedger(tgt + '.chunks', url, total, block)
        reuse = ledger.load()

        # 文件本体只负责"有足够长度"；完成与否由台账说话。
        # **整段包在 try 里**：删除/创建/补齐都可能被外部占用拒绝（Windows 共享模式
        # 下删开会失败），不能把 PermissionError/FileNotFoundError 直传给 yt-dlp（N6）。
        try:
            existed = os.path.exists(tgt)
            size_before = os.path.getsize(tgt) if existed else 0
            if existed and size_before > total:
                # 残骸比远端还长 ⇒ 它不是本 URL 的东西。**删掉就必须重建**：
                # 只删不建会让下面的 getsize 抛 FileNotFoundError（N1，自己引入的回归）。
                os.remove(tgt)
                existed, size_before = False, 0
                reuse = False
            if not existed:
                reuse = False
                with open(tgt, 'wb'):
                    pass
            elif size_before < total:
                # 文件比台账描述的小 ⇒ 这不是台账描述的那一份（被截短/换过）。
                # 只补齐长度会让台账为它没写过的块作证 ⇒ 台账必须作废，整份重下。
                reuse = False
            if os.path.getsize(tgt) < total:
                with open(tgt, 'r+b') as f:
                    f.truncate(total)           # **只补齐长度，不当作完成证据**
        except OSError as exc:
            ledger.discard()
            self.to_screen('[parallel] 目标文件不可用（%s），回退原生下载器' % exc)
            return self._fallback(filename, info_dict)

        try:
            ledger.open(append=reuse)
        except OSError as exc:
            ledger.discard()
            try:
                os.remove(tgt)
            except OSError:
                pass
            self.to_screen('[parallel] 分块台账无法建立（%s），已清理半成品，回退原生下载器' % exc)
            return self._fallback(filename, info_dict)

        done0 = set(ledger.done)
        reused_bytes = sum(hi - lo + 1 for i, (lo, hi) in enumerate(blocks) if i in done0)
        jobs = queue.Queue()
        for index, (lo, hi) in enumerate(blocks):
            if index not in done0:
                jobs.put((index, lo, hi))

        counter = [0]
        lock = threading.Lock()
        errors = []
        t0 = time.time()

        def worker():
            while True:
                try:
                    index, lo, hi = jobs.get_nowait()
                except queue.Empty:
                    return
                try:
                    self._fetch(url, headers, lo, hi, tgt, counter, lock)
                    ledger.mark(index)          # 数据已 fsync，才敢记账
                except Exception as exc:
                    errors.append(exc)
                    return

        nthreads = max(1, min(conn, jobs.qsize())) if jobs.qsize() else 0
        threads = [threading.Thread(target=worker, daemon=True) for _ in range(nthreads)]
        for t in threads:
            t.start()
        while any(t.is_alive() for t in threads):
            time.sleep(0.5)
            with lock:
                moved = counter[0]
            self._hook_progress({
                'status': 'downloading',
                'downloaded_bytes': reused_bytes + moved,
                'total_bytes': total,
                'tmpfilename': tgt,
                'filename': filename,
                'eta': None,
                'speed': moved / max(time.time() - t0, 1e-6),
            }, info_dict)
        for t in threads:
            t.join()                            # 先全部收工，再动文件

        missing = [i for i in range(len(blocks)) if i not in ledger.done]
        try:
            size_ok = os.path.getsize(tgt) == total
        except OSError:
            size_ok = False                     # 半成品被别的东西删了（同名并发等）
        if errors or missing or not size_ok:
            ledger.discard()
            try:
                os.remove(tgt)
            except OSError:
                pass
            self.to_screen('[parallel] 分块校验未通过（%s / 缺块 %r），已清理半成品，回退原生下载器'
                           % (errors[0] if errors else '台账不全', missing[:8]))
            return self._fallback(filename, info_dict)

        # 自我交代：一键之后必须能判断"这次是正常还是踩了坑"。
        dt = max(time.time() - t0, 1e-6)
        with lock:
            moved = counter[0]
        name = os.path.basename(filename)
        block_mb = -(-block // (1024 * 1024))
        if moved == 0:
            self.to_screen('[fast] 多连接下载跳过：台账命中，文件已完整（%d 块 / %.1f MB）  |  文件 %s'
                           % (len(blocks), total / 1e6, name))
        elif dt < RATE_MIN_SECONDS:
            self.to_screen('[fast] 多连接下载  %d 路 x %d MB  |  %.1f MB / %.1fs'
                           '（<%ss，不报速率）  |  文件 %s'
                           % (nthreads, block_mb, moved / 1e6, dt, RATE_MIN_SECONDS, name))
        else:
            # 这一行的数字形状与旧版一致（考核统计脚本按它做正则），
            # 但语义更正：MB 是**本次从网络取回的字节**（十进制），不是文件总长；
            # 速率 = 取回字节 / 墙钟，所以不会再出现"0.0 秒下 68 MB"。
            self.to_screen('[fast] 多连接下载  %d 路 x %d MB  |  %.1f MB / %.1fs = %.1f Mbit/s'
                           '  |  文件 %s'
                           % (nthreads, block_mb, moved / 1e6, dt, moved * 8 / dt / 1e6, name))
        if reused_bytes:
            self.to_screen('[fast] 分块续传：复用已完成 %.1f MB（%d/%d 块），本次取回 %.1f MB'
                           % (reused_bytes / 1e6, len(done0), len(blocks), moved / 1e6))

        # 与原生 HttpFD 同序：**先 rename 再发 finished**（http.py:343 -> :349），
        # 否则钩子里拿到的目标文件还不存在。
        self.try_rename(tgt, filename)
        ledger.discard()
        self._hook_progress({
            'status': 'finished',
            'downloaded_bytes': total,
            'total_bytes': total,
            'filename': filename,
        }, info_dict)
        return True

    def _fallback(self, filename, info_dict):
        """退回原生下载器——但**先让目标路径上什么都不剩**，再退回。

        **为什么必须挪走残骸（S1，2026-11-16 第四轮审核逼出来的）：**
        原生 HttpFD 不只是"启动时按 `.part` 长度续传"。它**自己重试时也会**：
        `http.py:237-246` 的 `retry()` 在 `TransportError`（例如抖动 CDN 的一次超时）
        之后把 `ctx.resume_len` 重新设成 `os.path.getsize(ctx.tmpfilename)`，
        `:79-86` 随即 `ctx.open_mode = 'ab'` 并发 `Range: bytes=<残骸长度>-`。
        若那个路径上留着"带洞的分块残骸"，尾部就会被追加到未验证的字节后面——
        **大小正确、哈希错误、没有任何异常**。这正是 2026-11 事故的那一类静默坏交付。

        所以本方法的规矩是：**目标路径（`.part`，或 `--no-part` 时的成品名）
        上有文件就挪到唯一的 `.stale-<ts>`**，`.chunks` 台账直接删。
        同时给原生实例置 `continuedl=False`——那只是第一道防线（挡住首个连接），
        真正靠得住的是"路径上没有文件"。
        挪走而不是删除：字节还在（可能是用户能用的连续半成品），但不再有机会被续传。
        任一步失败 ⇒ **不让原生接手，直接失败**（宁可不下载，也不交付坏文件）。
        """
        try:
            part = self.temp_name(filename)
        except Exception:
            part = None                          # 非路径类 filename，交给原生自理
        if part:
            try:
                if os.path.exists(part + '.chunks'):
                    os.remove(part + '.chunks')
                if os.path.exists(part):
                    # **无论它是成品名（--no-part）还是普通 `.part`，都必须离开这个路径。**
                    # 原因不是"原生会按长度续传"这么简单，而是**原生自己的重试**也会：
                    # `http.py:237-246 retry()` 在 TransportError 后把
                    # `resume_len` 重置为 `getsize(tmpfilename)`，`:79-86` 随即切
                    # `open_mode='ab'` 并发 `Range: bytes=<残骸长度>-` —— 于是尾部被追加到
                    # 我们没验证过的字节后面：大小对、哈希错、无任何异常（S1，原事故类）。
                    # `continuedl=False` 只能挡住**第一次**连接，挡不住这条重试。
                    # 挪走（而不是删）保住字节，同时让那条路径上没有任何文件。
                    self._set_aside(part)
            except OSError as exc:
                self.to_screen('[parallel] 清理半成品失败（%s）——不让原生接手，直接失败' % exc)
                return False
        self.to_screen('[parallel] 回退原生 HttpFD: %s' % str(info_dict.get('url', ''))[:80])
        params = dict(self.params)
        params['continuedl'] = False             # 只挡第一个连接；靠得住的是路径上没有文件
        native = HttpFD(self.ydl, params)
        # 原生实例是新建的：外部 hook 挂在被替换的那个实例上
        # （YoutubeDL.py:3311-3312），不搬过来就丢了进度回调。
        native._progress_hooks = list(self._progress_hooks)
        return native.real_download(filename, info_dict)

    def _set_aside(self, path):
        """把文件挪到**唯一**的 `<path>.stale-<ts>`：隔离而不是销毁。

        时间戳只有秒级精度，同一秒内挪两次会让 `os.replace` 覆盖掉前一份（N7），
        所以这里递增序号直到名字不存在为止。
        """
        base = '%s.stale-%d' % (path, int(time.time()))
        stale, n = base, 0
        while os.path.exists(stale):
            n += 1
            stale = '%s-%d' % (base, n)
        os.replace(path, stale)
        self.to_screen('[parallel] 半成品不能安全续传，已移到 %s（原件未销毁）'
                       % os.path.basename(stale))
        self._report_stale_pileup(path)

    def _report_stale_pileup(self, path):
        """`.stale-*` 累积时提示份数与占用——**只提示，绝不自动删**。

        审核（S4）：反复回退会线性涨盘，而用户看不出"又多了一份"。
        这里只报了数字，因为那些字节可能正是用户还想改名回去续传的半成品；
        本下载器不替用户做销毁决定。
        """
        d = os.path.dirname(path) or '.'
        name = os.path.basename(path)
        try:
            files = [f for f in os.listdir(d) if f.startswith(name + '.stale-')]
            total = sum(os.path.getsize(os.path.join(d, f)) for f in files)
        except OSError:
            return
        if len(files) > 1:
            self.to_screen('[parallel] 提示：%s 已有 %d 份 .stale-*（共 %.1f MB）——'
                           '确认没用请自行删除，本下载器不会替你删'
                           % (name, len(files), total / 1e6))


def install(connections=None, block=None, verbose=True):
    """把本下载器写进 yt-dlp 协议表（须在构造 YoutubeDL 之前调用）。

    默认开启——一键就该是快的。要关掉时用环境变量逃生门，不必改命令行：

        DSH_PARALLEL_HTTP=0        关闭，退回 yt-dlp 原生下载器
        DSH_PARALLEL_CONN=16       连接数（默认 8）
        DSH_PARALLEL_BLOCK_MB=16   单块大小上限 MB（默认 64；实际块大小还会按文件自适应）

    关闭时会**真的把协议表里的映射撤掉**（不是只返回 False）——同进程内
    先开后关也必须真的回到原生下载器。

    连接数/块大小的调参原则：**块要小、连接要短**。实测 B 站长命连接
    约 30 秒后开始降速（220 -> 100~160），所以宁可小块多轮换，
    也不要一条连接下到底。
    """
    import yt_dlp.downloader as _dl
    if str(os.environ.get('DSH_PARALLEL_HTTP', '1')).strip().lower() in ('0', 'false', 'no', 'off'):
        for proto in ('http', 'https'):
            _dl.PROTOCOL_MAP.pop(proto, None)
        if verbose:
            print('[fast] 多连接下载已关闭（DSH_PARALLEL_HTTP=0），使用原生下载器')
        return False
    conn = connections or int(os.environ.get('DSH_PARALLEL_CONN') or DEFAULT_CONNECTIONS)
    blk = block or (int(os.environ.get('DSH_PARALLEL_BLOCK_MB') or 64) * 1024 * 1024)
    ParallelHttpFD.DEFAULT_CONN = conn
    ParallelHttpFD.DEFAULT_BLOCK = blk
    _dl.PROTOCOL_MAP['http'] = ParallelHttpFD
    _dl.PROTOCOL_MAP['https'] = ParallelHttpFD
    if verbose:
        print('[fast] 已启用多连接下载：%d 路 x ≤%d MB（块大小按文件自适应；DSH_PARALLEL_HTTP=0 可关）'
              % (conn, blk // (1024 * 1024)))
    return True

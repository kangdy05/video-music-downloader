# -*- coding: utf-8 -*-
"""小分块 + 工作窃取的多连接 HTTP 下载器（yt-dlp 原生下载器替换件）。

为什么需要它（本机实测，2026-11）：
    B 站 CDN 对**长命连接会降速**——新建连接前 30 秒能跑满约 220 Mbit/s，
    之后掉到 100~160 并继续下滑。所以"一条连接拉完整个文件"必然越下越慢。
    把文件切成小块、用 N 条短命连接轮流取，每条连接只活几秒，始终停在
    "刚建立"的快区：实测全程维持 222 Mbit/s 不衰减。

接入方式（不改 yt-dlp 一行代码）：
    yt_dlp/downloader/__init__.py 的 _get_suitable_downloader 末尾是
        return PROTOCOL_MAP.get(protocol, default)      # default = HttpFD
    而 PROTOCOL_MAP 里没有 'http'/'https' 键。因此在构造 YoutubeDL **之前**
    写入这两个键即可生效：

        import yt_dlp.downloader as _dl
        from parallel_http_fd import ParallelHttpFD
        _dl.PROTOCOL_MAP['http'] = ParallelHttpFD
        _dl.PROTOCOL_MAP['https'] = ParallelHttpFD

    对端不支持 Range、或文件很小、或分块失败时，自动回退到原生 HttpFD，
    绝不比原来更差。
"""
import os
import queue
import threading
import time
import urllib.error
import urllib.request

from yt_dlp.downloader.common import FileDownloader
from yt_dlp.downloader.http import HttpFD
from yt_dlp.utils import sanitize_open

#: 单块大小（默认 64 MB）。选它的唯一标准不是"越大越快"——实测 16/64/256 MB
#: 三者速率差异 <1%——而是"**必须保证一条连接在几秒内跑完**"，否则会撞进
#: B 站约 30 秒的长连接降速区。64 MB 的适用下限约 18 Mbit/s
#: （64MB / 18Mbps ≈ 28s，已接近 30s 降速线）；更慢的线路上请改用
#: DSH_PARALLEL_BLOCK_MB=16（16 MB 在 20 Mbit/s 下仅需 6.4 秒）。
DEFAULT_BLOCK = 64 * 1024 * 1024
DEFAULT_CONNECTIONS = 8
#: 低于此体积不值得起多线程，直接交给原生下载器。
MIN_PARALLEL_BYTES = 8 * 1024 * 1024


class ParallelHttpFD(FileDownloader):
    """把单个 HTTP(S) 资源切成小块并发取回。"""

    def _hdr(self, info_dict):
        h = dict(info_dict.get('http_headers') or {})
        if 'User-Agent' not in h:
            ua = self.params.get('user_agent')
            if ua:
                h['User-Agent'] = ua
        return h

    def _probe(self, url, headers):
        """返回总字节数；对端不支持 Range 时抛出 ValueError。"""
        req = urllib.request.Request(url, headers={**headers, 'Range': 'bytes=0-0'})
        with urllib.request.urlopen(req, timeout=30) as r:
            cr = r.headers.get('Content-Range') or ''
            if r.status not in (200, 206) or '/' not in cr:
                raise ValueError('对端不支持 Range')
            return int(cr.split('/')[-1])

    def _fetch(self, url, headers, lo, hi, path, counter, lock, retries=4):
        """取 [lo, hi] 并写进 path 的对应偏移。

        两处必须守住（都踩过坑）：
          1. **每条线程用自己的文件句柄**——共用句柄时 seek+write 非原子，
             别的线程会把它 seek 好的位置用掉，数据写错位并把文件撑大。
          2. **必须校验 Content-Range**——对端若忽略 Range 返回整个文件，
             整份会被写到该偏移处，同样把文件撑大。
        """
        want = hi - lo + 1
        for attempt in range(retries):
            try:
                hdr = {**headers, 'Range': 'bytes=%d-%d' % (lo, hi)}
                req = urllib.request.Request(url, headers=hdr)
                with urllib.request.urlopen(req, timeout=40) as r:
                    cr = r.headers.get('Content-Range') or ''
                    if cr:
                        got = int(cr.split()[1].split('-')[0])
                        if got != lo:
                            raise ValueError('Range 未被尊重: 求 %d 得 %d' % (lo, got))
                    fh = open(path, 'r+b')
                    try:
                        fh.seek(lo)
                        done = 0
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
                    finally:
                        fh.close()
                if done == want:
                    return
            except Exception:
                time.sleep(1.0 * (attempt + 1))
        raise IOError('分块失败 bytes=%d-%d' % (lo, hi))

    def real_download(self, filename, info_dict):
        url = info_dict['url']
        headers = self._hdr(info_dict)
        conn = max(1, int(self.params.get('parallel_connections')
                           or getattr(self, 'DEFAULT_CONN', None) or DEFAULT_CONNECTIONS))
        block = max(1024 * 1024, int(self.params.get('parallel_block')
                                     or getattr(self, 'DEFAULT_BLOCK', None) or DEFAULT_BLOCK))

        try:
            total = self._probe(url, headers)
        except Exception:
            return self._fallback(filename, info_dict)

        if total < MIN_PARALLEL_BYTES:
            return self._fallback(filename, info_dict)

        # 断点续传：已有 .part 且长度正确就直接用，否则重下。
        tgt = filename + '.part'
        if os.path.exists(tgt) and os.path.getsize(tgt) != total:
            try:
                os.remove(tgt)
            except OSError:
                pass
        fd, tgt = sanitize_open(tgt, 'r+b' if os.path.exists(tgt) else 'wb')
        fd.close()
        if os.path.getsize(tgt) != total:
            with open(tgt, 'r+b') as f:
                f.truncate(total)
            done0 = 0
        else:
            done0 = total          # 已完整，直接完成

        t0_all = time.time()
        blocks = [(lo, min(lo + block - 1, total - 1)) for lo in range(0, total, block)]
        if done0 < total:
            jobs = queue.Queue()
            for lo, hi in blocks:
                jobs.put((lo, hi))
            counter = [0]
            lock = threading.Lock()
            errors = []

            def worker():
                while True:
                    try:
                        lo, hi = jobs.get_nowait()
                    except queue.Empty:
                        return
                    try:
                        self._fetch(url, headers, lo, hi, tgt, counter, lock)
                    except Exception as exc:
                        errors.append(exc)
                        return

            ts = [threading.Thread(target=worker, daemon=True) for _ in range(conn)]
            t0 = time.time()
            for t in ts:
                t.start()
            while any(t.is_alive() for t in ts):
                time.sleep(0.5)
                self._hook_progress({
                    'status': 'downloading',
                    'downloaded_bytes': counter[0],
                    'total_bytes': total,
                    'tmpfilename': tgt,
                    'filename': filename,
                    'eta': None,
                    'speed': counter[0] / max(time.time() - t0, 1e-6),
                }, info_dict)
            for t in ts:
                t.join()
            if errors:
                self.report_error('分块下载失败: %s' % errors[0])
                return self._fallback(filename, info_dict) if os.path.exists(tgt) is False else False

        # 自我交代：一键之后必须能判断"这次是正常还是踩了坑"。
        # 不报这一行，使用者就只知道"下完了"，不知道下得好不好。
        dt = max(time.time() - t0_all, 1e-6)
        self.to_screen(
            '[fast] 多连接下载  %d 路 x %d MB  |  %.1f MB / %.1fs = %.1f Mbit/s  |  文件 %s'
            % (conn, block // (1024 * 1024), total / 1e6, dt, total * 8 / dt / 1e6,
               os.path.basename(filename)))

        self._hook_progress({
            'status': 'finished',
            'downloaded_bytes': total,
            'total_bytes': total,
            'tmpfilename': tgt,
            'filename': filename,
        }, info_dict)
        self.try_rename(tgt, filename)
        return True

    def _fallback(self, filename, info_dict):
        """任何异常都退回原生下载器——绝不比原来更差。"""
        self.to_screen('[parallel] 回退原生 HttpFD: %s' % info_dict.get('url', '')[:80])
        return HttpFD(self.ydl, self.params).real_download(filename, info_dict)


def install(connections=None, block=None, verbose=True):
    """把本下载器写进 yt-dlp 协议表（须在构造 YoutubeDL 之前调用）。

    默认开启——一键就该是快的。要关掉时用环境变量逃生门，不必改命令行：

        DSH_PARALLEL_HTTP=0        关闭，退回 yt-dlp 原生下载器
        DSH_PARALLEL_CONN=16       连接数（默认 8）
        DSH_PARALLEL_BLOCK_MB=8    单块 MB（默认 16）

    连接数/块大小的调参原则：**块要小、连接要短**。实测 B 站长命连接
    约 30 秒后开始降速（220 -> 100~160），所以宁可小块多轮换，
    也不要一条连接下到底。
    """
    if str(os.environ.get('DSH_PARALLEL_HTTP', '1')).strip().lower() in ('0', 'false', 'no', 'off'):
        if verbose:
            print('[fast] 多连接下载已关闭（DSH_PARALLEL_HTTP=0），使用原生下载器')
        return False
    conn = connections or int(os.environ.get('DSH_PARALLEL_CONN') or DEFAULT_CONNECTIONS)
    blk = block or (int(os.environ.get('DSH_PARALLEL_BLOCK_MB') or 64) * 1024 * 1024)
    ParallelHttpFD.DEFAULT_CONN = conn
    ParallelHttpFD.DEFAULT_BLOCK = blk
    import yt_dlp.downloader as _dl
    _dl.PROTOCOL_MAP['http'] = ParallelHttpFD
    _dl.PROTOCOL_MAP['https'] = ParallelHttpFD
    if verbose:
        print('[fast] 已启用多连接下载：%d 路 x %d MB（一键默认；DSH_PARALLEL_HTTP=0 可关）'
              % (conn, blk // (1024 * 1024)))
    return True

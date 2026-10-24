#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线回归：多连接下载器（parallel_http_fd.py），不依赖真实网络。

起一个支持 Range 的本地 HTTP 服务器，逐场景断言「产物 sha256 正确 + 关键日志」。
其中 T2/T4/T6/T7 就是 2026-11「下坏文件」事故的复现用例，T0 拿**旧实现**跑同一
个场景，证明这些用例真的能抓到那个 bug（否则测试等于摆设）。

用法：python test_parallel_http_fd.py
退出码 0 = 全部通过。
"""
import hashlib
import http.server
import importlib.util
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
#: 两种落位都要能跑：工作区里（本文件与被测模块同目录），
#: 或技能目录里（<skill>/scripts/tests/ 之下，被测模块在上一级）。
SCRIPTS = os.path.dirname(HERE) if os.path.basename(HERE) == 'tests' else HERE
sys.path.insert(0, SCRIPTS)

from yt_dlp import YoutubeDL                      # noqa: E402
from yt_dlp.downloader.http import HttpFD         # noqa: E402
from parallel_http_fd import ParallelHttpFD, MIN_PARALLEL_BYTES, MIN_BLOCK  # noqa: E402

MB = 1024 * 1024
#: 旧实现的冻结快照：T0 用它复现 2026-11 事故，所以**不能指向线上文件**
OLD_PATH = next((p for p in (os.path.join(HERE, 'legacy', 'parallel_http_fd_before_fix.py'),
                             os.path.join(HERE, 'legacy_parallel_http_fd.py'))
                 if os.path.exists(p)), '')
#: 临时产物默认落在当前工作目录（沙箱只会放行会话工作区）。
TMP_ROOT = os.environ.get('PARDL_TMP') or os.path.join(os.getcwd(), '_pardl_tmp')
if not OLD_PATH:
    raise SystemExit('找不到旧实现快照（legacy/parallel_http_fd_before_fix.py 或 '
                     'legacy_parallel_http_fd.py）——T0 复现用例必须要它')

#: N4（审核）：脚本自己把 stdout/stderr 钉成 UTF-8 + replace。
#: 否则在 GBK locale 下被管道/重定向时，用例名里的 "⇒" 就能把它崩掉——
#: 一个"只能靠 PYTHONIOENCODING 才跑得起来"的回归脚本不算可复现的验收。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass
#: 考核那套统计脚本用的正则，必须继续能匹配真正的传输行。
RATE_RE = re.compile(r'\[fast\] 多连接下载\s+(\d+) 路 x (\d+) MB\s+\|\s+'
                     r'([\d.]+) MB / ([\d.]+)s = ([\d.]+) Mbit/s')


def make_content(size, seed=1):
    return random.Random(seed).randbytes(size)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


class Recorder:
    def __init__(self):
        self.lines = []

    def debug(self, m):
        self.lines.append(m)

    info = warning = error = debug

    @property
    def text(self):
        return '\n'.join(self.lines)


class RangeHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def do_GET(self):
        cfg = self.server.cfg
        data = cfg['data']
        size = len(data)
        lo, hi, ranged = 0, size - 1, False
        m = re.match(r'bytes=(\d+)-(\d*)', self.headers.get('Range') or '')
        if m:
            ranged = True
            lo = int(m.group(1))
            hi = int(m.group(2)) if m.group(2) else size - 1
        with self.server.lock:
            key = (lo, hi)
            self.server.hits[key] = self.server.hits.get(key, 0) + 1
            hits = self.server.hits[key]
            self.server.ranges.append(self.headers.get('Range'))
            is_probe = self.headers.get('Range') == 'bytes=0-0'
            first_body = False
            if not is_probe:
                self.server.body_requests += 1
                first_body = self.server.body_requests == 1
        mode = cfg.get('mode', 'ok')
        if key == cfg.get('bad'):
            if mode == 'permafail' or (mode == 'flaky' and hits <= cfg.get('fail_times', 2)):
                self.send_response(500)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
        # norange：对端无视 Range，永远整份返回（探测就会失败）。
        # chunknorange：探测答 206、分块却整份返回 —— 检验 _fetch 的 Content-Range 校验。
        ignore_range = mode == 'norange' or (mode == 'chunknorange' and not (lo == 0 and hi == 0))
        if ranged and not ignore_range:
            hi = min(hi, size - 1)
            body = data[lo:hi + 1]
            self.send_response(206)
            self.send_header('Content-Range', 'bytes %d-%d/%d' % (lo, hi, size))
        else:
            body = data
            self.send_response(200)
        self.send_header('Content-Type', 'application/octet-stream')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('Connection', 'close')
        self.end_headers()
        self._write_body(body, lo, first_body)
        self.close_connection = True

    def _write_body(self, body, lo=0, first_body=False):
        if first_body and self.server.cfg.get('abort_first_body'):
            # 发完响应头就断连、**body 一字节都不给**：客户端的第一次 read 拿到 EOF
            # ⇒ IncompleteRead（TransportError 的子类，yt_dlp/networking/exceptions.py:76）。
            # 之所以必须"零字节"，是因为 HttpFD 的首次 read（http.py:251）发生在
            # 打开文件（:265）之前——只有零字节时那个残骸才**从未被截断**，
            # 重试才会按它的长度续传（S1 的机制）。
            self.close_connection = True
            try:
                self.connection.close()
            except OSError:
                pass
            return
        stagger, unit = self.server.cfg.get('stagger_s'), self.server.cfg.get('stagger_unit')
        if stagger and unit:
            time.sleep(stagger * (lo // unit))      # 让各块完成时间错开，便于精确断点
        throttle = self.server.cfg.get('throttle_bps')
        if not throttle:
            self.wfile.write(body)
            return
        t0, off = time.time(), 0
        while off < len(body):
            chunk = body[off:off + 65536]
            self.wfile.write(chunk)
            off += len(chunk)
            delay = off / throttle - (time.time() - t0)
            if delay > 0:
                time.sleep(delay)

    def log_message(self, *args):
        pass


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self):
        super().__init__(('127.0.0.1', 0), RangeHandler)
        self.cfg = {}
        self.hits = {}
        self.ranges = []
        self.body_requests = 0
        self.lock = threading.Lock()

    def handle_error(self, request, client_address):
        pass      # 被 kill 的下载进程会留下断连接，这是 T11 的预期噪声

    def serve(self, data, path='x', **cfg):
        self.cfg = dict(cfg, data=data)
        self.hits = {}
        self.ranges = []
        self.body_requests = 0
        return 'http://127.0.0.1:%d/%s' % (self.server_address[1], path)


def download(cls, url, out_path, conn=8, headers=None, collect=True):
    rec = Recorder()
    ydl = YoutubeDL({'quiet': True, 'no_warnings': True, 'logger': rec, 'noprogress': True})
    params = dict(ydl.params)
    params.update({'noprogress': True, 'logger': rec, 'continuedl': True,
                   'parallel_connections': conn})
    fd = cls(ydl, params)
    ok = fd.real_download(out_path, {'url': url,
                                     'http_headers': headers or {'Referer': 'http://127.0.0.1/'}})
    if collect:                      # T0 跑的是旧实现，它的荒谬速率不该进总检查
        ALL_LOGS.append('%s\n%s' % (out_path, rec.text))
    return ok, rec.text


def load_old():
    spec = importlib.util.spec_from_file_location('old_parallel_http_fd', OLD_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def ledger_paths(out_path):
    return out_path + '.part', out_path + '.part.chunks'


def write_ledger(out_path, url, total, block, indices, data):
    """伪造一次"下到一半"的现场。

    **真实中断现场一定是「满长度 + 部分块已写」**：本下载器在建立台账之前就
    `truncate(total)` 了，所以可续传的状态永远 `size == total`；比 total 短的
    `.part` 只能来自外部截短，那种残骸的台账必须作废（T13 就是这条）。
    """
    part, led = ledger_paths(out_path)
    with open(part, 'r+b') as tgt:
        tgt.truncate(total)
        with open(led, 'w', encoding='utf-8') as fh:
            fh.write('{"block": %d, "total": %d, "url": "%s"}\n'
                     % (block, total, hashlib.sha1(url.encode()).hexdigest()[:16]))
            for i in indices:
                lo = i * block
                hi = min(lo + block, total)
                tgt.seek(lo)
                tgt.write(data[lo:hi])
                fh.write('%d\n' % i)
        tgt.flush()
        os.fsync(tgt.fileno())


RESULTS = []
ALL_LOGS = []


def check(name, cond, detail=''):
    RESULTS.append((name, bool(cond), detail))
    print('  %s %s%s' % ('PASS' if cond else 'FAIL', name,
                         '' if cond or not detail else '  <- ' + detail))


def no_absurd_rate(text):
    for m in re.finditer(r'([\d.]+) MB / ([\d.]+)s = ([\d.]+) Mbit/s', text):
        if float(m.group(2)) < 0.2 or float(m.group(3)) > 20000:
            return False, m.group(0)
    return True, ''


def main():
    srv = Server()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tmp = TMP_ROOT
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp, exist_ok=True)
    print('临时目录: %s' % tmp)
    try:
        # ── T0 旧实现：同一现场必须被抓成坏产物（复现事故） ──────────────
        print('\nT0 旧实现 + 满长度空洞 .part（复现 2026-11 事故）')
        size = 24 * MB
        data = make_content(size, 7)
        url = srv.serve(data, mode='ok')
        out = os.path.join(tmp, 't0.bin')
        with open(out + '.part', 'wb') as f:
            f.truncate(size)                      # 满长度、全是洞
        ok, text = download(load_old().ParallelHttpFD, url, out, collect=False)
        check('T0 旧实现"成功"交付了坏文件', ok and sha256_file(out) != hashlib.sha256(data).hexdigest(),
              'ok=%s' % ok)
        check('T0 旧实现报了荒谬速率 / 0.0s', '/ 0.0s' in text, text[-200:])
        os.remove(out)

        # ── T0b 旧实现的中断全过程（审核要求：不只检验坏产物，还要检验前置过程）──
        print('\nT0b 旧实现：杀进程 → 满长度空洞残骸 → 再跑一次就"下完"了')
        url0b = srv.serve(data, mode='ok', throttle_bps=1 * MB)
        out = os.path.join(tmp, 't0b.bin')
        env = dict(os.environ, PARDL_IMPL='legacy')
        proc = subprocess.Popen([sys.executable, os.path.join(HERE, '_kill_child.py'), url0b, out],
                                env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        time.sleep(1.5)
        proc.kill()
        proc.wait(timeout=30)
        check('T0b 杀进程后留下满长度的空洞残骸',
              os.path.exists(out + '.part') and os.path.getsize(out + '.part') == size,
              'size=%s' % (os.path.getsize(out + '.part') if os.path.exists(out + '.part') else None))
        ok, text = download(load_old().ParallelHttpFD, url0b, out, collect=False)
        check('T0b 旧实现第二次跑"成功"交付坏文件',
              ok and sha256_file(out) != hashlib.sha256(data).hexdigest())
        check('T0b 且它只花 0.0s 就"下完"了', '/ 0.0s' in text, text[-200:])
        os.remove(out)

        # ── T1 正常多连接 ────────────────────────────────────────────
        print('\nT1 正常 8 路（24 MB，限速 5 MB/s/连接）')
        url = srv.serve(data, mode='ok', throttle_bps=5 * MB)
        out = os.path.join(tmp, 't1.bin')
        ok, text = download(ParallelHttpFD, url, out, conn=8)
        check('T1 返回 True', ok)
        check('T1 sha256 与源一致', sha256_file(out) == hashlib.sha256(data).hexdigest())
        m = RATE_RE.search(text)
        check('T1 传输行仍能被考核脚本的正则解析', bool(m), text[-300:])
        check('T1 速率行块大小自适应（3 MB，而非 64 MB）', bool(m) and m.group(2) == '3',
              m.group(0) if m else '')
        check('T1 没有荒谬速率', no_absurd_rate(text)[0], no_absurd_rate(text)[1])
        check('T1 无残留 .part / .chunks', not any(os.path.exists(p) for p in ledger_paths(out)))

        # ── T2 空洞 .part 回归（旧实现在这里交付垃圾） ─────────────────
        print('\nT2 满长度空洞 .part、无台账 → 必须整份重下')
        out = os.path.join(tmp, 't2.bin')
        with open(out + '.part', 'wb') as f:
            f.truncate(size)
        ok, text = download(ParallelHttpFD, url, out, conn=8)
        check('T2 返回 True', ok)
        check('T2 sha256 与源一致（不再交付空洞文件）',
              sha256_file(out) == hashlib.sha256(data).hexdigest())
        check('T2 没有"跳过传输"', '跳过' not in text)
        check('T2 没有 0.0s 速率', '/ 0.0s' not in text, text[-200:])

        # ── T3 台账续传 ──────────────────────────────────────────────
        print('\nT3 台账命中 4/8 块 → 只补剩下的')
        out = os.path.join(tmp, 't3.bin')
        block = max(MIN_BLOCK, min(64 * MB, -(-size // 8)))
        open(out + '.part', 'wb').close()
        write_ledger(out, url, size, block, [0, 1, 2, 3], data)
        ok, text = download(ParallelHttpFD, url, out, conn=8)
        check('T3 返回 True', ok)
        check('T3 sha256 与源一致', sha256_file(out) == hashlib.sha256(data).hexdigest())
        check('T3 报告了续传复用', '复用已完成' in text, text[-300:])
        check('T3 无残留台账', not os.path.exists(out + '.part.chunks'))

        # ── T4 台账不属于本文件 → 一律作废 ────────────────────────────
        print('\nT4 台账表头不匹配（别的 URL）→ 不许复用')
        out = os.path.join(tmp, 't4.bin')
        open(out + '.part', 'wb').close()
        write_ledger(out, url + '?other=1', size, block, [0, 1, 2, 3], data)
        ok, text = download(ParallelHttpFD, url, out, conn=8)
        check('T4 返回 True', ok)
        check('T4 sha256 与源一致', sha256_file(out) == hashlib.sha256(data).hexdigest())
        check('T4 没有复用他人台账', '复用已完成' not in text)

        # ── T5 对端无视 Range → 干净回退 ─────────────────────────────
        print('\nT5 对端无视 Range（HTTP 200）→ 回退原生')
        url5 = srv.serve(data, mode='norange')
        out = os.path.join(tmp, 't5.bin')
        ok, text = download(ParallelHttpFD, url5, out, conn=8)
        check('T5 返回 True', ok)
        check('T5 sha256 与源一致', sha256_file(out) == hashlib.sha256(data).hexdigest())
        check('T5 走了原生回退', '[parallel] 回退原生 HttpFD' in text, text[-300:])

        # ── T6 分块请求被无视 Range（可能"撑大"文件） ─────────────────
        print('\nT6 探测通过但分块整份返回（撑大文件的老坑）→ 必须拒绝并回退')
        url6 = srv.serve(data, mode='chunknorange')
        out = os.path.join(tmp, 't6.bin')
        ok, text = download(ParallelHttpFD, url6, out, conn=8)
        check('T6 返回 True（由原生兜底）', ok)
        check('T6 sha256 与源一致', sha256_file(out) == hashlib.sha256(data).hexdigest())
        check('T6 文件没被撑大', os.path.getsize(out) == size)
        check('T6 无残留半成品', not any(os.path.exists(p) for p in ledger_paths(out)))

        # ── T7 某块永久 500 → 清理半成品 + 回退 ───────────────────────
        print('\nT7 某块永久 500 → 清理半成品后回退原生')
        url7 = srv.serve(data, mode='permafail', bad=(0, block - 1))
        out = os.path.join(tmp, 't7.bin')
        ok, text = download(ParallelHttpFD, url7, out, conn=8)
        check('T7 返回 True（由原生兜底）', ok)
        check('T7 sha256 与源一致', sha256_file(out) == hashlib.sha256(data).hexdigest())
        check('T7 报告了清理半成品', '已清理半成品' in text, text[-300:])
        check('T7 无残留半成品', not any(os.path.exists(p) for p in ledger_paths(out)))

        # ── T8 分块偶发失败 → 重试成功，不回退 ────────────────────────
        print('\nT8 某块失败 2 次后恢复 → 重试内解决，不整体回退')
        url8 = srv.serve(data, mode='flaky', bad=(0, block - 1), fail_times=2)
        out = os.path.join(tmp, 't8.bin')
        ok, text = download(ParallelHttpFD, url8, out, conn=8)
        check('T8 返回 True', ok)
        check('T8 sha256 与源一致', sha256_file(out) == hashlib.sha256(data).hexdigest())
        check('T8 没有整体回退', '[parallel] 回退原生 HttpFD' not in text, text[-300:])

        # ── T9 小文件 → 不动多连接 ────────────────────────────────────
        print('\nT9 小于 MIN_PARALLEL_BYTES 的文件 → 直接原生')
        small = make_content(1 * MB, 3)
        url9 = srv.serve(small, mode='ok')
        out = os.path.join(tmp, 't9.bin')
        ok, text = download(ParallelHttpFD, url9, out, conn=8)
        check('T9 返回 True', ok)
        check('T9 sha256 与源一致', sha256_file(out) == hashlib.sha256(small).hexdigest())
        check('T9 没走多连接', '[fast] 多连接下载' not in text, text[-200:])
        check('T9 阈值确实是 8 MB', MIN_PARALLEL_BYTES == 8 * MB)

        # ── T11 真·杀进程中断 → 重跑必须只补缺块、且交付正确 ──────────
        print('\nT11 下载中途杀进程（生产里的触发方式）→ 续传补齐')
        url11 = srv.serve(data, mode='ok', throttle_bps=1 * MB,
                          stagger_s=1.0, stagger_unit=block)   # 块 i 完成时刻 ≈ i+3 秒
        out = os.path.join(tmp, 't11.bin')
        proc = subprocess.Popen([sys.executable, os.path.join(HERE, '_kill_child.py'), url11, out],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL)
        part, led = ledger_paths(out)
        # 等台账里真的出现 >=2 块再杀 —— 顺便证明台账是边下边落盘的。
        deadline, marked = time.time() + 30, 0
        while time.time() < deadline:
            time.sleep(0.1)
            try:
                with open(led, 'r', encoding='utf-8') as fh:
                    marked = sum(1 for line in fh.read().splitlines() if line.strip().isdigit())
            except OSError:
                marked = 0
            if marked >= 2:
                break
        proc.kill()
        proc.wait(timeout=30)
        check('T11 杀进程时已 >=2 块记账落盘（台账是增量写的）', marked >= 2, 'marked=%d' % marked)
        check('T11 杀进程后留下半成品与台账', os.path.exists(part) and os.path.exists(led))
        check('T11 半成品确实还没下完', sha256_file(part) != hashlib.sha256(data).hexdigest())
        ok, text = download(ParallelHttpFD, url11, out, conn=8)
        check('T11 重跑返回 True', ok)
        check('T11 重跑后 sha256 与源一致', sha256_file(out) == hashlib.sha256(data).hexdigest())
        check('T11 报告了续传复用', '复用已完成' in text, text[-300:])
        check('T11 无残留台账', not os.path.exists(led))

        # ── T12 install() → yt-dlp 常规路径真的走我们 ─────────────────
        print('\nT12 install() 之后，yt-dlp 自己的下载路径确实走多连接')
        import yt_dlp.downloader as _dl
        from parallel_http_fd import install
        os.environ.pop('DSH_PARALLEL_HTTP', None)
        check('T12 install 写进 http/https 协议表',
              install(verbose=False) is True and _dl.PROTOCOL_MAP['http'] is ParallelHttpFD
              and _dl.PROTOCOL_MAP['https'] is ParallelHttpFD)
        os.environ['DSH_PARALLEL_HTTP'] = '0'
        check('T12 逃生门 DSH_PARALLEL_HTTP=0 生效', install(verbose=False) is False)
        os.environ.pop('DSH_PARALLEL_HTTP', None)
        install(verbose=False)

        data12 = make_content(12 * MB, 11)
        url12 = srv.serve(data12, path='probe.mp4', mode='ok', throttle_bps=3 * MB)
        rec = Recorder()
        out12 = os.path.join(tmp, 't12.mp4')
        ydl = YoutubeDL({'quiet': True, 'no_warnings': True, 'logger': rec, 'noprogress': True,
                         'outtmpl': out12, 'paths': {'home': tmp}})
        rc = ydl.process_ie_result({'_type': 'video', 'id': 't12', 'title': 't12',
                                    'url': url12, 'ext': 'mp4', 'protocol': 'http',
                                    'webpage_url': url12}, download=True)
        check('T12 yt-dlp 全流程没抛异常', True)
        check('T12 产物落盘且 sha256 一致',
              os.path.exists(out12) and sha256_file(out12) == hashlib.sha256(data12).hexdigest(),
              'rc=%r files=%r' % (rc, os.listdir(tmp)))
        check('T12 日志里出现多连接传输行', '[fast] 多连接下载' in rec.text, rec.text[-400:])
        ALL_LOGS.append(rec.text)

        # ── T13 台账匹配但文件被截短（审核 B2 反例）────────────────────
        print('\nT13 台账说"全下完了"，但 .part 被截短 → 不许跳过')
        url13 = srv.serve(data, mode='ok', throttle_bps=5 * MB)
        out = os.path.join(tmp, 't13.bin')
        open(out + '.part', 'wb').close()
        write_ledger(out, url13, size, block, list(range(-(-size // block))), data)
        with open(out + '.part', 'r+b') as f:
            f.truncate(0)                        # 数据被截短，台账却还在
        ok, text = download(ParallelHttpFD, url13, out, conn=8)
        check('T13 返回 True', ok)
        check('T13 sha256 与源一致（台账不再替不存在的数据作证）',
              sha256_file(out) == hashlib.sha256(data).hexdigest())
        check('T13 没有"跳过传输"', '跳过' not in text, text[-200:])

        # ── T14 数据 fsync 全失败（审核 A4 反例）──────────────────────
        print('\nT14 fsync 一律抛错 → 不许把"没落盘"当"下完了"')
        url14 = srv.serve(data, mode='ok', throttle_bps=8 * MB)
        out = os.path.join(tmp, 't14.bin')
        real_fsync = os.fsync
        os.fsync = lambda fd: (_ for _ in ()).throw(OSError('injected-fsync-failure'))
        try:
            ok, text = download(ParallelHttpFD, url14, out, conn=8)
        finally:
            os.fsync = real_fsync
        check('T14 交付的产物（若有）哈希正确，绝不交付坏文件',
              (not ok and not os.path.exists(out))
              or (os.path.exists(out) and sha256_file(out) == hashlib.sha256(data).hexdigest()),
              text[-200:])
        check('T14 无残留半成品/台账', not any(os.path.exists(p) for p in ledger_paths(out)))

        # ── T15 无台账的满长度残骸 + 探测失败（审核 O:1-2 反例）───────
        print('\nT15 无台账的满长度残骸 + 对端忽略 Range → 不许让原生按长度续传')
        url15 = srv.serve(data, mode='norange')
        out = os.path.join(tmp, 't15.bin')
        with open(out + '.part', 'wb') as f:
            f.truncate(size)                     # 旧版中断会留下的那种残骸
        ok, text = download(ParallelHttpFD, url15, out, conn=8)
        check('T15 返回 True', ok)
        check('T15 sha256 与源一致', sha256_file(out) == hashlib.sha256(data).hexdigest())
        check('T15 原生没有续传（无 Resuming / already been downloaded）',
              'Resuming' not in text and 'already been downloaded' not in text, text[-300:])

        # ── T16 探测失败 + 短残骸（审核 N5 / O:1-2 的另一半）──────────
        print('\nT16 探测失败 + 带洞的短残骸 → 原样保留，但绝不让原生续传')
        out = os.path.join(tmp, 't16.bin')
        payload = b'stale-bytes' * 64
        with open(out + '.part', 'wb') as f:
            f.write(payload)
        try:
            ok, text = download(ParallelHttpFD, 'http://127.0.0.1:1/x', out, conn=1)
            raised = False
        except Exception as exc:                 # 原生接手后网络不通，可能抛 DownloadError
            ok, text, raised = False, '%s: %s' % (type(exc).__name__, exc), True
        check('T16 网络不通 ⇒ 明确失败，不静默交付', raised or ok is False)
        check('T16 残骸被挪走且字节完好（不销毁、也不留在原路径）',
              not os.path.exists(out + '.part')
              and any(open(os.path.join(tmp, n), 'rb').read() == payload
                      for n in os.listdir(tmp) if '.stale-' in n))

        # ── T17 逃生门同进程真的撤销映射（审核 O:9）──────────────────
        print('\nT17 DSH_PARALLEL_HTTP=0 必须真的把映射撤掉')
        os.environ.pop('DSH_PARALLEL_HTTP', None)
        install(verbose=False)
        mapped = _dl.PROTOCOL_MAP.get('http') is ParallelHttpFD
        os.environ['DSH_PARALLEL_HTTP'] = '0'
        try:
            r = install(verbose=False)
        finally:
            os.environ.pop('DSH_PARALLEL_HTTP', None)
        unmapped = (_dl.PROTOCOL_MAP.get('http') is not ParallelHttpFD
                    and _dl.PROTOCOL_MAP.get('https') is not ParallelHttpFD)
        check('T17 默认装上', mapped)
        check('T17 关闭时真的撤销（只返回 False 不够）', r is False and unmapped)

        # ── T18 `-` / 文件对象交回原生（审核 O:11）────────────────────
        print('\nT18 filename 是 `-` / 文件对象 → 交回原生，不造出名为 - 的文件')
        calls = []
        real_native = HttpFD.real_download
        HttpFD.real_download = lambda self, fn, info: (calls.append(fn), True)[1]
        try:
            ydl18 = YoutubeDL({'quiet': True, 'no_warnings': True, 'noprogress': True})
            fd18 = ParallelHttpFD(ydl18, dict(ydl18.params))
            o1 = fd18.real_download('-', {'url': 'http://127.0.0.1:1/x', 'http_headers': {}})
            o2 = fd18.real_download(object(), {'url': 'http://127.0.0.1:1/x', 'http_headers': {}})
        finally:
            HttpFD.real_download = real_native
        check('T18 两种情况都交回原生',
              o1 is True and o2 is True and len(calls) == 2 and calls[0] == '-')
        check('T18 没在工作目录造出名为 - 的文件',
              not os.path.exists(os.path.join(os.getcwd(), '-')))

        # ── T19 finished 钩子必须在 rename 之后（审核 O:8）───────────
        print('\nT19 finished 钩子触发时目标文件必须已就位')
        url19 = srv.serve(data, mode='ok', throttle_bps=8 * MB)
        out = os.path.join(tmp, 't19.bin')
        rec19 = Recorder()
        ydl19 = YoutubeDL({'quiet': True, 'no_warnings': True, 'logger': rec19, 'noprogress': True})
        p19 = dict(ydl19.params)
        p19['parallel_connections'] = 8
        fd19 = ParallelHttpFD(ydl19, p19)
        seen = {}
        fd19.add_progress_hook(lambda d: seen.update(
            {d.get('status'): os.path.exists(d.get('filename') or '')}))
        ok19 = fd19.real_download(out, {'url': url19, 'http_headers': {}})
        check('T19 finished 时目标文件已存在', ok19 is True and seen.get('finished') is True, str(seen))

        # ── T20 回退实例保留外部 hook（审核 O:7）─────────────────────
        print('\nT20 回退到原生时，外部 progress hook 不能丢')
        url20 = srv.serve(make_content(2 * MB, 5), mode='norange')
        out = os.path.join(tmp, 't20.bin')
        rec20 = Recorder()
        ydl20 = YoutubeDL({'quiet': True, 'no_warnings': True, 'logger': rec20, 'noprogress': True})
        p20 = dict(ydl20.params)
        p20['parallel_connections'] = 8
        fd20 = ParallelHttpFD(ydl20, p20)
        ev = []
        fd20.add_progress_hook(lambda d: ev.append(d.get('status')))
        ok20 = fd20.real_download(out, {'url': url20, 'http_headers': {}})
        check('T20 回退后仍收到 finished', ok20 is True and 'finished' in ev, str(ev[:6]))

        # ── T21 并发 mark 不许撕行/丢账（审核列为"无法证实"的那一项）──
        print('\nT21 8 线程 x 125 次并发 mark：台账必须完整无重复无丢账')
        from parallel_http_fd import _ChunkLedger
        led = _ChunkLedger(os.path.join(tmp, 't21.chunks'), 'http://x/y', 1000, 10)
        led.open(append=False)
        ts = [threading.Thread(target=lambda b=b: [led.mark(i) for i in range(b, b + 125)])
              for b in range(0, 1000, 125)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        led.close()
        body = open(led.path, encoding='utf-8').read().splitlines()[1:]
        try:
            got = sorted(int(x) for x in body if x.strip())
        except ValueError:
            got = None                     # 撕行 ⇒ 出现半截数字以外的内容
        check('T21 台账 1000 行完整且不重不漏',
              got == list(range(1000)) and led.done == set(range(1000)),
              'lines=%d' % len(body))
        os.remove(led.path)

        # ── T18b 真可达的 '-' → 必须走 stdout（审核 H）────────────────
        print('\nT18b filename="-" 且 URL 可达 → 数据进 stdout，不许落成名为 - 的文件')
        url18b = srv.serve(data, mode='ok', throttle_bps=8 * MB)
        cap = os.path.join(tmp, 't18b.stdout')
        okfile = os.path.join(tmp, 't18b.ok')
        with open(cap, 'wb') as fh:
            subprocess.run([sys.executable, os.path.join(HERE, '_stdout_child.py'),
                            url18b, okfile], stdout=fh, stderr=subprocess.DEVNULL,
                           stdin=subprocess.DEVNULL, cwd=tmp)
        check('T18b stdout 拿到整份数据（%d 字节）' % size,
              os.path.getsize(cap) == size, 'cap=%d' % os.path.getsize(cap))
        check('T18b 没造出名为 - 的文件',
              not os.path.exists(os.path.join(tmp, '-')),
              str([n for n in os.listdir(tmp) if n.startswith('-')]))
        check('T18b 子进程自报 ok=True',
              open(okfile, encoding='utf-8').read().strip() == 'ok=True')

        # ── T22 残骸比远端长（审核 N1：修复过程引入的回归）───────────
        print('\nT22 残骸比远端还长 → 不许抛异常，重建后正确交付')
        url22 = srv.serve(data, mode='ok', throttle_bps=8 * MB)
        out = os.path.join(tmp, 't22.bin')
        with open(out + '.part', 'wb') as f:
            f.truncate(size + 8 * MB)
        try:
            ok, text = download(ParallelHttpFD, url22, out, conn=8)
        except Exception as exc:          # 修复前这里会逃出 FileNotFoundError
            ok, text = False, '%s: %s' % (type(exc).__name__, exc)
        check('T22 返回 True 而不是抛 FileNotFoundError', ok is True, text[-200:])
        check('T22 sha256 与源一致',
              os.path.exists(out) and sha256_file(out) == hashlib.sha256(data).hexdigest())

        # ── T23 nopart + 满长度空洞成品（审核 N2：原事故类静态坏交付）──
        print('\nT23 nopart=True + 满长度空洞成品 + 探测失败 → 不许静默交付')
        url23 = srv.serve(data, mode='norange')
        out = os.path.join(tmp, 't23.bin')
        with open(out, 'wb') as f:
            f.truncate(size)
        rec23 = Recorder()
        ydl23 = YoutubeDL({'quiet': True, 'no_warnings': True, 'logger': rec23, 'noprogress': True})
        p23 = dict(ydl23.params)
        p23.update({'parallel_connections': 8, 'nopart': True})
        try:
            ok23 = ParallelHttpFD(ydl23, p23).real_download(out, {'url': url23, 'http_headers': {}})
        except Exception as exc:
            ok23 = False
        check('T23 成品哈希正确（原生没有续传进空洞残骸）',
              ok23 is True and sha256_file(out) == hashlib.sha256(data).hexdigest(),
              'ok=%s' % ok23)
        check('T23 空洞原件被挪到 *.stale-*（未销毁）',
              any('.stale-' in n for n in os.listdir(tmp)), str(os.listdir(tmp)))

        # ── T24 同一输出名并发（审核 N3）─────────────────────────────
        print('\nT24 同一输出名并发两次 → 不许把异常抛给调用方')
        url24 = srv.serve(data, mode='ok', throttle_bps=8 * MB)
        out = os.path.join(tmp, 't24.bin')
        res = []

        def once():
            try:
                res.append(download(ParallelHttpFD, url24, out, conn=8)[0])
            except OSError as exc:               # 我们**不允许**自己的文件操作错误逃逸
                res.append('OSError:%s' % exc)
            except Exception as exc:             # yt-dlp 自己的错误类型可以（rename 抢输了）
                res.append('native:%s' % type(exc).__name__)

        ths = [threading.Thread(target=once) for _ in range(2)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        check('T24 没有 OSError（自己的文件操作错误）逃逸',
              not any(str(r).startswith('OSError:') for r in res), str(res))
        check('T24 结果自洽（bool，或 yt-dlp 自己报的错）',
              all(isinstance(r, bool) or str(r).startswith('native:') for r in res), str(res))

        # ── T25 无台账的"短而带洞"残骸（审核 N5：静默坏交付）──────────
        print('\nT25 无台账 + 短而带洞的 .part + 探测失败 → 不许被当成有效前缀')
        url25 = srv.serve(data, mode='norange')
        out = os.path.join(tmp, 't25.bin')
        with open(out + '.part', 'wb') as f:
            f.write(b'\x00' * (3 * MB))          # 比 total 短、内容全是零 = 洞
        ok, text = download(ParallelHttpFD, url25, out, conn=8)
        check('T25 返回 True', ok)
        check('T25 sha256 与源一致（洞没被当成"已下过的前缀"）',
              os.path.exists(out) and sha256_file(out) == hashlib.sha256(data).hexdigest())
        check('T25 日志里没有 Resuming（原生从零重下）', 'Resuming' not in text, text[-300:])
        check('T25 短残骸被挪走（不留在原生会续传的那条路径上）',
              not os.path.exists(out + '.part')
              and any('.stale-' in n for n in os.listdir(tmp)), str(os.listdir(tmp)))

        # ── T27 yt-dlp 自己的重试也会按长度续传（审核 S1）──────────────
        print('\nT27 首体超时 → yt-dlp 重试按残骸长度续传；必须先把残骸挪出那条路径')
        small = make_content(4 * MB, 21)

        def slow_first_download(residual_bytes, out_name, with_our_cleanup):
            url = srv.serve(small, mode='ok', abort_first_body=True)
            path = os.path.join(tmp, out_name)
            with open(path + '.part', 'wb') as f:
                f.write(b'\x00' * residual_bytes)
            rec = Recorder()
            ydl = YoutubeDL({'quiet': True, 'no_warnings': True, 'logger': rec, 'noprogress': True})
            p = dict(ydl.params)
            p.update({'parallel_connections': 8, 'retries': 2,
                      'continuedl': False})   # 与我们的回退实例同参；第一次连接不续传
            try:
                if with_our_cleanup:
                    ok = ParallelHttpFD(ydl, p).real_download(path, {'url': url, 'http_headers': {}})
                else:
                    ok = HttpFD(ydl, p).real_download(path, {'url': url, 'http_headers': {}})
            except Exception as exc:
                ok = '%s: %s' % (type(exc).__name__, exc)
            return ok, path, rec.text

        okA, pathA, _ = slow_first_download(2 * MB, 't27a.bin', with_our_cleanup=True)
        check('T27a 走我们的回退 → True 且 sha 正确', okA is True
              and sha256_file(pathA) == hashlib.sha256(small).hexdigest(), str(okA))
        check('T27a 残骸已离开 .part 路径', not os.path.exists(pathA + '.part'))

        okB, pathB, _ = slow_first_download(2 * MB, 't27b.bin', with_our_cleanup=False)
        check('T27b 负对照：残骸留在原地时，原生"成功"交付坏文件（S1 机制确实存在）',
              okB is True and os.path.exists(pathB)
              and os.path.getsize(pathB) == len(small)
              and sha256_file(pathB) != hashlib.sha256(small).hexdigest(), str(okB))
        check('T27b 负对照里确实出现过"按残骸长度续传"的 Range 请求',
              any(r and r not in ('bytes=0-0',) for r in srv.ranges), str(srv.ranges))

        # ── T26 残骸被占住删不掉（审核 N1 的剩余面 / N6）─────────────
        print('\nT26 超长残骸被句柄占住 → 自己的 OSError 不许逃逸')
        url26 = srv.serve(data, mode='ok', throttle_bps=8 * MB)
        out = os.path.join(tmp, 't26.bin')
        with open(out + '.part', 'wb') as f:
            f.truncate(size + 8 * MB)
        rec26 = Recorder()
        ydl26 = YoutubeDL({'quiet': True, 'no_warnings': True, 'logger': rec26, 'noprogress': True})
        p26 = dict(ydl26.params)
        p26['parallel_connections'] = 8
        exc26 = None
        holder = open(out + '.part', 'rb')       # 无 FILE_SHARE_DELETE ⇒ Windows 上删不掉
        try:
            try:
                ok26 = ParallelHttpFD(ydl26, p26).real_download(
                    out, {'url': url26, 'http_headers': {}})
            except OSError as exc:               # 我们**不允许**自己的文件操作错误逃出来
                exc26, ok26 = exc, False
            except Exception as exc:             # yt-dlp 自己的错误类型可以
                ok26 = 'native:%s' % type(exc).__name__
        finally:
            holder.close()
        check('T26 没有 OSError（自己的文件操作错误）逃逸', exc26 is None, str(exc26))
        check('T26 结果自洽（bool 或 yt-dlp 报的错）',
              isinstance(ok26, bool) or str(ok26).startswith('native:'), str(ok26))

        # ── T28 .stale-* 累积要有提示、但绝不自动删（审核 S4）─────────
        print('\nT28 反复回退：.stale-* 会被提示，且绝不自动删除')
        url28 = srv.serve(make_content(2 * MB, 31), mode='norange')     # 探测失败 ⇒ 回退
        out = os.path.join(tmp, 't28.bin')
        rec28 = Recorder()
        ydl28 = YoutubeDL({'quiet': True, 'no_warnings': True, 'logger': rec28, 'noprogress': True})
        p28 = dict(ydl28.params)
        p28.update({'parallel_connections': 8, 'nopart': True})
        for i in range(3):
            with open(out, 'wb') as f:            # 每次都在成品名上留一份文件
                f.write(b'\x00' * (1 * MB + i))
            try:
                ParallelHttpFD(ydl28, p28).real_download(out, {'url': url28, 'http_headers': {}})
            except Exception:
                pass
        stales = sorted(n for n in os.listdir(tmp) if n.startswith('t28.bin.stale-'))
        check('T28 三份残骸都还在（不自动删）', len(stales) == 3, str(stales))
        check('T28 日志提示了份数与"自行删除"',
              '已有' in rec28.text and '不会替你删' in rec28.text, rec28.text[-300:])

        # ── T10 全部日志的速率形状总检查 ─────────────────────────────
        print('\nT10 全部用例日志总检查')
        good, offending = no_absurd_rate('\n'.join(ALL_LOGS))
        check('T10 全场景无荒谬速率（>=0.2s 才报速率）', good, offending)
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)

    bad = [r for r in RESULTS if not r[1]]
    print('\n===== %d/%d 通过 =====' % (len(RESULTS) - len(bad), len(RESULTS)))
    for name, _, detail in bad:
        print('FAILED: %s %s' % (name, detail))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())

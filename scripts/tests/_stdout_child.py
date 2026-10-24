#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""被 T18b 用来验证 `filename == '-'` 时数据真的进 stdout。

审核实测：修复前会把 12.5 MB 写进一个**名为 `-` 的文件**、stdout 0 字节、exit 0。
本子进程的 stdout 被父进程重定向到文件，因此"文件大小 == 源大小"就是 stdout 收到了数据。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE) if os.path.basename(HERE) == 'tests' else HERE)

from yt_dlp import YoutubeDL                        # noqa: E402
from parallel_http_fd import ParallelHttpFD         # noqa: E402


class Nop:
    def debug(self, m):
        pass

    info = warning = error = debug


url, okfile = sys.argv[1], sys.argv[2]
ydl = YoutubeDL({'quiet': True, 'no_warnings': True, 'logger': Nop(), 'noprogress': True})
params = dict(ydl.params)
params.update({'noprogress': True, 'logger': Nop(), 'continuedl': True,
               'parallel_connections': 8})
try:
    ok = ParallelHttpFD(ydl, params).real_download('-', {'url': url, 'http_headers': {}})
except Exception as exc:
    ok = '%s: %s' % (type(exc).__name__, exc)
with open(okfile, 'w', encoding='utf-8') as fh:
    fh.write('ok=%s' % ok)
sys.stdout.flush()

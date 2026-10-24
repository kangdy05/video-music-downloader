#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""被 T11 / T0b 用来"跑一半就被杀"的子进程：只负责开始一次下载。

`PARDL_IMPL=legacy` 时改用冻结的旧实现（复现 2026-11 事故的中断全过程）。
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
#: 两种落位都要能跑：与被测模块同目录，或位于 <skill>/scripts/tests/ 之下。
SCRIPTS = os.path.dirname(HERE) if os.path.basename(HERE) == 'tests' else HERE
sys.path.insert(0, SCRIPTS)

from yt_dlp import YoutubeDL                        # noqa: E402


class Nop:
    def debug(self, m):
        pass

    info = warning = error = debug


def load_impl():
    if os.environ.get('PARDL_IMPL', 'new') != 'legacy':
        from parallel_http_fd import ParallelHttpFD
        return ParallelHttpFD
    for path in (os.path.join(HERE, 'legacy', 'parallel_http_fd_before_fix.py'),
                 os.path.join(HERE, 'legacy_parallel_http_fd.py')):
        if os.path.exists(path):
            spec = importlib.util.spec_from_file_location('legacy_impl', path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod.ParallelHttpFD
    raise SystemExit('找不到旧实现快照')


url, out = sys.argv[1], sys.argv[2]
ydl = YoutubeDL({'quiet': True, 'no_warnings': True, 'logger': Nop(), 'noprogress': True})
params = dict(ydl.params)
params.update({'noprogress': True, 'logger': Nop(), 'continuedl': True,
               'parallel_connections': 8})
load_impl()(ydl, params).real_download(out, {'url': url, 'http_headers': {}})

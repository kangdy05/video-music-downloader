#!/usr/bin/env python3
"""解析桥的离线回归：不联网，只锁"从页面里取出直链"和"改写 yt-dlp 参数"两件事。

为什么会退化：站点的直链不是页面里的 <video src>，而是 JS（Dean Edwards 打包）在
DOMContentLoaded 里拼出来的。一旦页面换皮，第一层正则先失效，兜底必须还能顶上；
而包装器如果没把 referer/代理/原生 HLS 下载器补齐，直链下到一半必然 403 或分段报错。
"""

import importlib.util
import os
import unittest
from unittest import mock

SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESOLVER = os.path.join(SCRIPTS, "resolve_stream.py")
WRAPPER_PATH = os.path.join(SCRIPTS, "download.py")

UUID = "9aa6fee5-8b01-48ce-add6-78c2e3362542"
PLAYLIST = "https://surrit.com/%s/playlist.m3u8" % UUID

# 真实页面里那段打包脚本（原样截取，字典与形参都没改）：站点靠它拼出 m3u8 直链。
PACKED = (
    "eval(function(p,a,c,k,e,d){e=function(c){return c.toString(36)};"
    "if(!''.replace(/^/,String)){while(c--){d[c.toString(a)]=k[c]||c.toString(a)}"
    "k=[function(e){return d[e]}];e=function(){return'\\\\w+'};c=1};"
    "while(c--){if(k[c]){p=p.replace(new RegExp('\\\\b'+e(c)+'\\\\b','g'),k[c])}}return p}"
    "('e=\\'8://7.6/5-4-3-2-1/d.0\\';c=\\'8://7.6/5-4-3-2-1/a/9.0\\';"
    "b=\\'8://7.6/5-4-3-2-1/a/9.0\\';',15,15,"
    "'m3u8|78c2e3362542|add6|48ce|8b01|9aa6fee5|com|surrit|https|video|720p|"
    "source1280|source842|playlist|source'.split('|'),0,{}))"
)


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


resolve_stream = load(RESOLVER, "resolve_stream_under_test")
download = load(WRAPPER_PATH, "download_wrapper_under_test")


class HostMatchingTests(unittest.TestCase):
    def test_known_site_family_is_resolvable(self):
        for url in (
            "https://missav.ws/dm3/mida-439-chinese-subtitle",
            "https://missav123.com/en/abc-123",
            "https://njavtv.com/en/x",
            "https://www.missav.com/cn/y",
        ):
            with self.subTest(url=url):
                self.assertTrue(resolve_stream.is_resolvable(url))

    def test_other_sites_are_left_to_yt_dlp(self):
        for url in (
            "https://www.bilibili.com/video/BV1Gv4y1X7j3",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "https://example.com/not-missav",
            "https://notmissav.ws/dm3/x",
            "magnet:?xt=urn:btih:abc",
            "missav.ws/dm3/x",
        ):
            with self.subTest(url=url):
                self.assertFalse(resolve_stream.is_resolvable(url))


class StreamUrlExtractionTests(unittest.TestCase):
    def test_plain_playlist_url_wins(self):
        html = '<script>var s="%s";</script>' % PLAYLIST
        self.assertEqual(resolve_stream.find_stream_url(html), PLAYLIST)

    def test_escaped_thumbnail_uuid_is_enough(self):
        # 页面里 seek 缩略图配置带的是 JSON 转义过的 URL，实测出现上百次。
        html = ('"urls":["https:\\/\\/surrit.com\\/%s\\/seek\\/_0.jpg",'
                '"https:\\/\\/surrit.com\\/%s\\/seek\\/_1.jpg"]' % (UUID, UUID))
        self.assertEqual(resolve_stream.find_stream_url(html), PLAYLIST)

    def test_packed_player_script_is_the_fallback(self):
        # 页面换皮、缩略图配置消失时，只能靠解包拿到直链。
        self.assertEqual(resolve_stream.find_stream_url(PACKED), PLAYLIST)

    def test_packed_script_keeps_every_variant(self):
        matches = resolve_stream._PACKED_RE.findall(PACKED)
        self.assertEqual(len(matches), 1)
        unpacked = resolve_stream.unpack_packer(
            matches[0][0], int(matches[0][1]), int(matches[0][2]), matches[0][3])
        self.assertIn("720p/video.m3u8", unpacked)
        self.assertIn(PLAYLIST, unpacked)

    def test_missing_stream_is_reported_not_invented(self):
        self.assertEqual(resolve_stream.find_stream_url("<html>nothing</html>"), "")

    def test_unknown_host_never_touches_network(self):
        with mock.patch.object(resolve_stream, "_http_get") as network:
            result = resolve_stream.resolve_url("https://www.bilibili.com/video/BV1x")
        network.assert_not_called()
        self.assertEqual(result["error"], "NOT_A_RESOLVABLE_HOST")

    def test_page_title_drops_site_suffix(self):
        html = "<title>ABC-123 标题 - 女优 - MissAV |</title>"
        self.assertEqual(resolve_stream._page_title(html), "ABC-123 标题 - 女优")


class WrapperBridgeTests(unittest.TestCase):
    """包装器侧的改写：URL、上下文、下载器、命名，缺一条这条链路就下不动。"""

    PAGE = "https://missav.ws/dm3/mida-439-chinese-subtitle"

    def resolved(self):
        return {
            "url": self.PAGE,
            "stream_url": PLAYLIST,
            "referer": "https://missav.ws/",
            "title": "ABC-123 标题",
            "site": "missav",
            "proxy": "http://127.0.0.1:7897",
        }

    def run_bridge(self, args, resolver_result=None, proxy="http://127.0.0.1:7897"):
        module = download._resolver_module()
        urls = [item for item in args if item.startswith("http")]
        with mock.patch.object(module, "resolve_url", return_value=resolver_result or self.resolved()) as patched, \
             mock.patch.object(module, "system_proxy", return_value=proxy):
            new_args, new_urls, error = download.resolve_stream_urls(list(args), urls)
        return new_args, new_urls, error, patched

    def test_url_is_swapped_and_context_completed(self):
        args, urls, error, _ = self.run_bridge([self.PAGE])
        self.assertIsNone(error)
        self.assertIn(PLAYLIST, args)
        self.assertNotIn(self.PAGE, args)
        self.assertEqual(urls, [PLAYLIST])
        joined = " ".join(args)
        self.assertIn("--referer https://missav.ws/", joined)
        self.assertIn("--proxy http://127.0.0.1:7897", joined)
        # ffmpeg 拒绝 .jpeg 后缀分段，必须强制原生 HLS 下载器。
        self.assertIn("--downloader m3u8:native", joined)
        self.assertIn("--replace-in-metadata title ^(.*)$ ABC-123 标题", joined)
        self.assertIn("-P " + download.RESOLVE_DEFAULT_OUTPUT_DIR, joined)
        self.assertIn("-o %(title)s.%(ext)s", joined)

    def test_user_choices_win(self):
        args = [self.PAGE, "--proxy", "http://127.0.0.1:1080", "-o", "D:/x/%(title)s.%(ext)s",
                "--downloader", "aria2c", "-N", "2", "--referer", "https://other/"]
        new_args, _, error, _ = self.run_bridge(args)
        self.assertIsNone(error)
        joined = " ".join(new_args)
        self.assertIn("--proxy http://127.0.0.1:1080", joined)
        self.assertNotIn("127.0.0.1:7897", joined)
        self.assertIn("--downloader aria2c", joined)
        self.assertNotIn("m3u8:native", joined)
        self.assertIn("--referer https://other/", joined)
        self.assertIn("-N 2", joined)
        self.assertNotIn("-P ", joined)
        self.assertEqual(joined.count("-o "), 1)

    def test_resolution_failure_is_loud(self):
        failure = {"url": self.PAGE, "error": "PAGE_HTTP_403"}
        args, urls, error, _ = self.run_bridge([self.PAGE], resolver_result=failure)
        self.assertEqual(error, "%s -> PAGE_HTTP_403" % self.PAGE)
        self.assertEqual(args, [self.PAGE])

    def test_batch_file_urls_are_not_rewritten(self):
        # URL 只出现在批处理文件里：命令行位置参数里没有它，所以不该被改写。
        args = ["-a", "batch.txt"]
        module = download._resolver_module()
        with mock.patch.object(module, "resolve_url") as patched:
            new_args, new_urls, error = download.resolve_stream_urls(list(args), [self.PAGE])
        self.assertIsNone(error)
        # URL 不在命令行里（来自批处理文件）时保持原样，别改一半。
        self.assertEqual(new_args, args)
        self.assertEqual(new_urls, [self.PAGE])
        patched.assert_not_called()

    def test_non_resolvable_url_passes_through(self):
        args = ["https://www.bilibili.com/video/BV1Gv4y1X7j3"]
        new_args, new_urls, error = download.resolve_stream_urls(list(args), list(args))
        self.assertIsNone(error)
        self.assertEqual(new_args, args)
        self.assertEqual(new_urls, args)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Offline unit tests for video-music-downloader (download, cookies, merge_parts, danmaku)."""

import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.dirname(TESTS_DIR)
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import cookies as ck
import danmaku
import download as dl
import merge_parts as mp


class ProxyAndFlagTests(unittest.TestCase):
    def test_extract_proxy_semantics(self):
        self.assertIsNone(ck.extract_proxy(["https://example.com"]))
        self.assertEqual(ck.extract_proxy(["--proxy=", "https://example.com"]), "")
        self.assertEqual(ck.extract_proxy(["--proxy", "http://127.0.0.1:7897", "https://x"]), "http://127.0.0.1:7897")
        self.assertEqual(ck.extract_proxy(["--proxy=http://127.0.0.1:8080", "https://x"]), "http://127.0.0.1:8080")
        # Ignore flags after '--'
        self.assertIsNone(ck.extract_proxy(["--", "--proxy=http://127.0.0.1:1"]))

    def test_proxy_handlers_direct_bypasses_registry(self):
        self.assertEqual(ck.proxy_handlers(None), [])
        direct = ck.proxy_handlers("")
        self.assertEqual(len(direct), 1)
        self.assertEqual(direct[0].proxies, {})
        explicit = ck.proxy_handlers("http://127.0.0.1:7897")
        self.assertEqual(explicit[0].proxies, {"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"})


class BlocklistTests(unittest.TestCase):
    def test_offline_av_to_bv_and_expansion(self):
        self.assertEqual(dl.av_to_bv("AV116588816631835"), "BV1SgLE6GEV5")
        self.assertEqual(dl.av_to_bv(116588816631835), "BV1SgLE6GEV5")
        self.assertIsNone(dl.av_to_bv("notanid"))
        eff, err = dl.build_effective_blocklist({"AV116588816631835", "bilibili:av116588816631835"})
        self.assertIsNone(err)
        self.assertIn("BV1SgLE6GEV5", eff)
        self.assertIn("bilibili:BV1SgLE6GEV5", eff)

    def test_direct_url_and_entry_match_blocklist(self):
        eff, _ = dl.build_effective_blocklist({"AV116588816631835", "youtube:dQw4w9WgXcQ"})
        self.assertIsNotNone(dl.check_direct_urls(["https://www.bilibili.com/video/BV1SgLE6GEV5"], eff))
        self.assertIsNotNone(dl.check_direct_urls(["https://youtu.be/dQw4w9WgXcQ"], eff))
        self.assertIsNone(dl.check_direct_urls(["https://www.bilibili.com/video/BV1Gv4y1X7j3"], eff))
        # Scoped entry does not cross sites
        self.assertIsNone(dl.entry_matches_blocklist({"id": "dQw4w9WgXcQ", "extractor_key": "BiliBili"}, eff))
        self.assertIsNotNone(dl.entry_matches_blocklist({"id": "BV1SgLE6GEV5_p2", "extractor_key": "BiliBili"}, eff))

    def test_fail_closed_missing_blocklist(self):
        with mock.patch.dict(os.environ, {"VIDEO_DOWNLOADER_REQUIRE_BLOCKLIST": "1"}):
            bl = dl.load_blocklist("Z:/definitely/does/not/exist/blocklist.txt")
            eff, err = dl.build_effective_blocklist(bl)
            self.assertIsNone(eff)
            self.assertEqual(err, "BLOCKLIST_FILE_UNREADABLE")

    def test_match_filter_raises_download_cancelled(self):
        from yt_dlp.utils import DownloadCancelled
        flt = dl.make_final_blocklist_filter({"BV1SgLE6GEV5"})
        with self.assertRaises(DownloadCancelled):
            flt({"id": "BV1SgLE6GEV5_p1", "extractor_key": "BiliBili"})
        self.assertIsNone(flt({"id": "BV1Gv4y1X7j3", "extractor_key": "BiliBili"}))


class BiliFormatAndVerifyTests(unittest.TestCase):
    def test_in_process_selector_picks_highest_video_and_hires_audio(self):
        import yt_dlp
        dl._SELECTED_SPECS.clear()
        formats = [
            {"format_id": "30080", "url": "https://x/v1", "ext": "mp4", "vcodec": "avc1", "acodec": "none", "height": 1080, "fps": 30, "vbr": 3000, "protocol": "https"},
            {"format_id": "30120", "url": "https://x/v2", "ext": "mp4", "vcodec": "hev1.1.6", "acodec": "none", "height": 2160, "fps": 60, "vbr": 12000, "protocol": "https"},
            {"format_id": "30280", "url": "https://x/a1", "ext": "m4a", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 192, "protocol": "https"},
            {"format_id": "30251", "url": "https://x/a2", "ext": "m4a", "vcodec": "none", "acodec": "flac", "abr": 1411, "protocol": "https"},
        ]
        with yt_dlp.YoutubeDL({"quiet": True, "simulate": True, "merge_output_format": "mkv"}) as ydl:
            ydl.format_selector = dl.make_bilibili_format_selector(False, ydl.build_format_selector("bv+ba"))
            for part_id in ("BV1test_p1", "BV1test_p2"):
                res = ydl.process_video_result(
                    {"id": part_id, "title": part_id, "extractor": "BiliBili", "extractor_key": "BiliBili", "formats": formats},
                    download=False,
                )
                self.assertEqual(res["format_id"], "30120+30251")
                self.assertEqual(res["ext"], "mkv")
                self.assertEqual([f["format_id"] for f in res["requested_formats"]], ["30120", "30251"])

    def test_in_process_selector_prefers_atmos_over_flac_and_audio_only(self):
        import yt_dlp
        formats = [
            {"format_id": "30251", "url": "https://x/a1", "ext": "m4a", "vcodec": "none", "acodec": "flac", "abr": 1411, "protocol": "https"},
            {"format_id": "30250", "url": "https://x/a2", "ext": "m4a", "vcodec": "none", "acodec": "ec-3", "abr": 768, "protocol": "https"},
        ]
        with yt_dlp.YoutubeDL({"quiet": True, "simulate": True}) as ydl:
            ydl.format_selector = dl.make_bilibili_format_selector(True, ydl.build_format_selector("bv+ba"))
            res = ydl.process_video_result(
                {"id": "BV1audio", "title": "a", "extractor": "BiliBili", "extractor_key": "BiliBili", "formats": formats},
                download=False,
            )
            self.assertEqual(res["format_id"], "30250")

    def test_verify_output_specs_mp4a_aac_alias_no_false_alarm(self):
        with tempfile.NamedTemporaryFile(suffix=".mkv", delete=False) as tf:
            path = tf.name
        try:
            probe_data = {
                "streams": [
                    {"codec_type": "video", "width": 3840, "height": 2160, "codec_name": "hevc", "avg_frame_rate": "60/1"},
                    {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000"},
                ]
            }
            expected = {
                "video": {"height": 2160, "fps": 60, "vcodec": "hev1.1.6"},
                "audio": {"acodec": "mp4a.40.2", "format_id": "30280"},
            }
            with mock.patch.object(ck, "probe_media_specs", return_value=probe_data):
                checked, drops = dl.verify_output_specs(path, expected=expected)
            self.assertTrue(checked)
            self.assertEqual(drops, [])

            # Downgrade should be flagged
            low_probe = {
                "streams": [
                    {"codec_type": "video", "width": 1280, "height": 720, "codec_name": "h264", "avg_frame_rate": "30/1"},
                    {"codec_type": "audio", "codec_name": "aac", "sample_rate": "44100"},
                ]
            }
            with mock.patch.object(ck, "probe_media_specs", return_value=low_probe):
                checked, drops = dl.verify_output_specs(path, expected=expected)
            self.assertTrue(checked)
            self.assertGreaterEqual(len(drops), 2)
        finally:
            os.remove(path)


class CookieTests(unittest.TestCase):
    def test_json_to_netscape_flat_and_playwright(self):
        with tempfile.TemporaryDirectory() as td:
            flat = os.path.join(td, "flat.json")
            with open(flat, "w", encoding="utf-8") as fh:
                json.dump({"sessdata": "abc", "bili_jct": "def", "buvid3": "xyz"}, fh)
            lines, err = ck.json_to_netscape_lines(flat)
            self.assertIsNone(err)
            self.assertTrue(any("\tSESSDATA\tabc" in ln for ln in lines))

            pw = os.path.join(td, "pw.json")
            with open(pw, "w", encoding="utf-8") as fh:
                json.dump({"cookies": [{"domain": ".youtube.com", "path": "/", "secure": True, "expires": int(time.time()) + 3600, "name": "SID", "value": "v1"}]}, fh)
            lines2, err2 = ck.json_to_netscape_lines(pw)
            self.assertIsNone(err2)
            self.assertTrue(any("\tSID\tv1" in ln for ln in lines2))

    def test_bilibili_fallback_chain_picks_first_valid(self):
        with tempfile.TemporaryDirectory() as td:
            bad = os.path.join(td, "bad.json")
            good = os.path.join(td, "good.txt")
            with open(bad, "w", encoding="utf-8") as fh:
                json.dump({"sessdata": "expired", "bili_jct": "j"}, fh)
            exp = int(time.time()) + 3600
            with open(good, "w", encoding="utf-8") as fh:
                fh.write(f"# Netscape HTTP Cookie File\n.bilibili.com\tTRUE\t/\tFALSE\t{exp}\tSESSDATA\tgoodval\n")

            def fake_check(path, proxy=None, timeout=12):
                with open(path, encoding="utf-8") as fh:
                    txt = fh.read()
                if "goodval" in txt:
                    return ck.COOKIE_VALID, "ok"
                return ck.COOKIE_INVALID, "expired"

            try:
                with mock.patch.object(ck, "BILI_OWN_ACCOUNT_JSON", bad), \
                     mock.patch.object(ck, "NETSCAPE_FILE", good), \
                     mock.patch.object(ck, "BILI_WHALE_CREDENTIALS", None), \
                     mock.patch.object(ck, "BROWSER_AUTH_BILIBILI_JSON", os.path.join(td, "none.json")), \
                     mock.patch.object(ck, "check_bili_cookie_file", side_effect=fake_check):
                    chosen, label, state = ck.resolve_bilibili_cookie_source(None, proxy="")
                self.assertEqual(state, ck.COOKIE_VALID)
                self.assertIn("cookies_bilibili.txt", label)
                self.assertTrue(os.path.exists(chosen))
                self.assertNotEqual(os.path.abspath(chosen), os.path.abspath(good))
            finally:
                ck.cleanup_tmp_files()

    def test_youtube_snapshot_filters_domains_and_expiry_in_memory(self):
        from yt_dlp.cookies import YoutubeDLCookieJar

        with tempfile.TemporaryDirectory() as td:
            yt_json = os.path.join(td, "youtube.json")
            now = int(time.time())
            with open(yt_json, "w", encoding="utf-8") as fh:
                json.dump({"cookies": [
                    {"domain": domain, "path": "/", "secure": True, "expires": exp, "name": name, "value": "fake"}
                    for domain, exp, name in ((".youtube.com", now + 3600, "SID"),
                                              (".youtube.com", now - 3600, "expired"),
                                              (".youtube.com.example.org", now + 3600, "unrelated"))
                ]}, fh)
            with mock.patch.object(ck, "resolve_browser_auth_json", return_value=yt_json), \
                 mock.patch.object(ck, "cdp_get_all_cookies") as cdp:
                with ck.load_youtube_cookie_snapshot() as snapshot:
                    jar = YoutubeDLCookieJar(snapshot)
                    jar.load()
                    self.assertEqual([(c.domain, c.name) for c in jar], [(".youtube.com", "SID")])
                cdp.assert_not_called()
            self.assertEqual(os.listdir(td), ["youtube.json"])

    def test_youtube_retry_only_for_single_video_without_explicit_auth_or_sensitive_logging(self):
        url = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
        self.assertTrue(dl.can_retry_youtube_auth([url], [url]))
        for options in (["-abatch.txt"], ["--batch-file=batch.txt"], ["--no-cookies"],
                        ["--cookies", "caller.txt"], ["--print-traffic"], ["-J"], ["--print", "cookies"],
                        ["--exec", "exit"]):
            with self.subTest(options=options):
                self.assertFalse(dl.can_retry_youtube_auth([*options, url], [url]))
        self.assertFalse(dl.can_retry_youtube_auth([url], [url, url]))
        for invalid in (f"{url}&list=PL123", f"{url}&list=", "http://youtu.be/jNQXAC9IVRw"):
            self.assertFalse(dl.can_retry_youtube_auth([invalid], [invalid]))

    def test_youtube_runtime_flags_preserve_caller_intent(self):
        with mock.patch.object(dl, "find_node_executable", return_value="C:/node.exe"):
            self.assertEqual(dl.youtube_runtime_args(["--", "video"]),
                             ["--js-runtimes", "node:C:/node.exe", "--", "video"])
            args = ["--no-js-runtimes", "--remote-components", "ejs:github", "video"]
            self.assertEqual(dl.youtube_runtime_args(args), args)


class DownloadFlowTests(unittest.TestCase):
    def test_youtube_signin_retry_runs_once_without_changing_credential_flags(self):
        from io import StringIO

        url = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
        for response, retry in (((1, True), True), ((1, False), False), ((0, False), False)):
            with self.subTest(response=response):
                snapshot = StringIO("# Netscape HTTP Cookie File\n")
                with mock.patch.object(sys, "argv", ["download.py", url]), \
                     mock.patch.object(dl, "run_yt_dlp_api", side_effect=[response, (0, False)]) as execute, \
                     mock.patch.object(ck, "load_youtube_cookie_snapshot", return_value=snapshot) as load:
                    with self.assertRaises(SystemExit) as status:
                        dl.main()
                self.assertEqual(status.exception.code, 0 if retry else response[0])
                self.assertEqual(execute.call_count, 2 if retry else 1)
                self.assertEqual(load.call_count, int(retry))
                self.assertNotIn("youtube_cookiefile", execute.call_args_list[0].kwargs)
                if retry:
                    self.assertIs(execute.call_args_list[1].kwargs["youtube_cookiefile"], snapshot)
                    self.assertTrue(snapshot.closed)
                else:
                    snapshot.close()


class MergePartsAndDanmakuTests(unittest.TestCase):
    def test_danmaku_replace_failure_does_not_delete_source(self):
        with mock.patch.object(danmaku.os, "replace", side_effect=PermissionError), \
             mock.patch.object(danmaku.os, "remove") as remove:
            with self.assertRaises(PermissionError):
                danmaku._replace_into("new.mkv", "old.mkv", tries=1)
            remove.assert_not_called()

    def test_wrapper_flags_parsing(self):
        args, spec = mp.normalize_wrapper_flags(["--parts", "1,3-5", "--merge-parts", "--merge-title", "MySet", "--no-danmaku", "https://x"])
        self.assertEqual(args, ["https://x"])
        self.assertTrue(spec["parts"])
        self.assertEqual(spec["range"], "1,3-5")
        self.assertTrue(spec["merge"])
        self.assertEqual(spec["merge_title"], "MySet")
        self.assertTrue(spec["no_danmaku"])
        self.assertIsNone(spec["error"])

        for bad in (["--parts", "5-3"], ["--parts", "a-b"], ["--parts="], ["--merge-parts", "Z:/no_such_dir"], ["--merge-title"]):
            _, err_spec = mp.normalize_wrapper_flags(bad)
            self.assertIsNotNone(err_spec["error"], f"expected error for {bad}")

    def test_find_part_files_and_signatures(self):
        with tempfile.TemporaryDirectory() as td:
            for name in ("Show.p02.mkv", "Show.p01.mkv", "Show.p01.ass"):
                open(os.path.join(td, name), "wb").close()
            parts, err = mp.find_part_files(td)
            self.assertIsNone(err)
            self.assertEqual([p["index"] for p in parts], [1, 2])

        sig_ok = [
            {"path": "a.mkv", "video": ("h264", 1920, 1080, "yuv420p", "30档(24-49fps)"), "audio": ("aac", 48000, 2)},
            {"path": "b.mkv", "video": ("h264", 1920, 1080, "yuv420p", "30档(24-49fps)"), "audio": ("aac", 48000, 2)},
        ]
        self.assertEqual(mp.compare_stream_signatures(sig_ok), [])
        sig_bad = [sig_ok[0], {**sig_ok[1], "video": ("hevc", 1920, 1080, "yuv420p", "30档(24-49fps)")}]
        self.assertTrue(mp.compare_stream_signatures(sig_bad))

    def test_build_danmaku_args(self):
        cmd1 = dl.build_danmaku_args({"path": "D:/v.mkv", "id": "BV1x_p2", "url": "https://www.bilibili.com/video/BV1x"}, proxy="")
        self.assertIn("--bvid", cmd1)
        self.assertIn("BV1x", cmd1)
        self.assertIn("--page", cmd1)
        self.assertIn("2", cmd1)
        self.assertIn("--proxy=", cmd1)

        cmd2 = dl.build_danmaku_args({"path": "D:/ep.mkv", "id": "ep68540", "url": ""})
        self.assertIn("--ep-id", cmd2)
        self.assertIn("68540", cmd2)

        self.assertIsNone(dl.build_danmaku_args({"path": "D:/a.mp3", "id": "BV1x"}))


class Aria2AndHelpTests(unittest.TestCase):
    def test_youtube_snapshot_aria2_preserves_connections_without_cookie_path(self):
        from io import StringIO

        import yt_dlp
        from yt_dlp.downloader.external import Aria2cFD, get_external_downloader

        with StringIO("# Netscape HTTP Cookie File\n") as snapshot:
            opts = {"cookiefile": snapshot, "external_downloader": {"http": "aria2c", "hls": "wget"}}
            with dl.youtube_snapshot_aria2(opts), yt_dlp.YoutubeDL(opts) as ydl:
                fd_class = get_external_downloader("aria2c")
                self.assertEqual(opts["external_downloader"], {"default": "native", "http": "aria2c", "hls": "native"})
                fake_cdn = {"protocol": "https", "url": "https://test.googlevideo.com/media"}
                with mock.patch.object(Aria2cFD, "available", return_value=True):
                    self.assertTrue(fd_class.can_download(fake_cdn))
                    self.assertFalse(fd_class.can_download({**fake_cdn, "url": "https://www.youtube.com/watch"}))
                    self.assertFalse(fd_class.can_download({**fake_cdn, "url": "https://googlevideo.com.example.org/media"}))
                cmd = fd_class(ydl, opts)._make_cmd("sample.part", fake_cdn)
                self.assertIn("-x16", cmd)
                self.assertFalse(any(arg.startswith("--load-cookies") for arg in cmd))
            self.assertIs(get_external_downloader("aria2c"), Aria2cFD)

    def test_youtube_snapshot_aria2_dispatch_uses_ytdlp_selector(self):
        from yt_dlp.downloader import HlsFD, HttpFD, external, get_suitable_downloader

        registry = getattr(external, "_BY_NAME", None)
        self.assertIsInstance(registry, dict, "yt-dlp private downloader registry _BY_NAME is missing or changed")
        self.assertIs(registry.get("aria2c"), external.Aria2cFD, "yt-dlp private aria2c registration changed")
        for name in ("_write_cookies", "_make_cmd"):
            self.assertTrue(callable(getattr(external.Aria2cFD, name, None)), f"yt-dlp private Aria2cFD.{name} is missing")

        exe = os.path.join(os.path.abspath("aria2 test bin"), "aria2c.exe")
        opts = {"external_downloader": {"http": exe, "https": exe, "m3u8": "wget"}}
        with dl.youtube_snapshot_aria2(opts), \
             mock.patch.object(external, "check_executable", return_value=exe) as executable_check:
            cdn = "https://test.googlevideo.com/media"
            selected = get_suitable_downloader({"protocol": "https", "url": cdn}, opts)
            self.assertIs(selected, registry["aria2c"])
            self.assertIsNot(selected, external.Aria2cFD)
            self.assertEqual(selected.exe, exe)
            for protocol, url, expected in (
                ("https", "https://www.youtube.com/media", HttpFD),
                ("https", "https://googlevideo.com.example.org/media", HttpFD),
                ("http", "http://test.googlevideo.com/media", HttpFD),
                ("m3u8", cdn + ".m3u8", HlsFD),
                ("m3u8_native", cdn + ".m3u8", HlsFD),
            ):
                with self.subTest(protocol=protocol, url=url):
                    self.assertIs(get_suitable_downloader({"protocol": protocol, "url": url}, opts), expected)
            executable_check.assert_called_once_with(exe, ["-v"])
        self.assertIs(registry["aria2c"], external.Aria2cFD)

    def test_aria2_mapping_and_escape_hatch(self):
        with mock.patch.object(dl, "find_aria2_executable", return_value="C:/aria2c.exe"):
            opts = {}
            self.assertEqual(dl.install_aria2_downloader(opts), "C:/aria2c.exe")
            self.assertEqual(opts["external_downloader"], {"http": "C:/aria2c.exe", "https": "C:/aria2c.exe"})

            # Coexists with m3u8:native
            opts2 = {"external_downloader": {"m3u8": "native"}}
            self.assertEqual(dl.install_aria2_downloader(opts2), "C:/aria2c.exe")
            self.assertEqual(opts2["external_downloader"]["m3u8"], "native")

            # Yields to explicit default/http downloader
            opts3 = {"external_downloader": {"default": "ffmpeg"}}
            self.assertIsNone(dl.install_aria2_downloader(opts3))

            with mock.patch.dict(os.environ, {"DSH_ARIA2": "0"}):
                self.assertIsNone(dl.install_aria2_downloader({}))

    def test_help_and_version_clean_exit(self):
        for flag in ("--help", "--version"):
            urls, err = dl.collect_native_urls([flag])
            self.assertIsNone(urls)
            self.assertEqual(err, "__CLEAN_EXIT__")


if __name__ == "__main__":
    unittest.main()

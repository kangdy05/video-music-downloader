import importlib.util
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

SCRIPT = os.path.join(os.path.dirname(__file__), "download.py")
SPEC = importlib.util.spec_from_file_location("download_wrapper", SCRIPT)
WRAPPER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(WRAPPER)


class DownloadWrapperTests(unittest.TestCase):
    def test_playurl_requires_mtdrm_before_network(self):
        base = "https://api.bilibili.com/pgc/player/web/v2/playurl?ep_id=809027"
        for suffix in ("", "&mtdrm_tech_type=", "&mtdrm_tech_type=%20",
                       "&drm_tech_type=1", "&mtdrm_tech_type=1&mtdrm_tech_type=2"):
            with self.subTest(suffix=suffix), \
                 mock.patch.object(WRAPPER.urllib.request, "build_opener") as network:
                with self.assertRaisesRegex(WRAPPER.MissingMtdrmTechTypeError, "MISSING_MTDRM_TECH_TYPE"):
                    WRAPPER._bilibili_api_get(base + suffix)
                network.assert_not_called()

    def test_mtdrm_present_and_non_playback_requests_allowed(self):
        for url in (
            "https://api.bilibili.com/pgc/player/web/v2/playurl?mtdrm_tech_type=1",
            "https://api.bilibili.com/x/player/wbi/playurl?mtdrm_tech_type=0",
            "https://api.bilibili.com/x/web-interface/nav",
            "https://example.com/playurl",
        ):
            with self.subTest(url=url):
                WRAPPER.require_mtdrm_tech_type(url)

    def test_missing_mtdrm_probe_does_not_fall_back(self):
        with mock.patch.object(WRAPPER, "_bilibili_api_get") as network:
            with self.assertRaises(WRAPPER.MissingMtdrmTechTypeError):
                WRAPPER._probe_playurl_quality("BV1test", 123, None)
            network.assert_not_called()

    def test_bilibili_url_id_matches_flat_playlist_entry(self):
        entry = {"webpage_url": "https://www.bilibili.com/video/BV12qBdYzEQH?p=1"}
        self.assertEqual(
            WRAPPER.entry_matches_blocklist(entry, {"BV12qBdYzEQH"}),
            "BV12qBdYzEQH",
        )

    def test_aid_field_matches_av_blocklist(self):
        self.assertEqual(
            WRAPPER.entry_matches_blocklist({"aid": 116588816631835}, {"av116588816631835"}),
            "av116588816631835",
        )

    def test_extractor_scoped_blocklist_does_not_cross_match(self):
        youtube_entry = {"id": "shared", "extractor_key": "Youtube"}
        bili_entry = {"id": "shared", "extractor_key": "BiliBili"}
        self.assertIsNone(WRAPPER.entry_matches_blocklist(youtube_entry, {"bilibili:shared"}))
        self.assertEqual(
            WRAPPER.entry_matches_blocklist(bili_entry, {"bilibili:shared"}),
            "bilibili:shared",
        )

    def test_scoped_bilibili_av_maps_to_scoped_bv(self):
        with mock.patch.object(WRAPPER, "load_blocklist", return_value={"bilibili:av123"}), \
             mock.patch.object(WRAPPER, "bilibili_bvid_for_aid", return_value="BV1test"):
            effective, error = WRAPPER.build_effective_blocklist(
                [], ["https://www.bilibili.com/video/BV1test"])
        self.assertIsNone(error)
        self.assertIn("bilibili:BV1test", effective)

    def test_scoped_direct_bilibili_url_short_circuits_preflight(self):
        with mock.patch.object(WRAPPER, "load_blocklist", return_value={"bilibili:BV12qBdYzEQH"}), \
             mock.patch.object(WRAPPER, "inspect_url_entries") as inspect:
            blocklist, error = WRAPPER.check_blocklist(
                ["https://www.bilibili.com/video/BV12qBdYzEQH"])
        self.assertIsNone(blocklist)
        self.assertEqual(error, "CONTAINS_BLOCKED_ID:BV12qBdYzEQH")
        inspect.assert_not_called()

    def test_cookie_validator_requires_youtube_netscape_row(self):
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as good:
            good.write("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t9999999999\tSID\tx\n")
            good_path = good.name
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as bad:
            bad.write("# Netscape HTTP Cookie File\n.example.com\tTRUE\t/\tTRUE\t9999999999\tSID\tx\n")
            bad_path = bad.name
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as expired:
            expired.write("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t1\tSID\tx\n")
            expired_path = expired.name
        try:
            self.assertTrue(WRAPPER._valid_youtube_cookie_file(good_path))
            self.assertFalse(WRAPPER._valid_youtube_cookie_file(bad_path))
            self.assertFalse(WRAPPER._valid_youtube_cookie_file(expired_path))
        finally:
            os.remove(good_path)
            os.remove(bad_path)
            os.remove(expired_path)

    def test_streaming_cookie_refresh_is_process_local(self):
        fake_output = "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t9999999999\tSID\tx\n"

        def fake_run(command, **kwargs):
            output_path = command[command.index("--output") + 1]
            with open(output_path, "w", encoding="utf-8") as file:
                file.write(fake_output)
            return mock.Mock(returncode=0, stdout="ok", stderr="")

        with mock.patch.object(WRAPPER.subprocess, "run", side_effect=fake_run):
            cookie_path = WRAPPER.refresh_youtube_cookies()
        try:
            self.assertIsNotNone(cookie_path)
            self.assertEqual(os.path.dirname(os.path.abspath(cookie_path)), tempfile.gettempdir())
            self.assertTrue(os.path.basename(cookie_path).startswith("youtube_cookie_"))
            self.assertTrue(os.path.exists(cookie_path))
        finally:
            WRAPPER._cleanup_tmp_files()
        self.assertFalse(os.path.exists(cookie_path))

    def test_direct_blocked_av_short_circuits_before_preflight(self):
        with mock.patch.object(WRAPPER, "inspect_url_entries") as inspect:
            blocklist, error = WRAPPER.check_blocklist(["https://www.bilibili.com/video/AV116588816631835"])
        self.assertIsNone(blocklist)
        self.assertEqual(error, "CONTAINS_BLOCKED_ID:av116588816631835")
        inspect.assert_not_called()

    def test_final_guard_aborts_on_resolved_blocked_entry(self):
        guard = WRAPPER.make_final_blocklist_filter({"BV12qBdYzEQH"})
        with self.assertRaises(Exception) as raised:
            guard({"webpage_url": "https://www.bilibili.com/video/BV12qBdYzEQH"})
        self.assertIn("Final entry guard rejected", str(raised.exception))

    def test_final_guard_preserves_user_filter_after_safety_check(self):
        calls = []

        def user_filter(info_dict, incomplete=False):
            calls.append((info_dict["id"], incomplete))
            return "user-skip"

        guard = WRAPPER.make_final_blocklist_filter({"BV12qBdYzEQH"}, user_filter)
        self.assertEqual(guard({"id": "allowed"}), "user-skip")
        self.assertEqual(calls, [("allowed", False)])
        with self.assertRaises(Exception):
            guard({"webpage_url": "https://www.bilibili.com/video/BV12qBdYzEQH"})
        self.assertEqual(calls, [("allowed", False)])

    def test_global_preflight_budget_is_shared_across_children(self):
        budget = {"entries": 3, "processes": 2, "bytes": 100, "deadline": float("inf")}
        first = WRAPPER._consume_preflight(budget, "entries", 2)
        second = WRAPPER._consume_preflight(budget, "entries", 2)
        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(budget["entries"], 1)

    def test_native_input_parser_keeps_search_url(self):
        urls, error = WRAPPER.collect_native_urls(["ytsearch1:lofi music"])
        self.assertIsNone(error)
        self.assertEqual(urls, ["ytsearch1:lofi music"])

    def test_native_input_parser_rejects_stdin_explicitly(self):
        urls, error = WRAPPER.collect_native_urls(["-"])
        self.assertIsNone(urls)
        self.assertEqual(error, "STDIN_INPUT_UNSUPPORTED_BY_API_WRAPPER")

    def test_missing_blocklist_is_optional_unless_strict_mode_enabled(self):
        with mock.patch.object(WRAPPER.os.path, "exists", return_value=False):
            with mock.patch.dict(WRAPPER.os.environ, {}, clear=False):
                WRAPPER.os.environ.pop("VIDEO_DOWNLOADER_REQUIRE_BLOCKLIST", None)
                self.assertEqual(WRAPPER.load_blocklist(), set())
            with mock.patch.dict(WRAPPER.os.environ, {"VIDEO_DOWNLOADER_REQUIRE_BLOCKLIST": "1"}, clear=False):
                self.assertEqual(WRAPPER.load_blocklist(), {"__FAIL_CLOSED_ALL__"})

    def test_preflight_eof_waits_for_normal_exit_without_tree_kill(self):
        class EofOutput:
            def readline(self):
                return ""

            def close(self):
                pass

        class ExitingProcess:
            pid = 999998
            returncode = None

            def __init__(self):
                self.stdout = EofOutput()

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                self.returncode = 0
                return 0

        process = ExitingProcess()
        budget = {"entries": 10, "processes": 1, "bytes": 1024, "deadline": time.monotonic() + 1}
        with mock.patch.object(WRAPPER.subprocess, "Popen", return_value=process):
            with mock.patch.object(WRAPPER, "_kill_process_tree") as kill_tree:
                state, detail = WRAPPER.inspect_url_entries("https://example.invalid", set(), [], budget=budget)
        self.assertEqual((state, detail), ("ERROR", "PREFLIGHT_EMPTY_RESULT"))
        kill_tree.assert_not_called()


    def test_preflight_deadline_does_not_depend_on_child_output(self):
        class BlockingOutput:
            def __init__(self):
                self.release = threading.Event()

            def readline(self):
                self.release.wait()
                return ""

            def close(self):
                self.release.set()

        class SilentProcess:
            pid = 999999
            returncode = None

            def __init__(self):
                self.stdout = BlockingOutput()

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                self.returncode = -9
                return self.returncode

            def kill(self):
                self.returncode = -9
                self.stdout.release.set()

        process = SilentProcess()
        budget = {"entries": 10, "processes": 1, "bytes": 1024, "deadline": time.monotonic() + 0.15}
        with mock.patch.object(WRAPPER.subprocess, "Popen", return_value=process), \
             mock.patch.object(WRAPPER, "_kill_process_tree", side_effect=lambda *_: process.kill()):
            start = time.monotonic()
            state, detail = WRAPPER.inspect_url_entries("https://example.invalid", set(), [], budget=budget)
        self.assertEqual((state, detail), ("ERROR", "PREFLIGHT_TOTAL_TIME_EXCEEDED"))
        self.assertLess(time.monotonic() - start, 1.0)

    def test_find_node_executable_finds_path(self):
        node = WRAPPER.find_node_executable()
        self.assertIsNotNone(node)
        self.assertTrue(os.path.isfile(node))

    def test_audit_context_args_forwards_js_runtimes_and_remote_components(self):
        args = ["--js-runtimes", "node", "--remote-components", "ejs:github", "https://example.com"]
        forwarded = WRAPPER.audit_context_args(args)
        self.assertIn("--js-runtimes", forwarded)
        self.assertIn("node", forwarded)
        self.assertIn("--remote-components", forwarded)
        self.assertIn("ejs:github", forwarded)

    def test_youtube_cookie_refresh_falls_back_to_browser_auth(self):
        fake_json_data = {
            "cookies": [
                {
                    "name": "SID",
                    "value": "fake_sid_value",
                    "domain": ".youtube.com",
                    "path": "/",
                    "expires": 9999999999,
                    "secure": True,
                }
            ]
        }
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as json_file:
            import json
            json.dump(fake_json_data, json_file)
            json_path = json_file.name

        try:
            with mock.patch.object(WRAPPER.subprocess, "run", side_effect=OSError("CDP port closed")), \
                 mock.patch.object(WRAPPER, "BROWSER_AUTH_YOUTUBE_JSON", json_path):
                cookie_path = WRAPPER.refresh_youtube_cookies()
            self.assertIsNotNone(cookie_path)
            self.assertTrue(os.path.exists(cookie_path))
            self.assertTrue(os.path.basename(cookie_path).startswith("youtube_cookie_"))
            self.assertTrue(WRAPPER._valid_youtube_cookie_file(cookie_path))
        finally:
            WRAPPER._cleanup_tmp_files()
            if os.path.exists(json_path):
                os.remove(json_path)
            if cookie_path and os.path.exists(cookie_path):
                os.remove(cookie_path)


if __name__ == "__main__":
    unittest.main()

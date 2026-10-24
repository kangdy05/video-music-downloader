#!/usr/bin/env python3
"""
yt-dlp wrapper with:
  - Automatic Bilibili Cookie injection & sandbox PermissionError avoidance (secure NamedTemporaryFile)
  - Dual-track Bilibili format scoring (HDR/Dolby Vision/4K/8K Video + Hi-Res FLAC/Dolby Atmos Audio)
  - Default MKV container output for lossless audio & HDR compatibility
  - yt-dlp API execution with stderr status output and final-entry safety checks
  - Automatic YouTube cookie refresh via Chrome CDP on auth failure
  - Strict Blocklist enforcement: Canonical ID extraction, Fail-closed stdin/batch rejection, and Playlist Entry Inspection
Usage: python download.py <yt-dlp args...>
"""

import sys, os, subprocess, re, json, shutil, tempfile, atexit, ctypes
from ctypes import wintypes
from urllib.parse import urlparse
import urllib.request

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

YTDLP = r"C:\Users\kangdy\.dsh\binaries\python\versions\3.13.12\Scripts\yt-dlp.exe"
COOKIE_DIR = os.path.dirname(os.path.abspath(__file__))
SKILL_DIR = os.path.dirname(COOKIE_DIR)
CDP_SCRIPT = os.path.join(COOKIE_DIR, "cdp_cookies.py")
COOKIE_FILE_BILIBILI = os.path.join(COOKIE_DIR, "cookies_bilibili.txt")
BLOCKLIST_FILE = os.path.join(COOKIE_DIR, "blocklist.txt")
PYTHON = r"C:\Users\kangdy\.dsh\binaries\python\versions\3.13.12\python.exe"
FFMPEG_LOC = r"C:\Users\kangdy\.dsh\binaries\ffmpeg"

AUTH_FAIL_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"Sign in to confirm",
        r"cookies are no longer valid",
        r"confirm you['\u2019]?re not a bot",
        r"HTTP Error 403",
    ]
]

# Track temporary files for reliable process-level cleanup
_ACTIVE_TMP_FILES = set()


def _cleanup_tmp_files():
    for f in list(_ACTIVE_TMP_FILES):
        if f and os.path.exists(f):
            try:
                os.remove(f)
            except OSError:
                pass
    _ACTIVE_TMP_FILES.clear()


atexit.register(_cleanup_tmp_files)


def parse_flag(args: list[str], flag_names: tuple[str, ...]) -> tuple[int | None, str | None, bool]:
    """Find the LAST occurrence of a flag before '--'.
    Returns (flag_index, flag_value, is_equals_syntax).
    Accurately avoids treating an adjacent flag (starting with '-') as a value."""
    last_idx, last_val, is_eq = None, None, False
    for i, a in enumerate(args):
        if a == "--":
            break
        for f in flag_names:
            if a == f:
                if i + 1 < len(args) and not args[i + 1].startswith("-"):
                    last_idx, last_val, is_eq = i, args[i + 1], False
                else:
                    last_idx, last_val, is_eq = i, None, False
            elif a.startswith(f + "="):
                last_idx, last_val, is_eq = i, a.split("=", 1)[1], True
    return last_idx, last_val, is_eq


def remove_flag(args: list[str], idx: int, is_eq: bool, has_val: bool):
    """Safely remove a flag and its separate value if present."""
    if is_eq or not has_val:
        args.pop(idx)
    else:
        args.pop(idx + 1)
        args.pop(idx)


def load_blocklist() -> set[str]:
    """Load blocked IDs; missing file is optional unless strict mode is set."""
    if not os.path.exists(BLOCKLIST_FILE):
        if os.environ.get("VIDEO_DOWNLOADER_REQUIRE_BLOCKLIST") == "1":
            print("[blocklist] 黑名单文件缺失，严格模式拒绝所有下载", file=sys.stderr)
            return {"__FAIL_CLOSED_ALL__"}
        return set()
    try:
        with open(BLOCKLIST_FILE, "r", encoding="utf-8-sig") as f:
            blocked = set()
            for line in f:
                s = line.strip()
                if s and not s.startswith("#"):
                    blocked.add(s)
            return blocked
    except Exception as e:
        print(f"[blocklist] 错误：无法读取黑名单文件 ({e})，为确保安全拒绝所有下载", file=sys.stderr)
        return {"__FAIL_CLOSED_ALL__"}


def find_node_executable() -> str | None:
    """Locate a usable Node.js binary for solving YouTube JavaScript challenges."""
    node_path = shutil.which("node")
    if node_path and os.path.isfile(node_path):
        return node_path
    common_paths = [
        r"C:\Program Files\nodejs\node.exe",
        r"C:\Program Files (x86)\nodejs\node.exe",
        os.path.expandvars(r"%APPDATA%\npm\node.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\node\node.exe"),
    ]
    for p in common_paths:
        if os.path.isfile(p):
            return p
    return None


def expand_short_url(url: str, proxy: str | None = None) -> str | None:
    """Resolve redirect for b23.tv or youtu.be. Returns resolved URL or None on failure."""
    try:
        u = urlparse(url)
        host = (u.hostname or "").lower()
        if host in ("b23.tv", "www.b23.tv"):
            handlers = []
            if proxy:
                handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
            opener = urllib.request.build_opener(*handlers)
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with opener.open(req, timeout=8) as resp:
                return resp.geturl()
    except Exception:
        return None
    return url


def extract_video_id(url: str, proxy: str | None = None) -> tuple[str | None, str | None]:
    """Extract (canonical_id, extractor_type).
    Returns (None, None) if not an identifiable media URL."""
    try:
        u_init = urlparse(url)
        host_init = (u_init.hostname or "").lower()
        resolved = url
        if host_init in ("b23.tv", "www.b23.tv"):
            r = expand_short_url(url, proxy)
            if not r:
                return ("__UNRESOLVED_SHORT_URL__", "bilibili")
            resolved = r

        u = urlparse(resolved)
        path = u.path
        host = (u.hostname or "").lower()

        # Bilibili
        if host == "bilibili.com" or host.endswith(".bilibili.com"):
            m_bv = re.search(r"/(BV[0-9a-zA-Z]+)", path)
            if m_bv:
                return (m_bv.group(1), "bilibili")
            m_av = re.search(r"/(av\d+)", path, re.IGNORECASE)
            if m_av:
                return (m_av.group(1).lower(), "bilibili")

        # YouTube
        if host == "youtu.be":
            parts = [p for p in path.split("/") if p]
            if parts:
                return (parts[0], "youtube")
        if host == "youtube.com" or host.endswith(".youtube.com"):
            for prefix in ("/embed/", "/shorts/", "/live/"):
                if path.startswith(prefix):
                    parts = [p for p in path[len(prefix):].split("/") if p]
                    if parts:
                        return (parts[0], "youtube")
            m_yt = re.search(r"(?:^|&)v=([^&]+)", u.query)
            if m_yt:
                return (m_yt.group(1), "youtube")
    except Exception:
        pass
    return (None, None)


def _normalized_blocklist(blocklist: set[str]) -> tuple[set[str], set[str], dict[str, set[str]]]:
    """Return legacy IDs plus optional extractor-scoped IDs."""
    exact, av_ids = set(), set()
    scoped = {"bilibili": set(), "youtube": set()}
    for entry in blocklist:
        prefix, separator, value = entry.partition(":")
        if separator and prefix.lower() in scoped and value:
            scoped[prefix.lower()].add(value.lower())
        elif entry.lower().startswith("av"):
            av_ids.add(entry.lower())
        else:
            exact.add(entry)
    return exact, av_ids, scoped


def bilibili_bvid_for_aid(aid: str, proxy: str | None = None) -> str | None:
    """Resolve an AV ID to its BV ID through Bilibili's public view API."""
    if not aid.lower().startswith("av") or not aid[2:].isdigit():
        return None
    api_url = f"https://api.bilibili.com/x/web-interface/view?aid={aid[2:]}"
    try:
        handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []
        opener = urllib.request.build_opener(*handlers)
        request = urllib.request.Request(api_url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"})
        with opener.open(request, timeout=12) as response:
            payload = json.loads(response.read().decode("utf-8"))
        bvid = payload.get("data", {}).get("bvid") if payload.get("code") == 0 else None
        return str(bvid) if isinstance(bvid, str) and bvid.startswith("BV") else None
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None


def entry_matches_blocklist(entry: dict, blocklist: set[str]) -> str | None:
    """Compare stable yt-dlp fields and Bilibili URL IDs against blocklist."""
    exact, av_ids, scoped = _normalized_blocklist(blocklist)
    extractor = str(entry.get("extractor_key") or entry.get("extractor") or "").lower()
    if "bili" in extractor:
        extractor = "bilibili"
    elif "youtube" in extractor:
        extractor = "youtube"
    else:
        extractor = ""
    identifiers = []
    for key in ("id", "display_id", "bvid", "webpage_url_basename"):
        value = entry.get(key)
        if value is not None:
            identifiers.append(str(value))
    for key in ("aid", "avid"):
        value = entry.get(key)
        if value is not None:
            identifiers.append(f"av{value}")
    # Flat Bilibili entries can omit aid/bvid but retain their canonical BV URL.
    for key in ("webpage_url", "original_url", "url"):
        value = entry.get(key)
        if value:
            extracted, url_extractor = extract_video_id(str(value))
            if extracted and url_extractor == "bilibili":
                identifiers.append(extracted)
                extractor = extractor or url_extractor

    for identifier in identifiers:
        normalized = identifier.lower()
        if identifier in exact or normalized in av_ids:
            return identifier
        if extractor and normalized in scoped[extractor]:
            return f"{extractor}:{identifier}"
    return None


def _read_batch_urls(path: str) -> tuple[list[str] | None, str | None]:
    """Read an auditable batch file. Only URL lines are accepted under a blocklist."""
    if path == "-":
        return None, "STDIN_BATCH_UNAUDITABLE_UNDER_BLOCKLIST"
    if not os.path.isfile(path):
        return None, f"BATCH_FILE_NOT_FOUND_OR_NOT_REGULAR:{path}"
    try:
        with open(path, "r", encoding="utf-8-sig", errors="strict") as file:
            urls = []
            for line_number, raw in enumerate(file, 1):
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if not (line.startswith("http://") or line.startswith("https://")):
                    return None, f"BATCH_LINE_UNAUDITABLE:{path}:{line_number}"
                urls.append(line)
            return urls, None
    except (OSError, UnicodeError) as exc:
        return None, f"BATCH_FILE_UNREADABLE:{path}:{exc}"


def collect_native_urls(args: list[str]) -> tuple[list[str] | None, str | None]:
    """Parse native direct URLs without imposing blocklist-only URL policy."""
    try:
        import yt_dlp
        parsed = yt_dlp.parse_options(["--ignore-config"] + args)
    except SystemExit:
        return None, "YTDLP_ARGUMENT_PARSE_FAILED"
    except Exception as exc:
        return None, f"YTDLP_ARGUMENT_PARSE_FAILED:{exc}"
    # The final API executor snapshots batch-file inputs separately. Stdin is
    # intentionally rejected because it cannot be replayed after parsing.
    if any(item == "-" for item in parsed.urls):
        return None, "STDIN_INPUT_UNSUPPORTED_BY_API_WRAPPER"
    if not parsed.urls:
        return None, "NO_INPUT_URLS"
    return list(parsed.urls), None


def collect_auditable_urls(args: list[str]) -> tuple[list[str] | None, str | None]:
    """Use yt-dlp's own parser, then expand only auditable batch files.

    Delegating option parsing eliminates the incomplete hand-maintained list of
    options with values.  Blocklist mode deliberately supports HTTP(S) URLs
    only: search pseudo-URLs and other input schemes cannot be safely audited.
    """
    try:
        import yt_dlp
        _, opts, parsed_inputs = yt_dlp.parseOpts(["--ignore-config"] + args, ignore_config_files=True)
    except SystemExit:
        return None, "YTDLP_ARGUMENT_PARSE_FAILED"
    except Exception as exc:
        return None, f"YTDLP_ARGUMENT_PARSE_FAILED:{exc}"

    urls = []
    batchfile = getattr(opts, "batchfile", None)
    if batchfile:
        batch_urls, error = _read_batch_urls(str(batchfile))
        if error:
            return None, error
        urls.extend(batch_urls)

    for item in parsed_inputs:
        if item == "-":
            return None, "STDIN_INPUT_UNAUDITABLE_UNDER_BLOCKLIST"
        if item.startswith("http://") or item.startswith("https://"):
            urls.append(item)
        else:
            return None, f"POSITIONAL_INPUT_UNAUDITABLE:{item}"
    return urls, None


def audit_context_args(args: list[str]) -> list[str]:
    """Forward authentication/network context, never user playlist limiting rules."""
    context = []
    forwarded = ("--cookies", "--proxy", "--referer", "--add-header", "--user-agent",
                 "--extractor-args", "--impersonate", "--js-runtimes", "--remote-components")
    i = 0
    while i < len(args):
        token = args[i]
        if token == "--":
            break
        if token in forwarded and i + 1 < len(args):
            context.extend([token, args[i + 1]])
            i += 2
            continue
        if any(token.startswith(flag + "=") for flag in forwarded):
            context.append(token)
        i += 1
    return context


PREFLIGHT_MAX_ENTRIES = 5000
PREFLIGHT_MAX_PROCESSES = 100
PREFLIGHT_MAX_BYTES = 16 * 1024 * 1024
PREFLIGHT_MAX_SECONDS = 180
PREFLIGHT_CLEANUP_MAX_SECONDS = 2

# The Job Object is created only on Windows. Closing a job configured with
# KILL_ON_JOB_CLOSE ends the worker and every inherited descendant safely.
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

class _JobBasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]

class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]

class _JobExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobBasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def new_preflight_budget() -> dict:
    """One shared resource budget for the entire recursive audit tree."""
    return {
        "entries": PREFLIGHT_MAX_ENTRIES,
        "processes": PREFLIGHT_MAX_PROCESSES,
        "bytes": PREFLIGHT_MAX_BYTES,
        "deadline": __import__("time").monotonic() + PREFLIGHT_MAX_SECONDS,
    }


def _consume_preflight(budget: dict, field: str, amount: int = 1) -> bool:
    if budget[field] < amount:
        return False
    budget[field] -= amount
    return True


def _windows_kernel32():
    """Return a correctly typed Kernel32 binding, or None when unavailable."""
    if os.name != "nt":
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        kernel32.CreateJobObjectW.restype = handle
        kernel32.SetInformationJobObject.argtypes = (
            handle, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = handle
        kernel32.AssignProcessToJobObject.argtypes = (handle, handle)
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (handle,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        return kernel32
    except (AttributeError, OSError):
        return None


def _assign_preflight_job(process):
    """Bind Windows preflight descendants to a kill-on-close Job Object."""
    kernel32 = _windows_kernel32()
    if kernel32 is None:
        return None
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _JobExtendedLimitInformation()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(
        job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
        ctypes.byref(info), ctypes.sizeof(info),
    ):
        kernel32.CloseHandle(job)
        return None
    handle = kernel32.OpenProcess(0x0001 | 0x0100, False, process.pid)
    if not handle:
        kernel32.CloseHandle(job)
        return None
    try:
        if not kernel32.AssignProcessToJobObject(job, handle):
            kernel32.CloseHandle(job)
            return None
    finally:
        kernel32.CloseHandle(handle)
    return job


def _close_preflight_job(job) -> None:
    kernel32 = _windows_kernel32()
    if job and kernel32 is not None:
        kernel32.CloseHandle(job)


def _wait_preflight_process(process, deadline: float) -> bool:
    """Wait only within the supplied deadline; True means process exited."""
    remaining = deadline - __import__("time").monotonic()
    if remaining <= 0:
        return process.poll() is not None
    try:
        process.wait(timeout=min(PREFLIGHT_CLEANUP_MAX_SECONDS, remaining))
        return True
    except subprocess.TimeoutExpired:
        return False


def _kill_process_tree(process, deadline: float, job=None) -> None:
    """End an abnormal preflight tree within a small, independent cleanup cap."""
    import time
    cleanup_deadline = max(deadline, time.monotonic() + PREFLIGHT_CLEANUP_MAX_SECONDS)
    if job:
        # Closing this handle terminates all active job members atomically,
        # avoiding PID reuse and direct-child-only cleanup races.
        _close_preflight_job(job)
        job = None
    elif process.poll() is None:
        remaining = max(0.1, min(PREFLIGHT_CLEANUP_MAX_SECONDS, cleanup_deadline - time.monotonic()))
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=remaining, check=False,
                )
            else:
                process.kill()
        except (OSError, subprocess.TimeoutExpired):
            try:
                process.kill()
            except OSError:
                pass
    _wait_preflight_process(process, cleanup_deadline)


def inspect_url_entries(
    url: str,
    blocklist: set[str],
    context_args: list[str],
    visited: set[str] | None = None,
    depth: int = 0,
    budget: dict | None = None,
) -> tuple[str, str | None]:
    """Strict recursive preflight with a request-wide, independently timed budget."""
    import time
    import queue
    import threading

    if depth > 8:
        return "ERROR", "PREFLIGHT_NESTING_DEPTH_EXCEEDED"
    budget = budget if budget is not None else new_preflight_budget()
    if time.monotonic() >= budget["deadline"]:
        return "ERROR", "PREFLIGHT_TOTAL_TIME_EXCEEDED"
    if not _consume_preflight(budget, "processes"):
        return "ERROR", "PREFLIGHT_PROCESS_BUDGET_EXCEEDED"

    visited = visited if visited is not None else set()
    if url in visited:
        return "ERROR", "PREFLIGHT_PLAYLIST_CYCLE"
    visited.add(url)

    cmd = [YTDLP, "--ignore-config", "--flat-playlist", "-j", "--no-warnings"]
    cmd.extend(context_args)
    cmd.append(url)
    try:
        process = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            encoding="utf-8", errors="replace", bufsize=1,
        )
    except OSError as exc:
        return "ERROR", f"PREFLIGHT_EXECUTION_ERROR:{exc}"

    job = _assign_preflight_job(process)
    events = queue.Queue(maxsize=128)
    reader_done = threading.Event()
    reader_stop = threading.Event()

    def emit_event(event) -> bool:
        """Bound reader handoff so shutdown cannot stall on a full queue."""
        while not reader_stop.is_set():
            try:
                events.put(event, timeout=0.1)
                return True
            except queue.Full:
                continue
        return False

    def read_output():
        try:
            for raw_line in iter(process.stdout.readline, ""):
                if not emit_event(("line", raw_line)):
                    return
            emit_event(("eof", None))
        except Exception as exc:
            emit_event(("reader_error", str(exc)))
        finally:
            reader_done.set()

    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    child_urls = []
    diagnostics = []
    saw_entry = False
    outcome = None
    normal_eof = False
    try:
        while outcome is None:
            remaining = budget["deadline"] - time.monotonic()
            if remaining <= 0:
                outcome = ("ERROR", "PREFLIGHT_TOTAL_TIME_EXCEEDED")
                break
            try:
                kind, payload = events.get(timeout=min(0.5, remaining))
            except queue.Empty:
                if process.poll() is not None and reader_done.is_set():
                    break
                continue
            if kind == "eof":
                normal_eof = True
                break
            if kind == "reader_error":
                outcome = ("ERROR", f"PREFLIGHT_READER_ERROR:{payload}")
                break

            raw_line = payload
            line_bytes = len(raw_line.encode("utf-8", "replace"))
            if not _consume_preflight(budget, "bytes", line_bytes):
                outcome = ("ERROR", "PREFLIGHT_OUTPUT_BUDGET_EXCEEDED")
                break
            line = raw_line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                diagnostics.append(line)
                continue
            saw_entry = True
            if not _consume_preflight(budget, "entries"):
                outcome = ("ERROR", "PREFLIGHT_ENTRY_BUDGET_EXCEEDED")
                break
            blocked_id = entry_matches_blocklist(entry, blocklist)
            if blocked_id:
                outcome = ("BLOCKED", blocked_id)
                break
            child_url = entry.get("webpage_url") or entry.get("url")
            entry_type = str(entry.get("_type", ""))
            if entry.get("playlist_webpage_url") and entry.get("extractor_key") == "BiliBili":
                continue
            child_id, child_extractor = extract_video_id(str(child_url)) if child_url else (None, None)
            is_concrete_video = child_id is not None and child_extractor in ("bilibili", "youtube")
            if child_url and entry_type in ("playlist", "url", "url_transparent") and not is_concrete_video:
                child_urls.append(str(child_url))
    finally:
        reader_stop.set()
        # EOF is not proof that the process has exited. Allow a normal exit
        # within the remaining request budget before forceful cancellation.
        exited = normal_eof and outcome is None and _wait_preflight_process(process, budget["deadline"])
        if not exited:
            _kill_process_tree(process, budget["deadline"], job)
            job = None
        else:
            _close_preflight_job(job)
            job = None
        reader.join(timeout=PREFLIGHT_CLEANUP_MAX_SECONDS)
        try:
            process.stdout.close()
        except OSError:
            pass

    if outcome is not None:
        return outcome
    if time.monotonic() >= budget["deadline"]:
        return "ERROR", "PREFLIGHT_TOTAL_TIME_EXCEEDED"
    if process.returncode != 0:
        detail = (" ".join(diagnostics) or "yt-dlp returned non-zero").strip()[:240]
        if is_auth_failure(detail):
            return "AUTH_ERROR", detail
        return "ERROR", f"PREFLIGHT_FAILED:{detail}"
    if not saw_entry:
        if diagnostics:
            return "ERROR", f"PREFLIGHT_NON_JSON_OUTPUT:{diagnostics[0][:160]}"
        return "ERROR", "PREFLIGHT_EMPTY_RESULT"

    for child_url in child_urls:
        state, detail = inspect_url_entries(child_url, blocklist, context_args, visited, depth + 1, budget)
        if state != "PASS":
            return state, detail
    return "PASS", None

def build_effective_blocklist(args: list[str], candidates: list[str]) -> tuple[set[str] | None, str | None]:
    """Build an AV/BV-complete blocklist for both preflight and final guard."""
    blocklist = load_blocklist()
    if not blocklist:
        return set(), None
    if "__FAIL_CLOSED_ALL__" in blocklist:
        return None, "BLOCKLIST_FILE_UNREADABLE"

    _, proxy, _ = parse_flag(args, ("--proxy",))
    _, av_ids, scoped = _normalized_blocklist(blocklist)
    has_bilibili_candidate = any(is_bilibili_url(candidate) for candidate in candidates)
    mapped_bvids = set()
    bvid_scoped_avs = {entry for entry in scoped["bilibili"] if entry.startswith("av")}
    if has_bilibili_candidate and (av_ids or bvid_scoped_avs):
        for av_id in av_ids | bvid_scoped_avs:
            bvid = bilibili_bvid_for_aid(av_id, proxy)
            if not bvid:
                return None, f"PREFLIGHT_AV_TO_BV_MAPPING_FAILED:{av_id}"
            mapped_bvids.add(bvid if av_id in av_ids else f"bilibili:{bvid}")
    return blocklist | mapped_bvids, None


def check_blocklist(args: list[str]) -> tuple[set[str] | None, str | None]:
    """Audit all inputs and return an effective final-download guard set."""
    candidates, input_error = collect_auditable_urls(args)
    if input_error:
        return None, input_error
    if not candidates:
        return None, "NO_AUDITABLE_URLS"

    effective_blocklist, setup_error = build_effective_blocklist(args, candidates)
    if setup_error:
        return None, setup_error
    if not effective_blocklist:
        return set(), None

    exact, av_ids, scoped = _normalized_blocklist(effective_blocklist)
    _, proxy, _ = parse_flag(args, ("--proxy",))
    context = audit_context_args(args)
    request_budget = new_preflight_budget()
    for candidate in candidates:
        direct_id, direct_extractor = extract_video_id(candidate, proxy)
        if direct_id == "__UNRESOLVED_SHORT_URL__":
            return None, f"UNRESOLVABLE_SHORT_URL:{candidate}"
        if direct_id and (
            direct_id in exact
            or direct_id.lower() in av_ids
            or (direct_extractor in scoped and direct_id.lower() in scoped[direct_extractor])
        ):
            return None, f"CONTAINS_BLOCKED_ID:{direct_id}"

        state, detail = inspect_url_entries(candidate, effective_blocklist, context, budget=request_budget)
        if state == "BLOCKED":
            return None, f"CONTAINS_BLOCKED_ID:{detail}"
        if state == "AUTH_ERROR" and is_youtube_url(candidate):
            print("[preflight] YouTube authentication required; refreshing cookies once...", flush=True)
            refreshed_cookie = refresh_youtube_cookies()
            if not refreshed_cookie:
                return None, "PREFLIGHT_YOUTUBE_COOKIE_REFRESH_FAILED"
            filtered = []
            skip_cookie_value = False
            for arg in context:
                if skip_cookie_value:
                    skip_cookie_value = False
                    continue
                if arg == "--cookies":
                    skip_cookie_value = True
                    continue
                if arg.startswith("--cookies="):
                    continue
                filtered.append(arg)
            filtered.extend(["--cookies", refreshed_cookie])
            state, detail = inspect_url_entries(candidate, effective_blocklist, filtered, budget=request_budget)
            if state == "PASS":
                cookie_idx, cookie_val, is_eq = parse_flag(args, ("--cookies",))
                if cookie_idx is not None:
                    if is_eq:
                        args[cookie_idx] = f"--cookies={refreshed_cookie}"
                    elif cookie_val:
                        args[cookie_idx + 1] = refreshed_cookie
                    else:
                        args[cookie_idx] = f"--cookies={refreshed_cookie}"
                else:
                    args.extend(["--cookies", refreshed_cookie])
                context = filtered
                continue
        if state == "AUTH_ERROR":
            return None, "PREFLIGHT_AUTHENTICATION_FAILED"
        if state == "ERROR":
            return None, detail
    return effective_blocklist, None


def make_final_blocklist_filter(blocklist: set[str], user_filter=None):
    """Compose a non-bypassable blocklist guard with the user's filter."""
    from yt_dlp.utils import DownloadCancelled

    def final_filter(info_dict, *, incomplete=False):
        # Security enforcement is always evaluated before user filter logic.
        if not incomplete and blocklist:
            blocked_id = entry_matches_blocklist(info_dict, blocklist)
            if blocked_id:
                raise DownloadCancelled(f"[BLOCKED] Final entry guard rejected: {blocked_id}")
        if user_filter is not None:
            return user_filter(info_dict, incomplete=incomplete)
        return None

    return final_filter


def is_domain_match(host: str | None, root_domain: str, exact_hosts: tuple = ()) -> bool:
    if not host:
        return False
    h = host.lower()
    if h in exact_hosts:
        return True
    return h == root_domain or h.endswith("." + root_domain)


def is_bilibili_url(url: str) -> bool:
    try:
        h = urlparse(url).hostname
        return is_domain_match(h, "bilibili.com", ("b23.tv", "www.b23.tv"))
    except Exception:
        return False


def is_youtube_url(url: str) -> bool:
    try:
        h = urlparse(url).hostname
        return is_domain_match(h, "youtube.com", ("youtu.be", "www.youtu.be"))
    except Exception:
        return False


def find_all_urls(args: list[str]) -> list[str]:
    """Compatibility wrapper over the shared auditable-input parser."""
    urls, error = collect_auditable_urls(args)
    return urls if not error and urls else []


def is_bilibili_request(args: list[str]) -> bool:
    return any(is_bilibili_url(u) for u in find_all_urls(args))


def is_youtube_request(args: list[str]) -> bool:
    return any(is_youtube_url(u) for u in find_all_urls(args))


def is_audio_request(args: list[str]) -> bool:
    _, f_val, _ = parse_flag(args, ("-f", "--format"))
    if f_val and (f_val.startswith("bestaudio") or f_val.startswith("ba")):
        return True
    for a in args:
        if a == "--":
            break
        if a in ("-x", "--extract-audio"):
            return True
    return False


def get_safe_cookie_copy(src_path: str) -> str | None:
    """Create a secure unique temporary copy of cookies to prevent sandbox PermissionError.
    If creation fails, clean up and return None (never fall back to read-only src)."""
    if not os.path.exists(src_path):
        return None
    dst = None
    try:
        fd, dst = tempfile.mkstemp(prefix="bili_cookie_", suffix=".txt")
        os.close(fd)
        shutil.copyfile(src_path, dst)
        _ACTIVE_TMP_FILES.add(dst)
        return dst
    except Exception as e:
        if dst and os.path.exists(dst):
            try:
                os.remove(dst)
            except OSError:
                pass
        print(f"[cookie] 警告：无法创建安全 Cookie 临时文件 ({e})", file=sys.stderr)
        return None


def safe_float(val, default=0.0) -> float:
    try:
        return float(val) if val is not None else default
    except (ValueError, TypeError):
        return default


def score_audio_format(fmt: dict) -> float:
    desc = (str(fmt.get("format", "")) + " " + str(fmt.get("format_note", ""))).lower()
    fid = str(fmt.get("format_id", ""))
    acodec = str(fmt.get("acodec", "")).lower()
    vcodec = str(fmt.get("vcodec", "none")).lower()
    abr = safe_float(fmt.get("abr")) or safe_float(fmt.get("tbr"))
    if vcodec not in ("none", ""):
        return -1.0

    score = 0.0
    # 30250: Dolby Atmos
    if fid == "30250" or "atmos" in desc or "全景声" in desc:
        score += 5000.0
    # 30251: Hi-Res FLAC
    elif fid == "30251" or acodec == "flac" or "flac" in desc or "hi-res" in desc or "无损" in desc:
        score += 4000.0
    score += abr
    return score


def score_video_format(fmt: dict) -> float:
    desc = (str(fmt.get("format", "")) + " " + str(fmt.get("format_note", ""))).lower()
    fid = str(fmt.get("format_id", ""))
    vcodec = str(fmt.get("vcodec", "none")).lower()
    acodec = str(fmt.get("acodec", "none")).lower()
    height = safe_float(fmt.get("height"))
    vbr = safe_float(fmt.get("vbr")) or safe_float(fmt.get("tbr"))
    fps = safe_float(fmt.get("fps"))

    # Skip audio-only or muxed formats (must be clean video stream for combining)
    if height == 0 or vcodec in ("none", "") or acodec not in ("none", ""):
        return -1.0

    score = height * 10.0 + fps * 2.0
    dyn = str(fmt.get("dynamic_range", "")).lower()
    if fid == "30127" or height >= 4320:
        score += 10000.0  # 8K
    elif fid == "30126" or "dolby vision" in desc or "杜比视界" in desc or "dv" in dyn:
        score += 8000.0   # Dolby Vision
    elif fid == "30125" or "hdr" in desc or "hdr" in dyn:
        score += 6000.0   # 4K60 HDR10
    elif fid == "30120":
        score += 5000.0   # 4K60 SDR
    elif fid in ("30112", "100143") or "高码率" in desc:
        score += 3000.0   # 1080P 高码率
    score += vbr
    return score


def extract_context_args(args: list[str]) -> list[str]:
    """Extract proxy, header, impersonate and other relevant flags from caller args."""
    context = []
    forward_flags = ("--proxy", "--referer", "--add-header", "--user-agent", "--extractor-args",
                     "--playlist-items", "--playlist-start", "--playlist-end")
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            break
        matched = False
        for f in forward_flags:
            if a == f and i + 1 < len(args):
                context.extend([a, args[i + 1]])
                i += 1
                matched = True
                break
            elif a.startswith(f + "="):
                context.append(a)
                matched = True
                break
        i += 1
    return context


def select_bilibili_formats(url: str, cookie_file: str | None, audio_only: bool, context_args: list[str]) -> str | None:
    print("[stream] 正在探测 B 站可用音画质流...", flush=True)
    cmd = [YTDLP, "-j", "--no-warnings"]
    if cookie_file and os.path.exists(cookie_file):
        cmd.extend(["--cookies", cookie_file])
    cmd.extend(context_args)
    cmd.append(url)

    try:
        result = subprocess.run(cmd, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=30)
    except (subprocess.TimeoutExpired, OSError) as e:
        print(f"[stream] 探测超时或异常 ({e})，使用默认选流策略", flush=True)
        return None

    if result.returncode != 0 or not result.stdout:
        # 探测本身失败也必须响亮：先过一遍降级文案检测，再回退默认选流。
        note_quality_degrade_text((result.stdout or "") + (result.stderr or ""))
        print("[stream] 探测失败或无输出，回退 yt-dlp 默认选流（已记录告警）", flush=True)
        return None

    # Check if multiple JSON lines (playlist)
    lines = [l.strip() for l in result.stdout.strip().split("\n") if l.strip()]
    if len(lines) > 1:
        print("[stream] 检测到播放列表/多分P请求，保留默认动态选流以保证全列表兼容", flush=True)
        return None

    try:
        info = json.loads(lines[0])
    except json.JSONDecodeError:
        return None

    formats = info.get("formats", [])
    if not formats:
        print("[stream] yt-dlp 未返回任何格式，回退默认选流", flush=True)
        return None
    # 防御 3：解析成功后立刻做一次画质达成校验，任何档位落差都会显式告警。
    audit_bilibili_quality(info, cookie_file, probe_output=result.stdout,
                           proxy=_proxy_from_context(context_args))

    # Filter and score audio
    audio_candidates = [f for f in formats if score_audio_format(f) >= 0]
    if not audio_candidates:
        return None
    best_audio = max(audio_candidates, key=score_audio_format)
    a_id = best_audio.get("format_id")
    a_codec = best_audio.get("acodec")
    a_note = "Hi-Res FLAC" if a_codec == "flac" or a_id == "30251" else ("Dolby Atmos" if a_id == "30250" else f"{best_audio.get('abr', '')}k")

    if audio_only:
        print(f"[stream] 选中最佳音质: {a_id} ({a_note})", flush=True)
        record_bilibili_selection(None, best_audio, audio_only)
        return a_id

    # Filter and score video
    video_candidates = [f for f in formats if score_video_format(f) >= 0]
    if not video_candidates:
        return None
    best_video = max(video_candidates, key=score_video_format)
    v_id = best_video.get("format_id")
    v_res = best_video.get("resolution") or f"{best_video.get('width')}x{best_video.get('height')}"
    v_codec = str(best_video.get("vcodec", "")).split(".")[0]

    print(f"[stream] 选中最高音画质组合: 视频 {v_id} ({v_res} {v_codec}) + 音频 {a_id} ({a_note})", flush=True)
    record_bilibili_selection(best_video, best_audio, audio_only)
    return f"{v_id}+{a_id}/bestvideo+bestaudio/best"


def _valid_youtube_cookie_file(path: str) -> bool:
    """Validate Netscape rows for a real YouTube-domain Cookie snapshot."""
    try:
        with open(path, "r", encoding="utf-8") as file:
            lines = [line.rstrip("\n") for line in file]
        if not lines or not lines[0].startswith("# Netscape HTTP Cookie File"):
            return False
        now = __import__("time").time()
        for line in lines[1:]:
            if not line or line.startswith("#"):
                continue
            fields = line.split("\t")
            if len(fields) != 7:
                return False
            domain, include_subdomains, path_value, secure, expiry, name, value = fields
            normalized_domain = domain.lstrip(".").lower()
            if not (normalized_domain == "youtube.com" or normalized_domain.endswith(".youtube.com")):
                continue
            if include_subdomains not in ("TRUE", "FALSE") or secure not in ("TRUE", "FALSE"):
                return False
            if not path_value.startswith("/") or not name or not value:
                return False
            try:
                expiry_value = int(expiry)
            except ValueError:
                return False
            # Session cookies use expiry=0; persistent rows must not be stale.
            if expiry_value != 0 and expiry_value <= now:
                continue
            return True
    except (OSError, UnicodeError):
        pass
    return False


# ============================================================================
# B 站下载防御层
# 起因（真实故障）：用户请求 BV1wF411C7EK 的 1080P60 + Hi-Res FLAC，
# 实际交付 1080P30(avc1 2.6Mbps) + 230kbps AAC，且全程零告警。
# 根因：
#   1) 技能目录 scripts/cookies_bilibili.txt 已过期（nav 返回 code=-101），
#      脚本对 B 站 Cookie 没有任何有效性校验就直接使用；
#   2) 有效大会员 Cookie 在 .dsh/browser-auth/bilibili.json（Playwright 导出），
#      脚本从不尝试该来源；
#   3) select_bilibili_formats() 拿不到高档位时静默返回低档位格式串；
#   4) 下载完成后不校验成品实际分辨率/帧率/音频编码。
# 本段代码补齐四道防御，遵循"失败要响亮"：任何一步降级都必须留日志。
#
# 注意：本文件是 download.py 的合并暂存版本，函数体假定运行在
# download.py 的模块命名空间内（依赖 os/sys/json/subprocess/tempfile/
# urllib.request/SKILL_DIR/YTDLP/FFMPEG_LOC/get_safe_cookie_copy/
# _ACTIVE_TMP_FILES/safe_float 等已存在的名字），因此刻意不写 import，
# 与 download.py 既有的 __import__("time") 风格保持一致。
# ============================================================================

# Cookie 有效性三态。UNKNOWN 必须与 INVALID 严格区分：
# 一次网络抖动若被误判成"失效"，就会丢弃有效 Cookie 并造成静默降级，
# 那正是我们要修的故障形态本身。
COOKIE_VALID = "VALID"
COOKIE_INVALID = "INVALID"
COOKIE_UNKNOWN = "UNKNOWN"

BILIBILI_NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
BILIBILI_PLAYURL_URL = "https://api.bilibili.com/x/player/playurl"
BILIBILI_VIEW_URL = "https://api.bilibili.com/x/web-interface/view"

# 有效 Cookie 的等价来源：Playwright 登录态导出的 JSON。
# DSH_HOME 不硬编码用户名，而是按"技能自身的安装位置"上溯推导：
#   COOKIE_DIR = <DSH_HOME>/skills/video_music_downloader/scripts
#   SKILL_DIR  = <DSH_HOME>/skills/video_music_downloader
# 因此 <DSH_HOME> = dirname(dirname(SKILL_DIR))。
# 推导失败（技能被放到非标准位置）时退回 ~/.dsh，保证仍能命中常规安装。
def _dsh_home_candidates():
    return [os.path.dirname(os.path.dirname(SKILL_DIR)),
            os.path.join(os.path.expanduser("~"), ".dsh")]


def _resolve_browser_auth_json():
    """定位 browser-auth/bilibili.json；返回第一个真实存在的候选路径。
    找不到时返回首个候选（仅用于日志展示），调用方按 os.path.exists 处理。"""
    candidates = [os.path.join(root, "browser-auth", "bilibili.json")
                  for root in _dsh_home_candidates()]
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return candidates[0]


BROWSER_AUTH_BILIBILI_JSON = _resolve_browser_auth_json()


def _resolve_youtube_browser_auth_json():
    """定位 browser-auth/youtube.json；返回第一个真实存在的候选路径。"""
    candidates = [os.path.join(root, "browser-auth", "youtube.json")
                  for root in _dsh_home_candidates()]
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return candidates[0]


BROWSER_AUTH_YOUTUBE_JSON = _resolve_youtube_browser_auth_json()

# SESSDATA 是 B 站登录态的唯一凭据；bili_jct 是写操作令牌。
# 只有设备指纹（buvid3/_uuid）而没有 SESSDATA 的"Cookie 文件"等于未登录，
# 却长得和正常文件一模一样 —— 这正是本次静默降级的载体。
BILIBILI_COOKIE_ESSENTIAL = ("SESSDATA",)
BILIBILI_COOKIE_SUPPORTING = ("bili_jct", "DedeUserID")

# 1080P60 的 qn 码；Hi-Res FLAC / 杜比全景声的音频流 id。
BILIBILI_1080P60_QUALITY = 116
BILIBILI_HIRES_AUDIO_IDS = ("30251",)
BILIBILI_ATMOS_AUDIO_IDS = ("30250",)

# yt-dlp 在"有该档位但账号无权"时打印的文案，捕获后转成明确告警。
QUALITY_DEGRADE_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"are missing; you have to become a premium member",
        r"you have to become a premium member",
        r"大会员",
    ]
]

# 防御 4 用：最近一次 B 站选流结果（用于把"预期档位"传给成品回验）。
# 用模块级状态而不是改函数签名，是为了不破坏 select_bilibili_formats 的
# 既有契约（它被 test_download_wrapper 间接依赖的调用链使用）。
_LAST_BILIBILI_SELECTION = {}

# 防御 4 用：本次进程实际产出的媒体文件路径（由 postprocessor 钩子收集）。
_PRODUCED_MEDIA_FILES = []


def _defense_log(tag, message):
    """统一防御层日志出口：始终 flush，保证日志与下载进度同步可见。"""
    print("[" + tag + "] " + str(message), flush=True)


def _warn(message):
    """醒目告警。用 [WARN] 前缀是为了让用户在成百行 yt-dlp 输出里一眼看到。"""
    print("[WARN] " + str(message), flush=True)


# ---------------------------------------------------------------------------
# 防御 1：Bilibili Cookie 有效性预检
# ---------------------------------------------------------------------------

def _parse_netscape_rows(path):
    """读取 Netscape Cookie 文件。

    返回 (header_ok, rows)；rows 是 (domain, include_subdomains, path, secure,
    expiry, name, value) 七元组。任何异常返回 (False, [])。
    这里刻意复用 _valid_youtube_cookie_file() 的行结构定义，保证两个校验器
    对"什么算一个合法 Netscape 行"的理解完全一致。
    """
    try:
        with open(path, "r", encoding="utf-8-sig") as file:
            lines = [line.rstrip("\n") for line in file]
    except (OSError, UnicodeError):
        return False, []
    if not lines or not lines[0].startswith("# Netscape HTTP Cookie File"):
        return False, []
    rows = []
    for line in lines[1:]:
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != 7:
            # 单行损坏不整文件作废：yt-dlp 自身也按行容错。但 header 缺失必须作废。
            continue
        rows.append(tuple(fields))
    return True, rows


def _bilibili_cookie_snapshot(path):
    """检查 Netscape Cookie 文件是否携带可用的 B 站登录态。

    返回 (ok, reason, cookies)：
      ok       —— 结构合法且含未过期的 SESSDATA
      reason   —— 人类可读的判定理由（用于日志，禁止静默）
      cookies  —— {name: value}，仅保留 .bilibili.com 域且未过期的行
    与 _valid_youtube_cookie_file() 的差异：B 站必须要求 SESSDATA。
    只有 buvid 设备指纹的文件必须判为"不可用于登录"，否则就会重演
    "看到文件存在就直接用"的静默降级。
    """
    header_ok, rows = _parse_netscape_rows(path)
    if not header_ok:
        return False, "不是合法的 Netscape Cookie 文件（缺少 '# Netscape HTTP Cookie File' 头）", {}

    now = __import__("time").time()
    cookies = {}
    expired_essential = []
    for domain, include_subdomains, _path_value, secure, expiry, name, value in rows:
        normalized_domain = str(domain).lstrip(".").lower()
        if not (normalized_domain == "bilibili.com" or normalized_domain.endswith(".bilibili.com")):
            continue
        if include_subdomains not in ("TRUE", "FALSE") or secure not in ("TRUE", "FALSE"):
            return False, "Netscape 行格式非法（include_subdomains/secure 列必须是 TRUE/FALSE）", {}
        if not name:
            continue
        try:
            expiry_value = int(expiry)
        except ValueError:
            return False, "Netscape 行的 expires 列不是整数", {}
        # expiry==0 是会话 Cookie；持久化行必须未过期。
        if expiry_value != 0 and expiry_value <= now:
            if name in BILIBILI_COOKIE_ESSENTIAL:
                expired_essential.append(name)
            continue
        cookies[name] = value

    if not cookies:
        return False, "文件中没有 .bilibili.com 域的有效 Cookie 行", {}

    missing = [n for n in BILIBILI_COOKIE_ESSENTIAL if n not in cookies]
    if missing:
        detail = "缺少关键登录字段 " + ",".join(missing)
        if expired_essential:
            detail += "（" + ",".join(expired_essential) + " 存在但已过期）"
        else:
            detail += "（文件里只有设备指纹类 Cookie，属于未登录快照）"
        return False, detail, cookies

    supporting = [n for n in BILIBILI_COOKIE_SUPPORTING if n not in cookies]
    reason = "含有效 SESSDATA"
    if supporting:
        reason += "；缺少次要字段 " + ",".join(supporting) + "（不影响读取，但写操作会失败）"
    return True, reason, cookies


def _valid_bilibili_cookie_file(path):
    """结构级校验：仿 _valid_youtube_cookie_file() 的返回值契约（bool）。

    只做本地判定，不发网络请求；真正"能不能登录"由 check_bilibili_login() 回答。
    """
    ok, _reason, _cookies = _bilibili_cookie_snapshot(path)
    return bool(ok)


def _cookie_header_from_jar(cookies):
    """把 {name: value} 拼成 Cookie 请求头。"""
    return "; ".join(str(k) + "=" + str(v) for k, v in cookies.items() if str(k))


class MissingMtdrmTechTypeError(ValueError):
    """A required playback parameter is missing; never treat this as a network failure."""


def require_mtdrm_tech_type(url):
    """Validate Bilibili playback URLs before network I/O."""
    from urllib.parse import parse_qs
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not (host == "bilibili.com" or host.endswith(".bilibili.com")):
        return
    if "playurl" not in parsed.path.split("/"):
        return
    values = parse_qs(parsed.query, keep_blank_values=True).get("mtdrm_tech_type", [])
    if len(values) != 1 or not values[0].strip():
        raise MissingMtdrmTechTypeError(
            "MISSING_MTDRM_TECH_TYPE: B站播放接口必须携带唯一且非空的 mtdrm_tech_type 参数")


def _bilibili_api_get(url, cookies=None, proxy=None, timeout=12):
    """对 B 站接口做一次 GET 并解析 JSON。异常向上抛，由调用方决定三态。"""
    require_mtdrm_tech_type(url)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Referer": "https://www.bilibili.com/",
        "Accept": "application/json, text/plain, */*",
    }
    if cookies:
        headers["Cookie"] = _cookie_header_from_jar(cookies)
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    request = urllib.request.Request(url, headers=headers)
    with opener.open(request, timeout=timeout) as response:
        payload = response.read().decode("utf-8", errors="replace")
    return json.loads(payload)


def check_bilibili_login(cookie_file, proxy=None, timeout=12):
    """防御 1 核心：用 nav 接口实测该 Cookie 是否仍处于登录态。

    返回 (state, detail)，state ∈ {VALID, INVALID, UNKNOWN}：
      VALID   —— nav code==0 且 data.isLogin 为真
      INVALID —— nav code==-101（"账号未登录"，确定性结论）或 code==0 但 isLogin 为假
      UNKNOWN —— 超时 / 连接失败 / 非 JSON / 其它业务码（含风控 -412）
    为什么必须三态：只有 INVALID 才允许触发 Cookie 回退链。若把网络异常也算失效，
    一次抖动就会丢弃有效大会员 Cookie 并静默降级 —— 与本故障同类。
    """
    if not cookie_file or not os.path.exists(cookie_file):
        return COOKIE_INVALID, "Cookie 文件不存在: " + str(cookie_file)

    ok, reason, cookies = _bilibili_cookie_snapshot(cookie_file)
    if not ok:
        # 结构不合法已经足以判 INVALID，无需浪费一次网络请求。
        return COOKIE_INVALID, "本地结构校验失败: " + reason

    try:
        payload = _bilibili_api_get(BILIBILI_NAV_URL, cookies=cookies, proxy=proxy, timeout=timeout)
    except Exception as exc:
        return COOKIE_UNKNOWN, "nav 请求失败（网络异常，不能据此判定 Cookie 失效）: " + type(exc).__name__ + ": " + str(exc)

    code = payload.get("code")
    data = payload.get("data") or {}
    if code == 0 and data.get("isLogin"):
        vip_type = data.get("vipType")
        vip_label = "大会员" if data.get("vipStatus") else "非大会员"
        if data.get("vipStatus") and str(vip_type) == "2":
            vip_label = "年度大会员"
        return COOKIE_VALID, "isLogin=True uname=" + str(data.get("uname")) + " " + vip_label
    if code == -101:
        return COOKIE_INVALID, "nav 返回 code=-101 账号未登录（Cookie 已过期）"
    if code == 0:
        return COOKIE_INVALID, "nav 返回 code=0 但 data.isLogin 为假"
    return COOKIE_UNKNOWN, "nav 返回未预期业务码 code=" + str(code) + " message=" + str(payload.get("message"))


# ---------------------------------------------------------------------------
# 防御 2：Cookie 回退链
# ---------------------------------------------------------------------------

def _bilibili_json_to_netscape_lines(json_path):
    """把 browser-auth 的 JSON Cookie（Playwright 格式）转成 Netscape 行。

    返回 (lines, error)。字段映射：domain/name/value/path/secure/expires。
    两个关键点：
      * expires 缺失或为 0 时必须给合理默认值（1 年）。写 0 会被 yt-dlp 当作
        会话 Cookie 在持久化时丢弃，转换后等于没登录 —— 是个隐形的坑。
      * domain 以 "." 开头时第二列写 TRUE（Netscape 的 include_subdomains 语义），
        否则子域不会带上 Cookie。
    """
    try:
        with open(json_path, "r", encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return None, "读取/解析 JSON 失败: " + type(exc).__name__ + ": " + str(exc)

    if isinstance(data, dict):
        cookies = data.get("cookies")
    else:
        cookies = data
    if not isinstance(cookies, list):
        return None, "JSON 中没有 cookies 数组"

    now = int(__import__("time").time())
    default_expiry = now + 365 * 24 * 3600
    lines = ["# Netscape HTTP Cookie File",
             "# generated by download.py from JSON cookie store: " + str(json_path),
             ""]
    seen = {}
    for entry in cookies:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not name:
            continue
        domain = entry.get("domain") or ".bilibili.com"
        domain = str(domain)
        include_subdomains = "TRUE" if domain.startswith(".") else "FALSE"
        path_value = str(entry.get("path") or "/")
        secure = "TRUE" if entry.get("secure") else "FALSE"
        try:
            expiry_value = int(entry.get("expires") or 0)
        except (TypeError, ValueError):
            expiry_value = 0
        if expiry_value <= 0:
            expiry_value = default_expiry
        value = entry.get("value")
        value = "" if value is None else str(value)
        seen[(domain, path_value, str(name))] = [domain, include_subdomains, path_value,
                                                 secure, str(expiry_value), str(name), value]

    if not seen:
        return None, "JSON 中没有任何可用 Cookie 条目"
    lines.extend("\t".join(item) for item in seen.values())
    return lines, None


def _stage_netscape_cookie_file(lines):
    """把 Netscape 文本落到进程私有临时文件。

    这个暂存文件随后必须再走 get_safe_cookie_copy()，而不是直接交给 yt-dlp —— 
    与技能目录 Cookie 完全一致的安全路径，避免出现两条不同的凭据处理路径。
    """
    staging = None
    try:
        fd, staging = tempfile.mkstemp(prefix="bili_json_cookie_", suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write("\n".join(lines) + "\n")
        return staging
    except OSError as exc:
        if staging and os.path.exists(staging):
            try:
                os.remove(staging)
            except OSError:
                pass
        _defense_log("cookie", "警告：无法写入 JSON 转换的 Cookie 临时文件 (" + str(exc) + ")")
        return None


def _secure_copy_and_forget_staging(staging_path):
    """对暂存文件做安全副本，并立即删除暂存件以缩短凭据在磁盘上的驻留面。

    返回的路径已由 get_safe_cookie_copy() 登记进 _ACTIVE_TMP_FILES，
    进程退出时会被 _cleanup_tmp_files() 清理。
    """
    safe = get_safe_cookie_copy(staging_path)
    try:
        os.remove(staging_path)
    except OSError:
        pass
    _ACTIVE_TMP_FILES.discard(staging_path)
    return safe


def resolve_bilibili_cookie_source(cli_cookie_path, proxy=None):
    """防御 2：B 站 Cookie 回退链。

    优先级（高 → 低）：
      1. 命令行显式传入的 --cookies（用户指定，最高优先级，校验失败仅告警不否决）
      2. 技能目录 scripts/cookies_bilibili.txt
      3. %DSH_HOME%\\browser-auth\\bilibili.json（Playwright 登录态，需转 Netscape）

    返回 (cookie_path, source_label, state)：
      * 只要链上出现 VALID 来源就立即采用它 —— 有效凭据优先于优先级顺序，
        因为"用户传的过期 Cookie"绝不该压过"自动找到的有效大会员 Cookie"。
      * 没有任何 VALID 时，退回最高优先级且真实存在的文件（并已告警）。
      * 全部不存在时返回 (None, None, COOKIE_INVALID)。
    每个来源都会实测 nav 并打印结论，绝不静默。
    """
    candidates = []

    if cli_cookie_path:
        candidates.append((cli_cookie_path, "命令行 --cookies (用户显式指定)"))
    if COOKIE_FILE_BILIBILI and os.path.exists(COOKIE_FILE_BILIBILI):
        candidates.append((COOKIE_FILE_BILIBILI, "技能目录 scripts/cookies_bilibili.txt"))
    else:
        _defense_log("cookie", "技能目录 Cookie 不存在: " + str(COOKIE_FILE_BILIBILI))
    if BROWSER_AUTH_BILIBILI_JSON and os.path.exists(BROWSER_AUTH_BILIBILI_JSON):
        candidates.append((BROWSER_AUTH_BILIBILI_JSON, "browser-auth/bilibili.json (Playwright 登录态)"))
    else:
        _defense_log("cookie", "备用 JSON Cookie 不存在: " + str(BROWSER_AUTH_BILIBILI_JSON))

    if not candidates:
        _warn("未找到任何 B 站 Cookie 来源，将不带 Cookie 下载，画质大概率降级")
        return None, None, COOKIE_INVALID

    _defense_log("cookie", "开始 B 站 Cookie 回退链预检（共 " + str(len(candidates)) + " 个候选来源）")
    first_existing = None
    for path, label in candidates:
        if not os.path.exists(path):
            _defense_log("cookie", "候选来源不存在，跳过: " + label + " -> " + str(path))
            continue

        usable_path = path
        if path.lower().endswith(".json"):
            # JSON 来源必须先转 Netscape，再走与普通 Cookie 相同的安全副本路径。
            lines, error = _bilibili_json_to_netscape_lines(path)
            if error:
                _warn("JSON Cookie 转换失败，跳过该来源: " + label + " (" + error + ")")
                continue
            staging = _stage_netscape_cookie_file(lines)
            if not staging:
                _warn("JSON Cookie 暂存失败，跳过该来源: " + label)
                continue
            copied = _secure_copy_and_forget_staging(staging)
            if not copied:
                _warn("JSON Cookie 无法创建安全副本，跳过该来源: " + label)
                continue
            usable_path = copied
            _defense_log("cookie", "已将 JSON Cookie 转换为 Netscape 并创建安全副本: " + os.path.basename(copied))

        structure_ok, structure_reason, _jar = _bilibili_cookie_snapshot(usable_path)
        if not structure_ok:
            _defense_log("cookie", "结构校验: INVALID - " + structure_reason + " [" + label + "]")
        else:
            _defense_log("cookie", "结构校验: OK - " + structure_reason + " [" + label + "]")

        state, detail = check_bilibili_login(usable_path, proxy=proxy)
        _defense_log("cookie", "登录预检: " + state + " - " + detail + " [" + label + "]")

        if state == COOKIE_VALID:
            _defense_log("cookie", "采用 Cookie 来源: " + label + " (" + state + ")")
            return usable_path, label, state

        if state == COOKIE_INVALID:
            _warn("Cookie 来源无效: " + label + " - " + detail)
        else:
            _warn("Cookie 来源无法确认（网络异常，按告警继续，不中断下载）: " + label + " - " + detail)

        if first_existing is None:
            first_existing = (usable_path, label, state)

    if first_existing is not None:
        path, label, state = first_existing
        _warn("回退链未找到通过校验的来源；退回优先级最高且存在的来源: " + label + " (状态 " + state + ")，画质可能降级")
        return path, label, state

    _warn("回退链全部失败，将不带 Cookie 下载，画质大概率降级")
    return None, None, COOKIE_INVALID


# ---------------------------------------------------------------------------
# 防御 3：画质达成校验（最关键）
# ---------------------------------------------------------------------------

def _proxy_from_context(context_args):
    """从转发给 yt-dlp 的上下文参数里取出 --proxy 值。"""
    if not context_args:
        return None
    for index, token in enumerate(context_args):
        if token == "--proxy" and index + 1 < len(context_args):
            return context_args[index + 1]
        if token.startswith("--proxy="):
            return token.split("=", 1)[1]
    return None


def _bilibili_cid_for(bvid, page_hint=None, proxy=None, timeout=12):
    """用 view 接口取 cid。playurl 需要 cid 才能查询档位能力。"""
    if not bvid:
        return None
    try:
        payload = _bilibili_api_get(BILIBILI_VIEW_URL + "?bvid=" + str(bvid), proxy=proxy, timeout=timeout)
    except Exception:
        return None
    if payload.get("code") != 0:
        return None
    pages = (payload.get("data") or {}).get("pages") or []
    if not pages:
        return None
    if page_hint:
        for page in pages:
            if int(page.get("page") or 0) == int(page_hint):
                return page.get("cid")
    return pages[0].get("cid")


def _probe_playurl_quality(bvid, cid, cookie_file, proxy=None, timeout=12):
    """直接问 playurl API：这个稿件有哪些档位、当前身份实际拿到哪个。

    返回 dict 或 None（查询失败）。四个关键字段：
      accept_quality    稿件支持的档位列表（含 116 说明支持 1080P60）
      quality           当前身份实际取得的档位
      dash.flac.display 稿件是否存在 Hi-Res 档位
      dash.flac.audio   当前身份是否真的拿到了 flac 地址（null = 有档位但无权）
    """
    if not bvid or not cid:
        return None
    cookies = None
    if cookie_file and os.path.exists(cookie_file):
        _ok, _reason, cookies = _bilibili_cookie_snapshot(cookie_file)
    url = (BILIBILI_PLAYURL_URL + "?bvid=" + str(bvid) + "&cid=" + str(cid)
           + "&qn=116&fourk=1&fnval=4048")
    require_mtdrm_tech_type(url)  # Fail outside the network-error fallback.
    try:
        payload = _bilibili_api_get(url, cookies=cookies, proxy=proxy, timeout=timeout)
    except Exception as exc:
        _defense_log("bili-quality", "playurl 探测失败（网络异常，跳过档位能力比对）: "
                     + type(exc).__name__ + ": " + str(exc))
        return None
    if payload.get("code") != 0:
        _defense_log("bili-quality", "playurl 返回非 0 业务码 " + str(payload.get("code"))
                     + "，跳过档位能力比对")
        return None
    data = payload.get("data") or {}
    dash = data.get("dash") or {}
    flac = dash.get("flac") or {}
    return {
        "accept_quality": data.get("accept_quality") or [],
        "quality": data.get("quality"),
        "flac_display": bool(flac.get("display")),
        "flac_audio": flac.get("audio") or None,
        "support_formats": data.get("support_formats") or [],
    }


def _format_quality_label(quality):
    mapping = {116: "1080P60", 112: "1080P+", 80: "1080P", 74: "720P60",
               64: "720P", 32: "480P", 16: "360P"}
    return mapping.get(int(quality), str(quality)) if quality is not None else "未知"


def audit_bilibili_quality(info, cookie_file, probe_output="", proxy=None):
    """防御 3 主体：把"本可更高但当前拿不到"变成显式告警，绝不允许静默降级。

    三条互相独立的证据链：
      A. 已解析 formats 里存在 fps>=50 且 height>=1080 的流吗？
      B. 已解析 formats 里存在 Hi-Res FLAC(30251 / acodec==flac) / Atmos(30250) 吗？
      C. playurl API：accept_quality 是否含 116？dash.flac.display 是否为真但 audio 为 null？
    再加一条文本链：yt-dlp 自己打印的 "are missing; you have to become a premium
    member" 文案如果出现在探测输出里，直接转成告警。

    返回 dict（供调用方记录/复用），不抛异常 —— 校验器本身绝不能中断下载。
    """
    result = {"warnings": [], "playurl": None}

    formats = info.get("formats") or []
    has_1080p60 = False
    has_hires_audio = False
    has_atmos_audio = False
    for fmt in formats:
        vcodec = str(fmt.get("vcodec", "none")).lower()
        acodec = str(fmt.get("acodec", "none")).lower()
        fmt_id = str(fmt.get("format_id") or "")
        height = safe_float(fmt.get("height"))
        fps = safe_float(fmt.get("fps"))
        if vcodec not in ("none", "") and height >= 1080 and fps >= 50:
            has_1080p60 = True
        if vcodec in ("none", "") and (fmt_id == "30251" or acodec == "flac"):
            has_hires_audio = True
        if vcodec in ("none", "") and fmt_id == "30250":
            has_atmos_audio = True
    result["has_1080p60"] = has_1080p60
    result["has_hires_audio"] = has_hires_audio
    result["has_atmos_audio"] = has_atmos_audio

    bvid, _extractor = extract_video_id(str(info.get("webpage_url") or info.get("original_url") or ""))
    if not bvid:
        bvid = info.get("id") if str(info.get("id") or "").startswith("BV") else None

    page_hint = None
    try:
        match = re.search(r"[?&]p=(\d+)", str(info.get("webpage_url") or ""))
        if match:
            page_hint = int(match.group(1))
    except (TypeError, ValueError):
        page_hint = None

    cid = info.get("cid") or _bilibili_cid_for(bvid, page_hint=page_hint, proxy=proxy)
    playurl = _probe_playurl_quality(bvid, cid, cookie_file, proxy=proxy)
    result["playurl"] = playurl

    _defense_log("bili-quality", "===== B 站画质达成校验 =====")
    _defense_log("bili-quality", "稿件: " + str(info.get("id")) + " cid=" + str(cid))
    _defense_log("bili-quality", "已解析到 1080P50+ 视频流: " + ("是" if has_1080p60 else "否"))
    _defense_log("bili-quality", "已解析到 Hi-Res FLAC: " + ("是" if has_hires_audio else "否")
                 + " / Dolby Atmos: " + ("是" if has_atmos_audio else "否"))

    if playurl:
        accepts = playurl.get("accept_quality") or []
        _defense_log("bili-quality", "playurl accept_quality=" + str(accepts)
                     + " 当前身份实际取得 quality=" + str(playurl.get("quality"))
                     + " (" + _format_quality_label(playurl.get("quality")) + ")")

        # 链 C-1：稿件支持 1080P60(116) 但解析结果里没有 60fps 流。
        if BILIBILI_1080P60_QUALITY in accepts and not has_1080p60:
            _warn("该稿件支持 1080P60(116) 但当前 Cookie 未取得该档位 —— 可能 Cookie 失效或非大会员")
            result["warnings"].append("1080P60")

        # 链 C-2：flac.display=true 但 flac.audio=null —— "有该档位但当前身份无权"的明确信号。
        if playurl.get("flac_display") and not playurl.get("flac_audio") and not has_hires_audio:
            _warn("该稿件提供 Hi-Res 无损音轨(dash.flac.display=true) 但 dash.flac.audio 为 null —— "
                  "当前身份无权重，可能 Cookie 失效或非大会员")
            result["warnings"].append("Hi-Res FLAC")
    else:
        _defense_log("bili-quality", "playurl 探测不可用，本次仅依据 yt-dlp 探测结果判定")

    # 链 D：把 yt-dlp 自己的降级文案转成我们的告警（-F 等模式下会出现）。
    for pattern in QUALITY_DEGRADE_PATTERNS:
        if probe_output and pattern.search(str(probe_output)):
            _warn("yt-dlp 报告存在无权访问的档位: " + pattern.pattern
                  + " —— 当前 Cookie 权限不足，画质/音质已降级")
            result["warnings"].append("yt-dlp-missing-format")
            break

    if result["warnings"]:
        _defense_log("bili-quality", "结论: 检测到档位落差 " + str(result["warnings"])
                     + "，已按'失败要响亮'原则告警（不中断下载）")
    else:
        _defense_log("bili-quality", "结论: 未发现档位落差")
    return result


def record_bilibili_selection(video_fmt, audio_fmt, audio_only):
    """记录本次选中的档位，供防御 4 的成品回验用作"预期值"。"""
    _LAST_BILIBILI_SELECTION.clear()
    if video_fmt:
        _LAST_BILIBILI_SELECTION["video"] = {
            "format_id": str(video_fmt.get("format_id") or ""),
            "height": int(safe_float(video_fmt.get("height"))),
            "width": int(safe_float(video_fmt.get("width"))),
            "fps": safe_float(video_fmt.get("fps")),
            "vcodec": str(video_fmt.get("vcodec") or "").split(".")[0],
        }
    if audio_fmt:
        _LAST_BILIBILI_SELECTION["audio"] = {
            "format_id": str(audio_fmt.get("format_id") or ""),
            "acodec": str(audio_fmt.get("acodec") or ""),
            "abr": safe_float(audio_fmt.get("abr")) or safe_float(audio_fmt.get("tbr")),
        }
    _LAST_BILIBILI_SELECTION["audio_only"] = bool(audio_only)


def note_quality_degrade_text(text):
    """下载阶段捕获 yt-dlp 的降级文案（防御 3 的文本链）。"""
    if not text:
        return False
    for pattern in QUALITY_DEGRADE_PATTERNS:
        if pattern.search(str(text)):
            _warn("yt-dlp 报告存在无权访问的档位 —— 当前 Cookie 权限不足，画质/音质已降级: "
                  + str(text).strip()[:200])
            return True
    return False


# ---------------------------------------------------------------------------
# 防御 4：成品规格回验
# ---------------------------------------------------------------------------

def _ffprobe_path():
    """ffprobe 可执行文件路径。FFMPEG_LOC 是目录，需要拼上可执行名。"""
    candidate = os.path.join(FFMPEG_LOC, "ffprobe.exe") if FFMPEG_LOC else None
    if candidate and os.path.exists(candidate):
        return candidate
    candidate_no_ext = os.path.join(FFMPEG_LOC, "ffprobe") if FFMPEG_LOC else None
    if candidate_no_ext and os.path.exists(candidate_no_ext):
        return candidate_no_ext
    return shutil.which("ffprobe")


def probe_media_specs(file_path, timeout=60):
    """用 ffprobe 读实际规格。ffprobe 不可用或读取失败时返回 None（不视为失败）。"""
    ffprobe = _ffprobe_path()
    if not ffprobe:
        _defense_log("bili-verify", "未找到 ffprobe（FFMPEG_LOC=" + str(FFMPEG_LOC) + "），跳过成品回验")
        return None
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-print_format", "json",
             "-show_streams", "-show_format", file_path],
            # **必须显式 encoding**：`text=True` 会退回本机 locale（本机是 GBK），
            # 而 ffprobe 的 JSON 里带着**中文文件名**（UTF-8）——GBK 解不开会让
            # 读取线程直接抛 UnicodeDecodeError 而死，`result.stdout` 停在 None，
            # 下面 `json.loads(None)` 抛 TypeError，整趟下载**产物已生成却 exit=1**。
            # 2026-11 考核实测：`「塞尔达传说」…已分P p01 ….mp3` 必崩；
            # 同一命令加 `encoding="utf-8"` 立刻正常（stdout 2319 字符、json OK）。
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        _defense_log("bili-verify", "ffprobe 执行失败: " + type(exc).__name__ + ": " + str(exc))
        return None
    if result.returncode != 0:
        _defense_log("bili-verify", "ffprobe 返回 " + str(result.returncode) + "，跳过成品回验: "
                     + (result.stderr or "")[-200:])
        return None
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        _defense_log("bili-verify", "ffprobe 输出不是合法 JSON，跳过成品回验")
        return None
    return payload


def _parse_frame_rate(value):
    """ffprobe 的帧率是 '30000/1001' 这样的分数字符串。"""
    if not value:
        return 0.0
    text = str(value)
    if "/" in text:
        num, _, den = text.partition("/")
        try:
            num_f, den_f = float(num), float(den)
        except ValueError:
            return 0.0
        return num_f / den_f if den_f else 0.0
    try:
        return float(text)
    except ValueError:
        return 0.0


def _fps_tier(fps):
    """把帧率归类成档位。B 站标称 30.303/58.824，实际封装多为 29.97/59.94，
    因此按档位比较而不是按小数比较，避免把编码差异误报成落差。"""
    if fps >= 50:
        return "60档(>=50fps)"
    if fps >= 24:
        return "30档(24-49fps)"
    return "低帧率(<24fps)"


def verify_output_specs(file_path, expected_video_id=None, expected_audio_id=None, expected=None):
    """防御 4：下载完成后对产出文件做一次真实规格回验，并打印对照表。

    预期值优先取 expected 字典（由 record_bilibili_selection 记录的选流结果），
    缺失时退化为按 format_id 推断。明显落差打印 [WARN] 成品规格低于预期，
    但绝不自动删除文件 —— 用户的成品必须由用户决定去留。
    返回 (checked: bool, drops: list[str])。
    """
    if not file_path or not os.path.exists(file_path):
        _defense_log("bili-verify", "产出文件不存在，跳过成品回验: " + str(file_path))
        return False, []

    payload = probe_media_specs(file_path)
    if payload is None:
        return False, []

    if expected is None:
        expected = dict(_LAST_BILIBILI_SELECTION)
    expected_video = expected.get("video") or {}
    expected_audio = expected.get("audio") or {}
    if expected_video_id and not expected_video:
        expected_video = {"format_id": str(expected_video_id)}
    if expected_audio_id and not expected_audio:
        expected_audio = {"format_id": str(expected_audio_id)}

    streams = payload.get("streams") or []
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    actual_video = {}
    if video_stream:
        actual_video = {
            "width": int(video_stream.get("width") or 0),
            "height": int(video_stream.get("height") or 0),
            "fps": _parse_frame_rate(video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate")),
            "codec": str(video_stream.get("codec_name") or ""),
        }
    actual_audio = {}
    if audio_stream:
        try:
            sample_rate = int(audio_stream.get("sample_rate") or 0)
        except (TypeError, ValueError):
            sample_rate = 0
        try:
            bit_rate = int(audio_stream.get("bit_rate") or 0)
        except (TypeError, ValueError):
            bit_rate = 0
        actual_audio = {
            "codec": str(audio_stream.get("codec_name") or ""),
            "sample_rate": sample_rate,
            "channels": int(audio_stream.get("channels") or 0),
            "bit_rate": bit_rate,
        }

    drops = []
    rows = []

    if expected_video or actual_video:
        want_height = int(expected_video.get("height") or 0)
        want_fps = safe_float(expected_video.get("fps"))
        want_tier = _fps_tier(want_fps) if want_fps else "未知"
        got_tier = _fps_tier(actual_video.get("fps") or 0.0) if actual_video else "无视频流"
        res_text = (str(actual_video.get("width", 0)) + "x" + str(actual_video.get("height", 0))) if actual_video else "无"
        rows.append(("分辨率", (str(expected_video.get("width", "?")) + "x" + str(want_height)) if want_height else "未知",
                     res_text, "" if (not want_height or actual_video.get("height") == want_height) else "落差"))
        if not want_height or actual_video.get("height") != want_height:
            if want_height and actual_video and actual_video.get("height") and actual_video["height"] < want_height:
                drops.append("分辨率 " + str(want_height) + "p -> " + res_text)
        rows.append(("帧率档位", want_tier, got_tier, "" if want_tier == got_tier else "落差"))
        if want_fps and want_tier != got_tier:
            if (actual_video.get("fps") or 0.0) < want_fps:
                drops.append("帧率 " + want_tier + " -> " + got_tier
                             + " (" + ("%.2f" % (actual_video.get("fps") or 0.0)) + "fps)")
        rows.append(("视频编码", str(expected_video.get("vcodec") or "未知"),
                     str(actual_video.get("codec") or "无"), ""))

    if expected_audio or actual_audio:
        want_acodec = str(expected_audio.get("acodec") or "").lower()
        if not want_acodec and str(expected_audio.get("format_id") or "") in BILIBILI_HIRES_AUDIO_IDS:
            want_acodec = "flac"
        want_acodec = want_acodec.split(".")[0]
        got_acodec = str(actual_audio.get("codec") or "无").lower()
        rows.append(("音频编码", want_acodec or "未知", got_acodec, "" if (not want_acodec or want_acodec == got_acodec) else "落差"))
        if want_acodec and got_acodec and want_acodec != got_acodec:
            drops.append("音频编码 " + want_acodec + " -> " + got_acodec)
        rows.append(("采样率", "未知", str(actual_audio.get("sample_rate") or "?") + "Hz", ""))
        if actual_audio.get("bit_rate"):
            rows.append(("音频码率", ("%.0fk" % (safe_float(expected_audio.get("abr")))) if expected_audio.get("abr") else "未知",
                         "%.0fk" % (actual_audio["bit_rate"] / 1000.0), ""))

    _defense_log("bili-verify", "===== 成品规格回验 =====")
    _defense_log("bili-verify", "文件: " + str(file_path))
    _defense_log("bili-verify", "预期档位: 视频 " + str(expected_video.get("format_id") or "-")
                 + " / 音频 " + str(expected_audio.get("format_id") or "-"))
    _defense_log("bili-verify", "%-10s %-22s %-22s %s" % ("项目", "预期", "实际", "结论"))
    for name, want, got, verdict in rows:
        _defense_log("bili-verify", "%-10s %-22s %-22s %s" % (name, want, got, verdict or "OK"))

    if drops:
        _warn("成品规格低于预期，差异: " + "; ".join(drops)
              + " —— 文件已保留未删除，请确认是否重新下载")
    else:
        _defense_log("bili-verify", "结论: 成品规格与预期一致")
    return True, drops


def register_output_recorder(ydl_opts):
    """在 ydl_opts 上挂 postprocessor 钩子，记录最终产出文件路径。

    为什么用钩子而不是事后扫描目录：输出模板由用户 -o 决定，目录不可预知；
    postprocessor 的 'finished' 阶段拿到的 filepath 已经是合并/转封装后的最终文件，
    这是唯一可靠的来源。钩子只做记录，不改变任何下载行为。
    """
    existing = ydl_opts.get("postprocessor_hooks") or []
    if callable(existing):
        existing = [existing]
    existing = list(existing)

    def _record_hook(status):
        try:
            if status.get("status") == "finished":
                info = status.get("info_dict") or {}
                path = info.get("filepath") or status.get("filename")
                if path and path not in _PRODUCED_MEDIA_FILES:
                    _PRODUCED_MEDIA_FILES.append(path)
        except Exception:
            # 记录失败绝不能影响下载本身。
            pass

    ydl_opts["postprocessor_hooks"] = existing + [_record_hook]
    return ydl_opts


def verify_downloaded_outputs():
    """对本次进程记录到的产出文件逐个做规格回验，返回发现的落差列表。"""
    all_drops = []
    existing = [p for p in _PRODUCED_MEDIA_FILES if p and os.path.exists(p)]
    if not existing:
        _defense_log("bili-verify", "本次未记录到可回验的产出文件（可能未下载或钩子未触发）")
        return all_drops
    for path in existing:
        checked, drops = verify_output_specs(path)
        if checked and drops:
            all_drops.extend(drops)
    return all_drops

# ---------------------------------------------------------------------------
# 站点隔离声明（兼容性红线，务必与代码一起评审）
# ---------------------------------------------------------------------------
# Bilibili 与 YouTube 的凭据策略根本不同，本防御层只作用于 Bilibili 分支：
#
#   Bilibili: 默认使用 Cookie（大会员才能拿到 1080P60 / Hi-Res FLAC）。
#             resolve_bilibili_cookie_source() 只在 main() 的 bili_urls 分支内调用。
#             回退链候选只包含 B 站凭据：bilibili.json / cookies_bilibili.txt，
#             绝不读取任何 YouTube Cookie 来源。
#
#   YouTube:  设计上不维护长期 Cookie 文件；仅在认证失败时由
#             refresh_youtube_cookies() 通过 Chrome CDP 导出一个进程私有临时文件，
#             对单个具体视频重试一次后销毁。
#             本防御层不修改 refresh_youtube_cookies()、不修改 YouTube 重试分支，
#             也不为 YouTube 增加任何"持久化 Cookie"或"自动寻找 Cookie"的机制。
#
# 隔离手段（可审计）：
#   1. 回退链的唯一调用点在 main() 的 bili_urls 分支内，入口即被站点判定守住；
#   2. 候选来源表是硬编码的 B 站文件，没有通用"扫描凭据目录"的逻辑；
#   3. 用户传入的 --cookies 只在 bili_urls 非空时被本层改写，
#      YouTube 请求的 --cookies 语义（若有）保持原样。
#
# 另注（本层已覆盖的"绕过路径"）：main() 原先只认命令行 --cookies 与技能目录
# 文件两条路。任何调用方只要走到 main()（无论用哪个解释器或包装器），
# 修复后都会经过回退链；反之绕过 download.py 直接裸调 yt-dlp 的行为
# 不在本脚本可控范围内，已在回报中说明。

YOUTUBE_LEGACY_COOKIE_FILE = os.path.join(COOKIE_DIR, "cookies_youtube.txt")


def advise_on_youtube_cookie_hygiene():
    """低优先级提示：YouTube 设计上不应维护长期 Cookie 文件。

    只打印提示，绝不改动、读取或删除该文件，也不影响 YouTube 下载流程。
    在 Bilibili 分支之外单独调用，确保即使本次不下载 B 站也会提示。
    """
    if os.path.exists(YOUTUBE_LEGACY_COOKIE_FILE):
        _defense_log("cookie", "提示：检测到 " + str(YOUTUBE_LEGACY_COOKIE_FILE)
                     + "。YouTube 按设计不维护长期 Cookie 文件，"
                       "仅应在认证失败时通过 Chrome CDP 生成进程私有临时 Cookie；该文件不会被本脚本使用。")
    return False


def refresh_youtube_cookies() -> str | None:
    """Create a validated per-process Cookie file via CDP or local browser-auth fallback."""
    print("[refresh] Extracting fresh YouTube cookies via CDP...", flush=True)
    temp_path = None
    fd = None
    try:
        fd, temp_path = tempfile.mkstemp(prefix="youtube_cookie_", suffix=".txt")
        os.close(fd)
        fd = None
        result = subprocess.run(
            [PYTHON, CDP_SCRIPT, "--output", temp_path, "--domain", "youtube.com"],
            cwd=COOKIE_DIR,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=15,
        )
        if result.returncode == 0 and _valid_youtube_cookie_file(temp_path):
            _ACTIVE_TMP_FILES.add(temp_path)
            print("[refresh] Cookies refreshed successfully via CDP", flush=True)
            return temp_path
        detail = (result.stderr or result.stdout or "invalid Netscape YouTube cookie file")[-200:].strip()
        print(f"[refresh] CDP unavailable ({detail}); falling back to local credentials...", flush=True)
    except (subprocess.TimeoutExpired, OSError) as exc:
        print(f"[refresh] CDP execution error: {exc}; falling back to local credentials...", flush=True)
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if temp_path and temp_path not in _ACTIVE_TMP_FILES and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass

    # 备选回退：检查本地 browser-auth/youtube.json 凭据
    if BROWSER_AUTH_YOUTUBE_JSON and os.path.exists(BROWSER_AUTH_YOUTUBE_JSON):
        lines, error = _bilibili_json_to_netscape_lines(BROWSER_AUTH_YOUTUBE_JSON)
        if not error and lines:
            fallback_fd, fallback_path = None, None
            try:
                fallback_fd, fallback_path = tempfile.mkstemp(prefix="youtube_cookie_", suffix=".txt")
                with os.fdopen(fallback_fd, "w", encoding="utf-8") as f:
                    fallback_fd = None
                    f.write("\n".join(lines) + "\n")
                if _valid_youtube_cookie_file(fallback_path):
                    _ACTIVE_TMP_FILES.add(fallback_path)
                    print(f"[refresh] Cookies successfully restored from local {os.path.basename(BROWSER_AUTH_YOUTUBE_JSON)}", flush=True)
                    return fallback_path
                else:
                    print(f"[refresh] Local {os.path.basename(BROWSER_AUTH_YOUTUBE_JSON)} does not contain valid YouTube cookies", flush=True)
            except OSError as exc:
                print(f"[refresh] Failed writing fallback cookie file: {exc}", flush=True)
            finally:
                if fallback_fd is not None:
                    try:
                        os.close(fallback_fd)
                    except OSError:
                        pass
                if fallback_path and fallback_path not in _ACTIVE_TMP_FILES and os.path.exists(fallback_path):
                    try:
                        os.remove(fallback_path)
                    except OSError:
                        pass
    return None


def is_auth_failure(output: str) -> bool:
    return any(p.search(output) for p in AUTH_FAIL_PATTERNS)


def run_yt_dlp_api(args: list[str], urls: list[str], blocklist: set[str]) -> tuple[int, bool]:
    """Run final download in one guarded API session and retain auth evidence."""
    class AuthLogger:
        def __init__(self):
            self.auth_failed = False

        def debug(self, message):
            # YoutubeDL routes ordinary screen output through logger.debug.
            # Keep it on stderr so user-requested JSON stdout remains clean.
            print(message, file=sys.stderr)
            self.auth_failed = self.auth_failed or is_auth_failure(str(message))
            note_quality_degrade_text(message)

        def warning(self, message):
            print(f"WARNING: {message}", file=sys.stderr)
            self.auth_failed = self.auth_failed or is_auth_failure(str(message))
            note_quality_degrade_text(message)

        def error(self, message):
            print(f"ERROR: {message}", file=sys.stderr)
            self.auth_failed = self.auth_failed or is_auth_failure(str(message))

    logger = AuthLogger()
    try:
        import yt_dlp
        # Exclude --batch-file from API parsing: `urls` is the preflight
        # snapshot, so the final phase never rereads a mutable batch file.
        api_args = []
        skip_batch_value = False
        for arg in args:
            if skip_batch_value:
                skip_batch_value = False
                continue
            if arg in ("-a", "--batch-file"):
                skip_batch_value = True
                continue
            if arg.startswith("-a=") or arg.startswith("--batch-file="):
                continue
            api_args.append(arg)
        parsed = yt_dlp.parse_options(["--ignore-config"] + api_args)
        ydl_opts = dict(parsed.ydl_opts)
        user_match_filter = ydl_opts.get("match_filter")
        ydl_opts["match_filter"] = make_final_blocklist_filter(blocklist, user_match_filter)
        # The internal guard raises DownloadCancelled itself. Preserve the
        # user-selected break-on-reject behavior for ordinary match filters.
        ydl_opts["logger"] = logger
        # 防御 4：挂 postprocessor 钩子记录最终产出文件，供下载后规格回验使用。
        register_output_recorder(ydl_opts)
        # 提速：把 yt-dlp 的 http/https 下载器换成小分块多连接实现。
        # 实测 B 站长命连接约 30 秒后开始降速（220 -> 100~160 Mbit/s 并继续
        # 下滑），而 16MB 小块 x 8 路轮流取可全程维持 220+。接入点是 yt-dlp
        # 自己的协议表（PROTOCOL_MAP 里故意没有 http/https 键），不改 yt-dlp
        # 一行代码，也不用伪装成 aria2c。
        # 默认开启：一键就该是快的。任何异常都静默退回原生下载器，绝不更差。
        # 逃生门：DSH_PARALLEL_HTTP=0
        try:
            from parallel_http_fd import install as _install_fast
            _install_fast()
        except Exception as _fast_exc:      # noqa: BLE001
            print(f"[fast] 多连接下载不可用({_fast_exc})，使用原生下载器", file=sys.stderr)
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            return (0 if ydl.download(urls) == 0 else 1), logger.auth_failed
    except KeyboardInterrupt:
        print("[exec] Download interrupted", file=sys.stderr)
        return 130, logger.auth_failed
    except Exception as exc:
        # A deliberate final match_filter rejection is already reported by
        # yt-dlp as a cancellation; do not present it as an internal failure.
        if "Final entry guard rejected" in str(exc) or "download was cancelled" in str(exc).lower():
            return 1, logger.auth_failed
        print(f"[exec] yt-dlp API execution failed: {exc}", file=sys.stderr)
        return 1, logger.auth_failed or is_auth_failure(str(exc))




def run_probe(args: list) -> int:
    """只探测不下载：报告【分P数】与每P标题/时长。

    为什么要有这个正式入口（2026-11 加）：
      包装器内部早就有 --flat-playlist -j 的自检（preflight），
      但**没有对外的探测口**。于是每个调用方都要临时写一个——
      然后各自踩同一个坑：

          yt-dlp -j 对多P视频输出【多行 JSON，一分P一行】。
          只取「第一条 JSON」是很自然的写法，而它只看得见 p01。

      实测代价：把 139.7 分钟的视频（p01 67.0 + p02 72.7）当成 67.0 分钟，
      并因此漏掉另一个分P的全部工作。

      把它做成正式接口，这个坑就只可能踩一次。
    """
    urls = [a for a in args if not a.startswith("-")]
    if not urls:
        print("[probe] 需要至少一个 URL", file=sys.stderr)
        return 2
    context_args = extract_context_args(args)
    rc_all = 0
    for url in urls:
        # **不要加 --flat-playlist**：它为了快而不取每条完整元数据，
        # 于是 title/duration 全空，只能数出分P数、说不出各P多长。
        # 实测对比（BV1Gv4y1X7j3）：
        #   带 --flat-playlist -> 2 条，但 duration 全缺失
        #   不带               -> 2 条，p01 4023s / p02 4361s ✓
        cmd = [YTDLP, "--ignore-config", "-j", "--no-warnings"]
        cmd.extend(context_args)
        cookie_copy = None
        if is_bilibili_url(url):
            # 复用包装器的安全临时副本机制，不直接读原始凭据文件
            cookie_copy = get_safe_cookie_copy(COOKIE_FILE_BILIBILI)
            if cookie_copy:
                cmd.extend(["--cookies", cookie_copy])
        cmd.append(url)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=300)
        finally:
            if cookie_copy and os.path.exists(cookie_copy):
                try:
                    os.remove(cookie_copy)
                except OSError:
                    pass
        entries = []
        for ln in (proc.stdout or "").splitlines():
            s = ln.strip()
            if s.startswith("{"):
                try:
                    entries.append(json.loads(s))
                except json.JSONDecodeError:
                    pass
        if not entries:
            print("[probe] 解析失败 rc=%d：%s"
                  % (proc.returncode, (proc.stderr or "")[-200:].replace("\n", " ")),
                  file=sys.stderr)
            rc_all = 1
            continue
        total = 0.0
        for e in entries:
            try:
                total += float(e.get("duration") or 0)
            except (TypeError, ValueError):
                pass
        print("[probe] %s" % url)
        print("  分P数  : %d" % len(entries))
        for i, e in enumerate(entries, 1):
            try:
                d = float(e.get("duration") or 0)
            except (TypeError, ValueError):
                d = 0.0
            print("    p%02d  %-56s %s" % (i, str(e.get("title") or "")[:54],
                  ("%.1f 分" % (d / 60)) if d else "?"))
        print("  总时长 : %.1f 分 (%.2f 小时)" % (total / 60, total / 3600))
        if len(entries) > 1:
            print("  [!] 多分P：每个分P是【独立视频】——要分别跑流程，")
            print("      输出文件名与缓存键都必须带 pNN，否则互相覆盖/串味。")
    return rc_all

def main():
    args = sys.argv[1:]
    if not args:
        print("Usage: python download.py <yt-dlp args...>", file=sys.stderr)
        print("       python download.py --probe <URL>   # 只探测分P，不下载", file=sys.stderr)
        sys.exit(1)

    #: 探测模式：只报告分P数与每P时长，不下载。见 run_probe 的说明。
    if "--probe" in args:
        sys.exit(run_probe([a for a in args if a != "--probe"]))

    # 低优先级提示：YouTube 按设计不维护长期 Cookie 文件。只提示，不改变任何流程。
    advise_on_youtube_cookie_hygiene()

    try:
        # 1. Parse inputs through yt-dlp itself.  Strict input auditing is
        # activated only while a non-empty blocklist is configured.
        configured_blocklist = load_blocklist()
        blocklist_active = bool(configured_blocklist)
        if blocklist_active:
            all_urls, input_error = collect_auditable_urls(args)
            if input_error:
                print(f"[BLOCKED] Refusing unauditable input: {input_error}", file=sys.stderr)
                sys.exit(1)
            if not all_urls:
                print("[BLOCKED] Refusing request without an auditable URL", file=sys.stderr)
                sys.exit(1)
        else:
            all_urls, input_error = collect_native_urls(args)
            if input_error:
                print(f"[input] Refusing unsupported yt-dlp input: {input_error}", file=sys.stderr)
                sys.exit(1)

        audio_only = is_audio_request(args)
        is_batch = any(a in ("-a", "--batch-file") or a.startswith("-a=") or a.startswith("--batch-file=") for a in args)
        all_urls_parsed = list(all_urls)
        has_youtube = any(is_youtube_url(url) for url in all_urls_parsed)
        has_bilibili = any(is_bilibili_url(url) for url in all_urls_parsed)
        if has_youtube and has_bilibili:
            print("[BLOCKED] Mixed Bilibili/YouTube batch is unsupported; split it by site to preserve cookie isolation", file=sys.stderr)
            sys.exit(1)

        # 自动为 YouTube 配置 Node.js 运行时与 EJS 挑战求解器组件
        if has_youtube:
            js_idx, _, _ = parse_flag(args, ("--js-runtimes",))
            if js_idx is None:
                node_bin = find_node_executable()
                if node_bin:
                    args.extend(["--js-runtimes", f"node:{node_bin}"])
            rc_idx, _, _ = parse_flag(args, ("--remote-components",))
            if rc_idx is None:
                args.extend(["--remote-components", "ejs:github"])

        bili_urls = [url for url in all_urls if is_bilibili_url(url)]
        cookie_file = None

        # 2. Prepare the Bilibili cookie copy before blocklist preflight.  The
        # same copied path remains in args and therefore reaches the preflight
        # and final yt-dlp command identically.
        if bili_urls:
            # 防御 2：B 站 Cookie 回退链。只遍历 B 站凭据来源
            # （命令行 --cookies -> 技能目录 -> browser-auth JSON），
            # 与 YouTube 的 CDP 进程私有临时 Cookie 流程完全隔离。
            cookie_idx, cookie_val, is_eq = parse_flag(args, ("--cookies",))
            if cookie_idx is not None and not cookie_val:
                # 保留原有护栏语义：--cookies 给了但没给值（含 --cookies= 空值），
                # 属于用户错误，直接拒绝。
                print("[cookie] --cookies 缺少有效路径，拒绝执行", file=sys.stderr)
                sys.exit(1)
            resolved_cookie, source_label, cookie_state = resolve_bilibili_cookie_source(cookie_val)
            cookie_file = None
            if resolved_cookie:
                safe = get_safe_cookie_copy(resolved_cookie)
                if not safe:
                    print("[cookie] 无法创建 B 站 Cookie 安全副本，拒绝执行", file=sys.stderr)
                    sys.exit(1)
                if cookie_idx is not None:
                    if is_eq:
                        args[cookie_idx] = f"--cookies={safe}"
                    elif cookie_val:
                        args[cookie_idx + 1] = safe
                    else:
                        args[cookie_idx] = f"--cookies={safe}"
                else:
                    args.extend(["--cookies", safe])
                cookie_file = safe
                if cookie_state != COOKIE_VALID:
                    print(f"[cookie] 警告：Cookie 来源未通过登录校验（{cookie_state}），"
                          f"画质可能降级。来源={source_label}", file=sys.stderr)
            else:
                print("[cookie] 未找到任何 B 站 Cookie 来源，将不带 Cookie 下载，画质大概率降级",
                      file=sys.stderr)

        # 3. Strict preflight returns the same effective guard set installed
        # in the final yt-dlp API session, closing check/use races.
        final_blocklist = set()
        if blocklist_active:
            final_blocklist, blocked = check_blocklist(args)
            if blocked:
                print(f"[BLOCKED] Refusing to download blocked or unauditable video: {blocked}", file=sys.stderr)
                sys.exit(1)

        # 4. High-quality Bilibili format detection only for one non-batch item;
        # never reuse format IDs from one entry for another.
        if len(bili_urls) == 1 and not is_batch:
            target_url = bili_urls[0]
            f_idx, f_val, is_f_eq = parse_flag(args, ("-f", "--format"))
            should_select = f_idx is None or f_val in (
                "bestvideo+bestaudio/best", "best", "bestaudio/best", "bestaudio", "ba/b"
            )
            if should_select:
                context_args = extract_context_args(args)
                best_fmt = select_bilibili_formats(target_url, cookie_file, audio_only, context_args)
                if best_fmt:
                    if f_idx is not None:
                        if is_f_eq:
                            args[f_idx] = f"-f={best_fmt}"
                        elif f_val:
                            args[f_idx + 1] = best_fmt
                        else:
                            args[f_idx] = f"-f={best_fmt}"
                    else:
                        args.extend(["-f", best_fmt])

        # 3. Container format: default to MKV for video downloads if not specified
        if not audio_only:
            merge_idx, _, _ = parse_flag(args, ("--merge-output-format",))
            if merge_idx is None:
                args.extend(["--merge-output-format", "mkv"])

        # 4. Automatic FFmpeg location
        ffmpeg_idx, _, _ = parse_flag(args, ("--ffmpeg-location",))
        if ffmpeg_idx is None and os.path.exists(FFMPEG_LOC):
            args.extend(["--ffmpeg-location", FFMPEG_LOC])

        # 5. The final downloader uses yt-dlp's Python API. Its private
        # match_filter callback is installed after parsing user CLI options,
        # so no user filter can remove it. It checks the actual resolved
        # info_dict immediately before each download.
        has_youtube = any(is_youtube_url(url) for url in all_urls)
        has_bilibili = any(is_bilibili_url(url) for url in all_urls)
        if has_youtube and has_bilibili:
            print("[BLOCKED] Mixed Bilibili/YouTube batch is unsupported; split it by site to preserve cookie isolation", file=sys.stderr)
            sys.exit(1)

        exit_code, auth_failed = run_yt_dlp_api(args, all_urls, final_blocklist)
        # A retry would replay a collection; automatic cookie recovery is only
        if len(all_urls) == 1 and not is_batch:
            parsed_id, parsed_extractor = extract_video_id(all_urls[0])
            # YouTube's playlist is query-driven. A bare canonical video URL
            # (including shorts/live/embed) is safe for a one-time replay.
            query = urlparse(all_urls[0]).query
            single_concrete_video = (
                parsed_id is not None
                and parsed_extractor == "youtube"
                and "list=" not in query
            )
        else:
            single_concrete_video = False
        if exit_code != 0 and auth_failed and has_youtube and single_concrete_video:
            print("[retry] YouTube auth failure detected. Refreshing cookies...", flush=True)
            refreshed_cookie = refresh_youtube_cookies()
            if refreshed_cookie:
                yt_c_idx, yt_c_val, is_c_eq = parse_flag(args, ("--cookies",))
                if yt_c_idx is not None:
                    if is_c_eq:
                        args[yt_c_idx] = f"--cookies={refreshed_cookie}"
                    elif yt_c_val:
                        args[yt_c_idx + 1] = refreshed_cookie
                    else:
                        args[yt_c_idx] = f"--cookies={refreshed_cookie}"
                else:
                    args.extend(["--cookies", refreshed_cookie])
                print("[retry] Retrying one concrete video with fresh cookies...", flush=True)
                exit_code, _ = run_yt_dlp_api(args, all_urls, final_blocklist)
        elif exit_code != 0 and auth_failed and has_youtube:
            print("[retry] YouTube auth failure in a playlist/multi-item request; refusing automatic replay.", file=sys.stderr)
        # 防御 4：下载结束后对真实产出文件做规格回验（不删除文件）。
        if has_bilibili:
            verify_downloaded_outputs()
        sys.exit(exit_code)

    finally:
        _cleanup_tmp_files()


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Unified Cookie / Chrome CDP / Bilibili keepalive & shared runtime helpers.

CLI usage:
  python cookies.py check [--auto] [--harvest] [--json] [--quiet] [--port 9222] [--proxy URL]
  python cookies.py harvest [--check] [--port 9222] [--proxy URL]
  python cookies.py export --output cookies.txt [--domain bilibili.com] [--port 9222]

Exit codes (check):
  0 OK / 1 expiring (<= 14 days) / 2 invalid or missing / 3 network unknown
"""

import argparse
import asyncio
import atexit
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SKILL_DIR = os.path.dirname(SCRIPT_DIR)

PYTHON = r"C:\Users\kangdy\.dsh\binaries\python\versions\3.13.12\python.exe"
FFMPEG_LOC = r"C:\Users\kangdy\.dsh\binaries\ffmpeg"
ARIA2_LOC = r"C:\Users\kangdy\.dsh\binaries\aria2"
DANMAKU_FACTORY = r"C:\Users\kangdy\.dsh\binaries\DanmakuFactory-CLI\DanmakuFactory_REL1.70CLI.exe"
DANMAKU_SCRIPT = os.path.join(SCRIPT_DIR, "danmaku.py")

ACCOUNT_FILE = os.path.join(SCRIPT_DIR, "cookies_bilibili_account.json")
NETSCAPE_FILE = os.path.join(SCRIPT_DIR, "cookies_bilibili.txt")
BLOCKLIST_FILE = os.path.join(SCRIPT_DIR, "blocklist.txt")

_DSH_HOME = os.environ.get("DSH_HOME") or os.path.join(
    os.environ.get("USERPROFILE") or os.path.expanduser("~"), ".dsh"
)
STATE_DIR = os.path.join(_DSH_HOME, "video-downloader")
STATE_FILE = os.path.join(STATE_DIR, "keepalive.json")
WARN_DAYS = 14

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
BILI_COOKIE_NAMES = ("SESSDATA", "bili_jct", "buvid3", "buvid4", "_uuid", "bili_ticket", "DedeUserID")
BILI_ESSENTIAL = ("SESSDATA",)
BILI_SUPPORTING = ("bili_jct", "DedeUserID")

COOKIE_VALID = "VALID"
COOKIE_INVALID = "INVALID"
COOKIE_UNKNOWN = "UNKNOWN"

_ACTIVE_TMP_FILES: set[str] = set()


# ── Shared logging, temp files, proxy & media-probe helpers ──────────────


def register_tmp_file(path: str) -> None:
    if path:
        _ACTIVE_TMP_FILES.add(path)


def cleanup_tmp_files() -> None:
    for path in list(_ACTIVE_TMP_FILES):
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass
    _ACTIVE_TMP_FILES.clear()


atexit.register(cleanup_tmp_files)


def log(tag: str, message: str) -> None:
    print(f"[{tag}] {message}", flush=True)


def warn(message: str) -> None:
    print(f"[WARN] {message}", flush=True)


def safe_float(val, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None else default
    except (ValueError, TypeError):
        return default


def parse_flag(args: list[str], flag_names: tuple[str, ...]) -> tuple[int | None, str | None, bool]:
    """Find the LAST occurrence of a flag before '--'. Returns (idx, val, is_equals)."""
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


def remove_flag(args: list[str], idx: int, is_eq: bool, has_val: bool) -> None:
    if is_eq or not has_val:
        args.pop(idx)
    else:
        args.pop(idx + 1)
        args.pop(idx)


def extract_proxy(args: list[str]) -> str | None:
    """Return None (not set), '' (explicit --proxy= direct), or proxy URL."""
    idx, val, is_eq = parse_flag(args, ("--proxy",))
    if idx is None:
        return None
    if is_eq:
        return val or ""
    return "" if val is None else val


def proxy_handlers(proxy: str | None) -> list:
    """Honor explicit `--proxy=` direct connections on Windows (bypass HKCU registry proxy)."""
    if proxy is None:
        return []
    if proxy == "":
        return [urllib.request.ProxyHandler({})]
    return [urllib.request.ProxyHandler({"http": proxy, "https": proxy})]


def build_opener(proxy: str | None):
    return urllib.request.build_opener(*proxy_handlers(proxy))


def ffmpeg_path() -> str | None:
    for name in ("ffmpeg.exe", "ffmpeg"):
        candidate = os.path.join(FFMPEG_LOC, name) if FFMPEG_LOC else None
        if candidate and os.path.exists(candidate):
            return candidate
    return shutil.which("ffmpeg")


def ffprobe_path() -> str | None:
    for name in ("ffprobe.exe", "ffprobe"):
        candidate = os.path.join(FFMPEG_LOC, name) if FFMPEG_LOC else None
        if candidate and os.path.exists(candidate):
            return candidate
    return shutil.which("ffprobe")


def parse_frame_rate(value) -> float:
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


def fps_tier(fps: float) -> str:
    if fps >= 50:
        return "60档(>=50fps)"
    if fps >= 24:
        return "30档(24-49fps)"
    return "低帧率(<24fps)"


def probe_media_specs(file_path: str, timeout: int = 60) -> dict | None:
    ffprobe = ffprobe_path()
    if not ffprobe:
        return None
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-print_format", "json", "-show_streams", "-show_format", file_path],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None


def make_temp_cookie_copy(src_path: str, prefix: str = "bili_cookie_") -> str | None:
    if not src_path or not os.path.exists(src_path):
        return None
    dst = None
    try:
        fd, dst = tempfile.mkstemp(prefix=prefix, suffix=".txt")
        os.close(fd)
        shutil.copyfile(src_path, dst)
        register_tmp_file(dst)
        return dst
    except Exception as exc:
        if dst and os.path.exists(dst):
            try:
                os.remove(dst)
            except OSError:
                pass
        print(f"[cookie] 警告：无法创建安全 Cookie 临时文件 ({exc})", file=sys.stderr)
        return None


def _write_temp_netscape(lines: list[str], prefix: str = "cookie_") -> str | None:
    dst = None
    fd = None
    try:
        fd, dst = tempfile.mkstemp(prefix=prefix, suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fd = None
            fh.write("\n".join(lines) + "\n")
        register_tmp_file(dst)
        return dst
    except OSError as exc:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if dst and os.path.exists(dst):
            try:
                os.remove(dst)
            except OSError:
                pass
        print(f"[cookie] 警告：无法写入临时 Cookie 文件 ({exc})", file=sys.stderr)
        return None


# ── Account storage, Netscape conversion & Bilibili nav check ────────────


def _dsh_home_candidates() -> list[str]:
    return [
        os.path.dirname(os.path.dirname(SKILL_DIR)),
        os.path.join(os.path.expanduser("~"), ".dsh"),
    ]


def resolve_browser_auth_json(filename: str) -> str:
    candidates = [os.path.join(root, "browser-auth", filename) for root in _dsh_home_candidates()]
    for c in candidates:
        if os.path.exists(c):
            return c
    return candidates[0]


def resolve_biliwhale_credentials() -> str | None:
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    path = os.path.join(home, ".bili-ai", "credentials.json")
    return path if os.path.exists(path) else None


BILI_OWN_ACCOUNT_JSON = ACCOUNT_FILE
BILI_WHALE_CREDENTIALS = resolve_biliwhale_credentials()
BROWSER_AUTH_BILIBILI_JSON = resolve_browser_auth_json("bilibili.json")


def load_bili_account(path: str = ACCOUNT_FILE) -> dict | None:
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return None
    return data if isinstance(data, dict) and data.get("sessdata") and data.get("bili_jct") else None


def save_bili_account(data: dict, path: str = ACCOUNT_FILE) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    os.replace(tmp, path)


def bili_cookie_header(account: dict | None = None) -> str:
    """Build Cookie header for Bilibili API requests; never prints credentials."""
    if account is None:
        account = load_bili_account()
    if not account:
        return ""
    lowered = {str(k).lower(): v for k, v in account.items()}
    parts = []
    for name in ("SESSDATA", "bili_jct", "buvid3", "buvid4", "DedeUserID"):
        val = lowered.get(name.lower())
        if val:
            parts.append(f"{name}={val}")
    return "; ".join(parts)


def write_bili_netscape(account: dict, path: str = NETSCAPE_FILE) -> int:
    expiry = int(time.time()) + 365 * 24 * 3600
    rows = [
        "# Netscape HTTP Cookie File",
        f"# generated from {os.path.basename(ACCOUNT_FILE)}",
        "",
    ]
    lowered = {str(k).lower(): v for k, v in account.items()}
    written = 0
    for name in BILI_COOKIE_NAMES:
        val = lowered.get(name.lower())
        if not val:
            continue
        rows.append("\t".join([".bilibili.com", "TRUE", "/", "FALSE", str(expiry), name, str(val)]))
        written += 1
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(rows) + "\n")
    return written


def sessdata_expiry(sessdata) -> int | None:
    try:
        parts = urllib.parse.unquote(str(sessdata)).split(",")
        epoch = int(parts[1])
        return epoch if epoch > 1e9 else None
    except Exception:
        return None


def days_left(epoch: int | None) -> int | None:
    return None if not epoch else int((epoch - time.time()) // 86400)


def parse_netscape_rows(path: str) -> tuple[bool, list[tuple[str, ...]]]:
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            lines = [line.rstrip("\n") for line in fh]
    except (OSError, UnicodeError):
        return False, []
    if not lines or not lines[0].startswith("# Netscape HTTP Cookie File"):
        return False, []
    rows = []
    for line in lines[1:]:
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) == 7:
            rows.append(tuple(fields))
    return True, rows


def inspect_bili_netscape(path: str) -> tuple[bool, str, dict]:
    header_ok, rows = parse_netscape_rows(path)
    if not header_ok:
        return False, "不是合法的 Netscape Cookie 文件（缺少文件头）", {}
    now = time.time()
    jar: dict[str, str] = {}
    expired_essential: list[str] = []
    for domain, include_sub, _path_val, secure, expiry, name, value in rows:
        norm = str(domain).lstrip(".").lower()
        if not (norm == "bilibili.com" or norm.endswith(".bilibili.com")):
            continue
        if include_sub not in ("TRUE", "FALSE") or secure not in ("TRUE", "FALSE"):
            return False, "Netscape 行格式非法（布尔列须为 TRUE/FALSE）", {}
        if not name:
            continue
        try:
            exp = int(expiry)
        except ValueError:
            return False, "Netscape 行的 expires 列不是整数", {}
        if exp != 0 and exp <= now:
            if name in BILI_ESSENTIAL:
                expired_essential.append(name)
            continue
        jar[name] = value

    if not jar:
        return False, "文件中没有 .bilibili.com 域的有效 Cookie 行", {}
    missing = [n for n in BILI_ESSENTIAL if n not in jar]
    if missing:
        detail = "缺少关键登录字段 " + ",".join(missing)
        detail += f"（{','.join(expired_essential)} 已过期）" if expired_essential else "（未登录快照）"
        return False, detail, jar
    supporting = [n for n in BILI_SUPPORTING if n not in jar]
    reason = "含有效 SESSDATA" + (f"；缺次要字段 {','.join(supporting)}" if supporting else "")
    return True, reason, jar


def json_to_netscape_lines(json_path: str) -> tuple[list[str] | None, str | None]:
    """Convert either flat Bilibili credential JSON or Playwright cookies JSON to Netscape lines."""
    try:
        with open(json_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return None, f"读取/解析 JSON 失败: {type(exc).__name__}: {exc}"

    if isinstance(data, dict) and not isinstance(data.get("cookies"), list):
        canonical = {
            "sessdata": "SESSDATA", "bili_jct": "bili_jct", "buvid3": "buvid3",
            "buvid4": "buvid4", "_uuid": "_uuid", "bili_ticket": "bili_ticket",
            "dedeuserid": "DedeUserID", "dedeuserid__ckmd5": "DedeUserID__ckMd5", "sid": "sid",
        }
        lowered = {str(k).lower(): v for k, v in data.items()}
        if not (lowered.get("sessdata") and lowered.get("bili_jct")):
            return None, "JSON 既无 cookies 数组，也缺少 sessdata/bili_jct"
        expiry = int(time.time()) + 365 * 24 * 3600
        lines = ["# Netscape HTTP Cookie File", f"# generated from {os.path.basename(json_path)}", ""]
        for key, name in canonical.items():
            val = lowered.get(key)
            if val is not None and str(val) != "":
                lines.append("\t".join([".bilibili.com", "TRUE", "/", "FALSE", str(expiry), name, str(val)]))
        return (lines, None) if len(lines) > 3 else (None, "JSON 中没有可用字段")

    cookies = data.get("cookies") if isinstance(data, dict) else data
    if not isinstance(cookies, list):
        return None, "JSON 中没有 cookies 数组"

    default_expiry = int(time.time()) + 365 * 24 * 3600
    lines = ["# Netscape HTTP Cookie File", f"# generated from {os.path.basename(json_path)}", ""]
    seen: dict[tuple[str, str, str], list[str]] = {}
    for entry in cookies:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        domain = str(entry.get("domain") or ".bilibili.com")
        include_sub = "TRUE" if domain.startswith(".") else "FALSE"
        path_val = str(entry.get("path") or "/")
        secure = "TRUE" if entry.get("secure") else "FALSE"
        try:
            exp = int(entry.get("expires") or 0)
        except (TypeError, ValueError):
            exp = 0
        if exp <= 0:
            exp = default_expiry
        val = "" if entry.get("value") is None else str(entry.get("value"))
        seen[(domain, path_val, str(entry["name"]))] = [
            domain, include_sub, path_val, secure, str(exp), str(entry["name"]), val
        ]
    if not seen:
        return None, "JSON 中没有任何可用 Cookie 条目"
    lines.extend("\t".join(row) for row in seen.values())
    return lines, None


def nav_check_jar(cookies_dict: dict, proxy: str | None = None, timeout: int = 12) -> tuple[str, str]:
    """Three-state Bilibili login check: VALID / INVALID / UNKNOWN (honors --proxy=)."""
    header = "; ".join(f"{k}={v}" for k, v in cookies_dict.items() if str(k))
    req = urllib.request.Request(NAV_URL, headers={
        "User-Agent": UA,
        "Referer": "https://www.bilibili.com/",
        "Accept": "application/json, text/plain, */*",
        "Cookie": header,
    })
    try:
        opener = build_opener(proxy)
        with opener.open(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        return COOKIE_UNKNOWN, f"nav 请求失败（网络异常，不代表 Cookie 失效）: {type(exc).__name__}: {exc}"

    code = payload.get("code")
    data = payload.get("data") or {}
    if code == 0 and data.get("isLogin") is True:
        vip = "年度大会员" if (data.get("vipStatus") and str(data.get("vipType")) == "2") else (
            "大会员" if data.get("vipStatus") else "非大会员"
        )
        return COOKIE_VALID, f"{data.get('uname')}（{vip}）mid={data.get('mid')}"
    if code == -101 or (code == 0 and data.get("isLogin") is not True):
        return COOKIE_INVALID, f"未登录/已过期 (code={code} isLogin={data.get('isLogin')})"
    return COOKIE_UNKNOWN, f"nav 业务码异常 code={code} {payload.get('message')}"


def check_bili_cookie_file(cookie_file: str, proxy: str | None = None, timeout: int = 12) -> tuple[str, str]:
    if not cookie_file or not os.path.exists(cookie_file):
        return COOKIE_INVALID, f"Cookie 文件不存在: {cookie_file}"
    ok, reason, jar = inspect_bili_netscape(cookie_file)
    if not ok:
        return COOKIE_INVALID, f"本地结构校验失败: {reason}"
    return nav_check_jar(jar, proxy=proxy, timeout=timeout)


def resolve_bilibili_cookie_source(
    cli_cookie_path: str | None,
    proxy: str | None = None,
) -> tuple[str | None, str | None, str]:
    """Resolve Bilibili cookie across 5 priority sources and return an isolated temp copy.

    Priority:
      1. CLI --cookies
      2. scripts/cookies_bilibili_account.json (primary self-owned)
      3. scripts/cookies_bilibili.txt
      4. %USERPROFILE%/.bili-ai/credentials.json (optional)
      5. %DSH_HOME%/browser-auth/bilibili.json (optional)
    """
    candidates: list[tuple[str, str]] = []
    if cli_cookie_path:
        candidates.append((cli_cookie_path, "命令行 --cookies"))
    if BILI_OWN_ACCOUNT_JSON and os.path.exists(BILI_OWN_ACCOUNT_JSON):
        candidates.append((BILI_OWN_ACCOUNT_JSON, "自有账号 (cookies_bilibili_account.json)"))
    if NETSCAPE_FILE and os.path.exists(NETSCAPE_FILE):
        candidates.append((NETSCAPE_FILE, "技能目录 (cookies_bilibili.txt)"))
    if BILI_WHALE_CREDENTIALS and os.path.exists(BILI_WHALE_CREDENTIALS):
        candidates.append((BILI_WHALE_CREDENTIALS, "bili-whale (~/.bili-ai/credentials.json)"))
    if BROWSER_AUTH_BILIBILI_JSON and os.path.exists(BROWSER_AUTH_BILIBILI_JSON):
        candidates.append((BROWSER_AUTH_BILIBILI_JSON, "browser-auth/bilibili.json"))

    if not candidates:
        warn("未找到任何 B 站 Cookie 来源，将不带 Cookie 下载，画质可能降级")
        return None, None, COOKIE_INVALID

    first_existing: tuple[str, str, str, bool] | None = None
    for path, label in candidates:
        if not os.path.exists(path):
            continue
        is_temp = False
        usable_path = path
        if path.lower().endswith(".json"):
            lines, err = json_to_netscape_lines(path)
            if err or not lines:
                warn(f"跳过无效 JSON Cookie: {label} ({err})")
                continue
            usable_path = _write_temp_netscape(lines, prefix="bili_cookie_")
            if not usable_path:
                continue
            is_temp = True

        state, detail = check_bili_cookie_file(usable_path, proxy=proxy)
        log("cookie", f"{state} - {detail} [{label}]")
        if state == COOKIE_VALID:
            final_path = usable_path if is_temp else make_temp_cookie_copy(usable_path)
            if not final_path:
                continue
            return final_path, label, state

        if first_existing is None:
            first_existing = (usable_path, label, state, is_temp)
        elif is_temp:
            _ACTIVE_TMP_FILES.discard(usable_path)
            try:
                os.remove(usable_path)
            except OSError:
                pass

    if first_existing is not None:
        path, label, state, is_temp = first_existing
        final_path = path if is_temp else make_temp_cookie_copy(path)
        if final_path:
            warn(f"无通过校验的来源，退回 [{label}] ({state})，画质可能降级")
            return final_path, label, state

    warn("Cookie 回退链全部失败，将不带 Cookie 下载，画质可能降级")
    return None, None, COOKIE_INVALID


# ── Pure-Python Chrome CDP cookie extraction (no Node, no new tab) ───────


def _cdp_get_json(host: str, port: int, path: str, timeout: float = 3.0):
    netloc = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    url = f"http://{netloc}{path}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _cdp_pick_ws_url(port: int = 9222, timeout: float = 3.0) -> tuple[str, str, bool]:
    """Find CDP WebSocket URL across ::1 / 127.0.0.1 / localhost without opening a new tab.

    Returns (ws_url, host, is_browser_ws).
    """
    for host in ("::1", "127.0.0.1", "localhost"):
        try:
            pages = _cdp_get_json(host, port, "/json/list", timeout=timeout)
            if isinstance(pages, list) and pages:
                page = next((t for t in pages if t.get("type") == "page" and t.get("webSocketDebuggerUrl")), None)
                page = page or next((t for t in pages if t.get("webSocketDebuggerUrl")), None)
                if page:
                    ws_url = page["webSocketDebuggerUrl"].replace(
                        "[0000:0000:0000:0000:0000:0000:0000:0001]", f"[{host}]"
                    )
                    return ws_url, host, False
        except Exception:
            pass
        try:
            info = _cdp_get_json(host, port, "/json/version", timeout=timeout)
            if isinstance(info, dict) and info.get("webSocketDebuggerUrl"):
                ws_url = info["webSocketDebuggerUrl"].replace(
                    "[0000:0000:0000:0000:0000:0000:0000:0001]", f"[{host}]"
                )
                return ws_url, host, True
        except Exception:
            pass
    raise RuntimeError(f"连不上 Chrome 调试端口 {port}（确认 Chrome/Brave 以 --remote-debugging-port={port} 启动）")


async def _cdp_fetch_cookies_async(port: int = 9222, timeout: float = 10.0) -> tuple[list[dict], str]:
    import websockets

    ws_url, host, is_browser = _cdp_pick_ws_url(port=port, timeout=min(4.0, timeout))
    method = "Storage.getCookies" if is_browser else "Network.getAllCookies"
    async with websockets.connect(ws_url, open_timeout=timeout, close_timeout=2, max_size=32 * 1024 * 1024) as ws:
        await ws.send(json.dumps({"id": 1, "method": method, "params": {}}))
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            rem = deadline - asyncio.get_running_loop().time()
            if rem <= 0:
                raise TimeoutError(f"CDP {method} 响应超时")
            raw = await asyncio.wait_for(ws.recv(), timeout=rem)
            msg = json.loads(raw)
            if msg.get("id") == 1:
                if msg.get("error"):
                    raise RuntimeError(f"CDP 错误: {msg['error']}")
                cookies = (msg.get("result") or {}).get("cookies") or []
                return cookies, f"cdp:{host}:{port}"


def cdp_get_all_cookies(port: int = 9222, timeout: float = 10.0) -> tuple[list[dict], str]:
    return asyncio.run(_cdp_fetch_cookies_async(port=port, timeout=timeout))


def _cookies_to_netscape_lines(cookies: list[dict], domain_filter: str | None = None) -> list[str]:
    if domain_filter:
        df = domain_filter.lstrip(".").lower()
        filtered = [c for c in cookies if df in str(c.get("domain") or "").lower()]
    else:
        filtered = list(cookies)
    lines = ["# Netscape HTTP Cookie File", "#", ""]
    for c in filtered:
        d = str(c.get("domain") or "")
        if d and not d.startswith("."):
            d = "." + d
        p = str(c.get("path") or "/")
        s = "TRUE" if c.get("secure") else "FALSE"
        e = int(c.get("expires") or 0)
        if e <= 0:
            e = int(time.time()) + 365 * 24 * 3600
        lines.append(f"{d}\tTRUE\t{p}\t{s}\t{e}\t{c['name']}\t{c['value']}")
    return lines


def export_cdp_cookies(output_file: str, domain_filter: str | None = None, port: int = 9222) -> tuple[str, int]:
    all_cookies, _source = cdp_get_all_cookies(port=port)
    lines = _cookies_to_netscape_lines(all_cookies, domain_filter=domain_filter)
    out_path = output_file if os.path.isabs(output_file) else os.path.join(SCRIPT_DIR, output_file)
    with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return out_path, max(0, len(lines) - 3)


def harvest_bilibili_from_cdp(port: int = 9222, check_only: bool = False, proxy: str | None = None) -> dict:
    all_cookies, source = cdp_get_all_cookies(port=port)
    want = ("SESSDATA", "bili_jct", "buvid3", "buvid4", "_uuid", "DedeUserID", "bili_ticket")
    jar: dict[str, str] = {}
    for c in all_cookies:
        domain = str(c.get("domain") or "")
        if "bilibili" not in domain.lower():
            continue
        name = c.get("name")
        if name in want and (name not in jar or domain == ".bilibili.com"):
            jar[name] = c.get("value", "")

    if not jar.get("SESSDATA") or not jar.get("bili_jct"):
        raise RuntimeError("浏览器里没有 B 站登录态（SESSDATA/bili_jct 缺失）")

    state, detail = nav_check_jar(jar, proxy=proxy)
    expiry = sessdata_expiry(jar["SESSDATA"])
    left = days_left(expiry)
    result = {
        "source": source,
        "state": state,
        "detail": detail,
        "expiry": expiry,
        "days_left": left,
        "written": 0,
    }
    if not check_only:
        acc = load_bili_account() or {}
        acc["sessdata"] = jar["SESSDATA"]
        acc["bili_jct"] = jar["bili_jct"]
        for key in ("buvid3", "buvid4", "_uuid", "DedeUserID", "bili_ticket"):
            if jar.get(key):
                acc[key] = jar[key]
        if state == COOKIE_VALID and "（" in detail:
            acc["uname"] = detail.split("（", 1)[0]
        if "mid=" in detail:
            acc["mid"] = detail.rsplit("mid=", 1)[-1].strip()
        acc["harvested_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        acc["harvest_source"] = source
        save_bili_account(acc)
        result["written"] = write_bili_netscape(acc)
    return result


def load_youtube_cookie_snapshot() -> io.StringIO | None:
    lines, _ = json_to_netscape_lines(resolve_browser_auth_json("youtube.json"))
    if not lines:
        return None
    rows = []
    now = time.time()
    for line in lines[3:]:
        fields = line.split("\t")
        if len(fields) != 7 or "\n" in line or "\r" in line:
            continue
        domain, _, path_val, _, expires, name, value = fields
        host = domain.lstrip(".").lower()
        if (host == "youtube.com" or host.endswith(".youtube.com")) and (
            path_val.startswith("/") and name and value and (expires == "0" or int(expires) > now)
        ):
            rows.append(line)
    return io.StringIO("\n".join([lines[0], "", *rows, ""])) if rows else None


# ── Keepalive state & CLI ────────────────────────────────────────────────


def _write_state(report: dict) -> None:
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    except OSError:
        pass


def _fmt_epoch(epoch: int | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(epoch)) if epoch else "未知"


def _cmd_check(args) -> int:
    def say(*parts):
        if not args.quiet:
            print(*parts)

    account = load_bili_account()
    if not account:
        print(f"没有自有账号文件: {ACCOUNT_FILE}", file=sys.stderr)
        print("  运行 cookies.py harvest（Chrome 需带 --remote-debugging-port=9222）同步登录态", file=sys.stderr)
        return 2

    expiry = sessdata_expiry(account.get("sessdata"))
    left = days_left(expiry)
    jar = {"SESSDATA": account["sessdata"], "bili_jct": account["bili_jct"]}
    if account.get("buvid3"):
        jar["buvid3"] = account["buvid3"]
    state, detail = nav_check_jar(jar, proxy=args.proxy)

    need = state == COOKIE_INVALID or (left is not None and left <= WARN_DAYS)
    if args.harvest or (args.auto and need):
        say("→ 尝试从 Chrome CDP 同步 B 站登录态…")
        try:
            res = harvest_bilibili_from_cdp(port=args.port, check_only=False, proxy=args.proxy)
            account = load_bili_account() or account
            expiry, left, state, detail = res["expiry"], res["days_left"], res["state"], res["detail"]
            say(f"  已同步: {detail} | 剩余 {left} 天")
        except Exception as exc:
            say(f"  同步失败: {exc}")

    report = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "uname": detail.split("（", 1)[0] if state == COOKIE_VALID else None,
        "state": state,
        "detail": detail,
        "sessdataExpiresAt": _fmt_epoch(expiry),
        "daysLeft": left,
        "warnDays": WARN_DAYS,
        "accountFile": ACCOUNT_FILE,
    }
    if state == COOKIE_INVALID:
        report["verdict"], code = "NEED_LOGIN", 2
        say(f"✗ 登录态失效：{detail}（到期 {_fmt_epoch(expiry)}，剩余 {left} 天）")
    elif state == COOKIE_UNKNOWN:
        report["verdict"], code = "UNKNOWN", 3
        say(f"? 无法确认（网络异常，不代表失效）：{detail}")
    elif left is not None and left <= WARN_DAYS:
        report["verdict"], code = "EXPIRING", 1
        say(f"✓ 登录态有效：{detail} | ⚠ 仅剩 {left} 天（{_fmt_epoch(expiry)}）")
    else:
        report["verdict"], code = "OK", 0
        say(f"✓ 登录态有效：{detail} | 到期 {_fmt_epoch(expiry)}（剩余 {left} 天）")

    _write_state(report)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif not args.quiet:
        print(f"状态文件: {STATE_FILE}")
    return code


def _cmd_harvest(args) -> int:
    try:
        res = harvest_bilibili_from_cdp(port=args.port, check_only=args.check, proxy=args.proxy)
    except Exception as exc:
        print(f"同步失败: {exc}", file=sys.stderr)
        return 3
    print(f"浏览器登录态: {res['detail']} | 到期 {_fmt_epoch(res['expiry'])}，剩余 {res['days_left']} 天")
    if args.check:
        print("（--check：未写入）")
        return 0
    print(f"已写入 {os.path.basename(ACCOUNT_FILE)} 与 {os.path.basename(NETSCAPE_FILE)}（{res['written']} 条）")
    return 0 if res["state"] == COOKIE_VALID else 4


def _cmd_export(args) -> int:
    try:
        out_path, count = export_cdp_cookies(args.output, domain_filter=args.domain, port=args.port)
    except Exception as exc:
        print(f"导出失败: {exc}", file=sys.stderr)
        return 3
    print(f"已导出 {count} 条 Cookie -> {out_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="B 站登录态体检/同步 与 Chrome CDP 通用 Cookie 导出")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check", help="检查 B 站自有登录态与到期倒计时（计划任务入口）")
    c.add_argument("--auto", action="store_true", help="失效或剩余 <=14 天时自动从 Chrome CDP 同步")
    c.add_argument("--harvest", action="store_true", help="强制从 Chrome CDP 同步一次")
    c.add_argument("--json", action="store_true", help="输出 JSON 报告")
    c.add_argument("--quiet", action="store_true", help="静默模式（仅错误输出）")
    c.add_argument("--port", type=int, default=9222, help="Chrome 调试端口（默认 9222）")
    c.add_argument("--proxy", default=None, help="代理地址；传 --proxy= 强制直连")

    h = sub.add_parser("harvest", help="从调试端口 Chrome 同步 B 站登录态到自有账号与 Netscape 文件")
    h.add_argument("--check", action="store_true", help="只检查，不写入")
    h.add_argument("--port", type=int, default=9222, help="Chrome 调试端口（默认 9222）")
    h.add_argument("--proxy", default=None, help="代理地址；传 --proxy= 强制直连")

    e = sub.add_parser("export", help="从调试端口 Chrome 导出 Netscape Cookie 文件")
    e.add_argument("--output", required=True, help="输出文件路径（相对路径默认落在 scripts/）")
    e.add_argument("--domain", help="只导出匹配域名的 Cookie（如 bilibili.com / youtube.com）")
    e.add_argument("--port", type=int, default=9222, help="Chrome 调试端口（默认 9222）")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return {"check": _cmd_check, "harvest": _cmd_harvest, "export": _cmd_export}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())

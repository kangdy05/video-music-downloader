#!/usr/bin/env python3
"""Unified yt-dlp download wrapper for video-music-downloader.

Handles:
  - aria2c multi-connection http/https downloads (yields to caller --downloader; DSH_ARIA2=0 disables)
  - Bilibili 5-source cookie fallback + in-process high-spec format selection (8K/DV/HDR/4K/Atmos/Hi-Res) + ffprobe spec check
  - Non-bypassable blocklist (offline AV->BV + direct URL fast check + YoutubeDL match_filter)
  - YouTube Node/local EJS auto-config and scoped in-memory cookie recovery
  - Site direct-stream bridge (resolve_stream.py for registered missav family hosts)
  - Auto Bilibili danmaku attachment (danmaku.py; --no-danmaku disables)
  - Multi-part download & lossless concat merge (merge_parts.py: --parts / --merge-parts / --merge-title)

Usage:
  python download.py [--parts [RANGE]] [--merge-parts [DIR]] [--merge-title NAME] [--no-danmaku] <yt-dlp args...>
  python download.py --probe <URL>
  python download.py --merge-parts <DIR>
"""

import os
import re
import shutil
import subprocess
import sys
import urllib.request
from contextlib import contextmanager, nullcontext
from urllib.parse import parse_qs, urlparse

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)
_RUNTIME_DIR = os.path.join(os.path.dirname(_SCRIPT_DIR), "runtime")
if _RUNTIME_DIR not in sys.path:
    sys.path.insert(0, _RUNTIME_DIR)

import cookies as ck
import merge_parts as mp

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

USAGE_EXIT = mp.USAGE_EXIT
MERGE_EXIT = mp.MERGE_EXIT
RESOLVE_DEFAULT_OUTPUT_DIR = "D:/Users/kangdy/Downloads/video-downloads"

LAST_RESOLVED_STREAMS: dict[str, dict] = {}
_PRODUCED_MEDIA_INFO: list[dict] = []
_PRODUCED_MEDIA_KEYS: set[str] = set()
_SELECTED_SPECS: dict[str, dict] = {}

_BV_ID_RE = re.compile(r"^(BV[0-9A-Za-z]+)(?:_p(\d+))?$", re.IGNORECASE)
_URL_PAGE_RE = re.compile(r"[?&]p=(\d+)")

# Bilibili offline AV -> BV deterministic codec (2024+ XOR/MASK algorithm)
_XOR_CODE = 23442827791579
_MAX_AID = 1 << 51
_ALPHABET = "FcwAPNKTMug3GV5Lj7EJnHpWsx4tb8haYeviqBz6rkCy12mUSDQX9RdoZf"
_ENCODE_MAP = (8, 7, 0, 5, 1, 3, 2, 4, 6)

YOUTUBE_SIGNIN_REQUIRED = re.compile(r"Sign in to confirm you[’']re not a bot", re.IGNORECASE)
QUALITY_DEGRADE_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"are missing; you have to become a premium member",
        r"you have to become a premium member",
        r"大会员",
    )
]

_CODEC_ALIASES = {
    "mp4a": "aac",
    "aac": "aac",
    "flac": "flac",
    "ec-3": "eac3",
    "eac3": "eac3",
    "ac-3": "ac3",
    "avc1": "h264",
    "h264": "h264",
    "hev1": "hevc",
    "hvc1": "hevc",
    "hevc": "hevc",
    "av01": "av1",
    "av1": "av1",
    "vp09": "vp9",
    "vp9": "vp9",
}


def _norm_codec(name: str | None) -> str:
    raw = str(name or "").lower().split(".")[0].strip()
    return _CODEC_ALIASES.get(raw, raw)


# ── Offline AV->BV & non-bypassable blocklist ────────────────────────────


def av_to_bv(aid: int | str) -> str | None:
    if isinstance(aid, str):
        raw = aid.strip().lower()
        if raw.startswith("av"):
            raw = raw[2:]
        if not raw.isdigit():
            return None
        num = int(raw)
    elif isinstance(aid, int) and aid > 0:
        num = aid
    else:
        return None
    if num <= 0 or num >= _MAX_AID:
        return None
    bvid = [""] * 9
    tmp = (_MAX_AID | num) ^ _XOR_CODE
    for pos in _ENCODE_MAP:
        bvid[pos] = _ALPHABET[tmp % len(_ALPHABET)]
        tmp //= len(_ALPHABET)
    return "BV1" + "".join(bvid)


def is_domain_match(host: str | None, root_domain: str, exact_hosts: tuple = ()) -> bool:
    if not host:
        return False
    h = host.lower()
    return h in exact_hosts or h == root_domain or h.endswith("." + root_domain)


def is_bilibili_url(url: str) -> bool:
    try:
        return is_domain_match(urlparse(url).hostname, "bilibili.com", ("b23.tv", "www.b23.tv"))
    except Exception:
        return False


def is_youtube_url(url: str) -> bool:
    try:
        return is_domain_match(urlparse(url).hostname, "youtube.com", ("youtu.be", "www.youtu.be"))
    except Exception:
        return False


def expand_short_url(url: str, proxy: str | None = None) -> str | None:
    try:
        host = (urlparse(url).hostname or "").lower()
        if host in ("b23.tv", "www.b23.tv"):
            opener = ck.build_opener(proxy)
            req = urllib.request.Request(url, headers={"User-Agent": ck.UA})
            with opener.open(req, timeout=8) as resp:
                return resp.geturl()
    except Exception:
        return None
    return url


def extract_video_id(
    url: str,
    proxy: str | None = None,
    *,
    expand_short: bool = True,
) -> tuple[str | None, str | None]:
    try:
        host_init = (urlparse(url).hostname or "").lower()
        resolved = url
        if host_init in ("b23.tv", "www.b23.tv"):
            if not expand_short:
                return None, "bilibili"
            expanded = expand_short_url(url, proxy)
            if not expanded:
                return "__UNRESOLVED_SHORT_URL__", "bilibili"
            resolved = expanded

        u = urlparse(resolved)
        path, host = u.path, (u.hostname or "").lower()
        if host == "bilibili.com" or host.endswith(".bilibili.com"):
            m_bv = re.search(r"/(BV[0-9a-zA-Z]+)", path)
            if m_bv:
                return m_bv.group(1), "bilibili"
            m_av = re.search(r"/(av\d+)", path, re.IGNORECASE)
            if m_av:
                return m_av.group(1).lower(), "bilibili"
        if host == "youtu.be":
            parts = [p for p in path.split("/") if p]
            if parts:
                return parts[0], "youtube"
        if host == "youtube.com" or host.endswith(".youtube.com"):
            for prefix in ("/embed/", "/shorts/", "/live/"):
                if path.startswith(prefix):
                    parts = [p for p in path[len(prefix):].split("/") if p]
                    if parts:
                        return parts[0], "youtube"
            m_yt = re.search(r"(?:^|&)v=([^&]+)", u.query)
            if m_yt:
                return m_yt.group(1), "youtube"
    except Exception:
        pass
    return None, None


def load_blocklist(blocklist_file: str | None = None) -> set[str]:
    path = blocklist_file or ck.BLOCKLIST_FILE
    if not os.path.exists(path):
        if os.environ.get("VIDEO_DOWNLOADER_REQUIRE_BLOCKLIST") == "1":
            print("[blocklist] 黑名单文件缺失，严格模式拒绝所有下载", file=sys.stderr)
            return {"__FAIL_CLOSED_ALL__"}
        return set()
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            return {line.strip() for line in fh if line.strip() and not line.strip().startswith("#")}
    except Exception as exc:
        print(f"[blocklist] 无法读取黑名单 ({exc})，拒绝所有下载", file=sys.stderr)
        return {"__FAIL_CLOSED_ALL__"}


def _split_blocklist(blocklist: set[str]) -> tuple[set[str], set[str], dict[str, set[str]]]:
    exact, av_ids = set(), set()
    scoped: dict[str, set[str]] = {"bilibili": set(), "youtube": set()}
    for entry in blocklist:
        prefix, sep, val = entry.partition(":")
        if sep and prefix.lower() in scoped and val:
            scoped[prefix.lower()].add(val.lower())
        elif entry.lower().startswith("av"):
            av_ids.add(entry.lower())
        else:
            exact.add(entry)
    return exact, av_ids, scoped


def build_effective_blocklist(raw_blocklist: set[str] | None = None) -> tuple[set[str] | None, str | None]:
    blocklist = load_blocklist() if raw_blocklist is None else set(raw_blocklist)
    if not blocklist:
        return set(), None
    if "__FAIL_CLOSED_ALL__" in blocklist:
        return None, "BLOCKLIST_FILE_UNREADABLE"
    _, av_ids, scoped = _split_blocklist(blocklist)
    mapped = set()
    for av_id in av_ids:
        bvid = av_to_bv(av_id)
        if bvid:
            mapped.add(bvid)
    for entry in scoped["bilibili"]:
        if entry.startswith("av"):
            bvid = av_to_bv(entry)
            if bvid:
                mapped.add(f"bilibili:{bvid}")
    return blocklist | mapped, None


def entry_matches_blocklist(entry: dict, blocklist: set[str]) -> str | None:
    exact, av_ids, scoped = _split_blocklist(blocklist)
    ext_raw = str(entry.get("extractor_key") or entry.get("extractor") or "").lower()
    extractor = "bilibili" if "bili" in ext_raw else ("youtube" if "youtube" in ext_raw else "")

    idents: list[str] = []
    for key in ("id", "display_id", "bvid", "webpage_url_basename"):
        val = entry.get(key)
        if val is not None:
            text = str(val)
            idents.append(text)
            m = _BV_ID_RE.match(text)
            if m and m.group(1) != text:
                idents.append(m.group(1))
    for key in ("aid", "avid"):
        if entry.get(key) is not None:
            idents.append(f"av{entry[key]}")
    for key in ("webpage_url", "original_url", "url"):
        val = entry.get(key)
        if val:
            extracted, url_ext = extract_video_id(str(val), expand_short=False)
            if extracted and url_ext:
                idents.append(extracted)
                extractor = extractor or url_ext

    for ident in idents:
        if ident in exact:
            return ident
        low = ident.lower()
        if low in av_ids:
            return low
        if extractor and low in scoped.get(extractor, set()):
            return f"{extractor}:{ident}"
    return None


def check_direct_urls(urls: list[str], effective_blocklist: set[str], proxy: str | None = None) -> str | None:
    if not effective_blocklist:
        return None
    exact, av_ids, scoped = _split_blocklist(effective_blocklist)
    for url in urls:
        direct_id, direct_ext = extract_video_id(url, proxy)
        if direct_id == "__UNRESOLVED_SHORT_URL__" or not direct_id:
            continue
        if (
            direct_id in exact
            or direct_id.lower() in av_ids
            or (direct_ext in scoped and direct_id.lower() in scoped[direct_ext])
        ):
            return f"CONTAINS_BLOCKED_ID:{direct_id}"
    return None


def make_final_blocklist_filter(blocklist: set[str], user_filter=None):
    from yt_dlp.utils import DownloadCancelled

    def final_filter(info_dict, *, incomplete=False):
        if not incomplete and blocklist:
            blocked_id = entry_matches_blocklist(info_dict, blocklist)
            if blocked_id:
                raise DownloadCancelled(f"[BLOCKED] Final entry guard rejected: {blocked_id}")
        if user_filter is not None:
            return user_filter(info_dict, incomplete=incomplete)
        return None

    return final_filter


# ── Bilibili in-process format selector & concise ffprobe verification ───


def score_audio_format(fmt: dict) -> float:
    desc = (str(fmt.get("format", "")) + " " + str(fmt.get("format_note", ""))).lower()
    fid = str(fmt.get("format_id", ""))
    acodec = str(fmt.get("acodec", "")).lower()
    vcodec = str(fmt.get("vcodec", "none")).lower()
    abr = ck.safe_float(fmt.get("abr")) or ck.safe_float(fmt.get("tbr"))
    if vcodec not in ("none", ""):
        return -1.0
    score = 0.0
    if fid == "30250" or "atmos" in desc or "全景声" in desc:
        score += 5000.0
    elif fid == "30251" or acodec == "flac" or "flac" in desc or "hi-res" in desc or "无损" in desc:
        score += 4000.0
    return score + abr


def score_video_format(fmt: dict) -> float:
    desc = (str(fmt.get("format", "")) + " " + str(fmt.get("format_note", ""))).lower()
    fid = str(fmt.get("format_id", ""))
    vcodec = str(fmt.get("vcodec", "none")).lower()
    acodec = str(fmt.get("acodec", "none")).lower()
    height = ck.safe_float(fmt.get("height"))
    vbr = ck.safe_float(fmt.get("vbr")) or ck.safe_float(fmt.get("tbr"))
    fps = ck.safe_float(fmt.get("fps"))
    if height == 0 or vcodec in ("none", "") or acodec not in ("none", ""):
        return -1.0
    score = height * 10.0 + fps * 2.0
    dyn = str(fmt.get("dynamic_range", "")).lower()
    if fid == "30127" or height >= 4320:
        score += 10000.0
    elif fid == "30126" or "dolby vision" in desc or "杜比视界" in desc or "dv" in dyn:
        score += 8000.0
    elif fid == "30125" or "hdr" in desc or "hdr" in dyn:
        score += 6000.0
    elif fid == "30120":
        score += 5000.0
    elif fid in ("30112", "100143") or "高码率" in desc:
        score += 3000.0
    return score + vbr


def _should_use_bili_selector(args: list[str]) -> bool:
    f_idx, f_val, _ = ck.parse_flag(args, ("-f", "--format"))
    return f_idx is None or f_val in (
        "bestvideo+bestaudio/best", "best", "bestaudio/best", "bestaudio", "ba/b", "bv*+ba/b",
    )


def make_bilibili_format_selector(audio_only: bool, merge_selector, fallback_selector=None):
    """In-process yt-dlp format callable for Bilibili (works on single-P & multi-P with zero extra calls)."""
    def selector(ctx: dict):
        formats = ctx.get("formats") or []
        audio_cands = [f for f in formats if score_audio_format(f) >= 0]
        if not audio_cands:
            if fallback_selector:
                yield from fallback_selector(ctx)
            return

        best_audio = max(audio_cands, key=score_audio_format)
        a_id = str(best_audio.get("format_id") or "")
        a_codec = _norm_codec(best_audio.get("acodec"))
        a_note = (
            "Hi-Res FLAC" if a_codec == "flac" or a_id == "30251"
            else ("Dolby Atmos" if a_id == "30250" else f"{ck.safe_float(best_audio.get('abr')):.0f}k")
        )

        if audio_only:
            ck.log("stream", f"选中最佳音频 {a_id} ({a_note})")
            _SELECTED_SPECS["__latest__"] = {"audio": best_audio, "audio_only": True}
            yield best_audio
            return

        video_cands = [f for f in formats if score_video_format(f) >= 0]
        if not video_cands:
            if fallback_selector:
                yield from fallback_selector(ctx)
            return

        best_video = max(video_cands, key=score_video_format)
        v_id = str(best_video.get("format_id") or "")
        v_res = best_video.get("resolution") or f"{best_video.get('width')}x{best_video.get('height')}"
        v_codec = _norm_codec(best_video.get("vcodec"))
        v_fps = ck.safe_float(best_video.get("fps"))
        fps_str = f" {v_fps:.0f}fps" if v_fps else ""
        ck.log("stream", f"选中最高音画质: 视频 {v_id} ({v_res} {v_codec}{fps_str}) + 音频 {a_id} ({a_note})")
        _SELECTED_SPECS["__latest__"] = {"video": best_video, "audio": best_audio, "audio_only": False}

        yield from merge_selector({**ctx, "formats": [best_video, best_audio]})

    return selector


def verify_output_specs(
    file_path: str,
    expected: dict | None = None,
    audio_transcoded: bool = False,
) -> tuple[bool, list[str]]:
    """Concise ffprobe spec summary + downgrade check (normalizes mp4a==aac, no false alarms)."""
    if not file_path or not os.path.exists(file_path):
        return False, []
    payload = ck.probe_media_specs(file_path)
    if payload is None:
        return False, []

    streams = payload.get("streams") or []
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    parts_desc: list[str] = []
    drops: list[str] = []
    exp_v = (expected or {}).get("video") or {}
    exp_a = (expected or {}).get("audio") or {}

    if v_stream:
        w, h = int(v_stream.get("width") or 0), int(v_stream.get("height") or 0)
        fps = ck.parse_frame_rate(v_stream.get("avg_frame_rate") or v_stream.get("r_frame_rate"))
        vc = _norm_codec(v_stream.get("codec_name"))
        parts_desc.append(f"{w}x{h} {vc} {fps:.0f}fps" if fps else f"{w}x{h} {vc}")
        want_h = int(ck.safe_float(exp_v.get("height")))
        if want_h and h and h < want_h:
            drops.append(f"分辨率 {want_h}p -> {w}x{h}")
        want_fps = ck.safe_float(exp_v.get("fps"))
        if want_fps and ck.fps_tier(want_fps) != ck.fps_tier(fps) and fps < want_fps:
            drops.append(f"帧率 {ck.fps_tier(want_fps)} -> {ck.fps_tier(fps)} ({fps:.1f}fps)")

    if a_stream:
        ac = _norm_codec(a_stream.get("codec_name"))
        sr = a_stream.get("sample_rate") or "?"
        parts_desc.append(f"{ac} {sr}Hz")
        if not audio_transcoded and exp_a:
            want_ac = _norm_codec(exp_a.get("acodec"))
            if not want_ac and str(exp_a.get("format_id") or "") == "30251":
                want_ac = "flac"
            if want_ac and ac and want_ac != ac:
                drops.append(f"音频编码 {want_ac} -> {ac}")

    summary = " | ".join(parts_desc) or "无音视频流"
    if drops:
        ck.warn(f"[verify] {os.path.basename(file_path)} ({summary}) 低于预期: {'; '.join(drops)}")
    else:
        ck.log("verify", f"{os.path.basename(file_path)}: {summary} — OK")
    return True, drops


# ── Helpers: CLI parsing, Node/aria2, danmaku, resolver bridge ───────────


def collect_native_urls(args: list[str]) -> tuple[list[str] | None, str | None]:
    try:
        import yt_dlp
        parsed = yt_dlp.parse_options(["--ignore-config"] + args)
    except SystemExit as exc:
        if exc.code in (0, None):
            return None, "__CLEAN_EXIT__"
        return None, "YTDLP_ARGUMENT_PARSE_FAILED"
    except Exception as exc:
        return None, f"YTDLP_ARGUMENT_PARSE_FAILED:{exc}"
    if any(item == "-" for item in parsed.urls):
        return None, "STDIN_INPUT_UNSUPPORTED_BY_API_WRAPPER"
    if not parsed.urls:
        return None, "NO_INPUT_URLS"
    return list(parsed.urls), None


def is_audio_request(args: list[str]) -> bool:
    _, f_val, _ = ck.parse_flag(args, ("-f", "--format"))
    if f_val and (f_val.startswith("bestaudio") or f_val.startswith("ba")):
        return True
    for token in args:
        if token == "--":
            break
        if token in ("-x", "--extract-audio"):
            return True
    return False


def is_audio_transcode_request(args: list[str]) -> bool:
    for token in args:
        if token == "--":
            break
        if token in ("-x", "--extract-audio", "--audio-format") or token.startswith("--audio-format="):
            return True
    return False


def extract_context_args(args: list[str]) -> list[str]:
    context: list[str] = []
    forward_flags = (
        "--proxy", "--referer", "--add-header", "--user-agent", "--extractor-args",
        "--impersonate", "--js-runtimes", "--remote-components",
        "--playlist-items", "--playlist-start", "--playlist-end",
    )
    i = 0
    while i < len(args):
        token = args[i]
        if token == "--":
            break
        if token == "--no-js-runtimes":
            context.append(token)
        for flag in forward_flags:
            if token == flag and i + 1 < len(args):
                context.extend([token, args[i + 1]])
                i += 1
                break
            if token.startswith(flag + "="):
                context.append(token)
                break
        i += 1
    return context


def _set_or_append_flag(args: list[str], flag: str, value: str) -> None:
    idx, old_val, is_eq = ck.parse_flag(args, (flag,))
    if idx is not None:
        if is_eq or old_val is None:
            args[idx] = f"{flag}={value}"
        else:
            args[idx + 1] = value
    else:
        args.extend([flag, value])


def _strip_probe_flag(args: list[str]) -> tuple[list[str], bool]:
    out, found = [], False
    for i, token in enumerate(args):
        if token == "--":
            out.extend(args[i:])
            break
        if token == "--probe":
            found = True
            continue
        out.append(token)
    return out, found


def find_node_executable() -> str | None:
    node_path = shutil.which("node")
    if node_path and os.path.isfile(node_path):
        return node_path
    for p in (
        r"C:\Program Files\nodejs\node.exe",
        r"C:\Program Files (x86)\nodejs\node.exe",
        os.path.expandvars(r"%APPDATA%\npm\node.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\node\node.exe"),
    ):
        if os.path.isfile(p):
            return p
    return None


def youtube_runtime_args(args: list[str]) -> list[str]:
    options = args[:args.index("--")] if "--" in args else args
    if "--no-js-runtimes" in options or ck.parse_flag(options, ("--js-runtimes",))[0] is not None:
        return args
    node_bin = find_node_executable()
    return ["--js-runtimes", f"node:{node_bin}", *args] if node_bin else args


def can_retry_youtube_auth(args: list[str], urls: list[str]) -> bool:
    if len(urls) != 1 or not is_youtube_url(urls[0]):
        return False
    url = urlparse(urls[0])
    video_id, _ = extract_video_id(urls[0], expand_short=False)
    if url.scheme != "https" or not re.fullmatch(r"[\w-]{11}", video_id or "", re.ASCII):
        return False
    if "list" in parse_qs(url.query, keep_blank_values=True):
        return False
    options = args[:args.index("--")] if "--" in args else args
    explicit = ("--cookies", "--no-cookies", "--cookies-from-browser", "--no-cookies-from-browser",
                "--batch-file")
    if any(a.startswith("-a") or a.split("=", 1)[0] in explicit for a in options):
        return False
    import yt_dlp

    opts = yt_dlp.parse_options(["--ignore-config", *args]).options
    return not any((opts.batchfile, opts.cookiefile, opts.cookiesfrombrowser, opts.debug_printtraffic,
                    opts.dump_intermediate_pages, opts.write_pages, opts.forceprint, opts.print_to_file,
                    opts.dumpjson, opts.dump_single_json, opts.writeinfojson, opts.exec_cmd))


def find_aria2_executable() -> str | None:
    candidate = os.path.join(ck.ARIA2_LOC, "aria2c.exe") if ck.ARIA2_LOC else None
    if candidate and os.path.exists(candidate):
        return candidate
    return shutil.which("aria2c")


def install_aria2_downloader(ydl_opts: dict) -> str | None:
    if str(os.environ.get("DSH_ARIA2", "1")).strip().lower() in ("0", "false", "no", "off"):
        print("[aria2] 多连接下载已关闭（DSH_ARIA2=0），使用原生下载器", file=sys.stderr)
        return None
    existing = ydl_opts.get("external_downloader")
    if isinstance(existing, str):
        existing = {"default": existing}
    existing = dict(existing or {})
    if existing.get("default") or existing.get("http") or existing.get("https"):
        print("[aria2] 调用方已指定外部下载器，保持原样", file=sys.stderr)
        return None
    exe = find_aria2_executable()
    if not exe:
        print("[aria2] 未找到 aria2c，使用原生下载器", file=sys.stderr)
        return None
    existing.update({"http": exe, "https": exe})
    ydl_opts["external_downloader"] = existing
    ck.log("aria2", f"多连接下载: {exe}（DSH_ARIA2=0 可关）")
    return exe


@contextmanager
def youtube_snapshot_aria2(ydl_opts: dict):
    from yt_dlp.downloader.external import Aria2cFD, _BY_NAME

    class GooglevideoAria2cFD(Aria2cFD):
        @classmethod
        def get_basename(cls):
            return "aria2c"

        @classmethod
        def can_download(cls, info_dict, path=None):
            url = urlparse(info_dict.get("url") or "")
            return (url.scheme == "https" and is_domain_match(url.hostname, "googlevideo.com")
                    and super().can_download(info_dict, path))

        def _write_cookies(self):
            return ""

        def _make_cmd(self, tmpfilename, info_dict):
            return [arg for arg in super()._make_cmd(tmpfilename, info_dict)
                    if not arg.startswith("--load-cookies=")]

    downloaders = ydl_opts.get("external_downloader") or {}
    if isinstance(downloaders, str):
        downloaders = {"default": downloaders}
    ydl_opts["external_downloader"] = {
        "default": "native",
        **{proto: exe if os.path.basename(exe).lower() in ("aria2c", "aria2c.exe") else "native"
           for proto, exe in downloaders.items()},
    }
    original = _BY_NAME["aria2c"]
    _BY_NAME["aria2c"] = GooglevideoAria2cFD
    try:
        yield
    finally:
        _BY_NAME["aria2c"] = original


def register_output_recorder(ydl_opts: dict) -> dict:
    existing = ydl_opts.get("postprocessor_hooks") or []
    if callable(existing):
        existing = [existing]
    existing = list(existing)

    def _record_hook(status):
        try:
            if status.get("status") != "finished":
                return
            info = status.get("info_dict") or {}
            path = info.get("filepath") or status.get("filename")
            if not path:
                return
            req_fmts = info.get("requested_formats") or []
            expected_spec: dict = {}
            for rf in req_fmts:
                if not isinstance(rf, dict):
                    continue
                if str(rf.get("vcodec") or "none").lower() not in ("none", ""):
                    expected_spec["video"] = rf
                elif str(rf.get("acodec") or "none").lower() not in ("none", ""):
                    expected_spec["audio"] = rf
            if not expected_spec and str(info.get("acodec") or "none").lower() not in ("none", ""):
                expected_spec["audio"] = info
            norm_key = os.path.normcase(os.path.abspath(path))
            entry = {
                "path": path,
                "id": info.get("id"),
                "page": info.get("playlist_index") or info.get("p"),
                "url": info.get("webpage_url") or info.get("original_url"),
                "expected": expected_spec or None,
            }
            if norm_key not in _PRODUCED_MEDIA_KEYS:
                _PRODUCED_MEDIA_KEYS.add(norm_key)
                _PRODUCED_MEDIA_INFO.append(entry)
            else:
                for idx, old in enumerate(_PRODUCED_MEDIA_INFO):
                    if os.path.normcase(os.path.abspath(old["path"])) == norm_key:
                        if not old.get("id") and entry["id"]:
                            _PRODUCED_MEDIA_INFO[idx] = entry
                        break
        except Exception:  # noqa: BLE001
            pass

    ydl_opts["postprocessor_hooks"] = existing + [_record_hook]
    return ydl_opts


def build_danmaku_args(item: dict, proxy: str | None = None) -> list[str] | None:
    path = item.get("path")
    if not path or os.path.splitext(path)[1].lower() not in (".mkv", ".mp4", ".webm"):
        return None
    ident = (item.get("id") or "").strip()
    url = (item.get("url") or "").strip()
    cmd = [sys.executable, ck.DANMAKU_SCRIPT, "attach", "--video", path, "--replace"]
    if proxy is not None:
        cmd.append(f"--proxy={proxy}")

    bv_match = _BV_ID_RE.match(ident)
    if bv_match:
        bvid = "BV" + bv_match.group(1)[2:]
        page = int(bv_match.group(2)) if bv_match.group(2) else None
        if page is None and url:
            pm = _URL_PAGE_RE.search(url)
            if pm:
                page = int(pm.group(1))
        if page is None and item.get("page") is not None:
            try:
                page = int(item["page"])
            except (TypeError, ValueError):
                page = None
        cmd += ["--bvid", bvid, "--page", str(page or 1)]
        return cmd
    if ident.lower().startswith("ep") and ident[2:].isdigit():
        cmd += ["--ep-id", ident[2:]]
        return cmd
    if url:
        cmd += ["--from-url", url]
        return cmd
    return None


def attach_danmaku_to_outputs(proxy: str | None = None) -> list[str]:
    if not os.path.exists(ck.DANMAKU_SCRIPT):
        ck.warn(f"[danmaku] 找不到 {ck.DANMAKU_SCRIPT}，跳过弹幕")
        return []
    done: list[str] = []
    for item in _PRODUCED_MEDIA_INFO:
        path = item.get("path")
        if not path or not os.path.exists(path):
            continue
        ext = os.path.splitext(path)[1].lower()
        if ext in (".mp4", ".webm"):
            ck.warn(f"[danmaku] {os.path.basename(path)} 不是 MKV；请用 danmaku.py attach 另存 .danmaku.mkv")
            continue
        cmd = build_danmaku_args(item, proxy=proxy)
        if not cmd:
            if ext == ".mkv":
                ck.warn(f"[danmaku] {os.path.basename(path)} 拿不到视频标识，跳过")
            continue
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001
            ck.warn(f"[danmaku] 调用失败: {exc}")
            continue
        if proc.returncode == 0:
            done.append(path)
            tail = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
            ck.log("danmaku", tail[-1] if tail else "已挂弹幕")
        else:
            err = (proc.stderr or "").strip().splitlines()
            ck.warn(f"[danmaku] 跳过 {os.path.basename(path)}: {err[-1] if err else '未知错误'}")
    if done:
        ck.log("danmaku", f"本次共挂载弹幕 {len(done)} 个文件")
    return done


def _resolver_module():
    import resolve_stream
    return resolve_stream


def resolve_stream_urls(args: list[str], urls: list[str]) -> tuple[list[str], list[str], str | None]:
    try:
        resolver = _resolver_module()
    except Exception as exc:  # noqa: BLE001
        print(f"[resolve] 解析器不可用({exc})，按 yt-dlp 原始入口继续", file=sys.stderr)
        return args, urls, None

    targets = [u for u in urls if resolver.is_resolvable(u)]
    if not targets:
        return args, urls, None

    proxy_idx, given_proxy, _ = ck.parse_flag(args, ("--proxy",))
    proxy = (given_proxy or "") if proxy_idx is not None else resolver.system_proxy()

    resolved = None
    for target in targets:
        if target not in args:
            print(f"[resolve] 该 URL 来自批处理文件，不解析，原样交给 yt-dlp: {target}", file=sys.stderr)
            continue
        result = resolver.resolve_url(target, proxy=proxy)
        if result.get("error"):
            return args, urls, f"{target} -> {result['error']}"
        stream_url = result["stream_url"]
        ck.log("resolve", f"{result.get('site') or 'resolver'} 站点直链: {stream_url}")
        args = [stream_url if item == target else item for item in args]
        urls = [stream_url if item == target else item for item in urls]
        resolved = result
        LAST_RESOLVED_STREAMS[stream_url] = result

    if resolved is None:
        return args, urls, None

    if resolved.get("referer") and ck.parse_flag(args, ("--referer",))[0] is None:
        args.extend(["--referer", resolved["referer"]])
    if resolved.get("proxy") and proxy_idx is None:
        args.extend(["--proxy", resolved["proxy"]])
        ck.log("resolve", f"沿用系统代理: {resolved['proxy']}")
    if ck.parse_flag(args, ("-N", "--concurrent-fragments"))[0] is None:
        args.extend(["-N", "8"])
    if ck.parse_flag(args, ("--downloader", "--external-downloader"))[0] is None:
        args.extend(["--downloader", "m3u8:native"])
    title = (resolved.get("title") or "").strip()
    if title and ck.parse_flag(args, ("--replace-in-metadata",))[0] is None:
        args.extend(["--replace-in-metadata", "title", "^(.*)$", title.replace("\\", "\\\\")])
    if ck.parse_flag(args, ("-o", "--output"))[0] is None and ck.parse_flag(args, ("-P", "--paths"))[0] is None:
        args.extend(["-P", RESOLVE_DEFAULT_OUTPUT_DIR, "-o", "%(title)s.%(ext)s"])
    return args, urls, None


# ── Core execution: YoutubeDL API & --probe ──────────────────────────────


def run_yt_dlp_api(
    args: list[str],
    urls: list[str],
    blocklist: set[str],
    *,
    bili_auto_select: bool = False,
    audio_only: bool = False,
    youtube_cookiefile=None,
) -> tuple[int, bool]:
    class DownloadLogger:
        def __init__(self):
            self.youtube_signin_required = False

        def _check(self, message):
            text = str(message)
            for pat in QUALITY_DEGRADE_PATTERNS:
                if pat.search(text):
                    ck.warn(f"yt-dlp 报告权限不足/画质降级: {text.strip()[:200]}")
                    break

        def debug(self, message):
            print(message, file=sys.stderr)
            self._check(message)

        def warning(self, message):
            print(f"WARNING: {message}", file=sys.stderr)
            self._check(message)

        def error(self, message):
            print(f"ERROR: {message}", file=sys.stderr)
            self.youtube_signin_required |= bool(YOUTUBE_SIGNIN_REQUIRED.search(str(message)))

    logger = DownloadLogger()
    try:
        import yt_dlp
        api_args = []
        skip_batch = False
        for arg in args:
            if skip_batch:
                skip_batch = False
                continue
            if arg in ("-a", "--batch-file"):
                skip_batch = True
                continue
            if arg.startswith(("-a=", "--batch-file=")):
                continue
            api_args.append(arg)

        parsed = yt_dlp.parse_options(["--ignore-config"] + api_args)
        ydl_opts = dict(parsed.ydl_opts)
        ydl_opts["match_filter"] = make_final_blocklist_filter(blocklist, ydl_opts.get("match_filter"))
        ydl_opts["logger"] = logger
        register_output_recorder(ydl_opts)
        try:
            install_aria2_downloader(ydl_opts)
        except Exception as exc:  # noqa: BLE001
            print(f"[aria2] 多连接下载不可用({exc})，使用原生下载器", file=sys.stderr)
        if youtube_cookiefile is not None:
            ydl_opts["cookiefile"] = youtube_cookiefile
        aria2_scope = youtube_snapshot_aria2(ydl_opts) if youtube_cookiefile is not None else nullcontext()

        orig_fmt = ydl_opts.get("format")
        with aria2_scope, yt_dlp.YoutubeDL(ydl_opts) as ydl:
            if bili_auto_select:
                fallback = ydl.build_format_selector(orig_fmt or ("ba/b" if audio_only else "bv*+ba/b"))
                ydl.format_selector = make_bilibili_format_selector(
                    audio_only, ydl.build_format_selector("bv+ba"), fallback_selector=fallback)
            mp.register_part_recorder(ydl)
            return (0 if ydl.download(urls) == 0 else 1), logger.youtube_signin_required
    except KeyboardInterrupt:
        print("[exec] Download interrupted", file=sys.stderr)
        return 130, logger.youtube_signin_required
    except Exception as exc:  # noqa: BLE001
        if "Final entry guard rejected" in str(exc) or "download was cancelled" in str(exc).lower():
            return 1, logger.youtube_signin_required
        print(f"[exec] yt-dlp API execution failed: {exc}", file=sys.stderr)
        return 1, logger.youtube_signin_required or bool(YOUTUBE_SIGNIN_REQUIRED.search(str(exc)))


def run_probe(args: list[str]) -> int:
    """Inspect part count and per-part durations in-process without downloading media."""
    urls, parse_error = collect_native_urls(args)
    if parse_error == "__CLEAN_EXIT__":
        return 0
    if parse_error or not urls:
        print(f"[probe] 参数或 URL 解析失败: {parse_error or '需要至少一个 URL'}", file=sys.stderr)
        return USAGE_EXIT

    args, urls, resolve_error = resolve_stream_urls(list(args), urls)
    if resolve_error:
        print(f"[resolve] 直链解析失败: {resolve_error}", file=sys.stderr)
        return 1

    proxy = ck.extract_proxy(args)
    _, cli_cookie, _ = ck.parse_flag(args, ("--cookies",))
    context_args = extract_context_args(args)
    rc_all = 0
    try:
        import yt_dlp
        bili_cookie = None
        if any(is_bilibili_url(u) for u in urls):
            bili_cookie, _label, _state = ck.resolve_bilibili_cookie_source(cli_cookie, proxy=proxy)

        for url in urls:
            probe_context = youtube_runtime_args(context_args) if is_youtube_url(url) else context_args
            probe_args = ["--ignore-config", "--no-warnings", *probe_context]
            if is_bilibili_url(url) and bili_cookie:
                probe_args.extend(["--cookies", bili_cookie])
            elif cli_cookie and not is_bilibili_url(url):
                probe_args.extend(["--cookies", cli_cookie])
            parsed = yt_dlp.parse_options(probe_args)
            ydl_opts = dict(parsed.ydl_opts)
            ydl_opts.update({"quiet": True, "no_warnings": True, "ignoreerrors": True, "extract_flat": False})
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(url, download=False)
            except Exception as exc:  # noqa: BLE001
                print(f"[probe] 解析失败: {exc}", file=sys.stderr)
                rc_all = 1
                continue

            entries = []
            if isinstance(info, dict):
                if info.get("entries") is not None:
                    entries = [e for e in info["entries"] if isinstance(e, dict)]
                else:
                    entries = [info]
            if not entries:
                print(f"[probe] 未解析到条目: {url}", file=sys.stderr)
                rc_all = 1
                continue

            durations = [ck.safe_float(e.get("duration")) for e in entries]
            print(f"[probe] {url}")
            resolved_info = LAST_RESOLVED_STREAMS.get(url) or {}
            if resolved_info.get("title"):
                print(f"  标题    : {resolved_info['title']}")
            print(f"  分P数  : {len(entries)}")
            for idx, (e, d) in enumerate(zip(entries, durations), 1):
                print("    p%02d  %-56s %s" % (idx, str(e.get("title") or "")[:54], f"{d / 60:.1f} 分" if d else "?"))
            if all(durations):
                total = sum(durations)
                print(f"  总时长 : {total / 60:.1f} 分 ({total / 3600:.2f} 小时)")
            else:
                print("  总时长 : 未知（部分条目未返回时长）")
            if len(entries) > 1:
                print("  [!] 多分P：建议用 --parts 自动建合集目录并带 pNN 命名，避免覆盖。")
        return rc_all
    finally:
        ck.cleanup_tmp_files()


def main():
    _PRODUCED_MEDIA_INFO.clear()
    _PRODUCED_MEDIA_KEYS.clear()
    _SELECTED_SPECS.clear()
    mp._PRODUCED_PART_ENTRIES.clear()

    raw_args = sys.argv[1:]
    args, wrapper_spec = mp.normalize_wrapper_flags(raw_args)
    if wrapper_spec.get("error"):
        print(f"[parts] {wrapper_spec['error']}", file=sys.stderr)
        sys.exit(USAGE_EXIT)
    if wrapper_spec.get("merge_title") and not wrapper_spec.get("merge"):
        ck.warn("[merge] 只给了 --merge-title 但没有 --merge-parts，该标题不会生效")

    args, is_probe = _strip_probe_flag(args)
    if is_probe:
        if wrapper_spec.get("parts") or wrapper_spec.get("merge"):
            print("[parts] --probe 只做探测，--parts/--merge-parts/--merge-title 在此模式下忽略", file=sys.stderr)
        sys.exit(run_probe(args))

    if wrapper_spec.get("merge_dir") is not None:
        if not args:
            parts, title, error = mp.resolve_merge_sources(wrapper_spec)
            if error:
                print(f"[merge] {error}", file=sys.stderr)
                sys.exit(MERGE_EXIT)
            sys.exit(mp.merge_parts(parts, title)[0])
        ck.warn("[merge] 同时给了 URL 和 --merge-parts <目录>：目录值被忽略，改为合并本次下载产出")
        wrapper_spec["merge_dir"] = None

    if not args:
        print(
            "Usage: python download.py [--parts [RANGE]] [--merge-parts [DIR]] [--merge-title NAME] "
            "[--no-danmaku] <yt-dlp args...>",
            file=sys.stderr,
        )
        print("       python download.py --probe <URL>          # 仅探测分P与时长", file=sys.stderr)
        print("       python download.py --merge-parts <目录>    # 仅合并已下载的分P", file=sys.stderr)
        sys.exit(USAGE_EXIT)

    try:
        all_urls, input_error = collect_native_urls(args)
        if input_error == "__CLEAN_EXIT__":
            sys.exit(0)
        if input_error:
            print(f"[input] Refusing unsupported yt-dlp input: {input_error}", file=sys.stderr)
            sys.exit(1)

        args, all_urls, resolve_error = resolve_stream_urls(args, all_urls)
        if resolve_error:
            print(f"[resolve] 直链解析失败: {resolve_error}", file=sys.stderr)
            sys.exit(1)

        proxy = ck.extract_proxy(args)
        audio_only = is_audio_request(args)
        audio_transcoded = is_audio_transcode_request(args)
        has_youtube = any(is_youtube_url(u) for u in all_urls)
        has_bilibili = any(is_bilibili_url(u) for u in all_urls)
        if has_youtube and has_bilibili:
            print("[BLOCKED] 禁止混用 B 站与 YouTube 批处理，请分站下载以保持凭据隔离", file=sys.stderr)
            sys.exit(1)

        if has_youtube:
            args = youtube_runtime_args(args)

        if wrapper_spec.get("parts") and len(all_urls) != 1:
            print(f"[parts] --parts 只接受恰好一个 URL（当前 {len(all_urls)} 个）", file=sys.stderr)
            sys.exit(USAGE_EXIT)

        final_blocklist, bl_error = build_effective_blocklist()
        if bl_error:
            print(f"[BLOCKED] Refusing to download: {bl_error}", file=sys.stderr)
            sys.exit(1)
        direct_blocked = check_direct_urls(all_urls, final_blocklist, proxy=proxy)
        if direct_blocked:
            print(f"[BLOCKED] Refusing to download blocked video: {direct_blocked}", file=sys.stderr)
            sys.exit(1)

        cookie_file = None
        if has_bilibili:
            c_idx, c_val, _ = ck.parse_flag(args, ("--cookies",))
            if c_idx is not None and not c_val:
                print("[cookie] --cookies 缺少有效路径，拒绝执行", file=sys.stderr)
                sys.exit(1)
            cookie_file, source_label, cookie_state = ck.resolve_bilibili_cookie_source(c_val, proxy=proxy)
            if cookie_file:
                _set_or_append_flag(args, "--cookies", cookie_file)
                if cookie_state != ck.COOKIE_VALID:
                    print(f"[cookie] 警告：来源 [{source_label}] 状态为 {cookie_state}，画质可能降级", file=sys.stderr)

        if wrapper_spec.get("parts"):
            parts_context = extract_context_args(args)
            entry_count, playlist_title = mp.fetch_playlist_entry_count(all_urls[0], cookie_file, parts_context)
            if wrapper_spec.get("range"):
                old_idx, old_val, old_eq = ck.parse_flag(args, ("--playlist-items",))
                if old_idx is not None:
                    ck.remove_flag(args, old_idx, old_eq, bool(old_val))
                    ck.warn(f"[parts] 原 --playlist-items {old_val} 已被 --parts {wrapper_spec['range']} 取代")
                args.extend(["--playlist-items", str(wrapper_spec["range"])])
                ck.log("parts", f"分P 范围: {wrapper_spec['range']}")
            else:
                lim_idx, lim_val, _ = ck.parse_flag(args, ("--playlist-items", "--playlist-start", "--playlist-end"))
                if lim_idx is not None:
                    ck.warn(f"[parts] 已保留显式 {args[lim_idx]} {lim_val}（本次非全量）")
            if entry_count is None:
                ck.warn("[parts] 无法探测分P 数，跳过模板注入；请确认 -o 带 pNN")
            elif entry_count <= 1:
                ck.warn("[parts] 该链接只有 1 个分P，不注入多P 模板")
            else:
                mp.inject_parts_output_template(args, entry_count, playlist_title)

        bili_auto_select = has_bilibili and _should_use_bili_selector(args)
        if not audio_only and ck.parse_flag(args, ("--merge-output-format",))[0] is None:
            args.extend(["--merge-output-format", "mkv"])
        if ck.parse_flag(args, ("--ffmpeg-location",))[0] is None and os.path.exists(ck.FFMPEG_LOC):
            args.extend(["--ffmpeg-location", ck.FFMPEG_LOC])

        exit_code, youtube_signin_required = run_yt_dlp_api(
            args, all_urls, final_blocklist,
            bili_auto_select=bili_auto_select,
            audio_only=audio_only,
        )
        if exit_code == 1 and youtube_signin_required and can_retry_youtube_auth(args, all_urls):
            snapshot = ck.load_youtube_cookie_snapshot()
            if snapshot is not None:
                ck.log("retry", "YouTube 要求登录；用现有站点快照在内存中重试此单条视频（不连接 CDP）。")
                with snapshot:
                    exit_code, _ = run_yt_dlp_api(args, all_urls, final_blocklist, youtube_cookiefile=snapshot)
            else:
                ck.warn("没有可用的本地 YouTube 快照；不重试。")

        if has_bilibili:
            for item in _PRODUCED_MEDIA_INFO:
                exp = item.get("expected") or _SELECTED_SPECS.get("__latest__")
                verify_output_specs(item["path"], expected=exp, audio_transcoded=audio_transcoded)

        if has_bilibili and not audio_only and exit_code == 0 and not wrapper_spec.get("no_danmaku"):
            try:
                attach_danmaku_to_outputs(proxy=proxy)
            except Exception as exc:  # noqa: BLE001
                ck.warn(f"[danmaku] 挂载异常: {exc}")

        merge_rc = 0
        if wrapper_spec.get("merge"):
            if exit_code != 0:
                ck.warn(f"[merge] 下载未成功（exit={exit_code}），跳过合并")
            else:
                parts_list, merge_title, merge_error = mp.resolve_merge_sources(wrapper_spec)
                if merge_error:
                    ck.warn(f"[merge] {merge_error}")
                    merge_rc = MERGE_EXIT
                else:
                    merge_rc, _ = mp.merge_parts(parts_list, merge_title)

        sys.exit(merge_rc or exit_code)
    finally:
        ck.cleanup_tmp_files()


if __name__ == "__main__":
    main()

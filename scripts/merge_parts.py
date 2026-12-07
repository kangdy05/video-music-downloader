#!/usr/bin/env python3
"""Multi-part wrapper switches (--parts / --merge-parts / --merge-title / --no-danmaku) and lossless concat merge."""

import json
import os
import re
import subprocess
import sys
import tempfile

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import cookies as ck

USAGE_EXIT = 2
MERGE_EXIT = 3

WRAPPER_PART_RANGE_RE = re.compile(r"^\d+(-\d+)?(,\d+(-\d+)?)*$")
DEFAULT_PARTS_OUTPUT_DIR = "D:/Users/kangdy/Downloads/video-downloads"

CHAPTER_CONTAINERS = ("mkv", "mp4", "m4a", "mov", "webm")
VIDEO_LABELS = ("视频编码", "宽度", "高度", "像素格式", "帧率档位")
AUDIO_LABELS = ("音频编码", "采样率", "声道数")

_PART_FILE_RE = re.compile(r"^(?P<prefix>.+)\.p(?P<idx>\d+)\.(?P<ext>[A-Za-z0-9]+)$")
_PART_SIDECAR_EXTS = (
    "part", "ytdl", "json", "srt", "vtt", "ass", "ssa", "description",
    "info", "txt", "jpg", "jpeg", "png", "webp", "log",
)

_PRODUCED_PART_ENTRIES: list[dict] = []
_PARTS_OUTPUT_ROOT: str | None = None


def _valid_part_range(value: str) -> bool:
    if not value or not WRAPPER_PART_RANGE_RE.match(value):
        return False
    for segment in value.split(","):
        if "-" in segment:
            start, end = segment.split("-", 1)
            if int(start) < 1 or int(end) < int(start):
                return False
        elif int(segment) < 1:
            return False
    return True


def parse_parts_flag(args: list[str]) -> tuple[list[str], bool, str | None, str | None]:
    out, present, parts_range, error = [], False, None, None
    i = 0
    while i < len(args):
        token = args[i]
        if token == "--":
            out.extend(args[i:])
            break
        if token == "--parts":
            present = True
            if i + 1 < len(args) and _valid_part_range(args[i + 1]):
                parts_range = args[i + 1]
                i += 2
                continue
            if i + 1 < len(args):
                following = args[i + 1]
                if not following.startswith("-") and not following.lower().startswith(("http://", "https://")):
                    error = f"--parts 的范围非法: {following}（例：--parts 3-5 或 --parts 1,3-4）"
                    i += 2
                    continue
            i += 1
            continue
        if token.startswith("--parts="):
            present = True
            value = token.split("=", 1)[1]
            if _valid_part_range(value):
                parts_range = value
            else:
                error = f"--parts 的范围非法: {value or '(空)'}（例：--parts 3-5 或 --parts 1,3-4）"
            i += 1
            continue
        out.append(token)
        i += 1
    return out, present, parts_range, error


def parse_merge_parts_flag(args: list[str]) -> tuple[list[str], bool, str | None, str | None]:
    out, present, merge_dir, error = [], False, None, None
    i = 0
    while i < len(args):
        token = args[i]
        if token == "--":
            out.extend(args[i:])
            break
        if token == "--merge-parts":
            present = True
            if i + 1 < len(args):
                following = args[i + 1]
                if os.path.isdir(following):
                    merge_dir = following
                    i += 2
                    continue
                if not following.startswith("-") and not following.lower().startswith(("http://", "https://")):
                    error = f"--merge-parts 的目录不存在: {following}"
                    i += 2
                    continue
            i += 1
            continue
        if token.startswith("--merge-parts="):
            present = True
            value = token.split("=", 1)[1]
            if value and os.path.isdir(value):
                merge_dir = value
            else:
                error = f"--merge-parts 的目录不存在: {value or '(空)'}"
            i += 1
            continue
        out.append(token)
        i += 1
    return out, present, merge_dir, error


def parse_merge_title_flag(args: list[str]) -> tuple[list[str], str | None, str | None]:
    out, title, error = [], None, None
    i = 0
    while i < len(args):
        token = args[i]
        if token == "--":
            out.extend(args[i:])
            break
        if token == "--merge-title":
            if i + 1 < len(args) and not args[i + 1].startswith("-"):
                title = args[i + 1]
                i += 2
                continue
            error = "--merge-title 缺少名称"
            i += 1
            continue
        if token.startswith("--merge-title="):
            value = token.split("=", 1)[1]
            if value.strip():
                title = value
            else:
                error = "--merge-title 缺少名称"
            i += 1
            continue
        out.append(token)
        i += 1
    return out, title, error


def parse_no_danmaku_flag(args: list[str]) -> tuple[list[str], bool]:
    out, found = [], False
    i = 0
    while i < len(args):
        token = args[i]
        if token == "--":
            out.extend(args[i:])
            break
        if token == "--no-danmaku":
            found = True
            i += 1
            continue
        out.append(token)
        i += 1
    return out, found


def normalize_wrapper_flags(args: list[str]) -> tuple[list[str], dict]:
    args, parts_present, parts_range, parts_error = parse_parts_flag(args)
    args, merge_present, merge_dir, merge_error = parse_merge_parts_flag(args)
    args, merge_title, title_error = parse_merge_title_flag(args)
    args, no_danmaku = parse_no_danmaku_flag(args)
    spec = {
        "parts": parts_present,
        "range": parts_range,
        "merge": merge_present,
        "merge_dir": merge_dir,
        "merge_title": merge_title,
        "no_danmaku": no_danmaku,
        "error": parts_error or merge_error or title_error,
    }
    return args, spec


def inject_parts_output_template(args: list[str], entry_count: int, playlist_title: str | None) -> list[str]:
    out_idx, out_val, _ = ck.parse_flag(args, ("-o", "--output"))
    if out_idx is not None:
        if not out_val or "%(playlist_index)" not in out_val:
            ck.warn("[parts] 你的 -o 模板不含 %(playlist_index)s，多个分P 会互相覆盖；已保留你的模板，请自行确认唯一命名")
        else:
            ck.log("parts", f"沿用调用方 -o 模板: {out_val}")
        return args

    global _PARTS_OUTPUT_ROOT
    template = "%(playlist_title)s/%(playlist_title)s.p%(playlist_index)02d.%(ext)s"
    path_idx, path_val, _ = ck.parse_flag(args, ("-P", "--paths"))
    if path_idx is None:
        args.extend(["-P", DEFAULT_PARTS_OUTPUT_DIR])
        _PARTS_OUTPUT_ROOT = DEFAULT_PARTS_OUTPUT_DIR
        ck.log("parts", f"默认落盘根目录: {DEFAULT_PARTS_OUTPUT_DIR}")
    else:
        _PARTS_OUTPUT_ROOT = path_val or os.getcwd()
    args.extend(["-o", template])
    ck.log("parts", f"探测到 {entry_count} 个分P（合集: {playlist_title or '未知'}），注入模板: {template}")
    return args


def fetch_playlist_entry_count(
    url: str,
    cookie_file: str | None,
    context_args: list[str],
) -> tuple[int | None, str | None]:
    """Count playlist entries in-process via yt-dlp flat extraction (no extra subprocess)."""
    try:
        import yt_dlp
        opts_args = ["--ignore-config", "--flat-playlist", "--no-warnings", *context_args]
        if cookie_file and os.path.exists(cookie_file):
            opts_args.extend(["--cookies", cookie_file])
        parsed = yt_dlp.parse_options(opts_args)
        ydl_opts = dict(parsed.ydl_opts)
        ydl_opts.update({"quiet": True, "no_warnings": True, "extract_flat": "in_playlist", "ignoreerrors": True})
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:  # noqa: BLE001
        ck.warn(f"[parts] 分P 探测失败: {type(exc).__name__}: {exc}")
        return None, None

    if not isinstance(info, dict):
        return None, None
    entries = info.get("entries")
    if entries is not None:
        items = [e for e in entries if e]
        return (len(items) if items else None), info.get("title") or info.get("playlist_title")
    return 1, info.get("title")


def register_part_recorder(ydl):
    try:
        from yt_dlp.postprocessor.common import PostProcessor
    except Exception as exc:  # noqa: BLE001
        print(f"[merge] 分P 记录器不可用({exc})，合并将回退扫描产出目录", file=sys.stderr)
        return None

    class _PartRecorderPP(PostProcessor):
        def run(self, information):
            try:
                _PRODUCED_PART_ENTRIES.append({
                    "index": information.get("playlist_index"),
                    "title": information.get("title"),
                    "playlist_title": information.get("playlist_title"),
                    "duration": information.get("duration"),
                    "info": information,
                })
            except Exception:  # noqa: BLE001
                pass
            return [], information

    recorder = _PartRecorderPP(ydl)
    ydl.add_post_processor(recorder)
    return recorder


def _escape_concat_path(path: str) -> str:
    return str(path).replace("'", "'\\''")


def build_concat_list(paths: list[str]) -> str:
    return "\n".join(f"file '{_escape_concat_path(p)}'" for p in paths) + "\n"


def _escape_ffmetadata(text) -> str:
    return (
        str(text).replace("\\", "\\\\").replace("=", "\\=")
        .replace(";", "\\;").replace("#", "\\#").replace("\n", " ").strip()
    )


def build_chapter_metadata(entries: list[dict]) -> str:
    lines = [";FFMETADATA1"]
    offset = 0.0
    for index, entry in enumerate(entries, 1):
        duration = max(0.0, ck.safe_float(entry.get("duration")))
        start_ms = int(round(offset * 1000))
        end_ms = max(start_ms + 1, int(round((offset + duration) * 1000)))
        lines.extend([
            "[CHAPTER]",
            "TIMEBASE=1/1000",
            f"START={start_ms}",
            f"END={end_ms}",
            f"title={_escape_ffmetadata(entry.get('title') or f'p{index:02d}')}",
        ])
        offset += duration
    return "\n".join(lines) + "\n"


def _safe_filename(text, fallback: str = "merged") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]', "_", str(text or "")).strip().strip(".")
    return (cleaned or fallback)[:120]


def find_part_files(directory: str) -> tuple[list[dict] | None, str | None]:
    if not directory or not os.path.isdir(directory):
        return None, f"目录不存在: {directory}"
    groups: dict[tuple[str, str], list[dict]] = {}
    for name in sorted(os.listdir(directory)):
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        match = _PART_FILE_RE.match(name)
        if not match:
            continue
        ext = match.group("ext").lower()
        if ext in _PART_SIDECAR_EXTS:
            continue
        groups.setdefault((match.group("prefix"), ext), []).append({
            "path": path,
            "index": int(match.group("idx")),
            "ext": ext,
            "title": "p" + match.group("idx"),
        })
    if not groups:
        return None, f"目录里没有 <前缀>.pNN.<ext> 形式的分P 文件: {directory}"
    key = max(groups, key=lambda item: (len(groups[item]), item[0]))
    if len(groups) > 1:
        others = [f"{item[0]}.pNN.{item[1]}({len(val)} 个)" for item, val in groups.items() if item != key]
        ck.warn(f"[merge] 目录里有多个分P 文件组，选用 {key[0]}.pNN.{key[1]}；忽略: {', '.join(others)}")
        max_count = len(groups[key])
        tied = [item for item, val in groups.items() if len(val) == max_count]
        if len(tied) > 1:
            ck.warn(f"[merge] 有 {len(tied)} 组同为 {max_count} 个分P，按字典序选用 {key[0]}.pNN.{key[1]}；不确定时请清理目录")
    same_prefix_exts = sorted({item[1] for item in groups if item[0] == key[0]})
    if len(same_prefix_exts) > 1:
        ck.warn("[merge] 同一合集存在多种容器扩展名: " + ", ".join("." + e for e in same_prefix_exts) + f"；本次使用 .{key[1]}")
    parts = sorted(groups[key], key=lambda item: item["index"])
    seen: dict[int, str] = {}
    for part in parts:
        if part["index"] in seen:
            return None, f"分P 序号重复: p{part['index']:02d} 同时存在 {os.path.basename(seen[part['index']])} 与 {os.path.basename(part['path'])}"
        seen[part["index"]] = part["path"]
    return parts, None


def probe_part_signature(path: str) -> dict | None:
    payload = ck.probe_media_specs(path)
    if payload is None:
        return None
    streams = payload.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    sub_count = sum(1 for s in streams if s.get("codec_type") == "subtitle")
    duration = ck.safe_float((payload.get("format") or {}).get("duration"))
    signature: dict = {
        "path": path,
        "duration": duration,
        "has_video": video is not None,
        "stream_count": len(streams),
        "subtitle_count": sub_count,
    }
    if video:
        signature["video"] = (
            str(video.get("codec_name") or ""),
            int(video.get("width") or 0),
            int(video.get("height") or 0),
            str(video.get("pix_fmt") or ""),
            ck.fps_tier(ck.parse_frame_rate(video.get("avg_frame_rate") or video.get("r_frame_rate"))),
        )
    if audio:
        try:
            sample_rate = int(audio.get("sample_rate") or 0)
        except (TypeError, ValueError):
            sample_rate = 0
        signature["audio"] = (
            str(audio.get("codec_name") or ""),
            sample_rate,
            int(audio.get("channels") or 0),
        )
    return signature


def compare_stream_signatures(signatures: list[dict]) -> list[str]:
    if not signatures:
        return ["没有可比较的分P"]
    diffs: list[str] = []
    baseline = signatures[0]
    for field, labels in (("video", VIDEO_LABELS), ("audio", AUDIO_LABELS)):
        base_value = baseline.get(field)
        for signature in signatures[1:]:
            value = signature.get(field)
            name = os.path.basename(signature.get("path") or "")
            if bool(base_value) != bool(value):
                diffs.append(
                    f"{field}: {os.path.basename(baseline.get('path') or '')}"
                    f"{' 有' if base_value else ' 无'} 而 {name}{' 有' if value else ' 无'}"
                )
                continue
            if not base_value or not value:
                continue
            for pos, label in enumerate(labels):
                if base_value[pos] != value[pos]:
                    diffs.append(f"{label}: {base_value[pos]} != {value[pos]}（{name}）")
    return diffs


def probe_chapter_titles(path: str):
    ffprobe = ck.ffprobe_path()
    if not ffprobe:
        return None
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-print_format", "json", "-show_chapters", path],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    try:
        payload = json.loads(proc.stdout)
    except (json.JSONDecodeError, TypeError):
        return None
    return [str((ch.get("tags") or {}).get("title") or "") for ch in payload.get("chapters") or []]


def verify_merged_output(path: str, expected_duration: float, expected_chapters: int) -> bool:
    payload = ck.probe_media_specs(path)
    if payload is None:
        ck.warn(f"[merge] 合并产物无法用 ffprobe 回验: {path}")
        return False
    duration = ck.safe_float((payload.get("format") or {}).get("duration"))
    tolerance = max(1.0, expected_duration * 0.005)
    drops = []
    if expected_duration and abs(duration - expected_duration) > tolerance:
        drops.append(f"时长 {duration:.1f}s != 各P 之和 {expected_duration:.1f}s")
    chapter_titles = probe_chapter_titles(path)
    if expected_chapters and chapter_titles is not None and len(chapter_titles) != expected_chapters:
        drops.append(f"章节数 {len(chapter_titles)} != 分P 数 {expected_chapters}")
    kinds = [s.get("codec_type") for s in (payload.get("streams") or [])]
    ck.log(
        "merge",
        f"回验 {os.path.basename(path)}: 时长 {duration:.1f}s / 流 {','.join(str(k) for k in kinds)} / "
        f"章节 {'?' if chapter_titles is None else len(chapter_titles)}",
    )
    if drops:
        ck.warn(f"[merge] 合并产物与预期存在差异: {'; '.join(drops)} —— 文件已保留")
        return False
    return True


def resolve_merge_sources(spec: dict) -> tuple[list[dict] | None, str | None, str | None]:
    if spec.get("merge_dir"):
        parts, error = find_part_files(spec["merge_dir"])
        if error:
            return None, None, error
        title = spec.get("merge_title") or os.path.basename(os.path.normpath(spec["merge_dir"]))
        if len(parts) < 2:
            return None, _safe_filename(title), f"可合并的分P 不足 2 个（当前 {len(parts)} 个）"
        return parts, _safe_filename(title), None

    entries, playlist_title = [], None
    for record in _PRODUCED_PART_ENTRIES:
        info = record.get("info") or {}
        path = info.get("filepath") or info.get("_filename")
        if not path or not os.path.exists(path):
            continue
        try:
            index = int(record["index"]) if record.get("index") is not None else len(entries) + 1
        except (TypeError, ValueError):
            index = len(entries) + 1
        playlist_title = playlist_title or record.get("playlist_title")
        entries.append({
            "path": path,
            "index": index,
            "title": record.get("title") or f"p{index:02d}",
            "ext": os.path.splitext(path)[1].lstrip(".").lower(),
        })
    entries = sorted({e["path"]: e for e in entries}.values(), key=lambda item: item["index"])

    if len(entries) < 2:
        scan_dirs = {os.path.dirname(entry["path"]) for entry in entries}
        if _PARTS_OUTPUT_ROOT and os.path.isdir(_PARTS_OUTPUT_ROOT):
            scan_dirs.add(_PARTS_OUTPUT_ROOT)
            try:
                for name in os.listdir(_PARTS_OUTPUT_ROOT):
                    candidate = os.path.join(_PARTS_OUTPUT_ROOT, name)
                    if os.path.isdir(candidate):
                        scan_dirs.add(candidate)
            except OSError:
                pass
        best, best_dir = None, None
        for directory in sorted(scan_dirs):
            scanned, _err = find_part_files(directory)
            if scanned and len(scanned) >= 2 and (best is None or len(scanned) > len(best)):
                best, best_dir = scanned, directory
        if best is not None:
            entries = best
            playlist_title = playlist_title or os.path.basename(os.path.normpath(best_dir))

    title = spec.get("merge_title") or playlist_title or (
        os.path.basename(os.path.dirname(entries[0]["path"])) if entries else "merged"
    )
    if len(entries) < 2:
        return None, title, f"可合并的分P 不足 2 个（当前 {len(entries)} 个）"
    return entries, _safe_filename(title), None


def merge_parts(parts: list[dict], title: str) -> tuple[int, str | None]:
    if not parts or len(parts) < 2:
        ck.warn(f"[merge] 可合并的分P 不足 2 个（当前 {len(parts) if parts else 0} 个），未执行合并")
        return MERGE_EXIT, None
    ffmpeg = ck.ffmpeg_path()
    if not ffmpeg:
        ck.warn(f"[merge] 未找到 ffmpeg（FFMPEG_LOC={ck.FFMPEG_LOC}），无法合并")
        return MERGE_EXIT, None

    signatures = []
    for part in parts:
        sig = probe_part_signature(part["path"])
        if sig is None:
            ck.warn(f"[merge] 无法用 ffprobe 读取分P 规格，放弃合并: {part['path']}")
            return MERGE_EXIT, None
        signatures.append(sig)

    diffs = compare_stream_signatures(signatures)
    if diffs:
        ck.warn("[merge] 分P 流参数不一致，已拒绝无损合并：")
        for line in diffs:
            ck.warn(f"[merge]   - {line}")
        ck.warn(
            "[merge] 如需统一编码请显式转码：ffmpeg -f concat -safe 0 -i concat.txt "
            "-c:v libx264 -crf 18 -preset medium -c:a aac -b:a 192k <输出>.mkv"
        )
        return MERGE_EXIT, None

    has_video = bool(signatures[0].get("has_video"))
    ext = "mkv" if has_video else (parts[0].get("ext") or "").lower()
    if not ext:
        ck.warn(f"[merge] 无法确定合并产物的容器格式: {parts[0]['path']}")
        return MERGE_EXIT, None
    if not has_video:
        for part in parts[1:]:
            part_ext = (part.get("ext") or os.path.splitext(part["path"])[1].lstrip(".")).lower()
            if part_ext != ext:
                ck.warn(f"[merge] 纯音频分P 扩展名不一致（.{ext} vs .{part_ext}），拒绝合并")
                return MERGE_EXIT, None

    consistent_subs = len({sig.get("subtitle_count", 0) for sig in signatures}) == 1
    if not consistent_subs:
        ck.warn("[merge] 各分P 字幕/弹幕轨数量不一致，合并成品仅保留音视频轨")

    out_dir = os.path.dirname(parts[0]["path"])
    out_path = os.path.join(out_dir, f"{_safe_filename(title)}.merged.{ext}")
    tmp_path = f"{out_path}.partial.{ext}"
    total_duration = sum(sig.get("duration") or 0.0 for sig in signatures)
    chapters = [
        {"title": part.get("title") or f"p{part['index']:02d}", "duration": sig.get("duration") or 0.0}
        for part, sig in zip(parts, signatures)
    ]
    use_chapters = ext in CHAPTER_CONTAINERS
    concat_path = meta_path = None

    ck.log("merge", f"合并 {len(parts)} 个分P -> {out_path}（约 {total_duration / 60.0:.1f} 分）")
    try:
        fd, concat_path = tempfile.mkstemp(prefix="merge_concat_", suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(build_concat_list([part["path"] for part in parts]))
        ck.register_tmp_file(concat_path)

        cmd = [
            ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "warning",
            "-f", "concat", "-safe", "0", "-i", concat_path,
        ]
        stream_maps = ["-map", "0"] if consistent_subs else ["-map", "0:v?", "-map", "0:a?"]
        if use_chapters:
            fd, meta_path = tempfile.mkstemp(prefix="merge_meta_", suffix=".txt")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(build_chapter_metadata(chapters))
            ck.register_tmp_file(meta_path)
            cmd.extend(["-i", meta_path, *stream_maps, "-map_metadata", "1", "-map_chapters", "1"])
        else:
            cmd.extend(stream_maps)
        cmd.extend(["-c", "copy", tmp_path])

        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6 * 3600)
        except (subprocess.TimeoutExpired, OSError) as exc:
            ck.warn(f"[merge] ffmpeg 执行失败: {type(exc).__name__}: {exc}")
            return MERGE_EXIT, None
        if proc.returncode != 0:
            ck.warn(f"[merge] ffmpeg 合并失败（rc={proc.returncode}）：{(proc.stderr or '').strip()[-600:]}")
            return MERGE_EXIT, None
        if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) == 0:
            ck.warn(f"[merge] ffmpeg 返回成功但未产出文件: {tmp_path}")
            return MERGE_EXIT, None
        try:
            os.replace(tmp_path, out_path)
        except OSError as exc:
            ck.warn(f"[merge] 无法写入合并产物: {out_path} -> {type(exc).__name__}: {exc}")
            return MERGE_EXIT, None
    finally:
        for p in (concat_path, meta_path, tmp_path):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass

    size_mb = os.path.getsize(out_path) / (1024.0 * 1024.0)
    ck.log("merge", f"完成: {out_path}（{size_mb:.1f} MB，分P 原件保留）")
    verify_merged_output(out_path, total_duration, len(parts) if use_chapters else 0)
    return 0, out_path

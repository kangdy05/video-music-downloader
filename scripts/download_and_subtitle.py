#!/usr/bin/env python3
"""B站/YouTube 视频: 边下边做字幕(确定性版本).
字幕优先级(YouTube): 人工字幕 > 本地 Whisper 转写。B站: 本地 Whisper 转写。
用法: python download_and_subtitle.py <视频URL>
"""
import sys, os, re, subprocess, threading

DIR = r"D:\Users\kangdy\Downloads\video-downloads"
YD = r"C:\Users\kangdy\.dsh\binaries\python\versions\3.13.12\Scripts\yt-dlp.exe"
DOWNLOADER_PY = r"C:\Users\kangdy\.dsh\binaries\python\versions\3.13.12\python.exe"
DOWNLOAD_WRAPPER = r"C:\Users\kangdy\.dsh\skills\video_music_downloader\scripts\download.py"
PY = r"C:\Users\kangdy\.dsh\skills\bilingual-subtitle\venv\Scripts\python.exe"
# 2026-11 修：本技能重排成 scripts/<模块>/ 后，本行原指向
# ...\bilingual-subtitle\scripts\generate_subtitles.py，那个路径已不存在。
# 现在在 scripts\pipeline\ 下。**本技能以后再挪模块，这里要同步。**
GEN = r"C:\Users\kangdy\.dsh\skills\bilingual-subtitle\scripts\pipeline\generate_subtitles.py"
COOKIES_BILI = r"C:\Users\kangdy\.dsh\skills\video_music_downloader\scripts\cookies_bilibili.txt"
FFMPEG_LOC = r"C:\Users\kangdy\.dsh\binaries\ffmpeg"
NODE = r"C:\Users\kangdy\.dsh\binaries\node\versions\22.22.2\node.exe"

AUDIO_NAME = "_audio"     # 固定音频临时名
VIDEO_NAME = "_video"     # 固定视频临时名
SUB_NAME = "_subtitle"    # 固定字幕临时名
SUB_LANGS = ["zh-CN", "zh-Hans", "zh", "en-orig", "en", "ai-zh"]


def is_youtube(url):
    return "youtube.com" in url or "youtu.be" in url


def yt_common(url):
    """站点相关的公共参数: YouTube 用 JS 挑战与 android 客户端(防漏人工字幕), B站用大会员 cookie."""
    if is_youtube(url):
        return [
            "--js-runtimes", f"node:{NODE}",
            "--remote-components", "ejs:github",
            "--extractor-args", "youtube:player_client=android",
        ]
    return ["--cookies", COOKIES_BILI]


def run_capture(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def downloader_command(url, ytdlp_args):
    """Use the hardened B站 wrapper; retain YouTube's JS challenge options."""
    if is_youtube(url):
        return [YD] + yt_common(url) + ytdlp_args + [url]
    return [DOWNLOADER_PY, DOWNLOAD_WRAPPER] + ytdlp_args + [url]


def clean_temp(dirpath):
    """删除上一轮的临时残留,避免误用旧文件."""
    for f in os.listdir(dirpath):
        if f.startswith(AUDIO_NAME) or f.startswith(VIDEO_NAME) or f.startswith(SUB_NAME):
            try:
                os.remove(os.path.join(dirpath, f))
            except OSError:
                pass


def fetch_title(url):
    try:
        r = run_capture(downloader_command(url, ["--print", "%(title)s", "--skip-download"]))
        raw = (r.stdout or "").strip().split("\n")
        return re.sub(r'[\\/:*?"<>|\r\n]', "_", raw[0].strip()) if raw else ""
    except Exception:
        return ""


def try_fetch_subs(url):
    """下载人工字幕;返回第一个找到的 .srt 路径或 None.
    带上 android 客户端与 auto-subs 双保险,避免 YouTube 接口误将人工字幕归入自动字幕."""
    r = run_capture(downloader_command(url, ["--skip-download", "--write-subs", "--write-auto-subs",
                      "--sub-langs", ",".join(SUB_LANGS), "--convert-subs", "srt",
                      "--ffmpeg-location", FFMPEG_LOC,
                      "-o", os.path.join(DIR, SUB_NAME + ".%(ext)s")]))
    if r.returncode != 0:
        return None
    for lang in SUB_LANGS:
        p = os.path.join(DIR, f"{SUB_NAME}.{lang}.srt")
        if os.path.exists(p) and os.path.getsize(p) > 0:
            return p
    return None




def main():
    if len(sys.argv) < 2:
        print("用法: python download_and_subtitle.py <视频URL>")
        return 1
    url = sys.argv[1]
    os.makedirs(DIR, exist_ok=True)
    clean_temp(DIR)

    title = fetch_title(url)
    print(f"  标题: {title or '(未取到)'}", flush=True)

    # [1] 字幕优先(仅 YouTube): 人工字幕 > 本地 Whisper
    print("[1/4] 获取字幕...", flush=True)
    sub_file = try_fetch_subs(url) if is_youtube(url) else None
    transcribe_done = threading.Event()
    if sub_file:
        print(f"  [字幕] 使用人工字幕: {os.path.basename(sub_file)}(跳过本地转写)", flush=True)
        transcribe_done.set()
    else:
        print("  [字幕] 无可用在线字幕 → 本地 Whisper", flush=True)
        r = run_capture(downloader_command(url, ["-f", "bestaudio/best",
                          "-o", os.path.join(DIR, AUDIO_NAME + ".%(ext)s")]))
        audio = None
        for f in os.listdir(DIR):
            if f.startswith(AUDIO_NAME) and not f.endswith(".srt"):
                audio = os.path.join(DIR, f)
                break
        if audio:
            print(f"  [音频] {os.path.basename(audio)} ({os.path.getsize(audio) // 1024} KB)", flush=True)
            def transcribe():
                try:
                    run_capture([PY, GEN, audio])
                finally:
                    transcribe_done.set()
            threading.Thread(target=transcribe, daemon=True).start()
            print("  [转写] 后台已启动", flush=True)
        else:
            print("  [!!] 音频下载失败,跳过转写(仍下视频)", flush=True)
            transcribe_done.set()

    # [2] 视频(固定名, 默认合并 mkv 承载高音画质);失败要看得见
    print("[2/4] 下载视频并合并...", flush=True)
    r = run_capture(downloader_command(url,
                    ["-f", "bestvideo+bestaudio/best", "--merge-output-format", "mkv",
                     "--ffmpeg-location", FFMPEG_LOC,
                     "-o", os.path.join(DIR, VIDEO_NAME + ".%(ext)s")]))
    if r.returncode != 0:
        print(f"  [!!] 视频下载失败 exit={r.returncode}", flush=True)
        if r.stderr:
            print("  stderr:", r.stderr[-300:], flush=True)

    # [3] 等待转写(若有);1 小时音频要 ~15 分钟,给足 60 分钟上限
    print("[3/4] 等待字幕就绪...", flush=True)
    transcribe_done.wait(timeout=3600)

    # [4] 整理产物
    print("[4/4] 整理产物...", flush=True)
    video_file = None
    for ext in [".mkv", ".mp4"]:
        candidate = os.path.join(DIR, VIDEO_NAME + ext)
        if os.path.exists(candidate):
            video_file = candidate
            break
    if not video_file:
        for f in sorted(os.listdir(DIR)):
            if f.startswith(VIDEO_NAME) and (f.endswith(".mkv") or f.endswith(".mp4")) and not f.endswith(".part"):
                video_file = os.path.join(DIR, f)
                break
    if video_file and title:
        try:
            ext = os.path.splitext(video_file)[1] or ".mkv"
            new_video = os.path.join(DIR, title + ext)
            os.replace(video_file, new_video)
            video_file = new_video
        except OSError:
            pass

    final_sub = None
    if sub_file:
        final_sub = sub_file
    else:
        srt = os.path.join(DIR, AUDIO_NAME + ".srt")
        if os.path.exists(srt) and os.path.getsize(srt) > 0:
            final_sub = srt

    if final_sub:
        if video_file:
            target = os.path.splitext(video_file)[0] + ".srt"
        else:
            target = os.path.join(DIR, (title or "subtitle") + ".srt")
        try:
            os.replace(final_sub, target)
            print(f"✅ 字幕: {os.path.basename(target)}", flush=True)
        except OSError:
            print(f"  字幕已生成但改名失败,留在 {os.path.basename(final_sub)}", flush=True)
    else:
        print("  (字幕未生成:无在线字幕且转写失败)", flush=True)

    # 清理临时残留
    for f in os.listdir(DIR):
        if (f.startswith(AUDIO_NAME) or f.startswith(SUB_NAME)
                or (f.startswith(VIDEO_NAME) and (f.endswith(".part") or f.endswith(".ytdl")))):
            try:
                os.remove(os.path.join(DIR, f))
            except OSError:
                pass

    print("完成。", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

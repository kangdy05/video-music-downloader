#!/usr/bin/env python3
"""
B站弹幕 → ASS → 封装进 MKV（一层薄封装）。

真正干活的都是现成工具：
  - 弹幕 XML：B站 comment.bilibili.com / api.bilibili.com（本脚本负责换 cid、带登录态）
  - XML → ASS：DanmakuFactory CLI（hihkm/DanmakuFactory，负责防重叠、密度、透明度）
  - 封装：ffmpeg -c copy（本脚本负责中文路径、字幕轨元数据）

用法（PowerShell，解释器用技能自带的 python）：
  danmaku.py attach --video "X.mkv" --ep-id 68540
  danmaku.py fetch  --ep-id 68540 --out d.xml
  danmaku.py to-ass --xml d.xml --ass d.ass --width 3840 --height 2080
  danmaku.py mux    --video X.mkv --ass d.ass --out Y.mkv

约定：
  - 弹幕是**独立字幕轨**，不是内嵌画面；能不能滚取决于播放器 libass（PotPlayer/mpv/MPC-HC）。
  - 默认输出 "<视频名>.danmaku.mkv"，源文件不动。
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import cookies as ck

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

FFMPEG = ck.ffmpeg_path() or r"C:\Users\kangdy\.dsh\binaries\ffmpeg\ffmpeg.exe"
FFPROBE = ck.ffprobe_path() or r"C:\Users\kangdy\.dsh\binaries\ffmpeg\ffprobe.exe"
DANMAKU_FACTORY = ck.DANMAKU_FACTORY
FONT_FALLBACK = "Microsoft YaHei"
UA = ck.UA


def die(msg, code=1):
    print(f"[danmaku] {msg}", file=sys.stderr)
    raise SystemExit(code)


def run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return p.returncode, (p.stdout or ""), (p.stderr or "")


def http_get(url, referer="https://www.bilibili.com/", timeout=25, retries=3, proxy=None):
    """B站对连续请求会甩 412：退避重试，别一次就判死。"""
    headers = {"User-Agent": UA, "Referer": referer}
    ck_header = ck.bili_cookie_header()
    if ck_header:
        headers["Cookie"] = ck_header
    opener = ck.build_opener(proxy)
    backoff = (6, 18, 45)
    last = None
    for attempt in range(retries + 1):
        try:
            with opener.open(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code in (412, 429, 403) and attempt < retries:
                wait = backoff[min(attempt, len(backoff) - 1)]
                print(f"[danmaku] {exc.code} 退避 {wait}s 后重试: {url}", file=sys.stderr)
                time.sleep(wait)
                continue
            raise
        except Exception as exc:
            last = exc
            if attempt < retries:
                time.sleep(3)
                continue
            raise
    raise last


URL_BV_RE = re.compile(r"/video/(BV[0-9A-Za-z]+)")
URL_EP_RE = re.compile(r"/bangumi/play/ep(\d+)")
URL_SS_RE = re.compile(r"/bangumi/play/ss(\d+)")
URL_P_RE = re.compile(r"[?&]p=(\d+)")


def parse_bili_url(url):
    """从 B站 网页地址里认出 bvid/page 或 ep_id / season_id。认不出就抛错。"""
    m = URL_EP_RE.search(url)
    if m:
        return {"ep_id": m.group(1)}
    m = URL_BV_RE.search(url)
    if m:
        pm = URL_P_RE.search(url)
        return {"bvid": m.group(1), "page": int(pm.group(1)) if pm else 1}
    m = URL_SS_RE.search(url)
    if m:
        return {"season_id": m.group(1)}
    raise ValueError("认不出这个 B站 地址: " + url)


def resolve_cid(args):
    """--cid / --ep-id / --bvid / --from-url 统一换成 (cid, 标题)。只换 id，不下载媒体。"""
    proxy = getattr(args, "proxy", None)
    if getattr(args, "from_url", None) and not (args.cid or args.ep_id or args.bvid):
        info = parse_bili_url(args.from_url)
        if "ep_id" in info:
            args.ep_id = info["ep_id"]
        elif "bvid" in info:
            args.bvid, args.page = info["bvid"], info.get("page", 1)
        else:
            d = json.loads(http_get(f"https://api.bilibili.com/pgc/view/web/season?season_id={info['season_id']}", proxy=proxy).decode("utf-8", "replace"))
            if d.get("code") != 0 or not d["result"].get("episodes"):
                die(f"番剧 season 解析失败: {d.get('message')}")
            e = d["result"]["episodes"][0]
            args.ep_id = e["ep_id"]
    if args.cid:
        return str(args.cid), ""
    if args.ep_id:
        d = json.loads(http_get(f"https://api.bilibili.com/pgc/view/web/season?ep_id={args.ep_id}", proxy=proxy).decode("utf-8", "replace"))
        if d.get("code") != 0:
            die(f"番剧集数解析失败: {d.get('message')}")
        for e in d["result"].get("episodes", []):
            if str(e.get("ep_id")) == str(args.ep_id):
                return str(e["cid"]), e.get("long_title") or e.get("title") or ""
        die(f"ep_id={args.ep_id} 不在返回的分集里")
    if args.bvid:
        d = json.loads(http_get(f"https://api.bilibili.com/x/web-interface/view?bvid={args.bvid}", proxy=proxy).decode("utf-8", "replace"))
        if d.get("code") != 0:
            die(f"投稿解析失败: {d.get('message')}")
        pages = d["data"].get("pages") or []
        idx = (args.page or 1) - 1
        if idx < 0 or idx >= len(pages):
            die(f"--page {args.page} 超出范围（共 {len(pages)} P）")
        return str(pages[idx]["cid"]), d["data"].get("title", "")
    die("需要 --cid、--ep-id 或 --bvid 之一")


def cmd_fetch(args):
    cid, title = resolve_cid(args)
    proxy = getattr(args, "proxy", None)
    referer = f"https://www.bilibili.com/bangumi/play/ep{args.ep_id}" if args.ep_id else "https://www.bilibili.com/"
    data = None
    for url in (f"https://comment.bilibili.com/{cid}.xml",
                f"https://api.bilibili.com/x/v1/dm/list.so?oid={cid}"):
        try:
            raw = http_get(url, referer=referer, proxy=proxy)
        except Exception as exc:
            print(f"[danmaku] 警告: {url} 失败: {exc}", file=sys.stderr)
            continue
        if raw:
            # 拿到就用：压缩流首字节不是 '<'，不能拿它当"失败"再去找下一个接口
            data = raw
            break
    if not data:
        die("弹幕下载失败（两个接口都没拿到内容）")
    if data[:1] != b"<":
        try:
            data = zlib.decompress(data, -15)
        except Exception:
            try:
                data = zlib.decompress(data)
            except Exception as exc:
                die(f"弹幕流解压失败: {exc}")
    with open(args.out, "wb") as fh:
        fh.write(data)
    print(f"[danmaku] cid={cid} {title} -> {args.out} ({len(data)} bytes)")
    return args.out


def probe_video(path):
    rc, out, _ = run([FFPROBE, "-v", "error", "-select_streams", "v:0",
                      "-show_entries", "stream=width,height:stream_tags=language,title",
                      "-show_entries", "format=duration", "-of", "json", path])
    try:
        d = json.loads(out or "{}")
        v = (d.get("streams") or [{}])[0]
        return int(v.get("width") or 0), int(v.get("height") or 0)
    except Exception:
        return 0, 0


def probe_subtitles(video):
    rc, out, _ = run([FFPROBE, "-v", "error", "-select_streams", "s",
                      "-show_entries", "stream=index,codec_name:stream_tags=title,language",
                      "-of", "json", video])
    try:
        return json.loads(out or "{}").get("streams", [])
    except Exception:
        return []


def cmd_to_ass(args):
    """XML → ASS 交给 DanmakuFactory；这里只负责把参数换算成它的命令行。"""
    if not os.path.exists(DANMAKU_FACTORY):
        die(f"找不到 DanmakuFactory CLI: {DANMAKU_FACTORY}（去 github.com/hihkm/DanmakuFactory 下 "
            f"DanmakuFactory*_Release_CLI.zip，解到该目录）")
    w, h = args.width, args.height
    if not (w and h):
        die("to-ass 需要 --width/--height（attach 会自动从视频读）")
    fontsize = args.font_size or max(16, int(round(38 * h / 1080)))
    cmd = [DANMAKU_FACTORY, "-o", "ass", args.ass, "-i", "xml", args.xml,
           "-r", f"{w}x{h}",
           "-s", str(args.duration),
           "-f", str(args.static_duration),
           "-S", str(fontsize),
           "-N", args.font,
           "-L", str(args.outline),
           "-D", str(args.shadow),
           "-O", str(args.opacity),
           "-B", "FALSE",
           "--showmsgbox", "FALSE"]
    if args.density is not None:
        cmd += ["-d", str(args.density)]
    if args.blockmode:
        cmd += ["-b", args.blockmode]
    rc, out, err = run(cmd)
    if rc != 0 or not os.path.exists(args.ass):
        die(f"DanmakuFactory 转换失败(rc={rc}): {(err or out).strip()[:500]}")
    pool = ""
    for line in out.splitlines():
        if "Danmaku Pool" in line:
            pool = line.strip()
    print(f"[danmaku] ASS -> {args.ass}（{pool or '转换完成'}）")
    if getattr(args, "merge_sub", None):
        merge_subtitles(args.ass, args.merge_sub, w, h)
    return args.ass


SRT_TIME = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})[,\.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,\.](\d{1,3})")


def _srt_time_to_ass(h, m, s, ms):
    return f"{int(h):d}:{int(m):02d}:{int(s):02d}.{int(ms):02d}"


def _load_srt(path, W, H):
    """SRT → (styles, events)；样式按分辨率换算，字幕固定贴底。"""
    raw = open(path, "rb").read().decode("utf-8-sig", "replace")
    blocks = re.split(r"\n\s*\n", raw.replace("\r\n", "\n"))
    events = []
    for block in blocks:
        lines = [l for l in block.split("\n") if l.strip()]
        if len(lines) < 2:
            continue
        m = SRT_TIME.search(block)
        if not m:
            continue
        g = m.groups()
        start = _srt_time_to_ass(g[0], g[1], g[2], int(g[3].ljust(2, "0")[:2]))
        end = _srt_time_to_ass(g[4], g[5], g[6], int(g[7].ljust(2, "0")[:2]))
        text = "\\N".join(l.replace("{", "｛").replace("}", "｝").replace("\\", "/")
                           for l in lines[lines.index(m.group(0)) + 1:] or lines[1:])
        if not text:
            continue
        events.append(f"Dialogue: 1,{start},{end},S_Sub,,0,0,0,,{text}")
    size = max(18, int(round(46 * H / 1080)))
    margin = max(10, int(round(48 * H / 1080)))
    styles = [f"Style: S_Sub,{FONT_FALLBACK},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,"
              f"0,0,0,0,100,100,0,0,1,{max(1.0, round(2 * H / 1080, 1))},0,2,10,10,{margin},1"]
    return styles, events


def _load_ass_like(path, W, H):
    """ASS/SSA → (styles, events)；样式名加 S_ 前缀，字号按分辨率缩放。"""
    raw = open(path, "rb").read().decode("utf-8-sig", "replace")
    their_h = H
    m = re.search(r"PlayResY:\s*(\d+)", raw)
    if m:
        their_h = int(m.group(1)) or H
    ratio = H / their_h if their_h else 1.0

    styles, events = [], []
    in_styles = in_events = False
    for line in raw.splitlines():
        s = line.strip()
        if s.startswith("[V4+ Styles]") or s.startswith("[V4 Styles]"):
            in_styles, in_events = True, False
            continue
        if s.startswith("[Events]"):
            in_styles, in_events = False, True
            continue
        if s.startswith("[") :
            in_styles = in_events = False
            continue
        if in_styles and s.startswith("Style:"):
            parts = [p.strip() for p in s[len("Style:"):].split(",")]
            if len(parts) < 23:
                continue
            parts[0] = "S_" + parts[0]
            try:
                parts[2] = str(max(8, int(round(float(parts[2]) * ratio))))
            except ValueError:
                pass
            styles.append("Style: " + ",".join(parts))
        elif in_events and s.startswith("Dialogue:"):
            body = s[len("Dialogue:"):].strip()
            head, sep, text = body.partition(",")
            fields = body.split(",", 9)
            if len(fields) < 10:
                continue
            fields[3] = "S_" + fields[3]
            events.append("Dialogue: " + ",".join(fields))
    return styles, events


def merge_subtitles(ass_path, sub_path, W, H):
    """把另一条字幕（ASS/SSA/SRT）并进弹幕 ASS：一条轨里同时显示字幕与弹幕。"""
    ext = os.path.splitext(sub_path)[1].lower()
    if ext in (".srt",):
        add_styles, add_events = _load_srt(sub_path, W, H)
    elif ext in (".ass", ".ssa"):
        add_styles, add_events = _load_ass_like(sub_path, W, H)
    else:
        die(f"只支持 .ass/.ssa/.srt 合并，收到: {sub_path}")
    if not add_events:
        print("[danmaku] 警告: 合并的字幕文件里没有解析到事件", file=sys.stderr)
        return 0
    lines = open(ass_path, encoding="utf-8").read().splitlines()
    last_style = max((i for i, l in enumerate(lines) if l.startswith("Style:")), default=None)
    if last_style is None:
        die("弹幕 ASS 里找不到 Style 行，无法合并")
    out = lines[:last_style + 1] + add_styles + lines[last_style + 1:] + add_events
    open(ass_path, "w", encoding="utf-8", newline="\n").write("\n".join(out) + "\n")
    print(f"[danmaku] 已合并字幕 {len(add_events)} 条（{os.path.basename(sub_path)}）")
    return len(add_events)


def _is_ascii(path):
    try:
        path.encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


def _stage(src, dst):
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _replace_into(src, dst, tries=3):
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(1.5)


def cmd_mux(args):
    if not os.path.exists(args.ass):
        die(f"ASS 不存在: {args.ass}")
    replace = getattr(args, "replace", False)
    if replace:
        if args.out:
            die("--replace 是原地替换，不能同时给 --out")
        if os.path.splitext(args.video)[1].lower() != ".mkv":
            die("--replace 仅支持 MKV；其他容器请另存 .danmaku.mkv")
        out = args.video
    else:
        out = args.out or os.path.splitext(args.video)[0] + ".danmaku.mkv"
        if os.path.abspath(out) == os.path.abspath(args.video):
            die("输出不能覆盖源视频；要覆盖请用 --replace")
    # ffmpeg 在 Windows 上按 ANSI 解释命令行，中文路径会 Illegal byte sequence：
    # 非 ASCII 路径时在同盘 ASCII 暂存目录里硬链接跑完再搬回去。
    need_stage = replace or not (_is_ascii(args.video) and _is_ascii(args.ass) and _is_ascii(out))
    if need_stage:
        drive = os.path.splitdrive(os.path.abspath(args.video))[0] or "C:"
        stage = tempfile.mkdtemp(prefix=".dmux-", dir=drive + os.sep)
        v_in = os.path.join(stage, "in" + (os.path.splitext(args.video)[1] or ".mkv"))
        a_in = os.path.join(stage, "dm.ass")
        o_tmp = os.path.join(stage, "out.mkv")
        _stage(args.video, v_in)
        _stage(args.ass, a_in)
    else:
        stage, v_in, a_in, o_tmp = None, args.video, args.ass, out

    subs = probe_subtitles(v_in)
    # 已经有一条同名弹幕轨就先摘掉，避免重复封装时越叠越多
    existing = [s for s in subs if ((s.get("tags") or {}).get("title") == args.track_name)]
    maps = ["-map", "0"]
    for s in existing:
        maps += ["-map", "-0:%d" % s["index"]]
    maps += ["-map", "1"]
    idx = len(subs) - len(existing)
    disp = "0" if getattr(args, "no_default", False) else "default+forced"
    cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
           "-i", v_in, "-i", a_in] + maps + ["-c", "copy",
           "-metadata:s:s:%d" % idx, f"language={args.lang}",
           "-metadata:s:s:%d" % idx, f"title={args.track_name}",
           "-disposition:s:%d" % idx, disp,
           o_tmp]
    try:
        rc, _, err = run(cmd)
        if rc != 0:
            die(f"封装失败(ffmpeg rc={rc}): {(err or '').strip()[:600]}")
        total = probe_subtitles(o_tmp if stage else out)
        if existing:
            print(f"[danmaku] 已替换原有弹幕轨 {len(existing)} 条")
        if stage:
            if replace and getattr(args, "backup", False):
                bak = args.video + ".bak"
                try:
                    os.link(args.video, bak)
                except OSError:
                    shutil.copy2(args.video, bak)
                print(f"[danmaku] 原文件备份 -> {bak}")
            _replace_into(o_tmp, out)
    finally:
        # 失败也别把 .dmux-* 暂存目录留在盘根
        if stage and os.path.isdir(stage):
            shutil.rmtree(stage, ignore_errors=True)
    print(f"[danmaku] 封装完成 -> {out}（字幕轨 {len(total)} 条，源视频原有 {len(subs)} 条）")
    return out


def cmd_attach(args):
    """一条命令：抓 XML → DanmakuFactory 转 ASS → ffmpeg 封装。中间文件放 ASCII 临时目录。"""
    final_out = args.out
    auto_workdir = not bool(args.workdir)
    workdir = args.workdir or tempfile.mkdtemp(prefix="dm-")
    os.makedirs(workdir, exist_ok=True)
    try:
        cid, _ = resolve_cid(args)
        args.cid = cid
        xml = os.path.join(workdir, f"danmaku.{cid}.xml")
        ass = os.path.join(workdir, f"danmaku.{cid}.ass")
        args.out = xml
        cmd_fetch(args)
        w, h = probe_video(args.video)
        if not (w and h):
            print("[danmaku] 警告: 读不到视频分辨率，按 1920x1080 排", file=sys.stderr)
            w, h = 1920, 1080
        args.width, args.height = w, h
        args.xml, args.ass = xml, ass
        cmd_to_ass(args)
        args.out = final_out
        return cmd_mux(args)
    finally:
        if auto_workdir and os.path.isdir(workdir):
            shutil.rmtree(workdir, ignore_errors=True)


def build_parser():
    p = argparse.ArgumentParser(description="B站弹幕 → ASS(DanmakuFactory) → 封装进 MKV(ffmpeg)")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_source(sp):
        sp.add_argument("--cid", help="弹幕 oid（分P 的 cid）")
        sp.add_argument("--ep-id", help="番剧分集 ep_id，如 68540")
        sp.add_argument("--bvid", help="投稿 BV 号")
        sp.add_argument("--page", type=int, default=1, help="配合 --bvid 选第几 P（从 1 起）")
        sp.add_argument("--from-url", help="B站 网页地址（/video/BV... 或 /bangumi/play/ep...），自动认 bvid/ep")
        sp.add_argument("--proxy", default=None, help="HTTP 代理地址；传 --proxy= 强制直连绕过系统代理")

    def add_conv_opts(sp):
        sp.add_argument("--width", type=int, help="视频宽（不给就按视频实际分辨率）")
        sp.add_argument("--height", type=int, help="视频高")
        sp.add_argument("--font-size", type=int, help="字号；不给就按 1080p=38 等比换算")
        sp.add_argument("--font", default="Microsoft YaHei", help="字体名")
        sp.add_argument("--duration", type=float, default=8.0, help="滚动弹幕横穿屏幕的秒数")
        sp.add_argument("--static-duration", type=float, default=4.0, help="顶部/底部弹幕停留秒数")
        sp.add_argument("--outline", type=float, default=1.0, help="描边宽度 0-4")
        sp.add_argument("--shadow", type=float, default=0.0, help="阴影深度 0-4")
        sp.add_argument("--opacity", type=int, default=200, help="不透明度 1-255（255 最不透明）")
        sp.add_argument("--density", type=int, default=-1, help="同屏最大条数；-1=不重叠（默认），0=不限")
        sp.add_argument("--blockmode", help="屏蔽类型，如 L2R-TOP-BOTTOM-SPECIAL")
        sp.add_argument("--merge-sub", help="把另一条字幕(.ass/.ssa/.srt)并进同一条轨，字幕+弹幕同屏")

    f = sub.add_parser("fetch", help="只抓弹幕 XML")
    f.add_argument("--out", required=True, help="XML 落盘路径")
    add_source(f)

    t = sub.add_parser("to-ass", help="XML → ASS（DanmakuFactory）")
    t.add_argument("--xml", required=True)
    t.add_argument("--ass", required=True)
    add_conv_opts(t)

    m = sub.add_parser("mux", help="把 ASS 封装进 MKV（ffmpeg）")
    m.add_argument("--video", required=True)
    m.add_argument("--ass", required=True)
    m.add_argument("--out")
    m.add_argument("--track-name", default="弹幕")
    m.add_argument("--lang", default="zho")
    m.add_argument("--replace", action="store_true", help="原地替换源文件（默认另存 .danmaku.mkv）")
    m.add_argument("--backup", action="store_true", help="配合 --replace，先留一个 .bak")
    m.add_argument("--no-default", action="store_true", help="不把弹幕轨设为默认/forced（默认是设为默认，像 B站 那样自动显示）")

    a = sub.add_parser("attach", help="一条命令：抓弹幕 → 转 ASS → 封装")
    a.add_argument("--video", required=True)
    a.add_argument("--out")
    a.add_argument("--track-name", default="弹幕")
    a.add_argument("--lang", default="zho")
    a.add_argument("--workdir", help="中间文件目录；不给就用临时目录")
    a.add_argument("--replace", action="store_true", help="原地替换源文件（默认另存 .danmaku.mkv）")
    a.add_argument("--backup", action="store_true", help="配合 --replace，先留一个 .bak")
    a.add_argument("--no-default", action="store_true", help="不把弹幕轨设为默认/forced")
    add_source(a)
    add_conv_opts(a)
    return p


def main():
    args = build_parser().parse_args()
    {"fetch": cmd_fetch, "to-ass": cmd_to_ass, "mux": cmd_mux, "attach": cmd_attach}[args.cmd](args)


if __name__ == "__main__":
    main()

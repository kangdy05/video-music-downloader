#!/usr/bin/env python3
"""站点直链解析（resolver）：把 yt-dlp 不认识的页面 URL 换成可下载的媒体直链。

契约见 references/guide.md 的「站点直链解析」。本模块只做两件事：

  1. 认出站点、取回页面 HTML；
  2. 从页面里算出 m3u8 直链，外加下载它需要的上下文（Referer、代理）。

下载、选流、落盘、黑名单一律仍由 download.py + yt-dlp 负责，本模块不拼下载链路。

单独运行可当调试口（会联网）：

    python resolve_stream.py <页面 URL> [--proxy http://127.0.0.1:7897] [--timeout 20]

成功时打印一行 JSON：{"stream_url": ..., "referer": ..., "title": ...}；
失败时打印 {"error": ...} 并以退出码 1 结束。
"""

import gzip
import json
import os
import re
import sys
import urllib.request
from collections import Counter
from urllib.parse import urlsplit

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

DEFAULT_TIMEOUT = 25
DEFAULT_REFERER = "https://missav.ws/"
# 桌面级 UA 是硬条件：实测同一个 surrit 分段，短 UA 直接 403，完整 Chrome UA 才 200。
BROWSER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    # 少这几条 Sec-Fetch-* 会被 Cloudflare 判成脚本，实测直接 403。
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
}

# 站点域名的来源不是猜的：页面里自带的那段域名黑名单（x\d{6}\.u 跳转站规避逻辑）
# 列出了同族全部域名，这里只保留能给出 m3u8 的这一族主机名。
MISS_HOSTS = (
    "missav.ws", "missav.com", "missav.ai", "missav.live",
    "missav123.com", "missav789.com", "missav888.com", "missav01.com",
    "njavtv.com", "myav.com", "thisav2.com", "123av.org", "kizzew.com",
)

_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
# 页面里同一 UUID 会重复上百次（seek 缩略图配置就是 https:\/\/surrit.com\/<uuid>\/seek\/...），
# 所以既接受未转义的 / 也接受 JSON 里转义过的 \/。
_SURRIT_UUID_RE = re.compile(r"surrit\.com(?:\\?/)+(" + _UUID + ")")
_SURRIT_PLAYLIST_RE = re.compile(r"https?://surrit\.com(?:\\?/)+" + _UUID + r"(?:\\?/)+playlist\.m3u8")
_ANY_M3U8_RE = re.compile(r"https?://[^\s\"'\\<>]+?\.m3u8")
_PACKED_RE = re.compile(
    r"eval\(function\(p,a,c,k,e,d\)[\s\S]{0,400}?\}\('"
    r"((?:[^'\\]|\\.)*)',(\d+),(\d+),'((?:[^'\\]|\\.)*)'\.split\('\|'\)"
)
_TITLE_TAG_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
_OG_TITLE_RE = re.compile(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)', re.I)


def system_proxy() -> str | None:
    """系统代理（Windows 走注册表，其它平台走环境变量）。取不到就返回 None。"""
    try:
        proxies = urllib.request.getproxies()
    except Exception:  # noqa: BLE001 - 取不到代理不是错误，直连就行
        return None
    for key in ("https", "http"):
        value = proxies.get(key)
        if value:
            return value
    return None


def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def is_resolvable(url: str) -> bool:
    """这个 URL 是否属于本模块要接手的站点（只看主机名，不联网）。"""
    if not url.lower().startswith(("http://", "https://")):
        return False
    host = host_of(url)
    if not host:
        return False
    return any(host == item or host.endswith("." + item) for item in MISS_HOSTS)


def _http_get(url: str, proxy: str | None, timeout: int,
              headers: dict | None = None) -> tuple[int, str, str | None]:
    """取页面，返回 (状态码, 正文, 实际用上的代理)。

    proxy 为 None 时先试系统代理，系统代理调不通再退回直连一次 ——
    代理软件没开的时候不能让整条下载路径跟着挂。
    """
    request_headers = dict(BROWSER_HEADERS)
    if headers:
        request_headers.update(headers)
    if proxy == "":
        attempts = [None]
    elif proxy is not None:
        attempts = [proxy]
    else:
        detected = system_proxy()
        attempts = [detected, None] if detected else [None]
    last_error = ""
    for candidate in attempts:
        handlers = []
        if candidate:
            handlers.append(urllib.request.ProxyHandler({"http": candidate, "https": candidate}))
        else:
            # 系统代理存在但连不通时，必须显式绕开，否则 urllib 会继续走注册表代理。
            handlers.append(urllib.request.ProxyHandler({}))
        opener = urllib.request.build_opener(*handlers)
        request = urllib.request.Request(url, headers=request_headers)
        try:
            response = opener.open(request, timeout=timeout)
            body = response.read()
            if (response.headers.get("content-encoding") or "").lower() == "gzip":
                body = gzip.decompress(body)
            return response.status, body.decode("utf-8", "replace"), candidate
        except Exception as exc:  # noqa: BLE001 - 逐个通路试，最后统一报错
            last_error = "%s: %s" % (type(exc).__name__, exc)
            code = getattr(exc, "code", None)
            if code and code not in (403, 407, 502, 503, 504):
                return int(code), "", candidate
    return 0, last_error, None


def _page_title(html: str) -> str:
    for pattern in (_OG_TITLE_RE, _TITLE_TAG_RE):
        match = pattern.search(html)
        if match:
            title = re.sub(r"\s+", " ", match.group(1)).strip()
            # 站点标题形态是「<番号> <标题> - <女优> - MissAV |」，尾巴对文件名没有意义。
            title = re.sub(r"\s*[-|]\s*MissAV.*$", "", title, flags=re.I).strip()
            if title:
                return title
    return ""


_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"
_DIGIT_VALUE = {char: index for index, char in enumerate(_DIGITS)}
_DIGIT_VALUE.update({char: 36 + index for index, char in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ")})


def _packer_word(value: int, base: int) -> str:
    """复刻 packer 的 e(c)：0-9 / a-z / A-Z 的顺序，即 base<=62 的变体。"""
    if value == 0:
        return _DIGITS[0]
    out = ""
    while value:
        value, remainder = divmod(value, base)
        out = (chr(remainder + 29) if remainder > 35 else _DIGITS[remainder]) + out
    return out


def unpack_packer(payload: str, base: int, count: int, table: str) -> str:
    """解 Dean Edwards 打包段（站点用它在 DOMContentLoaded 里拼出 m3u8 直链）。"""
    words = table.split("|")
    text = payload
    for index in range(min(count, len(words)) - 1, -1, -1):
        replacement = words[index]
        if not replacement:
            continue
        word = _packer_word(index, base)
        text = re.sub(r"\b" + re.escape(word) + r"\b", replacement, text)
    return text


def _unescape_slashes(text: str) -> str:
    return text.replace("\\/", "/")


def find_stream_url(html: str) -> str:
    """按可靠性从高到低取直链；拿不到返回空串。"""
    direct = _SURRIT_PLAYLIST_RE.search(html)
    if direct:
        return _unescape_slashes(direct.group(0))

    # seek 缩略图配置里就带着完整 URL（转义形式），UUID 出现次数比任何脚本都多。
    uuids = Counter(_SURRIT_UUID_RE.findall(html))
    if uuids:
        return "https://surrit.com/%s/playlist.m3u8" % uuids.most_common(1)[0][0]

    # 页面自己的 player 脚本是唯一真相：解包后能同时拿到 playlist 与各清晰度直链。
    for match in _PACKED_RE.finditer(html):
        try:
            unpacked = unpack_packer(match.group(1), int(match.group(2)), int(match.group(3)), match.group(4))
        except (ValueError, ZeroDivisionError):
            continue
        hit = _SURRIT_PLAYLIST_RE.search(unpacked) or _ANY_M3U8_RE.search(_unescape_slashes(unpacked))
        if hit:
            return _unescape_slashes(hit.group(0))

    # 最后兜底：页面里任何 m3u8。宁可交给 yt-dlp 试，也不假装"站点不支持"。
    fallback = _ANY_M3U8_RE.search(_unescape_slashes(html))
    return _unescape_slashes(fallback.group(0)) if fallback else ""


def resolve_url(url: str, proxy: str | None = None, timeout: int = DEFAULT_TIMEOUT) -> dict:
    """解析一个页面 URL。永远返回 dict：成功含 stream_url，失败含 error。"""
    if not is_resolvable(url):
        return {"error": "NOT_A_RESOLVABLE_HOST", "url": url}
    status, body, used_proxy = _http_get(url, proxy, timeout)
    if status == 0:
        return {"error": "PAGE_FETCH_FAILED:%s" % body[:160], "url": url}
    if status != 200:
        return {"error": "PAGE_HTTP_%s" % status, "url": url}
    stream_url = find_stream_url(body)
    if not stream_url:
        return {"error": "STREAM_URL_NOT_FOUND", "url": url}
    return {
        "url": url,
        "stream_url": stream_url,
        "referer": DEFAULT_REFERER,
        "title": _page_title(body),
        "site": "missav",
        "proxy": used_proxy,
    }


def _main(argv: list) -> int:
    proxy = None
    timeout = DEFAULT_TIMEOUT
    urls = []
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--":
            urls.extend(item for item in argv[index + 1:] if item.lower().startswith(("http://", "https://")))
            break
        if token == "--proxy" and index + 1 < len(argv):
            proxy = argv[index + 1]
            index += 2
            continue
        if token.startswith("--proxy="):
            proxy = token.split("=", 1)[1]
            index += 1
            continue
        if token == "--timeout" and index + 1 < len(argv):
            timeout = int(argv[index + 1])
            index += 2
            continue
        if token.lower().startswith(("http://", "https://")):
            urls.append(token)
        index += 1
    if not urls:
        print("用法: python resolve_stream.py <页面 URL> [--proxy URL] [--timeout 秒]", file=sys.stderr)
        return 2
    result = resolve_url(urls[0], proxy=proxy, timeout=timeout)
    print(json.dumps(result, ensure_ascii=False))
    return 1 if result.get("error") else 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
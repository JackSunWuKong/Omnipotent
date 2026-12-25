"""
轻量级本地流媒体回环代理服务 (Local Streaming Proxy)
解决三大跨平台/跨网络播放顽疾：
1. 自动注入源站 Referer 与真实 User-Agent，破解 CDN 防盗链 (403 Forbidden)
2. 动态重写 m3u8 内部相对与绝对切片、密钥与音轨路径（使用重定向后最终 URL）
3. 释放 Access-Control-Allow-Origin: * 并支持大文件流式 Range 转发与连接池复用
"""

import http.server
import re
import socketserver
import threading
import urllib.parse
import httpx

from http_client import get_shared_client, DEFAULT_HEADERS

_PROXY_SERVER = None
_PROXY_PORT = 0
_LOCK = threading.Lock()

AD_KEYWORDS = ["/ad/", "/ads/", "_ad_", "/ad_", "ad-", "advert", "guanggao", "tuiguang", "banner", "cpv", "cpm"]


def _is_ad_url(line_lower: str) -> bool:
    return any(k in line_lower for k in AD_KEYWORDS)


def resolve_direct_m3u8_stream(url: str, referer: str = "") -> str:
    """
    智能穿透中转播放页，提取出底层真实纯净的 m3u8 流媒体直链
    """
    url_lower = url.lower().split("?")[0]
    if url_lower.endswith((".m3u8", ".mp4", ".flv", ".webm", ".mkv", ".ts")):
        return url

    parsed = urllib.parse.urlparse(url)
    base_no_query = f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
    candidates = [
        base_no_query + "/index.m3u8",
        base_no_query + ".m3u8",
    ]
    headers = {
        "User-Agent": DEFAULT_HEADERS["User-Agent"],
        "Referer": referer or url,
    }
    client = get_shared_client()
    for cand in candidates:
        try:
            r = client.head(cand, headers=headers, timeout=3.0)
            ct = r.headers.get("content-type", "").lower()
            if r.status_code == 200 and "text/html" not in ct:
                if "mpegurl" in ct or "octet-stream" in ct or "text/plain" in ct:
                    return cand
                # 用小范围 GET 校验真实 #EXTM3U 头，防止 200 HTML 错误页误判
                rg = client.get(cand, headers={**headers, "Range": "bytes=0-128"}, timeout=3.0)
                if rg.status_code in (200, 206) and "#EXTM3U" in rg.text[:128]:
                    return cand
        except Exception:
            pass

    # 从返回的 HTML 中智能嗅探内嵌真实 m3u8 变量（支持 https:// 与 // 协议相对链接）
    try:
        r = client.get(url, headers=headers, timeout=4.0)
        if r.status_code == 200:
            html = r.text
            m = re.search(r'[\'"]((?:https?:)?//[^\'"]+\.m3u8[^\'"]*)[\'"]', html)
            if m:
                clean_stream = m.group(1).replace(r"\/", "/")
                if clean_stream.startswith("//"):
                    clean_stream = f"{parsed.scheme}:{clean_stream}"
                return clean_stream
    except Exception:
        pass

    return url


def clean_m3u8_ad_chunks(m3u8_text: str) -> str:
    """智能过滤 m3u8 中的插播广告、非标准私有标签与片头广告切片（确保不会误吞正片）"""
    lines = m3u8_text.splitlines()
    cleaned = []
    i = 0
    while i < len(lines):
        line = lines[i]
        line_s = line.strip()

        # 清除导致原生解码器报错的非标准私有扩展标签 (如 #EXT-X-MOUFLON)
        if line_s.startswith("#EXT-X-MOUFLON"):
            i += 1
            continue

        # 仅当存在闭合 #EXT-X-DISCONTINUITY（或紧邻结尾前闭合广告段）且命中广告特征时才跳过该区间
        if line_s == "#EXT-X-DISCONTINUITY":
            lookahead = 1
            is_ad_block = False
            found_closing_disc = False
            while i + lookahead < len(lines):
                next_l = lines[i + lookahead].strip()
                if next_l == "#EXT-X-DISCONTINUITY":
                    found_closing_disc = True
                    break
                if next_l == "#EXT-X-ENDLIST":
                    break
                if not next_l.startswith("#") and _is_ad_url(next_l.lower()):
                    is_ad_block = True
                lookahead += 1
            if is_ad_block and found_closing_disc:
                i += lookahead
                continue

        # 针对单行切片 URL 的广告关键字过滤
        if line_s and not line_s.startswith("#") and _is_ad_url(line_s.lower()):
            while cleaned and (cleaned[-1].strip().startswith("#EXTINF") or cleaned[-1].strip().startswith("#EXT-X-BYTERANGE")):
                cleaned.pop()
            i += 1
            continue

        cleaned.append(line)
        i += 1
    return "\n".join(cleaned)


class StreamProxyHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        parsed_path = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed_path.query)
        target_url = params.get("url", [None])[0]
        referer = params.get("ref", [""])[0]

        if not target_url:
            self.send_error(400, "Missing url parameter")
            return

        if not referer:
            p = urllib.parse.urlparse(target_url)
            referer = f"{p.scheme}://{p.netloc}/"

        headers = {
            "User-Agent": DEFAULT_HEADERS["User-Agent"],
            "Referer": referer,
            "Accept": "*/*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Accept-Encoding": "identity",
        }

        client_cookie = self.headers.get("Cookie")
        if client_cookie:
            headers["Cookie"] = client_cookie

        range_header = self.headers.get("Range")
        if range_header:
            headers["Range"] = range_header

        client = get_shared_client()
        try:
            clean_target_path = target_url.split("?")[0].lower()
            is_likely_m3u8 = ".m3u8" in clean_target_path

            # 对 m3u8 先读取文本做重写，对大视频/ts 分片走流式直传
            if is_likely_m3u8:
                resp = client.get(target_url, headers=headers, timeout=12.0)
                self._handle_response_or_m3u8(resp, target_url, referer)
                return

            with client.stream("GET", target_url, headers=headers, timeout=httpx.Timeout(30.0, connect=6.0)) as resp:
                content_type = resp.headers.get("content-type", "").lower()
                if "mpegurl" in content_type and resp.status_code == 200:
                    resp.read()
                    self._handle_response_or_m3u8(resp, target_url, referer)
                    return

                self.send_response(resp.status_code)
                if clean_target_path.endswith((".m4s", ".mp4")):
                    out_ct = "video/mp4"
                elif clean_target_path.endswith(".ts"):
                    out_ct = "video/mp2t"
                else:
                    out_ct = resp.headers.get("content-type", "application/octet-stream")

                self.send_header("Content-Type", out_ct)
                if "content-length" in resp.headers:
                    self.send_header("Content-Length", resp.headers["content-length"])
                if "content-range" in resp.headers:
                    self.send_header("Content-Range", resp.headers["content-range"])
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "Range, Content-Type")
                self.end_headers()

                for chunk in resp.iter_bytes(chunk_size=65536):
                    if chunk:
                        self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            try:
                self.send_error(500, f"Proxy Error: {e}")
            except Exception:
                pass

    def _handle_response_or_m3u8(self, resp: httpx.Response, target_url: str, referer: str):
        content_type = resp.headers.get("content-type", "").lower()
        is_m3u8 = ".m3u8" in target_url.lower() or "mpegurl" in content_type

        if is_m3u8 and resp.status_code == 200:
            sanitized_text = clean_m3u8_ad_chunks(resp.text)
            proxy_port = self.server.server_address[1]
            # 使用重定向后的最终 URL 解析相对分片路径，防止跨站跳转后相对路径错误
            final_base = str(resp.url)

            def _build_proxy_url(full_u: str) -> str:
                clean = full_u.split("?")[0].lower()
                if clean.endswith(".m3u8"):
                    subpath = "/proxy/stream.m3u8"
                elif clean.endswith(".m4s"):
                    subpath = "/proxy/chunk.m4s"
                elif clean.endswith(".mp4"):
                    subpath = "/proxy/video.mp4"
                elif clean.endswith(".ts"):
                    subpath = "/proxy/segment.ts"
                else:
                    subpath = "/proxy/media"
                return f"http://127.0.0.1:{proxy_port}{subpath}?url={urllib.parse.quote(full_u)}&ref={urllib.parse.quote(referer)}"

            rewritten = []
            for line in sanitized_text.splitlines():
                line_s = line.strip()
                if line_s.startswith(("#EXT-X-KEY:", "#EXT-X-MAP:", "#EXT-X-MEDIA:")):
                    def _uri_sub(match):
                        quote_char = match.group(1)
                        raw_uri = match.group(2)
                        full_uri = urllib.parse.urljoin(final_base, raw_uri)
                        return f'URI={quote_char}{_build_proxy_url(full_uri)}{quote_char}'
                    line = re.sub(r'URI=(["\'])([^"\']+)\1', _uri_sub, line)
                    rewritten.append(line)
                elif line_s and not line_s.startswith("#"):
                    full_chunk = urllib.parse.urljoin(final_base, line_s)
                    rewritten.append(_build_proxy_url(full_chunk))
                else:
                    rewritten.append(line)

            body_bytes = "\n".join(rewritten).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl; charset=utf-8")
            self.send_header("Content-Length", str(len(body_bytes)))
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body_bytes)
        else:
            raw_bytes = resp.content
            self.send_response(resp.status_code)
            self.send_header("Content-Type", resp.headers.get("content-type", "application/octet-stream"))
            self.send_header("Content-Length", str(len(raw_bytes)))
            if "content-range" in resp.headers:
                self.send_header("Content-Range", resp.headers["content-range"])
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(raw_bytes)


class _ReusableThreadingTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def ensure_proxy_running() -> int:
    """确保本地回环代理服务在后台运行，并返回分配的可用端口"""
    global _PROXY_SERVER, _PROXY_PORT
    with _LOCK:
        if _PROXY_SERVER is not None and _PROXY_PORT > 0:
            return _PROXY_PORT

        server = _ReusableThreadingTCPServer(("127.0.0.1", 0), StreamProxyHandler)
        _PROXY_SERVER = server
        _PROXY_PORT = server.server_address[1]

        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        return _PROXY_PORT


def get_proxy_stream_url(video_url: str, referer: str = "") -> str:
    """将任意流媒体链接（包括网页内嵌型流）转化为经过本地防盗链解密与规范化的极速播放 URL"""
    if not video_url.startswith("http://") and not video_url.startswith("https://"):
        return video_url

    real_stream_url = resolve_direct_m3u8_stream(video_url, referer=referer)

    port = ensure_proxy_running()
    encoded_url = urllib.parse.quote(real_stream_url)
    encoded_ref = urllib.parse.quote(referer) if referer else ""

    clean = real_stream_url.split("?")[0].lower()
    if clean.endswith(".m3u8"):
        subpath = "/proxy/stream.m3u8"
    elif clean.endswith(".mp4"):
        subpath = "/proxy/video.mp4"
    elif clean.endswith(".flv"):
        subpath = "/proxy/stream.flv"
    else:
        subpath = "/proxy/stream.m3u8"

    return f"http://127.0.0.1:{port}{subpath}?url={encoded_url}&ref={encoded_ref}"

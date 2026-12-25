"""
智能多层网络嗅探与反伪装引擎（高性能版 - 静态快速穿透 + 自适应浏览器沙箱）
"""

import os
import re
import json
import time
import base64
import threading
import concurrent.futures
import urllib.parse
from urllib.parse import urljoin, urlparse

from sniffer_magic import identify_resource
from video_extractor import VideoExtractor
from vip_parser import parse_vip_video_stream
from autonomous_agent import autonomous_agent
from monkey_runtime import monkey_runtime
from bright_unlocker import bright_unlocker
from http_client import get_shared_client, decode_html_bytes, make_soup


def _extract_balanced_json_object(text: str, open_brace_idx: int) -> str:
    """从指定 '{' 下标起按花括号配对（忽略字符串内花括号）提取完整嵌套 JSON 对象"""
    depth = 0
    in_string = False
    quote_char = ""
    escaped = False
    n = len(text)
    for idx in range(open_brace_idx, min(n, open_brace_idx + 16384)):
        ch = text[idx]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote_char:
                in_string = False
            continue
        if ch in ('"', "'"):
            in_string = True
            quote_char = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[open_brace_idx:idx + 1]
    return ""


def extract_cms_streams(html: str) -> list:
    """提取苹果CMS/海洋CMS/飞飞CMS/JSON-LD/内联播放器脚本中的隐藏视频流"""
    streams = []

    # 1. 苹果CMS (MacCMS) player_data / player_aaaa 结构（支持任意深度嵌套 JSON）
    for match in re.finditer(r'(?:player_data|player_aaaa)\s*=\s*\{', html):
        brace_idx = match.end() - 1
        raw_json = _extract_balanced_json_object(html, brace_idx)
        if not raw_json:
            continue
        try:
            data = json.loads(raw_json)
            url = data.get("url", "")
            encrypt = data.get("encrypt", 0)

            if encrypt == 1:
                url = urllib.parse.unquote(url)
            elif encrypt == 2:
                try:
                    url = base64.b64decode(url).decode("utf-8", "ignore")
                except Exception:
                    pass
            elif encrypt == 3:
                try:
                    url = urllib.parse.unquote(base64.b64decode(url).decode("latin-1", "ignore"))
                except Exception:
                    pass

            if url and ("http" in url or ".m3u8" in url or ".mp4" in url):
                streams.append(url)
        except Exception:
            pass

    # 2. 传统播放器脚本内联定义
    patterns = [
        r'[\'"](?:file|url|src|video|link|playUrl|videoUrl|contentUrl)[\'"]\s*:\s*[\'"](https?:[^\'"]+\.(?:m3u8|mp4|flv|f4v|webm|mkv)[^\'"]*)[\'"]',
        r'var\s+(?:video|url|v_url|now|vUrl|play_url|m3u8_url)\s*=\s*[\'"](https?:[^\'"]+\.(?:m3u8|mp4|flv|f4v|webm|mkv)[^\'"]*)[\'"]',
        r'source\s*:\s*[\'"](https?:[^\'"]+\.(?:m3u8|mp4|flv)[^\'"]*)[\'"]',
    ]
    for pat in patterns:
        for m in re.findall(pat, html, re.IGNORECASE):
            streams.append(m.replace(r"\/", "/"))

    # 3. 老旧 Flash / Embed / Object 媒体嵌入标签
    embed_patterns = [
        r'<embed[^>]+src=["\'](https?:[^\'"]+\.(?:swf|flv|mp4|wmv|avi|rmvb)[^\'"]*)["\']',
        r'<param[^>]+name=["\'](?:src|movie|filename|url)["\'][^>]+value=["\'](https?:[^\'"]+)["\']',
        r'<param[^>]+value=["\'](https?:[^\'"]+)["\'][^>]+name=["\'](?:src|movie|filename|url)["\']',
    ]
    for pat in embed_patterns:
        for m in re.findall(pat, html, re.IGNORECASE):
            streams.append(m.replace(r"\/", "/"))

    return list(dict.fromkeys(streams))


def _looks_like_spa_shell(html: str) -> bool:
    """判断页面是否为强依赖 JS 渲染的前端 SPA 壳页"""
    low = html[:12000].lower()
    spa_markers = ('id="app"', "id='app'", 'id="root"', "id='root'", "__next_data__", "__nuxt__", "enable javascript")
    return any(m in low for m in spa_markers)


class SnifferEngine:
    def __init__(self, log_cb=print):
        self.log_cb = log_cb
        self.video_extractor = VideoExtractor(log_cb=self.log_cb)
        self.headers = bright_unlocker.get_stealth_headers()
        self.client = get_shared_client()

    def probe_resource_info(self, url: str, referer: str):
        """精准检测资源类型与大小（复用连接池 + 二进制魔数识别）"""
        url_lower = url.lower().split("?")[0]
        if url.lower().startswith("magnet:"):
            return "magnet", "magnet", 0
        if url.lower().startswith(("ed2k://", "thunder://")):
            return "document", url.split(":")[0], 0

        pan_domains = ["pan.quark.cn", "pan.baidu.com", "123pan.com", "lanzou", "ctfile.com", "aliyundrive.com", "drive.uc.cn", "mypikpak.com"]
        if any(pd in url.lower() for pd in pan_domains):
            return "pan_drive", "pan", 0

        for ext in [".m3u8", ".mp4", ".flv", ".webm", ".avi", ".mkv", ".wmv", ".rmvb", ".mov"]:
            if url_lower.endswith(ext):
                return ("video_stream" if ext == ".m3u8" else "video"), ext.strip("."), 0
        for ext in [".mp3", ".wav", ".aac", ".flac", ".ogg", ".m4a", ".wma"]:
            if url_lower.endswith(ext):
                return "audio", ext.strip("."), 0
        for ext in [".exe", ".dmg", ".pkg", ".apk", ".msi", ".deb", ".rpm", ".iso", ".ipa", ".appimage"]:
            if url_lower.endswith(ext):
                return "software", ext.strip("."), 0
        for ext in [".pdf", ".docx", ".xlsx", ".pptx", ".doc", ".xls", ".zip", ".rar", ".7z", ".torrent"]:
            if url_lower.endswith(ext):
                return "document", ext.strip("."), 0
        for ext in [".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg", ".bmp", ".ico"]:
            if url_lower.endswith(ext):
                return "image", ext.strip("."), 0

        req_headers = {**self.headers, "Referer": referer}
        try:
            head_resp = self.client.head(url, headers=req_headers, timeout=5.0)
            content_type = head_resp.headers.get("content-type", "")
            raw_cl = head_resp.headers.get("content-length", "0")
            size = int(raw_cl) if isinstance(raw_cl, str) and raw_cl.strip().isdigit() else 0

            sample_bytes = None
            if not content_type or "octet-stream" in content_type or "text/plain" in content_type:
                range_headers = {**req_headers, "Range": "bytes=0-31"}
                with self.client.stream("GET", url, headers=range_headers, timeout=5.0) as r:
                    chunks = []
                    got = 0
                    for b in r.iter_bytes(32):
                        chunks.append(b)
                        got += len(b)
                        if got >= 32:
                            break
                    sample_bytes = b"".join(chunks)[:32]

            cat, ext = identify_resource(content_type, url, sample_bytes)
            return cat, ext, size
        except Exception:
            cat, ext = identify_resource("", url, None)
            return cat, ext, 0

    def analyze_static_and_dom(self, target_url: str):
        self.log_cb(f"=== 正在启动多维全息嗅探体系: {target_url} ===")
        results = []
        seen_urls = set()

        is_vip_site = any(d in target_url.lower() for d in ["v.qq.com", "iqiyi.com", "youku.com", "mgtv.com", "bilibili.com", "youtube.com"])
        is_specific_video_page = any(p in target_url.lower() for p in ["/cover/", "/x/cover/", "/play/", "/video/", "watch?v="])

        if is_vip_site and is_specific_video_page:
            self.log_cb("检测到影视大厂链接，启动专属流媒体穿透通道...")
            for vs in parse_vip_video_stream(target_url, log_cb=self.log_cb):
                if vs["url"] not in seen_urls:
                    seen_urls.add(vs["url"])
                    results.append(vs)

            for vr in self.video_extractor.extract_video_info(target_url):
                if vr["url"] not in seen_urls:
                    seen_urls.add(vr["url"])
                    results.append(vr)

        self.log_cb(f"正在拉取页面底层骨架与多媒体资源: {target_url}")
        resp = None
        html = ""
        soup = None
        try:
            resp = self.client.get(target_url, headers=self.headers, timeout=10.0)
            is_blocked, block_reason = bright_unlocker.detect_blocking_or_challenge(resp.status_code, resp.content)
            if is_blocked:
                self.log_cb(f"🌐 [Bright Data 智能感知] 目标触发反爬阻断 ({block_reason})，自动激活沙箱自愈...")
                return self.analyze_with_playwright(target_url)

            html = decode_html_bytes(resp.content, resp.headers)
            soup = make_soup(html)
        except Exception as e:
            p_obj = urlparse(target_url)
            host_parts = p_obj.netloc.split(".")
            if len(host_parts) == 2 and not p_obj.netloc.startswith("www."):
                alt_url = f"{p_obj.scheme}://www.{p_obj.netloc}{p_obj.path}"
                if p_obj.query:
                    alt_url += f"?{p_obj.query}"
                self.log_cb(f"⚡ [智能容灾自愈] 根域名连接异常 ({e})，自动切换至: {alt_url} 重试...")
                try:
                    resp = self.client.get(alt_url, headers=self.headers, timeout=10.0)
                    target_url = str(resp.url)
                    is_blocked, block_reason = bright_unlocker.detect_blocking_or_challenge(resp.status_code, resp.content)
                    if is_blocked:
                        self.log_cb(f"🌐 [Bright Data 智能感知] 目标触发反爬阻断 ({block_reason})，自动激活沙箱自愈...")
                        return self.analyze_with_playwright(target_url)
                    html = decode_html_bytes(resp.content, resp.headers)
                    soup = make_soup(html)
                except Exception as e2:
                    self.log_cb(f"[网络提示] 容灾子域获取异常: {e2}")
                    return results
            else:
                self.log_cb(f"[网络提示] 获取页面内容异常: {e}")
                return results

        target_url = str(resp.url) if resp is not None else target_url
        title = soup.title.string.strip() if soup.title and soup.title.string else "未知页面"
        self.log_cb(f"成功解析网页文档: 《{title}》")

        def add_candidate(raw_url, label=""):
            if not raw_url or raw_url.startswith(("javascript:", "data:")):
                return
            full_url = urljoin(target_url, raw_url.strip())
            if full_url in seen_urls:
                return
            seen_urls.add(full_url)

            cat, ext, size = self.probe_resource_info(full_url, target_url)
            if cat != "other":
                results.append({
                    "url": full_url,
                    "category": cat,
                    "ext": ext,
                    "size": size,
                    "label": label or os.path.basename(urlparse(full_url).path),
                    "referer": target_url,
                })

        # 3. 老牌 CMS 播放变量
        cms_streams = extract_cms_streams(html)
        if cms_streams:
            self.log_cb(f"成功穿透 CMS/播放器变量，捕获到 {len(cms_streams)} 条流媒体！")
            for cs in cms_streams:
                add_candidate(cs, f"《{title}》CMS内嵌流")

        # 3.5 结构化 OpenGraph / JSON-LD 媒体元数据嗅探
        for meta in soup.find_all("meta"):
            prop = (meta.get("property") or meta.get("name") or "").lower()
            content = (meta.get("content") or "").strip()
            if not content:
                continue
            if prop in ("og:video", "og:video:url", "og:video:secure_url"):
                add_candidate(content, f"《{title}》结构化视频元数据")
            elif prop in ("og:image", "twitter:image"):
                add_candidate(content, f"《{title}》封面海报")

        # 4. HTML5 video / audio / source 标签（含 data-src）
        for vid in soup.find_all(["video", "audio", "source"]):
            src = vid.get("src") or vid.get("data-src")
            if src:
                add_candidate(src, f"《{title}》原生播放源")

        # 5. 老旧 Flash / Embed / Object 标签
        for emb in soup.find_all(["embed", "object"]):
            src = emb.get("src") or emb.get("data")
            if src:
                add_candidate(src, f"《{title}》Embed传统媒体")

        # 6. 并发扫描 iframe 嵌套播放器与解析器接口
        iframe_urls = []
        for iframe in soup.find_all("iframe"):
            isrc = iframe.get("src") or iframe.get("data-src")
            if not isrc:
                continue
            clean_isrc = urljoin(target_url, isrc.strip())
            qs = urllib.parse.parse_qs(urlparse(clean_isrc).query)
            for qvals in qs.values():
                for qv in qvals:
                    if any(ext in qv.lower() for ext in [".m3u8", ".mp4", ".flv"]):
                        add_candidate(qv, f"《{title}》iframe解析流")
            if any(k in clean_isrc.lower() for k in ["play", "video", "jx", "jiexi", "player"]):
                iframe_urls.append(clean_isrc)

        if iframe_urls:
            def _probe_iframe(f_url):
                found_subs = []
                try:
                    fr = self.client.get(f_url, headers={**self.headers, "Referer": target_url}, timeout=5.0)
                    f_html = decode_html_bytes(fr.content, fr.headers)
                    for ss in extract_cms_streams(f_html):
                        found_subs.append((ss, f"《{title}》子播放器流"))
                    for sm in re.findall(r'https?:\\?/\\?/[^\s"\'<>]+\.(?:m3u8|mp4|flv)[^\s"\'<>]*', f_html, re.IGNORECASE):
                        found_subs.append((sm.replace(r"\/", "/"), f"《{title}》子页面流"))
                except Exception:
                    pass
                return found_subs

            with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(iframe_urls))) as ex:
                for sub_list in ex.map(_probe_iframe, iframe_urls[:4]):
                    for u_cand, lbl in sub_list:
                        add_candidate(u_cand, lbl)

        # 7. 全局正则内联流媒体
        stream_matches = re.findall(r'https?:\\?/\\?/[^\s"\'<>]+\.(?:m3u8|mp4|flv|f4v|webm|mkv|wmv|avi|rmvb)[^\s"\'<>]*', html, re.IGNORECASE)
        for m in stream_matches:
            add_candidate(m.replace(r"\/", "/"), f"《{title}》内嵌媒体流")

        # 8. P2P 磁力/电驴/迅雷/BT种子
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            hl = href.lower()
            if hl.startswith(("magnet:", "ed2k://", "thunder://")) or hl.endswith(".torrent"):
                link_title = a.get_text(strip=True) or os.path.basename(urlparse(href).path)
                add_candidate(href, f"P2P下载: {link_title}")

        # 9. 图片/海报
        for img in soup.find_all("img"):
            for attr in ["src", "data-src", "data-original", "data-lazy-src", "srcset", "v-lazy"]:
                val = img.get(attr)
                if val:
                    if "," in val:
                        for item in val.split(","):
                            p = item.strip().split(" ")[0]
                            add_candidate(p, img.get("alt", "图片海报"))
                    else:
                        add_candidate(val, img.get("alt", "图片海报"))

        # 10. 文档、安装包与网盘资源
        doc_or_app_exts = (
            ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".zip", ".rar", ".7z", ".txt", ".csv",
            ".exe", ".dmg", ".pkg", ".apk", ".msi", ".deb", ".rpm", ".iso", ".ipa", ".appimage"
        )
        pan_hosts = ("pan.quark.cn", "pan.baidu.com", "123pan.com", "lanzou", "ctfile.com", "aliyundrive.com", "drive.uc.cn")
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            path_lower = urlparse(href).path.lower()
            is_app_link = path_lower.endswith(doc_or_app_exts)
            is_pan_link = any(ph in href.lower() for ph in pan_hosts)
            is_down_link = any(k in href.lower() for k in ["download", "/down/", "release", "installer"])

            if is_app_link or is_pan_link or is_down_link:
                link_text = a.get_text(strip=True) or os.path.basename(path_lower)
                if is_pan_link and "教程" in link_text and not any(k in link_text for k in ["下载", "安装包", "原件"]):
                    continue
                add_candidate(href, link_text)

        # 10.5 启发式按钮/下载链路打分提取（已修补高危诱骗下载器一票否决）
        healed_elements = autonomous_agent.self_heal_and_extract(html, target_url)
        if healed_elements:
            self.log_cb(f"🤖 [启发式探测] 成功过滤诱骗广告按钮，萃取出 {len(healed_elements)} 个真实下载目标！")
            for he in healed_elements:
                add_candidate(he["url"], f"🎯 {he['label']} (置信度: {int(he['confidence_score'])})")

        # 11. 软件应用聚合门户深度穿透探针（严格要求软件路径前缀，杜绝普通 /12345.html 误探测 25 次）
        software_posts = []
        seen_post_urls = set()
        for a in soup.find_all("a", href=True):
            h = urljoin(target_url, a["href"].strip())
            t = a.get_text(strip=True)
            is_app_detail = bool(re.search(r'/(?:app|soft|down|software)/\d+\.html$', h, re.IGNORECASE))
            if is_app_detail and len(t) >= 2 and not any(bad in t for bad in ["教程", "常见故障", "留言", "登录", "注册", "排行榜"]):
                if h not in seen_post_urls:
                    seen_post_urls.add(h)
                    software_posts.append((h, t))

        if software_posts:
            self.log_cb(f"🚀 [软件暗河穿透] 检测到应用聚合门户特征，发现 {len(software_posts)} 款软件，启动并发解析...")

            def probe_single_software(post_item):
                post_url, app_name = post_item
                found_res = []
                try:
                    sub_r = self.client.get(post_url, headers={**self.headers, "Referer": target_url}, timeout=5.0)
                    sub_html = decode_html_bytes(sub_r.content, sub_r.headers)
                    sub_soup = make_soup(sub_html)

                    btns = re.findall(r'<button[^>]*data-action=[\'"]get_app_down_btn[\'"][^>]*>', sub_html)
                    if btns:
                        m_post = re.search(r'data-post_id=[\'"](\d+)[\'"]', btns[0])
                        m_id = re.search(r'data-id=[\'"](\d+)[\'"]', btns[0])
                        if m_post and m_id:
                            ajax_url = urljoin(post_url, "/wp-admin/admin-ajax.php")
                            ajax_r = self.client.post(
                                ajax_url,
                                data={"action": "get_app_down_btn", "post_id": m_post.group(1), "id": m_id.group(1)},
                                headers={**self.headers, "Referer": post_url},
                                timeout=5.0,
                            )
                            ajax_soup = make_soup(ajax_r.text)
                            for da in ajax_soup.find_all("a", href=True):
                                d_url = da["href"].strip()
                                if any(ph in d_url for ph in ["pan.quark.cn", "pan.baidu.com", "123pan.com", "ctfile.com", "lanzou"]):
                                    pwd = da.get("data-clipboard-text", "")
                                    found_res.append({
                                        "url": d_url,
                                        "category": "pan_drive",
                                        "ext": "dmg",
                                        "size": 0,
                                        "pwd": pwd,
                                        "label": f"💻 《{app_name}》 (官方纯净安装包/转存)",
                                        "source_engine": "MacWk直穿",
                                        "referer": post_url,
                                    })

                    for sub_a in sub_soup.find_all("a", href=True):
                        sh = sub_a["href"].strip()
                        if any(ph in sh for ph in ["pan.quark.cn", "pan.baidu.com", "123pan.com", "ctfile.com", "lanzou"]):
                            found_res.append({
                                "url": sh,
                                "category": "pan_drive",
                                "ext": "dmg",
                                "size": 0,
                                "pwd": "",
                                "label": f"💻 《{app_name}》 (全套资源附件)",
                                "source_engine": "内页直取",
                                "referer": post_url,
                            })
                        elif sh.lower().split("?")[0].endswith((".dmg", ".pkg", ".zip", ".exe")):
                            found_res.append({
                                "url": sh,
                                "category": "software",
                                "ext": sh.lower().split(".")[-1].split("?")[0],
                                "size": 0,
                                "label": f"💻 《{app_name}》 (直链下载)",
                                "source_engine": "原件直通",
                                "referer": post_url,
                            })
                except Exception:
                    pass
                return found_res

            deep_app_results = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                sub_futs = [ex.submit(probe_single_software, sp) for sp in software_posts[:25]]
                for sf in concurrent.futures.as_completed(sub_futs):
                    for r_item in sf.result():
                        if r_item["url"] not in seen_urls:
                            seen_urls.add(r_item["url"])
                            deep_app_results.append(r_item)

            results = deep_app_results + results
            self.log_cb(f"✓ [软件暗河穿透完成] 成功解密 {len(deep_app_results)} 条真实下载与转存直链！")

        # 11.5 综合门户与分流跳转池并发穿透探针
        gateway_links = []
        seen_gw = set()
        for a in soup.find_all("a", href=True):
            h_raw = a["href"].strip()
            if not h_raw or h_raw.startswith(("#", "javascript:")):
                continue
            h_full = urljoin(target_url, h_raw)
            link_txt = a.get_text(strip=True) or "门户业务通道"
            if h_full != target_url and not h_full.lower().split("?")[0].endswith((".css", ".js", ".ico", ".png", ".jpg", ".jpeg", ".gif")):
                if not any(ign in h_full for ign in ["miit.gov.cn", "beian", "baidu.com", "google.com"]):
                    if h_full not in seen_gw:
                        seen_gw.add(h_full)
                        gateway_links.append((h_full, link_txt))

        if gateway_links and not any(r.get("category") in ["software", "pan_drive", "video_stream", "video"] for r in results):
            self.log_cb(f"🌐 [门户跳转池穿透] 检测到分流网关特征，并发探测前 {min(5, len(gateway_links))} 个外链通道...")

            def _probe_gw(gw_item):
                gw_url, gw_label = gw_item
                out = []
                try:
                    gw_r = self.client.get(gw_url, headers={**self.headers, "Referer": target_url}, timeout=4.0)
                    if gw_r.status_code == 200:
                        gw_html = decode_html_bytes(gw_r.content, gw_r.headers)
                        pool_urls = re.findall(r'[\'\"`](https?://[^\'\"`\s]+)[\'\"`]', gw_html)
                        valid_pool = [
                            u for u in pool_urls
                            if any(u.endswith(ext) or ext in u for ext in [".top/", ".cn/", ".vip/", ".com/", ".html"])
                            and not any(bad in u.lower() for bad in ["qpic", ".png", ".jpg", ".gif", ".css", ".js", "beian", "gov.cn"])
                        ]
                        out.append({
                            "url": gw_url,
                            "category": "software",
                            "ext": "web",
                            "size": 0,
                            "label": f"🌐 《{title}》 核心业务直达通道 ({gw_label})",
                            "source_engine": "门户穿透",
                            "referer": target_url,
                        })
                        for node_url in list(dict.fromkeys(valid_pool))[:6]:
                            out.append({
                                "url": node_url,
                                "category": "software",
                                "ext": "web",
                                "size": 0,
                                "label": f"⚡ 《{title}》 业务直连节点",
                                "source_engine": "跳转池解密",
                                "referer": gw_url,
                            })
                except Exception:
                    pass
                return out

            portal_results = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
                for p_list in ex.map(_probe_gw, gateway_links[:5]):
                    for item in p_list:
                        if item["url"] not in seen_urls:
                            seen_urls.add(item["url"])
                            portal_results.append(item)

            if portal_results:
                results = portal_results + results
                self.log_cb(f"✓ [门户跳转池穿透完成] 成功解密 {len(portal_results)} 个直链与集群节点！")

        # 12. 仅在静态未获得有效媒体/软件，或确认是未出流 SPA 壳页时才升级 Playwright，杜绝冗余冷启动
        has_video = any(r.get("category") in ["video", "video_stream"] for r in results)
        has_app = any(r.get("category") in ["software", "pan_drive"] for r in results)
        if (not has_video and not has_app) or (_looks_like_spa_shell(html) and not has_video):
            self.log_cb("静态骨架未直接抓取到有效媒体/应用，无缝升级至 Chrome CDP 深度沙箱网络拦截...")
            browser_results = self.analyze_with_playwright(target_url)
            for br in browser_results:
                if br["url"] not in seen_urls:
                    seen_urls.add(br["url"])
                    results.append(br)

        self.log_cb(f"扫描完毕！综合引擎共捕获到 {len(results)} 个潜在资源。")
        return results

    def sniff_live_room_visible(self, room_url: str, stream_found_cb, timeout_sec: int = 60, cancel_event: threading.Event = None):
        """
        直播间后台 CDP 自动嗅探器：
        1. 支持 cancel_event 取消即时销毁浏览器
        2. 修复 JSON 接口响应拦截死代码，支持 API 下发流地址提取
        3. finally 保证 Chromium 进程绝不泄漏
        """
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            stream_found_cb(None, "未安装 playwright")
            return

        found = [None]

        def _is_media(url: str) -> bool:
            u_clean = url.split("#")[0]
            u_low = u_clean.lower()
            if any(dummy in u_low for dummy in ["ping.m3u8", "empty", "blank", "pixel", "track.mp4", "ad.mp4", "/api/", "counters", "extensions"]):
                return False
            u = u_low.split("?")[0]
            if any(u.endswith(e) for e in [".m3u8", ".mp4", ".flv", ".f4v", ".webm"]):
                return True
            if any(k in u_low for k in ["/hls/", "master.m3u8", "playlist.m3u8", "auto.m3u8", "b-hls"]) and "http" in u_low:
                if u.endswith((".js", ".css", ".png", ".jpg", ".gif", ".woff", ".ico", ".svg", ".json", ".html")):
                    return False
                return True
            return False

        def _is_cancelled() -> bool:
            return cancel_event is not None and cancel_event.is_set()

        def _browser_worker():
            try:
                with sync_playwright() as p:
                    if _is_cancelled():
                        return
                    self.log_cb("🌐 [无感静默模式] 正在启动后台沙箱自动解析直播流...")
                    browser = p.chromium.launch(
                        headless=True,
                        args=[
                            "--no-sandbox",
                            "--disable-blink-features=AutomationControlled",
                            "--disable-infobars",
                            "--window-size=1280,720",
                        ],
                    )
                    try:
                        context = browser.new_context(
                            user_agent=self.headers["User-Agent"],
                            viewport={"width": 1280, "height": 720},
                            locale="zh-CN",
                            ignore_https_errors=True,
                        )
                        context.add_init_script(monkey_runtime.get_core_hook_script())
                        page = context.new_page()

                        def on_request(req):
                            if found[0] or _is_cancelled():
                                return
                            if _is_media(req.url):
                                self.log_cb(f"🎯 [CDP捕获] 捕获到流媒体：{req.url[:80]}")
                                found[0] = (req.url, room_url)

                        def on_response(resp):
                            if found[0] or _is_cancelled():
                                return
                            u = resp.url
                            ct = resp.headers.get("content-type", "").lower()

                            # 优先从 JSON API 响应体中提取流地址（修复此前被 _is_media 提前拦截导致的死代码）
                            if "json" in ct:
                                try:
                                    text = resp.text()
                                    if any(e in text for e in [".m3u8", "streamUrl", "hlsUrl", "playUrl"]):
                                        hits = re.findall(r'https?:\\?/\\?/[^\s"\'<>]+\.(?:m3u8|mp4|flv)[^\s"\'<>]*', text)
                                        for h in hits:
                                            clean_h = h.replace(r"\/", "/")
                                            if _is_media(clean_h) and not found[0]:
                                                self.log_cb(f"🎯 [JSON接口捕获] 提取到流媒体：{clean_h[:80]}")
                                                found[0] = (clean_h, room_url)
                                                return
                                except Exception:
                                    pass

                            if not _is_media(u):
                                return
                            if "mpegurl" in ct or "video/" in ct:
                                self.log_cb(f"🎯 [响应头识别] 捕获到流媒体：{u[:80]}")
                                found[0] = (u, room_url)

                        page.on("request", on_request)
                        page.on("response", on_response)

                        self.log_cb(f"📺 正在打开直播间：{room_url}")
                        try:
                            page.goto(room_url, wait_until="domcontentloaded", timeout=15000)
                        except Exception:
                            pass

                        if _is_cancelled():
                            return

                        # 自动击穿年龄门禁
                        for sel in [".btn-visitors-agreement-accept", ".age-gate-accept", 'button[class*="accept"]', 'button[class*="agree"]', ".modal button", '[data-role="agree"]']:
                            if found[0] or _is_cancelled():
                                break
                            try:
                                if page.is_visible(sel, timeout=800):
                                    page.click(sel)
                                    page.wait_for_timeout(1200)
                                    break
                            except Exception:
                                pass

                        # 自动触发播放按钮
                        play_selectors = [
                            "video", ".play", ".vjs-big-play-button", ".dplayer-play-icon",
                            'button[aria-label="Play"]', 'button[class*="play"]',
                            ".xgplayer-play", ".art-state-play", '[class*="play-btn"]',
                            '[class*="player"] button', ".btn-play", "button.start",
                        ]
                        for sel in play_selectors:
                            if found[0] or _is_cancelled():
                                break
                            try:
                                if page.is_visible(sel, timeout=400):
                                    page.click(sel, timeout=800)
                                    page.wait_for_timeout(800)
                            except Exception:
                                pass

                        deadline = time.time() + timeout_sec
                        while not found[0] and not _is_cancelled() and time.time() < deadline:
                            time.sleep(0.4)
                            try:
                                cache = page.evaluate("() => window.__MONKEY_STREAM_CACHE__ || []")
                                for item in (cache or []):
                                    url = item.get("url", "")
                                    if url.startswith("http") and _is_media(url) and not found[0]:
                                        found[0] = (url, room_url)
                                        break
                            except Exception:
                                pass
                    finally:
                        try:
                            browser.close()
                        except Exception:
                            pass

                    if _is_cancelled():
                        return
                    if found[0]:
                        stream_found_cb(found[0][0], found[0][1])
                    else:
                        stream_found_cb(None, "超时未捕获到流媒体，该主播可能不在线或需要付费")
            except Exception as e:
                if not _is_cancelled():
                    stream_found_cb(None, str(e))

        t = threading.Thread(target=_browser_worker, daemon=True)
        t.start()

    def analyze_with_playwright(self, target_url: str):
        """现代动态网站/SPA/MSE 深度嗅探：自适应等待 + 资源分流 + finally 释放浏览器"""
        self.log_cb(f"=== 启动 CDP 底层网络抓包引擎: {target_url} ===")
        results = []
        seen_urls = set()

        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.log_cb("[警告] 未检测到 playwright 运行库，跳过底层 CDP 抓包。")
            return results

        try:
            with sync_playwright() as p:
                self.log_cb("正在调遣 Chromium 无头渲染沙箱...")
                browser = p.chromium.launch(
                    headless=True,
                    args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
                )
                try:
                    context = browser.new_context(
                        user_agent=self.headers["User-Agent"],
                        viewport={"width": 1280, "height": 720},
                        locale="zh-CN",
                        ignore_https_errors=True,
                    )
                    context.add_init_script(monkey_runtime.get_core_hook_script())
                    self.log_cb("🐒 [篡改猴运行时就绪] 已注入内核级原型链 Hook (fetch/XHR/Media 拦截 + 反反调试脱壳)")

                    page = context.new_page()
                    bright_unlocker.setup_resource_blocker(page)
                    self.log_cb("🌐 [Bright Data 解锁加速就绪] 已装配资源智能分流路由")

                    def record_media(url, label="CDP拦截媒体流", default_cat=None, default_ext=None, is_direct_request=False):
                        clean = url.split("#")[0]
                        if not clean:
                            return
                        if any(dummy in clean.lower() for dummy in ["empty", "blank", "pixel", "track.mp4", "ad.mp4"]):
                            return
                        _cl = clean.lower().split("?")[0]
                        if _cl.endswith(".ts") or _cl.endswith(".m4s") or "init.mp4" in _cl or ".ts?" in clean.lower():
                            return

                        ext = default_ext or ("m3u8" if ".m3u8" in clean.lower() else ("mp4" if ".mp4" in clean.lower() else "flv"))
                        cat = default_cat or ("video_stream" if ext == "m3u8" else "video")

                        base_path = clean.split("?")[0]
                        for item in results:
                            if item.get("category") == cat and item["url"].split("?")[0] == base_path:
                                if any(k in label for k in ["免费公开展播", "付费互动", "门票", "直播间"]):
                                    item["label"] = label
                                elif len(clean) > len(item["url"]) or is_direct_request:
                                    item["url"] = clean
                                    if not any(k in item.get("label", "") for k in ["免费公开展播", "付费互动", "门票", "直播间"]):
                                        item["label"] = label
                                    item["referer"] = target_url
                                return

                        if clean in seen_urls:
                            if any(k in label for k in ["免费公开展播", "付费互动", "门票", "直播间"]):
                                for item in results:
                                    if item["url"] == clean or item["url"].split("?")[0] == base_path:
                                        item["label"] = label
                            return

                        seen_urls.add(clean)
                        self.log_cb(f"🎯 [CDP底层捕获] 成功截获高清资源: {clean[:80]}...")
                        results.append({
                            "url": clean,
                            "category": cat,
                            "ext": ext,
                            "size": 0,
                            "label": label,
                            "referer": target_url,
                        })

                    def on_request(req):
                        u_low = req.url.lower()
                        if any(k in u_low for k in [".m3u8", ".mp4", ".flv", ".f4v", ".webm", ".mkv", ".wmv"]):
                            record_media(req.url, "网络底层拦截流", is_direct_request=True)

                    def on_response(resp):
                        u = resp.url
                        ct = resp.headers.get("content-type", "").lower()
                        if "mpegurl" in ct or "application/vnd.apple.mpegurl" in ct or "application/x-mpegurl" in ct:
                            record_media(u, "M3U8流媒体响应", default_cat="video_stream", default_ext="m3u8", is_direct_request=True)
                        elif "video/" in ct:
                            record_media(u, "视频媒体响应", default_cat="video", default_ext="mp4", is_direct_request=True)
                        elif "application/json" in ct or "text/json" in ct:
                            try:
                                if "live" in u.lower() or "stream" in u.lower():
                                    try:
                                        j_obj = json.loads(resp.text())
                                        live_list = []
                                        if isinstance(j_obj, dict):
                                            d_field = j_obj.get("data")
                                            if isinstance(d_field, dict):
                                                live_list = d_field.get("info") or d_field.get("list") or []
                                            elif isinstance(d_field, list):
                                                live_list = d_field
                                            elif "info" in j_obj and isinstance(j_obj["info"], list):
                                                live_list = j_obj["info"]

                                        for room in live_list:
                                            if not isinstance(room, dict):
                                                continue
                                            r_stream = room.get("streamUrl") or room.get("hlsUrl") or room.get("m3u8")
                                            r_title = room.get("title") or room.get("roomName") or ""
                                            r_user = room.get("userName") or room.get("nickname") or room.get("anchor") or "主播"
                                            r_click = room.get("clickUrl") or room.get("liveURL") or ""
                                            paid_words = ["控制", "门票", "菜单", "收费", "四千", "下班", "私密", "打赏", "vip", "币", "送"]
                                            is_paid = any(w in f"{r_title} {r_user}".lower() for w in paid_words)

                                            if r_stream and r_stream.startswith(("http://", "https://")):
                                                clean_title = r_title if (r_title and r_title != "None") else f"{r_user}的直播间"
                                                live_tag = f"{'🟡 [付费互动/门票流]' if is_paid else '🟢 [免费公开展播]'} 《{r_user}》: {clean_title}"
                                                record_media(r_stream, live_tag, default_cat="video_stream", default_ext="m3u8", is_direct_request=True)
                                            elif r_click and is_paid and r_click not in seen_urls:
                                                clean_title = r_title if (r_title and r_title != "None") else f"{r_user}的专属房间"
                                                seen_urls.add(r_click)
                                                results.append({
                                                    "url": r_click,
                                                    "category": "live_room",
                                                    "ext": "web",
                                                    "size": 0,
                                                    "label": f"🔒 [门票/收费直播间] 《{r_user}》: {clean_title}",
                                                    "source_engine": "收费直播识别",
                                                    "referer": target_url,
                                                })
                                    except Exception:
                                        pass

                                text = resp.text()
                                if ".m3u8" in text.lower() or ".mp4" in text.lower():
                                    for f_url in re.findall(r'https?:\\?/\\?/[^\s"\'<>]+\.(?:m3u8|mp4)[^\s"\'<>]*', text):
                                        record_media(f_url.replace(r"\/", "/"), "API动态返回媒体流", is_direct_request=False)
                            except Exception:
                                pass

                    page.on("request", on_request)
                    page.on("response", on_response)

                    self.log_cb("正在加载目标页面并模拟现代浏览器渲染环境...")
                    try:
                        page.goto(target_url, wait_until="domcontentloaded", timeout=12000)
                    except Exception:
                        try:
                            page.goto(target_url, wait_until="commit", timeout=8000)
                        except Exception:
                            pass

                    # 自适应等待：每 250ms 检查一次是否已捕获真实流媒体，最多等 2000ms，不盲等
                    for _ in range(8):
                        if any(r.get("ext") in ("m3u8", "mp4", "flv") for r in results):
                            break
                        page.wait_for_timeout(250)

                    # 自动击穿年龄门禁
                    try:
                        for sel in [".btn-visitors-agreement-accept", ".age-gate-accept", 'button[class*="accept"]']:
                            if page.is_visible(sel, timeout=600):
                                page.click(sel)
                                page.wait_for_timeout(1500)
                                break
                    except Exception:
                        pass

                    # 平滑滚动触发懒加载 + 自动点击播放破冰
                    try:
                        self.log_cb("🐙 [八爪鱼智能驱动] 正在执行智能平滑滚动与动态懒加载穿透...")
                        page.evaluate("""async () => {
                            await new Promise((resolve) => {
                                let totalHeight = 0;
                                const distance = 500;
                                const timer = setInterval(() => {
                                    const scrollHeight = document.body ? document.body.scrollHeight : 0;
                                    window.scrollBy(0, distance);
                                    totalHeight += distance;
                                    if (totalHeight >= scrollHeight || totalHeight >= 4000) {
                                        clearInterval(timer);
                                        window.scrollTo(0, 0);
                                        resolve();
                                    }
                                }, 80);
                            });

                            const playSelectors = [
                                '.play', '.dplayer-play-icon', '.vjs-big-play-button',
                                '.art-state-play', '.xgplayer-play', 'button[aria-label="Play"]',
                                'button.play', '.prism-play-btn', 'video',
                                '.btn-play', '.player_play', '.mac_player', '.fed-play-btn'
                            ];
                            for (const sel of playSelectors) {
                                const el = document.querySelector(sel);
                                if (el) { try { el.click(); } catch(e) {} }
                            }
                            document.querySelectorAll('video').forEach(v => { try { v.play(); } catch(e) {} });

                            const moreEls = Array.from(document.querySelectorAll('a, button, span')).filter(
                                e => /下一[页集章]|加载更多|查看更多|Load More/i.test(e.innerText || '')
                            );
                            if (moreEls.length > 0 && moreEls[0]) {
                                moreEls[0].dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));
                            }
                        }""")
                        if not any(r.get("ext") in ("m3u8", "mp4", "flv") for r in results):
                            page.wait_for_timeout(800)
                    except Exception:
                        pass

                    monkey_captured = monkey_runtime.extract_captured_streams_from_page(page)
                    if monkey_captured:
                        self.log_cb(f"🐒🐱 [内核级探针收割] 成功从网页内核捕获 {len(monkey_captured)} 条流媒体！")
                        for mc in monkey_captured:
                            m_src = mc.get("source", "Hook")
                            prefix = "🐱 MSE切片流" if "MediaSource" in m_src else "🐒 原型链劫持流"
                            record_media(mc["url"], f"{prefix} ({m_src})", default_cat="video_stream", default_ext="m3u8", is_direct_request=True)

                    try:
                        page_title = page.title()
                        if page_title:
                            short_title = page_title.split("-")[0].split("_")[0].strip() or page_title
                            for item in results:
                                curr_lbl = item.get("label", "")
                                if any(k in curr_lbl for k in ["免费公开展播", "付费互动", "门票", "直播间"]):
                                    continue
                                if item["category"] == "video_stream":
                                    item["label"] = f"《{short_title}》高清流媒体"
                                elif item["category"] == "video":
                                    item["label"] = f"《{short_title}》正片视频"
                    except Exception:
                        pass

                    # 动态影视卡片与直播间入口聚合
                    try:
                        video_cards = page.evaluate("""() => {
                            const links = Array.from(document.querySelectorAll('a'));
                            const cards = [];
                            for (const a of links) {
                                const href = a.href || '';
                                const text = (a.innerText || '').trim();
                                if ((href.includes('/play/') || href.includes('/detail/') || href.includes('/video/') || href.includes('/v/')) && text) {
                                    const cleanTitle = text.split('\\n')[0].trim();
                                    if (cleanTitle && cleanTitle.length >= 2 && !cleanTitle.endsWith('万') && !cleanTitle.endsWith('次')) {
                                        cards.push({ href: href, title: cleanTitle });
                                    }
                                }
                            }
                            return cards;
                        }""")
                        if video_cards:
                            card_added = 0
                            for vc in video_cards:
                                v_url = vc.get("href", "")
                                v_title = vc.get("title", "")
                                if v_url and v_url not in seen_urls:
                                    seen_urls.add(v_url)
                                    results.append({
                                        "url": v_url,
                                        "category": "video_stream",
                                        "ext": "web",
                                        "size": 0,
                                        "label": f"🎬 《{v_title}》 在线播放",
                                        "source_engine": "SPA动态影视聚合",
                                        "referer": target_url,
                                    })
                                    card_added += 1
                                    if card_added >= 60:
                                        break
                            if card_added > 0:
                                self.log_cb(f"🎬 [SPA动态聚合] 成功挂载 {card_added} 部影视点播直达入口！")

                        p_origin = f"{urlparse(target_url).scheme}://{urlparse(target_url).netloc}"
                        target_path = urlparse(target_url).path.strip("/")
                        _NAV_BLACKLIST = {
                            "about", "signup", "login", "register", "logout", "terms",
                            "privacy", "2257", "support", "report", "parental-control",
                            "dmca", "cookies-policy", "contact", "help", "faq",
                            "favorites", "discover", "watch-history", "settings",
                            "notifications", "messages", "studio", "affiliate",
                            "become-a-model", "streaming", "top", "tags", "strips",
                            "couples", "men", "trans", target_path.lower(),
                        }
                        cards_data = page.eval_on_selector_all("a[href]", '''els => els.map(e => {
                            const img = e.querySelector('img');
                            if (!img) return null;
                            let name = e.getAttribute('data-model-name') || e.getAttribute('data-username') || '';
                            if (!name && e.parentElement) {
                                const nameEl = e.parentElement.querySelector('.model-item__name, .model-name, .username, [class*="name"]');
                                if (nameEl) name = nameEl.innerText;
                            }
                            if (!name) {
                                try {
                                    const p = new URL(e.href).pathname.replace(/^\\//, '');
                                    if (!p.includes('/')) name = p;
                                } catch(err) {}
                            }
                            return [e.href, (name || '').trim()];
                        }).filter(Boolean)''')

                        m_added = 0
                        seen_models = set()
                        for h, display_name in cards_data:
                            if h.startswith(p_origin + "/"):
                                sub = h[len(p_origin) + 1:].split("?")[0].split("#")[0]
                                if sub and "/" not in sub and sub.lower() not in _NAV_BLACKLIST and not sub.isdigit() and len(sub) <= 32:
                                    if h not in seen_urls and sub not in seen_models:
                                        seen_urls.add(h)
                                        seen_models.add(sub)
                                        disp = display_name or sub
                                        results.append({
                                            "url": h,
                                            "category": "live_room",
                                            "ext": "web",
                                            "size": 0,
                                            "label": f"📡 [在线直播间] 《{disp}》 实时互动",
                                            "source_engine": "实时直播间导航",
                                            "referer": target_url,
                                        })
                                        m_added += 1
                                        if m_added >= 40:
                                            break
                        if m_added > 0:
                            self.log_cb(f"📡 [直播聚合发现] 成功挂载 {m_added} 个在线主播房间！")
                    except Exception:
                        pass

                    try:
                        imgs = page.eval_on_selector_all("img", "elements => elements.map(e => e.src)")
                        for img_url in imgs[:20]:
                            if img_url and img_url.startswith("http") and img_url not in seen_urls:
                                if any(ext in img_url.lower() for ext in [".jpg", ".png", ".webp", ".jpeg"]):
                                    seen_urls.add(img_url)
                                    results.append({
                                        "url": img_url,
                                        "category": "image",
                                        "ext": "jpg",
                                        "size": 0,
                                        "label": "页面动态海报",
                                    })
                    except Exception:
                        pass
                finally:
                    try:
                        browser.close()
                    except Exception:
                        pass
                self.log_cb(f"CDP 底层拦截完成，共捕获 {len(results)} 条底层资源。")
        except Exception as e:
            self.log_cb(f"[CDP抓包提示] 浏览器层解析完成: {e}")

        return results

    def analyze_auto(self, target_url: str):
        self.log_cb(f"【OmniFinder 引擎】正在自适应解析目标网址: {target_url}")
        return self.analyze_static_and_dom(target_url)

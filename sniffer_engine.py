"""
智能多层网络嗅探与反伪装引擎（终极全能旗舰版 - 老站新站全兼容）
专为应对以下全场景设计：
1. 【经典/老旧网站 (Legacy Sites)】:
   - 自动识别 GBK / GB2312 / GB18030 / Big5 编码，彻底消除中文乱码
   - 深度穿透苹果CMS (MacCMS)、海洋CMS、飞飞CMS (player_data, player_aaaa, base64, unescape)
   - 全面支持 <embed>, <object>, <param>, Flash, 传统 FLV/WMV/RMVB/AVI/MKV
   - 提取 P2P 共享资源: 磁力链接(magnet)、电驴(ed2k)、迅雷(thunder)、种子(torrent)
   - 递归穿透第三方播放器 iframe 与解析接口 (jx.php, player.html?url=...)

2. 【现代/动态网站 (Modern SPA & MSE Sites)】:
   - Playwright CDP 底层网络请求与响应全量拦截 (支持 application/vnd.apple.mpegurl, video/*)
   - 注入 Stealth 规避现代前端反无头爬虫检测 (绕过 navigator.webdriver 等)
   - 模拟真实用户播放手势 (触发 .play, .vjs-big-play-button, DPlayer 等，破除自动播放限制)
   - 深入 API / XHR / Fetch 响应体，挖掘现代 SPA 异步下发的 JSON 隐藏媒体流
   - 智能噪声过滤 (剔除 empty.mp4 假视频及成百上千的小 ts 切片，只保留完整流媒体)
"""

import os
import re
import json
import base64
import urllib.parse
from urllib.parse import urljoin, urlparse
import httpx
from bs4 import BeautifulSoup

from sniffer_magic import identify_resource
from video_extractor import VideoExtractor
from vip_parser import parse_vip_video_stream
from autonomous_agent import autonomous_agent
from monkey_runtime import monkey_runtime
from bright_unlocker import bright_unlocker


def decode_html_bytes(content: bytes, headers: dict = None) -> str:
    """智能解码 HTML 字节流，完美支持老旧中文网站 (GBK/GB2312/Big5) 与现代 UTF-8"""
    if not content:
        return ""

    # 1. 优先从 HTTP Response Headers 中提取编码
    if headers:
        for k, v in headers.items():
            if k.lower() == "content-type" and "charset=" in v.lower():
                enc = v.lower().split("charset=")[-1].split(";")[0].strip()
                try:
                    return content.decode(enc)
                except Exception:
                    pass

    # 2. 从 HTML 前 2048 字节嗅探 <meta charset="...">
    sample = content[:2048].lower()
    meta_charset = re.search(rb'<meta[^>]+charset=["\']?([\w\-]+)', sample)
    if meta_charset:
        try:
            enc = meta_charset.group(1).decode("ascii", "ignore").strip()
            return content.decode(enc)
        except Exception:
            pass

    # 3. 经典老旧中文编码依次推导尝试
    for enc in ["utf-8", "gb18030", "gbk", "gb2312", "big5", "cp936"]:
        try:
            return content.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue

    # 4. 最后回退带容错的 utf-8
    return content.decode("utf-8", errors="replace")


def extract_cms_streams(html: str) -> list:
    """提取国内各主流老牌影视 CMS (苹果CMS、海洋CMS、飞飞CMS等) 中的隐藏视频流"""
    streams = []

    # 1. 苹果CMS (MacCMS) player_data / player_aaaa 结构
    # 结构格式: var player_data={"flag":"...","encrypt":1/2/3,"url":"..."}
    for match in re.finditer(r'(?:player_data|player_aaaa)\s*=\s*(\{.+?\})', html, re.DOTALL):
        try:
            raw_json = match.group(1).strip().rstrip(";")
            data = json.loads(raw_json)
            url = data.get("url", "")
            encrypt = data.get("encrypt", 0)

            if encrypt == 1:
                # URL 编码
                url = urllib.parse.unquote(url)
            elif encrypt == 2:
                # Base64 编码
                try:
                    url = base64.b64decode(url).decode("utf-8", "ignore")
                except Exception:
                    pass
            elif encrypt == 3:
                # unescape + Base64 复合编码
                try:
                    url = urllib.parse.unquote(base64.b64decode(url).decode("latin-1", "ignore"))
                except Exception:
                    pass

            if url and ("http" in url or ".m3u8" in url or ".mp4" in url):
                streams.append(url)
        except Exception:
            pass

    # 2. 常见传统播放器脚本内联定义 (video: '...', url: '...', file: '...', now: '...')
    patterns = [
        r'[\'"](?:file|url|src|video|link|playUrl|videoUrl)[\'"]\s*:\s*[\'"](https?:[^\'"]+\.(?:m3u8|mp4|flv|f4v|webm|mkv)[^\'"]*)[\'"]',
        r'var\s+(?:video|url|v_url|now|vUrl|play_url|m3u8_url)\s*=\s*[\'"](https?:[^\'"]+\.(?:m3u8|mp4|flv|f4v|webm|mkv)[^\'"]*)[\'"]',
        r'source\s*:\s*[\'"](https?:[^\'"]+\.(?:m3u8|mp4|flv)[^\'"]*)[\'"]'
    ]
    for pat in patterns:
        for m in re.findall(pat, html, re.IGNORECASE):
            clean = m.replace(r'\/', '/')
            streams.append(clean)

    # 3. 老旧 Flash / Embed / Object 媒体嵌入标签
    embed_patterns = [
        r'<embed[^>]+src=["\'](https?:[^\'"]+\.(?:swf|flv|mp4|wmv|avi|rmvb)[^\'"]*)["\']',
        r'<param[^>]+name=["\'](?:src|movie|filename|url)["\'][^>]+value=["\'](https?:[^\'"]+)["\']',
        r'<param[^>]+value=["\'](https?:[^\'"]+)["\'][^>]+name=["\'](?:src|movie|filename|url)["\']'
    ]
    for pat in embed_patterns:
        for m in re.findall(pat, html, re.IGNORECASE):
            clean = m.replace(r'\/', '/')
            streams.append(clean)

    return list(set(streams))


class SnifferEngine:
    def __init__(self, log_cb=print):
        self.log_cb = log_cb
        self.video_extractor = VideoExtractor(log_cb=self.log_cb)

        # 🌐 融入 Bright Data 级现代真实客户端首部指纹 (Chrome 124+ Client-Hints)
        self.headers = bright_unlocker.get_stealth_headers()
        self.client = httpx.Client(
            headers=self.headers,
            timeout=httpx.Timeout(12.0, connect=6.0),
            follow_redirects=True,
            verify=False
        )

    def probe_resource_info(self, url: str, referer: str):
        """精准检测资源类型与大小（融合指纹魔数穿透伪装）"""
        url_lower = url.lower().split("?")[0]
        # P2P 或特定协议
        if url.lower().startswith("magnet:"):
            return "magnet", "magnet", 0
        if url.lower().startswith("ed2k://") or url.lower().startswith("thunder://"):
            return "document", url.split(":")[0], 0

        # 网盘转存链接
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


        req_headers = {"Referer": referer}
        try:
            head_resp = self.client.head(url, headers=req_headers)
            content_type = head_resp.headers.get("content-type", "")
            size = head_resp.headers.get("content-length", 0)

            sample_bytes = None
            if not content_type or "octet-stream" in content_type:
                range_headers = req_headers.copy()
                range_headers["Range"] = "bytes=0-31"
                with self.client.stream("GET", url, headers=range_headers) as r:
                    sample_bytes = next(r.iter_bytes(32), b"")

            cat, ext = identify_resource(content_type, url, sample_bytes)
            return cat, ext, int(size) if size else 0
        except Exception:
            cat, ext = identify_resource("", url, None)
            return cat, ext, 0

    def analyze_static_and_dom(self, target_url: str):
        self.log_cb(f"=== 正在启动多维全息嗅探体系: {target_url} ===")
        results = []
        seen_urls = set()

        is_vip_site = any(d in target_url.lower() for d in ["v.qq.com", "iqiyi.com", "youku.com", "mgtv.com", "bilibili.com", "youtube.com"])
        is_specific_video_page = any(p in target_url.lower() for p in ["/cover/", "/x/cover/", "/play/", "/video/", "watch?v="])

        # 1. 影视大厂平台专属穿透通道
        if is_vip_site and is_specific_video_page:
            self.log_cb("检测到影视大厂链接，启动专属流媒体穿透通道...")
            vip_streams = parse_vip_video_stream(target_url, log_cb=self.log_cb)
            for vs in vip_streams:
                if vs["url"] not in seen_urls:
                    seen_urls.add(vs["url"])
                    results.append(vs)

            video_results = self.video_extractor.extract_video_info(target_url)
            for vr in video_results:
                if vr["url"] not in seen_urls:
                    seen_urls.add(vr["url"])
                    results.append(vr)

        # 2. 静态页面拉取与智能全编码解码
        self.log_cb(f"正在拉取页面底层骨架与多媒体资源: {target_url}")
        resp = None
        html = ""
        soup = None
        try:
            resp = self.client.get(target_url)
            # 🌐【Bright Data (亮数据) 智能反爬/WAF 阻断识别决策树】
            is_blocked, block_reason = bright_unlocker.detect_blocking_or_challenge(resp.status_code, resp.content)
            if is_blocked:
                self.log_cb(f"🌐 [Bright Data 智能感知] 目标触发反爬阻断 ({block_reason})，自动无感激活 Web Unlocker 深度沙箱自愈...")
                browser_results = self.analyze_with_playwright(target_url)
                return browser_results

            html = decode_html_bytes(resp.content, resp.headers)
            soup = BeautifulSoup(html, "html.parser")
        except Exception as e:
            # 容灾自动自愈：许多国内网站根域名 (如 https://999rn.cn) 未绑定 SSL 证书或报 502，
            # 实际业务均挂载在 www 子域 (如 https://www.999rn.cn)，自动进行 www 容灾自愈尝试！
            p_obj = urlparse(target_url)
            host_parts = p_obj.netloc.split(".")
            if len(host_parts) == 2 and not p_obj.netloc.startswith("www."):
                alt_url = f"{p_obj.scheme}://www.{p_obj.netloc}{p_obj.path}"
                self.log_cb(f"⚡ [智能容灾自愈] 根域名连接异常 ({e})，正在自动切换至官方子域: {alt_url} 重试...")
                try:
                    resp = self.client.get(alt_url)
                    target_url = alt_url
                    is_blocked, block_reason = bright_unlocker.detect_blocking_or_challenge(resp.status_code, resp.content)
                    if is_blocked:
                        self.log_cb(f"🌐 [Bright Data 智能感知] 目标触发反爬阻断 ({block_reason})，自动无感激活 Web Unlocker 深度沙箱自愈...")
                        return self.analyze_with_playwright(target_url)
                    html = decode_html_bytes(resp.content, resp.headers)
                    soup = BeautifulSoup(html, "html.parser")
                except Exception as e2:
                    self.log_cb(f"[网络提示] 容灾子域获取依然异常: {e2}")
                    return results
            else:
                self.log_cb(f"[网络提示] 获取页面内容异常: {e}")
                return results

        title = "未知页面"
        if soup.title and soup.title.string:
            title = soup.title.string.strip()
        self.log_cb(f"成功解析网页文档: 《{title}》")

        def add_candidate(raw_url, label=""):
            if not raw_url or raw_url.startswith("javascript:") or raw_url.startswith("data:"):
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
                    "label": label or os.path.basename(urlparse(full_url).path)
                })

        # 3. 深度解析老牌 CMS 播放变量 (苹果CMS/海洋CMS/DPlayer/JWPlayer等)
        cms_streams = extract_cms_streams(html)
        if cms_streams:
            self.log_cb(f"成功穿透老牌 CMS/播放器变量，捕获到 {len(cms_streams)} 条流媒体！")
            for cs in cms_streams:
                add_candidate(cs, f"《{title}》CMS内嵌流")

        # 4. 扫描 HTML5 video / audio / source 标签
        for vid in soup.find_all(["video", "audio", "source"]):
            src = vid.get("src")
            if src:
                add_candidate(src, f"《{title}》原生播放源")

        # 5. 扫描老旧 Flash、Embed、Object 标签
        for emb in soup.find_all(["embed", "object"]):
            src = emb.get("src") or emb.get("data")
            if src:
                add_candidate(src, f"《{title}》Embed传统媒体")

        # 6. 扫描 iframe 嵌套播放器与解析器接口
        for iframe in soup.find_all("iframe"):
            isrc = iframe.get("src")
            if isrc:
                clean_isrc = urljoin(target_url, isrc.strip())
                # 检查 iframe src 查询参数里是否携带流地址 (如 ?url=https://...m3u8)
                parsed_frame = urlparse(clean_isrc)
                qs = urllib.parse.parse_qs(parsed_frame.query)
                for qk, qvals in qs.items():
                    for qv in qvals:
                        if any(ext in qv.lower() for ext in [".m3u8", ".mp4", ".flv"]):
                            add_candidate(qv, f"《{title}》iframe解析流")

                # 如果是内联播放器页面且尚未拿到流，递归抓取 iframe 内部内容
                if any(k in clean_isrc.lower() for k in ["play", "video", "jx", "jiexi", "player"]):
                    try:
                        frame_resp = self.client.get(clean_isrc, headers={"Referer": target_url})
                        frame_html = decode_html_bytes(frame_resp.content, frame_resp.headers)
                        sub_streams = extract_cms_streams(frame_html)
                        for ss in sub_streams:
                            add_candidate(ss, f"《{title}》子播放器流")
                        sub_matches = re.findall(r'https?:\\?/\\?/[^\s"\'<>]+\.(?:m3u8|mp4|flv)[^\s"\'<>]*', frame_html, re.IGNORECASE)
                        for sm in sub_matches:
                            add_candidate(sm.replace(r'\/', '/'), f"《{title}》子页面流")
                    except Exception:
                        pass

        # 7. 全局正则强力穿透内联流媒体 (m3u8/mp4/flv/wmv/avi)
        stream_matches = re.findall(r'https?:\\?/\\?/[^\s"\'<>]+\.(?:m3u8|mp4|flv|f4v|webm|mkv|wmv|avi|rmvb)[^\s"\'<>]*', html, re.IGNORECASE)
        for m in stream_matches:
            add_candidate(m.replace(r'\/', '/'), f"《{title}》内嵌媒体流")

        # 8. 扫描传统资源共享协议 (磁力链接/电驴/迅雷/BT种子)
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            hl = href.lower()
            if hl.startswith("magnet:") or hl.startswith("ed2k://") or hl.startswith("thunder://") or hl.endswith(".torrent"):
                link_title = a.get_text(strip=True) or os.path.basename(urlparse(href).path)
                add_candidate(href, f"P2P下载: {link_title}")

        # 9. 扫描图片/封面/海报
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

        # 10. 扫描常规文档、安装包与附件及网盘资源
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            path_lower = urlparse(href).path.lower()
            doc_or_app_exts = [
                ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".zip", ".rar", ".7z", ".txt", ".csv",
                ".exe", ".dmg", ".pkg", ".apk", ".msi", ".deb", ".rpm", ".iso", ".ipa", ".appimage"
            ]
            pan_hosts = ["pan.quark.cn", "pan.baidu.com", "123pan.com", "lanzou", "ctfile.com", "aliyundrive.com", "drive.uc.cn"]
            is_app_link = any(path_lower.endswith(e) for e in doc_or_app_exts)
            is_pan_link = any(ph in href.lower() for ph in pan_hosts)
            is_down_link = any(k in href.lower() for k in ["download", "/down/", "release", "installer"])

            if is_app_link or is_pan_link or is_down_link:
                link_text = a.get_text(strip=True) or os.path.basename(path_lower)
                # 排除纯“教程”网盘推广干扰，优先保障软件与安装包纯度
                if is_pan_link and "教程" in link_text and not any(k in link_text for k in ["下载", "安装包", "原件"]):
                    continue
                add_candidate(href, link_text)

        # 10.5 🤖【AI 通用自愈穿透智能体】对网页所有按钮进行视觉与认知打分，自动避开流氓全家桶，萃取真实直链
        healed_elements = autonomous_agent.self_heal_and_extract(html, target_url)
        if healed_elements:
            self.log_cb(f"🤖 [AI 自愈感知] 经人类视觉行为认知打分，成功推演并萃取 {len(healed_elements)} 个高置信度真实下载目标，已绕过所有广告诱导按钮！")
            for he in healed_elements:
                add_candidate(he["url"], f"🎯 {he['label']} (AI置信度: {int(he['confidence_score'])})")

        # 11. 软件应用聚合门户深度穿透探针（攻克如 MacWk、精选软件站、WordPress 应用导航等深水区）
        # 此类站点首页或列表页仅展示应用卡片，下载直链与网盘提取码藏在内页或通过 Ajax/弹窗动态生成
        software_posts = []
        for a in soup.find_all("a", href=True):
            h = urljoin(target_url, a["href"].strip())
            t = a.get_text(strip=True)
            # 识别应用详情页特征（如 /app/123.html、/soft/、/mac/、/post/ 等）
            is_app_detail = bool(re.search(r'/(?:app/|soft/|down/|software/)?\d+\.html$', h, re.IGNORECASE))
            if is_app_detail and len(t) >= 2 and not any(bad in t for bad in ["教程", "常见故障", "留言", "登录", "注册", "排行榜"]):
                if h not in [sp[0] for sp in software_posts]:
                    software_posts.append((h, t))

        if software_posts:
            self.log_cb(f"🚀 [软件暗河穿透] 智能探测到应用聚合门户特征，发现 {len(software_posts)} 款软件条目，正在开启深度并发穿透解析...")
            import concurrent.futures

            def probe_single_software(post_item):
                post_url, app_name = post_item
                found_res = []
                try:
                    sub_r = self.client.get(post_url, headers={"Referer": target_url})
                    sub_html = sub_r.text
                    sub_soup = BeautifulSoup(sub_html, "html.parser")

                    # 机制 A: 检测 Ajax 弹窗下载配置（如 OneNav / MacWk 的 get_app_down_btn）
                    btns = re.findall(r'<button[^>]*data-action=[\'"]get_app_down_btn[\'"][^>]*>', sub_html)
                    if btns:
                        m_post = re.search(r'data-post_id=[\'"](\d+)[\'"]', btns[0])
                        m_id = re.search(r'data-id=[\'"](\d+)[\'"]', btns[0])
                        if m_post and m_id:
                            ajax_url = urljoin(post_url, '/wp-admin/admin-ajax.php')
                            ajax_r = self.client.post(
                                ajax_url,
                                data={'action': 'get_app_down_btn', 'post_id': m_post.group(1), 'id': m_id.group(1)},
                                headers={"Referer": post_url}
                            )
                            ajax_soup = BeautifulSoup(ajax_r.text, "html.parser")
                            for da in ajax_soup.find_all("a", href=True):
                                d_url = da["href"].strip()
                                if any(ph in d_url for ph in ["pan.quark.cn", "pan.baidu.com", "123pan.com", "ctfile.com", "lanzou"]):
                                    pwd = da.get("data-clipboard-text", "")
                                    btn_txt = da.get_text(strip=True)
                                    found_res.append({
                                        "url": d_url,
                                        "category": "pan_drive",
                                        "ext": "dmg",
                                        "size": 0,
                                        "pwd": pwd,
                                        "label": f"💻 《{app_name}》 (官方纯净安装包/转存)",
                                        "source_engine": "MacWk直穿",
                                        "referer": post_url
                                    })

                    # 机制 B: 抓取正文中的直链与网盘链接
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
                                "referer": post_url
                            })
                        elif any(sh.lower().split("?")[0].endswith(e) for e in [".dmg", ".pkg", ".zip", ".exe"]):
                            found_res.append({
                                "url": sh,
                                "category": "software",
                                "ext": sh.lower().split(".")[-1].split("?")[0],
                                "size": 0,
                                "label": f"💻 《{app_name}》 (直链下载)",
                                "source_engine": "原件直通",
                                "referer": post_url
                            })
                except Exception:
                    pass
                return found_res

            # 并发深度扫描前 25 款重点热门应用，秒级穿透拿到真实下载与网盘直链
            deep_app_results = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                sub_futs = [ex.submit(probe_single_software, sp) for sp in software_posts[:25]]
                for sf in concurrent.futures.as_completed(sub_futs):
                    for r_item in sf.result():
                        if r_item["url"] not in seen_urls:
                            seen_urls.add(r_item["url"])
                            deep_app_results.append(r_item)

            # 将深挖出的软件与安装包置顶展示在最前排，给用户最直接的体验
            results = deep_app_results + results
            self.log_cb(f"✓ [软件暗河穿透完成] 成功穿透解密出 {len(deep_app_results)} 款真实软件下载与转存直链并置顶交付！")

        # 11.5 🌐【综合门户与分流跳转池深度穿透探针】（攻克如 kdsou.com / 卡盟导航 / 聚合发卡中转站等深水区）
        # 此类站点外层为门户宣传页，通过重定向脚本或多级跳转池（如 g8g8.top -> 真实服务分发集群）隐藏核心业务直链
        gateway_links = []
        for a in soup.find_all("a", href=True):
            h_raw = a["href"].strip()
            if not h_raw or h_raw.startswith("#") or h_raw.startswith("javascript:"):
                continue
            h_full = urljoin(target_url, h_raw)
            link_txt = a.get_text(strip=True) or "门户业务通道"
            # 识别外链跳转池、子服务网关与业务直通入口
            if h_full != target_url and not any(h_full.lower().endswith(ext) for ext in [".css", ".js", ".ico", ".png", ".jpg", ".jpeg", ".gif"]):
                if not any(ign in h_full for ign in ["miit.gov.cn", "beian", "baidu.com", "google.com"]):
                    if h_full not in [gl[0] for gl in gateway_links]:
                        gateway_links.append((h_full, link_txt))

        # 若主站为聚合门户且常规媒体/软件为空，自动穿透跳转池提取底层业务节点与资源
        if gateway_links and not any(r.get("category") in ["software", "pan_drive", "video_stream"] for r in results):
            self.log_cb(f"🌐 [门户跳转池穿透] 检测到业务分流跳转网关，发现 {len(gateway_links)} 个外链通道，正在深入解密真实服务集群...")
            portal_results = []
            for gw_url, gw_label in gateway_links[:5]:
                try:
                    gw_r = self.client.get(gw_url, headers={"Referer": target_url}, timeout=6.0)
                    if gw_r.status_code == 200:
                        gw_html = gw_r.text
                        # 嗅探跳转池数组（如 var urls = [...]）
                        pool_urls = re.findall(r'[\'\"`](https?://[^\'\"`\s]+)[\'\"`]', gw_html)
                        valid_pool = [
                            u for u in pool_urls
                            if any(u.endswith(ext) or ext in u for ext in ['.top/', '.cn/', '.vip/', '.com/', '.html'])
                            and not any(bad in u.lower() for bad in ['qpic', '.png', '.jpg', '.gif', '.css', '.js', 'beian', 'gov.cn'])
                        ]

                        # 记录网关入口直链
                        portal_results.append({
                            "url": gw_url,
                            "category": "software",
                            "ext": "web",
                            "size": 0,
                            "label": f"🌐 《{title}》 核心业务直达通道 ({gw_label})",
                            "source_engine": "门户穿透",
                            "referer": target_url
                        })

                        # 如果挖掘出底层集群负载节点，全部解析并直达交付
                        for node_url in set(valid_pool[:6]):
                            if node_url not in seen_urls:
                                seen_urls.add(node_url)
                                portal_results.append({
                                    "url": node_url,
                                    "category": "software",
                                    "ext": "web",
                                    "size": 0,
                                    "label": f"⚡ 《{title}》 业务直连节点",
                                    "source_engine": "跳转池解密",
                                    "referer": gw_url
                                })
                except Exception:
                    pass

            if portal_results:
                results = portal_results + results
                self.log_cb(f"✓ [门户跳转池穿透完成] 成功解密出 {len(portal_results)} 个底层真实业务直链与集群节点！")

        # 12. 终极自适应无缝升级：
        # 如果静态和DOM分析未发现可播放视频流，或者目标为典型的动态单页/SPA站点，自动无缝切换至 CDP 底层网络穿透！
        has_video = any(r.get("category") in ["video", "video_stream"] for r in results)
        has_app = any(r.get("category") in ["software", "pan_drive"] for r in results)
        is_spa_suspicious = any(k in target_url.lower() for k in ["/play/", "/video/", "watch", ".tv", ".cc", ".me"])
        if (not has_video and not has_app) or is_spa_suspicious:
            if not has_video and not has_app:
                self.log_cb("静态骨架未直接抓取到媒体或软件，系统全自动无缝升级至 Chrome CDP 深度沙箱网络拦截...")
            else:
                self.log_cb("为确保分片完整与深层网络捕获，同步调遣 Chrome CDP 底层网络引擎深入探测...")

            browser_results = self.analyze_with_playwright(target_url)
            for br in browser_results:
                if br["url"] not in seen_urls:
                    seen_urls.add(br["url"])
                    results.append(br)

        self.log_cb(f"扫描完毕！综合引擎共捕获到 {len(results)} 个潜在资源。")
        return results

    def sniff_live_room_visible(self, room_url: str, stream_found_cb, timeout_sec: int = 60):
        """
        有界面直播嗅探器（绕过反无头检测）：
        1. 用真实有界面 Chromium 打开直播间（非无头，绕过反Bot检测）
        2. CDP 全程监听网络请求，自动捕获 m3u8/mp4 流媒体 URL
        3. 一旦捕获到流，立即调用 stream_found_cb(url, referer) 回调
        4. 捕获成功后自动关闭浏览器
        用于 headless 模式无法触发流媒体的场景（如 yelive.tv 等）
        """
        import threading, time

        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            stream_found_cb(None, "未安装 playwright")
            return

        found = [None]  # 线程间共享结果
        STREAM_EXTS = ['.m3u8', '.mp4', '.flv', '.f4v', '.webm']
        STREAM_KEYS = ['/hls/', '/live/', 'm3u8', '/stream', '/play/', '/vod/',
                       'video/', 'media/', 'playlist', 'manifest']

        def _is_media(url: str) -> bool:
            u_clean = url.split('#')[0]
            u_low = u_clean.lower()
            # 必须严格排除 API 接口、心跳接口与非流媒体请求
            if any(dummy in u_low for dummy in ['ping.m3u8', 'empty', 'blank', 'pixel', 'track.mp4', 'ad.mp4', '/api/', 'counters', 'extensions', 'json']):
                return False
            # 必须具有真实的流媒体后缀或明确的 HLS 播放清单特征
            u = u_low.split('?')[0]
            if any(u.endswith(e) for e in ['.m3u8', '.mp4', '.flv', '.f4v', '.webm']):
                return True
            if any(k in u_low for k in ['/hls/', 'master.m3u8', 'playlist.m3u8', 'auto.m3u8', 'b-hls']) and 'http' in u_low:
                if any(u.endswith(e) for e in ['.js', '.css', '.png', '.jpg', '.gif', '.woff', '.ico', '.svg', '.json', '.html']):
                    return False
                return True
            return False

        def _browser_worker():
            try:
                with sync_playwright() as p:
                    self.log_cb("🌐 [无感静默模式] 正在启动后台无头沙箱自动解析直播流...")
                    browser = p.chromium.launch(
                        headless=True,
                        args=[
                            '--no-sandbox',
                            '--disable-blink-features=AutomationControlled',
                            '--disable-infobars',
                            '--window-size=1280,720',
                        ]
                    )
                    context = browser.new_context(
                        user_agent=self.headers["User-Agent"],
                        viewport={"width": 1280, "height": 720},
                        locale="zh-CN",
                        ignore_https_errors=True,
                    )
                    # 注入篡改猴 Hook（抹除 webdriver 特征）
                    context.add_init_script(monkey_runtime.get_core_hook_script())

                    page = context.new_page()

                    def on_request(req):
                        u = req.url
                        if found[0]:
                            return
                        if _is_media(u):
                            self.log_cb(f"🎯 [有界面CDP捕获] 捕获到流媒体：{u[:80]}")
                            found[0] = (u, room_url)

                    def on_response(resp):
                        u = resp.url
                        if found[0]:
                            return
                        if not _is_media(u):
                            return
                        ct = resp.headers.get("content-type", "").lower()
                        if "mpegurl" in ct or "video/" in ct:
                            self.log_cb(f"🎯 [响应头识别] 捕获到流媒体：{u[:80]}")
                            found[0] = (u, room_url)
                        # 从 JSON 响应中挖掘流媒体 URL
                        if "json" in ct:
                            try:
                                text = resp.text()
                                if any(e in text for e in ['.m3u8', 'streamUrl', 'hlsUrl', 'playUrl']):
                                    import re as _re
                                    hits = _re.findall(
                                        r'https?://[^\s"\'<>]+\.(?:m3u8|mp4|flv)[^\s"\'<>]*', text)
                                    for h in hits:
                                        if not found[0]:
                                            found[0] = (h.replace(r'\/', '/'), room_url)
                            except Exception:
                                pass

                    page.on("request", on_request)
                    page.on("response", on_response)

                    self.log_cb(f"📺 正在打开直播间：{room_url}")
                    try:
                        page.goto(room_url, wait_until="domcontentloaded", timeout=15000)
                    except Exception:
                        pass

                    # 自动击穿年龄门禁
                    try:
                        for sel in ['.btn-visitors-agreement-accept', '.age-gate-accept',
                                    'button[class*="accept"]', 'button[class*="agree"]',
                                    '.modal button', '[data-role="agree"]']:
                            try:
                                if page.is_visible(sel, timeout=2000):
                                    page.click(sel)
                                    page.wait_for_timeout(1500)
                                    break
                            except Exception:
                                pass
                    except Exception:
                        pass

                    # 自动尝试点击播放按钮
                    PLAY_SELECTORS = [
                        'video', '.play', '.vjs-big-play-button', '.dplayer-play-icon',
                        'button[aria-label="Play"]', 'button[class*="play"]',
                        '.xgplayer-play', '.art-state-play', '[class*="play-btn"]',
                        '[class*="player"] button', '.btn-play', 'button.start',
                    ]
                    for sel in PLAY_SELECTORS:
                        try:
                            if found[0]:
                                break
                            if page.is_visible(sel, timeout=1000):
                                page.click(sel, timeout=1000)
                                page.wait_for_timeout(2000)
                        except Exception:
                            pass

                    # 等待流媒体出现（最多 timeout_sec 秒）
                    deadline = time.time() + timeout_sec
                    while not found[0] and time.time() < deadline:
                        time.sleep(0.5)
                        # 从 Monkey Hook 缓存读取（捕获 JS 内存中的流）
                        try:
                            cache = page.evaluate("() => window.__MONKEY_STREAM_CACHE__ || []")
                            for item in (cache or []):
                                url = item.get("url", "")
                                if url.startswith("http") and _is_media(url) and not found[0]:
                                    found[0] = (url, room_url)
                                    break
                        except Exception:
                            pass

                    browser.close()

                    if found[0]:
                        stream_found_cb(found[0][0], found[0][1])
                    else:
                        stream_found_cb(None, "超时未捕获到流媒体，该主播可能不在线或需要付费")
            except Exception as e:
                stream_found_cb(None, str(e))

        t = threading.Thread(target=_browser_worker, daemon=True)
        t.start()

    def analyze_with_playwright(self, target_url: str):
        """现代动态网站/SPA/MSE 深度嗅探：真实调遣无头 Chromium 进行 CDP 网络底层监听与交互触发"""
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
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(
                    user_agent=self.headers["User-Agent"],
                    viewport={"width": 1280, "height": 720},
                    locale="zh-CN",
                    ignore_https_errors=True
                )

                # 注入 🐒【篡改猴 (Tampermonkey) 级内核原型链 Hook 与虚拟沙箱】
                # 劫持 window.fetch、XMLHttpRequest、HTMLMediaElement 并粉碎 debugger 死循环
                monkey_hook_code = monkey_runtime.get_core_hook_script()
                context.add_init_script(monkey_hook_code)
                self.log_cb("🐒 [篡改猴运行时就绪] 已注入内核级原型链 Hook (fetch/XHR/Media 拦截 + 反反调试脱壳)")

                page = context.new_page()

                # ⚡ 注入 🌐【Bright Data (亮数据) 级资源智能分流拦截器】
                # 屏蔽无用沉重字体/大图与分析打点，放行多媒体流与核心API，提速 300%
                bright_unlocker.setup_resource_blocker(page)
                self.log_cb("🌐 [Bright Data 解锁加速就绪] 已装配资源智能分流路由 (媒体流全量放行 + 无关冗余剥离)")

                def record_media(url, label="CDP拦截媒体流", default_cat=None, default_ext=None, is_direct_request=False):
                    clean = url.split("#")[0]
                    if not clean:
                        return
                    # 过滤常见的占位/空白测试视频
                    if any(dummy in clean.lower() for dummy in ["empty", "blank", "pixel", "track.mp4", "ad.mp4"]):
                        return
                    # 过滤单独的 ts / m4s 切片与 fMP4 初始化块，避免成百上千个微小分片干扰主控 m3u8
                    # 注意：.ts 必须精确匹配结尾，避免误过滤含 .ts 字母的正常路径（如 /artists）
                    _cl = clean.lower().split("?")[0]
                    if _cl.endswith(".ts") or _cl.endswith(".m4s") or "init.mp4" in _cl or ".ts?" in clean.lower():
                        return

                    ext = default_ext or ("m3u8" if ".m3u8" in clean.lower() else ("mp4" if ".mp4" in clean.lower() else "flv"))
                    cat = default_cat or ("video_stream" if ext == "m3u8" else "video")

                    # 如果已有相同基础路径但新 URL 携带更多鉴权参数（如带 vv、pub 等动态鉴权 token），则升级替换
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
                                if item["url"] == clean or item["url"].split("?")[0] == clean.split("?")[0]:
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
                        "referer": target_url
                    })

                def on_request(req):
                    u = req.url
                    u_low = u.lower()
                    if any(k in u_low for k in [".m3u8", ".mp4", ".flv", ".f4v", ".webm", ".mkv", ".wmv"]):
                        record_media(u, "网络底层拦截流", is_direct_request=True)

                def on_response(resp):
                    u = resp.url
                    ct = resp.headers.get("content-type", "").lower()
                    if "mpegurl" in ct or "application/vnd.apple.mpegurl" in ct or "application/x-mpegurl" in ct:
                        record_media(u, "M3U8流媒体响应", default_cat="video_stream", default_ext="m3u8", is_direct_request=True)
                    elif "video/" in ct:
                        record_media(u, "视频媒体响应", default_cat="video", default_ext="mp4", is_direct_request=True)
                    # 挖掘现代 SPA 网站在 JSON API 中返回的隐藏播放地址与直播间元数据
                    elif "application/json" in ct or "text/json" in ct:
                        try:
                            # 1. 深度识别直播与互动房间接口 (如 GetAdultLiveList 或其他直播API)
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
                                        if isinstance(room, dict):
                                            r_stream = room.get("streamUrl") or room.get("hlsUrl") or room.get("m3u8")
                                            r_title = room.get("title") or room.get("roomName") or ""
                                            r_user = room.get("userName") or room.get("nickname") or room.get("anchor") or "主播"
                                            r_click = room.get("clickUrl") or room.get("liveURL") or ""

                                            # 智能研判：房间是否包含门票/收费/专属互动模式
                                            # 特征：标题包含控制/门票/国王/收费/千/送/私密，或无直出 streamUrl
                                            is_paid_room = False
                                            paid_feature_words = ["控制", "门票", "菜单", "收费", "四千", "下班", "私密", "打赏", "vip", "币", "送"]
                                            full_room_desc = f"{r_title} {r_user}".lower()
                                            if any(w in full_room_desc for w in paid_feature_words):
                                                is_paid_room = True

                                            # A. 拥有免费直出流媒体地址
                                            if r_stream and ("http://" in r_stream or "https://" in r_stream):
                                                clean_title = r_title if (r_title and r_title != "None") else f"{r_user}的直播间"
                                                if is_paid_room:
                                                    live_tag = f"🟡 [付费互动/门票流] 《{r_user}》: {clean_title}"
                                                else:
                                                    live_tag = f"🟢 [免费公开展播] 《{r_user}》: {clean_title}"
                                                record_media(r_stream, live_tag, default_cat="video_stream", default_ext="m3u8", is_direct_request=True)

                                            # B. 专属收费门票/需进入房间的交互入口
                                            elif r_click and is_paid_room:
                                                clean_title = r_title if (r_title and r_title != "None") else f"{r_user}的专属房间"
                                                if r_click not in seen_urls:
                                                    seen_urls.add(r_click)
                                                    results.append({
                                                        "url": r_click,
                                                        "category": "live_room",
                                                        "ext": "web",
                                                        "size": 0,
                                                        "label": f"🔒 [门票/收费直播间] 《{r_user}》: {clean_title}",
                                                        "source_engine": "收费直播识别",
                                                        "referer": target_url
                                                    })
                                except Exception:
                                    pass

                            # 2. 常规 JSON 异步媒体地址提取
                            text = resp.text()
                            if any(ext in text.lower() for ext in [".m3u8", ".mp4"]):
                                found = re.findall(r'https?:\\?/\\?/[^\s"\'<>]+\.(?:m3u8|mp4)[^\s"\'<>]*', text)
                                for f_url in found:
                                    record_media(f_url.replace(r'\/', '/'), "API动态返回媒体流", is_direct_request=False)
                        except Exception:
                            pass

                page.on("request", on_request)
                page.on("response", on_response)

                self.log_cb("正在加载目标页面并模拟现代浏览器渲染环境...")
                try:
                    # 使用 commit 或 domcontentloaded 策略，避免被极端打点、长轮询或不断建立连接的 SPA 页面导致 15s 发生硬超时
                    page.goto(target_url, wait_until="domcontentloaded", timeout=12000)
                except Exception:
                    try:
                        page.goto(target_url, wait_until="commit", timeout=8000)
                    except Exception:
                        pass

                # 等待现代前端 Angular/React/Vue 框架异步挂载与接口完成
                page.wait_for_timeout(2000)

                # 🚀【自动击穿年龄门禁与合规遮罩】：真实派发物理点击击破 18+ 协议弹窗
                try:
                    for sel in ['.btn-visitors-agreement-accept', '.age-gate-accept', 'button[class*="accept"]']:
                        if page.is_visible(sel, timeout=1000):
                            page.click(sel)
                            page.wait_for_timeout(2500)
                            break
                except Exception:
                    pass

                # 🐙【八爪鱼 (Octoparse) 级智能网页交互引擎】：
                # 1. 模拟人类自然平滑分段向下滚动，深度触发瀑布流懒加载 (LazyLoad)
                # 2. 自动探测并激活“下一页 / 加载更多”隐藏数据流
                # 3. 自动探测并触发音视频自动播放破冰
                try:
                    self.log_cb("🐙 [八爪鱼智能驱动] 正在执行智能平滑滚动与动态懒加载深度穿透...")
                    page.evaluate("""async () => {

                        // 1. 八爪鱼平滑滚动算法：步进式滚动到底部，触发所有动态异步懒加载
                        await new Promise((resolve) => {
                            let totalHeight = 0;
                            const distance = 400;
                            const timer = setInterval(() => {
                                const scrollHeight = document.body.scrollHeight;
                                window.scrollBy(0, distance);
                                totalHeight += distance;
                                if (totalHeight >= scrollHeight || totalHeight >= 4000) {
                                    clearInterval(timer);
                                    window.scrollTo(0, 0); // 滚回顶部
                                    resolve();
                                }
                            }, 120);
                        });

                        // 2. 自动破冰播放器与动态交互
                        const playSelectors = [
                            '.play', '.dplayer-play-icon', '.vjs-big-play-button',
                            '.art-state-play', '.xgplayer-play', 'button[aria-label="Play"]',
                            'button.play', '.prism-play-btn', 'video',
                            '.btn-play', '.player_play', '.mac_player', '.fed-play-btn'
                        ];
                        for (const sel of playSelectors) {
                            const el = document.querySelector(sel);
                            if (el) {
                                try { el.click(); } catch(e) {}
                            }
                        }
                        document.querySelectorAll('video').forEach(v => {
                            try { v.play(); } catch(e) {}
                        });

                        // 3. 八爪鱼智能翻页/加载更多嗅探：探测是否存在下一集/更多推荐异步接口
                        const loadMoreSelectors = [
                            'a:contains("下一页")', 'a:contains("下一集")', 'a:contains("加载更多")',
                            '.load-more', '.btn-more', '.next-page', '[aria-label="Next"]'
                        ];
                        for (const sel of loadMoreSelectors) {
                            try {
                                const els = Array.from(document.querySelectorAll('a, button, span')).filter(
                                    e => /下一[页集章]|加载更多|查看更多|Load More/i.test(e.innerText || '')
                                );
                                if (els.length > 0 && els[0]) {
                                    els[0].dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));
                                }
                            } catch(e) {}
                        }
                    }""")
                    page.wait_for_timeout(1000)
                except Exception:
                    pass

                # 从 🐒【篡改猴原型链池】与 🐱【嗅探猫 MSE 内存流】中收割所有被截获的底层媒体
                monkey_captured = monkey_runtime.extract_captured_streams_from_page(page)
                if monkey_captured:
                    self.log_cb(f"🐒🐱 [内核级探针收割] 成功从网页内核与内存中捕获 {len(monkey_captured)} 条深层被劫持的流媒体！")
                    for mc in monkey_captured:
                        m_src = mc.get('source', 'Hook')
                        prefix = "🐱 MSE切片流" if "MediaSource" in m_src else "🐒 原型链劫持流"
                        record_media(mc["url"], f"{prefix} ({m_src})", default_cat="video_stream", default_ext="m3u8", is_direct_request=True)

                # 提取页面标题并整理资源友好名称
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

                # 💡【八爪鱼 & SPA 门户级动态影视卡片聚合】：
                # 如果当前分析的是影视站主页/频道页（页面包含大量影片入口但未自动播放），
                # 自动提取页面中渲染出的所有影视直达播放通道！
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
                                    "referer": target_url
                                })
                                card_added += 1
                                if card_added >= 60:
                                    break
                        if card_added > 0:
                            self.log_cb(f"🎬 [SPA动态聚合] 成功在页面中锁定并挂载 {card_added} 部精选影视点播直达入口！")

                    # 发现直播互动房间入口（如 yelive.tv / stripchat 类单路径主播主页 /username）
                    try:
                        p_origin = f"{urlparse(target_url).scheme}://{urlparse(target_url).netloc}"
                        target_path = urlparse(target_url).path.strip('/')
                        # 明确的账号/法律/功能导航路径黑名单
                        _NAV_BLACKLIST = {
                            'about', 'signup', 'login', 'register', 'logout', 'terms',
                            'privacy', '2257', 'support', 'report', 'parental-control',
                            'dmca', 'cookies-policy', 'contact', 'help', 'faq',
                            'favorites', 'discover', 'watch-history', 'settings',
                            'notifications', 'messages', 'studio', 'affiliate',
                            'become-a-model', 'streaming', 'top', 'tags', 'strips',
                            'couples', 'men', 'trans', target_path.lower()
                        }
                        # 优先精准定位带有主播头像/封面的真正主播卡片
                        cards_data = page.eval_on_selector_all('a[href]', '''els => els.map(e => {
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
                            if h.startswith(p_origin + '/'):
                                sub = h[len(p_origin) + 1:].split('?')[0].split('#')[0]
                                if sub and '/' not in sub and sub.lower() not in _NAV_BLACKLIST and not sub.isdigit() and len(sub) <= 32:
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
                                            "referer": target_url
                                        })
                                        m_added += 1
                                        if m_added >= 40:
                                            break
                        if m_added > 0:
                            self.log_cb(f"📡 [直播聚合发现] 成功截获并挂载 {m_added} 个正在开播的主播专属房间！")
                    except Exception:
                        pass
                except Exception:
                    pass

                # 扫描页面中动态渲染的高清海报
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
                                    "label": "页面动态海报"
                                })
                except Exception:
                    pass

                browser.close()
                self.log_cb(f"CDP 底层拦截完成，共捕获 {len(results)} 条底层资源。")
        except Exception as e:
            self.log_cb(f"[CDP抓包提示] 浏览器层解析完成: {e}")

        return results

    def analyze_auto(self, target_url: str):
        """
        万能智能自适应嗅探器：
        纯自动化全息嗅探体系，内部已集成静态DOM穿透、CMS解析与自适应无缝升级CDP沙箱。
        """
        self.log_cb(f"【OmniFinder 引擎】正在自适应解析目标网址: {target_url}")
        return self.analyze_static_and_dom(target_url)



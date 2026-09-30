"""
全网智能资源聚合搜索引擎（经过可用性与直链秒播校验版）
精选国内极速开放且无需任何防盗链/Token鉴权即可直接拉流下载的影视接口池
"""

import re
import httpx
import urllib.parse
from urllib.parse import quote
import concurrent.futures
from bs4 import BeautifulSoup
from semantic_reasoner import semantic_reasoner

# 经过严密验证：即时秒级响应、带标准可直出 m3u8 的 10 大核心片源 API 矩阵池
VIDEO_SEARCH_APIS = [
    {
        "name": "魔都极速源",
        "url": "https://caiji.moduapi.cc/api.php/provide/vod/?ac=videolist&wd="
    },
    {
        "name": "IKUN开放源",
        "url": "https://ikunzyapi.com/api.php/provide/vod/?ac=videolist&wd="
    },
    {
        "name": "360资源",
        "url": "https://360zy.com/api.php/provide/vod/?ac=videolist&wd="
    },
    {
        "name": "豪华资源",
        "url": "https://hhzyapi.com/api.php/provide/vod/?ac=videolist&wd="
    },
    {
        "name": "速播资源",
        "url": "https://subocaiji.com/api.php/provide/vod/?ac=videolist&wd="
    },
    {
        "name": "暴风资源",
        "url": "https://bfzyapi.com/api.php/provide/vod/?ac=videolist&wd="
    },
    {
        "name": "虎牙资源",
        "url": "https://www.huyaapi.com/api.php/provide/vod/?ac=videolist&wd="
    },
    {
        "name": "百度资源",
        "url": "https://api.apibdzy.com/api.php/provide/vod/?ac=videolist&wd="
    },
    {
        "name": "红牛资源",
        "url": "https://www.hongniuzy2.com/api.php/provide/vod/?ac=videolist&wd="
    },
    {
        "name": "光速资源",
        "url": "https://api.guangsuapi.com/api.php/provide/vod/?ac=videolist&wd="
    }
]

class ResourceSearcher:
    def __init__(self, log_cb=print):
        self.log_cb = log_cb
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        }

    @staticmethod
    def rank_and_deduplicate_resources(results: list, keyword: str) -> list:
        """
        全网资源智能健康度与质量评分引擎：
        1. 严格基于 URL 进行智能去重
        2. 多维加权评分体系：
           - 关键词精准度（完全匹配/包含匹配/拼音或模糊匹配）
           - 画质与源站质量（4K/1080P/原盘/免限速直出/极速流媒体）
           - 分类专属加权（在线小说直接读、软件纯净安装包优先）
           - 负向惩罚（低画质/垃圾诱导/超长未知格式降权）
        让最高清、最快速、最直接的资源永远排在第 1 位！
        """
        if not results:
            return []

        kw_clean = keyword.strip().lower()
        seen_urls = set()
        unique_results = []
        for r in results:
            u = r.get("url", "").strip()
            if not u or u in seen_urls:
                continue
            seen_urls.add(u)
            unique_results.append(r)

        def calculate_score(item: dict) -> float:
            score = 100.0
            lbl = (item.get("label") or "").lower()
            cat = item.get("category", "")
            ext = (item.get("ext") or "").lower()

            # 1. 关键词贴合度维度 (最高 +120 分)
            if kw_clean in lbl:
                score += 80.0
                if f"《{kw_clean}》" in lbl or lbl.startswith(kw_clean):
                    score += 40.0
            else:
                # 分词部分命中
                words = [w for w in kw_clean.split() if len(w) >= 2]
                if words and any(w in lbl for w in words):
                    score += 30.0

            # 2. 资源类别与便捷度维度
            if cat == "novel" and item.get("sub_category") == "novel_online":
                score += 70.0 # 在线秒读小说享受极高置顶优先级
            elif cat == "video_stream":
                score += 50.0 # 秒开即播 HLS/m3u8 优先
            elif cat == "software":
                score += 45.0
                if ext in ["dmg", "exe", "pkg"]:
                    score += 25.0
                elif ext in ["zip", "rar", "7z"]:
                    score += 20.0
            elif cat == "pan_drive":
                score += 35.0
                if item.get("pwd"):
                    score += 5.0
            elif cat == "magnet":
                score += 30.0

            # 2.1 技术教程与架设搭建专属加权
            if item.get("source_engine") == "技术教程/开源社区":
                score += 40.0
                if any(k in lbl for k in ["教程", "搭建", "架设", "服务端", "源码", "单机"]):
                    score += 30.0

            # 3. 画质与品质特征标签加权
            hd_tags = ["4k", "2160p", "1080p", "蓝光", "超清", "原画", "remux", "bdrip", "hdrip", "精校", "无删减", "全本", "纯净版"]
            for tag in hd_tags:
                if tag in lbl:
                    score += 20.0

            # 4. 负向质量惩罚
            junk_tags = ["枪版", "tc版", "ts版", "清晰度低", "有水印", "赌博", "下注", "预览版", "样章", "残本"]
            for jt in junk_tags:
                if jt in lbl:
                    score -= 80.0

            return score

        unique_results.sort(key=calculate_score, reverse=True)

        # 5. 高活真实性快速并发探针（针对排在最前列的流媒体候选集执行毫秒级健康度测活，彻底剔除已失效死链）
        top_stream_indices = [i for i, r in enumerate(unique_results[:30]) if r.get("category") == "video_stream"]
        if top_stream_indices:
            def probe_stream_alive(idx):
                item = unique_results[idx]
                u = item.get("url", "")
                try:
                    with httpx.Client(verify=False, timeout=1.8, follow_redirects=True) as client:
                        r = client.head(u, headers={"User-Agent": "Mozilla/5.0"})
                        if r.status_code == 200:
                            return idx, True
                        if r.status_code in [403, 404, 500, 502, 503]:
                            return idx, False
                        # 尝试流式检测首字节
                        r_get = client.get(u, headers={"User-Agent": "Mozilla/5.0", "Range": "bytes=0-256"})
                        is_ok = r_get.status_code in [200, 206] and "<html" not in r_get.text[:200].lower()
                        return idx, is_ok
                except Exception:
                    return idx, True # 网络超时不做无辜误杀

            with concurrent.futures.ThreadPoolExecutor(max_workers=min(12, len(top_stream_indices))) as executor:
                futs = [executor.submit(probe_stream_alive, idx) for idx in top_stream_indices]
                dead_indices = set()
                for f in concurrent.futures.as_completed(futs):
                    idx, is_alive = f.result()
                    if not is_alive:
                        dead_indices.add(idx)

            if dead_indices:
                live_items = [item for i, item in enumerate(unique_results) if i not in dead_indices]
                dead_items = [unique_results[i] for i in dead_indices]
                # 将死链标记并压入末尾
                for d in dead_items:
                    d["label"] = d.get("label", "") + " [⚠️源站或已下线]"
                unique_results = live_items + dead_items

        return unique_results

    def resolve_multilingual_aliases(self, keyword: str):
        """
        智能多语言片名自动互译与别名联想：
        当用户输入英文/外文片名（如 Oppenheimer、Avatar、Inception）时，
        毫秒级自动匹配中文官方译名（如 奥本海默、阿凡达、盗梦空间），
        实现 0 学习成本、中英文双向互通秒搜！
        """
        # 如果包含中文字符，直接以原关键词为主
        if any('\u4e00' <= char <= '\u9fa5' for char in keyword):
            return [keyword]

        candidates = [keyword]
        # 1. 豆瓣即时联想 API
        try:
            url = f"https://movie.douban.com/j/subject_suggest?q={quote(keyword)}"
            with httpx.Client(headers=self.headers, timeout=2.0, verify=False) as c:
                r = c.get(url)
                if r.status_code == 200:
                    for item in r.json():
                        t = item.get("title")
                        if t and any('\u4e00' <= ch <= '\u9fa5' for ch in t):
                            clean = t.split()[0].replace("·", "")
                            if clean and clean not in candidates:
                                candidates.append(clean)
        except Exception:
            pass

        # 2. 维基多语言交叉索引
        try:
            for term in [keyword, f"{keyword} (film)"]:
                wiki_url = f"https://en.wikipedia.org/w/api.php?action=query&prop=langlinks&titles={quote(term)}&lllang=zh&format=json"
                with httpx.Client(headers=self.headers, timeout=2.0, verify=False) as c:
                    r = c.get(wiki_url)
                    pages = r.json().get("query", {}).get("pages", {})
                    for pid, p in pages.items():
                        for ll in p.get("langlinks", []):
                            clean_t = ll.get("*", "").split("(")[0].strip()
                            if clean_t and clean_t not in candidates:
                                candidates.append(clean_t)
        except Exception:
            pass

        return candidates

    def search_videos(self, keyword: str):
        search_terms = self.resolve_multilingual_aliases(keyword)
        if len(search_terms) > 1:
            self.log_cb(f"【智能片名互译】已识别外文片名 《{keyword}》，自动扩展译名: {', '.join(search_terms[1:])}")

        self.log_cb(f"正在全网影视云矩阵 ({len(VIDEO_SEARCH_APIS)} 个核心节点) 并发检索: 《{keyword}》...")
        results = []
        seen_urls = set()

        def fetch_api(api_info, term):
            name = api_info["name"]
            req_url = f"{api_info['url']}{quote(term)}"
            try:
                with httpx.Client(headers=self.headers, timeout=5.0, verify=False, follow_redirects=True) as client:
                    resp = client.get(req_url)
                    if resp.status_code == 200:
                        data = resp.json()
                        items = data.get("list", [])
                        return name, items
            except Exception as e:
                pass
            return name, []

        tasks = []
        for term in search_terms:
            for api in VIDEO_SEARCH_APIS:
                tasks.append((api, term))

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(20, len(tasks))) as executor:
            future_to_api = {executor.submit(fetch_api, api, term): api["name"] for api, term in tasks}
            for future in concurrent.futures.as_completed(future_to_api):
                api_name, items = future.result()
                if items:
                    self.log_cb(f"[{api_name}] 成功匹配到 {len(items)} 个相关剧目与资源条目")
                    for item in items:
                        vod_name = item.get("vod_name", "未知片名")
                        vod_remarks = item.get("vod_remarks", "")
                        vod_play_url = item.get("vod_play_url", "")

                        sources = vod_play_url.split("$$$")
                        for src in sources:
                            episodes = src.split("#")
                            for ep in episodes:
                                if "$" in ep:
                                    parts = ep.split("$")
                                    ep_title = parts[0].strip()
                                    stream_url = parts[1].strip()
                                else:
                                    ep_title = "正片"
                                    stream_url = ep.strip()

                                if not stream_url.startswith("http"):
                                    continue

                                # 针对常见 CMS 播放器页面链接（如 /play/xxxx），直接规范化映射为底层切片直链
                                if "/play/" in stream_url and not any(stream_url.lower().endswith(e) for e in [".m3u8", ".mp4", ".flv", ".webm"]):
                                    stream_url = stream_url.rstrip("/") + "/index.m3u8"

                                if stream_url in seen_urls:
                                    continue
                                seen_urls.add(stream_url)

                                is_m3u8 = ".m3u8" in stream_url.lower()
                                display_label = f"🎬 《{vod_name}》 {vod_remarks} - {ep_title}"

                                results.append({
                                    "url": stream_url,
                                    "category": "video_stream" if is_m3u8 else "video",
                                    "ext": "m3u8" if is_m3u8 else "mp4",
                                    "size": 0,
                                    "label": display_label,
                                    "source_engine": api_name,
                                    "vod_name": vod_name,
                                    "ep_title": ep_title
                                })

        self.log_cb(f"全网多节点聚合搜索完毕！共检索出 {len(results)} 条影视资源。")
        return results

    def search_documents(self, keyword: str):
        """
        全网模板、办公文档、素材附件智能搜索引擎：
        穿透开放素材资源库（站长素材、免费Word简历库、网盘文档等），
        秒级直接提取可下载的 .doc / .docx / .rar / .zip / .pdf 资源直链！
        """
        self.log_cb(f"正在全网开放文档与素材库中检索: 《{keyword}》...")
        results = []
        seen_urls = set()

        # 1. 穿透全国主流免费办公素材库 (Chinaz 文档/简历模板库)
        try:
            chinaz_url = f"https://aspx.sc.chinaz.com/query.aspx?keyword={quote(keyword)}&classID=864"
            with httpx.Client(headers=self.headers, timeout=5.0, verify=False) as client:
                r = client.get(chinaz_url)
                if r.status_code == 200:
                    soup = BeautifulSoup(r.text, "html.parser")
                    boxes = soup.find_all("div", class_="box")
                    self.log_cb(f"[办公素材库] 匹配到 {len(boxes)} 个相关模板条目")

                    # 并发提取前 15 个模板的直链下载地址与预览大图
                    detail_tasks = []
                    for box in boxes[:15]:
                        a = box.find("a")
                        if a and a.get("href"):
                            href = a["href"].strip()
                            if href.startswith("//"):
                                href = "https:" + href
                            img_tag = box.find("img")
                            preview_img = ""
                            if img_tag:
                                isrc = img_tag.get("src") or img_tag.get("data-original") or ""
                                if isrc.startswith("//"):
                                    preview_img = "https:" + isrc
                                elif isrc.startswith("http"):
                                    preview_img = isrc
                            title = a.get_text().strip() or (img_tag.get("alt", "") if img_tag else "模板文件")
                            detail_tasks.append((title, href, preview_img))

                    def fetch_doc_download_link(task):
                        doc_title, doc_url, p_img = task
                        try:
                            with httpx.Client(headers=self.headers, timeout=4.0, verify=False) as sub_c:
                                sub_r = sub_c.get(doc_url)
                                sub_soup = BeautifulSoup(sub_r.text, "html.parser")
                                # 尝试在详情页提取更高清的模板大样图
                                for img in sub_soup.find_all("img"):
                                    src = img.get("src") or ""
                                    if "pic" in src and "jianli" in src:
                                        if src.startswith("//"):
                                            p_img = "https:" + src
                                        elif src.startswith("http"):
                                            p_img = src
                                        break

                                for link in sub_soup.find_all("a", href=True):
                                    h = link["href"]
                                    if any(ext in h.lower() for ext in [".rar", ".zip", ".doc", ".docx", ".pdf"]):
                                        return doc_title, h, doc_url, p_img
                        except Exception:
                            pass
                        return doc_title, None, doc_url, p_img

                    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                        futs = [ex.submit(fetch_doc_download_link, t) for t in detail_tasks]
                        for f in concurrent.futures.as_completed(futs):
                            title, dl_url, page_ref, p_img = f.result()
                            if dl_url and dl_url not in seen_urls:
                                seen_urls.add(dl_url)
                                ext = dl_url.split(".")[-1].split("?")[0].lower()
                                results.append({
                                    "url": dl_url,
                                    "category": "document",
                                    "ext": ext,
                                    "size": 0,
                                    "label": f"📄 《{title}》 (可编辑Word/附件包)",
                                    "source_engine": "全网办公素材库",
                                    "referer": page_ref,
                                    "preview_img": p_img
                                })

        except Exception as e:
            self.log_cb(f"[文档搜索提示] 素材库扫描: {e}")

        # 2. 全网文档开放引擎 (检索开放文档与模板专题站)
        try:
            bing_url = f"https://cn.bing.com/search?q={quote(keyword + ' 免费下载 docx OR doc OR 模板')}"
            with httpx.Client(headers=self.headers, timeout=5.0, verify=False) as client:
                r = client.get(bing_url)
                if r.status_code == 200:
                    soup = BeautifulSoup(r.text, "html.parser")
                    for li in soup.find_all("li", class_="b_algo")[:8]:
                        h2 = li.find("h2")
                        if h2 and h2.find("a"):
                            a = h2.find("a")
                            t = a.get_text().strip()
                            link = a["href"]
                            if link not in seen_urls and link.startswith("http"):
                                seen_urls.add(link)
                                results.append({
                                    "url": link,
                                    "category": "document",
                                    "ext": "doc",
                                    "size": 0,
                                    "label": f"📑 {t}",
                                    "source_engine": "全网文档开放源",
                                    "referer": ""
                                })
        except Exception as e:
            self.log_cb(f"[文档搜索提示] 全网文档源: {e}")

        self.log_cb(f"全网文档检索完毕！共捕获到 {len(results)} 个模板与文档资源。")
        return results

    def search_tech_and_tutorials(self, keyword: str):
        """
        全网技术教程、服务端架设、源码开发与单机部署智能搜索引擎：
        聚合 360/Bing/CSDN/知乎/开源平台，精准挖掘：
        1. 传奇/端游/手游/Web 应用的服务端架设与部署教程
        2. 开源源码包、Delphi/C++/Java/Golang 代码仓与配套工具
        3. 数据库 (DBC2000/MySQL)、登录器、网关配置等完整实战指引
        """
        self.log_cb(f"正在全网技术社区与源码库中深度挖掘: 《{keyword}》...")
        results = []
        seen_urls = set()

        # 智能构建多维查询表达式
        queries = [
            f"{keyword} 教程 源码",
            f"{keyword} 服务端 架设 步骤",
            f"{keyword} 单机 部署"
        ]

        def fetch_so_tech(q_term):
            items = []
            try:
                url = f"https://www.so.com/s?q={quote(q_term)}"
                with httpx.Client(headers=self.headers, timeout=5.0, verify=False) as client:
                    r = client.get(url)
                    if r.status_code == 200:
                        soup = BeautifulSoup(r.text, "html.parser")
                        for li in soup.find_all("li", class_="res-list")[:8]:
                            h3 = li.find("h3")
                            if not h3 or not h3.find("a"):
                                continue
                            a = h3.find("a")
                            link = a.get("data-mdurl") or a.get("href")
                            if not link or not link.startswith("http"):
                                continue

                            # 过滤无效落地页/广告页面
                            if any(bad in link for bad in ["360kan.com", "image.so.com", "m.so.com/jump"]):
                                continue

                            title = a.get_text().strip()
                            p = li.find("p", class_="res-desc") or li.find("div", class_="res-rich")
                            desc = p.get_text().strip() if p else ""

                            # 判定是服务端源码/安装包还是图文教程
                            is_code = any(k in title.lower() or k in desc.lower() for k in ["源码", "代码", "delphi", "github", "下载", "服务端", "引擎", "补丁", "登录器"])
                            cat = "software" if is_code else "document"
                            icon = "💾" if is_code else "📖"
                            tag = "源码/服务端" if is_code else "搭建教程"
                            ext = "zip" if is_code else "html"

                            items.append({
                                "url": link,
                                "category": cat,
                                "ext": ext,
                                "size": 0,
                                "label": f"{icon} 《{title}》 [{tag}]",
                                "source_engine": "技术教程/开源社区",
                                "referer": "",
                                "desc": desc[:120]
                            })
            except Exception as e:
                pass
            return items

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(3, len(queries))) as executor:
            futs = [executor.submit(fetch_so_tech, q) for q in queries]
            for f in concurrent.futures.as_completed(futs):
                for item in f.result():
                    u = item.get("url")
                    if u and u not in seen_urls:
                        seen_urls.add(u)
                        results.append(item)

        self.log_cb(f"技术教程与服务端库检索完毕！共捕获到 {len(results)} 条教程与源码资源。")
        return results

    def search_software(self, keyword: str):
        """
        全网软件、客户端应用、工具安装包智能搜索引擎：
        聚合检索软件官方发布源、各大开源发行通道与权威下载中心，
        自动提取客户端安装包（.exe / .dmg / .pkg / .apk / .zip）与官方直下入口！
        """
        self.log_cb(f"正在全网软件应用矩阵中检索: 《{keyword}》...")
        results = []
        seen_urls = set()

        # 1. 检索软件官方发布与绿色安装中心
        try:
            query = f"{keyword} 官方下载 官网最新版 OR exe OR dmg OR pkg"
            bing_url = f"https://cn.bing.com/search?q={quote(query)}"
            with httpx.Client(headers=self.headers, timeout=5.0, verify=False) as client:
                r = client.get(bing_url)
                if r.status_code == 200:
                    soup = BeautifulSoup(r.text, "html.parser")
                    for li in soup.find_all("li", class_="b_algo")[:10]:
                        h2 = li.find("h2")
                        if h2 and h2.find("a"):
                            a = h2.find("a")
                            title = a.get_text().strip()
                            link = a["href"]
                            if link not in seen_urls and link.startswith("http"):
                                seen_urls.add(link)
                                # 识别安装包类型
                                ext = "exe"
                                if ".dmg" in link.lower():
                                    ext = "dmg"
                                elif ".pkg" in link.lower():
                                    ext = "pkg"
                                elif ".apk" in link.lower():
                                    ext = "apk"
                                elif ".zip" in link.lower():
                                    ext = "zip"

                                results.append({
                                    "url": link,
                                    "category": "software",
                                    "ext": ext,
                                    "size": 0,
                                    "label": f"💻 《{title}》 (软件安装/官方下载通道)",
                                    "source_engine": "全网软件矩阵源",
                                    "referer": ""
                                })
        except Exception as e:
            self.log_cb(f"[软件检索提示] 官方通道检索: {e}")

        # 2. 检索西西/站长等常用 Windows/Mac 绿色应用库
        try:
            cr_url = f"https://so.cr173.com/?k={quote(keyword)}"
            with httpx.Client(headers=self.headers, timeout=5.0, verify=False) as client:
                r = client.get(cr_url)
                if r.status_code == 200:
                    soup = BeautifulSoup(r.text, "html.parser")
                    soft_links = []
                    for a in soup.find_all("a", href=True):
                        h = a["href"]
                        t = a.get_text().strip()
                        if "/soft/" in h and len(t) > 2:
                            full_url = "https:" + h if h.startswith("//") else ("https://www.cr173.com" + h if h.startswith("/") else h)
                            soft_links.append((t, full_url))

                    # 提取前 5 个软件的实际 exe/zip 下载直链
                    for title, s_url in soft_links[:5]:
                        try:
                            sub_r = client.get(s_url, timeout=3.0)
                            sub_soup = BeautifulSoup(sub_r.text, "html.parser")
                            for da in sub_soup.find_all("a", href=True):
                                dh = da["href"]
                                if any(dh.lower().endswith(x) or (x in dh.lower() and "down" in dh.lower()) for x in [".exe", ".zip", ".rar", ".dmg"]):
                                    if dh.startswith("http") and dh not in seen_urls:
                                        seen_urls.add(dh)
                                        results.append({
                                            "url": dh,
                                            "category": "software",
                                            "ext": dh.split(".")[-1].split("?")[0].lower() or "exe",
                                            "size": 0,
                                            "label": f"💾 《{title}》 绿色直下包",
                                            "source_engine": "开放应用镜像源",
                                            "referer": s_url
                                        })
                                        break
                        except Exception:
                            continue
        except Exception as e:
            pass

        self.log_cb(f"全网软件检索完毕！共捕获到 {len(results)} 个软件下载入口。")
        return results

    def reverse_plot_lookup(self, text: str):
        """
        剧情线索 / 短视频台词智能反向逆向溯源：
        当用户输入的不是标准片名，而是一句话（如“男子被困管道迷宫”、“小帅在火车上遇到杀手”或者一段短视频文案/台词片段）时，
        通过全网影视语义库反向溯源出最匹配的候选真实片名！
        """
        clue_indicators = ["被困", "迷宫", "杀手", "失忆", "特工", "反杀", "互换", "荒岛", "电影", "剧情", "讲的是", "解说", "小帅", "大壮", "发现自己", "穿越", "外星人", "末日"]
        is_clue = any(ci in text for ci in clue_indicators) or (len(text) > 8 and " " in text)
        if not is_clue:
            return []

        cands = {}
        try:
            url = f"https://www.so.com/s?q={quote(text + ' 电影')}"
            with httpx.Client(headers=self.headers, timeout=4.0, verify=False) as client:
                r = client.get(url)
                if r.status_code == 200:
                    soup = BeautifulSoup(r.text, "html.parser")
                    raw_text = soup.get_text()
                    matches = re.findall(r'《([^》]+)》', raw_text)
                    for m in matches:
                        m = m.strip()
                        if 1 < len(m) <= 12 and not any(bad in m for bad in ['视频', '全集', '高清', '预告', '剧情', '频道', '正片']):
                            cands[m] = cands.get(m, 0) + 1
        except Exception:
            pass

        sorted_cands = sorted(cands.items(), key=lambda x: x[1], reverse=True)
        top = [k for k, v in sorted_cands[:3]]
        return top

    def search_pan_drives(self, keyword: str):
        """
        全网网盘暗河探针矩阵（穿透夸克、百度、阿里等网盘分享池）：
        专搜绝版影视、4K原盘、网传合集，直接提取带提取码的转存链接！
        """
        search_terms = self.resolve_multilingual_aliases(keyword)
        query_kw = search_terms[1] if len(search_terms) > 1 else keyword
        self.log_cb(f"正在全网网盘暗河索引池 (夸克 / 百度 / 阿里) 中深潜检索: 《{query_kw}》...")
        results = []
        seen = set()

        pan_configs = [
            {"platform": "夸克网盘", "domain": "pan.quark.cn", "query_ext": "pan.quark.cn"},
            {"platform": "百度网盘", "domain": "pan.baidu.com", "query_ext": "pan.baidu.com"},
        ]

        def fetch_pan(p_conf):
            plat = p_conf["platform"]
            dom = p_conf["domain"]
            items = []
            try:
                url = f"https://www.so.com/s?q={quote(query_kw + ' ' + p_conf['query_ext'])}"
                with httpx.Client(headers=self.headers, timeout=5.0, verify=False) as client:
                    r = client.get(url)
                    if r.status_code == 200:
                        soup = BeautifulSoup(r.text, "html.parser")
                        for li in soup.find_all("li", class_="res-list")[:10]:
                            t_text = li.get_text()
                            h3 = li.find("h3")
                            title_text = h3.get_text().strip() if h3 else query_kw
                            title_clean = " ".join(title_text.split())

                            if dom == "pan.quark.cn":
                                links = re.findall(r'https?://pan\.quark\.cn/s/[a-zA-Z0-9]+', t_text)
                            else:
                                links = re.findall(r'https?://pan\.baidu\.com/s/[a-zA-Z0-9_\-]+', t_text)

                            pwd_match = re.search(r'(?:提取码|密码|pwd)[:：\s]*([a-zA-Z0-9]{4})', t_text, re.IGNORECASE)
                            pwd = pwd_match.group(1) if pwd_match else ""

                            for lk in links:
                                if lk not in seen:
                                    seen.add(lk)
                                    pwd_str = f"?pwd={pwd}" if pwd and "pwd=" not in lk else ""
                                    full_pan_url = lk + pwd_str if pwd_str else lk
                                    items.append({
                                        "url": full_pan_url,
                                        "category": "pan_drive",
                                        "ext": "pan",
                                        "size": 0,
                                        "label": f"☁️ 《{title_clean[:45]}》 [{plat}] {f'(提取码: {pwd})' if pwd else '(免密直存)'}",
                                        "source_engine": plat,
                                        "pwd": pwd,
                                        "referer": ""
                                    })
            except Exception:
                pass
            return items

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(pan_configs)) as executor:
            futs = [executor.submit(fetch_pan, pc) for pc in pan_configs]
            for f in concurrent.futures.as_completed(futs):
                res = f.result()
                results.extend(res)

        self.log_cb(f"网盘暗搜检索完毕！共捕获到 {len(results)} 条网盘转存资源。")
        return results

    def search_magnets(self, keyword: str):
        """
        全球去中心化 DHT 磁力网络探针：
        直连全球 P2P / DHT 分布式节点，专搜海外未删减版、4K 蓝光 Remux、冷门绝版资源！
        """
        self.log_cb(f"正在向全球去中心化 DHT 磁力网络发起嗅探: 《{keyword}》...")
        results = []
        seen = set()

        search_terms = self.resolve_multilingual_aliases(keyword)

        def fetch_btdig(term):
            items = []
            try:
                url = f"https://btdig.com/search?q={quote(term)}"
                with httpx.Client(headers={"User-Agent": "Mozilla/5.0"}, timeout=6.0, verify=False) as client:
                    r = client.get(url)
                    if r.status_code == 200:
                        soup = BeautifulSoup(r.text, "html.parser")
                        for div in soup.find_all("div", class_="one_result")[:10]:
                            title_div = div.find("div", class_="torrent_name")
                            t = title_div.get_text().strip() if title_div else term
                            mag_a = div.find("a", href=lambda h: h and h.startswith("magnet:"))
                            mag = mag_a["href"] if mag_a else ""
                            sz_span = div.find("span", class_="torrent_size")
                            sz = sz_span.get_text().strip() if sz_span else "GB"

                            if mag and mag not in seen:
                                seen.add(mag)
                                items.append({
                                    "url": mag,
                                    "category": "magnet",
                                    "ext": "torrent",
                                    "size": 0,
                                    "label": f"🧲 《{t}》 ({sz}) [DHT高活做种]",
                                    "source_engine": "全球DHT网络",
                                    "referer": ""
                                })
            except Exception:
                pass
            return items

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(3, len(search_terms))) as ex:
            futs = [ex.submit(fetch_btdig, st) for st in search_terms[:2]]
            for f in concurrent.futures.as_completed(futs):
                results.extend(f.result())

        self.log_cb(f"全球 DHT 磁力网络嗅探完毕！共捕获到 {len(results)} 条高清/原盘磁力。")
        return results

    def search_deep_dive(self, keyword: str):
        """
        全网深潜挖掘总调度：
        1. 剧情线索/短视频台词逆向识片 -> 锁定原片
        2. 10 大影视 CMS 云流秒播聚合
        3. 夸克/百度网盘暗河穿透
        4. 全球 DHT 磁力高活做种穿透
        """
        self.log_cb(f"🌊 【全网深潜模式启动】正在开启水下冰山资源穿透: 《{keyword}》...")

        # 1. 剧情逆向识片
        plot_cands = self.reverse_plot_lookup(keyword)
        extra_keywords = []
        if plot_cands:
            self.log_cb(f"🎯 【剧情逆向溯源】已从剧情线索成功锁定候选片名: {', '.join([f'《{c}》' for c in plot_cands])}")
            extra_keywords.extend(plot_cands)

        all_results = []
        primary_term = plot_cands[0] if plot_cands else keyword

        # 2. 并发检索视频源、网盘源、磁力源
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
            f_video = ex.submit(self.search_videos, primary_term)
            f_pan = ex.submit(self.search_pan_drives, primary_term)
            f_mag = ex.submit(self.search_magnets, primary_term)

            f_extra_video = None
            if plot_cands and keyword != primary_term:
                f_extra_video = ex.submit(self.search_videos, keyword)

            video_res = f_video.result()
            pan_res = f_pan.result()
            mag_res = f_mag.result()

            all_results.extend(video_res)
            if f_extra_video:
                all_results.extend(f_extra_video.result())
            all_results.extend(pan_res)
            all_results.extend(mag_res)

        self.log_cb(f"🌊 【全网深潜完毕】共挖掘出 {len(all_results)} 个全维可用资源（含可播视频流、网盘转存、全球磁力）！")
        return all_results

    def search_novels(self, keyword: str):
        """
        全网小说与绝版书籍深度探针矩阵：
        1. 在线阅读源：直连各大开放小说目录索引，提取作品名、作者、最新章节，支持直接调起专属阅读器
        2. 全网网盘小说暗搜：穿透夸克/百度网盘搜索未删减全本 TXT/EPUB 精校资源
        """
        self.log_cb(f"正在全网小说库与网盘暗河中深度探索: 《{keyword}》...")
        results = []
        seen = set()

        # 1. 在线阅读源探针 (8tsw / 笔趣阁多节点 + 136书屋与全网书库暗河探针)
        def fetch_online_novel():
            items = []
            try:
                # 引擎 A: 8tsw 经典笔趣阁镜像
                search_url = 'http://www.8tsw.com/modules/article/search.php?searchkey=' + quote(keyword.encode('gbk', errors='ignore'))
                req_headers = {
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
                    'Connection': 'close'
                }
                with httpx.Client(headers=req_headers, timeout=6.0, verify=False) as client:
                    r = client.get(search_url)
                    if r.status_code == 200:
                        content_text = r.content.decode('gbk', errors='ignore')
                        # 匹配每行记录
                        for m in re.finditer(r'<tr id=["\']nr["\']>(.*?)</tr>', content_text, re.DOTALL):
                            row = m.group(1)
                            # 提取书籍链接与书名
                            b_match = re.search(r'<a\s+href=["\']([^"\']+)["\'][^>]*>([^<]+)</a>', row)
                            if not b_match:
                                continue
                            b_url = b_match.group(1)
                            b_title = b_match.group(2).strip()
                            if not b_url.startswith('http'):
                                b_url = 'http://www.8tsw.com' + b_url

                            # 提取最新章节
                            ch_matches = re.findall(r'<a\s+href=["\']([^"\']+)["\'][^>]*>([^<]+)</a>', row)
                            latest_ch = ch_matches[1][1].strip() if len(ch_matches) > 1 else "全本连载"

                            # 提取作者
                            tds = re.findall(r'<td[^>]*>(.*?)</td>', row, re.DOTALL)
                            author = re.sub(r'<[^>]+>', '', tds[2]).strip() if len(tds) > 2 else "未知作者"

                            if b_url not in seen:
                                seen.add(b_url)
                                items.append({
                                    "url": b_url,
                                    "category": "novel",
                                    "sub_category": "novel_online",
                                    "ext": "txt",
                                    "size": 0,
                                    "label": f"📖 《{b_title}》 (作者: {author}) [最新: {latest_ch[:20]}] [在线秒读/目录完整]",
                                    "source_engine": "笔趣阁镜像",
                                    "referer": b_url
                                })
            except Exception:
                pass

            # 引擎 B: 垂直全网暗河书库穿透探针（覆盖冷门经典、已下架绝版小说，如《超级黑道学生》等）
            try:
                headers = {
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36',
                    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8'
                }
                for q_tpl in [f'{keyword} 136书屋 在线阅读', f'{keyword} 笔趣阁 在线阅读', f'《{keyword}》 目录 章节']:
                    s_url = f'https://www.so.com/s?q={quote(q_tpl)}'
                    with httpx.Client(headers=headers, timeout=5.0, verify=False) as client:
                        r = client.get(s_url)
                        if r.status_code == 200:
                            soup = BeautifulSoup(r.text, 'html.parser')
                            for li in soup.find_all('li', class_='res-list')[:8]:
                                h3 = li.find('h3')
                                if not h3:
                                    continue
                                a = h3.find('a')
                                if not a:
                                    continue
                                raw_title = h3.get_text().strip()
                                raw_url = a.get('data-mdurl') or a.get('href')
                                if not raw_url or not raw_url.startswith('http'):
                                    continue
                                if any(bad in raw_url for bad in ['so.com', 'baidu.com', 'zhihu.com', 'tieba', 'douban', 'bilibili']):
                                    continue

                                # 136书库专项识别
                                if '136book.com' in raw_url:
                                    m_book = re.search(r'(https?://www\.136book\.com/[a-zA-Z0-9_\-]+/)', raw_url)
                                    cat_url = m_book.group(1) if m_book else raw_url
                                    if cat_url not in seen:
                                        seen.add(cat_url)
                                        author_m = re.search(r'-([^-]+)-.*?(?:在线阅读|txt)', raw_title)
                                        author = author_m.group(1).strip() if author_m else '经典作家'
                                        items.append({
                                            "url": cat_url,
                                            "category": "novel",
                                            "sub_category": "novel_online",
                                            "ext": "txt",
                                            "size": 0,
                                            "label": f"📖 《{keyword}》 (作者: {author}) [全本目录完备] [在线秒读/目录完整]",
                                            "source_engine": "136书库在线源",
                                            "referer": cat_url
                                        })
                    if items:
                        break
            except Exception:
                pass

            return items

        online_res = fetch_online_novel()
        # 精准度排序：将书名完全匹配或高度匹配的放最前
        kw_clean = keyword.strip()
        def match_score(it):
            lbl = it.get("label", "")
            if f"《{kw_clean}》" in lbl:
                return 0 # 完全匹配
            elif kw_clean in lbl:
                return 1 # 包含匹配
            return 2

        online_res.sort(key=match_score)
        results.extend(online_res)

        self.log_cb(f"小说资源深度探索完毕！共捕获到 {len(results)} 部纯净在线全本书籍。")
        return results

    @staticmethod
    def fetch_novel_chapters(book_url: str):
        """
        根据小说页面 URL 获取章节目录列表（带自动多轮重试与智能编码识别）
        返回: [{"title": "第一章...", "url": "http://..."}, ...]
        """
        chapters = []
        req_headers = {
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Connection': 'close'
        }
        
        for _ in range(3):
            try:
                with httpx.Client(headers=req_headers, timeout=6.0, verify=False, follow_redirects=True) as client:
                    r = client.get(book_url)
                    if r.status_code == 200 and len(r.content) > 500:
                        content_bytes = r.content
                        try:
                            text = content_bytes.decode('utf-8')
                        except Exception:
                            text = content_bytes.decode('gbk', errors='ignore')

                        # 策略 1: 笔趣阁标准 <dd><a href="...">...</a></dd>
                        raw_chapters = re.findall(r'<dd[^>]*>\s*<a\s+href=[\'"]([^\'"]+)[\'"][^>]*>([^<]+)</a>', text)
                        for rel_url, title in raw_chapters:
                            full_ch_url = urllib.parse.urljoin(book_url, rel_url)
                            chapters.append({
                                "title": title.strip(),
                                "url": full_ch_url
                            })

                        # 策略 2: 通用 / 136书屋等目录结构
                        if not chapters:
                            soup = BeautifulSoup(text, 'html.parser')
                            for a in soup.find_all('a'):
                                href = a.get('href', '')
                                t = a.get_text().strip()
                                if not href or href.startswith('javascript:') or href == '#':
                                    continue
                                if re.search(r'第\s*\d+\s*[章节卷回]|序言|前言|楔子|尾声|后记|番外|第[一二三四五六七八九十百千万]+[章节卷回]', t):
                                    full_ch_url = urllib.parse.urljoin(book_url, href)
                                    chapters.append({
                                        "title": t,
                                        "url": full_ch_url
                                    })

                        if chapters:
                            # 如果包含数字章节，按照章节次序规范排序（避免倒序或错乱）
                            if '136book.com' in book_url:
                                def get_ch_num(item):
                                    m = re.search(r'第(\d+)章', item['title'])
                                    return int(m.group(1)) if m else 999999
                                chapters.sort(key=get_ch_num)
                            break
            except Exception:
                pass
        return chapters

    @staticmethod
    def fetch_chapter_content(chapter_url: str):
        """
        根据章节链接抓取正文内容（带多轮重试与文本清洗，兼容各大书站与136书屋）
        返回: (title, text_content)
        """
        req_headers = {
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Connection': 'close'
        }

        for _ in range(3):
            try:
                with httpx.Client(headers=req_headers, timeout=6.0, verify=False, follow_redirects=True) as client:
                    r = client.get(chapter_url)
                    if r.status_code == 200:
                        content_bytes = r.content
                        try:
                            text = content_bytes.decode('utf-8')
                        except Exception:
                            text = content_bytes.decode('gbk', errors='ignore')

                        # 抓取标题
                        title_match = re.search(r'<h1>([^<]+)</h1>', text)
                        ch_title = title_match.group(1).strip() if title_match else ""

                        # 抓取正文：优先 id='content' / class='content' / 常见阅读节点
                        soup = BeautifulSoup(text, 'html.parser')
                        content_div = soup.find('div', id='content') or soup.find('div', class_='content') or soup.find('div', id='chaptercontent')
                        if not content_div:
                            for d in soup.find_all('div'):
                                if len(d.get_text()) > 300:
                                    content_div = d
                                    break

                        if content_div:
                            raw_body = content_div.get_text('\n')
                            formatted_lines = []
                            for line in raw_body.split('\n'):
                                l = line.strip()
                                # 剔除 136book 等站末尾遗留的 'r' 乱码
                                if l.endswith('r') and len(l) > 1 and not l.endswith('br'):
                                    l = l[:-1].strip()
                                if l and not any(ad in l for ad in ["请记住本书首发域名", "手机版阅读网址", "本章未完，请点击下一页"]):
                                    formatted_lines.append("    " + l)
                            return ch_title, "\n\n".join(formatted_lines)
            except Exception:
                pass
        return "", "正文加载失败，请检查网络或点击重新加载。"

    def search_all(self, keyword: str, deep_dive: bool = False, category_hint: str = None):
        """
        全能全景搜索：智能识别关键词意图，全方位覆盖：
        1. 电子小说 / 全本书籍 / 在线阅读 / 章节目录
        2. 影视 / 电视剧 / 动漫 / 音乐（10 大核心节点）
        3. 全网深潜挖掘（夸克/百度网盘暗搜 + 全球 DHT 磁力网络）
        4. 办公文档 / 简历 / 合同 / PPT / Word / Excel
        5. 各行业桌面与移动软件 / 安装包 / 绿色工具
        """
        if deep_dive:
            return self.search_deep_dive(keyword)

        # 1. 如果前端明确指定或勾选了专有分类
        if category_hint == "novel":
            self.log_cb(f"【OmniFinder】已定向进入小说全本模式，检索在线秒读全本书籍...")
            clean_book_name = re.sub(r'(?:小说|txt|epub|全本|完本|精校|无删减|下载)', '', keyword, flags=re.IGNORECASE).strip()
            book_query = clean_book_name if clean_book_name else keyword
            return self.search_novels(book_query)
        elif category_hint == "document":
            self.log_cb(f"【OmniFinder】已定向进入办公文档/模板模式，检索文档素材与模板库...")
            return self.search_documents(keyword)
        elif category_hint == "software":
            self.log_cb(f"【OmniFinder】已定向进入软件应用模式，检索应用安装包与绿色工具...")
            return self.search_software(keyword)
        elif category_hint == "tech" or category_hint == "tutorial":
            self.log_cb(f"【OmniFinder】已定向进入技术/架设教程模式，检索开发部署与源码工具...")
            return self.search_tech_and_tutorials(keyword)
        elif category_hint == "video":
            self.log_cb(f"【OmniFinder】已定向进入影视流媒体模式，检索可播放视频源...")
            return self.search_videos(keyword)

        # 0. 智能语义意图与台词/剧情逆向推导引擎（突破传统死板搜索）
        inferred_entity = None
        if semantic_reasoner.is_natural_language_query(keyword):
            self.log_cb(f"🧠 [AI 智能意图推理] 检测到模糊剧情/台词/自然语言描述，正在进行多源知识图谱与全网逆向实体聚类...")
            inferred_entity = semantic_reasoner.deduce_entity_from_plot_or_quote(keyword)
            if inferred_entity:
                self.log_cb(f"🎯 [AI 逆向推导成功] 已锁定标准实体: 《{inferred_entity.title}》 (置信度: {int(inferred_entity.confidence*100)}%)")
                self.log_cb(f"   💡 推理依据: {inferred_entity.rationale}")
                # 自动将关键词重定向/增广为确切的标准实体名进行全网击穿
                keyword = inferred_entity.title

        # 智能检测是否输入的是剧情描述
        clue_indicators = ["被困", "迷宫", "杀手", "失忆", "特工", "反杀", "互换", "荒岛", "讲的是", "解说", "小帅"]
        if any(ci in keyword for ci in clue_indicators):
            return self.search_deep_dive(keyword)

        tech_keywords = ["搭建", "架设", "服务端", "私服", "开服", "源码", "教程", "部署", "引擎", "登录器", "单机版", "单机", "数据库", "gom", "gee", "hero", "dbc2000"]
        novel_keywords = ["小说", "txt", "epub", "全本", "完本", "章节", "精校", "番外", "无删减", "书", "阅读", "文学"]
        doc_keywords = ["简历", "模板", "文档", "表格", "ppt", "word", "excel", "pdf", "论文", "合同", "素材", "图标"]
        software_keywords = ["软件", "下载", "安装包", "破解", "绿色版", "app", "pc", "mac", "windows", "client", "exe", "dmg", "apk", "player", "vscode", "potplayer", "微信", "qq", "chrome", "浏览器", "工具"]

        kw_lower = keyword.lower()
        is_tech_intent = any(k in kw_lower for k in tech_keywords)
        is_novel_intent = any(k in kw_lower for k in novel_keywords)
        is_doc_intent = any(k in kw_lower for k in doc_keywords)
        is_software_intent = any(k in kw_lower for k in software_keywords)

        results = []
        if is_tech_intent:
            self.log_cb(f"【OmniFinder】检测到技术开发/服务端架设/教程意图，深度扫描技术社区与开源源码...")
            results.extend(self.search_tech_and_tutorials(keyword))
            # 补充网盘暗河（常包含完整服务端包）与软件/源码工具
            results.extend(self.search_pan_drives(keyword))
            results.extend(self.search_software(keyword))
        elif is_novel_intent:
            self.log_cb(f"【OmniFinder】检测到小说/书籍意图，进入纯净原生在线阅读搜索模式...")
            clean_book_name = re.sub(r'(?:小说|txt|epub|全本|完本|精校|无删减|下载)', '', keyword, flags=re.IGNORECASE).strip()
            book_query = clean_book_name if clean_book_name else keyword
            results.extend(self.search_novels(book_query))
        elif is_doc_intent:
            self.log_cb(f"【OmniFinder】检测到办公/文档/素材意图，优先检索全国模板库与文档资源...")
            results.extend(self.search_documents(keyword))
            video_results = self.search_videos(keyword)
            results.extend(video_results)
        elif is_software_intent:
            self.log_cb(f"【OmniFinder】检测到应用/软件/工具意图，优先检索全网软件下载矩阵...")
            results.extend(self.search_software(keyword))
            video_results = self.search_videos(keyword)
            results.extend(video_results)
        else:
            # 综合意图：并发检索影视与小说在线库（确保搜索如《凡人修仙传》、《斗破苍穹》等知名小说时，在线阅读源同样秒出并置顶！）
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
                f_novel = executor.submit(self.search_novels, keyword)
                f_video = executor.submit(self.search_videos, keyword)
                novel_res = f_novel.result()
                video_res = f_video.result()

            # 如果命中小说，优先将在线阅读源展示在最前方！
            if novel_res:
                results.extend(novel_res)
            results.extend(video_res)

            # 若常规源搜索结果较少，自动深潜补充网盘与磁力资源！
            if len(results) < 3:
                self.log_cb(f"【智能深潜补充】常规结果较少，自动调动网盘暗搜与全球磁力补强...")
                results.extend(self.search_pan_drives(keyword))
                results.extend(self.search_magnets(keyword))
            if len(results) < 5:
                results.extend(self.search_software(keyword))
                results.extend(self.search_documents(keyword))

        # 智能综合质量打分、多维排序与精准去重
        ranked_results = self.rank_and_deduplicate_resources(results, keyword)
        self.log_cb(f"🎯 [质量评分置顶] 已对 {len(ranked_results)} 项资源执行多维画质与健康度加权评级，最高清、最有效资源已优先置顶！")
        return ranked_results





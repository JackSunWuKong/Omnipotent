"""
全网智能资源聚合搜索引擎（连接池复用 + 熔断缓存 + 全能意图融合 + GitHub 开源检索）
"""

import re
import sys
import urllib.parse
from urllib.parse import quote, urljoin, urlparse
import concurrent.futures

from semantic_reasoner import semantic_reasoner
from http_client import (
    DEFAULT_HEADERS,
    decode_html_bytes,
    make_soup,
    fetch_with_retry,
    search_cache,
    TTLCache,
)

VIDEO_SEARCH_APIS = [
    {"name": "魔都极速源", "url": "https://caiji.moduapi.cc/api.php/provide/vod/?ac=videolist&wd="},
    {"name": "IKUN开放源", "url": "https://ikunzyapi.com/api.php/provide/vod/?ac=videolist&wd="},
    {"name": "360资源", "url": "https://360zy.com/api.php/provide/vod/?ac=videolist&wd="},
    {"name": "豪华资源", "url": "https://hhzyapi.com/api.php/provide/vod/?ac=videolist&wd="},
    {"name": "速播资源", "url": "https://subocaiji.com/api.php/provide/vod/?ac=videolist&wd="},
    {"name": "暴风资源", "url": "https://bfzyapi.com/api.php/provide/vod/?ac=videolist&wd="},
    {"name": "虎牙资源", "url": "https://www.huyaapi.com/api.php/provide/vod/?ac=videolist&wd="},
    {"name": "百度资源", "url": "https://api.apibdzy.com/api.php/provide/vod/?ac=videolist&wd="},
    {"name": "红牛资源", "url": "https://www.hongniuzy2.com/api.php/provide/vod/?ac=videolist&wd="},
    {"name": "光速资源", "url": "https://api.guangsuapi.com/api.php/provide/vod/?ac=videolist&wd="},
]

_CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_to_int(text: str) -> int:
    if text.isdigit():
        return int(text)
    total = 0
    unit = 1
    units = {"十": 10, "百": 100, "千": 1000, "万": 10000}
    cur = 0
    for ch in text:
        if ch in _CN_NUM:
            cur = _CN_NUM[ch]
        elif ch in units:
            u = units[ch]
            if cur == 0 and u == 10:
                cur = 1
            total += cur * u
            cur = 0
            unit = u
    total += cur
    return total if total > 0 else 999999


class ResourceSearcher:
    def __init__(self, log_cb=print):
        self.log_cb = log_cb
        self.headers = DEFAULT_HEADERS.copy()

    @staticmethod
    def rank_and_deduplicate_resources(results: list, keyword: str) -> list:
        """全网资源智能健康度与质量评分引擎：URL去重 + 多维相关性评分 + 前列流媒体并发测活"""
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

            if kw_clean and kw_clean in lbl:
                score += 80.0
                if f"《{kw_clean}》" in lbl or lbl.startswith(kw_clean):
                    score += 40.0
            else:
                words = [w for w in kw_clean.split() if len(w) >= 2]
                if words and any(w in lbl for w in words):
                    score += 30.0

            if cat == "novel" and item.get("sub_category") == "novel_online":
                score += 70.0
            elif cat == "video_stream":
                score += 50.0
            elif cat == "software":
                score += 45.0
                if ext in ("dmg", "exe", "pkg"):
                    score += 25.0
                elif ext in ("zip", "rar", "7z"):
                    score += 20.0
            elif cat == "pan_drive":
                score += 35.0
                if item.get("pwd"):
                    score += 5.0
            elif cat == "magnet":
                score += 30.0

            if item.get("source_engine") in ("技术教程/开源社区", "GitHub 开源库"):
                score += 40.0
                if any(k in lbl for k in ["教程", "搭建", "架设", "服务端", "源码", "单机", "github"]):
                    score += 30.0

            for tag in ["4k", "2160p", "1080p", "蓝光", "超清", "原画", "remux", "bdrip", "hdrip", "精校", "无删减", "全本", "纯净版"]:
                if tag in lbl:
                    score += 20.0

            for jt in ["枪版", "tc版", "ts版", "清晰度低", "有水印", "赌博", "下注", "预览版", "样章", "残本"]:
                if jt in lbl:
                    score -= 80.0

            return score

        unique_results.sort(key=calculate_score, reverse=True)

        # 对前列真实流媒体地址并发测活（排除 ext=="web" 网页卡片）
        top_stream_indices = [
            i for i, r in enumerate(unique_results[:30])
            if r.get("category") == "video_stream" and r.get("ext") != "web"
        ]
        if top_stream_indices and not sys.is_finalizing():
            def probe_stream_alive(idx):
                item = unique_results[idx]
                u = item.get("url", "")
                try:
                    r = fetch_with_retry(u, method="HEAD", timeout=1.8, retries=0)
                    if r is None:
                        return idx, True
                    if r.status_code == 200:
                        return idx, True
                    if r.status_code in (403, 404, 500, 502, 503):
                        return idx, False
                    r_get = fetch_with_retry(u, method="GET", headers={"Range": "bytes=0-256"}, timeout=1.8, retries=0)
                    if r_get is None:
                        return idx, True
                    is_ok = r_get.status_code in (200, 206) and "<html" not in r_get.text[:200].lower()
                    return idx, is_ok
                except Exception:
                    return idx, True

            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(12, len(top_stream_indices))) as executor:
                    futs = [executor.submit(probe_stream_alive, idx) for idx in top_stream_indices]
                    dead_indices = set()
                    for f in concurrent.futures.as_completed(futs):
                        idx, is_alive = f.result()
                        if not is_alive:
                            dead_indices.add(idx)
            except RuntimeError:
                dead_indices = set()

            if dead_indices:
                live_items = [item for i, item in enumerate(unique_results) if i not in dead_indices]
                dead_items = []
                for i in sorted(dead_indices):
                    d = dict(unique_results[i])
                    d["label"] = d.get("label", "") + " [⚠️源站或已下线]"
                    dead_items.append(d)
                unique_results = live_items + dead_items

        return unique_results

    def resolve_multilingual_aliases(self, keyword: str):
        """中英文片名智能互译与别名扩展"""
        if any("\u4e00" <= char <= "\u9fa5" for char in keyword):
            return [keyword]

        candidates = [keyword]
        try:
            r = fetch_with_retry(f"https://movie.douban.com/j/subject_suggest?q={quote(keyword)}", timeout=2.5, circuit_key="douban_suggest")
            if r and r.status_code == 200:
                for item in r.json():
                    t = item.get("title")
                    if t and any("\u4e00" <= ch <= "\u9fa5" for ch in t):
                        clean = t.split()[0].replace("·", "")
                        if clean and clean not in candidates:
                            candidates.append(clean)
        except Exception:
            pass

        try:
            for term in (keyword, f"{keyword} (film)"):
                wiki_url = f"https://en.wikipedia.org/w/api.php?action=query&prop=langlinks&titles={quote(term)}&lllang=zh&format=json"
                r = fetch_with_retry(wiki_url, timeout=2.5, circuit_key="wiki_langlinks")
                if r and r.status_code == 200:
                    pages = r.json().get("query", {}).get("pages", {})
                    for p in pages.values():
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
                resp = fetch_with_retry(req_url, timeout=5.0, retries=1, circuit_key=name)
                if resp and resp.status_code == 200:
                    data = resp.json()
                    return name, data.get("list", [])
            except Exception:
                pass
            return name, []

        tasks = [(api, term) for term in search_terms for api in VIDEO_SEARCH_APIS]
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(20, len(tasks))) as executor:
            future_to_api = {executor.submit(fetch_api, api, term): api["name"] for api, term in tasks}
            for future in concurrent.futures.as_completed(future_to_api):
                api_name, items = future.result()
                if not items:
                    continue
                self.log_cb(f"[{api_name}] 成功匹配到 {len(items)} 个相关剧目与资源条目")
                for item in items:
                    vod_name = item.get("vod_name", "未知片名")
                    vod_remarks = item.get("vod_remarks", "")
                    vod_pic = item.get("vod_pic", "")
                    vod_play_url = item.get("vod_play_url", "")

                    for src in vod_play_url.split("$$$"):
                        for ep in src.split("#"):
                            if "$" in ep:
                                parts = ep.split("$")
                                ep_title = parts[0].strip()
                                stream_url = parts[1].strip()
                            else:
                                ep_title = "正片"
                                stream_url = ep.strip()

                            if not stream_url.startswith("http"):
                                continue

                            # 仅对无扩展名且不含 query 参数的 /play/xxxx 路径做规范化补全，防止破坏 ?id=123
                            parsed_u = urlparse(stream_url)
                            if "/play/" in parsed_u.path and not parsed_u.query and not parsed_u.path.lower().endswith((".m3u8", ".mp4", ".flv", ".webm")):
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
                                "ep_title": ep_title,
                                "preview_img": vod_pic,
                            })

        self.log_cb(f"全网多节点聚合搜索完毕！共检索出 {len(results)} 条影视资源。")
        return results

    def search_documents(self, keyword: str):
        self.log_cb(f"正在全网开放文档与素材库中检索: 《{keyword}》...")
        results = []
        seen_urls = set()

        try:
            chinaz_url = f"https://aspx.sc.chinaz.com/query.aspx?keyword={quote(keyword)}&classID=864"
            r = fetch_with_retry(chinaz_url, timeout=5.0, circuit_key="chinaz_doc")
            if r and r.status_code == 200:
                soup = make_soup(decode_html_bytes(r.content, r.headers))
                boxes = soup.find_all("div", class_="box")
                self.log_cb(f"[办公素材库] 匹配到 {len(boxes)} 个相关模板条目")

                detail_tasks = []
                for box in boxes[:15]:
                    a = box.find("a")
                    if a and a.get("href"):
                        href = urljoin(chinaz_url, a["href"].strip())
                        img_tag = box.find("img")
                        preview_img = ""
                        if img_tag:
                            isrc = img_tag.get("src") or img_tag.get("data-original") or ""
                            if isrc:
                                preview_img = urljoin(chinaz_url, isrc)
                        title = a.get_text().strip() or (img_tag.get("alt", "") if img_tag else "模板文件")
                        detail_tasks.append((title, href, preview_img))

                def fetch_doc_download_link(task):
                    doc_title, doc_url, p_img = task
                    try:
                        sub_r = fetch_with_retry(doc_url, timeout=4.0, circuit_key="chinaz_doc")
                        if not sub_r or sub_r.status_code != 200:
                            return doc_title, None, doc_url, p_img
                        sub_soup = make_soup(decode_html_bytes(sub_r.content, sub_r.headers))
                        for img in sub_soup.find_all("img"):
                            src = img.get("src") or ""
                            if "pic" in src and "jianli" in src:
                                p_img = urljoin(doc_url, src)
                                break

                        for link in sub_soup.find_all("a", href=True):
                            full_h = urljoin(doc_url, link["href"].strip())
                            if urlparse(full_h).path.lower().endswith((".rar", ".zip", ".doc", ".docx", ".pdf")):
                                return doc_title, full_h, doc_url, p_img
                    except Exception:
                        pass
                    return doc_title, None, doc_url, p_img

                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                    futs = [ex.submit(fetch_doc_download_link, t) for t in detail_tasks]
                    for f in concurrent.futures.as_completed(futs):
                        title, dl_url, page_ref, p_img = f.result()
                        if dl_url and dl_url not in seen_urls:
                            seen_urls.add(dl_url)
                            ext = urlparse(dl_url).path.split(".")[-1].lower()
                            results.append({
                                "url": dl_url,
                                "category": "document",
                                "ext": ext,
                                "size": 0,
                                "label": f"📄 《{title}》 (可编辑Word/附件包)",
                                "source_engine": "全网办公素材库",
                                "referer": page_ref,
                                "preview_img": p_img,
                            })
        except Exception as e:
            self.log_cb(f"[文档搜索提示] 素材库扫描: {e}")

        try:
            bing_url = f"https://cn.bing.com/search?q={quote(keyword + ' 免费下载 docx OR doc OR 模板')}"
            r = fetch_with_retry(bing_url, timeout=5.0, circuit_key="bing_cn")
            if r and r.status_code == 200:
                soup = make_soup(decode_html_bytes(r.content, r.headers))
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
                                "referer": "",
                            })
        except Exception as e:
            self.log_cb(f"[文档搜索提示] 全网文档源: {e}")

        self.log_cb(f"全网文档检索完毕！共捕获到 {len(results)} 个模板与文档资源。")
        return results

    def search_github_repos(self, keyword: str, category: str = "software"):
        """GitHub 开源仓库与 Release 检索通道（结构化 JSON API，稳定高质）"""
        results = []
        try:
            api_url = f"https://api.github.com/search/repositories?q={quote(keyword)}&sort=stars&order=desc&per_page=8"
            r = fetch_with_retry(
                api_url,
                headers={"Accept": "application/vnd.github+json"},
                timeout=4.5,
                retries=0,
                circuit_key="github_api",
            )
            if r and r.status_code == 200:
                for repo in r.json().get("items", []):
                    html_url = repo.get("html_url", "")
                    full_name = repo.get("full_name", "")
                    stars = repo.get("stargazers_count", 0)
                    desc = (repo.get("description") or "").strip()
                    if not html_url:
                        continue
                    zip_url = f"{html_url}/archive/refs/heads/{repo.get('default_branch', 'main')}.zip"
                    results.append({
                        "url": zip_url if category == "software" else html_url,
                        "category": "software" if category == "software" else "document",
                        "ext": "zip" if category == "software" else "html",
                        "size": 0,
                        "label": f"🐙 [GitHub ★{stars}] {full_name}" + (f" - {desc[:45]}" if desc else ""),
                        "source_engine": "GitHub 开源库",
                        "referer": html_url,
                    })
        except Exception:
            pass
        return results

    def search_tech_and_tutorials(self, keyword: str):
        """全网技术教程、服务端架设与 GitHub 开源源码检索"""
        self.log_cb(f"正在全网技术社区与开源仓库中深度挖掘: 《{keyword}》...")
        results = []
        seen_urls = set()
        queries = [f"{keyword} 教程 源码", f"{keyword} 服务端 架设 步骤", f"{keyword} 单机 部署"]

        def fetch_so_tech(q_term):
            items = []
            try:
                url = f"https://www.so.com/s?q={quote(q_term)}"
                r = fetch_with_retry(url, timeout=5.0, circuit_key="so_search")
                if r and r.status_code == 200:
                    soup = make_soup(decode_html_bytes(r.content, r.headers))
                    for li in soup.find_all("li", class_="res-list")[:8]:
                        h3 = li.find("h3")
                        if not h3 or not h3.find("a"):
                            continue
                        a = h3.find("a")
                        link = a.get("data-mdurl") or a.get("href")
                        if not link or not link.startswith("http"):
                            continue
                        if any(bad in link for bad in ["360kan.com", "image.so.com", "m.so.com/jump"]):
                            continue

                        title = a.get_text().strip()
                        p = li.find("p", class_="res-desc") or li.find("div", class_="res-rich")
                        desc = p.get_text().strip() if p else ""
                        is_code = any(k in title.lower() or k in desc.lower() for k in ["源码", "代码", "delphi", "github", "下载", "服务端", "引擎", "补丁", "登录器"])
                        items.append({
                            "url": link,
                            "category": "software" if is_code else "document",
                            "ext": "zip" if is_code else "html",
                            "size": 0,
                            "label": f"{'💾' if is_code else '📖'} 《{title}》 [{'源码/服务端' if is_code else '搭建教程'}]",
                            "source_engine": "技术教程/开源社区",
                            "referer": "",
                            "desc": desc[:120],
                        })
            except Exception:
                pass
            return items

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            futs = [executor.submit(fetch_so_tech, q) for q in queries]
            gh_fut = executor.submit(self.search_github_repos, keyword, "tech")
            for f in concurrent.futures.as_completed(futs):
                for item in f.result():
                    u = item.get("url")
                    if u and u not in seen_urls:
                        seen_urls.add(u)
                        results.append(item)
            for item in gh_fut.result():
                u = item.get("url")
                if u and u not in seen_urls:
                    seen_urls.add(u)
                    results.append(item)

        self.log_cb(f"技术教程与服务端库检索完毕！共捕获到 {len(results)} 条教程与源码资源。")
        return results

    def search_software(self, keyword: str):
        self.log_cb(f"正在全网软件应用与开源发行库中检索: 《{keyword}》...")
        results = []
        seen_urls = set()

        def fetch_bing_soft():
            items = []
            try:
                query = f"{keyword} 官方下载 官网最新版 OR exe OR dmg OR pkg"
                r = fetch_with_retry(f"https://cn.bing.com/search?q={quote(query)}", timeout=5.0, circuit_key="bing_cn")
                if r and r.status_code == 200:
                    soup = make_soup(decode_html_bytes(r.content, r.headers))
                    for li in soup.find_all("li", class_="b_algo")[:10]:
                        h2 = li.find("h2")
                        if h2 and h2.find("a"):
                            a = h2.find("a")
                            title = a.get_text().strip()
                            link = a["href"]
                            if link.startswith("http"):
                                ext = "exe"
                                low = link.lower()
                                for cand_ext in ("dmg", "pkg", "apk", "zip"):
                                    if f".{cand_ext}" in low:
                                        ext = cand_ext
                                        break
                                items.append({
                                    "url": link,
                                    "category": "software",
                                    "ext": ext,
                                    "size": 0,
                                    "label": f"💻 《{title}》 (软件安装/官方下载通道)",
                                    "source_engine": "全网软件矩阵源",
                                    "referer": "",
                                })
            except Exception:
                pass
            return items

        def fetch_cr173():
            items = []
            try:
                r = fetch_with_retry(f"https://so.cr173.com/?k={quote(keyword)}", timeout=5.0, circuit_key="cr173")
                if r and r.status_code == 200:
                    soup = make_soup(decode_html_bytes(r.content, r.headers))
                    soft_links = []
                    for a in soup.find_all("a", href=True):
                        h = a["href"]
                        t = a.get_text().strip()
                        if "/soft/" in h and len(t) > 2:
                            full_url = urljoin("https://www.cr173.com/", h)
                            soft_links.append((t, full_url))

                    for title, s_url in soft_links[:5]:
                        sub_r = fetch_with_retry(s_url, timeout=3.0, circuit_key="cr173")
                        if not sub_r or sub_r.status_code != 200:
                            continue
                        sub_soup = make_soup(decode_html_bytes(sub_r.content, sub_r.headers))
                        for da in sub_soup.find_all("a", href=True):
                            dh = urljoin(s_url, da["href"].strip())
                            if any(dh.lower().endswith(x) or (x in dh.lower() and "down" in dh.lower()) for x in [".exe", ".zip", ".rar", ".dmg"]):
                                if dh.startswith("http"):
                                    items.append({
                                        "url": dh,
                                        "category": "software",
                                        "ext": urlparse(dh).path.split(".")[-1].lower() or "exe",
                                        "size": 0,
                                        "label": f"💾 《{title}》 绿色直下包",
                                        "source_engine": "开放应用镜像源",
                                        "referer": s_url,
                                    })
                                    break
            except Exception:
                pass
            return items

        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
            f_bing = ex.submit(fetch_bing_soft)
            f_cr = ex.submit(fetch_cr173)
            f_gh = ex.submit(self.search_github_repos, keyword, "software")
            for fut in (f_gh, f_cr, f_bing):
                for item in fut.result():
                    if item["url"] not in seen_urls:
                        seen_urls.add(item["url"])
                        results.append(item)

        self.log_cb(f"全网软件检索完毕！共捕获到 {len(results)} 个软件下载入口。")
        return results

    def reverse_plot_lookup(self, text: str):
        clue_indicators = ["被困", "迷宫", "杀手", "失忆", "特工", "反杀", "互换", "荒岛", "电影", "剧情", "讲的是", "解说", "小帅", "大壮", "发现自己", "穿越", "外星人", "末日"]
        is_clue = any(ci in text for ci in clue_indicators) or (len(text) > 8 and " " in text)
        if not is_clue:
            return []

        cands = {}
        try:
            r = fetch_with_retry(f"https://www.so.com/s?q={quote(text + ' 电影')}", timeout=4.0, circuit_key="so_search")
            if r and r.status_code == 200:
                soup = make_soup(decode_html_bytes(r.content, r.headers))
                raw_text = soup.get_text()
                for m in re.findall(r"《([^》]+)》", raw_text):
                    m = m.strip()
                    if 1 < len(m) <= 12 and not any(bad in m for bad in ["视频", "全集", "高清", "预告", "剧情", "频道", "正片"]):
                        cands[m] = cands.get(m, 0) + 1
        except Exception:
            pass

        return [k for k, _ in sorted(cands.items(), key=lambda x: x[1], reverse=True)[:3]]

    def search_pan_drives(self, keyword: str):
        search_terms = self.resolve_multilingual_aliases(keyword)
        query_kw = search_terms[1] if len(search_terms) > 1 else keyword
        self.log_cb(f"正在全网网盘暗河索引池 (夸克 / 百度) 中深潜检索: 《{query_kw}》...")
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
                r = fetch_with_retry(f"https://www.so.com/s?q={quote(query_kw + ' ' + p_conf['query_ext'])}", timeout=5.0, circuit_key="so_search")
                if r and r.status_code == 200:
                    soup = make_soup(decode_html_bytes(r.content, r.headers))
                    for li in soup.find_all("li", class_="res-list")[:10]:
                        t_text = li.get_text()
                        h3 = li.find("h3")
                        title_clean = " ".join((h3.get_text().strip() if h3 else query_kw).split())
                        if dom == "pan.quark.cn":
                            links = re.findall(r"https?://pan\.quark\.cn/s/[a-zA-Z0-9]+", t_text)
                        else:
                            links = re.findall(r"https?://pan\.baidu\.com/s/[a-zA-Z0-9_\-]+", t_text)
                        pwd_match = re.search(r"(?:提取码|密码|pwd)[:：\s]*([a-zA-Z0-9]{4})", t_text, re.IGNORECASE)
                        pwd = pwd_match.group(1) if pwd_match else ""
                        for lk in links:
                            if lk not in seen:
                                seen.add(lk)
                                full_pan_url = f"{lk}?pwd={pwd}" if pwd and "pwd=" not in lk else lk
                                items.append({
                                    "url": full_pan_url,
                                    "category": "pan_drive",
                                    "ext": "pan",
                                    "size": 0,
                                    "label": f"☁️ 《{title_clean[:45]}》 [{plat}] {f'(提取码: {pwd})' if pwd else '(免密直存)'}",
                                    "source_engine": plat,
                                    "pwd": pwd,
                                    "referer": "",
                                })
            except Exception:
                pass
            return items

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(pan_configs)) as executor:
            for f in concurrent.futures.as_completed([executor.submit(fetch_pan, pc) for pc in pan_configs]):
                results.extend(f.result())

        self.log_cb(f"网盘暗搜检索完毕！共捕获到 {len(results)} 条网盘转存资源。")
        return results

    def search_magnets(self, keyword: str):
        self.log_cb(f"正在向全球去中心化 DHT 磁力网络发起嗅探: 《{keyword}》...")
        results = []
        seen = set()
        search_terms = self.resolve_multilingual_aliases(keyword)

        def fetch_btdig(term):
            items = []
            try:
                r = fetch_with_retry(f"https://btdig.com/search?q={quote(term)}", timeout=6.0, circuit_key="btdig")
                if r and r.status_code == 200:
                    soup = make_soup(decode_html_bytes(r.content, r.headers))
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
                                "referer": "",
                            })
            except Exception:
                pass
            return items

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(3, len(search_terms))) as ex:
            for f in concurrent.futures.as_completed([ex.submit(fetch_btdig, st) for st in search_terms[:2]]):
                results.extend(f.result())

        self.log_cb(f"全球 DHT 磁力网络嗅探完毕！共捕获到 {len(results)} 条高清/原盘磁力。")
        return results

    def search_deep_dive(self, keyword: str):
        self.log_cb(f"🌊 【全网深潜模式启动】正在开启水下冰山资源穿透: 《{keyword}》...")
        plot_cands = self.reverse_plot_lookup(keyword)
        if plot_cands:
            self.log_cb(f"🎯 【剧情逆向溯源】已锁定候选片名: {', '.join([f'《{c}》' for c in plot_cands])}")

        all_results = []
        primary_term = plot_cands[0] if plot_cands else keyword

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
            f_video = ex.submit(self.search_videos, primary_term)
            f_pan = ex.submit(self.search_pan_drives, primary_term)
            f_mag = ex.submit(self.search_magnets, primary_term)
            f_extra_video = ex.submit(self.search_videos, keyword) if (plot_cands and keyword != primary_term) else None

            all_results.extend(f_video.result())
            if f_extra_video:
                all_results.extend(f_extra_video.result())
            all_results.extend(f_pan.result())
            all_results.extend(f_mag.result())

        self.log_cb(f"🌊 【全网深潜完毕】共挖掘出 {len(all_results)} 个全维可用资源！")
        return all_results

    def search_novels(self, keyword: str):
        self.log_cb(f"正在全网小说库与书库暗河中深度探索: 《{keyword}》...")
        results = []
        seen = set()

        def fetch_online_novel():
            items = []
            try:
                search_url = "http://www.8tsw.com/modules/article/search.php?searchkey=" + quote(keyword.encode("gbk", errors="ignore"))
                r = fetch_with_retry(search_url, timeout=6.0, circuit_key="8tsw")
                if r and r.status_code == 200:
                    content_text = decode_html_bytes(r.content, r.headers)
                    for m in re.finditer(r'<tr id=["\']nr["\']>(.*?)</tr>', content_text, re.DOTALL):
                        row = m.group(1)
                        b_match = re.search(r'<a\s+href=["\']([^"\']+)["\'][^>]*>([^<]+)</a>', row)
                        if not b_match:
                            continue
                        b_url = urljoin("http://www.8tsw.com/", b_match.group(1))
                        b_title = b_match.group(2).strip()
                        ch_matches = re.findall(r'<a\s+href=["\']([^"\']+)["\'][^>]*>([^<]+)</a>', row)
                        latest_ch = ch_matches[1][1].strip() if len(ch_matches) > 1 else "全本连载"
                        tds = re.findall(r"<td[^>]*>(.*?)</td>", row, re.DOTALL)
                        author = re.sub(r"<[^>]+>", "", tds[2]).strip() if len(tds) > 2 else "未知作者"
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
                                "referer": b_url,
                            })
            except Exception:
                pass

            try:
                for q_tpl in (f"{keyword} 136书屋 在线阅读", f"{keyword} 笔趣阁 在线阅读", f"《{keyword}》 目录 章节"):
                    r = fetch_with_retry(f"https://www.so.com/s?q={quote(q_tpl)}", timeout=5.0, circuit_key="so_search")
                    if r and r.status_code == 200:
                        soup = make_soup(decode_html_bytes(r.content, r.headers))
                        for li in soup.find_all("li", class_="res-list")[:8]:
                            h3 = li.find("h3")
                            a = h3.find("a") if h3 else None
                            if not a:
                                continue
                            raw_title = h3.get_text().strip()
                            raw_url = a.get("data-mdurl") or a.get("href")
                            if not raw_url or not raw_url.startswith("http"):
                                continue
                            if any(bad in raw_url for bad in ["so.com", "baidu.com", "zhihu.com", "tieba", "douban", "bilibili"]):
                                continue
                            if "136book.com" in raw_url:
                                m_book = re.search(r"(https?://www\.136book\.com/[a-zA-Z0-9_\-]+/)", raw_url)
                                cat_url = m_book.group(1) if m_book else raw_url
                                if cat_url not in seen:
                                    seen.add(cat_url)
                                    author_m = re.search(r"-([^-]+)-.*?(?:在线阅读|txt)", raw_title)
                                    author = author_m.group(1).strip() if author_m else "经典作家"
                                    items.append({
                                        "url": cat_url,
                                        "category": "novel",
                                        "sub_category": "novel_online",
                                        "ext": "txt",
                                        "size": 0,
                                        "label": f"📖 《{keyword}》 (作者: {author}) [全本目录完备] [在线秒读/目录完整]",
                                        "source_engine": "136书库在线源",
                                        "referer": cat_url,
                                    })
                    if items:
                        break
            except Exception:
                pass
            return items

        online_res = fetch_online_novel()
        kw_clean = keyword.strip()
        online_res.sort(key=lambda it: 0 if f"《{kw_clean}》" in it.get("label", "") else (1 if kw_clean in it.get("label", "") else 2))
        results.extend(online_res)
        self.log_cb(f"小说资源深度探索完毕！共捕获到 {len(results)} 部纯净在线全本书籍。")
        return results

    @staticmethod
    def fetch_novel_chapters(book_url: str):
        """获取小说章节目录（复用连接池、编码自动识别、按 URL 去重、支持中文数字章节排序）"""
        chapters = []
        seen_urls = set()

        for _ in range(3):
            try:
                r = fetch_with_retry(book_url, timeout=6.0, retries=0)
                if r and r.status_code == 200 and len(r.content) > 500:
                    text = decode_html_bytes(r.content, r.headers)
                    raw_chapters = re.findall(r'<dd[^>]*>\s*<a\s+href=[\'"]([^\'"]+)[\'"][^>]*>([^<]+)</a>', text)
                    for rel_url, title in raw_chapters:
                        full_ch_url = urljoin(book_url, rel_url.strip())
                        if full_ch_url not in seen_urls:
                            seen_urls.add(full_ch_url)
                            chapters.append({"title": title.strip(), "url": full_ch_url})

                    if not chapters:
                        soup = make_soup(text)
                        for a in soup.find_all("a"):
                            href = (a.get("href") or "").strip()
                            t = a.get_text().strip()
                            if not href or href.startswith("javascript:") or href == "#":
                                continue
                            if re.search(r"第\s*\d+\s*[章节卷回]|序言|前言|楔子|尾声|后记|番外|第[一二两三四五六七八九十百千万]+[章节卷回]", t):
                                full_ch_url = urljoin(book_url, href)
                                if full_ch_url not in seen_urls:
                                    seen_urls.add(full_ch_url)
                                    chapters.append({"title": t, "url": full_ch_url})

                    if chapters:
                        if "136book.com" in book_url:
                            def get_ch_num(item):
                                m = re.search(r"第(\d+|[一二两三四五六七八九十百千万]+)章", item["title"])
                                return _cn_to_int(m.group(1)) if m else 999999
                            chapters.sort(key=get_ch_num)
                        break
            except Exception:
                pass
        return chapters

    @staticmethod
    def fetch_chapter_content(chapter_url: str):
        """抓取章节正文内容（复用连接池 + 修复英文单词末尾 'r' 误截断）"""
        for _ in range(3):
            try:
                r = fetch_with_retry(chapter_url, timeout=6.0, retries=0)
                if r and r.status_code == 200:
                    text = decode_html_bytes(r.content, r.headers)
                    title_match = re.search(r"<h1>([^<]+)</h1>", text)
                    ch_title = title_match.group(1).strip() if title_match else ""

                    soup = make_soup(text)
                    content_div = soup.find("div", id="content") or soup.find("div", class_="content") or soup.find("div", id="chaptercontent")
                    if not content_div:
                        for d in soup.find_all("div"):
                            if len(d.get_text()) > 300:
                                content_div = d
                                break

                    if content_div:
                        raw_body = content_div.get_text("\n")
                        formatted_lines = []
                        for line in raw_body.split("\n"):
                            l = line.strip()
                            # 仅剥离紧贴中文/中文标点末尾残留的乱码字符 'r'，绝不截断 server/chapter 等英文词
                            l = re.sub(r"(?<=[\u4e00-\u9fa5。！？，”’》）])r$", "", l).strip()
                            if l and not any(ad in l for ad in ["请记住本书首发域名", "手机版阅读网址", "本章未完，请点击下一页"]):
                                formatted_lines.append("    " + l)
                        return ch_title, "\n\n".join(formatted_lines)
            except Exception:
                pass
        return "", "正文加载失败，请检查网络或点击重新加载。"

    def search_all(self, keyword: str, deep_dive: bool = False, category_hint: str = None):
        """
        全能全景搜索（修复 deep_dive 默认短路 bug）：
        - 优先尊重显式 category_hint 与关键词领域意图
        - deep_dive=True 时在当前意图基础上追加网盘暗搜 + DHT 磁力 + 剧情逆向扩展
        - 所有分支统一经过 rank_and_deduplicate_resources 去重、质量打分与测活，并支持 TTL 缓存
        """
        cache_key = TTLCache.make_key("search_all", keyword.strip().lower(), bool(deep_dive), category_hint or "")
        cached = search_cache.get(cache_key)
        if cached is not None:
            self.log_cb(f"⚡ [极速缓存命中] 已直接返回《{keyword}》的最近聚合结果 ({len(cached)} 条)！")
            return [dict(item) for item in cached]

        eff_keyword = keyword
        # 0. 智能语义意图与台词/剧情逆向推导（不限 deep_dive，全局生效）
        if not category_hint and semantic_reasoner.is_natural_language_query(keyword):
            self.log_cb("🧠 [AI 智能意图推理] 检测到模糊剧情/台词/自然语言描述，正在进行多源逆向实体聚类...")
            inferred_entity = semantic_reasoner.deduce_entity_from_plot_or_quote(keyword)
            if inferred_entity:
                self.log_cb(f"🎯 [AI 逆向推导成功] 已锁定标准实体: 《{inferred_entity.title}》 (置信度: {int(inferred_entity.confidence * 100)}%)")
                self.log_cb(f"   💡 推理依据: {inferred_entity.rationale}")
                eff_keyword = inferred_entity.title

        results = []

        # 1. 显式分类定向模式（即使开启 deep_dive 也不再被屏蔽）
        if category_hint == "novel":
            self.log_cb("【OmniFinder】已定向进入小说全本模式，检索在线秒读全本书籍...")
            clean_book = re.sub(r"(?:小说|txt|epub|全本|完本|精校|无删减|下载)", "", eff_keyword, flags=re.IGNORECASE).strip() or eff_keyword
            results.extend(self.search_novels(clean_book))
            if deep_dive:
                results.extend(self.search_pan_drives(f"{clean_book} txt"))
        elif category_hint == "document":
            self.log_cb("【OmniFinder】已定向进入办公文档/模板模式，检索文档素材与模板库...")
            results.extend(self.search_documents(eff_keyword))
            if deep_dive:
                results.extend(self.search_pan_drives(eff_keyword))
        elif category_hint == "software":
            self.log_cb("【OmniFinder】已定向进入软件应用模式，检索应用安装包与开源仓库...")
            results.extend(self.search_software(eff_keyword))
            if deep_dive:
                results.extend(self.search_pan_drives(eff_keyword))
        elif category_hint in ("tech", "tutorial"):
            self.log_cb("【OmniFinder】已定向进入技术/架设教程模式，检索开发部署与源码工具...")
            results.extend(self.search_tech_and_tutorials(eff_keyword))
            if deep_dive:
                results.extend(self.search_pan_drives(eff_keyword))
        elif category_hint == "video":
            self.log_cb("【OmniFinder】已定向进入影视流媒体模式，检索可播放视频源...")
            if deep_dive:
                results.extend(self.search_deep_dive(eff_keyword))
            else:
                results.extend(self.search_videos(eff_keyword))
        else:
            # 2. 自动领域意图识别
            tech_keywords = ["搭建", "架设", "服务端", "私服", "开服", "源码", "教程", "部署", "引擎", "登录器", "单机版", "单机", "数据库", "gom", "gee", "hero", "dbc2000"]
            novel_keywords = ["小说", "txt", "epub", "全本", "完本", "章节", "精校", "番外", "无删减", "阅读", "文学"]
            doc_keywords = ["简历", "模板", "文档", "表格", "ppt", "word", "excel", "pdf", "论文", "合同", "素材", "图标"]
            software_keywords = ["软件", "下载", "安装包", "破解", "绿色版", "app", "pc", "mac", "windows", "client", "exe", "dmg", "apk", "player", "vscode", "potplayer", "微信", "qq", "chrome", "浏览器", "工具"]
            clue_indicators = ["被困", "迷宫", "杀手", "失忆", "特工", "反杀", "互换", "荒岛", "讲的是", "解说", "小帅"]

            kw_lower = eff_keyword.lower()
            if any(ci in eff_keyword for ci in clue_indicators):
                results.extend(self.search_deep_dive(eff_keyword))
            elif any(k in kw_lower for k in tech_keywords):
                self.log_cb("【OmniFinder】检测到技术开发/服务端架设意图，深度扫描技术社区与开源源码...")
                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
                    f1 = ex.submit(self.search_tech_and_tutorials, eff_keyword)
                    f2 = ex.submit(self.search_pan_drives, eff_keyword)
                    f3 = ex.submit(self.search_software, eff_keyword)
                    results.extend(f1.result())
                    results.extend(f2.result())
                    results.extend(f3.result())
            elif any(k in kw_lower for k in novel_keywords):
                self.log_cb("【OmniFinder】检测到小说/书籍意图，进入纯净原生在线阅读搜索模式...")
                clean_book = re.sub(r"(?:小说|txt|epub|全本|完本|精校|无删减|下载)", "", eff_keyword, flags=re.IGNORECASE).strip() or eff_keyword
                results.extend(self.search_novels(clean_book))
                if deep_dive:
                    results.extend(self.search_pan_drives(f"{clean_book} txt"))
            elif any(k in kw_lower for k in doc_keywords):
                self.log_cb("【OmniFinder】检测到办公/文档/素材意图，优先检索模板库与文档资源...")
                results.extend(self.search_documents(eff_keyword))
                if deep_dive:
                    results.extend(self.search_pan_drives(eff_keyword))
            elif any(k in kw_lower for k in software_keywords):
                self.log_cb("【OmniFinder】检测到应用/软件/工具意图，优先检索软件下载与开源仓库...")
                results.extend(self.search_software(eff_keyword))
                if deep_dive:
                    results.extend(self.search_pan_drives(eff_keyword))
            else:
                # 综合意图：并发检索小说 + 影视；开启深潜时同步并发检索网盘与 DHT 磁力
                workers = 4 if deep_dive else 2
                with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
                    f_novel = executor.submit(self.search_novels, eff_keyword)
                    f_video = executor.submit(self.search_videos, eff_keyword)
                    f_pan = executor.submit(self.search_pan_drives, eff_keyword) if deep_dive else None
                    f_mag = executor.submit(self.search_magnets, eff_keyword) if deep_dive else None

                    novel_res = f_novel.result()
                    if novel_res:
                        results.extend(novel_res)
                    results.extend(f_video.result())
                    if f_pan:
                        results.extend(f_pan.result())
                    if f_mag:
                        results.extend(f_mag.result())

                if not deep_dive and len(results) < 3:
                    self.log_cb("【智能深潜补充】常规结果较少，自动调动网盘暗搜与全球磁力补强...")
                    results.extend(self.search_pan_drives(eff_keyword))
                    results.extend(self.search_magnets(eff_keyword))
                if len(results) < 5:
                    results.extend(self.search_software(eff_keyword))
                    results.extend(self.search_documents(eff_keyword))

        ranked_results = self.rank_and_deduplicate_resources(results, eff_keyword)
        self.log_cb(f"🎯 [质量评分置顶] 已对 {len(ranked_results)} 项资源执行多维画质与健康度加权评级，最优资源已置顶！")
        if ranked_results:
            search_cache.set(cache_key, [dict(item) for item in ranked_results])
        return ranked_results

"""
autonomous_agent.py - 通用网页元素语义打分与资源穿透引擎 (Heuristic Web Element Scorer)
"""

import re
from urllib.parse import urljoin, urlparse
from typing import List, Dict, Optional
from bs4 import Tag
from http_client import make_soup


class ElementCandidate:
    def __init__(self, tag: Tag, text: str, href: str, score: float, reasons: List[str]):
        self.tag = tag
        self.text = text
        self.href = href
        self.score = score
        self.reasons = reasons

    def to_dict(self):
        return {
            "text": self.text,
            "href": self.href,
            "score": round(self.score, 2),
            "reasons": self.reasons
        }


class AutonomousWebAgent:
    """自愈穿透智能体：语义降噪、真伪评分与虚假下载器一票否决"""

    POSITIVE_KEYWORDS = [
        "下载", "立即下载", "本地下载", "普通下载", "高速下载", "网盘下载",
        "夸克网盘", "百度网盘", "城通网盘", "123云盘", "迅雷下载", "磁力下载",
        "download", "direct download", "mirror", "installer", "setup",
        "dmg", "exe", "apk", "zip", "tar.gz", "pkg"
    ]

    DECEPTIVE_KEYWORDS = [
        "高速下载器", "安全下载器", "专用下载器", "普通下载器", "豌豆荚", "2345",
        "极速安装器", "游戏大厅", "立即领取", "开宝箱", "点击抽奖", "广告",
        "推广", "赞助商", "热门推荐", "flash player 官方下载", "立即修复",
        "清理大师", "特权专享", "金山毒霸", "360安全卫士"
    ]

    VALID_RESOURCE_EXTENSIONS = {
        ".dmg", ".pkg", ".exe", ".msi", ".zip", ".rar", ".7z", ".tar.gz",
        ".apk", ".ipa", ".iso", ".pdf", ".txt", ".epub", ".m3u8", ".mp4"
    }

    CLOUD_DRIVE_DOMAINS = [
        "pan.quark.cn", "pan.baidu.com", "123pan.com", "lanzou", "ctfile.com",
        "aliyundrive.com", "drive.uc.cn", "sharepoint.com", "mega.nz", "mediafire.com"
    ]

    def evaluate_element(self, element: Tag, base_url: str) -> Optional[ElementCandidate]:
        tag_name = element.name.lower()
        if tag_name not in ["a", "button", "div", "span"]:
            return None

        text = element.get_text(strip=True)
        href = (
            element.get("href", "").strip()
            or element.get("data-url", "").strip()
            or element.get("data-href", "").strip()
        )

        onclick = element.get("onclick", "")
        if onclick and not href:
            m = re.search(r"window\.open\(['\"]([^'\"]+)['\"]\)|location\.href\s*=\s*['\"]([^'\"]+)['\"]", onclick)
            if m:
                href = m.group(1) or m.group(2)

        if not href or href.startswith(("javascript:", "#")):
            return None

        classes = " ".join(element.get("class", [])) if isinstance(element.get("class"), list) else str(element.get("class", ""))
        elem_id = str(element.get("id", ""))
        context_str = f"{text} {classes} {elem_id} {href}".lower()

        # 1. 强力负向一票否决：命中虚假/捆绑诱导下载器标记时直接剔除，防止 .exe 后缀高分抵消负分
        for bad in self.DECEPTIVE_KEYWORDS:
            if bad in context_str:
                return None

        score = 0.0
        reasons = []

        # 2. 检查 href 是否为已知真实网盘直链
        for domain in self.CLOUD_DRIVE_DOMAINS:
            if domain in href.lower():
                score += 80.0
                reasons.append(f"直达官方主流网盘存储域: {domain}")
                break

        # 3. 检查是否直接指向真实二进制安装包/文档
        parsed_path = urlparse(href).path.lower()
        for ext in self.VALID_RESOURCE_EXTENSIONS:
            if parsed_path.endswith(ext):
                score += 90.0
                reasons.append(f"直接指向真实二进制文件扩展名: {ext}")
                break

        # 4. 正向语义打分
        for good in self.POSITIVE_KEYWORDS:
            if good in text.lower():
                score += 35.0
                reasons.append(f"文本匹配高价值动作语义: {good}")
                break

        # 4.5 仅在紧凑父容器（避免整页外层 div）上下文包含下载语义时加分
        parent = element.parent
        if parent:
            parent_text = parent.get_text(strip=True).lower()
            if len(parent_text) <= 80 and any(g in parent_text for g in self.POSITIVE_KEYWORDS):
                score += 15.0
                reasons.append("父元素上下文包含正向语义特征")

        # 5. DOM 视觉层级与元素特征加分
        if any(b in classes.lower() for b in ["btn", "button", "down", "download", "d-btn"]):
            score += 20.0
            reasons.append("符合人眼视觉核心按钮特征 (btn/download)")

        if score <= 10.0:
            return None

        full_url = urljoin(base_url, href)
        return ElementCandidate(
            tag=element,
            text=text or "未命名按钮",
            href=full_url,
            score=score,
            reasons=reasons
        )

    def self_heal_and_extract(self, html: str, base_url: str) -> List[Dict]:
        if not html:
            return []

        soup = make_soup(html)
        candidates: List[ElementCandidate] = []

        for el in soup.find_all(["a", "button", "div"]):
            cand = self.evaluate_element(el, base_url)
            if cand:
                candidates.append(cand)

        candidates.sort(key=lambda x: x.score, reverse=True)

        extracted_results = []
        seen_urls = set()
        for c in candidates:
            if c.href in seen_urls:
                continue
            seen_urls.add(c.href)
            extracted_results.append({
                "url": c.href,
                "label": c.text,
                "confidence_score": c.score,
                "ai_decision_log": " | ".join(c.reasons)
            })

        return extracted_results


autonomous_agent = AutonomousWebAgent()

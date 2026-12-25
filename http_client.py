"""
http_client.py - 高性能共享 HTTP 连接池、编码解码、TTL 缓存与节点熔断模块
解决原有模块每次请求新建 Client + Connection: close 导致的 TLS 握手风暴与重复探测问题。
"""

import re
import time
import threading
import hashlib
from typing import Dict, Optional, Tuple, Any
import httpx
from bs4 import BeautifulSoup

# 优先使用 C 扩展 lxml 解析 HTML，大幅提升 DOM 解析速度
try:
    import lxml  # noqa: F401
    BS_PARSER = "lxml"
except ImportError:
    BS_PARSER = "html.parser"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

_CLIENT_LOCK = threading.Lock()
_SHARED_CLIENT: Optional[httpx.Client] = None


def get_shared_client() -> httpx.Client:
    """获取全局复用连接池的线程安全 httpx.Client"""
    global _SHARED_CLIENT
    with _CLIENT_LOCK:
        if _SHARED_CLIENT is None or _SHARED_CLIENT.is_closed:
            _SHARED_CLIENT = httpx.Client(
                headers=DEFAULT_HEADERS,
                timeout=httpx.Timeout(10.0, connect=4.0),
                limits=httpx.Limits(max_connections=80, max_keepalive_connections=32),
                follow_redirects=True,
                verify=False,
            )
        return _SHARED_CLIENT


def decode_html_bytes(content: bytes, headers: Optional[Dict[str, str]] = None) -> str:
    """智能解码 HTML 字节流，兼容 UTF-8 / GB18030 / GBK / GB2312 / Big5"""
    if not content:
        return ""

    if headers:
        for k, v in headers.items():
            if k.lower() == "content-type" and "charset=" in v.lower():
                enc = v.lower().split("charset=")[-1].split(";")[0].strip().strip('"\'')
                try:
                    return content.decode(enc)
                except Exception:
                    pass

    sample = content[:2048].lower()
    meta_charset = re.search(rb'<meta[^>]+charset=["\']?([\w\-]+)', sample)
    if meta_charset:
        try:
            enc = meta_charset.group(1).decode("ascii", "ignore").strip()
            return content.decode(enc)
        except Exception:
            pass

    for enc in ("utf-8", "gb18030", "gbk", "gb2312", "big5", "cp936"):
        try:
            return content.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue

    return content.decode("utf-8", errors="replace")


def make_soup(html: str) -> BeautifulSoup:
    """使用最快的可用解析器构建 BeautifulSoup"""
    try:
        return BeautifulSoup(html, BS_PARSER)
    except Exception:
        return BeautifulSoup(html, "html.parser")


class HostCircuitBreaker:
    """轻量主机级熔断器：某源连续多次失败后短时跳过，避免拖慢整轮检索"""

    def __init__(self, fail_threshold: int = 3, cooldown_sec: float = 45.0):
        self.fail_threshold = fail_threshold
        self.cooldown_sec = cooldown_sec
        self._lock = threading.Lock()
        self._failures: Dict[str, int] = {}
        self._open_until: Dict[str, float] = {}

    def is_open(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            until = self._open_until.get(key, 0.0)
            if until > now:
                return True
            if until > 0.0:
                self._open_until.pop(key, None)
                self._failures[key] = 0
            return False

    def record_success(self, key: str):
        with self._lock:
            self._failures.pop(key, None)
            self._open_until.pop(key, None)

    def record_failure(self, key: str):
        now = time.monotonic()
        with self._lock:
            cnt = self._failures.get(key, 0) + 1
            self._failures[key] = cnt
            if cnt >= self.fail_threshold:
                self._open_until[key] = now + self.cooldown_sec


class TTLCache:
    """线程安全带过期时间的内存缓存"""

    def __init__(self, default_ttl: float = 120.0, max_items: int = 256):
        self.default_ttl = default_ttl
        self.max_items = max_items
        self._lock = threading.Lock()
        self._store: Dict[str, Tuple[float, Any]] = {}

    @staticmethod
    def make_key(*parts: Any) -> str:
        raw = "|".join(str(p) for p in parts)
        return hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()

    def get(self, key: str) -> Optional[Any]:
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if not entry:
                return None
            exp, val = entry
            if exp < now:
                self._store.pop(key, None)
                return None
            return val

    def set(self, key: str, value: Any, ttl: Optional[float] = None):
        now = time.monotonic()
        exp = now + (ttl if ttl is not None else self.default_ttl)
        with self._lock:
            if len(self._store) >= self.max_items:
                # 淘汰最早过期的若干条目
                expired = [k for k, (e, _) in self._store.items() if e < now]
                for k in expired:
                    self._store.pop(k, None)
                if len(self._store) >= self.max_items:
                    oldest_k = min(self._store.items(), key=lambda kv: kv[1][0])[0]
                    self._store.pop(oldest_k, None)
            self._store[key] = (exp, value)


circuit_breaker = HostCircuitBreaker()
search_cache = TTLCache(default_ttl=120.0, max_items=128)


def fetch_with_retry(
    url: str,
    *,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 6.0,
    retries: int = 1,
    circuit_key: Optional[str] = None,
    **kwargs,
) -> Optional[httpx.Response]:
    """带连接池复用、轻重试与可选熔断的请求封装"""
    if circuit_key and circuit_breaker.is_open(circuit_key):
        return None

    client = get_shared_client()
    merged_headers = DEFAULT_HEADERS.copy()
    if headers:
        merged_headers.update(headers)

    last_exc = None
    for attempt in range(retries + 1):
        try:
            resp = client.request(method, url, headers=merged_headers, timeout=timeout, **kwargs)
            if resp.status_code >= 500 and attempt < retries:
                time.sleep(0.2 * (attempt + 1))
                continue
            if circuit_key:
                if resp.status_code < 500:
                    circuit_breaker.record_success(circuit_key)
                else:
                    circuit_breaker.record_failure(circuit_key)
            return resp
        except Exception as e:
            last_exc = e
            if attempt < retries:
                time.sleep(0.2 * (attempt + 1))

    if circuit_key and last_exc is not None:
        circuit_breaker.record_failure(circuit_key)
    return None

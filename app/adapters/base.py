import hashlib, json, os, time
from dataclasses import dataclass, field, asdict
from urllib.parse import urljoin
from ..security import assert_safe_url, UnsafeURL
from ..db import cache_get, cache_put

try:
    import httpx
except Exception:
    httpx = None

@dataclass
class AdapterResult:
    adapter: str
    query: str
    status: str  # HIT / MISS / UNCHECKED
    http_status: str = ""
    reason: str = ""
    latency_ms: int = 0
    personas: list = field(default_factory=list)
    artifacts: list = field(default_factory=list)
    signals: list = field(default_factory=list)
    @property
    def sha256(self):
        payload = json.dumps({"adapter": self.adapter, "query": self.query,
                              "status": self.status, "personas": self.personas},
                             sort_keys=True, default=str)
        return hashlib.sha256(payload.encode()).hexdigest()
    def to_dict(self):
        d = asdict(self)
        d["sha256"] = self.sha256
        return d

def safe_get(url, headers=None, timeout=6.0, conn=None, cache_key=None):
    """SSRF-safe GET with manual redirect re-validation. Returns (status, text, final_url, error)."""
    if conn is not None and cache_key:
        cached = cache_get(conn, cache_key)
        if cached:
            return cached["status"], cached["text"], cached["final_url"], cached.get("error", "")
    if httpx is None:
        return 0, "", url, "HTTP client unavailable"
    current = url
    started = time.time()
    try:
        proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or None
        with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False,
                          proxy=proxy,
                          headers=headers or {"User-Agent": "VeritasVerification/1.0"}) as client:
            for _ in range(4):
                assert_safe_url(current)
                resp = client.get(current)
                if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                    current = urljoin(current, resp.headers["location"])
                    continue
                text = resp.text[:200000]
                if conn is not None and cache_key:
                    cache_put(conn, cache_key, {"status": resp.status_code, "text": text,
                                                "final_url": current, "error": ""})
                    conn.commit()
                return resp.status_code, text, current, ""
            return 0, "", current, "Too many redirects"
    except UnsafeURL as e:
        return 0, "", current, f"Blocked by SSRF guard: {e}"
    except Exception as e:
        return 0, "", current, f"{type(e).__name__}: {e}"

def elapsed_ms(started):
    return int((time.time() - started) * 1000)

def safe_get_bytes(url, headers=None, timeout=6.0, max_bytes=3_000_000):
    """SSRF-safe binary GET (avatars/profile photos). Returns (status, bytes, error)."""
    if httpx is None:
        return 0, b"", "HTTP client unavailable"
    current = url
    try:
        proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or None
        with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False,
                          proxy=proxy,
                          headers=headers or {"User-Agent": "VeritasVerification/1.0"}) as client:
            for _ in range(4):
                assert_safe_url(current)
                resp = client.get(current)
                if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                    current = urljoin(current, resp.headers["location"])
                    continue
                return resp.status_code, resp.content[:max_bytes], ""
            return 0, b"", "Too many redirects"
    except UnsafeURL as e:
        return 0, b"", f"Blocked by SSRF guard: {e}"
    except Exception as e:
        return 0, b"", f"{type(e).__name__}: {e}"

def parse_page_metadata(html: str) -> dict:
    """Title, meta description and OpenGraph tags from a public page."""
    import html as _html
    import re as _re
    out = {"title": "", "description": "", "og_title": "", "og_description": "",
           "og_image": ""}
    if not html:
        return out
    m = _re.search(r"<title[^>]*>(.*?)</title>", html, _re.I | _re.S)
    if m:
        out["title"] = _html.unescape(_re.sub(r"\s+", " ", m.group(1))).strip()[:200]
    for tag in _re.findall(r"<meta[^>]+>", html, _re.I):
        prop = _re.search(r'(?:property|name)\s*=\s*["\']([^"\']+)["\']', tag, _re.I)
        content = _re.search(r'content\s*=\s*["\']([^"\']*)["\']', tag, _re.I)
        if not prop or not content:
            continue
        key, val = prop.group(1).lower(), _html.unescape(content.group(1)).strip()
        if key == "description" and not out["description"]:
            out["description"] = val[:400]
        elif key == "og:title":
            out["og_title"] = val[:200]
        elif key == "og:description":
            out["og_description"] = val[:400]
        elif key == "og:image":
            out["og_image"] = val
    return out

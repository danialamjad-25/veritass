"""Automatic cross-search for platforms the CV does not declare.

Nothing declared never means "not given" and stop. Veritas cross-searches
name + employer/title + city + country, then name + university + graduation
year, and returns ranked candidate profiles with anchor evidence.

Providers: Serper / Brave / SearXNG / Exa when keyed (preferred); otherwise
a zero-key DuckDuckGo HTML provider with Bing HTML fallback. Requests are
rate-limited, SSRF-guarded and cached. 403/429/captcha/blocked maps honestly
to UNCHECKED with the reason — profiles are never fabricated.
"""
import html as _html
import os
import re
import threading
import time
from urllib.parse import quote_plus, unquote, urlparse, parse_qs

from .base import AdapterResult, safe_get, elapsed_ms, parse_page_metadata
from ..engine.normalize import fold

PLATFORMS = [("LinkedIn", "linkedin.com"), ("GitHub", "github.com"),
             ("Instagram", "instagram.com"), ("Facebook", "facebook.com"),
             ("X", "x.com")]

_BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
_RESERVED = {
    "LinkedIn": {"company", "school", "jobs", "pulse", "posts", "groups",
                 "learning", "showcase", "events", "search", "login", "signup"},
    "GitHub": {"orgs", "topics", "search", "login", "join", "features",
               "marketplace", "explore", "notifications", "settings",
               "sponsors", "collections", "events", "about", "pricing",
               "trending", "codespaces", "apps", "new", "organizations"},
    "Instagram": {"p", "reel", "reels", "explore", "accounts", "stories",
                  "direct", "about", "developer", "legal", "tv", "channel"},
    "Facebook": {"groups", "events", "pages", "watch", "marketplace",
                 "login", "sharer", "help", "settings", "gaming", "reel",
                 "photo", "photos", "videos", "stories", "search", "people"},
    "X": {"home", "explore", "search", "login", "signup", "i", "settings",
          "notifications", "messages", "compose", "hashtag", "intent"},
}

_rate_lock = threading.Lock()
_last_request_at = [0.0]


def _throttle():
    try:
        interval = float(os.environ.get("VERITAS_SEARCH_MIN_INTERVAL", "1.0"))
    except ValueError:
        interval = 1.0
    if interval <= 0:
        return
    with _rate_lock:
        wait = _last_request_at[0] + interval - time.time()
        if wait > 0:
            time.sleep(wait)
        _last_request_at[0] = time.time()


# ---------------------------------------------------------------- queries
def _anchors(identity):
    employers = [e for e in identity.get("employers", []) if e.get("org")]
    education = [e for e in identity.get("education", []) if e.get("institution")]
    return {
        "name": (identity.get("full_name") or "").strip(),
        "title": (identity.get("current_title") or
                  (employers[0].get("role") if employers else "") or "").strip(),
        "employer": employers[0]["org"].strip() if employers else "",
        "employer2": employers[1]["org"].strip() if len(employers) > 1 else "",
        "university": education[0]["institution"].strip() if education else "",
        "grad_year": str(education[0].get("end") or "")[:4] if education else "",
        "city": (identity.get("city") or "").strip(),
        "country": (identity.get("country") or "").strip(),
    }


def cross_search_queries(identity):
    """Per missing platform: [primary, fallback] cross-search queries built
    from name, work, title, city, country, university and graduation year."""
    a = _anchors(identity)
    if not a["name"]:
        return []
    declared = {p["platform"] for p in identity.get("declared_profiles", [])
                if p.get("state") in ("link", "username")}
    place = " ".join(x for x in (a["city"], a["country"]) if x)
    out = []
    for platform, domain in PLATFORMS:
        if platform in declared:
            continue
        work = a["employer"] or a["title"]
        primary_bits = [f'"{a["name"]}"']
        if work:
            primary_bits.append(f'"{work}"')
        if a["title"] and a["employer"]:
            primary_bits.append(a["title"])
        if place:
            primary_bits.append(place)
        primary = " ".join(primary_bits) + f" site:{domain}"
        fallback_bits = [f'"{a["name"]}"']
        if a["university"]:
            fallback_bits.append(f'"{a["university"]}"')
            if a["grad_year"].isdigit():
                fallback_bits.append(a["grad_year"])
        elif a["title"]:
            fallback_bits.append(a["title"])
        if place:
            fallback_bits.append(place)
        fallback = " ".join(fallback_bits) + f" site:{domain}"
        queries = [primary] if fallback == primary else [primary, fallback]
        out.append({"platform": platform, "domain": domain, "queries": queries})
    return out


# Backwards-compatible name used elsewhere / in evaluation.
def rare_anchor_queries(identity):
    return [{"platform": item["platform"], "query": item["queries"][0]}
            for item in cross_search_queries(identity)]


# ------------------------------------------------------- profile URL gate
def canonical_profile_url(platform, url):
    """Return the canonical profile URL, or '' if the hit is not a profile."""
    if not url:
        return ""
    try:
        parsed = urlparse(url if "://" in url else "https://" + url)
    except ValueError:
        return ""
    host = parsed.netloc.lower().removeprefix("www.")
    domain = dict(PLATFORMS).get(platform, "")
    if platform == "X" and host.endswith("twitter.com"):
        host = "x.com"
    if not domain or not (host == domain or host.endswith("." + domain)):
        return ""
    segments = [s for s in parsed.path.split("/") if s]
    reserved = _RESERVED.get(platform, set())
    if platform == "LinkedIn":
        if len(segments) < 2 or segments[0] not in ("in", "pub"):
            return ""
        return f"https://www.linkedin.com/in/{segments[1]}"
    if platform == "Facebook" and segments and segments[0] == "profile.php":
        fid = (parse_qs(parsed.query).get("id") or [""])[0]
        return f"https://www.facebook.com/profile.php?id={fid}" if fid.isdigit() else ""
    if platform == "Facebook" and len(segments) >= 3 and segments[0] == "people":
        return f"https://www.facebook.com/people/{segments[1]}/{segments[2]}"
    if not segments or segments[0].lower() in reserved:
        return ""
    handle = segments[0].lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9._\-]{2,60}", handle):
        return ""
    base = {"GitHub": "https://github.com/", "Instagram": "https://www.instagram.com/",
            "Facebook": "https://www.facebook.com/", "X": "https://x.com/"}[platform]
    return base + handle


def _handle_of(platform, url):
    segments = [s for s in urlparse(url).path.split("/") if s]
    if platform == "LinkedIn" and len(segments) >= 2:
        return segments[1]
    if segments and segments[0] != "profile.php":
        return segments[-1] if segments[0] == "people" else segments[0]
    return ""


# ------------------------------------------------------------- providers
def _serper(api_keys, query):
    import httpx
    resp = httpx.post("https://google.serper.dev/search",
                      headers={"X-API-KEY": api_keys["SERPER_API_KEY"],
                               "Content-Type": "application/json"},
                      json={"q": query, "num": 8}, timeout=8)
    if resp.status_code != 200:
        return resp.status_code, [], ""
    return 200, [(h.get("title", ""), h.get("link", ""), h.get("snippet", ""))
                 for h in resp.json().get("organic", [])[:8]], ""


def _brave(api_keys, query):
    import httpx
    resp = httpx.get("https://api.search.brave.com/res/v1/web/search",
                     headers={"X-Subscription-Token": api_keys["BRAVE_API_KEY"],
                              "Accept": "application/json"},
                     params={"q": query, "count": 8}, timeout=8)
    if resp.status_code != 200:
        return resp.status_code, [], ""
    hits = (resp.json().get("web", {}) or {}).get("results", [])[:8]
    return 200, [(h.get("title", ""), h.get("url", ""), h.get("description", ""))
                 for h in hits], ""


def _searxng(api_keys, query, conn):
    import json as _json
    base = api_keys["SEARXNG_BASE_URL"].rstrip("/")
    status, text, _f, err = safe_get(
        f"{base}/search?q={quote_plus(query)}&format=json", conn=conn)
    if status != 200:
        return status, [], err
    hits = _json.loads(text).get("results", [])[:8]
    return 200, [(h.get("title", ""), h.get("url", ""), h.get("content", ""))
                 for h in hits], ""


def _exa(api_keys, query):
    import httpx
    resp = httpx.post("https://api.exa.ai/search",
                      headers={"x-api-key": api_keys["EXA_API_KEY"],
                               "Content-Type": "application/json"},
                      json={"query": query, "numResults": 8}, timeout=8)
    if resp.status_code != 200:
        return resp.status_code, [], ""
    return 200, [(h.get("title", ""), h.get("url", ""), (h.get("text") or "")[:400])
                 for h in resp.json().get("results", [])[:8]], ""


_BLOCK_MARKERS = ("captcha", "are you a robot", "unusual traffic",
                  "verify you are human", "bot detection", "access denied",
                  "anomaly-modal", "please solve")


def _looks_blocked(text):
    low = (text or "").lower()
    return any(marker in low for marker in _BLOCK_MARKERS)


def _clean(fragment):
    return _html.unescape(re.sub(r"<[^>]+>", " ", fragment or "")).strip()


def parse_ddg_html(text):
    """DuckDuckGo HTML results -> [(title, url, snippet)]."""
    hits = []
    blocks = re.split(r'class="result[\s"]', text or "")
    for block in blocks[1:]:
        link = re.search(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                         block, re.S)
        if not link:
            continue
        url = _html.unescape(link.group(1))
        if "uddg=" in url:
            target = (parse_qs(urlparse(url).query).get("uddg") or [""])[0]
            url = unquote(target) if target else url
        snippet_m = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', block, re.S)
        hits.append((_clean(link.group(2)), url,
                     _clean(snippet_m.group(1)) if snippet_m else ""))
    return hits[:8]


def parse_bing_html(text):
    """Bing HTML results -> [(title, url, snippet)]."""
    hits = []
    for block in re.split(r'class="b_algo"', text or "")[1:]:
        link = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                         block, re.S)
        if not link:
            continue
        snippet_m = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        hits.append((_clean(link.group(2)), _html.unescape(link.group(1)),
                     _clean(snippet_m.group(1)) if snippet_m else ""))
    return hits[:8]


def _ddg(query, conn):
    _throttle()
    status, text, _f, err = safe_get(
        "https://html.duckduckgo.com/html/?q=" + quote_plus(query),
        headers={"User-Agent": _BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"},
        conn=conn, cache_key=f"ddg:{query}")
    if status != 200:
        return status, [], err
    hits = parse_ddg_html(text)
    if not hits and _looks_blocked(text):
        return 403, [], "DuckDuckGo presented a bot check"
    return 200, hits, ""


def _bing(query, conn):
    _throttle()
    status, text, _f, err = safe_get(
        "https://www.bing.com/search?q=" + quote_plus(query) + "&count=10",
        headers={"User-Agent": _BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"},
        conn=conn, cache_key=f"bing:{query}")
    if status != 200:
        return status, [], err
    hits = parse_bing_html(text)
    if not hits and _looks_blocked(text):
        return 403, [], "Bing presented a bot check"
    return 200, hits, ""


def _zero_key(query, conn):
    """DuckDuckGo first; Bing when DuckDuckGo blocks or errors."""
    status, hits, err = _ddg(query, conn)
    if status == 200:
        return "Cross-search (DuckDuckGo)", status, hits, err
    b_status, b_hits, b_err = _bing(query, conn)
    if b_status == 200:
        return "Cross-search (Bing)", b_status, b_hits, b_err
    reason = err or b_err or f"HTTP {status}"
    return "Cross-search", b_status or status, [], (
        f"Zero-key search blocked or unavailable ({reason}); "
        "add a search provider key in Settings to retry")


# ------------------------------------------------------------- personas
def _anchor_evidence(identity, text):
    """Which CV anchors appear in a result title/snippet (for) and which
    key anchors are absent (against — display only, snippets are partial)."""
    a = _anchors(identity)
    folded = fold(text or "")
    persona_fields, hits, misses = {}, [], []

    def present(value):
        return bool(value) and fold(value) in folded

    if present(a["employer"]):
        persona_fields["employer"] = a["employer"]
        hits.append(f"Employer: {a['employer']}")
    elif a["employer"]:
        misses.append(f"No employer mention ({a['employer']})")
    if present(a["university"]):
        persona_fields["university"] = a["university"]
        hits.append(f"University: {a['university']}")
        if a["grad_year"].isdigit() and a["grad_year"] in (text or ""):
            persona_fields["grad_year"] = int(a["grad_year"])
            hits.append(f"Graduation year: {a['grad_year']}")
    elif a["university"]:
        misses.append(f"No university mention ({a['university']})")
    if present(a["city"]):
        persona_fields["city"] = a["city"]
        hits.append(f"City: {a['city']}")
    elif a["city"]:
        misses.append(f"No city mention ({a['city']})")
    if present(a["country"]):
        persona_fields["country"] = a["country"]
        hits.append(f"Country: {a['country']}")
    if a["title"]:
        words = [w for w in fold(a["title"]).split() if len(w) > 3]
        if words and sum(1 for w in words if w in folded) >= max(1, len(words) * 0.6):
            persona_fields["title"] = a["title"]
            hits.append(f"Title: {a['title']}")
    return persona_fields, hits, misses


def _persona(identity, platform, title, url, snippet, query):
    name = re.split(r"\s+[|\-–—·]\s+", title or "")[0].strip()
    name = re.sub(r"\s*\((?:@[^)]+|LinkedIn|Instagram|Facebook|GitHub|X)\)\s*$",
                  "", name).strip() or identity.get("full_name", "")
    fields, hits, misses = _anchor_evidence(
        identity, f"{title} {snippet}")
    persona = {"name": name, "url": url, "platform": platform,
               "source_group": f"search:{platform.lower()}",
               "bio": (snippet or "")[:400], "handle": _handle_of(platform, url),
               "page_title": title or "", "found_via": "cross-search",
               "search_query": query, "anchor_hits": hits,
               "anchor_misses": misses, "avatar_url": ""}
    persona.update(fields)
    return persona


def _enrich_top_personas(identity, personas, conn):
    """Fetch public metadata (avatar/bio) for the best candidate per platform."""
    seen_platforms = set()
    for persona in personas:
        if persona["platform"] in seen_platforms:
            continue
        seen_platforms.add(persona["platform"])
        _throttle()
        status, text, _f, _e = safe_get(
            persona["url"], headers={"User-Agent": _BROWSER_UA},
            conn=conn, cache_key=f"profile-meta:{persona['url']}")
        if status and status < 400:
            meta = parse_page_metadata(text)
            if meta.get("og_image"):
                persona["avatar_url"] = meta["og_image"]
            extra = meta.get("og_description") or meta.get("description") or ""
            if extra and len(extra) > len(persona.get("bio", "")):
                persona["bio"] = extra[:400]
                fields, hits, misses = _anchor_evidence(
                    identity, f"{persona.get('page_title','')} {extra}")
                for key, value in fields.items():
                    persona.setdefault(key, value)
                persona["anchor_hits"] = sorted(set(persona["anchor_hits"] + hits))
                persona["anchor_misses"] = [m for m in misses
                                            if m not in persona["anchor_hits"]]


def run(identity, api_keys, conn=None):
    plan = cross_search_queries(identity)
    if not plan:
        return [AdapterResult("Cross-search", "", "UNCHECKED",
                              reason="No name extracted; nothing to cross-search")]
    keyed = None
    if api_keys.get("SERPER_API_KEY"):
        keyed = ("Cross-search (Serper)", lambda q: _serper(api_keys, q))
    elif api_keys.get("BRAVE_API_KEY"):
        keyed = ("Cross-search (Brave)", lambda q: _brave(api_keys, q))
    elif api_keys.get("SEARXNG_BASE_URL"):
        keyed = ("Cross-search (SearXNG)", lambda q: _searxng(api_keys, q, conn))
    elif api_keys.get("EXA_API_KEY"):
        keyed = ("Cross-search (Exa)", lambda q: _exa(api_keys, q))

    def execute(query):
        if keyed:
            _throttle()
            label, fn = keyed
            status, hits, err = fn(query)
            return label, status, hits, err
        return _zero_key(query, conn)

    results = []
    for item in plan:
        platform = item["platform"]
        personas, seen_urls, last = [], set(), None
        for query in item["queries"]:
            started = time.time()
            try:
                label, status, hits, err = execute(query)
            except Exception as e:  # provider/network failure: honest UNCHECKED
                label, status, hits, err = "Cross-search", 0, [], f"{type(e).__name__}: {e}"
            found = []
            for title, url, snippet in hits:
                canonical = canonical_profile_url(platform, url)
                if canonical and canonical.lower() not in seen_urls:
                    seen_urls.add(canonical.lower())
                    found.append(_persona(identity, platform, title, canonical,
                                          snippet, query))
            personas.extend(found)
            last = (label, query, status, err, started)
            if found:
                break  # primary query produced profiles; save the fallback
            if status != 200:
                break  # blocked/error: do not hammer with the fallback query
        label, query, status, err, started = last
        # Rank within platform by anchor evidence before capping.
        personas.sort(key=lambda p: len(p.get("anchor_hits", [])), reverse=True)
        personas = personas[:5]
        if personas:
            _enrich_top_personas(identity, personas, conn)
            artifacts = [{"kind": "search_result", "title": p["page_title"] or platform,
                          "url": p["url"],
                          "payload": {"snippet": p["bio"], "query": p["search_query"],
                                      "anchor_hits": p["anchor_hits"]},
                          "http_status": "200",
                          "source_group": f"search:{platform.lower()}"}
                         for p in personas]
            results.append(AdapterResult(
                label, query, "HIT", "200",
                f"{platform}: {len(personas)} candidate profile(s) cross-searched",
                elapsed_ms(started), personas=personas, artifacts=artifacts))
        elif status == 200:
            results.append(AdapterResult(
                label, query, "MISS", "200",
                f"{platform}: cross-searched, no matching profile found",
                elapsed_ms(started)))
        else:
            reason = err or (f"Search provider returned HTTP {status}"
                             if status else "Search unavailable")
            if status in (403, 429):
                reason = f"{platform}: search blocked/rate-limited (HTTP {status}). {reason}"
            results.append(AdapterResult(
                label, query, "UNCHECKED", str(status or ""), reason,
                elapsed_ms(started)))
    return results

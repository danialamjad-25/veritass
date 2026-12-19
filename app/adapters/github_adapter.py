"""GitHub: declared handle verified directly; nothing declared -> automatic
user search by name + location (+ company evidence from fetched profiles)."""
import json
import time
from urllib.parse import quote_plus

from .base import AdapterResult, safe_get, elapsed_ms
from .search_adapter import _anchor_evidence


def _headers(api_keys):
    headers = {"Accept": "application/vnd.github+json",
               "User-Agent": "VeritasVerification/1.0"}
    token = api_keys.get("GITHUB_TOKEN", "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _persona_from_user(identity, data, handle, found_via, query=""):
    bio = data.get("bio") or ""
    company = (data.get("company") or "").lstrip("@")
    location = data.get("location") or ""
    fields, hits, misses = _anchor_evidence(
        identity, f"{data.get('name') or ''} {bio} {company} {location}")
    persona = {"name": data.get("name") or handle, "handle": handle,
               "url": data.get("html_url", f"https://github.com/{handle}"),
               "email": data.get("email") or "",
               "city": location.split(",")[0].strip(),
               "employer": company,
               "source_group": "github", "platform": "GitHub",
               "avatar_url": data.get("avatar_url", ""),
               "bio": bio, "linked_url": data.get("blog") or "",
               "found_via": found_via, "search_query": query,
               "anchor_hits": hits, "anchor_misses": misses}
    for key, value in fields.items():
        persona.setdefault(key, value)
    return persona


def _fetch_user(identity, handle, headers, conn, found_via, query="",
                with_commit_emails=False):
    started = time.time()
    status, text, _f, err = safe_get(
        f"https://api.github.com/users/{handle}", headers=headers, conn=conn,
        cache_key=f"github:user:{handle}")
    if status == 404:
        return AdapterResult("GitHub", f"user:{handle}", "MISS", "404",
                             "No account under this handle", elapsed_ms(started))
    if status != 200:
        reason = err or f"HTTP {status}"
        if status in (403, 429):
            reason = f"GitHub rate-limited or refused the request (HTTP {status})"
        return AdapterResult("GitHub", f"user:{handle}", "UNCHECKED",
                             str(status or ""), reason, elapsed_ms(started))
    try:
        data = json.loads(text)
    except Exception:
        data = {}
    persona = _persona_from_user(identity, data, handle, found_via, query)
    if with_commit_emails:
        commit_emails = []
        ev_status, ev_text, _f, _e = safe_get(
            f"https://api.github.com/users/{handle}/events/public?per_page=30",
            headers=headers, conn=conn, cache_key=f"github:events:{handle}")
        if ev_status == 200:
            try:
                for event in json.loads(ev_text):
                    for commit in (event.get("payload", {}) or {}).get("commits", []) or []:
                        em = ((commit.get("author") or {}).get("email") or "").lower()
                        if em and "noreply" not in em and em not in commit_emails:
                            commit_emails.append(em)
            except Exception:
                pass
        persona["commit_emails"] = commit_emails[:5]
        cv_emails = [e.lower() for e in identity.get("emails", [])]
        matched = next((e for e in commit_emails if e in cv_emails), "")
        if matched:
            persona["email"] = matched
            persona["anchor_hits"] = persona["anchor_hits"] + ["Commit email matches CV"]
    return AdapterResult(
        "GitHub", query or f"user:{handle}", "HIT", "200",
        "Declared GitHub profile verified" if found_via == "declared"
        else "GitHub candidate cross-searched",
        elapsed_ms(started), personas=[persona],
        artifacts=[{"kind": "profile", "title": f"GitHub profile @{handle}",
                    "url": persona["url"], "payload": data, "http_status": "200",
                    "source_group": "github"}])


def _search_users(identity, headers, conn):
    """Nothing declared: search GitHub users by name + location, then fetch
    the top profiles so company/city/bio evidence can be scored."""
    name = (identity.get("full_name") or "").strip()
    if not name:
        return [AdapterResult("GitHub cross-search", "", "UNCHECKED",
                              reason="No name extracted; nothing to cross-search")]
    city = (identity.get("city") or "").strip()
    country = (identity.get("country") or "").strip()
    queries = []
    if city:
        queries.append(f'"{name}" in:name location:"{city}"')
    queries.append(f'"{name}" in:name')
    if country and country != city:
        queries.append(f'"{name}" in:name location:"{country}"')
    seen_queries = []
    for query in queries:
        if query in seen_queries:
            continue
        seen_queries.append(query)
        started = time.time()
        status, text, _f, err = safe_get(
            "https://api.github.com/search/users?per_page=8&q=" + quote_plus(query),
            headers=headers, conn=conn, cache_key=f"github:search:{query}")
        if status in (403, 429):
            return [AdapterResult(
                "GitHub cross-search", query, "UNCHECKED", str(status),
                "GitHub search rate-limited or refused the request; "
                "add GITHUB_TOKEN in Settings to raise limits",
                elapsed_ms(started))]
        if status != 200:
            return [AdapterResult(
                "GitHub cross-search", query, "UNCHECKED", str(status or ""),
                err or f"GitHub search returned HTTP {status}",
                elapsed_ms(started))]
        try:
            items = json.loads(text).get("items", [])
        except Exception:
            items = []
        logins = [i.get("login") for i in items if i.get("login")][:4]
        if not logins:
            continue  # try the broader query before declaring a miss
        results, personas = [], []
        for index, login in enumerate(logins):
            result = _fetch_user(identity, login, headers, conn,
                                 found_via="cross-search", query=query,
                                 with_commit_emails=(index == 0))
            if result.status == "HIT":
                personas.extend(result.personas)
            elif result.status == "UNCHECKED" and not personas:
                results.append(result)
        if personas:
            personas.sort(key=lambda p: len(p.get("anchor_hits", [])), reverse=True)
            return [AdapterResult(
                "GitHub cross-search", query, "HIT", "200",
                f"GitHub: {len(personas)} candidate profile(s) cross-searched",
                elapsed_ms(started), personas=personas[:4],
                artifacts=[{"kind": "profile", "title": f"GitHub profile @{p['handle']}",
                            "url": p["url"], "payload": {"query": query},
                            "http_status": "200", "source_group": "github"}
                           for p in personas[:4]])]
        if results:
            return results
    return [AdapterResult(
        "GitHub cross-search", seen_queries[-1], "MISS", "200",
        "GitHub: cross-searched by name and location, no matching profile found")]


def run(identity, api_keys, conn=None):
    headers = _headers(api_keys)
    declared_handles = []
    for row in identity.get("declared_profiles", []):
        if row.get("platform") == "GitHub" and row.get("state") in ("link", "username"):
            handle = row.get("username") or row.get("url", "").rstrip("/").split("/")[-1]
            if handle and handle not in declared_handles:
                declared_handles.append(handle)
    if not declared_handles:
        for link in identity.get("links", []):
            if "github.com" in link.get("url", ""):
                handle = link["url"].rstrip("/").split("/")[-1]
                if handle and handle not in declared_handles:
                    declared_handles.append(handle)
    if declared_handles:
        return [_fetch_user(identity, handle, headers, conn, found_via="declared",
                            with_commit_emails=True)
                for handle in declared_handles[:3]]
    return _search_users(identity, headers, conn)

import time
from .base import AdapterResult, safe_get, elapsed_ms, parse_page_metadata

def run(identity, api_keys, conn=None):
    """Verify every declared profile (link or built-from-username) by fetching
    its public page metadata. 403/429/999 map honestly to UNCHECKED."""
    results = []
    for link in identity.get("links", [])[:8]:
        url = link.get("url", "")
        started = time.time()
        status, text, final, err = safe_get(url, conn=conn, cache_key=f"direct:{url}")
        platform = link.get("platform", "Website")
        declared = "username" if link.get("source") == "USERNAME IN CV" else "link"
        if status and status < 400:
            meta = parse_page_metadata(text)
            persona = {"name": meta["og_title"] or identity.get("full_name", ""),
                       "url": url, "platform": platform,
                       "source_group": f"direct:{platform.lower()}",
                       "handle": link.get("username") or url.rstrip("/").split("/")[-1],
                       "bio": meta["og_description"] or meta["description"],
                       "avatar_url": meta["og_image"], "declared": declared,
                       "page_title": meta["title"]}
            results.append(AdapterResult(
                "Declared profile", url, "HIT", str(status),
                f"Declared {declared} reachable; public metadata read",
                elapsed_ms(started), personas=[persona],
                artifacts=[{"kind": "declared_url", "title": f"{platform} — declared in CV",
                            "url": url,
                            "payload": {"final_url": final, "source": link.get("source", ""),
                                        "metadata": meta},
                            "http_status": str(status),
                            "source_group": f"direct:{platform.lower()}"}]))
        elif status in (403, 429, 999) or status == 0:
            results.append(AdapterResult(
                "Declared profile", url, "UNCHECKED", str(status or ""),
                f"Source returned HTTP {status or err}; candidate not penalised.",
                elapsed_ms(started)))
        else:
            persona = {"name": identity.get("full_name", ""), "url": url,
                       "platform": platform, "source_group": f"direct:{platform.lower()}",
                       "handle": link.get("username") or url.rstrip("/").split("/")[-1],
                       "declared": declared, "domain_unreachable": platform == "Portfolio"}
            results.append(AdapterResult(
                "Declared profile", url, "MISS", str(status),
                "Declared URL did not resolve to a live record",
                elapsed_ms(started), personas=[persona]))
    # Nothing declared is not a dead end: cross-search covers every
    # undeclared platform, so no "not given" row is recorded here.
    return results

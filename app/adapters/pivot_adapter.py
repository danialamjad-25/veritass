import re, time
from .base import AdapterResult, safe_get, elapsed_ms

REL_ME_RE = re.compile(r'<a[^>]+rel=["\'][^"\']*\bme\b[^"\']*["\'][^>]+href=["\']([^"\']+)["\']', re.I)
HREF_RE = re.compile(r'href=["\'](https?://[^"\']+)["\']', re.I)

def run(identity, api_keys, conn=None, personas=None):
    results = []
    seeds = []
    for link in identity.get("links", []):
        url = link.get("url", "")
        if url and not any(d in url for d in ("linkedin.com", "instagram.com", "facebook.com")):
            seeds.append(url)
    for persona in personas or []:
        if persona.get("linked_url"):
            seeds.append(persona["linked_url"])
    seeds = list(dict.fromkeys(seeds))[:3]
    if not seeds:
        return [AdapterResult("One-hop pivot", "no pivot seed", "UNCHECKED",
                              reason="No personal domain or bio link available for a one-hop pivot")]
    for seed in seeds:
        started = time.time()
        if not seed.startswith("http"):
            seed = "https://" + seed
        status, text, final, err = safe_get(seed, conn=conn, cache_key=f"pivot:{seed}")
        if status and status < 400:
            rel_me = REL_ME_RE.findall(text)
            hrefs = [h for h in HREF_RE.findall(text)
                     if any(d in h for d in ("github.com", "linkedin.com", "orcid.org", "instagram.com"))]
            found = list(dict.fromkeys(rel_me + hrefs))[:6]
            pivot_personas = [{"name": identity.get("full_name", ""), "url": u,
                               "platform": "Pivot link", "source_group": "pivot",
                               "mutual_link": u in rel_me, "handle": u.rstrip("/").split("/")[-1]}
                              for u in found]
            results.append(AdapterResult(
                "One-hop pivot", seed, "HIT" if found else "MISS", str(status),
                f"{len(found)} outbound identity link(s) at one hop", elapsed_ms(started),
                personas=pivot_personas,
                artifacts=[{"kind": "pivot", "title": f"One-hop links from {seed}", "url": seed,
                            "payload": {"rel_me": rel_me, "links": found},
                            "http_status": str(status), "source_group": "pivot"}]))
        else:
            results.append(AdapterResult(
                "One-hop pivot", seed, "UNCHECKED", str(status or ""),
                f"Unchecked — Source returned HTTP {status or err}. Candidate not penalized.",
                elapsed_ms(started)))
    return results

import json, time
from urllib.parse import quote, urlparse
from .base import AdapterResult, safe_get, elapsed_ms

def run(identity, api_keys, conn=None):
    results = []
    domains = []
    for link in identity.get("links", []):
        host = urlparse(link.get("url", "")).hostname or ""
        if host and host not in ("linkedin.com", "www.linkedin.com", "instagram.com",
                                 "www.instagram.com", "facebook.com", "www.facebook.com",
                                 "github.com", "www.github.com"):
            domains.append(host)
    for email in identity.get("emails", []):
        domain = email.rsplit("@", 1)[-1]
        if domain not in ("gmail.com", "yahoo.com", "outlook.com", "hotmail.com"):
            domains.append(domain)
    domains = list(dict.fromkeys(domains))[:2]
    if not domains:
        return [AdapterResult("Wayback / crt.sh", "no domain anchor", "UNCHECKED",
                              reason="No personal or employer domain anchor available")]
    for domain in domains:
        started = time.time()
        status, text, final, err = safe_get(
            f"http://archive.org/wayback/available?url={quote(domain)}",
            conn=conn, cache_key=f"wayback:{domain}")
        if status == 200:
            try:
                snap = json.loads(text).get("archived_snapshots", {}).get("closest", {})
            except Exception:
                snap = {}
            if snap.get("available"):
                results.append(AdapterResult(
                    "Wayback Machine", domain, "HIT", "200",
                    f"Archived snapshot {snap.get('timestamp','')}", elapsed_ms(started),
                    artifacts=[{"kind": "archive", "title": f"Wayback snapshot: {domain}",
                                "url": snap.get("url", ""), "payload": snap,
                                "http_status": "200", "source_group": "archive"}]))
            else:
                results.append(AdapterResult("Wayback Machine", domain, "MISS", "200",
                                             f"No independent public record located for '{domain}'.",
                                             elapsed_ms(started)))
        else:
            results.append(AdapterResult("Wayback Machine", domain, "UNCHECKED",
                                         str(status or ""), err or f"HTTP {status}",
                                         elapsed_ms(started)))
        started = time.time()
        status, text, final, err = safe_get(
            f"https://crt.sh/?q={quote(domain)}&output=json", conn=conn,
            cache_key=f"crtsh:{domain}")
        if status == 200:
            try:
                certs = json.loads(text)
                count = len(certs) if isinstance(certs, list) else 0
            except Exception:
                count = 0
            results.append(AdapterResult(
                "crt.sh", domain, "HIT" if count else "MISS", "200",
                f"{count} certificate record(s)", elapsed_ms(started),
                artifacts=[{"kind": "certificate", "title": f"Certificate transparency: {domain}",
                            "url": final, "payload": {"count": count}, "http_status": "200",
                            "source_group": "crtsh"}] if count else []))
        else:
            results.append(AdapterResult("crt.sh", domain, "UNCHECKED", str(status or ""),
                                         err or f"HTTP {status}", elapsed_ms(started)))
    return results

import hashlib, json, time
from .base import AdapterResult, safe_get, elapsed_ms

def run(identity, api_keys, conn=None):
    results = []
    for email in identity.get("emails", [])[:2]:
        started = time.time()
        digest = hashlib.sha256(email.strip().lower().encode()).hexdigest()
        status, text, final, err = safe_get(
            f"https://gravatar.com/{digest}.json", conn=conn, cache_key=f"gravatar:{digest}")
        if status == 200:
            try:
                entry = (json.loads(text).get("entry") or [{}])[0]
            except Exception:
                entry = {}
            persona = {"name": entry.get("displayName") or identity.get("full_name", ""),
                       "handle": entry.get("preferredUsername", ""),
                       "url": entry.get("profileUrl", ""), "email": email,
                       "city": (entry.get("currentLocation") or "").split(",")[0],
                       "source_group": "gravatar", "platform": "Gravatar",
                       "avatar_url": entry.get("thumbnailUrl", "")}
            results.append(AdapterResult(
                "Gravatar", f"email-hash:{digest[:12]}", "HIT", "200", "", elapsed_ms(started),
                personas=[persona],
                artifacts=[{"kind": "profile", "title": "Gravatar record", "url": persona["url"],
                            "payload": entry, "http_status": "200", "source_group": "gravatar"}]))
        elif status == 404:
            results.append(AdapterResult("Gravatar", f"email-hash:{digest[:12]}", "MISS", "404",
                                         "No Gravatar record for this email", elapsed_ms(started)))
        else:
            results.append(AdapterResult("Gravatar", f"email-hash:{digest[:12]}", "UNCHECKED",
                                         str(status or ""), err or f"HTTP {status}",
                                         elapsed_ms(started)))
    if not results:
        results.append(AdapterResult("Gravatar", "no email", "UNCHECKED",
                                     reason="No email recorded on the identity record"))
    return results

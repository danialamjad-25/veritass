import json, time
from urllib.parse import quote
from .base import AdapterResult, safe_get, elapsed_ms

def run(identity, api_keys, conn=None):
    name = identity.get("full_name", "")
    if not name:
        return [AdapterResult("ORCID", "no name", "UNCHECKED", reason="No candidate name recorded")]
    started = time.time()
    q = quote(f'given-and-family-names:"{name}"')
    status, text, final, err = safe_get(
        f"https://pub.orcid.org/v3.0/search/?q={q}&rows=5",
        headers={"Accept": "application/json", "User-Agent": "VeritasVerification/1.0"},
        conn=conn, cache_key=f"orcid:{name.lower()}")
    if status == 200:
        try:
            data = json.loads(text)
            found = data.get("num-found", 0)
            results = data.get("result") or []
        except Exception:
            found, results = 0, []
        personas = []
        for r in results[:3]:
            oid = r.get("orcid-identifier", {}).get("path", "")
            personas.append({"name": name, "handle": oid, "url": f"https://orcid.org/{oid}",
                             "source_group": "orcid", "platform": "ORCID"})
        if found:
            return [AdapterResult("ORCID", f'name:"{name}"', "HIT", "200",
                                  f"{found} registry record(s)", elapsed_ms(started),
                                  personas=personas,
                                  artifacts=[{"kind": "registry", "title": "ORCID search record",
                                              "url": final, "payload": {"num_found": found},
                                              "http_status": "200", "source_group": "orcid"}])]
        return [AdapterResult("ORCID", f'name:"{name}"', "MISS", "200",
                              "No registry record under this name", elapsed_ms(started))]
    return [AdapterResult("ORCID", f'name:"{name}"', "UNCHECKED", str(status or ""),
                          err or f"HTTP {status}", elapsed_ms(started))]

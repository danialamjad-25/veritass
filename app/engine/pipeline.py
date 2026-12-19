import hashlib, json
from pathlib import Path
from ..db import now_iso, audit
from . import photo as photo_engine
from ..adapters.base import safe_get_bytes
from .contacts import check_email, check_phone
from .entropy import classify_seeds, prior_bits
from .scoring import score_persona, coverage_pct, verdict_for
from .clustering import cluster_personas, why_not_second
from .contradictions import check_timeline
from ..adapters import (github_adapter, orcid_adapter, gravatar_adapter, archive_adapter,
                        search_adapter, direct_adapter, pivot_adapter, maigret_adapter)

def build_claims(identity, contact_checks, personas_scored, contradictions):
    claims = []
    for email, chk in contact_checks.get("emails", {}).items():
        claims.append({"claim": f"Email declared: {email}", "category": "Contact",
                       "evidence": chk["summary"], "source_groups": 1 if chk["mx"] == "REACHABLE" else 0,
                       "delta_bits": 0.0,
                       "verdict": "CORROBORATED" if chk["mx"] == "REACHABLE" else "UNCHECKED"})
    for phone, chk in contact_checks.get("phones", {}).items():
        claims.append({"claim": f"Telephone declared: {phone}", "category": "Contact",
                       "evidence": chk["summary"], "source_groups": 1 if chk["valid"] else 0,
                       "delta_bits": 0.0,
                       "verdict": "CORROBORATED" if chk["valid"] else "UNCHECKED"})
    for emp in identity.get("employers", []):
        claims.append({"claim": f"Employment: {emp.get('role','')} at {emp.get('org','')} "
                                f"({emp.get('start','')} – {emp.get('end','')})",
                       "category": "Employment",
                       "evidence": "Awaiting independent registry or profile correspondence",
                       "source_groups": 0, "delta_bits": 0.0, "verdict": "UNCHECKED"})
    for edu in identity.get("education", []):
        claims.append({"claim": f"Education: {edu.get('degree','')} at {edu.get('institution','')} "
                                f"({edu.get('start','')} – {edu.get('end','')})",
                       "category": "Education",
                       "evidence": "Awaiting independent registry or profile correspondence",
                       "source_groups": 0, "delta_bits": 0.0, "verdict": "UNCHECKED"})
    for row in identity.get("declared_profiles", []):
        if row.get("state") == "link":
            claims.append({"claim": f"Declared profile: {row['platform']} — {row['url']}",
                           "category": "Declared link",
                           "evidence": "Exact link provided in the CV",
                           "source_groups": 1, "delta_bits": 8.0, "verdict": "LIKELY MATCH"})
        elif row.get("state") == "username":
            claims.append({"claim": f"Declared username: {row['platform']} @{row['username']}",
                           "category": "Declared username",
                           "evidence": f"Username in CV; profile link built: {row['url']}",
                           "source_groups": 1, "delta_bits": 8.0, "verdict": "LIKELY MATCH"})
        else:
            found = [p for p in personas_scored
                     if p.get("platform") == row["platform"]
                     and p.get("found_via") == "cross-search"]
            best = max(found, key=lambda p: p.get("score", {}).get("bits", 0),
                       default=None)
            if best:
                claims.append({
                    "claim": f"{row['platform']}: cross-searched — {best.get('name','')} "
                             f"({best.get('confidence','Possible')})",
                    "category": "Cross-search",
                    "evidence": "; ".join(best.get("anchor_hits", []))
                                or "Name correspondence only",
                    "source_groups": 1, "delta_bits": 0.0,
                    "verdict": "LIKELY MATCH" if best.get("confidence") == "Likely"
                               else "POSSIBLE"})
            else:
                claims.append({"claim": f"{row['platform']}: cross-searched",
                               "category": "Cross-search",
                               "evidence": "No candidate profile returned",
                               "source_groups": 0, "delta_bits": 0.0,
                               "verdict": "UNCHECKED"})
    for flag in contradictions:
        if flag["severity"] == "CONTRADICTION":
            claims.append({"claim": flag["detail"], "category": "Discrepancy",
                           "evidence": f"Deterministic interval check: {flag['kind']}",
                           "source_groups": 1, "delta_bits": flag["delta_bits"],
                           "verdict": "CONTRADICTION"})
    return claims

def run_pipeline(conn, case_id, identity, api_keys, actor_email, adapter_mode="full",
                 extra_personas=None, on_step=None):
    fingerprint = classify_seeds(identity)
    contact_checks = {
        "emails": {e: check_email(e) for e in identity.get("emails", [])},
        "phones": {p: check_phone(p) for p in identity.get("phones", [])},
    }
    adapter_modules = []
    if adapter_mode == "full":
        adapter_modules = [
            ("direct", lambda: direct_adapter.run(identity, api_keys, conn)),
            ("github", lambda: github_adapter.run(identity, api_keys, conn)),
            ("orcid", lambda: orcid_adapter.run(identity, api_keys, conn)),
            ("gravatar", lambda: gravatar_adapter.run(identity, api_keys, conn)),
            ("archive", lambda: archive_adapter.run(identity, api_keys, conn)),
            ("search", lambda: search_adapter.run(identity, api_keys, conn)),
            ("maigret", lambda: maigret_adapter.run(identity, api_keys, conn)),
        ]
    else:
        adapter_modules = [
            ("direct", lambda: direct_adapter.run(identity, api_keys, conn)),
            ("search", lambda: search_adapter.run(identity, api_keys, conn)),
        ]

    conn.execute("DELETE FROM adapter_runs WHERE case_id=?", (case_id,))
    conn.execute("DELETE FROM artifacts WHERE case_id=?", (case_id,))
    conn.execute("DELETE FROM clusters WHERE case_id=?", (case_id,))
    conn.execute("DELETE FROM claims WHERE case_id=?", (case_id,))
    conn.execute("DELETE FROM contradictions WHERE case_id=?", (case_id,))
    conn.commit()

    personas = list(extra_personas or [])
    statuses = []
    seq = 0
    def record(result):
        nonlocal seq
        seq += 1
        statuses.append(result.status)
        conn.execute(
            "INSERT INTO adapter_runs(case_id,seq,adapter,query,status,http_status,reason,latency_ms,sha256,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (case_id, seq, result.adapter, result.query, result.status, result.http_status,
             result.reason, result.latency_ms, result.sha256[:8], now_iso()))
        for art in result.artifacts:
            payload = json.dumps(art.get("payload", {}), default=str)
            conn.execute(
                "INSERT INTO artifacts(case_id,kind,title,url,payload_json,http_status,sha256,fetched_at,source_group)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (case_id, art.get("kind", "record"), art.get("title", ""), art.get("url", ""),
                 payload, art.get("http_status", ""),
                 hashlib.sha256(payload.encode()).hexdigest(), now_iso(),
                 art.get("source_group", "")))
        conn.commit()
        if on_step:
            on_step(seq, result)

    for _name, fn in adapter_modules:
        try:
            for result in fn():
                record(result)
                personas.extend(result.personas)
        except Exception as e:
            from ..adapters.base import AdapterResult
            record(AdapterResult(_name, "", "UNCHECKED", reason=f"{type(e).__name__}: {e}"))

    # one-hop pivot after first wave
    try:
        for result in pivot_adapter.run(identity, api_keys, conn, personas=personas):
            record(result)
            personas.extend(result.personas)
    except Exception as e:
        from ..adapters.base import AdapterResult
        record(AdapterResult("One-hop pivot", "", "UNCHECKED", reason=f"{type(e).__name__}: {e}"))

    # Dedupe/merge personas by canonical URL (declared + cross-search +
    # pivot can all surface the same profile); keep the richest record.
    by_url, unique = {}, []
    for p in personas:
        key = p.get("url", "").rstrip("/").lower()
        if key and key in by_url:
            kept = by_url[key]
            for field, value in p.items():
                if value and not kept.get(field):
                    kept[field] = value
            for field in ("anchor_hits", "anchor_misses"):
                kept[field] = sorted(set(kept.get(field, []) + p.get(field, [])))
            if p.get("declared"):
                kept["declared"] = p["declared"]
                kept["found_via"] = "declared"
            continue
        if key:
            by_url[key] = p
        unique.append(p)
    personas = unique

    # --- automated photo cross-check: fetch public avatars, hash-compare ---
    photo_rows = []
    cv_photo_bytes = b""
    portrait_path = identity.get("portrait_path", "")
    if portrait_path and Path(portrait_path).exists():
        try:
            cv_photo_bytes = Path(portrait_path).read_bytes()
        except OSError:
            cv_photo_bytes = b""
    avatar_personas = [p for p in personas if p.get("avatar_url")][:6]
    for persona in avatar_personas:
        status, img_bytes, err = safe_get_bytes(persona["avatar_url"])
        label = f"{persona.get('platform','Profile')} — {persona.get('name','')}".strip(" —")
        if status == 200 and img_bytes and cv_photo_bytes:
            cmp = photo_engine.compare(cv_photo_bytes, img_bytes)
            persona["phash_dist"] = cmp["phash_dist"]
            persona["photo_stamp"] = cmp["stamp"]
            photo_rows.append({
                "label": label, "cv_photo": f"/cases/{case_id}/portrait",
                "other_photo": persona["avatar_url"],
                "phash_dist": cmp["phash_dist"], "dhash_dist": cmp["dhash_dist"],
                "crop_result": cmp["crop_result"],
                "quality": f"pHash {cmp['phash_dist']} · dHash {cmp['dhash_dist']} · "
                           f"colour {cmp.get('colorhash_dist')} · crop {cmp['crop_result']}",
                "result": cmp["result"], "stamp": cmp["stamp"]})
        elif not cv_photo_bytes:
            photo_rows.append({
                "label": label, "cv_photo": "", "other_photo": persona["avatar_url"],
                "phash_dist": None, "dhash_dist": None, "crop_result": "UNCHECKED",
                "quality": "No portrait in the CV to compare against",
                "result": "NO_CV_PHOTO", "stamp": "No Photo in CV"})
        else:
            photo_rows.append({
                "label": label, "cv_photo": f"/cases/{case_id}/portrait",
                "other_photo": persona["avatar_url"],
                "phash_dist": None, "dhash_dist": None, "crop_result": "UNCHECKED",
                "quality": f"Profile photo could not be fetched (HTTP {status or err})",
                "result": "UNCHECKED", "stamp": "UNCHECKED"})
    if not photo_rows:
        photo_rows.append({
            "label": "Photo cross-check",
            "cv_photo": f"/cases/{case_id}/portrait" if cv_photo_bytes else "",
            "other_photo": "", "phash_dist": None, "dhash_dist": None,
            "crop_result": "UNCHECKED",
            "quality": "No public profile photo was retrieved for comparison"
                       if cv_photo_bytes else "No portrait in the CV",
            "result": "UNCHECKED" if cv_photo_bytes else "NO_CV_PHOTO",
            "stamp": "UNCHECKED" if cv_photo_bytes else "No Photo in CV"})
    conn.execute("DELETE FROM photo_checks WHERE case_id=?", (case_id,))
    for i, row in enumerate(photo_rows):
        conn.execute(
            "INSERT INTO photo_checks(case_id,label,cv_photo,other_photo,phash_dist,"
            "dhash_dist,crop_result,quality,result,human_verdict,sort_order)"
            " VALUES(?,?,?,?,?,?,?,?,?,'',?)",
            (case_id, row["label"], row["cv_photo"], row["other_photo"],
             row["phash_dist"], row["dhash_dist"], row["crop_result"],
             row["quality"], row["result"], i))
    conn.commit()

    for idx, p in enumerate(personas):
        p["id"] = p.get("id", idx + 1)
        p["score"] = score_persona(identity, p)
        bits = p["score"]["bits"]
        p["confidence"] = ("Declared" if p.get("declared")
                           else "Likely" if bits >= 4.0
                           else "Possible" if bits >= 1.0 else "Weak")
    personas.sort(key=lambda p: p["score"]["bits"], reverse=True)

    clustered = cluster_personas(personas)
    for cluster in clustered["clusters"]:
        cluster["members"].sort(key=lambda p: p.get("score", {}).get("bits", 0),
                                reverse=True)
    clusters = clustered["clusters"]
    why_not = why_not_second(clusters)

    contradictions = check_timeline(identity, personas)
    for p in personas:
        for flag in p["score"]["hard_flags"]:
            if flag == "DUPLICATE_IMAGE_ALERT":
                contradictions.append({
                    "kind": "DUPLICATE_IMAGE_ALERT", "severity": "CONTRADICTION",
                    "detail": "Duplicate image hash detected under a distinct name. "
                              "Escalated for ownership review — not proof of identity.",
                    "delta_bits": -4.0})
    # dedupe contradictions
    seen_c, uniq_c = set(), []
    for c in contradictions:
        if c["detail"] not in seen_c:
            seen_c.add(c["detail"]); uniq_c.append(c)
    contradictions = uniq_c

    hard_flags = [c for c in contradictions if c["severity"] == "CONTRADICTION"]
    primary = clusters[0] if clusters else None
    primary_bits = primary["score_bits"] if primary else prior_bits(identity.get("full_name", ""))
    primary_persona = primary["members"][0] if primary and primary["members"] else None
    source_groups = primary_persona["score"]["independent_source_groups"] if primary_persona else 0
    coverage = coverage_pct(statuses)
    verdict = verdict_for(primary_bits, source_groups,
                          [c["kind"] for c in hard_flags],
                          any_miss=any(s == "MISS" for s in statuses))

    claims = build_claims(identity, contact_checks, personas, contradictions)
    for i, claim in enumerate(claims):
        conn.execute(
            "INSERT INTO claims(case_id,claim,category,evidence,source_groups,delta_bits,verdict,sort_order)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (case_id, claim["claim"], claim["category"], claim["evidence"],
             claim["source_groups"], claim["delta_bits"], claim["verdict"], i))
    for i, cluster in enumerate(clusters):
        data = {"members": cluster["members"], "why_not": why_not if i == 0 else [],
                "cannot_link_pairs": clustered["cannot_link_pairs"],
                "bridges": clustered["bridges"]}
        conn.execute("INSERT INTO clusters(case_id,label,score_bits,data_json,sort_order) VALUES(?,?,?,?,?)",
                     (case_id, cluster["label"], cluster["score_bits"],
                      json.dumps(data, default=str), i))
    for i, c in enumerate(contradictions):
        conn.execute(
            "INSERT INTO contradictions(case_id,kind,severity,detail,delta_bits,include_in_reply,sort_order)"
            " VALUES(?,?,?,?,?,?,?)",
            (case_id, c["kind"], c["severity"], c["detail"], c["delta_bits"],
             1 if c["severity"] == "CONTRADICTION" else 0, i))

    unchecked = sum(1 for s in statuses if s == "UNCHECKED")
    checks_done = sum(1 for s in statuses if s in ("HIT", "MISS"))
    photo_stamp = photo_rows[0]["stamp"] if photo_rows else "UNCHECKED"
    declared_n = sum(1 for r in identity.get("declared_profiles", [])
                     if r.get("state") in ("link", "username"))
    brief = (f"Verdict {verdict}. Evidence strength {primary_bits:+.1f} bits across "
             f"{source_groups} independent source group(s); {checks_done}/{len(statuses)} "
             f"checks completed ({unchecked} unchecked). {declared_n} profile(s) declared "
             f"in the CV. Photo cross-check: {photo_stamp}. "
             f"{len(hard_flags)} hard contradiction(s) on file. "
             + ("Recommended next step: ask the candidate to clarify the flagged "
                "contradiction(s) before proceeding." if hard_flags else
                "Recommended next step: confirm ownership with the candidate "
                "confirmation code, then proceed."))
    metrics = {"contact_checks": contact_checks, "fingerprint": fingerprint,
               "unchecked": unchecked, "total_sources": len(statuses),
               "checks_completed": checks_done, "checks_total": len(statuses),
               "photo_stamp": photo_stamp,
               "declared_profiles": identity.get("declared_profiles", []),
               "why_not": why_not, "cannot_link_pairs": clustered["cannot_link_pairs"]}
    conn.execute(
        "UPDATE cases SET verdict=?, confidence_bits=?, coverage_pct=?, source_groups=?,"
        " hard_flags=?, brief=?, metrics_json=?, status='complete', completed_at=? WHERE id=?",
        (verdict, primary_bits, coverage, source_groups, len(hard_flags), brief,
         json.dumps(metrics, default=str), now_iso(), case_id))
    conn.execute("UPDATE identity_records SET fingerprint_json=?, updated_at=? WHERE case_id=?",
                 (json.dumps(fingerprint, default=str), now_iso(), case_id))
    audit(conn, case_id, actor_email, "examination_completed", f"case:{case_id}",
          f"verdict={verdict} bits={primary_bits:+.1f} coverage={coverage}%")
    conn.commit()
    return {"verdict": verdict, "bits": primary_bits, "coverage": coverage,
            "source_groups": source_groups, "hard_flags": len(hard_flags), "brief": brief}

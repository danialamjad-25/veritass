from .normalize import fold, token_jaccard
from .entropy import prior_bits, handle_passes_gate

try:
    from rapidfuzz import fuzz
    def name_similarity(a, b): return fuzz.token_sort_ratio(fold(a), fold(b))
except Exception:
    import difflib
    def name_similarity(a, b):
        return difflib.SequenceMatcher(None, fold(a), fold(b)).ratio() * 100

WEIGHTS = {
    "verified_cv_url": 8.0, "exact_email": 9.0, "unique_project": 6.5,
    "mutual_link": 5.0, "exact_image_same_name": 5.5, "exact_image_diff_name": -4.0,
    "employer_role": 3.5, "employer_role_rare": 4.5, "conflicting_role": -1.5,
    "university_grad_year": 3.0, "conflicting_degree": -3.5,
    "high_entropy_handle": 2.5, "city": 1.0, "country": 0.5,
    "country_mismatch_onsite": -4.0, "timeline_impossibility": -5.0,
    "incompatible_domain": -6.0,
}

def score_persona(identity: dict, persona: dict, stage: int = 4) -> dict:
    """Fellegi-Sunter log-odds. stage controls ablation signal groups:
    1 name-only, 2 +rare anchors, 3 +negative penalties, 4 +photo/pivot."""
    signals = []
    seen_groups = set()
    hard_flags = []
    prior = prior_bits(identity.get("full_name", ""), persona.get("search_hits", 0))
    total = prior
    signals.append({"label": "Name-frequency prior", "delta": prior, "group": "prior"})

    def add(label, delta, group, key):
        nonlocal total
        dedup_key = (key, group)
        if dedup_key in seen_groups:
            return
        seen_groups.add(dedup_key)
        total += delta
        signals.append({"label": label, "delta": delta, "group": group})

    sim = name_similarity(identity.get("full_name", ""), persona.get("name", ""))
    if stage >= 1 and sim >= 78:
        add(f"Name correspondence ({sim:.0f})", 1.0, "name", "name")

    if stage >= 2:
        emails = [e.lower() for e in identity.get("emails", [])]
        if persona.get("email", "").lower() in emails and persona.get("email"):
            add("Exact email correspondence", WEIGHTS["exact_email"], persona.get("signal_groups", {}).get("email", "email"), "email")
        cv_urls = {l.get("url", "").rstrip("/").lower() for l in identity.get("links", [])}
        if persona.get("url", "").rstrip("/").lower() in cv_urls and persona.get("url"):
            add("Declared CV URL verified", WEIGHTS["verified_cv_url"], persona.get("signal_groups", {}).get("url", "url"), "url")
        for proj in identity.get("projects", []):
            if proj and persona.get("project") and token_jaccard(proj, persona["project"]) >= 0.85:
                add("Unique project / credential correspondence", WEIGHTS["unique_project"],
                    persona.get("signal_groups", {}).get("project", "project"), "project")
        for emp in identity.get("employers", []):
            if emp.get("org") and persona.get("employer") and \
                    name_similarity(emp["org"], persona["employer"]) >= 82:
                rare = len(emp["org"]) > 14
                add(f"Employer correspondence: {emp['org']}",
                    WEIGHTS["employer_role_rare"] if rare else WEIGHTS["employer_role"],
                    persona.get("signal_groups", {}).get("employer", "employer"), "employer")
        for edu in identity.get("education", []):
            if edu.get("institution") and persona.get("university") and \
                    name_similarity(edu["institution"], persona["university"]) >= 82:
                try:
                    dy = abs(int(str(edu.get("end", ""))[:4]) - int(persona.get("grad_year", 0)))
                except (ValueError, TypeError):
                    dy = 99
                if dy <= 1:
                    add("University and graduation year correspondence",
                        WEIGHTS["university_grad_year"], persona.get("signal_groups", {}).get("education", "education"), "education")
        handle = persona.get("handle", "")
        if handle and handle in identity.get("handles", []) and handle_passes_gate(handle):
            add(f"High-entropy handle correspondence (@{handle})",
                WEIGHTS["high_entropy_handle"], persona.get("signal_groups", {}).get("handle", "handle"), "handle")
        if persona.get("title") and identity.get("current_title") and \
                fold(persona["title"]) == fold(identity["current_title"]):
            add(f"Title correspondence: {persona['title']}", 1.5,
                persona.get("signal_groups", {}).get("title", "title"), "title")
        if identity.get("city") and persona.get("city") and fold(identity["city"]) == fold(persona["city"]):
            add("City correspondence", WEIGHTS["city"], persona.get("signal_groups", {}).get("city", "city"), "city")
        if identity.get("country") and persona.get("country") and \
                fold(identity["country"]) == fold(persona["country"]):
            add("Country correspondence", WEIGHTS["country"], persona.get("signal_groups", {}).get("country", "country"), "country")

    if stage >= 3:
        if persona.get("conflicting_role"):
            add("Explicit conflicting full-time role in same period",
                WEIGHTS["conflicting_role"], persona.get("signal_groups", {}).get("conflict", "conflict"), "conflicting_role")
        if persona.get("conflicting_degree"):
            add("Explicit conflicting degree or years", WEIGHTS["conflicting_degree"],
                persona.get("signal_groups", {}).get("conflict", "conflict"), "conflicting_degree")
        if persona.get("country_mismatch_onsite"):
            add("Country mismatch during on-site tenure", WEIGHTS["country_mismatch_onsite"],
                persona.get("signal_groups", {}).get("conflict", "conflict"), "country_mismatch")
        if persona.get("timeline_impossibility"):
            add("Timeline impossibility", WEIGHTS["timeline_impossibility"],
                persona.get("signal_groups", {}).get("timeline", "timeline"), "timeline")
            hard_flags.append("TIMELINE_IMPOSSIBILITY")
        if persona.get("incompatible_domain"):
            add("Incompatible professional domain", WEIGHTS["incompatible_domain"],
                persona.get("signal_groups", {}).get("domain", "domain"), "domain")
            hard_flags.append("INCOMPATIBLE_DOMAIN")

    if stage >= 4:
        if persona.get("mutual_link"):
            add("Mutual one-hop link correspondence", WEIGHTS["mutual_link"],
                persona.get("signal_groups", {}).get("pivot", "pivot"), "mutual_link")
        dist = persona.get("phash_dist")
        if dist is not None and dist <= 4:
            if sim >= 78:
                add(f"Exact image reuse (pHash distance {dist})", WEIGHTS["exact_image_same_name"],
                    persona.get("signal_groups", {}).get("photo", "photo"), "photo")
            elif sim < 60:
                add(f"Duplicate image under distinct name (pHash distance {dist})",
                    WEIGHTS["exact_image_diff_name"], persona.get("signal_groups", {}).get("photo", "photo"), "photo")
                hard_flags.append("DUPLICATE_IMAGE_ALERT")

    groups = {s["group"] for s in signals if s["group"] not in ("prior", "name") and s["delta"] > 0}
    return {"bits": round(total, 2), "prior_bits": prior, "signals": signals,
            "independent_source_groups": len(groups), "hard_flags": hard_flags,
            "name_similarity": round(sim, 1)}

def coverage_pct(statuses) -> int:
    total = max(1, len(statuses))
    checked = sum(1 for s in statuses if s in ("HIT", "MISS"))
    return round(100 * checked / total)

def verdict_for(bits, source_groups, hard_flags, self_attested=False, any_miss=False):
    if self_attested:
        return "VERIFIED (SELF-ATTESTED)"
    if hard_flags:
        return "CONTRADICTION"
    if bits >= 8.0 and source_groups >= 2:
        return "CORROBORATED"
    if bits >= 4.0:
        return "LIKELY MATCH"
    if bits >= 1.0:
        return "POSSIBLE"
    if any_miss:
        return "NOT FOUND"
    return "UNCHECKED"

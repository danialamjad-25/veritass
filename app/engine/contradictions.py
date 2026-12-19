from .normalize import parse_interval, fold

SKIP_MODES = {"remote", "part-time", "part time", "contract", "consulting", "advisory", "hybrid"}

def _flag(kind, severity, grade, detail, delta):
    return {"kind": kind, "severity": severity, "grade": grade,
            "detail": detail, "delta_bits": delta}

def check_timeline(identity: dict, personas=None):
    """Deterministic contradiction engine. severity CONTRADICTION = hard flag;
    NOTE = clarify. grade: Clarify / High-Priority / Critical."""
    flags = []
    employers = identity.get("employers", [])
    intervals = []
    for emp in employers:
        start, end = parse_interval(emp.get("start", ""), emp.get("end", ""))
        if start and end and end < start:
            flags.append(_flag("INVALID_DATE_RANGE", "CONTRADICTION", "Critical",
                f"Employment at {emp.get('org','')} ends before it begins.", -5.0))
        intervals.append((emp, start, end))
    for edu in identity.get("education", []):
        start, end = parse_interval(str(edu.get("start", "")), str(edu.get("end", "")))
        if start and end and end < start:
            flags.append(_flag("INVALID_DEGREE_DATES", "CONTRADICTION", "Critical",
                f"Degree at {edu.get('institution','')} ends before it begins.", -5.0))
    for i in range(len(intervals)):
        for j in range(i + 1, len(intervals)):
            a, a_start, a_end = intervals[i]
            b, b_start, b_end = intervals[j]
            if not all([a_start, a_end, b_start, b_end]):
                continue
            if fold(a.get("mode", "on-site")) in SKIP_MODES or \
               fold(b.get("mode", "on-site")) in SKIP_MODES:
                continue
            overlap = min(a_end, b_end) - max(a_start, b_start)
            if overlap < 3:
                continue
            city_a, city_b = fold(a.get("city", "")), fold(b.get("city", ""))
            country_a = fold(a.get("country", "") or identity.get("country", ""))
            country_b = fold(b.get("country", "") or identity.get("country", ""))
            diff_place = (city_a and city_b and city_a != city_b) or \
                         (country_a and country_b and country_a != country_b)
            if diff_place:
                flags.append(_flag("IMPOSSIBLE_TENURE_OVERLAP", "CONTRADICTION", "Critical",
                    f"Full-time on-site tenure at {a.get('org','')} "
                    f"({a.get('city','') or a.get('country','')}) overlaps "
                    f"{b.get('org','')} ({b.get('city','') or b.get('country','')}) "
                    f"by {overlap} months.", -5.0))
            else:
                flags.append(_flag("OVERLAPPING_ROLES", "NOTE", "Clarify",
                    f"Roles at {a.get('org','')} and {b.get('org','')} overlap by "
                    f"{overlap} months; confirm whether either was part-time.", 0.0))
    dated = sorted([(s, e, emp) for emp, s, e in intervals if s and e], key=lambda x: x[0])
    # gaps measured against the furthest end seen so far (overlap-safe)
    furthest_end, furthest_emp = None, None
    for s, e, emp in dated:
        if furthest_end is not None and s - furthest_end > 6:
            flags.append(_flag("TIMELINE_GAP", "NOTE", "Clarify",
                f"{s - furthest_end}-month interval between {furthest_emp.get('org','')} "
                f"and {emp.get('org','')}.", 0.0))
        if furthest_end is None or e > furthest_end:
            furthest_end, furthest_emp = e, emp
    claimed = identity.get("claimed_years")
    if claimed and dated:
        span_years = (max(e for _, e, _ in dated) - min(s for s, _, _ in dated)) / 12
        if float(claimed) > span_years + 2:
            flags.append(_flag("INFLATED_YEARS", "NOTE", "High-Priority",
                f"Declared {claimed} years of experience; dated employment spans "
                f"approximately {span_years:.1f} years.", 0.0))
    # Cross-checks against found profiles
    for persona in personas or []:
        if persona.get("conflicting_degree"):
            flags.append(_flag("DEGREE_MISMATCH", "CONTRADICTION", "High-Priority",
                f"Found profile ({persona.get('platform','')}) records a degree or "
                f"graduation year that conflicts with the CV.", -3.5))
        if persona.get("conflicting_role"):
            flags.append(_flag("TITLE_INFLATION", "NOTE", "High-Priority",
                f"Found profile ({persona.get('platform','')}) records a different "
                f"title for the same period than the CV claims.", -1.5))
        if persona.get("domain_unreachable"):
            flags.append(_flag("UNREACHABLE_DOMAIN", "NOTE", "High-Priority",
                f"Declared domain for {persona.get('platform','profile')} did not "
                f"resolve to a live record.", 0.0))
    # dedupe by detail
    seen, out = set(), []
    for f in flags:
        if f["detail"] not in seen:
            seen.add(f["detail"]); out.append(f)
    return out

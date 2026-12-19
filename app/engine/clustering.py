from .normalize import fold

def cannot_link(a: dict, b: dict):
    reasons = []
    if a.get("domain") and b.get("domain") and fold(a["domain"]) != fold(b["domain"]) \
            and a.get("domain_incompatible") and b.get("domain_incompatible"):
        reasons.append("incompatible professional domains")
    try:
        if a.get("university") and b.get("university") and \
                fold(a["university"]) == fold(b["university"]) and \
                abs(int(a.get("grad_year", 0)) - int(b.get("grad_year", 0))) > 3:
            reasons.append("same degree institution, graduation years differ by more than 3")
    except (ValueError, TypeError):
        pass
    if a.get("onsite_country") and b.get("onsite_country") and \
            fold(a["onsite_country"]) != fold(b["onsite_country"]) and \
            a.get("tenure_overlap_months", 0) >= 3:
        reasons.append("conflicting full-time on-site tenure in different countries")
    if a.get("personal_domain") and b.get("personal_domain") and \
            a["personal_domain"] != b["personal_domain"] and a.get("domain_verified") and b.get("domain_verified"):
        reasons.append("conflicting verified personal domains")
    if a.get("cannot_link_with") and b.get("id") in a["cannot_link_with"]:
        reasons.append("explicit cannot-link evidence")
    return reasons

def can_link_weight(a: dict, b: dict) -> float:
    w = 0.0
    if a.get("email") and a["email"].lower() == (b.get("email") or "").lower():
        w = max(w, 9.0)
    if a.get("mutual_link") and b.get("url") and a.get("linked_url") == b["url"]:
        w = max(w, 5.0)
    if a.get("phash") and a["phash"] == b.get("phash"):
        w = max(w, 5.0)
    if a.get("employer") and b.get("employer") and fold(a["employer"]) == fold(b["employer"]) and \
            a.get("university") and fold(a.get("university", "")) == fold(b.get("university", "")) and \
            str(a.get("grad_year")) == str(b.get("grad_year")):
        w = max(w, 4.0)
    if a.get("handle") and a["handle"] == b.get("handle"):
        w = max(w, 3.0)
    if a.get("cluster_hint") and a["cluster_hint"] == b.get("cluster_hint"):
        w = max(w, 4.0)
    return w

def cluster_personas(personas):
    n = len(personas)
    cannot = {}
    for i in range(n):
        for j in range(i + 1, n):
            reasons = cannot_link(personas[i], personas[j])
            if reasons:
                cannot[(i, j)] = reasons
                cannot[(j, i)] = reasons
    edges = []
    for i in range(n):
        for j in range(i + 1, n):
            w = can_link_weight(personas[i], personas[j])
            if w >= 2.0:
                edges.append((w, i, j))
    edges.sort(reverse=True)
    clusters = [[i] for i in range(n)]
    bridges = []
    def find(idx):
        for c in clusters:
            if idx in c:
                return c
        return None
    for w, i, j in edges:
        ca, cb = find(i), find(j)
        if ca is cb:
            continue
        blocked = any((x, y) in cannot for x in ca for y in cb)
        if blocked:
            bridges.append({"a": personas[i].get("name", ""), "b": personas[j].get("name", ""),
                            "weight": w, "reason": "cannot-link edge prevents merge"})
            continue
        ca.extend(cb)
        clusters.remove(cb)
    result = []
    for members in clusters:
        member_personas = [personas[m] for m in members]
        score = max((p.get("score", {}).get("bits", 0) for p in member_personas), default=0)
        result.append({"members": member_personas, "score_bits": score,
                       "member_indexes": members})
    result.sort(key=lambda c: c["score_bits"], reverse=True)
    labels = ["Person A — Primary", "Person B", "Person C", "Person D"]
    ambiguous = []
    ranked = []
    for c in result:
        if len(c["members"]) == 1 and c["score_bits"] < 1.0 and len(result) > 1:
            ambiguous.extend(c["members"])
        else:
            ranked.append(c)
    for idx, c in enumerate(ranked):
        c["label"] = labels[idx] if idx < len(labels) else f"Person {idx + 1}"
    if ambiguous:
        ranked.append({"label": "Ambiguous / Unassigned", "members": ambiguous,
                       "score_bits": max((p.get("score", {}).get("bits", 0) for p in ambiguous), default=0),
                       "member_indexes": []})
    cannot_pairs = [{"a": personas[i].get("name", ""), "b": personas[j].get("name", ""),
                     "reasons": r} for (i, j), r in cannot.items() if i < j]
    return {"clusters": ranked, "cannot_link_pairs": cannot_pairs, "bridges": bridges}

def why_not_second(clusters):
    ranked = [c for c in clusters if c["label"] != "Ambiguous / Unassigned"]
    if len(ranked) < 2:
        return []
    top = ranked[0]["members"][0]
    second = ranked[1]["members"][0]
    diffs = []
    fields = [("city", "City", -1.0), ("country", "Country", -4.0),
              ("grad_year", "Graduation year", -3.5), ("employer", "Employer", -1.5),
              ("domain", "Professional domain", -6.0), ("phash_dist", "Portrait pHash distance", -4.0),
              ("university", "University", -3.5)]
    for field, label, delta in fields:
        tv, sv = top.get(field), second.get(field)
        if tv and sv and str(tv) != str(sv):
            diffs.append({"field": label, "primary": str(tv), "runner_up": str(sv),
                          "delta_bits": delta})
    return diffs[:3]

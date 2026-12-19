import math, re
from collections import Counter
from .normalize import fold

COMMON_NAMES = {
    "muhammad", "ali", "khan", "ahmed", "ahmad", "hassan", "hussein", "usman",
    "omar", "bilal", "sara", "ayesha", "fatima", "john", "smith", "james",
    "david", "michael", "patel", "kumar", "singh", "chen", "wang", "li",
    "lee", "zhang", "garcia", "martinez", "brown", "williams", "jones", "davis",
}

def shannon_entropy(s: str) -> float:
    s = (s or "").lower()
    if not s:
        return 0.0
    counts = Counter(s)
    n = len(s)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())

def handle_tier(handle: str) -> int:
    h = re.sub(r"[^a-z0-9._-]", "", (handle or "").lower())
    if not h:
        return 3
    m = re.match(r"^([a-z]+)[._-]?([a-z]+)\d{0,3}$", h)
    common_pattern = bool(m and m.group(1) in COMMON_NAMES and m.group(2) in COMMON_NAMES)
    if len(h) >= 7 and shannon_entropy(h) >= 2.8 and not common_pattern:
        return 1 if shannon_entropy(h) >= 3.2 and len(h) >= 9 else 2
    return 3

def handle_passes_gate(handle: str) -> bool:
    return handle_tier(handle) in (1, 2)

def prior_bits(full_name: str, search_hits: int = 0) -> float:
    tokens = [t for t in fold(full_name).split() if len(t) > 1]
    common = [t for t in tokens if t in COMMON_NAMES]
    if search_hits > 25 or len(common) >= 2:
        return -4.0
    if len(common) == 1:
        return -2.0
    return 0.0

def classify_seeds(identity: dict) -> dict:
    tier1, tier2, tier3 = [], [], []
    for email in identity.get("emails", []):
        tier1.append(f"Exact email: {email}")
    for link in identity.get("links", []):
        tier1.append(f"Declared URL: {link.get('url','')}")
    for proj in identity.get("projects", []):
        if proj.strip():
            tier1.append(f"Project / credential: {proj}")
    for emp in identity.get("employers", []):
        org = emp.get("org", "")
        if org:
            (tier2 if len(org) > 10 else tier3).append(f"Employer anchor: {org}")
    for edu in identity.get("education", []):
        if edu.get("institution"):
            tier2.append(f"Education anchor: {edu['institution']} {edu.get('end','')}".strip())
    for handle in identity.get("handles", []):
        t = handle_tier(handle)
        (tier1 if t == 1 else tier2 if t == 2 else tier3).append(
            f"Handle @{handle} (entropy {shannon_entropy(handle):.2f})")
    name = identity.get("full_name", "")
    if name:
        pb = prior_bits(name)
        (tier3 if pb < 0 else tier2).append(f"Name: {name} (prior {pb:+.1f} bits)")
    if identity.get("city"):
        tier3.append(f"City: {identity['city']}")
    return {"tier1": tier1, "tier2": tier2, "tier3": tier3, "prior_bits": prior_bits(name)}

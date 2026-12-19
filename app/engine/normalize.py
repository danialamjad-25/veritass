import re, unicodedata

TRANSLITERATION_GROUPS = [
    ["muhammad", "mohammad", "mohd", "m."],
    ["ahmed", "ahmad"], ["syed", "sayed"], ["hassan", "hasan"],
    ["hussain", "hussein"], ["usman", "uthman"], ["ayesha", "aisha"],
    ["fatima", "fatimah"], ["zeeshan", "zishan"], ["tariq", "tarik"],
    ["zain", "zane"], ["bilal", "belal"], ["omer", "umar"],
]
ACRONYMS = {
    "uol": "University of Lahore",
    "nust": "National University of Sciences and Technology",
    "fast": "National University of Computer and Emerging Sciences",
    "fast-nuces": "National University of Computer and Emerging Sciences",
    "lums": "Lahore University of Management Sciences",
    "uet": "University of Engineering and Technology",
    "comsats": "COMSATS University",
    "mit": "Massachusetts Institute of Technology",
    "cs": "Computer Science", "se": "Software Engineering", "ml": "Machine Learning",
}

def normalize_text(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").strip()

def fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", normalize_text(s).lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9 ]+", " ", s).strip()

def expand_acronyms(s: str) -> str:
    out = s or ""
    for abbr, full in ACRONYMS.items():
        out = re.sub(rf"\b{re.escape(abbr)}\b", full, out, flags=re.IGNORECASE)
    return out

def name_variants(full_name: str, limit: int = 6):
    name = normalize_text(full_name)
    if not name:
        return []
    variants = [name]
    tokens = name.split()
    lowered = [t.lower().strip(".") for t in tokens]
    for group in TRANSLITERATION_GROUPS:
        for i, tok in enumerate(lowered):
            if tok in group:
                for alt in group:
                    if alt != tok:
                        new = tokens[:]
                        new[i] = alt.rstrip(".").capitalize() if alt != "m." else "M."
                        cand = " ".join(new)
                        if cand not in variants:
                            variants.append(cand)
    if len(tokens) >= 3:
        short = f"{tokens[0]} {tokens[-1]}"
        if short not in variants:
            variants.append(short)
        initial = f"{tokens[0][0]}. {tokens[-1]}"
        if initial not in variants:
            variants.append(initial)
    return variants[:limit]

def parse_interval(start: str, end: str):
    def to_month(v, is_end=False):
        v = (v or "").strip().lower()
        if v in ("present", "current", "now", ""):
            from datetime import date
            t = date.today()
            return t.year * 12 + t.month
        m = re.match(r"(\d{4})-(\d{1,2})", v)
        if m:
            return int(m.group(1)) * 12 + int(m.group(2))
        m = re.match(r"(\d{4})", v)
        if m:
            return int(m.group(1)) * 12 + (12 if is_end else 1)
        return None
    return to_month(start), to_month(end, is_end=True)

def token_jaccard(a: str, b: str) -> float:
    sa, sb = set(fold(a).split()), set(fold(b).split())
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)

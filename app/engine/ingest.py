import hashlib, io, re, uuid
from pathlib import Path
from .contacts import EMAIL_RE, PHONE_RE, generate_handles
from .normalize import name_variants, expand_acronyms
from . import photo as photo_engine
from .. import config

try:
    import pytesseract  # optional
except Exception:
    pytesseract = None
try:
    import cv2  # optional
except Exception:
    cv2 = None

URL_RE = re.compile(r"https?://[^\s)>\]]+|(?:www\.)?[a-z0-9-]+\.(?:com|io|dev|org|net|me|co)/[^\s)>\]]+", re.I)
DATE_RANGE_RE = re.compile(
    r"(\d{4})(?:[-/](\d{1,2}))?\s*(?:-|–|—|to)\s*(present|current|\d{4})(?:[-/](\d{1,2}))?", re.I)

def _platform(url: str) -> str:
    u = url.lower()
    for name in ("linkedin", "github", "instagram", "facebook", "orcid", "gitlab", "behance", "twitter"):
        if name in u:
            return {"Github": "GitHub", "Linkedin": "LinkedIn", "Orcid": "ORCID", "Twitter": "X"}.get(name.capitalize(), name.capitalize())
    return "Website"

def parse_pdf(data: bytes):
    text_parts, links, metadata, images = [], [], {}, []
    hidden = "Clean"
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        meta = reader.metadata or {}
        metadata = {"author": str(meta.get("/Author", "") or ""),
                    "creator": str(meta.get("/Creator", "") or ""),
                    "creation_date": str(meta.get("/CreationDate", "") or ""),
                    "mod_date": str(meta.get("/ModDate", "") or "")}
        for page in reader.pages:
            text_parts.append(page.extract_text() or "")
            annots = page.get("/Annots") or []
            for annot in annots:
                try:
                    obj = annot.get_object()
                    action = obj.get("/A") or {}
                    uri = action.get("/URI")
                    if uri:
                        links.append({"url": str(uri), "platform": _platform(str(uri)),
                                      "source": "EMBEDDED HYPERLINK"})
                except Exception:
                    continue
            try:
                for image in page.images:
                    try:
                        images.append(image.data)
                    except Exception:
                        continue
            except Exception:
                pass
    except Exception:
        pass
    try:
        import pdfplumber
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if not any(text_parts):
                text_parts = [(p.extract_text() or "") for p in pdf.pages]
            for page in pdf.pages:
                for ch in page.chars:
                    size = ch.get("size", 10)
                    color = ch.get("non_stroking_color")
                    if size < 4 or color == (1, 1, 1) or color == 1:
                        hidden = "Anomalous tiny/white text detected"
                        break
    except Exception:
        pass
    return "\n".join(text_parts), links, metadata, images, hidden

def parse_docx(data: bytes):
    text_parts, links, images = [], [], []
    try:
        import docx
        doc = docx.Document(io.BytesIO(data))
        text_parts = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                text_parts.append(" | ".join(c.text for c in row.cells))
        for rel in doc.part.rels.values():
            if "hyperlink" in rel.reltype:
                links.append({"url": rel.target_ref, "platform": _platform(rel.target_ref),
                              "source": "EMBEDDED HYPERLINK"})
        for rel in doc.part.rels.values():
            if "image" in rel.reltype:
                try:
                    images.append(rel.target_part.blob)
                except Exception:
                    pass
    except Exception:
        pass
    return "\n".join(text_parts), links, {}, images, "Clean"

PLATFORMS = [
    ("LinkedIn", "linkedin.com/in/{u}"),
    ("GitHub", "github.com/{u}"),
    ("Instagram", "instagram.com/{u}"),
    ("Facebook", "facebook.com/{u}"),
    ("X", "x.com/{u}"),
]
_PLATFORM_ALIASES = {"linkedin": "LinkedIn", "github": "GitHub", "gitlab": "GitHub",
                     "instagram": "Instagram", "facebook": "Facebook",
                     "twitter": "X", "x": "X", "portfolio": "Portfolio",
                     "website": "Portfolio", "orcid": "ORCID"}
_USERNAME_RE = re.compile(
    r"(?im)^\s*(linkedin|github|gitlab|instagram|facebook|twitter|x|portfolio|website|orcid)"
    r"\s*[:\-]\s*@?([A-Za-z0-9][A-Za-z0-9._\-]{1,60})\s*$")
_HANDLE_IN_PROSE_RE = re.compile(
    r"(?i)\b(linkedin|github|instagram|facebook|twitter)\b[^\n]{0,24}?@([A-Za-z0-9][A-Za-z0-9._\-]{1,60})")

def build_profile_url(platform: str, username: str) -> str:
    username = (username or "").strip().lstrip("@").strip("/")
    for name, template in PLATFORMS:
        if name == platform:
            return "https://" + template.format(u=username)
    if platform == "ORCID":
        return f"https://orcid.org/{username}"
    return ""

def _handle_from_url(url: str) -> str:
    path = re.sub(r"^https?://[^/]+/", "", url or "").strip("/")
    parts = [x for x in path.split("/") if x and x not in ("in", "pub")]
    return parts[0] if parts else ""

def declared_profiles(text: str, links: list) -> list:
    """Three states per platform: link in CV / username in CV (link built) /
    nothing in CV. Returns rows for LinkedIn, GitHub, Instagram, Facebook, X
    plus Portfolio/ORCID when declared."""
    found = {}
    for link in links:
        platform = _PLATFORM_ALIASES.get((link.get("platform") or "").lower(),
                                         link.get("platform") or "Portfolio")
        if platform == "Website":
            platform = "Portfolio"
        if platform not in found:
            found[platform] = {"platform": platform, "state": "link",
                               "username": _handle_from_url(link["url"]),
                               "url": link["url"], "source": link.get("source", "PLAIN TEXT")}
    for regex in (_USERNAME_RE, _HANDLE_IN_PROSE_RE):
        for m in regex.finditer(text or ""):
            platform = _PLATFORM_ALIASES.get(m.group(1).lower(), m.group(1))
            username = m.group(2).strip(".,;")
            if platform in found or username.lower() in ("http", "https", "www"):
                continue
            url = build_profile_url(platform, username)
            if url:
                found[platform] = {"platform": platform, "state": "username",
                                   "username": username, "url": url,
                                   "source": "USERNAME IN CV"}
    rows = []
    for platform, _t in PLATFORMS:
        rows.append(found.get(platform) or
                    {"platform": platform, "state": "nothing", "username": "", "url": "",
                     "source": ""})
    for platform in ("Portfolio", "ORCID"):
        if platform in found:
            rows.append(found[platform])
    return rows

_SECTION_HEADS = ("professional summary", "summary", "work experience", "experience",
                  "employment", "education", "skills", "projects", "certifications",
                  "projects and certifications", "references", "languages")
_MODE_WORDS = ("remote", "hybrid", "on-site", "onsite", "part-time", "part time",
               "contract", "consulting", "advisory", "full-time", "full time")

def _split_role_org(line: str):
    parts = [x.strip() for x in re.split(r"\s+[—–-]\s+|\s+at\s+|\s*\|\s*", line) if x.strip()]
    if len(parts) >= 2:
        return parts[0], parts[-1]
    return "", line.strip()

def extract_identity(text: str, embedded_links, target_role: str = "") -> dict:
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    emails = list(dict.fromkeys(m.group(0).lower() for m in EMAIL_RE.finditer(text)))
    phones = []
    for m in PHONE_RE.finditer(text):
        cand = m.group(0).strip()
        digits = re.sub(r"\D", "", cand)
        if 9 <= len(digits) <= 15 and cand not in phones:
            phones.append(cand)
    links = list(embedded_links)
    seen = {l["url"].rstrip("/").lower() for l in links}
    for m in URL_RE.finditer(text):
        url = m.group(0).rstrip(".,;")
        if "@" in url:
            continue
        full = url if url.startswith("http") else "https://" + url
        if full.rstrip("/").lower() not in seen:
            links.append({"url": full, "platform": _platform(full), "source": "PLAIN TEXT"})
            seen.add(full.rstrip("/").lower())
    # Username-only declarations become built links, clearly sourced.
    profiles = declared_profiles(text, links)
    for row in profiles:
        if row["state"] == "username" and row["url"].rstrip("/").lower() not in seen:
            links.append({"url": row["url"], "platform": row["platform"],
                          "source": "USERNAME IN CV", "username": row["username"]})
            seen.add(row["url"].rstrip("/").lower())
    name = ""
    for line in lines[:8]:
        if EMAIL_RE.search(line) or PHONE_RE.search(line) or "http" in line.lower():
            continue
        words = line.split()
        if 2 <= len(words) <= 5 and all(w[0].isupper() for w in words if w.isalpha()):
            name = line.title() if line.isupper() else line
            break
    city = country = ""
    for line in lines[:6]:
        m = re.match(r"^([A-Z][A-Za-z .'-]+),\s*([A-Z][A-Za-z .'-]+)\s*(?:\||$)", line)
        if m and not EMAIL_RE.search(line.split("|")[0]):
            city, country = m.group(1).strip(), m.group(2).strip()
            break
    if not city:
        m = re.search(r"(?:location|city|based in)\s*[:\-]\s*([A-Za-z ]+)", text, re.I)
        if m:
            city = m.group(1).strip().split(",")[0]
    employers, education, projects, skills = [], [], [], []
    section = ""
    prev_line = ""
    for line in lines:
        low = line.lower().strip(":")
        if low in _SECTION_HEADS or any(low.startswith(h) and len(low) < 32
                                         for h in _SECTION_HEADS):
            section = low
            prev_line = ""
            continue
        if section.startswith("skill"):
            skills.extend(x.strip() for x in re.split(r"[,;]", line) if x.strip())
        dm = DATE_RANGE_RE.search(line)
        if dm:
            start = f"{dm.group(1)}-{int(dm.group(2) or 1):02d}"
            end = "Present" if dm.group(3).lower() in ("present", "current") \
                else f"{dm.group(3)}-{int(dm.group(4) or 12):02d}"
            rest = line[dm.end():].strip(" |,-–()")
            head = line[:dm.start()].strip(" |,-–")
            # Location / mode usually trail the date: "| Berlin, Germany (On-site)"
            loc_city = loc_country = mode = ""
            mode_m = re.search(r"\(([^)]*)\)", line)
            if mode_m:
                for w in _MODE_WORDS:
                    if w in mode_m.group(1).lower():
                        mode = "Remote" if w == "remote" else \
                            "Part-Time" if "part" in w else \
                            "Hybrid" if w == "hybrid" else \
                            "Contract" if w in ("contract", "consulting", "advisory") else "On-site"
                        break
            loc_m = re.search(r"\|\s*([A-Z][A-Za-z .'-]+),\s*([A-Z][A-Za-z .'-]+?)(?:\s*\(|$)", line)
            if loc_m:
                loc_city, loc_country = loc_m.group(1).strip(), loc_m.group(2).strip()
            subject = head if len(head) > 3 else prev_line
            is_edu = section.startswith("education") or bool(re.search(
                r"\b(university|college|bachelor|master|b\.sc|m\.sc|phd|degree|mba|bba|bs|ms)\b",
                subject.lower()))
            if is_edu and subject:
                degree, institution = _split_role_org(subject)
                education.append({"institution": expand_acronyms(institution),
                                  "degree": degree, "start": dm.group(1),
                                  "end": dm.group(3) if dm.group(3).isdigit() else "",
                                  "city": loc_city, "country": loc_country})
            elif subject and not DATE_RANGE_RE.fullmatch(subject):
                role, org = _split_role_org(subject)
                if org and org.lower() not in _SECTION_HEADS:
                    employers.append({"org": org, "role": role, "start": start, "end": end,
                                      "mode": mode or "On-site", "city": loc_city,
                                      "country": loc_country})
        if any(k in line.lower() for k in ("thesis:", "project:", "certification:", "doi:")):
            projects.append(re.sub(r"^[-•]\s*", "", line).split(":", 1)[1].strip())
        if not dm:
            prev_line = line
    claimed = None
    cm = re.search(r"(\d{1,2})\+?\s*years?(?:\s+of)?\s+experience", text, re.I)
    if cm:
        claimed = int(cm.group(1))
    title = target_role
    if not title:
        for line in lines[1:5]:
            if not EMAIL_RE.search(line) and len(line.split()) <= 7 and \
                    not re.search(r"\d{4}|http", line):
                title = line
                break
    handles = generate_handles(name, emails)
    for row in profiles:
        if row["username"] and row["username"] not in handles:
            handles.insert(0, row["username"])
    identity = {
        "full_name": name, "name_variants": name_variants(name),
        "emails": emails, "phones": phones[:3], "city": city, "country": country,
        "current_title": title, "employers": employers[:8], "education": education[:5],
        "projects": projects[:6], "skills": skills[:24], "links": links[:12],
        "declared_profiles": profiles,
        "handles": handles, "claimed_years": claimed,
        "raw_text_excerpt": text[:4000],
    }
    return identity

def ingest(filename: str, data: bytes, kind: str, target_role: str = ""):
    file_sha = hashlib.sha256(data).hexdigest()
    metadata, hidden, images = {}, "Clean", []
    if kind == "pdf":
        text, links, metadata, images, hidden = parse_pdf(data)
    elif kind == "docx":
        text, links, metadata, images, hidden = parse_docx(data)
    else:
        text, links = data.decode("utf-8", errors="replace"), []
    identity = extract_identity(text, links, target_role)
    portrait_path, portrait_gate = "", {"eligible": False, "reason": "No portrait image embedded in document",
                                       "width": 0, "height": 0}
    portrait_hashes = {}
    for img in images:
        gate = photo_engine.quality_gate(img)
        if gate["eligible"] or not portrait_path:
            config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
            portrait_path = str(config.UPLOAD_DIR / f"portrait-{uuid.uuid4().hex}.img")
            Path(portrait_path).write_bytes(img)
            portrait_gate = gate
            portrait_hashes = photo_engine.hashes(img)
            if gate["eligible"]:
                break
    identity["portrait_path"] = portrait_path
    identity["portrait_hashes"] = portrait_hashes
    forensics = {"file_sha256": file_sha, "metadata": metadata, "hidden_text": hidden,
                 "portrait_gate": portrait_gate, "ocr_available": pytesseract is not None,
                 "cv2_available": cv2 is not None, "text_length": len(text)}
    return identity, forensics, file_sha

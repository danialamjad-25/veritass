import re

try:
    import phonenumbers
    from phonenumbers import geocoder, carrier as pn_carrier, PhoneNumberType
except Exception:
    phonenumbers = None

try:
    from email_validator import validate_email, EmailNotValidError
except Exception:
    validate_email = None

try:
    import dns.resolver
except Exception:
    dns = None

try:
    from disposable_email_domains import blocklist as _disposable
except Exception:
    _disposable = set()

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"\+?\d[\d\s().-]{7,}\d")

def check_email(email: str) -> dict:
    email = (email or "").strip().lower()
    result = {"email": email, "syntax": "UNCHECKED", "domain": "", "mx": "UNCHECKED",
              "disposable": False, "ownership": "Unverified without OTP", "summary": ""}
    if not email or not EMAIL_RE.fullmatch(email):
        result["syntax"] = "INVALID"
        result["summary"] = "Syntax invalid · Inbox ownership: Unverified without OTP"
        return result
    result["domain"] = email.rsplit("@", 1)[1]
    if validate_email:
        try:
            validate_email(email, check_deliverability=False)
            result["syntax"] = "VALID"
        except Exception:
            result["syntax"] = "INVALID"
            result["summary"] = "Syntax invalid · Inbox ownership: Unverified without OTP"
            return result
    else:
        result["syntax"] = "VALID"
    result["disposable"] = result["domain"] in _disposable
    if dns is None:
        result["mx"] = "UNCHECKED"
    else:
        try:
            resolver = dns.resolver.Resolver()
            resolver.lifetime = 3.0
            answers = resolver.resolve(result["domain"], "MX")
            hosts = [str(r.exchange).rstrip(".") for r in answers]
            if hosts == [""] or hosts == ["."]:
                result["mx"] = "NULL_MX"
            elif hosts:
                result["mx"] = "REACHABLE"
                result["mx_hosts"] = hosts
            else:
                result["mx"] = "MISSING"
        except Exception as e:
            name = type(e).__name__
            result["mx"] = "MISSING" if name in ("NoAnswer", "NXDOMAIN") else "UNCHECKED"
    mx_text = {"REACHABLE": f"MX reachable ({result['domain']})",
               "NULL_MX": f"Null MX declared ({result['domain']}) — domain accepts no mail",
               "MISSING": f"No MX record ({result['domain']})",
               "UNCHECKED": f"MX unchecked ({result['domain']})"}[result["mx"]]
    result["summary"] = (f"Syntax valid · {mx_text} · Disposable: "
                         f"{'Yes' if result['disposable'] else 'No'} · Inbox ownership: Unverified without OTP")
    return result

def check_phone(raw: str, default_region: str = None) -> dict:
    raw = (raw or "").strip()
    result = {"raw": raw, "e164": "", "valid": False, "country": "", "line_type": "UNCHECKED",
              "carrier": "", "summary": ""}
    digits = re.sub(r"\D", "", raw)
    if phonenumbers is None:
        result["e164"] = "+" + digits if digits else ""
        result["summary"] = "Telephone parsing unavailable · Line activity requires OTP confirmation"
        return result
    try:
        number = phonenumbers.parse(raw, default_region)
    except Exception:
        result["summary"] = "Number could not be parsed · Line activity requires OTP confirmation"
        return result
    result["valid"] = phonenumbers.is_valid_number(number)
    result["e164"] = phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)
    result["country"] = geocoder.country_name_for_number(number, "en") or ""
    type_map = {PhoneNumberType.MOBILE: "Mobile", PhoneNumberType.FIXED_LINE: "Fixed line",
                PhoneNumberType.FIXED_LINE_OR_MOBILE: "Fixed line or mobile",
                PhoneNumberType.VOIP: "VoIP", PhoneNumberType.TOLL_FREE: "Toll-free"}
    result["line_type"] = type_map.get(phonenumbers.number_type(number), "Other")
    try:
        result["carrier"] = pn_carrier.name_for_number(number, "en") or ""
    except Exception:
        result["carrier"] = ""
    if result["valid"]:
        result["summary"] = (f"Valid E.164 ({result['e164']} · {result['country']} · {result['line_type']})"
                             " · Line activity requires OTP confirmation")
    else:
        result["summary"] = (f"Parsed as {result['e164']} but not a valid allocated range"
                             " · Line activity requires OTP confirmation")
    return result

def generate_handles(full_name: str, emails) -> list:
    handles = []
    for email in emails or []:
        local = email.split("@")[0].lower()
        if local and local not in handles:
            handles.append(local)
            handles.append(local.replace(".", ""))
            handles.append(local.replace(".", "_"))
    tokens = [re.sub(r"[^a-z]", "", t.lower()) for t in (full_name or "").split()]
    tokens = [t for t in tokens if t]
    if len(tokens) >= 2:
        for cand in (f"{tokens[0]}.{tokens[-1]}", f"{tokens[0]}{tokens[-1]}",
                     f"{tokens[0]}_{tokens[-1]}", f"{tokens[0][0]}{tokens[-1]}"):
            if cand not in handles:
                handles.append(cand)
    return handles[:10]

import base64, hashlib, hmac, ipaddress, os, secrets, socket
from urllib.parse import urlparse
from . import config

try:
    from pwdlib import PasswordHash
    _ph = PasswordHash.recommended()
    def hash_password(pw): return _ph.hash(pw)
    def verify_password(pw, hashed):
        try: return _ph.verify(pw, hashed)
        except Exception: return False
    HASH_SCHEME = "Argon2id (pwdlib)"
except Exception:
    HASH_SCHEME = "PBKDF2-HMAC-SHA256 (stdlib fallback)"
    def hash_password(pw):
        salt = secrets.token_bytes(16)
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 600_000)
        return "pbkdf2$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()
    def verify_password(pw, hashed):
        try:
            _, salt_b64, dk_b64 = hashed.split("$")
            dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), base64.b64decode(salt_b64), 600_000)
            return hmac.compare_digest(dk, base64.b64decode(dk_b64))
        except Exception:
            return False

def new_token(): return secrets.token_urlsafe(32)
def token_hash(token): return hashlib.sha256(token.encode()).hexdigest()

def _keystream(nonce: bytes, length: int) -> bytes:
    out = b""; counter = 0
    key = hashlib.sha256(config.SECRET_KEY.encode()).digest()
    while len(out) < length:
        out += hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        counter += 1
    return out[:length]

def encrypt_secret(plain: str) -> str:
    if not plain: return ""
    nonce = secrets.token_bytes(16)
    data = plain.encode()
    cipher = bytes(a ^ b for a, b in zip(data, _keystream(nonce, len(data))))
    tag = hmac.new(hashlib.sha256(config.SECRET_KEY.encode()).digest(), nonce + cipher, hashlib.sha256).digest()[:16]
    return "v1:" + base64.b64encode(nonce + tag + cipher).decode()

def decrypt_secret(stored: str) -> str:
    if not stored: return ""
    try:
        raw = base64.b64decode(stored[3:])
        nonce, tag, cipher = raw[:16], raw[16:32], raw[32:]
        expect = hmac.new(hashlib.sha256(config.SECRET_KEY.encode()).digest(), nonce + cipher, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(tag, expect): return ""
        return bytes(a ^ b for a, b in zip(cipher, _keystream(nonce, len(cipher)))).decode()
    except Exception:
        return ""

def mask_secret(plain: str) -> str:
    if not plain: return ""
    return plain[:3] + "••••" + plain[-2:] if len(plain) > 6 else "••••"

class UnsafeURL(Exception):
    pass

def assert_safe_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise UnsafeURL("scheme not permitted")
    if parsed.username or parsed.password:
        raise UnsafeURL("userinfo not permitted")
    host = parsed.hostname
    if not host:
        raise UnsafeURL("missing host")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as e:
        raise UnsafeURL(f"DNS resolution failed: {e}")
    if not infos:
        raise UnsafeURL("DNS returned no addresses")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or ip.is_reserved or ip.is_unspecified):
            raise UnsafeURL(f"host resolves to non-public address {ip}")
    return url

def sniff_upload(filename: str, data: bytes) -> str:
    ext = os.path.splitext(filename.lower())[1]
    if data.startswith(b"%PDF-"): return "pdf"
    if data.startswith(b"PK\x03\x04"): return "docx"
    try:
        data.decode("utf-8")
        if ext in (".txt", ".md", ""): return "txt"
    except UnicodeDecodeError:
        pass
    raise ValueError("Unrecognised file signature. Submit PDF, DOCX, or TXT.")

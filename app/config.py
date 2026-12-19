import os, secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

def _load_dotenv():
    env_path = BASE_DIR / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

_load_dotenv()

# Runtime state (SQLite DB, uploads, generated secret) location, in order:
# 1. VERITAS_DATA_DIR, if set (e.g. /data on Railway).
# 2. RAILWAY_VOLUME_MOUNT_PATH — Railway injects this when a Volume is
#    attached; the volume persists across deploys, so accounts/cases
#    survive. Mount the volume at /data and set VERITAS_DATA_DIR=/data.
# 3. Vercel: filesystem is read-only except /tmp, and /tmp is ephemeral
#    (wiped on redeploy, not shared between function instances).
# 4. Local runs: ./data, unchanged.
IS_VERCEL = bool(os.environ.get("VERCEL"))
IS_RAILWAY = bool(os.environ.get("RAILWAY_ENVIRONMENT")
                  or os.environ.get("RAILWAY_VOLUME_MOUNT_PATH"))
_data_dir_env = (os.environ.get("VERITAS_DATA_DIR", "").strip()
                 or os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "").strip())
if _data_dir_env:
    DATA_DIR = Path(_data_dir_env)
    if not DATA_DIR.is_absolute():
        DATA_DIR = BASE_DIR / DATA_DIR
elif IS_VERCEL:
    DATA_DIR = Path("/tmp/veritas-data")
else:
    DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
SAMPLE_ASSETS_DIR = DATA_DIR / "sample_assets"

def _secret_key() -> str:
    key = os.environ.get("VERITAS_SECRET_KEY", "").strip()
    if key and key != "replace-with-64-char-random-hex":
        return key
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    key_file = DATA_DIR / ".secret_key"
    if key_file.exists():
        return key_file.read_text(encoding="utf-8").strip()
    key = secrets.token_hex(32)
    key_file.write_text(key, encoding="utf-8")
    try:
        os.chmod(key_file, 0o600)
    except OSError:
        pass
    return key

SECRET_KEY = _secret_key()
DB_PATH = Path(os.environ.get("VERITAS_DB_PATH", str(DATA_DIR / "veritas.db")))
if not DB_PATH.is_absolute():
    if _data_dir_env:
        # Explicit data dir / Railway volume: keep the DB on the volume.
        DB_PATH = DATA_DIR / DB_PATH.name
    else:
        # Relative paths resolve under /tmp on Vercel (only writable
        # area), under the project root locally.
        DB_PATH = (Path("/tmp") if IS_VERCEL else BASE_DIR) / DB_PATH
DEFAULT_RETENTION_DAYS = int(os.environ.get("VERITAS_DEFAULT_RETENTION_DAYS", "30"))
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
SESSION_COOKIE = "veritas_session"
CSRF_COOKIE = "veritas_csrf"
ENV_API_KEYS = {
    "GITHUB_TOKEN": os.environ.get("GITHUB_TOKEN", ""),
    "SERPER_API_KEY": os.environ.get("SERPER_API_KEY", ""),
    "BRAVE_API_KEY": os.environ.get("BRAVE_API_KEY", ""),
    "SEARXNG_BASE_URL": os.environ.get("SEARXNG_BASE_URL", ""),
    "EXA_API_KEY": os.environ.get("EXA_API_KEY", ""),
}
# Administrator is seeded from the environment. The password fallback exists
# only so a first local run is testable; set VERITAS_ADMIN_PASSWORD in .env
# for any hosted deployment (see README).
ADMIN_EMAIL = os.environ.get("VERITAS_ADMIN_EMAIL", "admin@veritas.local").strip().lower()
ADMIN_PASSWORD = os.environ.get("VERITAS_ADMIN_PASSWORD", "")
ADMIN_PASSWORD_IS_DEFAULT = not ADMIN_PASSWORD
if ADMIN_PASSWORD_IS_DEFAULT and (IS_VERCEL or IS_RAILWAY):
    raise RuntimeError(
        "VERITAS_ADMIN_PASSWORD must be set in the hosting project's "
        "Environment Variables before deploying (the local demo fallback "
        "password is never used on Vercel or Railway).")
if ADMIN_PASSWORD_IS_DEFAULT:
    ADMIN_PASSWORD = "VeritasAdmin!2026"
DATABASE_URL = os.environ.get("DATABASE_URL", "")  # reserved for hosted Postgres
SMTP_HOST = os.environ.get("VERITAS_SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("VERITAS_SMTP_PORT", "587"))
SMTP_USER = os.environ.get("VERITAS_SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("VERITAS_SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("VERITAS_SMTP_FROM", SMTP_USER)

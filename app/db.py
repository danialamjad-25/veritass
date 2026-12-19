import sqlite3, json, hashlib
from datetime import datetime, timezone
from . import config

def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def connect():
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, company TEXT DEFAULT '',
  email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, created_at TEXT NOT NULL,
  is_admin INTEGER NOT NULL DEFAULT 0, is_guest INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS sessions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id),
  token_hash TEXT NOT NULL UNIQUE, csrf_token TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS user_settings(
  user_id INTEGER PRIMARY KEY REFERENCES users(id), retention_days INTEGER NOT NULL DEFAULT 30,
  github_token_enc TEXT DEFAULT '', serper_key_enc TEXT DEFAULT '', exa_key_enc TEXT DEFAULT '',
  brave_key_enc TEXT DEFAULT '', searxng_url TEXT DEFAULT '', theme TEXT DEFAULT 'noir');
CREATE TABLE IF NOT EXISTS cases(
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_code TEXT NOT NULL UNIQUE, user_id INTEGER NOT NULL REFERENCES users(id),
  candidate_name TEXT DEFAULT '', target_role TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'intake',
  verdict TEXT DEFAULT 'UNCHECKED', confidence_bits REAL DEFAULT 0, coverage_pct INTEGER DEFAULT 0,
  source_groups INTEGER DEFAULT 0, hard_flags INTEGER DEFAULT 0, is_sample INTEGER DEFAULT 0,
  adapter_mode TEXT DEFAULT 'full', file_name TEXT DEFAULT '', file_sha256 TEXT DEFAULT '',
  file_path TEXT DEFAULT '', purpose_statement TEXT DEFAULT '', purpose_confirmed_at TEXT DEFAULT '',
  brief TEXT DEFAULT '', metrics_json TEXT DEFAULT '{}', created_at TEXT NOT NULL,
  confirmed_at TEXT DEFAULT '', completed_at TEXT DEFAULT '', retention_expires_at TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS identity_records(
  case_id INTEGER PRIMARY KEY REFERENCES cases(id), data_json TEXT NOT NULL DEFAULT '{}',
  forensics_json TEXT NOT NULL DEFAULT '{}', fingerprint_json TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS claims(
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id INTEGER NOT NULL REFERENCES cases(id),
  claim TEXT NOT NULL, category TEXT NOT NULL, evidence TEXT DEFAULT '', source_groups INTEGER DEFAULT 0,
  delta_bits REAL DEFAULT 0, verdict TEXT DEFAULT 'UNCHECKED', adjudication TEXT DEFAULT 'pending',
  adjudication_note TEXT DEFAULT '', sort_order INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS artifacts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id INTEGER NOT NULL REFERENCES cases(id),
  kind TEXT NOT NULL, title TEXT NOT NULL, url TEXT DEFAULT '', payload_json TEXT DEFAULT '{}',
  http_status TEXT DEFAULT '', sha256 TEXT NOT NULL, fetched_at TEXT NOT NULL, source_group TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS adapter_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id INTEGER NOT NULL REFERENCES cases(id),
  seq INTEGER NOT NULL, adapter TEXT NOT NULL, query TEXT DEFAULT '', status TEXT NOT NULL,
  http_status TEXT DEFAULT '', reason TEXT DEFAULT '', latency_ms INTEGER DEFAULT 0,
  sha256 TEXT DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS clusters(
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id INTEGER NOT NULL REFERENCES cases(id),
  label TEXT NOT NULL, score_bits REAL DEFAULT 0, data_json TEXT NOT NULL DEFAULT '{}', sort_order INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS photo_checks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id INTEGER NOT NULL REFERENCES cases(id),
  label TEXT NOT NULL, cv_photo TEXT DEFAULT '', other_photo TEXT DEFAULT '',
  phash_dist INTEGER, dhash_dist INTEGER, crop_result TEXT DEFAULT '', quality TEXT DEFAULT '',
  result TEXT DEFAULT 'UNCHECKED', human_verdict TEXT DEFAULT '', sort_order INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS contradictions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id INTEGER NOT NULL REFERENCES cases(id),
  kind TEXT NOT NULL, severity TEXT NOT NULL, detail TEXT NOT NULL, delta_bits REAL DEFAULT 0,
  include_in_reply INTEGER DEFAULT 1, sort_order INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id INTEGER REFERENCES cases(id),
  created_at TEXT NOT NULL, actor_email TEXT NOT NULL, action TEXT NOT NULL,
  target_ref TEXT DEFAULT '', note TEXT DEFAULT '', prev_hash TEXT NOT NULL, entry_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS verify_tokens(
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id INTEGER NOT NULL REFERENCES cases(id),
  token_hash TEXT NOT NULL UNIQUE, expires_at TEXT NOT NULL, created_at TEXT NOT NULL, completed_at TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS verify_items(
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id INTEGER NOT NULL REFERENCES cases(id),
  label TEXT NOT NULL, kind TEXT NOT NULL, status TEXT DEFAULT 'open', response TEXT DEFAULT '',
  otp_hash TEXT DEFAULT '', sort_order INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS api_cache(
  cache_key TEXT PRIMARY KEY, payload_json TEXT NOT NULL, created_at TEXT NOT NULL);
"""

def init_db():
    conn = connect()
    try:
        conn.executescript(SCHEMA)
        # Migration for databases created before roles existed.
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
        if "is_admin" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")
        if "is_guest" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN is_guest INTEGER NOT NULL DEFAULT 0")
        scols = {r["name"] for r in conn.execute("PRAGMA table_info(user_settings)")}
        for col, ddl in (("brave_key_enc", "TEXT DEFAULT ''"),
                         ("searxng_url", "TEXT DEFAULT ''"),
                         ("theme", "TEXT DEFAULT 'noir'")):
            if col not in scols:
                conn.execute(f"ALTER TABLE user_settings ADD COLUMN {col} {ddl}")
        conn.commit()
    finally:
        conn.close()

def row_to_dict(row):
    return dict(row) if row is not None else None

def audit(conn, case_id, actor_email, action, target_ref="", note=""):
    created = now_iso()
    prev = conn.execute(
        "SELECT entry_hash FROM audit_log WHERE case_id IS ? ORDER BY id DESC LIMIT 1", (case_id,)
    ).fetchone()
    prev_hash = prev["entry_hash"] if prev else "0" * 64
    entry_hash = hashlib.sha256(
        f"{prev_hash}|{created}|{actor_email}|{action}|{target_ref}|{note}".encode()
    ).hexdigest()
    conn.execute(
        "INSERT INTO audit_log(case_id,created_at,actor_email,action,target_ref,note,prev_hash,entry_hash)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (case_id, created, actor_email, action, target_ref, note, prev_hash, entry_hash))
    return entry_hash

def verify_audit_chain(conn, case_id):
    rows = conn.execute("SELECT * FROM audit_log WHERE case_id IS ? ORDER BY id", (case_id,)).fetchall()
    prev_hash = "0" * 64
    for r in rows:
        if r["prev_hash"] != prev_hash:
            return False, len(rows)
        expect = hashlib.sha256(
            f"{r['prev_hash']}|{r['created_at']}|{r['actor_email']}|{r['action']}|{r['target_ref']}|{r['note']}".encode()
        ).hexdigest()
        if expect != r["entry_hash"]:
            return False, len(rows)
        prev_hash = r["entry_hash"]
    return True, len(rows)

def cache_get(conn, key):
    row = conn.execute("SELECT payload_json FROM api_cache WHERE cache_key=?", (key,)).fetchone()
    return json.loads(row["payload_json"]) if row else None

def cache_put(conn, key, payload):
    conn.execute("INSERT OR REPLACE INTO api_cache(cache_key,payload_json,created_at) VALUES(?,?,?)",
                 (key, json.dumps(payload), now_iso()))

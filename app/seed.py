"""Seed the administrator account from environment configuration.

No sample cases, no demo reviewer: a fresh Veritas archive is empty until a
real CV is examined. The administrator signs in through the normal
email + password form and sees every case.
"""
from .db import connect, now_iso, audit
from .security import hash_password, verify_password
from . import config

ADMIN_EMAIL = config.ADMIN_EMAIL

def seed_all():
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM users WHERE email=?", (ADMIN_EMAIL,)).fetchone()
        if row:
            conn.execute("UPDATE users SET is_admin=1, is_guest=0 WHERE id=?", (row["id"],))
            # If VERITAS_ADMIN_PASSWORD is set in the environment it is the
            # source of truth; rotate the stored hash to match.
            if not config.ADMIN_PASSWORD_IS_DEFAULT and \
                    not verify_password(config.ADMIN_PASSWORD, row["password_hash"]):
                conn.execute("UPDATE users SET password_hash=? WHERE id=?",
                             (hash_password(config.ADMIN_PASSWORD), row["id"]))
                audit(conn, None, "system@veritas.local", "admin_password_rotated",
                      f"user:{row['id']}", "Administrator password updated from environment")
        else:
            cur = conn.execute(
                "INSERT INTO users(name,company,email,password_hash,created_at,is_admin,is_guest)"
                " VALUES(?,?,?,?,?,1,0)",
                ("Administrator", "", ADMIN_EMAIL,
                 hash_password(config.ADMIN_PASSWORD), now_iso()))
            conn.execute("INSERT INTO user_settings(user_id,retention_days) VALUES(?,?)",
                         (cur.lastrowid, config.DEFAULT_RETENTION_DAYS))
            audit(conn, None, "system@veritas.local", "admin_seeded",
                  f"user:{cur.lastrowid}", f"Administrator seeded: {ADMIN_EMAIL}")
        conn.commit()
    finally:
        conn.close()

import asyncio, hashlib, hmac, json, re, secrets, threading, uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote_plus

from fastapi import FastAPI, Request, UploadFile, File, Form
from fastapi.responses import (HTMLResponse, JSONResponse, RedirectResponse,
                               StreamingResponse, FileResponse, PlainTextResponse)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import config
from .db import connect, init_db, now_iso, audit, verify_audit_chain
from .security import (hash_password, verify_password, new_token, token_hash,
                       encrypt_secret, decrypt_secret, mask_secret, sniff_upload)
from .engine.ingest import ingest
from .engine.normalize import name_variants
from .engine.contacts import generate_handles, check_email, check_phone
from .engine.entropy import classify_seeds
from .engine.pipeline import run_pipeline
from .adapters.search_adapter import rare_anchor_queries
from .seed import seed_all, ADMIN_EMAIL
from .engine.photo import STAMPS as PHOTO_STAMPS, compare as photo_compare, hashes as photo_hashes

BASE = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE / "templates"))

@asynccontextmanager
async def lifespan(app):
    init_db()
    seed_all()
    purge_expired(actor="system@veritas.local")
    yield

app = FastAPI(title="Veritas — Candidate Verification", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")

@app.get("/healthz")
async def healthz():
    """Railway healthcheck target: no auth, no template, cheap DB ping."""
    try:
        conn = connect()
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
        return {"status": "ok", "db": "ok"}
    except Exception:
        return JSONResponse({"status": "degraded", "db": "error"}, status_code=503)

@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; script-src 'self'; "
        "img-src 'self' data: https:; connect-src 'self'")
    return response

# ---------- helpers ----------
def current_user(request: Request):
    token = request.cookies.get(config.SESSION_COOKIE, "")
    if not token:
        return None, None
    conn = connect()
    try:
        row = conn.execute(
            "SELECT u.*, s.csrf_token FROM sessions s JOIN users u ON u.id=s.user_id "
            "WHERE s.token_hash=? AND s.expires_at>?", (token_hash(token), now_iso())).fetchone()
        if not row:
            return None, None
        return dict(row), row["csrf_token"]
    finally:
        conn.close()

def anon_csrf(request: Request):
    return request.cookies.get(config.CSRF_COOKIE, "")

def check_csrf(request: Request, submitted: str, session_csrf: str = "") -> bool:
    expected = session_csrf or anon_csrf(request)
    return bool(expected and submitted and hmac.compare_digest(expected, submitted))

def render(request, template, context=None, status_code=200):
    user, csrf = current_user(request)
    ctx = {"request": request, "user": user, "csrf_token": csrf or anon_csrf(request)}
    ctx.update(context or {})
    return templates.TemplateResponse(request, template, ctx, status_code=status_code)

def require_user(request: Request):
    user, csrf = current_user(request)
    if not user:
        return None, None, RedirectResponse("/", status_code=303)
    return user, csrf, None

def start_session(conn, user_id):
    token = new_token()
    csrf = new_token()
    expires = (datetime.now(timezone.utc) + timedelta(days=14)).isoformat(timespec="seconds")
    conn.execute("INSERT INTO sessions(user_id,token_hash,csrf_token,created_at,expires_at)"
                 " VALUES(?,?,?,?,?)", (user_id, token_hash(token), csrf, now_iso(), expires))
    conn.commit()
    return token

def set_session_cookie(response, token):
    response.set_cookie(config.SESSION_COOKIE, token, httponly=True, samesite="lax",
                        max_age=14 * 24 * 3600, path="/")
    return response

def get_case(conn, case_id, user):
    if user.get("is_admin"):
        row = conn.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
    else:
        row = conn.execute("SELECT * FROM cases WHERE id=? AND user_id=?",
                           (case_id, user["id"])).fetchone()
    return dict(row) if row else None

def recent_cases(conn, user, limit=6):
    if user.get("is_admin"):
        rows = conn.execute(
            "SELECT c.*, u.email AS owner_email, u.is_guest AS owner_is_guest "
            "FROM cases c JOIN users u ON u.id=c.user_id ORDER BY c.created_at DESC, c.id DESC LIMIT ?",
            (limit,)).fetchall()
    else:
        rows = conn.execute(
            "SELECT c.*, u.email AS owner_email, u.is_guest AS owner_is_guest "
            "FROM cases c JOIN users u ON u.id=c.user_id "
            "WHERE c.user_id=? ORDER BY c.created_at DESC, c.id DESC LIMIT ?",
            (user["id"], limit)).fetchall()
    return [dict(r) for r in rows]

def start_pipeline_thread(case_id, identity, user, adapter_mode):
    conn = connect()
    try:
        api_keys = api_keys_for(conn, user["id"])
    finally:
        conn.close()
    def _run():
        thread_conn = connect()
        try:
            run_pipeline(thread_conn, case_id, identity, api_keys, user["email"], adapter_mode)
        except Exception as e:
            thread_conn.execute("UPDATE cases SET status='complete', verdict='UNCHECKED', brief=? WHERE id=?",
                                (f"Examination halted: {type(e).__name__}: {e}", case_id))
            thread_conn.commit()
        finally:
            thread_conn.close()
    threading.Thread(target=_run, daemon=True).start()

def api_keys_for(conn, user_id):
    keys = dict(config.ENV_API_KEYS)
    row = conn.execute("SELECT * FROM user_settings WHERE user_id=?", (user_id,)).fetchone()
    if row:
        if row["github_token_enc"]:
            keys["GITHUB_TOKEN"] = decrypt_secret(row["github_token_enc"]) or keys["GITHUB_TOKEN"]
        if row["serper_key_enc"]:
            keys["SERPER_API_KEY"] = decrypt_secret(row["serper_key_enc"]) or keys["SERPER_API_KEY"]
        if row["exa_key_enc"]:
            keys["EXA_API_KEY"] = decrypt_secret(row["exa_key_enc"]) or keys["EXA_API_KEY"]
        try:
            if row["brave_key_enc"]:
                keys["BRAVE_API_KEY"] = decrypt_secret(row["brave_key_enc"]) or keys["BRAVE_API_KEY"]
            if row["searxng_url"]:
                keys["SEARXNG_BASE_URL"] = row["searxng_url"]
        except Exception:
            pass
    return keys

def purge_expired(actor="system@veritas.local", user_id=None):
    conn = connect()
    try:
        if user_id is None:
            rows = conn.execute(
                "SELECT id, file_path FROM cases WHERE retention_expires_at!='' AND retention_expires_at<? AND is_sample=0",
                (now_iso(),)).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, file_path FROM cases WHERE retention_expires_at!='' AND retention_expires_at<? "
                "AND is_sample=0 AND user_id=?", (now_iso(), user_id)).fetchall()
        for row in rows:
            if row["file_path"]:
                try:
                    Path(row["file_path"]).unlink(missing_ok=True)
                except OSError:
                    pass
            conn.execute("DELETE FROM cases WHERE id=?", (row["id"],))
        if rows:
            audit(conn, None, actor, "retention_purge", "", f"{len(rows)} expired case(s) purged")
        conn.commit()
        return len(rows)
    finally:
        conn.close()

def verdict_class(verdict):
    return {
        "VERIFIED (SELF-ATTESTED)": "stamp-tyrian", "CORROBORATED": "stamp-laurel",
        "LIKELY MATCH": "stamp-ochre", "POSSIBLE": "stamp-possible",
        "CONTRADICTION": "stamp-crimson", "NOT FOUND": "stamp-ash", "UNCHECKED": "stamp-ash",
    }.get(verdict, "stamp-ash")

templates.env.globals["verdict_class"] = verdict_class

# ---------- gate & auth ----------
def gate_context(mode="login", error=""):
    return {"mode": mode if mode in ("login", "signup") else "login", "error": error}

@app.get("/", response_class=HTMLResponse)
def landing(request: Request, mode: str = "login"):
    user, _ = current_user(request)
    if user:
        return RedirectResponse("/search", status_code=303)
    if not anon_csrf(request):
        resp = RedirectResponse(f"/?mode={mode if mode in ('login','signup') else 'login'}",
                                status_code=303)
        resp.set_cookie(config.CSRF_COOKIE, new_token(), httponly=True, samesite="lax", path="/")
        return resp
    return render(request, "gate.html", gate_context(mode))

@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    user, _ = current_user(request)
    return RedirectResponse("/search" if user else "/?mode=login", status_code=303)

@app.get("/signup", response_class=HTMLResponse)
def signup_page(request: Request):
    user, _ = current_user(request)
    return RedirectResponse("/search" if user else "/?mode=signup", status_code=303)

@app.post("/guest")
async def guest_entry(request: Request):
    """Guest entry: a fresh per-session guest account, so guest cases stay
    isolated from other guests while the administrator can still see them."""
    user, _ = current_user(request)
    if user:
        return RedirectResponse("/search", status_code=303)
    form = await request.form()
    if not check_csrf(request, form.get("csrf_token", "")):
        return render(request, "gate.html",
                      gate_context("login", "Session token mismatch. Submit the form again."), 400)
    guest_email = f"guest-{uuid.uuid4().hex[:16]}@guest.veritas.local"
    conn = connect()
    try:
        cur = conn.execute(
            "INSERT INTO users(name,company,email,password_hash,created_at,is_admin,is_guest)"
            " VALUES(?,?,?,?,?,0,1)",
            ("Guest Reviewer", "", guest_email, hash_password(new_token()), now_iso()))
        guest_id = cur.lastrowid
        conn.execute("INSERT INTO user_settings(user_id,retention_days) VALUES(?,?)",
                     (guest_id, config.DEFAULT_RETENTION_DAYS))
        audit(conn, None, guest_email, "guest_entry", f"user:{guest_id}",
              "Guest session opened from the archive gate")
        token = start_session(conn, guest_id)
        conn.commit()
    finally:
        conn.close()
    return set_session_cookie(RedirectResponse("/search", status_code=303), token)

def _auth_form(request, form):
    return check_csrf(request, form.get("csrf_token", ""))

@app.post("/login")
async def login_submit(request: Request):
    form = await request.form()
    if not anon_csrf(request):
        resp = RedirectResponse("/?mode=login", status_code=303)
        resp.set_cookie(config.CSRF_COOKIE, new_token(), httponly=True, samesite="lax", path="/")
        return resp
    if not _auth_form(request, form):
        return render(request, "gate.html", gate_context("login", "Session token mismatch. Submit the form again."), 400)
    email = (form.get("email") or "").strip().lower()
    password = form.get("password") or ""
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if not row or not verify_password(password, row["password_hash"]):
            return render(request, "gate.html",
                          gate_context("login", "Credentials not recognised. The record does not match."), 401)
        token = start_session(conn, row["id"])
    finally:
        conn.close()
    return set_session_cookie(RedirectResponse("/search", status_code=303), token)

@app.post("/signup")
async def signup_submit(request: Request):
    form = await request.form()
    if not _auth_form(request, form):
        return render(request, "gate.html",
                      gate_context("signup", "Session token mismatch. Submit the form again."), 400)
    name = (form.get("name") or "").strip()
    company = (form.get("company") or "").strip()
    email = (form.get("email") or "").strip().lower()
    password = form.get("password") or ""
    if not name or "@" not in email or len(password) < 10:
        return render(request, "gate.html",
                      gate_context("signup",
                       "Name, a valid work email, and a password of at least 10 characters are required."), 400)
    conn = connect()
    try:
        if conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone():
            return render(request, "gate.html",
                          gate_context("signup", "An account already exists for this email."), 409)
        cur = conn.execute("INSERT INTO users(name,company,email,password_hash,created_at) VALUES(?,?,?,?,?)",
                           (name, company, email, hash_password(password), now_iso()))
        user_id = cur.lastrowid
        conn.execute("INSERT INTO user_settings(user_id,retention_days) VALUES(?,?)",
                     (user_id, config.DEFAULT_RETENTION_DAYS))
        token = start_session(conn, user_id)
    finally:
        conn.close()
    return set_session_cookie(RedirectResponse("/search", status_code=303), token)

@app.post("/logout")
async def logout_submit(request: Request):
    user, csrf, redirect = require_user(request)
    form = await request.form()
    token = request.cookies.get(config.SESSION_COOKIE, "")
    conn = connect()
    try:
        conn.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))
        conn.commit()
    finally:
        conn.close()
    resp = RedirectResponse("/", status_code=303)
    resp.delete_cookie(config.SESSION_COOKIE, path="/")
    return resp

@app.post("/api/auth/login")
async def api_login(request: Request):
    body = await request.json()
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM users WHERE email=?",
                           ((body.get("email") or "").strip().lower(),)).fetchone()
        if not row or not verify_password(body.get("password") or "", row["password_hash"]):
            return JSONResponse({"ok": False, "error": "Credentials not recognised"}, status_code=401)
        token = start_session(conn, row["id"])
    finally:
        conn.close()
    return set_session_cookie(JSONResponse({"ok": True, "redirect": "/search"}), token)

@app.post("/api/auth/signup")
async def api_signup(request: Request):
    body = await request.json()
    email = (body.get("email") or "").strip().lower()
    if not body.get("name") or "@" not in email or len(body.get("password") or "") < 10:
        return JSONResponse({"ok": False, "error": "Invalid registration details"}, status_code=400)
    conn = connect()
    try:
        if conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone():
            return JSONResponse({"ok": False, "error": "Account already exists"}, status_code=409)
        cur = conn.execute("INSERT INTO users(name,company,email,password_hash,created_at) VALUES(?,?,?,?,?)",
                           (body["name"], body.get("company", ""), email,
                            hash_password(body["password"]), now_iso()))
        conn.execute("INSERT INTO user_settings(user_id,retention_days) VALUES(?,?)",
                     (cur.lastrowid, config.DEFAULT_RETENTION_DAYS))
        token = start_session(conn, cur.lastrowid)
    finally:
        conn.close()
    return set_session_cookie(JSONResponse({"ok": True, "redirect": "/search"}), token)

@app.post("/api/auth/logout")
def api_logout(request: Request):
    token = request.cookies.get(config.SESSION_COOKIE, "")
    conn = connect()
    try:
        conn.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))
        conn.commit()
    finally:
        conn.close()
    resp = JSONResponse({"ok": True, "redirect": "/"})
    resp.delete_cookie(config.SESSION_COOKIE, path="/")
    return resp

# ---------- Screen 2: Search & Cases unified workspace ----------
def retention_label(expires):
    if not expires:
        return "—"
    try:
        dt = datetime.fromisoformat(expires)
        days = (dt - datetime.now(timezone.utc)).days
        return f"Purge in {days}d" if days >= 0 else "Purge due"
    except Exception:
        return "—"

def all_cases(conn, user):
    if user.get("is_admin"):
        rows = conn.execute(
            "SELECT c.*, u.email AS owner_email, u.name AS owner_name, "
            "u.is_guest AS owner_is_guest FROM cases c JOIN users u ON u.id=c.user_id "
            "ORDER BY c.created_at DESC, c.id DESC").fetchall()
    else:
        rows = conn.execute(
            "SELECT c.*, u.email AS owner_email, u.name AS owner_name, "
            "u.is_guest AS owner_is_guest FROM cases c JOIN users u ON u.id=c.user_id "
            "WHERE c.user_id=? ORDER BY c.created_at DESC, c.id DESC",
            (user["id"],)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["retention_label"] = retention_label(d.get("retention_expires_at", ""))
        out.append(d)
    return out

def settings_context(conn, user):
    row = conn.execute("SELECT * FROM user_settings WHERE user_id=?", (user["id"],)).fetchone()
    settings = dict(row) if row else {"retention_days": 30}
    masked = {}
    for label, col in (("github", "github_token_enc"), ("serper", "serper_key_enc"),
                       ("brave", "brave_key_enc"), ("exa", "exa_key_enc")):
        masked[label] = mask_secret(decrypt_secret(settings.get(col, "") or ""))
    return settings, masked

def workspace_context(request, user, error="", open_panel=""):
    conn = connect()
    try:
        cases = all_cases(conn, user)
        settings, masked = settings_context(conn, user)
    finally:
        conn.close()
    return {"cases": cases, "settings": settings, "masked": masked,
            "error": error, "open_panel": open_panel,
            "theme": settings.get("theme", "noir") or "noir"}

@app.get("/search", response_class=HTMLResponse)
@app.get("/workspace", response_class=HTMLResponse)
def search_page(request: Request, cases: int = 0, settings: int = 0):
    user, csrf, redirect = require_user(request)
    if redirect:
        return redirect
    panel = "cases" if cases else "settings" if settings else ""
    return render(request, "workspace.html", workspace_context(request, user, open_panel=panel))

@app.get("/cases/new", response_class=HTMLResponse)
def case_new_page(request: Request):
    return RedirectResponse("/search", status_code=303)

def _search_error(request, user, message, status=400):
    if request.headers.get("x-requested-with") == "fetch":
        return JSONResponse({"ok": False, "error": message}, status_code=status)
    return render(request, "workspace.html",
                  workspace_context(request, user, error=message), status)

@app.post("/cases/{case_id}/delete")
async def delete_case(request: Request, case_id: int):
    user, csrf, redirect = require_user(request)
    if redirect:
        return redirect
    form = await request.form()
    if not check_csrf(request, form.get("csrf_token", ""), csrf):
        return PlainTextResponse("CSRF validation failed", status_code=400)
    conn = connect()
    try:
        case = get_case(conn, case_id, user)
        if not case:
            return PlainTextResponse("Case not found", status_code=404)
        if case.get("file_path"):
            Path(case["file_path"]).unlink(missing_ok=True)
        conn.execute("DELETE FROM cases WHERE id=?", (case_id,))
        audit(conn, None, user["email"], "case_deleted", f"case:{case_id}",
              f"Case {case['case_code']} deleted by owner/administrator")
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse("/search?cases=1", status_code=303)

@app.post("/search")
@app.post("/cases/new")
async def case_new_submit(request: Request):
    user, csrf, redirect = require_user(request)
    if redirect:
        return redirect
    form = await request.form()
    if not check_csrf(request, form.get("csrf_token", ""), csrf):
        return _search_error(request, user, "Session token mismatch. Submit the form again.")
    if form.get("purpose_confirmed") != "on":
        return _search_error(request, user,
                             "Affirm the hiring-review purpose and candidate notice to search.")
    target_role = (form.get("target_role") or "").strip()
    adapter_mode = form.get("adapter_mode") or "full"
    upload = form.get("cv_file")
    pasted = (form.get("cv_text") or "").strip()
    data, filename, kind = b"", "", "txt"
    if upload is not None and getattr(upload, "filename", ""):
        data = await upload.read()
        filename = upload.filename
        if len(data) > config.MAX_UPLOAD_BYTES:
            return _search_error(request, user, "Document exceeds the 10 MB limit.")
        try:
            kind = sniff_upload(filename, data)
        except ValueError as e:
            return _search_error(request, user, str(e))
    elif pasted:
        data = pasted.encode("utf-8")
        filename = "pasted-cv.txt"
        kind = "txt"
    else:
        return _search_error(request, user, "Upload a CV document or paste CV text, then press Search.")
    identity, forensics, file_sha = ingest(filename, data, kind, target_role)
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    stored = config.UPLOAD_DIR / f"{uuid.uuid4().hex}.{kind}"
    stored.write_bytes(data)
    conn = connect()
    try:
        settings = conn.execute("SELECT retention_days FROM user_settings WHERE user_id=?",
                                (user["id"],)).fetchone()
        retention_days = settings["retention_days"] if settings else config.DEFAULT_RETENTION_DAYS
        count = conn.execute("SELECT COUNT(*) AS c FROM cases").fetchone()["c"]
        case_code = f"VR-{datetime.now(timezone.utc).year}-{count + 1:04d}"
        while conn.execute("SELECT id FROM cases WHERE case_code=?", (case_code,)).fetchone():
            count += 1
            case_code = f"VR-{datetime.now(timezone.utc).year}-{count + 1:04d}"
        retention = (datetime.now(timezone.utc) + timedelta(days=retention_days)).isoformat(timespec="seconds")
        purpose = ("I affirm a legitimate hiring-review purpose and confirm the candidate "
                   "has been notified prior to verification.")
        identity["name_variants"] = identity.get("name_variants") or name_variants(
            identity.get("full_name", ""))
        identity["handles"] = identity.get("handles") or generate_handles(
            identity.get("full_name", ""), identity.get("emails", []))
        cur = conn.execute(
            "INSERT INTO cases(case_code,user_id,candidate_name,target_role,status,adapter_mode,"
            "file_name,file_sha256,file_path,purpose_statement,purpose_confirmed_at,created_at,"
            "confirmed_at,retention_expires_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (case_code, user["id"], identity.get("full_name", ""), target_role, "running",
             adapter_mode, filename, file_sha, str(stored), purpose, now_iso(), now_iso(),
             now_iso(), retention))
        case_id = cur.lastrowid
        conn.execute("INSERT INTO identity_records(case_id,data_json,forensics_json,fingerprint_json,updated_at)"
                     " VALUES(?,?,?,?,?)",
                     (case_id, json.dumps(identity, default=str), json.dumps(forensics, default=str),
                      json.dumps(classify_seeds(identity), default=str), now_iso()))
        audit(conn, case_id, user["email"], "case_intake", f"case:{case_id}",
              f"Document {filename} recorded; SHA-256 {file_sha[:16]}")
        audit(conn, case_id, user["email"], "purpose_gate_affirmed", f"case:{case_id}", purpose)
        audit(conn, case_id, user["email"], "identity_confirmed", f"case:{case_id}",
              "Identity record auto-confirmed at Search; editable from the dossier")
        conn.commit()
    finally:
        conn.close()
    start_pipeline_thread(case_id, identity, user, adapter_mode)
    if request.headers.get("x-requested-with") == "fetch":
        return JSONResponse({"ok": True, "case_id": case_id,
                             "events_url": f"/api/cases/{case_id}/events",
                             "report_url": f"/cases/{case_id}/report"})
    return RedirectResponse(f"/cases/{case_id}/report", status_code=303)


# ---------- edit identity record (dossier drawer) ----------
@app.get("/cases/{case_id}/review", response_class=HTMLResponse)
def case_review_page(request: Request, case_id: int):
    return RedirectResponse(f"/cases/{case_id}/report#tab-identity", status_code=303)

@app.post("/cases/{case_id}/review")
async def case_review_submit(request: Request, case_id: int):
    user, csrf, redirect = require_user(request)
    if redirect:
        return redirect
    form = await request.form()
    if not check_csrf(request, form.get("csrf_token", ""), csrf):
        return PlainTextResponse("CSRF validation failed", status_code=400)
    conn = connect()
    try:
        case = get_case(conn, case_id, user)
        if not case:
            return PlainTextResponse("Case not found", status_code=404)
        rec = conn.execute("SELECT * FROM identity_records WHERE case_id=?", (case_id,)).fetchone()
        identity = json.loads(rec["data_json"]) if rec else {}
        def lines(field):
            return [x.strip() for x in re.split(r"[,\n]", form.get(field) or "") if x.strip()]
        identity["full_name"] = (form.get("full_name") or "").strip()
        identity["name_variants"] = lines("name_variants") or name_variants(identity["full_name"])
        identity["emails"] = [e.lower() for e in lines("emails")]
        identity["phones"] = lines("phones")
        identity["city"] = (form.get("city") or "").strip()
        identity["country"] = (form.get("country") or "").strip()
        identity["current_title"] = (form.get("current_title") or "").strip()
        orgs = form.getlist("emp_org"); roles = form.getlist("emp_role")
        starts = form.getlist("emp_start"); ends = form.getlist("emp_end")
        modes = form.getlist("emp_mode"); countries = form.getlist("emp_country")
        identity["employers"] = [
            {"org": orgs[i].strip(), "role": roles[i].strip() if i < len(roles) else "",
             "start": starts[i].strip() if i < len(starts) else "",
             "end": ends[i].strip() if i < len(ends) else "",
             "mode": modes[i] if i < len(modes) else "On-site",
             "country": countries[i].strip() if i < len(countries) else ""}
            for i in range(len(orgs)) if orgs[i].strip()]
        insts = form.getlist("edu_institution"); degrees = form.getlist("edu_degree")
        edu_starts = form.getlist("edu_start"); edu_ends = form.getlist("edu_end")
        identity["education"] = [
            {"institution": insts[i].strip(),
             "degree": degrees[i].strip() if i < len(degrees) else "",
             "start": edu_starts[i].strip() if i < len(edu_starts) else "",
             "end": edu_ends[i].strip() if i < len(edu_ends) else ""}
            for i in range(len(insts)) if insts[i].strip()]
        identity["projects"] = [x.strip() for x in (form.get("projects") or "").splitlines() if x.strip()]
        identity["skills"] = lines("skills")
        urls = form.getlist("link_url"); platforms = form.getlist("link_platform")
        sources = form.getlist("link_source")
        identity["links"] = [
            {"url": urls[i].strip(), "platform": platforms[i] if i < len(platforms) else "Website",
             "source": sources[i] if i < len(sources) else "PLAIN TEXT"}
            for i in range(len(urls)) if urls[i].strip()]
        identity["handles"] = generate_handles(identity["full_name"], identity["emails"])
        conn.execute("UPDATE identity_records SET data_json=?, fingerprint_json=?, updated_at=? WHERE case_id=?",
                     (json.dumps(identity, default=str),
                      json.dumps(classify_seeds(identity), default=str), now_iso(), case_id))
        conn.execute("UPDATE cases SET candidate_name=?, status='running', confirmed_at=? WHERE id=?",
                     (identity["full_name"], now_iso(), case_id))
        audit(conn, case_id, user["email"], "identity_confirmed", f"case:{case_id}",
              "Identity record edited and re-examination authorised")
        conn.commit()
        adapter_mode = case.get("adapter_mode", "full")
    finally:
        conn.close()
    start_pipeline_thread(case_id, identity, user, adapter_mode)
    return RedirectResponse(f"/cases/{case_id}/report", status_code=303)

# ---------- run ledger ----------
@app.get("/cases/{case_id}/run", response_class=HTMLResponse)
def case_run_page(request: Request, case_id: int):
    return RedirectResponse(f"/cases/{case_id}/report", status_code=303)

@app.get("/api/cases/{case_id}/status")
def case_status(request: Request, case_id: int):
    user, csrf, redirect = require_user(request)
    if redirect:
        return JSONResponse({"ok": False}, status_code=401)
    conn = connect()
    try:
        case = get_case(conn, case_id, user)
        if not case:
            return JSONResponse({"ok": False}, status_code=404)
        runs = [dict(r) for r in conn.execute(
            "SELECT * FROM adapter_runs WHERE case_id=? ORDER BY seq", (case_id,)).fetchall()]
    finally:
        conn.close()
    return {"ok": True, "status": case["status"], "verdict": case["verdict"],
            "runs": runs, "redirect": f"/cases/{case_id}/report"}

@app.get("/api/cases/{case_id}/events")
async def case_events(request: Request, case_id: int):
    user, csrf, redirect = require_user(request)
    if redirect:
        return JSONResponse({"ok": False}, status_code=401)
    async def stream():
        sent = 0
        for _ in range(240):
            conn = connect()
            try:
                case = get_case(conn, case_id, user)
                runs = [dict(r) for r in conn.execute(
                    "SELECT * FROM adapter_runs WHERE case_id=? AND seq>? ORDER BY seq",
                    (case_id, sent)).fetchall()]
                status = case["status"] if case else "complete"
            finally:
                conn.close()
            for run in runs:
                sent = run["seq"]
                yield "data: " + json.dumps({"type": "step", **run}) + "\n\n"
            if status == "complete":
                yield "data: " + json.dumps(
                    {"type": "done", "redirect": f"/cases/{case_id}/report"}) + "\n\n"
                return
            await asyncio.sleep(0.5)
        yield "data: " + json.dumps({"type": "done", "redirect": f"/cases/{case_id}/report"}) + "\n\n"
    return StreamingResponse(stream(), media_type="text/event-stream")

# ---------- dossier report ----------
def load_dossier(conn, case_id, user):
    case = get_case(conn, case_id, user)
    if not case:
        return None
    rec = conn.execute("SELECT * FROM identity_records WHERE case_id=?", (case_id,)).fetchone()
    identity = json.loads(rec["data_json"]) if rec else {}
    forensics = json.loads(rec["forensics_json"]) if rec else {}
    metrics = json.loads(case.get("metrics_json") or "{}")
    claims = [dict(r) for r in conn.execute(
        "SELECT * FROM claims WHERE case_id=? ORDER BY sort_order", (case_id,)).fetchall()]
    runs = [dict(r) for r in conn.execute(
        "SELECT * FROM adapter_runs WHERE case_id=? ORDER BY seq", (case_id,)).fetchall()]
    clusters = []
    for r in conn.execute("SELECT * FROM clusters WHERE case_id=? ORDER BY sort_order", (case_id,)):
        data = json.loads(r["data_json"])
        clusters.append({"id": r["id"], "label": r["label"], "score_bits": r["score_bits"],
                         "members": data.get("members", []), "why_not": data.get("why_not", [])})
    photo_checks = [dict(r) for r in conn.execute(
        "SELECT * FROM photo_checks WHERE case_id=? ORDER BY sort_order", (case_id,)).fetchall()]
    contradictions = [dict(r) for r in conn.execute(
        "SELECT * FROM contradictions WHERE case_id=? ORDER BY sort_order", (case_id,)).fetchall()]
    audit_rows = [dict(r) for r in conn.execute(
        "SELECT * FROM audit_log WHERE case_id=? ORDER BY id", (case_id,)).fetchall()]
    chain_valid, chain_count = verify_audit_chain(conn, case_id)
    artifacts = [dict(r) for r in conn.execute(
        "SELECT id,kind,title,url,http_status,sha256,fetched_at,source_group FROM artifacts "
        "WHERE case_id=? ORDER BY id", (case_id,)).fetchall()]
    # action bar
    actions = []
    phones = identity.get("phones", [])
    emails = identity.get("emails", [])
    if phones:
        chk = check_phone(phones[0])
        digits = re.sub(r"\D", "", chk["e164"] or phones[0])
        actions.append({"label": "WhatsApp", "url": f"https://wa.me/{digits}", "kind": "contact",
                        "note": chk["e164"]})
        actions.append({"label": "Call", "url": f"tel:{chk['e164']}", "kind": "contact", "note": chk["e164"]})
    if emails:
        actions.append({"label": "Email", "url": f"mailto:{emails[0]}", "kind": "contact", "note": emails[0]})
    declared_profiles = identity.get("declared_profiles") or metrics.get("declared_profiles") or []
    if not declared_profiles:
        from .engine.ingest import declared_profiles as _dp
        declared_profiles = _dp(identity.get("raw_text_excerpt", ""),
                                identity.get("links", []))
    # One row per platform: declared profile, else best cross-searched
    # candidate, else the honest search outcome. Never just "not given".
    members = [m for cl in clusters for m in cl.get("members", [])]
    profile_rows = []
    for row in declared_profiles:
        entry = dict(row)
        if row.get("state") == "nothing":
            found = [m for m in members
                     if m.get("platform") == row["platform"]
                     and m.get("found_via") == "cross-search"]
            found.sort(key=lambda m: m.get("score", {}).get("bits", 0), reverse=True)
            entry["found"] = found[:3]
            entry["found_count"] = len(found)
            search_runs = [r for r in runs
                           if row["platform"].lower() in (r.get("reason") or "").lower()
                           and "cross-search" in (r.get("adapter") or "").lower()]
            entry["search_status"] = search_runs[-1]["status"] if search_runs else ""
        profile_rows.append(entry)
    # waterfall from primary persona signals
    waterfall = []
    if clusters and clusters[0]["members"]:
        waterfall = clusters[0]["members"][0].get("score", {}).get("signals", [])
    # timeline years
    years = []
    for emp in identity.get("employers", []):
        for key in ("start", "end"):
            m = re.match(r"(\d{4})", str(emp.get(key, "")))
            if m:
                years.append(int(m.group(1)))
    for edu in identity.get("education", []):
        for key in ("start", "end"):
            m = re.match(r"(\d{4})", str(edu.get(key, "")))
            if m:
                years.append(int(m.group(1)))
    timeline = {"min_year": min(years) if years else 2018,
                "max_year": max(years + [datetime.now(timezone.utc).year]) if years else 2026}
    # reply packet (Tab IV): neutral clarification request
    flagged = [c for c in contradictions if c["include_in_reply"]]
    reply_lines = [f"Dear {identity.get('full_name') or 'Candidate'},", "",
                   "Thank you for your application. Before we proceed, please clarify "
                   "the following point(s) from your CV:", ""]
    for c in flagged:
        reply_lines.append(f"- {c['detail']}")
    if not flagged:
        reply_lines.append("- No contradictions are currently flagged.")
    reply_lines += ["", "A short written explanation is sufficient. Thank you.",
                    "", "Kind regards,", "Hiring Team"]
    reply_packet_text = "\n".join(reply_lines)
    # timeline bars (month precision)
    from .engine.normalize import parse_interval as _pi
    bars = []
    for emp in identity.get("employers", []):
        st, en = _pi(emp.get("start", ""), emp.get("end", ""))
        if st and en:
            bars.append({"label": f"{emp.get('role','')} — {emp.get('org','')}",
                         "sub": f"{emp.get('start','')} – {emp.get('end','')}"
                                + (f" · {emp['city']}" if emp.get("city") else "")
                                + (f" · {emp.get('mode','')}" if emp.get("mode") else ""),
                         "start_m": st, "end_m": en, "kind": "work",
                         "org": emp.get("org", ""), "mode": emp.get("mode", "On-site")})
    for edu in identity.get("education", []):
        st, en = _pi(str(edu.get("start", "")), str(edu.get("end", "")))
        if st and en:
            bars.append({"label": f"{edu.get('degree','')} — {edu.get('institution','')}",
                         "sub": f"{edu.get('start','')} – {edu.get('end','')}",
                         "start_m": st, "end_m": en, "kind": "education",
                         "org": edu.get("institution", ""), "mode": ""})
    if bars:
        lo = min(b["start_m"] for b in bars); hi = max(b["end_m"] for b in bars)
        span = max(1, hi - lo)
        for b in bars:
            b["left"] = round((b["start_m"] - lo) / span * 100, 1)
            b["width"] = max(2.0, round((b["end_m"] - b["start_m"]) / span * 100, 1))
    photo_stamp = metrics.get("photo_stamp") or (
        PHOTO_STAMPS.get(photo_checks[0]["result"], "UNCHECKED") if photo_checks
        else "UNCHECKED")
    return {"case": case, "identity": identity, "forensics": forensics, "metrics": metrics,
            "declared_profiles": declared_profiles, "profile_rows": profile_rows,
            "reply_packet_text": reply_packet_text,
            "flagged": flagged, "timeline_bars": bars, "photo_stamp": photo_stamp,
            "checks_completed": metrics.get("checks_completed",
                                            sum(1 for r in runs if r["status"] in ("HIT", "MISS"))),
            "checks_total": metrics.get("checks_total", len(runs)),
            "claims": claims, "runs": runs, "clusters": clusters,
            "photo_checks": photo_checks, "contradictions": contradictions,
            "audit_rows": audit_rows, "chain_valid": chain_valid, "chain_count": chain_count,
            "artifacts": artifacts, "actions": actions, "waterfall": waterfall,
            "timeline": timeline,
            "why_not": metrics.get("why_not", []),
            "cannot_link_pairs": metrics.get("cannot_link_pairs", [])}

@app.get("/cases/{case_id}/report", response_class=HTMLResponse)
def case_report(request: Request, case_id: int, redacted: int = 0):
    user, csrf, redirect = require_user(request)
    if redirect:
        return redirect
    conn = connect()
    try:
        dossier = load_dossier(conn, case_id, user)
        settings, _masked = settings_context(conn, user)
    finally:
        conn.close()
    if not dossier:
        return PlainTextResponse("Case not found", status_code=404)
    dossier["redacted"] = bool(redacted)
    dossier["theme"] = settings.get("theme", "noir") or "noir"
    if redacted:
        # Server-side projection: personal identifiers never reach the page.
        ident = dict(dossier["identity"])
        for key in ("full_name", "name_variants", "emails", "phones", "links",
                    "declared_profiles", "portrait_path", "raw_text_excerpt", "handles"):
            ident[key] = [] if isinstance(ident.get(key), list) else ""
        dossier["identity"] = ident
        dossier["declared_profiles"] = []
        dossier["profile_rows"] = []
        dossier["actions"] = []
        dossier["photo_checks"] = []
        dossier["photo_stamp"] = "Redacted"
        dossier["case"] = {**dossier["case"], "candidate_name": "Candidate (redacted)"}
        dossier["reply_packet_text"] = ""
        dossier["claims"] = [{**c, "claim": f"{c['category']} claim (redacted)",
                              "evidence": "Redacted"} for c in dossier["claims"]]
        dossier["clusters"] = [
            {**cl, "members": [{**m, "name": "Profile (redacted)", "handle": "",
                                "url": "", "bio": "", "email": "", "avatar_url": ""}
                               for m in cl["members"]]}
            for cl in dossier["clusters"]]
        dossier["runs"] = [{**r, "query": "", "reason": r["reason"]}
                           for r in dossier["runs"]]
        dossier["audit_rows"] = [{**a, "actor_email": "", "note": ""}
                                 for a in dossier["audit_rows"]]
        dossier["why_not"] = []
        dossier["cannot_link_pairs"] = []
        dossier["metrics"] = {**dossier["metrics"],
                              "contact_checks": {"emails": {}, "phones": {}},
                              "declared_profiles": []}
    return render(request, "dossier.html", dossier)

@app.get("/cases/{case_id}/portrait")
def case_portrait(request: Request, case_id: int):
    user, csrf, redirect = require_user(request)
    if redirect:
        return PlainTextResponse("Authentication required", status_code=401)
    conn = connect()
    try:
        case = get_case(conn, case_id, user)
        if not case:
            return PlainTextResponse("Case not found", status_code=404)
        rec = conn.execute("SELECT data_json FROM identity_records WHERE case_id=?",
                           (case_id,)).fetchone()
        identity = json.loads(rec["data_json"]) if rec else {}
    finally:
        conn.close()
    path = identity.get("portrait_path", "")
    if not path or not Path(path).exists():
        return PlainTextResponse("No portrait on file", status_code=404)
    return FileResponse(path, headers={"X-Content-Type-Options": "nosniff",
                                       "Cache-Control": "private, no-store"})

@app.get("/cases/{case_id}/reply-packet", response_class=HTMLResponse)
def reply_packet(request: Request, case_id: int):
    return RedirectResponse(f"/cases/{case_id}/report#tab-contacts", status_code=303)

# ---------- API actions ----------
def _api_user(request):
    user, csrf = current_user(request)
    return user, csrf

@app.post("/api/cases/{case_id}/rerun-unchecked")
async def rerun_unchecked(request: Request, case_id: int):
    user, csrf = _api_user(request)
    if not user:
        return JSONResponse({"ok": False}, status_code=401)
    conn = connect()
    try:
        case = get_case(conn, case_id, user)
        if not case:
            return JSONResponse({"ok": False}, status_code=404)
        rec = conn.execute("SELECT data_json FROM identity_records WHERE case_id=?", (case_id,)).fetchone()
        identity = json.loads(rec["data_json"]) if rec else {}
        api_keys = api_keys_for(conn, user["id"])
        conn.execute("UPDATE cases SET status='running' WHERE id=?", (case_id,))
        audit(conn, case_id, user["email"], "rerun_unchecked", f"case:{case_id}",
              "Re-examination of unchecked sources authorised")
        conn.commit()
    finally:
        conn.close()
    def _run():
        thread_conn = connect()
        try:
            run_pipeline(thread_conn, case_id, identity, api_keys, user["email"],
                         case.get("adapter_mode", "full"))
        finally:
            thread_conn.close()
    threading.Thread(target=_run, daemon=True).start()
    return {"ok": True, "redirect": f"/cases/{case_id}/report"}

@app.post("/api/cases/{case_id}/claims/{claim_id}/adjudicate")
async def adjudicate_claim(request: Request, case_id: int, claim_id: int):
    user, csrf = _api_user(request)
    if not user:
        return JSONResponse({"ok": False}, status_code=401)
    body = await request.json()
    decision = body.get("decision", "pending")
    if decision not in ("confirmed", "rejected", "pending"):
        return JSONResponse({"ok": False, "error": "Invalid decision"}, status_code=400)
    conn = connect()
    try:
        if not get_case(conn, case_id, user):
            return JSONResponse({"ok": False}, status_code=404)
        conn.execute("UPDATE claims SET adjudication=?, adjudication_note=? WHERE id=? AND case_id=?",
                     (decision, body.get("note", ""), claim_id, case_id))
        entry = audit(conn, case_id, user["email"], "claim_adjudicated", f"claim:{claim_id}",
                      f"decision={decision} note={body.get('note','')}")
        conn.commit()
        claim = dict(conn.execute("SELECT * FROM claims WHERE id=?", (claim_id,)).fetchone())
    finally:
        conn.close()
    return {"ok": True, "claim": claim, "audit_entry": entry}

@app.post("/api/cases/{case_id}/photos/{photo_id}/adjudicate")
async def adjudicate_photo(request: Request, case_id: int, photo_id: int):
    user, csrf = _api_user(request)
    if not user:
        return JSONResponse({"ok": False}, status_code=401)
    body = await request.json()
    verdict = body.get("human_verdict", "")
    if verdict not in ("same", "different", "inconclusive"):
        return JSONResponse({"ok": False, "error": "Invalid verdict"}, status_code=400)
    conn = connect()
    try:
        if not get_case(conn, case_id, user):
            return JSONResponse({"ok": False}, status_code=404)
        conn.execute("UPDATE photo_checks SET human_verdict=? WHERE id=? AND case_id=?",
                     (verdict, photo_id, case_id))
        entry = audit(conn, case_id, user["email"], "photo_adjudicated", f"photo:{photo_id}",
                      f"human_verdict={verdict}")
        conn.commit()
        photo = dict(conn.execute("SELECT * FROM photo_checks WHERE id=?", (photo_id,)).fetchone())
    finally:
        conn.close()
    return {"ok": True, "photo_check": photo, "audit_entry": entry}

@app.post("/api/cases/{case_id}/contradictions/{cid}/reply")
async def contradiction_reply(request: Request, case_id: int, cid: int):
    user, csrf = _api_user(request)
    if not user:
        return JSONResponse({"ok": False}, status_code=401)
    body = await request.json()
    conn = connect()
    try:
        if not get_case(conn, case_id, user):
            return JSONResponse({"ok": False}, status_code=404)
        conn.execute("UPDATE contradictions SET include_in_reply=? WHERE id=? AND case_id=?",
                     (1 if body.get("include_in_reply") else 0, cid, case_id))
        conn.commit()
    finally:
        conn.close()
    return {"ok": True}

@app.post("/api/cases/{case_id}/notes")
async def add_note(request: Request, case_id: int):
    user, csrf = _api_user(request)
    if not user:
        return JSONResponse({"ok": False}, status_code=401)
    body = await request.json()
    note = (body.get("note") or "").strip()
    if not note:
        return JSONResponse({"ok": False, "error": "Note is empty"}, status_code=400)
    conn = connect()
    try:
        if not get_case(conn, case_id, user):
            return JSONResponse({"ok": False}, status_code=404)
        entry = audit(conn, case_id, user["email"], "reviewer_note", f"case:{case_id}", note)
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "audit_entry": entry}

@app.post("/api/cases/{case_id}/verify-link")
def issue_verify_link(request: Request, case_id: int):
    user, csrf = _api_user(request)
    if not user:
        return JSONResponse({"ok": False}, status_code=401)
    conn = connect()
    try:
        case = get_case(conn, case_id, user)
        if not case:
            return JSONResponse({"ok": False}, status_code=404)
        token = secrets.token_urlsafe(24)
        expires = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(timespec="seconds")
        conn.execute("INSERT INTO verify_tokens(case_id,token_hash,expires_at,created_at) VALUES(?,?,?,?)",
                     (case_id, token_hash(token), expires, now_iso()))
        existing = conn.execute("SELECT COUNT(*) AS c FROM verify_items WHERE case_id=?",
                                (case_id,)).fetchone()["c"]
        if existing == 0:
            rec = conn.execute("SELECT data_json FROM identity_records WHERE case_id=?",
                               (case_id,)).fetchone()
            identity = json.loads(rec["data_json"]) if rec else {}
            items = []
            for email in identity.get("emails", [])[:1]:
                items.append((f"Confirm control of {email}", "email_otp"))
            items.append(("Confirm the LinkedIn or GitHub profile that belongs to you", "profile_url"))
            for i, (label, kind) in enumerate(items):
                conn.execute("INSERT INTO verify_items(case_id,label,kind,status,sort_order)"
                             " VALUES(?,?,?,'open',?)", (case_id, label, kind, i))
        audit(conn, case_id, user["email"], "verify_link_issued", f"case:{case_id}",
              f"Track B confirmation link issued; expires {expires}")
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "url": f"/verify/{token}", "expires_at": expires}

@app.get("/api/cases/{case_id}/artifacts/{artifact_id}")
def get_artifact(request: Request, case_id: int, artifact_id: int):
    user, csrf = _api_user(request)
    if not user:
        return JSONResponse({"ok": False}, status_code=401)
    conn = connect()
    try:
        if not get_case(conn, case_id, user):
            return JSONResponse({"ok": False}, status_code=404)
        row = conn.execute("SELECT * FROM artifacts WHERE id=? AND case_id=?",
                           (artifact_id, case_id)).fetchone()
        if not row:
            return JSONResponse({"ok": False}, status_code=404)
        artifact = dict(row)
        artifact["payload"] = json.loads(artifact.pop("payload_json") or "{}")
    finally:
        conn.close()
    return {"ok": True, "artifact": artifact}

@app.get("/api/cases/{case_id}/export/json")
def export_json(request: Request, case_id: int):
    user, csrf = _api_user(request)
    if not user:
        return JSONResponse({"ok": False}, status_code=401)
    conn = connect()
    try:
        dossier = load_dossier(conn, case_id, user)
        if not dossier:
            return JSONResponse({"ok": False}, status_code=404)
        bundle = {"case": dossier["case"], "identity": dossier["identity"],
                  "claims": dossier["claims"], "adapter_runs": dossier["runs"],
                  "clusters": dossier["clusters"], "photo_checks": dossier["photo_checks"],
                  "contradictions": dossier["contradictions"],
                  "audit_log": dossier["audit_rows"], "chain_valid": dossier["chain_valid"],
                  "exported_at": now_iso()}
        bundle.pop("case", None)
        bundle["case"] = {k: v for k, v in dossier["case"].items() if k != "file_path"}
    finally:
        conn.close()
    return JSONResponse(bundle, headers={
        "Content-Disposition": f'attachment; filename="veritas-case-{case_id}.json"'})

# ---------- Track B verify portal ----------
@app.get("/verify/{token}", response_class=HTMLResponse)
def verify_portal(request: Request, token: str):
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM verify_tokens WHERE token_hash=? AND expires_at>?",
                           (token_hash(token), now_iso())).fetchone()
        if not row:
            return render(request, "verify_portal.html",
                          {"invalid": True, "items": [], "case": None, "token": token}, 404)
        case = dict(conn.execute("SELECT * FROM cases WHERE id=?", (row["case_id"],)).fetchone())
        items = [dict(r) for r in conn.execute(
            "SELECT * FROM verify_items WHERE case_id=? ORDER BY sort_order",
            (row["case_id"],)).fetchall()]
    finally:
        conn.close()
    return render(request, "verify_portal.html",
                  {"invalid": False, "items": items, "case": case, "token": token,
                   "completed_at": row["completed_at"]})

@app.post("/verify/{token}")
async def verify_submit(request: Request, token: str):
    form = await request.form()
    conn = connect()
    demo_code = ""
    try:
        row = conn.execute("SELECT * FROM verify_tokens WHERE token_hash=? AND expires_at>?",
                           (token_hash(token), now_iso())).fetchone()
        if not row:
            return render(request, "verify_portal.html",
                          {"invalid": True, "items": [], "case": None, "token": token}, 404)
        case_id = row["case_id"]
        action = form.get("action", "")
        if action == "send_otp":
            code = f"{secrets.randbelow(1000000):06d}"
            conn.execute("UPDATE verify_items SET otp_hash=? WHERE case_id=? AND kind='email_otp'",
                         (hashlib.sha256(code.encode()).hexdigest(), case_id))
            print(f"[Veritas Track B] OTP for case {case_id}: {code}")
            demo_code = code
            conn.commit()
        elif action == "submit":
            items = conn.execute("SELECT * FROM verify_items WHERE case_id=?", (case_id,)).fetchall()
            for item in items:
                response = (form.get(f"item_{item['id']}") or "").strip()
                if item["kind"] == "email_otp":
                    submitted = (form.get("otp_code") or "").strip()
                    if submitted and item["otp_hash"] and hmac.compare_digest(
                            hashlib.sha256(submitted.encode()).hexdigest(), item["otp_hash"]):
                        conn.execute("UPDATE verify_items SET status='confirmed', response=? WHERE id=?",
                                     ("OTP confirmed", item["id"]))
                elif response:
                    conn.execute("UPDATE verify_items SET status='confirmed', response=? WHERE id=?",
                                 (response, item["id"]))
            remaining = conn.execute(
                "SELECT COUNT(*) AS c FROM verify_items WHERE case_id=? AND status='open'",
                (case_id,)).fetchone()["c"]
            # recompute after updates in same transaction
            conn.commit()
            remaining = conn.execute(
                "SELECT COUNT(*) AS c FROM verify_items WHERE case_id=? AND status='open'",
                (case_id,)).fetchone()["c"]
            otp_done = conn.execute(
                "SELECT COUNT(*) AS c FROM verify_items WHERE case_id=? AND kind='email_otp' AND status='confirmed'",
                (case_id,)).fetchone()["c"]
            if otp_done:
                conn.execute("UPDATE cases SET verdict='VERIFIED (SELF-ATTESTED)' WHERE id=?", (case_id,))
            if remaining == 0:
                conn.execute("UPDATE verify_tokens SET completed_at=? WHERE id=?",
                             (now_iso(), row["id"]))
            audit(conn, case_id, "candidate@track-b", "track_b_submission", f"case:{case_id}",
                  f"Confirmation items submitted; {remaining} item(s) remain open")
            conn.commit()
        case = dict(conn.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone())
        items = [dict(r) for r in conn.execute(
            "SELECT * FROM verify_items WHERE case_id=? ORDER BY sort_order", (case_id,)).fetchall()]
        token_row = conn.execute("SELECT * FROM verify_tokens WHERE id=?", (row["id"],)).fetchone()
    finally:
        conn.close()
    return render(request, "verify_portal.html",
                  {"invalid": False, "items": items, "case": case, "token": token,
                   "demo_code": demo_code, "completed_at": token_row["completed_at"]})

# ---------- settings (drawer on Screen 2) ----------
@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    return RedirectResponse("/search?settings=1", status_code=303)

@app.post("/settings")
async def settings_submit(request: Request):
    user, csrf, redirect = require_user(request)
    if redirect:
        return redirect
    form = await request.form()
    if not check_csrf(request, form.get("csrf_token", ""), csrf):
        return PlainTextResponse("CSRF validation failed", status_code=400)
    try:
        retention = max(7, min(365, int(form.get("retention_days") or 30)))
    except ValueError:
        retention = 30
    theme = form.get("theme") if form.get("theme") in ("noir", "marble") else "noir"
    conn = connect()
    try:
        conn.execute("INSERT INTO user_settings(user_id,retention_days,theme) VALUES(?,?,?) "
                     "ON CONFLICT(user_id) DO UPDATE SET retention_days=excluded.retention_days,"
                     " theme=excluded.theme", (user["id"], retention, theme))
        for field, column in (("github_token", "github_token_enc"),
                              ("serper_key", "serper_key_enc"),
                              ("brave_key", "brave_key_enc"),
                              ("exa_key", "exa_key_enc")):
            value = (form.get(field) or "").strip()
            if value:
                conn.execute(f"UPDATE user_settings SET {column}=? WHERE user_id=?",
                             (encrypt_secret(value), user["id"]))
        searxng = (form.get("searxng_url") or "").strip()
        if searxng:
            conn.execute("UPDATE user_settings SET searxng_url=? WHERE user_id=?",
                         (searxng, user["id"]))
        audit(conn, None, user["email"], "settings_updated", f"user:{user['id']}",
              f"retention_days={retention} theme={theme}")
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse("/search?settings=1", status_code=303)

@app.post("/api/settings/purge")
def settings_purge(request: Request):
    user, csrf = _api_user(request)
    if not user:
        return JSONResponse({"ok": False}, status_code=401)
    count = purge_expired(actor=user["email"], user_id=None if user.get("is_admin") else user["id"])
    return {"ok": True, "purged": count}


# ---------- contradiction recalculation / photo upload / ownership code ----------
@app.post("/api/cases/{case_id}/employers/{index}/mode")
async def employer_mode(request: Request, case_id: int, index: int):
    """Mark Remote / Part-Time (or restore On-site) and recalculate live."""
    user, csrf = _api_user(request)
    if not user:
        return JSONResponse({"ok": False}, status_code=401)
    body = await request.json()
    mode = body.get("mode", "")
    if mode not in ("Remote", "Part-Time", "Hybrid", "Contract", "On-site"):
        return JSONResponse({"ok": False, "error": "Invalid mode"}, status_code=400)
    from .engine.contradictions import check_timeline
    conn = connect()
    try:
        case = get_case(conn, case_id, user)
        if not case:
            return JSONResponse({"ok": False}, status_code=404)
        rec = conn.execute("SELECT data_json FROM identity_records WHERE case_id=?",
                           (case_id,)).fetchone()
        identity = json.loads(rec["data_json"]) if rec else {}
        employers = identity.get("employers", [])
        if index < 0 or index >= len(employers):
            return JSONResponse({"ok": False, "error": "No such role"}, status_code=404)
        employers[index]["mode"] = mode
        identity["employers"] = employers
        flags = check_timeline(identity)
        conn.execute("DELETE FROM contradictions WHERE case_id=?", (case_id,))
        for i, c in enumerate(flags):
            conn.execute(
                "INSERT INTO contradictions(case_id,kind,severity,detail,delta_bits,"
                "include_in_reply,sort_order) VALUES(?,?,?,?,?,?,?)",
                (case_id, c["kind"], c["severity"], c["detail"], c["delta_bits"],
                 1 if c["severity"] == "CONTRADICTION" else 0, i))
        hard = sum(1 for c in flags if c["severity"] == "CONTRADICTION")
        verdict = case["verdict"]
        if hard and verdict != "VERIFIED (SELF-ATTESTED)":
            verdict = "CONTRADICTION"
        elif not hard and verdict == "CONTRADICTION":
            verdict = "POSSIBLE" if case["confidence_bits"] >= 1 else "UNCHECKED"
        conn.execute("UPDATE identity_records SET data_json=?, updated_at=? WHERE case_id=?",
                     (json.dumps(identity, default=str), now_iso(), case_id))
        conn.execute("UPDATE cases SET hard_flags=?, verdict=? WHERE id=?",
                     (hard, verdict, case_id))
        audit(conn, case_id, user["email"], "role_mode_marked", f"case:{case_id}",
              f"{employers[index].get('org','')} marked {mode}; "
              f"contradictions recalculated: {hard} hard flag(s)")
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "mode": mode, "hard_flags": hard, "verdict": verdict,
            "contradictions": flags}

@app.post("/api/cases/{case_id}/photo")
async def upload_photo(request: Request, case_id: int):
    """Manual CV portrait (kind=cv) or profile photo (kind=profile) upload;
    profile photos are hash-compared against the CV portrait immediately."""
    user, csrf = _api_user(request)
    if not user:
        return JSONResponse({"ok": False}, status_code=401)
    form = await request.form()
    if not check_csrf(request, form.get("csrf_token", ""), csrf):
        return JSONResponse({"ok": False, "error": "CSRF validation failed"}, status_code=400)
    kind = form.get("kind", "profile")
    upload = form.get("photo_file")
    if upload is None or not getattr(upload, "filename", ""):
        return JSONResponse({"ok": False, "error": "Choose a photo file"}, status_code=400)
    data = await upload.read()
    if len(data) > config.MAX_UPLOAD_BYTES:
        return JSONResponse({"ok": False, "error": "Photo exceeds the 10 MB limit"},
                            status_code=400)
    if not photo_hashes(data):
        return JSONResponse({"ok": False, "error": "Image could not be decoded"},
                            status_code=400)
    conn = connect()
    try:
        case = get_case(conn, case_id, user)
        if not case:
            return JSONResponse({"ok": False}, status_code=404)
        rec = conn.execute("SELECT data_json FROM identity_records WHERE case_id=?",
                           (case_id,)).fetchone()
        identity = json.loads(rec["data_json"]) if rec else {}
        config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        if kind == "cv":
            path = config.UPLOAD_DIR / f"portrait-{uuid.uuid4().hex}.img"
            path.write_bytes(data)
            identity["portrait_path"] = str(path)
            identity["portrait_hashes"] = photo_hashes(data)
            conn.execute("UPDATE identity_records SET data_json=?, updated_at=? WHERE case_id=?",
                         (json.dumps(identity, default=str), now_iso(), case_id))
            audit(conn, case_id, user["email"], "cv_portrait_uploaded",
                  f"case:{case_id}", "CV portrait added manually")
            conn.commit()
            return {"ok": True, "kind": "cv"}
        path = config.UPLOAD_DIR / f"profile-{uuid.uuid4().hex}.img"
        path.write_bytes(data)
        cv_bytes = b""
        if identity.get("portrait_path") and Path(identity["portrait_path"]).exists():
            cv_bytes = Path(identity["portrait_path"]).read_bytes()
        cmp = photo_compare(cv_bytes, data) if cv_bytes else {
            "result": "NO_CV_PHOTO", "stamp": "No Photo in CV",
            "phash_dist": None, "dhash_dist": None, "crop_result": "UNCHECKED"}
        order = conn.execute("SELECT COUNT(*) AS c FROM photo_checks WHERE case_id=?",
                             (case_id,)).fetchone()["c"]
        cur = conn.execute(
            "INSERT INTO photo_checks(case_id,label,cv_photo,other_photo,phash_dist,"
            "dhash_dist,crop_result,quality,result,human_verdict,sort_order)"
            " VALUES(?,?,?,?,?,?,?,?,?,'',?)",
            (case_id, form.get("label") or "Uploaded profile photo",
             f"/cases/{case_id}/portrait" if cv_bytes else "",
             f"/cases/{case_id}/photo-file/{path.name}",
             cmp["phash_dist"], cmp["dhash_dist"], cmp["crop_result"],
             f"Manual comparison · pHash {cmp['phash_dist']} · dHash {cmp['dhash_dist']}",
             cmp["result"], order))
        audit(conn, case_id, user["email"], "profile_photo_compared", f"case:{case_id}",
              f"stamp={cmp['stamp']}")
        conn.commit()
        return {"ok": True, "kind": "profile", "photo_check_id": cur.lastrowid,
                "stamp": cmp["stamp"], "result": cmp["result"]}
    finally:
        conn.close()

@app.get("/cases/{case_id}/photo-file/{name}")
def case_photo_file(request: Request, case_id: int, name: str):
    user, csrf, redirect = require_user(request)
    if redirect:
        return PlainTextResponse("Authentication required", status_code=401)
    conn = connect()
    try:
        if not get_case(conn, case_id, user):
            return PlainTextResponse("Case not found", status_code=404)
    finally:
        conn.close()
    path = config.UPLOAD_DIR / Path(name).name
    if not path.exists():
        return PlainTextResponse("Photo not found", status_code=404)
    return FileResponse(path, headers={"X-Content-Type-Options": "nosniff",
                                       "Cache-Control": "private, no-store"})

@app.post("/api/cases/{case_id}/verify-code")
def issue_verify_code(request: Request, case_id: int):
    """Proof-of-possession: 6-digit code for email (SMTP if configured) or a
    ready-to-send WhatsApp message. Never claims delivery it did not make."""
    user, csrf = _api_user(request)
    if not user:
        return JSONResponse({"ok": False}, status_code=401)
    conn = connect()
    try:
        case = get_case(conn, case_id, user)
        if not case:
            return JSONResponse({"ok": False}, status_code=404)
        rec = conn.execute("SELECT data_json FROM identity_records WHERE case_id=?",
                           (case_id,)).fetchone()
        identity = json.loads(rec["data_json"]) if rec else {}
        code = f"{secrets.randbelow(1000000):06d}"
        existing = conn.execute(
            "SELECT id FROM verify_items WHERE case_id=? AND kind='email_otp'",
            (case_id,)).fetchone()
        if existing:
            conn.execute("UPDATE verify_items SET otp_hash=?, status='open' WHERE id=?",
                         (hashlib.sha256(code.encode()).hexdigest(), existing["id"]))
        else:
            email0 = (identity.get("emails") or [""])[0]
            conn.execute("INSERT INTO verify_items(case_id,label,kind,status,otp_hash,sort_order)"
                         " VALUES(?,?,?,'open',?,0)",
                         (case_id, f"Confirm control of {email0}", "email_otp",
                          hashlib.sha256(code.encode()).hexdigest()))
        token = new_token()
        expires = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(timespec="seconds")
        conn.execute("INSERT INTO verify_tokens(case_id,token_hash,expires_at,created_at)"
                     " VALUES(?,?,?,?)", (case_id, token_hash(token), expires, now_iso()))
        audit(conn, case_id, user["email"], "verify_code_issued", f"case:{case_id}",
              "Proof-of-possession code issued")
        conn.commit()
    finally:
        conn.close()
    verify_url = f"/verify/{token}"
    message = (f"Hello {identity.get('full_name') or ''}, please confirm your application "
               f"details for verification. Your confirmation code is {code}. "
               f"Open this link and enter the code: {verify_url}")
    email_sent, email_note = False, "Email sending is not configured; use the WhatsApp message or share the code directly."
    emails = identity.get("emails", [])
    if config.SMTP_HOST and emails:
        try:
            import smtplib
            from email.message import EmailMessage
            msg = EmailMessage()
            msg["Subject"] = "Veritas — confirm your application details"
            msg["From"] = config.SMTP_FROM
            msg["To"] = emails[0]
            msg.set_content(message)
            with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=10) as smtp:
                smtp.starttls()
                if config.SMTP_USER:
                    smtp.login(config.SMTP_USER, config.SMTP_PASSWORD)
                smtp.send_message(msg)
            email_sent, email_note = True, f"Code sent to {emails[0]}."
        except Exception as e:
            email_note = f"Email could not be sent ({type(e).__name__}); use the WhatsApp message."
    whatsapp_url = ""
    phones = identity.get("phones", [])
    if phones:
        digits = re.sub(r"\D", "", check_phone(phones[0])["e164"] or phones[0])
        whatsapp_url = f"https://wa.me/{digits}?text={quote_plus(message)}"
    return {"ok": True, "code": code, "verify_url": verify_url,
            "whatsapp_url": whatsapp_url, "message": message,
            "email_sent": email_sent, "email_note": email_note}

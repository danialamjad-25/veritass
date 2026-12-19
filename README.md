# Veritas — Candidate Verification

Upload a CV, press **SEARCH**, and Veritas examines it automatically:
extracts the identity, verifies declared profiles (link or bare username),
searches by rare anchors where nothing is declared, cross-checks photos,
checks email/phone, flags timeline contradictions, and returns one
tabbed dossier with an honest verdict and one-click contact actions.
Checks that cannot be completed are marked **UNCHECKED** — never invented.

Three screens only:

1. **The Gate** — Sign In / Create Account / Continue as Guest.
   Login is never compulsory.
2. **Search & Cases** — CV upload (PDF/DOCX/TXT) or pasted text, one SEARCH
   button, live Examination Ledger (SSE), My Cases / All Cases drawer,
   Settings drawer (Marble light theme, retention, API keys).
3. **The Dossier** — sticky verdict header with side-by-side photo
   comparison, then four tabs: Identity & Photos · Accounts & Evidence ·
   Claims & Timeline · Contacts & Actions.

## Run on Windows (easiest)

1. Unzip `veritas.zip`.
2. Open the `veritas` folder (the one containing `app`, `requirements.txt`,
   and `START_VERITAS.bat`).
3. Double-click **`START_VERITAS.bat`**. It creates the virtual environment,
   installs components, starts the server, and opens
   <http://127.0.0.1:8000> in your browser.
4. Keep the window open while using Veritas; press `Ctrl+C` to stop.

One-command alternative (Command Prompt):

```bat
cd /d "C:\path\to\veritas" && call .venv\Scripts\activate.bat && python -m pip install -r requirements.txt && start "" cmd /c "timeout /t 5 >nul && start http://127.0.0.1:8000" && python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

## Run on macOS / Linux

```bash
cd veritas
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Then open <http://127.0.0.1:8000>.

## Administrator

The administrator signs in through the normal email + password form and
sees **all** cases (every user and guest, with owners). Guests and normal
users see only their own cases; another user's case returns 404.

- Email: `admin@veritas.local` (override with `VERITAS_ADMIN_EMAIL`)
- Password: set `VERITAS_ADMIN_PASSWORD` in `.env` (copy `.env.example`).
  For a first local run only, if the variable is unset, the seeded password
  is `VeritasAdmin!2026` — **change it via `.env` before hosting anywhere.**
  Setting the variable later rotates the stored hash on next startup.

## Configuration (.env)

Copy `.env.example` to `.env`. Everything works with zero keys: declared
profiles are fetched and verified directly, and every platform the CV does
not declare is **cross-searched automatically** — name + employer/title +
city + country, then name + university + graduation year — via a built-in
zero-key provider (DuckDuckGo HTML, Bing HTML fallback, rate-limited), plus
GitHub user search by name and location. Ranked candidate profiles return
with anchor evidence and Likely/Possible labels; if search is blocked or
rate-limited the check is honestly UNCHECKED with the reason. Add one search
provider key for stronger discovery (preferred over the zero-key provider):

- `SERPER_API_KEY`, `BRAVE_API_KEY`, `SEARXNG_BASE_URL` (self-hosted), or
  `EXA_API_KEY` — first configured provider wins, in that order.
- `VERITAS_SEARCH_MIN_INTERVAL` — seconds between search requests
  (default `1.0`).
- `GITHUB_TOKEN` — optional, raises GitHub API rate limits.
- `VERITAS_SMTP_*` — optional; enables emailing the candidate confirmation
  code. Without it, Veritas generates a ready-to-send WhatsApp message.
- Keys can also be entered per-user in **Settings** (stored encrypted).

## How the examination works

- **Extraction**: pypdf/pdfplumber + python-docx (no PyMuPDF), magic-byte
  and 10 MB validation, embedded hyperlinks, portrait extraction.
- **Declared profiles**: link in CV → verified directly; username only →
  profile link built and verified; nothing → automatic cross-search (below).
  The dossier never stops at "not given".
- **Cross-search**: for each undeclared platform (LinkedIn, GitHub,
  Instagram, Facebook, X) Veritas searches name + employer/title + city +
  country, falling back to name + university + graduation year. Keyed
  providers (Serper/Brave/SearXNG/Exa) are preferred; with no key a zero-key
  DuckDuckGo/Bing HTML provider runs instead, rate-limited and SSRF-guarded.
  GitHub also runs user search by name + location. Results are filtered to
  real profile URLs, deduped, clustered, and scored with anchor evidence
  for and against; public avatars are fetched for the photo cross-check.
- **Discovery**: plus GitHub REST (profile, public events, commit-author
  emails), ORCID, Gravatar, Wayback/crt.sh, one-hop pivot. Public
  metadata/OpenGraph only; no logged-in scraping, no account-enumeration
  probing. HTTP 403/429/captcha maps honestly to UNCHECKED with the reason.
- **Scoring**: Fellegi–Sunter log-odds with negative evidence, clustering
  into people, cannot-link separation, "Why Not #2".
- **Photos**: SHA-256 + pHash/dHash/colour-hash/crop-resistant comparison
  of the CV portrait against fetched public avatars, stamped
  Same Photo / Alike / Different / No Photo / UNCHECKED, with human
  Confirm / Different / Uncertain. No biometric templates.
- **Contradictions**: overlapping on-site roles in different cities, gaps,
  inflated years, degree/title conflicts, unreachable domains, duplicate
  photo under another name. Mark Remote / Part-Time recalculates live.
- **Verdict**: CORROBORATED / LIKELY MATCH / POSSIBLE / CONTRADICTION /
  UNCHECKED, plus VERIFIED (SELF-ATTESTED) after candidate confirmation.
  Evidence strength and check coverage are reported separately.
- **Also**: redacted hiring view (server-side), reply packet, candidate
  confirmation portal, hash-chained audit trail, JSON export, retention
  purge, Argon2id passwords, CSRF, SSRF-guarded fetching.

## Evaluation

```bash
python scripts/evaluate.py
```

Prints Precision@1, Hit@5, MRR, false-attribution rate, and a 4-stage
ablation over the synthetic evaluation set.

Cross-search unit tests (stubbed DuckDuckGo/Bing/GitHub fixtures, no
network needed):

```bash
python -m unittest discover -s tests -v
```

## Deploy: GitHub + Vercel

The repo is Vercel-ready: `api/index.py` exposes the FastAPI app to
Vercel's Python runtime and `vercel.json` rewrites every route to it, so
the hosted site plays exactly like the local app (Gate → Search → Dossier).

### 1. Push to GitHub (Windows)

Install Git for Windows (git-scm.com), create an empty repository named
`veritas` on github.com (no README/.gitignore — this folder already has
them), then in Command Prompt inside this folder:

```bat
cd /d "C:\Users\Danial\Downloads\veritas\veritas"
git init
git add .
git commit -m "Veritas candidate verification"
git branch -M main
git remote add origin https://github.com/YOUR-USERNAME/veritas.git
git push -u origin main
```

`.gitignore` keeps `.env`, `.venv`, the local database, uploads, and
secrets out of the repo — check `git status` before committing if unsure.
(GitHub Desktop works too: Add Local Repository → Publish repository.)

### 2. Import into Vercel

1. vercel.com → **Add New → Project** → import the `veritas` GitHub repo.
2. Framework preset: **Other**. Root directory: `./`. No build command,
   no output directory — `vercel.json` handles routing.
3. Before deploying, open **Environment Variables** and add (see
   `.env.example` for the full list):
   - `VERITAS_ADMIN_PASSWORD` — **required**; the app refuses to start
     on Vercel without it (the local demo password is never used there).
   - `VERITAS_SECRET_KEY` — **required in practice**; 64-char random hex
     (`python -c "import secrets; print(secrets.token_hex(32))"`), so
     sessions and encrypted keys survive across function instances.
   - `VERITAS_ADMIN_EMAIL` — optional (default `admin@veritas.local`).
   - Optional: `SERPER_API_KEY` / `BRAVE_API_KEY` / `EXA_API_KEY`
     (stronger profile search), `GITHUB_TOKEN`, `VERITAS_SMTP_*`.
4. **Deploy.** Every later `git push` redeploys automatically.
5. Open the deployment URL → Continue as Guest → upload a CV → SEARCH.
   Sign in as the administrator with the email/password from step 3 to
   see all cases.

### Honest limit: data on Vercel is ephemeral

Vercel functions have no persistent disk. Veritas detects Vercel and
keeps its SQLite database, uploads, and generated secret under `/tmp`,
which is **wiped on redeploy and not shared between function
instances**. The site works — gate, guest, search, dossier, admin — but
accounts and cases do **not** persist long-term, and a long examination
can hit the 60-second function limit in `vercel.json`. Treat the Vercel
deployment as the live demonstration.

For permanent hosting with data that survives, either:

- move the database to Postgres (e.g. Neon/Supabase) via `DATABASE_URL`
  plus object storage for uploads, or
- host the unchanged app where a real process and persistent disk exist
  — Render, Railway, Fly.io, or a VPS:

```bash
uvicorn app.main:app --host 0.0.0.0 --port $PORT
```

with `VERITAS_SECRET_KEY`, `VERITAS_ADMIN_PASSWORD`, and any provider
keys as environment variables and a persistent volume mounted for
`data/`. A mobile APK can wrap whichever hosted URL is live on HTTPS
(Capacitor/TWA).

## Deploy: Railway (recommended)

Railway is the better home for Veritas: it runs a real long-lived
process (no 60-second function limit, SSE streaming works as designed)
and a **persistent Volume** keeps the SQLite database, uploads,
accounts, and cases across deploys — exactly what Vercel cannot do.
The repo is Railway-ready: `railway.json` (Nixpacks build, start
command, `/healthz` healthcheck) and a `Procfile` fallback both run
`uvicorn app.main:app --host 0.0.0.0 --port $PORT`.

1. **Push to GitHub** — same steps as "1. Push to GitHub (Windows)"
   above.
2. railway.app → **New Project → Deploy from GitHub repo** → select the
   `veritas` repo. Railway detects Python from `requirements.txt` /
   `.python-version` and reads `railway.json`; no build settings to
   change. The first deploy may fail or restart until steps 3–4 are
   done — that is expected, the app refuses to start without an admin
   password.
3. **Add a Volume:** service → **Settings → Volumes → Add Volume**,
   mount path **`/data`**. This is where the database, uploads, and
   secret live permanently.
4. **Set Variables** (service → **Variables** tab; see `.env.example`):
   - `VERITAS_ADMIN_PASSWORD` — **required**; your choice, strong. The
     app refuses to start on Railway without it.
   - `VERITAS_SECRET_KEY` — **required in practice**; 64-char random
     hex (`python -c "import secrets; print(secrets.token_hex(32))"`),
     so sessions and encrypted keys stay valid across deploys.
   - `VERITAS_DATA_DIR` = `/data` — puts state on the Volume from
     step 3. (Railway also injects `RAILWAY_VOLUME_MOUNT_PATH`
     automatically; Veritas honours either.)
   - `VERITAS_ADMIN_EMAIL` — optional (default `admin@veritas.local`).
   - Optional: `SERPER_API_KEY` / `BRAVE_API_KEY` / `EXA_API_KEY`
     (stronger profile search), `GITHUB_TOKEN`, `VERITAS_SMTP_*`.
   - Do **not** set `PORT` — Railway injects it and the start command
     binds `0.0.0.0:$PORT`.
5. **Generate a domain:** service → **Settings → Networking →
   Generate Domain**. Railway health-checks `/healthz` before routing
   traffic to the new deploy.
6. Open the domain → Continue as Guest → upload a CV → SEARCH. Sign in
   as the administrator with the email/password from step 4 to see all
   cases.
7. Every later `git push` to `main` redeploys automatically; the
   Volume (accounts, cases, uploads) is untouched by redeploys.

Note: a Volume attaches to one service instance, so keep replicas at
1 while on SQLite. Scaling beyond that means the Postgres move via
`DATABASE_URL` plus object storage for uploads.

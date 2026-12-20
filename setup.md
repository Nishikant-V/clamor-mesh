# CLAMOR MESH setup

## 1. ESP32 firmware (optional for portal work)

- Install the PlatformIO IDE extension in VS Code (or the PlatformIO CLI).
- Open the gateway or node project under `net0-firmware/` one at a time.
- Flash from PlatformIO's device panel or CLI. Firmware keys under
  `net0-firmware/data/*.pem` are local secrets and are gitignored.
- Physical hardware is assumed working for backend/portal development; do not
  reflash or retest hardware unless you intend to.

## 2. Backend (`portal-end/backend`)

Requirements: Python 3.11+ (3.13 used locally) and the packages in
`requirements.txt`.

```bash
cd portal-end/backend
python -m venv venv
# Windows: venv\Scripts\activate    |  macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` and configure authentication (required — there are no default
credentials):

```dotenv
CLAMOR_ADMIN_TOKEN=<long-random-admin-token>
CLAMOR_RESPONDER_TOKEN=<long-random-responder-token>
CLAMOR_CIVILIAN_TOKENS={"<long-random-civilian-token>": 42}
```

Generate tokens with
`python -c "import secrets; print(secrets.token_urlsafe(48))"`.
When using multiple civilians, map each distinct token to its numeric user ID
(1–65535). If authentication is left unconfigured, protected endpoints return
HTTP 503 rather than running open.

Start the server from `portal-end/backend`:

```bash
fastapi dev main.py --port 8000
# or: uvicorn main:app --host 0.0.0.0 --port 8000
```

Startup applies Alembic migrations automatically to `portal.db` (or the
database in `DATABASE_URL`). Existing stamped databases are upgraded in place;
fresh databases are created at Alembic head. Back up any important database
before upgrading.

### Seeding / sharing data

- Keep `portal.db` out of Git (it is gitignored). Share JSON exports instead.
- Export from the backend: `python scripts/export_db.py` or
  `GET /api/debug/export` with an admin bearer token.
- Import locally: `python scripts/seed_db.py --in seed_data.json` (merge) or
  `--replace` (wipe application tables first).
- Fetch from a running server (requires `CLAMOR_ADMIN_TOKEN` in the
  environment):
  `CLAMOR_ADMIN_TOKEN=... python scripts/seed_db.py --from-api`
- Schema changes: edit `models/*.py`, then
  `alembic revision --autogenerate -m "describe"`, review the migration,
  `alembic upgrade head`, and export updated seed data if needed.

### Debug lab (`/debug`)

Debug routes are **off by default** (`DEBUG=0`). To use the local debug lab,
set `DEBUG=1` in `.env` and restart the backend. Open
`http://localhost:8000/debug` and enter the admin bearer token when prompted.

- `/api/debug/*` always requires the admin bearer token.
- `POST /api/debug/reset` deletes all application rows and stored voice files.
- Never commit `DEBUG=1` or expose debug access on an untrusted network.
- API documentation: `http://localhost:8000/docs` (use Authorize with a token).

## 3. Responder portal (`portal-end/responder-portal`)

Requirements: Node.js + npm.

```bash
cd portal-end/responder-portal
npm install
npm run dev
```

Open the portal and sign in with the bearer token configured on the backend.
The token is kept in tab session storage and attached to API/voice requests
automatically. Sign out from the session badge to clear it.

Build and lint:

```bash
npm run build
npm run lint
```

Offline map assets live in `portal-end/responder-portal/public/maps/` and are
documented in `public/maps/README.md`. Local backups under `map-backups/` are
untracked and must not be deleted or committed.

## 4. Tests

```bash
cd portal-end/backend
python -m pytest -q
```

Backend tests use isolated temporary SQLite databases and test-only tokens
from `tests/conftest.py`; they do not touch `portal.db`, `.env`, or real data.

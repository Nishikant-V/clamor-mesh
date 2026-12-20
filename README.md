# CLAMOR MESH (net0 Portal)

CLAMOR MESH is a local/LAN emergency SOS and responder-dispatch system. A
victim's phone connects to a nearby ESP32 node; reports hop over ESP-NOW to a
BLE-connected gateway, the Python FastAPI backend stores and triages them, and
the React responder portal displays incidents, responder assignments,
facilities, voice messages, and network telemetry. Offline maps, road routing
and simulated emergency-facility dispatch are bundled for use without internet
access.

## Repository layout

| Path | Purpose |
| --- | --- |
| `portal-end/backend/` | FastAPI API, SQLAlchemy models, Alembic migrations, packet codecs/handlers, offline routing and tests |
| `portal-end/responder-portal/` | React + TypeScript + Vite responder portal |
| `net0-firmware/` | ESP32 node/gateway firmware (PlatformIO) |
| `scripts/` | LAN startup and firewall helper scripts |
| `simulation/` | Mesh simulation utilities |

## Authentication and roles (required)

The API is fail-closed: **no bearer tokens are built in**. Configure secrets in
`portal-end/backend/.env` (gitignored; see `portal-end/backend/.env.example`):

- `CLAMOR_ADMIN_TOKEN` — `admin` role: full control, including destructive
  debug routes, user/node/responder/dispatch/assignment management, and AI
  prompt editing.
- `CLAMOR_RESPONDER_TOKEN` — `responder` role: operational/read access, report
  and message handling; cannot perform admin-only mutations.
- `CLAMOR_CIVILIAN_TOKENS` — JSON object mapping bearer tokens to civilian user
  IDs (`1`–`65535`), e.g. `{"<long-random-token>": 42}`. Civilians are scoped
  to their own user, reports, messages, and voice recordings.

Generate long random tokens, for example:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

If no tokens are configured, every protected endpoint returns HTTP `503`
instead of running open. Invalid/missing tokens return `401`; missing role
permissions return `403`. Tokens must be unique across roles. `CORS` controls
which browser origins may call the API, but it is **not** authentication.
Never commit `.env` or real tokens.

The responder portal asks for a token on load, validates it with
`GET /api/auth/me`, sends `Authorization: Bearer <token>` on all API and voice
upload requests, and keeps the token only in the current tab's session storage.
Expired/invalid tokens sign the user out automatically.

Public endpoints are limited to `GET /`, `GET /api/health`, and login/token
validation via `GET /api/auth/me` (which itself requires a valid bearer token).

## Quick start (development)

### Backend

```bash
cd portal-end/backend
python -m venv venv
# Windows: venv\Scripts\activate    |  macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env and set CLAMOR_ADMIN_TOKEN (plus optional responder/civilian tokens)
fastapi dev main.py --port 8000
```

Or run with Uvicorn from `portal-end/backend`:

```bash
uvicorn main:app --host 0.0.0.0 --port 8000
```

On startup the backend applies Alembic migrations:

- A fresh empty database is upgraded to `head`.
- A database with `alembic_version` is upgraded to `head`.
- An unstamped database whose schema already matches the current models is
  stamped at `head`.
- An unstamped database with an incomplete/older schema is refused with an
  error. Back it up and handle the migration manually instead of letting the
  app silently alter data.

Keep `DATABASE_URL` unset to use the local `portal-end/backend/portal.db`
(gitignored) or set it to a PostgreSQL URL if needed. Databases, audio under
`portal-end/backend/storage/`, `.env`, and firmware keys are local runtime data
and must not be committed.

### Responder portal

```bash
cd portal-end/responder-portal
npm install
npm run dev
```

Open the portal in a browser and enter one of the configured bearer tokens.
Other optional Vite settings are documented in
`portal-end/responder-portal/.env.example`.

### Hardware

Firmware projects live under `net0-firmware/`. Physical hardware is assumed
operational for portal work; flashing/building requires PlatformIO and is not
required to run the backend or portal.

## Debug lab

Debug routes are **disabled by default** (`DEBUG=0`). To enable them locally,
set `DEBUG=1` in `portal-end/backend/.env` and restart the backend:

- `GET /debug` serves the debug page only to an `admin` bearer token.
- All `/api/debug/*` endpoints require the `admin` bearer token even when
  enabled.
- `POST /api/debug/reset` deletes all application rows (including
  assignments/dispatches/outbound frames/network events) and best-effort
  removes stored voice files. Treat it as destructive.
- Leave `DEBUG=0` in any shared/LAN deployment unless the debug lab is
  genuinely needed, and never expose `/api/debug/*` without an admin token.

## Tests and checks

Backend tests use an isolated temporary SQLite database and test-only bearer
tokens defined in `portal-end/backend/tests/conftest.py`; they never use the
local `portal.db` or real credentials:

```bash
cd portal-end/backend
./venv/Scripts/python.exe -m pytest -q   # Windows
# or: python -m pytest -q
```

Frontend type-check/build and lint:

```bash
cd portal-end/responder-portal
npm run build
npm run lint
```

## Offline map and routing data

`portal-end/responder-portal/public/maps/bengaluru.pmtiles` and the road graph
JSON loaded by the portal and backend are intentionally bundled for offline
use. See `portal-end/responder-portal/public/maps/README.md` for provenance,
checksums, regeneration, and attribution. Local backups under
`portal-end/responder-portal/map-backups/` and `portal-end/backend/backups/`
are untracked local data and are ignored by Git.

## API documentation

When the backend is running, interactive OpenAPI docs are available at
`http://localhost:8000/docs`. Use the **Authorize** button with a bearer token
to call protected endpoints. `GET /api/health` reports liveness without auth.

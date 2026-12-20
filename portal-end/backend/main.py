
import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from sqlalchemy import inspect

from auth import (
    Principal,
    ROLE_ADMIN,
    auth_is_configured,
    authenticate_authorization_header,
    get_current_principal,
)
from database import Base, engine
from models import Assignment, Dispatch, EmergencyFacility, Message, NetworkEvent, Node, OutboundFrame, Report, Responder, User, VoiceMessage  # noqa: F401
from network_monitor import reconcile_gateway_ble_state_on_startup
from packets import esp_manager
from packets.packet_handler import mark_stale_nodes_offline

# Routers
from routes import (
    ai_router,
    debug_router,
    emergency_router,
    messages_router,
    network_router,
    nodes_router,
    reports_router,
    responders_router,
    stats_router,
    users_router,
)

# --------------------------------------------------
# Configuration
# --------------------------------------------------

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

OFFLINE_SWEEP_INTERVAL = 5

ENABLE_BLE = os.getenv("ENABLE_BLE", "0") == "1"
SEED_DEMO_DATA = os.getenv("SEED_DEMO_DATA", "0") == "1"

DEBUG = os.getenv("DEBUG", "0") == "1"

CORS_ORIGINS = [
    origin.strip()
    for origin in os.getenv(
        "CORS_ORIGINS",
        "http://help,http://help.com,http://www.help.com,"
        "http://192.168.4.2,"
        "http://localhost:5173,http://127.0.0.1:5173,"
        "http://192.168.4.2:5173,http://help.com:5173,"
        "http://www.help.com:5173"
    ).split(",")
    if origin.strip()
]

# Allow browsers opened on any private/LAN IPv4 (the laptop address can change
# between networks/restarts) as well as the local portal hostnames. The frontend
# normally uses the same-origin Vite /api proxy, but direct LAN API access is
# supported without pinning a single DHCP address.
DEFAULT_CORS_ORIGIN_REGEX = (
    r"^https?://("
    r"help|help\.com|www\.help\.com|localhost|127\.0\.0\.1|\[::1\]|"
    r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
    r"192\.168\.\d{1,3}\.\d{1,3}|"
    r"172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r")(:\d{1,5})?$"
)
CORS_ORIGIN_REGEX = os.getenv("CORS_ORIGIN_REGEX", DEFAULT_CORS_ORIGIN_REGEX).strip()


# --------------------------------------------------
# Database schema / Alembic consistency
# --------------------------------------------------

ALEMBIC_INI = Path(__file__).resolve().parent / "alembic.ini"


def _schema_matches_metadata() -> bool:
    """True when every current model table and column exists."""
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    for table_name, table in Base.metadata.tables.items():
        if table_name not in tables:
            return False
        columns = {column["name"] for column in inspector.get_columns(table_name)}
        if not {column.name for column in table.columns}.issubset(columns):
            return False
    return True


def _prepare_database() -> None:
    """Bring the database schema up to Alembic head.

    Alembic migrations are the single source of truth.  Existing stamped
    databases are upgraded in place; an unstamped database that already has
    the complete current schema (for example a test database created from
    metadata) is stamped at head.  Older unstamped databases are refused
    rather than silently altered.
    """
    # URL resolution happens in alembic/env.py via database.DATABASE_URL.
    config = AlembicConfig(str(ALEMBIC_INI))

    tables = set(inspect(engine).get_table_names())
    if not tables:
        alembic_command.upgrade(config, "head")
        logger.info("Database initialized with Alembic head schema")
        return

    if "alembic_version" in tables:
        alembic_command.upgrade(config, "head")
        logger.info("Database migrations applied to Alembic head")
        return

    if _schema_matches_metadata():
        alembic_command.stamp(config, "head")
        logger.warning(
            "Unversioned database already matched current metadata; stamped Alembic head"
        )
        return

    raise RuntimeError(
        "Existing database has no Alembic version and does not match the current "
        "schema. Back it up, then run `alembic stamp <base-revision>` / "
        "`alembic upgrade head` manually before starting the backend."
    )


# --------------------------------------------------
# Background tasks
# --------------------------------------------------

async def _offline_sweep():

    while True:

        try:
            marked = await asyncio.to_thread(
                mark_stale_nodes_offline
            )

            if marked:
                logger.info(
                    "Marked %s node(s) offline",
                    marked
                )

        except Exception:
            logger.exception("Offline sweep error")

        await asyncio.sleep(OFFLINE_SWEEP_INTERVAL)


# --------------------------------------------------
# FastAPI lifespan
# --------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):

    logger.info("Starting FastAPI backend...")

    if not auth_is_configured():
        logger.warning(
            "No API bearer tokens are configured. Protected endpoints will return "
            "503 until CLAMOR_ADMIN_TOKEN (and optional responder/civilian tokens) "
            "are set in portal-end/backend/.env."
        )

    # Apply Alembic migrations (single source of truth for schema changes).
    _prepare_database()

    # Seed bundled local emergency facilities (hospitals, police, fire stations)
    try:
        from database import SessionLocal
        from services.offline_responders import ensure_facilities_seeded

        with SessionLocal() as _db:
            added = ensure_facilities_seeded(_db)
        if added:
            logger.info("Seeded %s local emergency facilities", added)
    except Exception:
        logger.exception("Offline emergency facility seeding failed")

    # A previous process may have stopped while BLE was still marked connected.
    try:
        if reconcile_gateway_ble_state_on_startup():
            logger.info("Recorded gateway BLE disconnect after backend restart")
    except Exception:
        logger.exception("Gateway BLE startup reconciliation failed")

    # Auto-seed sample incidents only when explicitly enabled (SEED_DEMO_DATA=1)
    if SEED_DEMO_DATA:
        try:
            from database import SessionLocal
            from models.report import Report
            from scripts.seed_db import seed, load_json

            with SessionLocal() as _db:
                if _db.query(Report).count() == 0:
                    seed_file = Path(__file__).resolve().parent / "data" / "seed_data.json"
                    if seed_file.exists():
                        logger.info("SEED_DEMO_DATA=1 and database empty. Seeding sample incidents...")
                        seed(load_json(seed_file), mode="merge")
                        logger.info("Sample seeding complete.")
        except Exception as e:
            logger.warning(f"Startup demo seed skipped or failed: {e}")
    else:
        logger.info("Demo auto-seeding disabled (SEED_DEMO_DATA=0)")

    # Baseline clustering for existing reports
    from ai.cluster import enqueue_baseline

    enqueue_baseline()

    # Start background tasks
    tasks = []

    # Bluetooth is disabled by default in cloud hosting
    if ENABLE_BLE:

        logger.info("Starting ESP32 Bluetooth connection...")

        ble_task = asyncio.create_task(
            esp_manager.connect_to_esp32()
        )

        tasks.append(ble_task)

    else:
        logger.info("Bluetooth disabled (ENABLE_BLE=0)")

    # Monitor stale nodes
    sweep_task = asyncio.create_task(
        _offline_sweep()
    )

    tasks.append(sweep_task)

    logger.info("FastAPI backend started successfully")

    try:
        yield

    finally:

        logger.info("Stopping FastAPI backend...")

        # Cancel background tasks
        for task in tasks:
            task.cancel()

        await asyncio.gather(
            *tasks,
            return_exceptions=True
        )

        logger.info("FastAPI backend stopped")


# --------------------------------------------------
# FastAPI application
# --------------------------------------------------

app = FastAPI(
    title="net0 Portal",
    lifespan=lifespan
)


# --------------------------------------------------
# CORS
# --------------------------------------------------

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_origin_regex=CORS_ORIGIN_REGEX or None,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "Range"],
)


@app.get("/api/auth/me")
def auth_me(principal: Principal = Depends(get_current_principal)):
    """Validate a bearer token and return its role/scope for the portal."""
    return {
        "role": principal.role,
        "subject": principal.subject,
        "user_id": principal.user_id,
    }


# --------------------------------------------------
# API routers
# --------------------------------------------------

app.include_router(users_router)
app.include_router(nodes_router)
app.include_router(network_router)
app.include_router(reports_router)
app.include_router(responders_router)
app.include_router(emergency_router)
app.include_router(messages_router)
app.include_router(stats_router)
app.include_router(ai_router)


# Debug routes
if DEBUG:

    app.include_router(debug_router)

else:

    logger.info("DEBUG routes disabled (DEBUG=0)")


# --------------------------------------------------
# Static files
# --------------------------------------------------

STATIC_DIR = Path(__file__).parent / "static"

STATIC_DIR.mkdir(exist_ok=True)

# --------------------------------------------------
# Debug page
# --------------------------------------------------

@app.get("/debug", include_in_schema=False)
async def debug_page(authorization: str | None = Header(default=None)):

    if not DEBUG:
        raise HTTPException(status_code=404, detail="Not found")

    principal = authenticate_authorization_header(authorization)
    if principal.role != ROLE_ADMIN:
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    idx = STATIC_DIR / "debug.html"

    if idx.exists():

        return FileResponse(str(idx))

    return {
        "detail": "debug.html not found",
        "hint": "Check portal-end/backend/static/debug.html"
    }


# --------------------------------------------------
# Root endpoint
# --------------------------------------------------

@app.get("/")
async def root():

    return {
        "status": "online",
        "service": "net0 Portal",
        "ble_enabled": ENABLE_BLE,
        "ble_connected": esp_manager.is_ble_connected(),
    }

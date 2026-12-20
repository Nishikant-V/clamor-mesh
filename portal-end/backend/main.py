
import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import inspect, text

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

DEBUG = os.getenv("DEBUG", "1") != "0"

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
# Database compatibility
# --------------------------------------------------

def _ensure_report_columns() -> None:
    """Add missing report columns to existing databases."""

    try:
        inspector = inspect(engine)
        columns = {
            column["name"]
            for column in inspector.get_columns("reports")
        }
    except Exception:
        logger.exception("Could not inspect reports table")
        return

    statements = []

    if "cluster_id" not in columns:
        statements.append(
            "ALTER TABLE reports ADD COLUMN cluster_id VARCHAR(64)"
        )
        statements.append(
            "CREATE INDEX IF NOT EXISTS "
            "ix_reports_cluster_id ON reports (cluster_id)"
        )

    if "cluster_summary" not in columns:
        statements.append(
            "ALTER TABLE reports ADD COLUMN cluster_summary VARCHAR(600)"
        )

    if "cluster_responders" not in columns:
        statements.append(
            "ALTER TABLE reports ADD COLUMN cluster_responders JSON"
        )

    added_resolved = "resolved" not in columns

    if added_resolved:
        statements.append(
            "ALTER TABLE reports ADD COLUMN "
            "resolved BOOLEAN NOT NULL DEFAULT FALSE"
        )

    if not statements:
        return

    with engine.begin() as connection:

        for statement in statements:
            connection.execute(text(statement))

        if added_resolved:
            connection.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS "
                    "ix_reports_resolved ON reports (resolved)"
                )
            )

            connection.execute(
                text(
                    "UPDATE reports SET resolved = TRUE "
                    "WHERE lower(status) IN ('resolved', 'closed')"
                )
            )

    logger.info(
        "Database compatibility updates completed: %s",
        len(statements)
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

    # Initialize database tables
    Base.metadata.create_all(bind=engine)

    # Apply compatibility updates
    _ensure_report_columns()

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
    allow_methods=["*"],
    allow_headers=["*"],
)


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

if STATIC_DIR.exists():

    app.mount(
        "/static",
        StaticFiles(directory=str(STATIC_DIR)),
        name="static"
    )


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


# --------------------------------------------------
# Debug page
# --------------------------------------------------

@app.get("/debug", include_in_schema=False)
async def debug_page():

    idx = STATIC_DIR / "debug.html"

    if idx.exists():

        return FileResponse(str(idx))

    return {
        "detail": "debug.html not found",
        "hint": "Check portal-end/backend/static/debug.html"
    }

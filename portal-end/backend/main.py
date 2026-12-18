
import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from database import DATABASE_URL
from models import Message, NetworkEvent, Node, Report, User, VoiceMessage  # noqa: F401
from network_monitor import reconcile_gateway_ble_state_on_startup
from packets import esp_manager
from packets.packet_handler import expire_delivery_timeouts, mark_stale_nodes_offline

# Routers
from routes import (
    ai_router,
    debug_router,
    messages_router,
    network_router,
    nodes_router,
    reports_router,
    stats_router,
    users_router,
)

# --------------------------------------------------
# Configuration
# --------------------------------------------------

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

OFFLINE_SWEEP_INTERVAL = 5
MESSAGE_TIMEOUT_SWEEP_INTERVAL = float(os.getenv("MESSAGE_TIMEOUT_SWEEP_INTERVAL_S", "2"))

ENABLE_BLE = os.getenv("ENABLE_BLE", "0") == "1"
SEED_DEMO_DATA = os.getenv("SEED_DEMO_DATA", "0") == "1"

DEBUG = os.getenv("DEBUG", "1") != "0"

CORS_ORIGINS = [
    origin.strip()
    for origin in os.getenv(
        "CORS_ORIGINS",
        "http://localhost:5173"
    ).split(",")
    if origin.strip()
]


# --------------------------------------------------
# Database schema management (Alembic only)
# --------------------------------------------------

def _run_database_migrations() -> None:
    """Bring the configured database up to Alembic head before serving.

    Only Alembic owns schema changes, so a fresh database and an existing one
    follow the exact same migration history and no startup path silently
    creates or alters tables independently.
    """
    backend_dir = Path(__file__).resolve().parent
    config = Config(str(backend_dir / "alembic.ini"))
    config.set_main_option("script_location", str(backend_dir / "alembic"))
    config.set_main_option("sqlalchemy.url", DATABASE_URL)
    config.attributes["configure_logger"] = False
    command.upgrade(config, "head")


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


async def _message_timeout_sweep():

    while True:

        try:
            failed = await asyncio.to_thread(expire_delivery_timeouts)
            if failed:
                logger.info(
                    "Marked %s downlink message(s) failed after timeout",
                    failed,
                )
        except Exception:
            logger.exception("Message timeout sweep error")

        await asyncio.sleep(MESSAGE_TIMEOUT_SWEEP_INTERVAL)


# --------------------------------------------------
# FastAPI lifespan
# --------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):

    logger.info("Starting FastAPI backend...")

    # Apply Alembic migrations (also initializes a brand-new database).
    _run_database_migrations()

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

    # Expire downlink messages whose delivery timeout elapsed. Persisted state
    # means unfinished timeouts are picked up again after a backend restart.
    timeout_task = asyncio.create_task(
        _message_timeout_sweep()
    )

    tasks.append(timeout_task)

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

from .ai import router as ai_router
from .emergency import router as emergency_router
from .reports import router as reports_router
from .responders import router as responders_router
from .nodes import router as nodes_router
from .users import router as users_router
from .messages import router as messages_router
from .network import router as network_router
from .stats import router as stats_router
from .debug import router as debug_router

__all__ = [
    "ai_router",
    "emergency_router",
    "reports_router",
    "responders_router",
    "nodes_router",
    "users_router",
    "messages_router",
    "network_router",
    "stats_router",
    "debug_router",
]

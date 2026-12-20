"""Shared test configuration.

Tests run against isolated temporary SQLite databases and authenticate with a
dedicated test-only admin bearer token. Production has no default token; see
``portal-end/backend/.env.example`` for required configuration.
"""
from __future__ import annotations

import os

TEST_ADMIN_TOKEN = "test-admin-token-0123456789abcdef0123456789abcdef"
os.environ.setdefault("CLAMOR_ADMIN_TOKEN", TEST_ADMIN_TOKEN)
os.environ.setdefault("CLAMOR_RESPONDER_TOKEN", "test-responder-token-0123456789abcdef0123456789")
os.environ.setdefault(
    "CLAMOR_CIVILIAN_TOKENS",
    '{"test-civilian-42-token-0123456789abcdef0123456789": 42, '
    '"test-civilian-43-token-0123456789abcdef0123456789": 43}',
)

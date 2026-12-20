#!/usr/bin/env bash
set -e
# One-command teammate setup: migrate schema + seed data
# Usage: ./scripts/setup.sh   or   bash scripts/setup.sh
DIR="$(cd "$(dirname "$0")" && pwd)"
BACKEND="$(dirname "$DIR")"
cd "$BACKEND"
echo "== alembic upgrade head =="
alembic upgrade head
echo "== seed_db.py (merge) =="
python3 scripts/seed_db.py
echo "== done — configure CLAMOR_ADMIN_TOKEN and run: fastapi dev main.py --port 8000 =="

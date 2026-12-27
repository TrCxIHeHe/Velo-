#!/usr/bin/env bash
# Demo database + made-up data + dashboard. For Codespaces or any machine with Docker.
set -euo pipefail
cd "$(dirname "$0")/.."
docker start demo-db 2>/dev/null || docker run -d --name demo-db -e POSTGRES_PASSWORD=demo \
  -e POSTGRES_DB=velo_demo -p 127.0.0.1:5432:5432 postgres:16
until docker exec demo-db pg_isready -q -h 127.0.0.1 -U postgres; do sleep 2; done
export DATABASE_URL=postgresql+asyncpg://postgres:demo@127.0.0.1:5432/velo_demo
python scripts/pilot_demo.py > /tmp/pilot_demo.log 2>&1 || { tail -20 /tmp/pilot_demo.log; exit 1; }
echo "Dashboard on port 8050. Press Ctrl+C to stop."
exec python -m app.analytics.dashboard

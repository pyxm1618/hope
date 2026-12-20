from __future__ import annotations

from .router import create_hope_app

# Production & local ASGI entrypoint for HOPE V1 (PostgreSQL + WeChat H5):
#   uvicorn app.hope.server:app --host 127.0.0.1 --port 8000 --no-access-log --log-config app/hope/http-logging.json
app = create_hope_app()

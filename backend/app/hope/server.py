from __future__ import annotations

from .router import create_hope_app

# Production & local ASGI entrypoint for HOPE V1 (PostgreSQL + WeChat H5):
#   uvicorn app.hope.server:app --host 0.0.0.0 --port 8000
app = create_hope_app()

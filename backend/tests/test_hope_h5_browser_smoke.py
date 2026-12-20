"""Opt-in real Chromium test. Requires Node + Playwright and an isolated PostgreSQL DSN."""
from datetime import datetime
import os
from pathlib import Path
import shutil
import socket
import subprocess
from threading import Thread
from time import monotonic, sleep

import pytest
import uvicorn

from app.hope.clock import BJ_TZ, Clock
from app.hope.router import create_hope_app
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="set HOPE_BROWSER_SMOKE=1 to run Chromium")
def test_h5_browser_smoke():
    node = shutil.which("node")
    assert node, "Node is required for the Chromium smoke"
    with isolated_test_schema() as dsn, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(32)
        port = listener.getsockname()[1]
        origin = f"http://127.0.0.1:{port}"
        cfg = make_test_hope_settings(dsn, base_overrides={"public_base_url": origin})
        clock = Clock(datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ))
        app = create_hope_app(cfg, clock=clock)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        worker = Thread(target=server.run, kwargs={"sockets":[listener]}, daemon=True)
        worker.start()
        try:
            deadline = monotonic() + 10
            while not server.started and worker.is_alive() and monotonic() < deadline:
                sleep(0.02)
            assert server.started, "local smoke backend failed to start"
            script = Path(__file__).with_name("hope_h5_browser_smoke.cjs")
            run = subprocess.run([node, str(script)], env=os.environ | {"HOPE_BROWSER_ORIGIN":origin},
                                 capture_output=True, text=True, timeout=120, check=False)
            assert run.returncode == 0, run.stdout + run.stderr
        finally:
            server.should_exit = True
            worker.join(timeout=10)

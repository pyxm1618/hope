"""Test the release entry point with isolated runtime files and a disposable local database."""
import os
from pathlib import Path
import secrets
import subprocess
import sys
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

import psycopg
from psycopg import sql
import pytest

from app.hope.pg import PgDatabase
from app.hope.release import check_database
from test_hope_live_preflight import shape
from tests.pg_test_helper import DEFAULT_TEST_DB_URL, make_test_hope_settings

BACKEND = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("command,gate", [("check", None), ("database", "DB_CHECK"), ("migrate", "MIGRATE"),
                                          ("api", "API"), ("worker", "WORKER")])
def test_packaged_paths_offline_and_runtime_explicitly_off(shape, tmp_path, command, gate):
    import shutil
    import re
    env, materials = shape
    packaged = tmp_path / "app"
    shutil.copytree(BACKEND / "app", packaged / "app", ignore=shutil.ignore_patterns("__pycache__"))
    (materials / "sitecustomize.py").write_text("""
import sys, os
def guard(event, args):
    if event.startswith('socket.') or (event == 'import' and args[0].split('.')[0] in {'psycopg', 'uvicorn', 'wechatpayv3'}):
        os._exit(90)
sys.addaudithook(guard)
""")
    env["PYTHONPATH"] = str(materials)
    p = subprocess.run([sys.executable, "-B", "-m", "app.hope.release", command], cwd=packaged,
                       env=env, capture_output=True, text=True, timeout=10)
    assert not p.stderr and all(re.fullmatch(r"[A-Z0-9_]+: (OK|BLOCKED)", line) for line in p.stdout.splitlines())
    if gate:
        assert p.returncode == 2 and f"HOPE_LIVE_ALLOW_{gate}: BLOCKED" in p.stdout
    else:
        assert p.returncode == 0 and "LOCAL_STRUCTURE: OK" in p.stdout


def test_database_phase_uses_distinct_roles_and_refuses_pending_or_mismatched_schema():
    endpoint = urlsplit(DEFAULT_TEST_DB_URL)
    if endpoint.hostname not in {"127.0.0.1", "localhost"}:
        pytest.skip("release-role integration uses only dedicated loopback PostgreSQL")
    assert endpoint.path.endswith("_test")
    uniq = secrets.token_hex(5)
    db, owner, runtime, tasks = (f"release_{uniq}_test",f"release_{uniq}_migrate",f"release_{uniq}_api",f"release_{uniq}_worker")
    ident = sql.Identifier
    with psycopg.connect(DEFAULT_TEST_DB_URL, autocommit=True) as admin:
        assert admin.execute("SELECT current_database()").fetchone()[0].endswith("_test")
        for r in (owner, runtime, tasks):
            admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(ident(r)))
        admin.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(ident(db), ident(owner)))
        try:
            def target(role):
                return urlunsplit(endpoint._replace(path="/"+db, query=urlencode({"options":"-c role="+role}, quote_via=quote)))
            migrate_cfg = make_test_hope_settings(target(owner))
            runtime_cfg = make_test_hope_settings(target(runtime))
            worker_cfg = make_test_hope_settings(target(tasks))
            check_database(migrate_cfg, migration=True, expected_role=owner)
            for cfg, role in ((runtime_cfg, runtime), (worker_cfg, tasks)):
                with pytest.raises(RuntimeError, match="realm and migration"):
                    check_database(cfg, migration=False, expected_role=role)
            m = PgDatabase(migrate_cfg)
            m.close()
            with psycopg.connect(target(owner)) as command:
                for service in (runtime, tasks):
                    command.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(ident(service)))
                    command.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(ident(service)))
            check_database(migrate_cfg, migration=True, expected_role=owner, post_migration=True)
            for cfg, role in ((runtime_cfg, runtime), (worker_cfg, tasks)):
                check_database(cfg, migration=False, expected_role=role)
                with pytest.raises(RuntimeError, match="role"):
                    check_database(cfg, migration=True, expected_role=role)
            with pytest.raises(RuntimeError, match="role"):
                check_database(migrate_cfg, migration=False, expected_role=owner)
            with pytest.raises(RuntimeError, match="role"):
                check_database(runtime_cfg, migration=False, expected_role=tasks)
            with psycopg.connect(target(owner)) as command:
                command.execute("DELETE FROM schema_migrations WHERE version=(SELECT max(version) FROM schema_migrations)")
            with pytest.raises(RuntimeError, match="run matching migrator"):
                check_database(runtime_cfg, migration=False, expected_role=runtime)
            with psycopg.connect(target(owner)) as command:
                command.execute("DELETE FROM schema_migrations WHERE version=(SELECT min(version) FROM schema_migrations)")
            with pytest.raises(RuntimeError, match="unknown or discontinuous migration history"):
                check_database(runtime_cfg, migration=False, expected_role=runtime)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(ident(db)))
            for r in (owner, runtime, tasks):
                admin.execute(sql.SQL("DROP ROLE {}").format(ident(r)))

def test_live_factory_and_old_entrypoints_refuse_to_start_without_gates(shape):
    env, _ = shape
    program = """
import importlib
from app.hope import release, worker
from app.hope.config import load_hope_settings
def must_not_connect(*args, **kwargs):
    raise AssertionError("must not reach target connection")
release.check_database = must_not_connect
worker.PgDatabase = must_not_connect
for hot in (release.application, worker.main, lambda: importlib.import_module('app.hope.server')):
    try:
        hot()
    except RuntimeError:
        pass
    else:
        raise AssertionError("startup did not refuse")
"""
    p = subprocess.run([sys.executable, "-B", "-c", program], cwd=BACKEND, env=env,
                        capture_output=True, text=True, timeout=10)
    assert p.returncode == 0 and p.stdout == "" and p.stderr == ""

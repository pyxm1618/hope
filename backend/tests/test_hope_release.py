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
                                          ("api", "API"), ("worker", "WORKER"), ("alerts", "ALERTS")])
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


def test_database_phase_uses_distinct_roles_and_refuses_pending_or_mismatched_schema(tmp_path,monkeypatch):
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
            import shutil
            from app.hope.pg import MIGRATIONS_DIR
            prefix=tmp_path/'historical-migrations';prefix.mkdir()
            for migration in MIGRATIONS_DIR.glob('*.sql'):
                if migration.name[:4]<'0033': shutil.copyfile(migration,prefix/migration.name)
            historical=PgDatabase(migrate_cfg,role="migration",migrations_dir=prefix)
            historical.close()
            with psycopg.connect(target(owner)) as command:
                assert command.execute("SELECT to_regclass('hope_h5_sessions') IS NULL").fetchone()==(True,)
                for service in (runtime,tasks):
                    command.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(ident(service)))
                    command.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(ident(service)))
            for cfg,role in ((runtime_cfg,runtime),(worker_cfg,tasks)):
                with pytest.raises(RuntimeError,match="run matching migrator"):
                    check_database(cfg,migration=False,expected_role=role)
            m = PgDatabase(migrate_cfg,role="migration")
            assert m.api_pool.max_size==1 and m.worker_pool is None and m.notify_pool is None
            m.close()
            with psycopg.connect(target(owner)) as command:
                for service in (runtime, tasks):
                    command.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(ident(service)))
                    command.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(ident(service)))
            check_database(migrate_cfg, migration=True, expected_role=owner, post_migration=True)
            for cfg, role in ((runtime_cfg, runtime), (worker_cfg, tasks)):
                with pytest.raises(RuntimeError, match="runtime table privilege missing"):
                    check_database(cfg, migration=False, expected_role=role)
            with psycopg.connect(target(owner)) as command:
                command.execute(sql.SQL("""GRANT INSERT,UPDATE ON gift_claim_confirmation_windows,hope_h5_sessions,
                    hope_high_cost_windows TO {}""").format(ident(runtime)))
                command.execute(sql.SQL("GRANT DELETE ON hope_h5_sessions,hope_high_cost_windows TO {}").format(ident(tasks)))
                assert command.execute("SELECT to_regclass('hope_high_cost_windows_expiry') IS NOT NULL").fetchone()==(True,)
            # API's logout and user erasure both DELETE sessions; the
            # otherwise complete API grants must still fail without it.
            with pytest.raises(RuntimeError,match="runtime table privilege missing"):
                check_database(runtime_cfg,migration=False,expected_role=runtime)
            with psycopg.connect(target(owner)) as command:
                command.execute(sql.SQL("GRANT DELETE ON hope_h5_sessions TO {}").format(ident(runtime)))
            from datetime import datetime,timedelta,timezone
            from app.hope.worker import cleanup_expired_user_windows
            now=datetime.now(timezone.utc)
            old=now-timedelta(days=2)
            with psycopg.connect(target(owner)) as command:
                uid=command.execute("""INSERT INTO users(env_mode,appid,openid,created_at,updated_at)
                          VALUES('mock','fixture','cleanup-role-fixture',%s,%s) RETURNING id""",(now,now)).fetchone()[0]
                command.execute("INSERT INTO hope_h5_sessions(session_ref,user_id,expires_at) VALUES('older',%s,%s),('active',%s,%s)",(uid,old,uid,now+timedelta(days=1)))
                command.execute("""INSERT INTO hope_high_cost_windows(user_id,operation,starts_at,used)
                          VALUES(%s,'card-render',%s,1),(%s,'order-status',%s,1)""",(uid,old,uid,now))
                for table,col in (("hope_h5_sessions","expires_at"),("hope_high_cost_windows","starts_at")):
                    command.execute(sql.SQL("GRANT UPDATE ({}) ON {} TO {}").format(ident(col),ident(table),ident(tasks)))
            for table,col in (("hope_h5_sessions","expires_at"),("hope_high_cost_windows","starts_at")):
                with psycopg.connect(target(owner)) as command:
                    command.execute(sql.SQL("REVOKE UPDATE ({}) ON {} FROM {}").format(ident(col),ident(table),ident(tasks)))
                with pytest.raises(RuntimeError,match="runtime cleanup column privilege missing"):
                    check_database(worker_cfg,migration=False,expected_role=tasks)
                with pytest.raises(psycopg.errors.InsufficientPrivilege), psycopg.connect(target(tasks)) as worker_conn:
                    cleanup_expired_user_windows(worker_conn,now=now,session_cutoff=now)
                with psycopg.connect(target(owner)) as command:
                    command.execute(sql.SQL("GRANT UPDATE ({}) ON {} TO {}").format(ident(col),ident(table),ident(tasks)))
            with psycopg.connect(target(tasks)) as lock, psycopg.connect(target(tasks)) as cleaner:
                lock.execute("SELECT session_ref FROM hope_h5_sessions WHERE session_ref='older' FOR UPDATE")
                assert cleanup_expired_user_windows(cleaner,now=now,session_cutoff=now)==(0,1)
                lock.commit()
                assert cleanup_expired_user_windows(cleaner,now=now,session_cutoff=now)==(1,0)
                assert cleaner.execute('SELECT session_ref FROM hope_h5_sessions').fetchall()==[('active',)]
                assert cleaner.execute('SELECT operation FROM hope_high_cost_windows').fetchall()==[('order-status',)]
            with pytest.raises(psycopg.errors.InsufficientPrivilege), psycopg.connect(target(tasks)) as bounded:
                bounded.execute('UPDATE hope_high_cost_windows SET used=2')
            for cfg, role in ((runtime_cfg, runtime), (worker_cfg, tasks)):
                check_database(cfg, migration=False, expected_role=role)
                worker=(role==tasks)
                role_pg=PgDatabase(cfg,run_migrations=False,role="worker" if worker else "api")
                try:
                    assert (role_pg.api_pool is None)==worker
                    assert (role_pg.notify_pool is None)==worker
                    assert (role_pg.worker_pool is not None)==worker
                    with role_pg.transaction("worker" if worker else "api") as read:
                        assert read.execute("SELECT current_user AS runtime").fetchone()["runtime"]==role
                finally:
                    role_pg.close()
                with pytest.raises(RuntimeError, match="role"):
                    check_database(cfg, migration=True, expected_role=role)
            from app.hope import alerts_worker,config,release
            called=[]
            monkeypatch.setattr(release,'emit_checks',lambda:True)
            monkeypatch.setattr(config,'load_hope_settings',lambda:worker_cfg)
            monkeypatch.setattr(alerts_worker,'main',lambda cfg:called.append(cfg))
            monkeypatch.setenv('HOPE_LIVE_DB_ROLE_PREFIX',tasks.removesuffix('_worker'))
            monkeypatch.delenv('HOPE_LIVE_ALLOW_ALERTS',raising=False)
            assert release.run('alerts')==2 and called==[]
            monkeypatch.setenv('HOPE_LIVE_ALLOW_ALERTS','1')
            with psycopg.connect(target(owner)) as command:
                command.execute(sql.SQL("REVOKE DELETE ON hope_high_cost_windows FROM {}").format(ident(tasks)))
            assert release.run('alerts')==2 and called==[]
            with psycopg.connect(target(owner)) as command:
                command.execute(sql.SQL("GRANT DELETE ON hope_high_cost_windows TO {}").format(ident(tasks)))
            assert release.run('alerts')==0 and called==[worker_cfg]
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
from app.hope import release, worker, alerts_worker
from app.hope.config import load_hope_settings
def must_not_connect(*args, **kwargs):
    raise AssertionError("must not reach target connection")
release.check_database = must_not_connect
worker.PgDatabase = must_not_connect
alerts_worker.PgDatabase = must_not_connect
for hot in (release.application, worker.main, alerts_worker.main, lambda: importlib.import_module('app.hope.server')):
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

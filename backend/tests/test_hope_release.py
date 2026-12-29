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
    fixture_password = secrets.token_urlsafe(24)
    with psycopg.connect(DEFAULT_TEST_DB_URL, autocommit=True) as admin:
        assert admin.execute("SELECT current_database()").fetchone()[0].endswith("_test")
        for r in (owner, runtime, tasks):
            admin.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEROLE NOCREATEDB").format(
                ident(r), sql.Literal(fixture_password)))
        admin.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(ident(db), ident(owner)))
        try:
            def target(role):
                hostport = endpoint.netloc.rsplit("@", 1)[-1]
                return urlunsplit(endpoint._replace(netloc=f"{role}:{quote(fixture_password, safe='')}@{hostport}",
                                                   path="/"+db))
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
                    command.execute(sql.SQL("GRANT SELECT ON identity_realm,schema_migrations TO {}").format(ident(service)))
            for cfg,role in ((runtime_cfg,runtime),(worker_cfg,tasks)):
                with pytest.raises(RuntimeError,match="run matching migrator"):
                    check_database(cfg,migration=False,expected_role=role)
            m = PgDatabase(migrate_cfg,role="migration")
            assert m.api_pool.max_size==1 and m.worker_pool is None and m.notify_pool is None
            m.close()
            with psycopg.connect(target(owner)) as command:
                command.execute(sql.SQL("""GRANT SELECT ON hope_h5_sessions,hope_high_cost_windows TO {}""").format(ident(runtime)))
                command.execute(sql.SQL("""GRANT SELECT ON oauth_nonces,hope_h5_sessions,
                    hope_high_cost_windows,hope_admin_sessions,hope_admin_login_limits,experiences,background_jobs TO {}""").format(ident(tasks)))
                command.execute(sql.SQL("""GRANT SELECT (write_deadline_at), UPDATE (write_deadline_at)
                    ON seats TO {}""").format(ident(runtime)))
                command.execute(sql.SQL("""GRANT SELECT (claim_write_days), INSERT (claim_write_days)
                    ON experiences TO {}""").format(ident(runtime)))
                command.execute(sql.SQL("GRANT SELECT (id, product_version) ON orders TO {}").format(ident(tasks)))
                command.execute(sql.SQL("""GRANT SELECT (id, experience_id, write_deadline_at),
                    UPDATE (updated_at) ON seats TO {}""").format(ident(tasks)))
            check_database(migrate_cfg, migration=True, expected_role=owner, post_migration=True)
            for cfg, role in ((runtime_cfg, runtime), (worker_cfg, tasks)):
                with pytest.raises(RuntimeError, match="runtime table privilege missing"):
                    check_database(cfg, migration=False, expected_role=role)
            with psycopg.connect(target(owner)) as command:
                command.execute(sql.SQL("""GRANT INSERT,UPDATE ON hope_h5_sessions,
                    hope_high_cost_windows TO {}""").format(ident(runtime)))
                command.execute(sql.SQL("GRANT DELETE ON oauth_nonces,hope_h5_sessions,hope_high_cost_windows,hope_admin_sessions,hope_admin_login_limits TO {}").format(ident(tasks)))
                command.execute(sql.SQL("""GRANT UPDATE (status,attempts,lease_owner,lease_until,lease_version,
                    needs_escalation,last_error,updated_at) ON background_jobs TO {}""").format(ident(tasks)))
                assert command.execute("SELECT to_regclass('hope_high_cost_windows_expiry') IS NOT NULL").fetchone()==(True,)
            # The API needs DELETE on sessions for logout.
            with pytest.raises(RuntimeError,match="runtime table privilege missing"):
                check_database(runtime_cfg,migration=False,expected_role=runtime)
            with psycopg.connect(target(owner)) as command:
                command.execute(sql.SQL("GRANT DELETE ON hope_h5_sessions TO {}").format(ident(runtime)))
            from datetime import datetime,timedelta,timezone
            from app.hope.worker_cleanup import cleanup_expired_rows
            from app.hope import alerts_worker, config, release, worker
            monkeypatch.setattr(release,'emit_checks',lambda:True)
            monkeypatch.setattr(config,'load_hope_settings',lambda:worker_cfg)
            monkeypatch.setenv('HOPE_LIVE_DB_ROLE_PREFIX',tasks.removesuffix('_worker'))
            monkeypatch.setenv('HOPE_LIVE_ALLOW_WORKER','1')
            checks = []
            real_loop = worker.run_background_lanes

            def observe_first_loop(*args, **kwargs):
                stop = kwargs["stop"]
                real_cycle = worker.run_worker_cycle

                def observe_cycle(*a, **kw):
                    cycle = real_cycle(*a, **kw)
                    checks.append(cycle)
                    stop.set()
                    return cycle

                with monkeypatch.context() as patch:
                    patch.setattr(worker, "run_worker_cycle", observe_cycle)
                    real_loop(*args, **kwargs)

            class NoNetworkSMS:
                def __init__(self, *_args): pass
                def dispatch_due_reminders(self, **_args): return []

            monkeypatch.setattr(worker, "run_background_lanes", observe_first_loop)
            monkeypatch.setattr(worker, "SmsReminderService", NoNetworkSMS)
            monkeypatch.setattr(worker.signal, "signal", lambda *_args: None)

            now=datetime.now(timezone.utc)
            old=now-timedelta(days=2)
            with psycopg.connect(target(owner)) as command:
                uid=command.execute("""INSERT INTO users(env_mode,appid,openid,created_at,updated_at)
                          VALUES('mock','fixture','cleanup-role-fixture',%s,%s) RETURNING id""",(now,now)).fetchone()[0]
                command.execute("INSERT INTO hope_h5_sessions(session_ref,user_id,expires_at) VALUES('older',%s,%s),('active',%s,%s)",(uid,old,uid,now+timedelta(days=1)))
                command.execute("""INSERT INTO hope_high_cost_windows(user_id,operation,starts_at,used)
                          VALUES(%s,'card-render',%s,1),(%s,'order-status',%s,1)""",(uid,old,uid,now))
                command.execute("""INSERT INTO oauth_nonces(nonce,entry,consumed_at,expires_at)
                    VALUES('old-nonce','home',%s,%s),('fresh-nonce','home',%s,%s)""",
                    (old,old,now,now+timedelta(days=1)))
                command.execute("""INSERT INTO background_jobs(job_type,dedupe_key,payload_json,run_after,created_at,updated_at)
                    VALUES ('EXPERIENCE_DEADLINE_CLEANUP','test-worker-first-claim','{"experience_id":99999}',%s,%s,%s)""",
                    (old,old,old))
                for table,col in (("oauth_nonces","expires_at"),("hope_h5_sessions","expires_at"),("hope_high_cost_windows","starts_at"),("hope_admin_sessions","expires_at"),("hope_admin_login_limits","window_started_at")):
                    command.execute(sql.SQL("GRANT UPDATE ({}) ON {} TO {}").format(ident(col),ident(table),ident(tasks)))
            for table,col in (("oauth_nonces","expires_at"),("hope_h5_sessions","expires_at"),("hope_high_cost_windows","starts_at"),("hope_admin_sessions","expires_at"),("hope_admin_login_limits","window_started_at")):
                with psycopg.connect(target(owner)) as command:
                    command.execute(sql.SQL("REVOKE UPDATE ({}) ON {} FROM {}").format(ident(col),ident(table),ident(tasks)))
                with pytest.raises(RuntimeError,match="runtime cleanup column privilege missing"):
                    check_database(worker_cfg,migration=False,expected_role=tasks)
                with pytest.raises(psycopg.errors.InsufficientPrivilege), psycopg.connect(target(tasks)) as worker_conn:
                    cleanup_expired_rows(worker_conn,now=now,session_cutoff=now)
                assert release.run("worker")==2 and checks==[]
                with psycopg.connect(target(owner)) as command:
                    command.execute(sql.SQL("GRANT UPDATE ({}) ON {} TO {}").format(ident(col),ident(table),ident(tasks)))
            with psycopg.connect(target(owner)) as command:
                command.execute(sql.SQL("REVOKE DELETE ON oauth_nonces FROM {}").format(ident(tasks)))
            assert release.run("worker")==2 and checks==[]
            with psycopg.connect(target(owner)) as command:
                command.execute(sql.SQL("GRANT DELETE ON oauth_nonces TO {}").format(ident(tasks)))
            with psycopg.connect(target(tasks)) as lock:
                lock.execute("SELECT session_ref FROM hope_h5_sessions WHERE session_ref='older' FOR UPDATE")
                assert release.run("worker")==0 and len(checks)==1
                with psycopg.connect(target(tasks)) as cleaner:
                    assert cleaner.execute("SELECT nonce FROM oauth_nonces").fetchall()==[('fresh-nonce',)]
                    assert cleaner.execute("SELECT operation FROM hope_high_cost_windows").fetchall()==[('order-status',)]
                    assert cleaner.execute("SELECT session_ref FROM hope_h5_sessions ORDER BY session_ref").fetchall()==[('active',),('older',)]
                    assert cleaner.execute("SELECT status,attempts FROM background_jobs WHERE dedupe_key='test-worker-first-claim'").fetchone()==('SUCCEEDED',1)
                lock.commit()
                with psycopg.connect(target(tasks)) as cleaner:
                    assert cleanup_expired_rows(cleaner,now=now,session_cutoff=now)==(0,1,0,0,0)
                    assert cleaner.execute("SELECT session_ref FROM hope_h5_sessions").fetchall()==[('active',)]
            for statement in ("UPDATE hope_high_cost_windows SET used=2", "UPDATE oauth_nonces SET entry='other'"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege), psycopg.connect(target(tasks)) as bounded:
                    bounded.execute(statement)
            switched = urlunsplit(endpoint._replace(path="/"+db, query=urlencode({"options":"-c role="+tasks}, quote_via=quote)))
            with pytest.raises(RuntimeError, match="role"):
                check_database(make_test_hope_settings(switched), migration=False, expected_role=tasks)
            for cfg, role in ((runtime_cfg, runtime), (worker_cfg, tasks)):
                check_database(cfg, migration=False, expected_role=role)
                worker=(role==tasks)
                role_pg=PgDatabase(cfg,run_migrations=False,role="worker" if worker else "api")
                try:
                    assert (role_pg.api_pool is None)==worker
                    assert (role_pg.notify_pool is None)==worker
                    assert (role_pg.worker_pool is not None)==worker
                    with role_pg.transaction("worker" if worker else "api") as read:
                        assert read.execute("SELECT current_user AS runtime,session_user AS login").fetchone()=={"runtime":role,"login":role}
                finally:
                    role_pg.close()
                with pytest.raises(RuntimeError, match="role"):
                    check_database(cfg, migration=True, expected_role=role)
            for cfg, role, privilege, column in (
                (runtime_cfg, runtime, "UPDATE", "write_deadline_at"),
                (worker_cfg, tasks, "SELECT", "write_deadline_at"),
            ):
                with psycopg.connect(target(owner)) as command:
                    command.execute(sql.SQL("REVOKE {} ({}) ON seats FROM {}").format(
                        sql.SQL(privilege), ident(column), ident(role)))
                with pytest.raises(RuntimeError, match="runtime deadline privilege missing"):
                    check_database(cfg, migration=False, expected_role=role)
                with psycopg.connect(target(owner)) as command:
                    command.execute(sql.SQL("GRANT {} ({}) ON seats TO {}").format(
                        sql.SQL(privilege), ident(column), ident(role)))
                check_database(cfg, migration=False, expected_role=role)
            # Explicit activation checks the role actually used, not just configuration or a heartbeat.
            from dataclasses import replace
            from app.hope import wechat_reminder
            with monkeypatch.context() as opt:
                opt.setattr(wechat_reminder, "approved_profile", lambda cfg: {"mode":cfg.wx_unlock_profile})
                for cfg,role in ((runtime_cfg,runtime),(worker_cfg,tasks)):
                    with pytest.raises(RuntimeError,match="WeChat unlock"):
                        check_database(replace(cfg,wx_unlock_profile="ordinary"),migration=False,expected_role=role)
                with psycopg.connect(target(owner)) as grant:
                    for role in (runtime,tasks):
                        for table in ("wechat_unlock_reminders","wechat_reminder_workers","users","experiences",
                                      "orders","seats","sealed_wishes","sealed_notes"):
                            grant.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(ident(table),ident(role)))
                        grant.execute(sql.SQL("GRANT UPDATE ON wechat_unlock_reminders TO {}").format(ident(role)))
                    grant.execute(sql.SQL("GRANT INSERT ON wechat_unlock_reminders TO {}").format(ident(runtime)))
                    grant.execute(sql.SQL("GRANT INSERT,UPDATE ON wechat_reminder_workers TO {}").format(ident(tasks)))
                for cfg,role in ((runtime_cfg,runtime),(worker_cfg,tasks)):
                    check_database(replace(cfg,wx_unlock_profile="ordinary"),migration=False,expected_role=role)
                with pytest.raises(RuntimeError,match="WeChat unlock"):
                    check_database(replace(runtime_cfg,wx_unlock_profile="one_time"),migration=False,expected_role=runtime)
                with psycopg.connect(target(owner)) as grant:
                    grant.execute(sql.SQL("GRANT SELECT,INSERT,UPDATE ON wechat_once_requests TO {}").format(ident(runtime)))
                check_database(replace(runtime_cfg,wx_unlock_profile="one_time"),migration=False,expected_role=runtime)
                check_database(replace(worker_cfg,wx_unlock_profile="one_time"),migration=False,expected_role=tasks)
                for table,role,cfg in (("wechat_unlock_reminders", runtime,runtime_cfg),("wechat_reminder_workers",tasks,worker_cfg)):
                    with psycopg.connect(target(owner)) as grant:
                        grant.execute(sql.SQL("REVOKE SELECT ON {} FROM {}").format(ident(table),ident(role)))
                    with pytest.raises(RuntimeError,match="WeChat unlock"):
                        check_database(replace(cfg,wx_unlock_profile="ordinary"),migration=False,expected_role=role)
                # Turning off the optional provider must leave existing services functional.
                check_database(runtime_cfg,migration=False,expected_role=runtime)
                check_database(worker_cfg,migration=False,expected_role=tasks)
                with psycopg.connect(target(owner)) as grant:
                    grant.execute(sql.SQL("REVOKE SELECT ON users,orders,seats,sealed_wishes,sealed_notes FROM {}").format(ident(tasks)))
            # One real optional process cycle using the established Worker login,
            # with only the alert scanner's grants. Do not stub the scanner,
            # entrypoint or database; replace only the loop clock and 10s wait.
            from threading import Event
            from app.hope.alerts_permissions import ALERT_SCAN_COLUMNS, ALERT_SEQUENCE
            from app.hope.clock import Clock
            scanner_clock=Clock(now)
            cycles=[]
            errors=[]
            real_scan=alerts_worker.run_operational_alert_scan
            def assert_scan_completes(*args,**kwargs):
                try:
                    return real_scan(*args,**kwargs)
                except Exception as error:
                    errors.append(error)
                    raise
            monkeypatch.setattr(alerts_worker,"run_operational_alert_scan",assert_scan_completes)
            class OneCycle(Event):
                def wait(self, timeout=None):
                    assert timeout==10
                    cycles.append(scanner_clock.now_utc())
                    self.set()
                    return True

            monkeypatch.setattr(alerts_worker,"Clock",lambda:scanner_clock)
            monkeypatch.setattr(alerts_worker,"Event",OneCycle)
            monkeypatch.setenv("HOPE_LIVE_ALLOW_ALERTS","1")
            monkeypatch.setenv("HOPE_LIVE_ALLOW_DB_CHECK","1")
            monkeypatch.setenv("HOPE_LIVE_DB_CHECK_ROLE","alerts")
            # The old cleanup-only gate passed here; the scan couldn't write.
            assert release.run("alerts")==2 and cycles==[]
            with psycopg.connect(target(owner)) as command:
                command.execute(sql.SQL("""REVOKE ALL PRIVILEGES ON oauth_nonces,hope_h5_sessions,
                    hope_high_cost_windows,hope_admin_sessions,hope_admin_login_limits,experiences,background_jobs FROM {}""").format(ident(tasks)))
                # Explicitly remove the worker's previously granted columns.
                for table,col in (("oauth_nonces","expires_at"),("hope_h5_sessions","expires_at"),("hope_high_cost_windows","starts_at"),("hope_admin_sessions","expires_at"),("hope_admin_login_limits","window_started_at")):
                    command.execute(sql.SQL("REVOKE UPDATE ({}) ON {} FROM {}").format(ident(col),ident(table),ident(tasks)))
                for table,grants in ALERT_SCAN_COLUMNS.items():
                    for verb,columns in grants.items():
                        command.execute(sql.SQL("GRANT {} ({}) ON TABLE {} TO {}").format(
                            sql.SQL(verb),sql.SQL(",").join(map(ident,columns)),ident(table),ident(tasks)))
                command.execute(sql.SQL("GRANT USAGE ON SEQUENCE {} TO {}").format(ident(ALERT_SEQUENCE),ident(tasks)))
                command.execute("""INSERT INTO orders
                    (out_trade_no,buyer_openid,buyer_user_id,checkout_intent,entry_source,after_sales_terms_version,
                     after_sales_agreed_at,seat_count,amount_fen,payment_appid,payment_mchid,unlock_date,quote_valid_until,
                     order_expires_at,created_at,updated_at,pay_status)
                    VALUES('scan-proof','cleanup-role-fixture',%s,'alerts-intent','ORGANIC','fixture',%s,2,1000,%s,%s,
                           '2028-12-24',%s,%s,%s,%s,'ANOMALY_REVIEW')""",
                    (uid,now,worker_cfg.wx_appid,worker_cfg.wxpay_mchid,now,now,now,now))
            with pytest.raises(RuntimeError,match="runtime table privilege missing"):
                check_database(worker_cfg,migration=False,expected_role=tasks)
            for table,col,verb in (("orders","payment_appid","SELECT"),("hope_watch_scans","last_scan_at","UPDATE"),
                                    ("hope_financial_watch","local_state","INSERT")):
                with psycopg.connect(target(owner)) as command:
                    cmd=sql.SQL("{} {} ({}) ON {} {} {}")
                    values=(sql.SQL(verb),ident(col),ident(table),ident(tasks))
                    command.execute(cmd.format(sql.SQL("REVOKE"),*values[:3],sql.SQL("FROM"),values[-1]))
                assert release.run("database")==release.run("alerts")==2 and cycles==[]
                with psycopg.connect(target(owner)) as command:
                    command.execute(cmd.format(sql.SQL("GRANT"),*values[:3],sql.SQL("TO"),values[-1]))
            with psycopg.connect(target(owner)) as command:
                command.execute(sql.SQL("REVOKE USAGE ON SEQUENCE {} FROM {}").format(ident(ALERT_SEQUENCE),ident(tasks)))
            assert release.run("alerts")==2 and cycles==[]
            with psycopg.connect(target(owner)) as command:
                command.execute(sql.SQL("GRANT USAGE ON SEQUENCE {} TO {}").format(ident(ALERT_SEQUENCE),ident(tasks)))
            assert release.run("database")==0
            monkeypatch.delenv("HOPE_LIVE_ALLOW_ALERTS")
            assert release.run("alerts")==2 and cycles==[]
            monkeypatch.setenv("HOPE_LIVE_ALLOW_ALERTS","1")
            assert release.run("alerts")==0 and len(cycles)==1
            assert errors==[]
            with psycopg.connect(target(owner)) as command:
                assert command.execute("SELECT order_ref,signal,present,occurrences FROM hope_financial_watch").fetchall()==[
                    ("scan-proof","PAYMENT_REVIEW",True,1)]
                assert command.execute("SELECT last_scan_at FROM hope_watch_scans").fetchone()==(now,)
            scanner_clock.set(now+timedelta(seconds=11))
            assert release.run("alerts")==0 and len(cycles)==2
            with psycopg.connect(target(owner)) as command:
                assert command.execute("SELECT occurrences FROM hope_financial_watch").fetchone()==(2,)
                command.execute("UPDATE orders SET pay_status='CLOSED' WHERE out_trade_no='scan-proof'")
            scanner_clock.set(now+timedelta(seconds=22))
            assert release.run("alerts")==0 and len(cycles)==3
            with psycopg.connect(target(owner)) as command:
                assert command.execute("SELECT present,resolved_at FROM hope_financial_watch").fetchone()==(
                    False,scanner_clock.now_utc())
            for statement in ("SELECT * FROM hope_bill_imports","SELECT * FROM hope_h5_sessions",
                              "UPDATE hope_financial_watch SET assigned_to='unexpected'","UPDATE orders SET pay_status='PAID'"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege),psycopg.connect(target(tasks)) as bounded:
                    bounded.execute(statement)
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

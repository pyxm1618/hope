#!/usr/bin/env python3
"""Local-only synthetic HOPE rehearsal. No arguments for existing databases or providers."""
from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime
import json
from math import ceil
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.parse import quote

# Never import credentials or settings from a checkout .env in this isolated tool.
os.environ["HOPE_SKIP_DOTENV"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import psycopg
from psycopg import sql
from fastapi.testclient import TestClient

from uuid import uuid4
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.hope.config import AFTER_SALES_TERMS_VERSION
from app.hope.ai_guide import MockAIGuideProvider
from app.hope.clock import BJ_TZ, Clock
from app.hope.router import create_hope_app
from app.hope.sms import MockSmsProvider
from tests.pg_test_helper import historical_order, make_test_hope_settings

START = datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ)
OPEN = datetime(2027, 12, 24, 0, 5, tzinfo=BJ_TZ)
OWNER = "wx_synthetic_owner"
FRIEND = "wx_synthetic_companion"
STRANGER = "wx_synthetic_no_access"
OWNER_TEXT = "仅合成数据：明年冬夜和妈妈去看海"
FRIEND_TEXT = "仅合成数据：完成第一次公开独奏"
PHONE = "13800000000"


def require(ok: bool, label: str) -> None:
    if not ok:
        raise RuntimeError(label)


class LocalPostgres:
    def __init__(self, directory: Path):
        self.folder = directory
        run = secrets.token_hex(5)
        self.role = f"hope_drill_{run}"
        self.source = f"hope_source_{run}_test"
        self.restore = f"hope_restore_{run}_test"
        self.password = secrets.token_urlsafe(24)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("PG")}

    def command(self, *args, credentials=False) -> None:
        env = {**self.env, "PGPASSWORD": self.password} if credentials else self.env
        subprocess.run(args, check=True, env=env, stdout=subprocess.DEVNULL, timeout=180)

    def dsn(self, database: str) -> str:
        if database not in {self.source, self.restore} or not database.endswith("_test"):
            raise ValueError("Only generated local *_test databases are accepted")
        return self._internal_dsn(database)

    def _internal_dsn(self, database: str) -> str:
        return f"postgresql://{self.role}:{quote(self.password, safe='')}@127.0.0.1:{self.port}/{database}?sslmode=disable&connect_timeout=1"

    def validate_connection(self, conn, database) -> None:
        found = conn.execute("SELECT current_database(), host(inet_server_addr()), inet_server_port(), current_user").fetchone()
        require(found == (database, "127.0.0.1", self.port, self.role), "Refused unexpected database identity or address")

    @contextmanager
    def launch(self):
        password_file = self.folder / "synthetic-init-password"
        fd = os.open(password_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(self.password + "\n")
        try:
            self.command("initdb", "-D", self.folder / "pgdata", "--username", self.role,
                         "--auth-local=reject", "--auth-host=scram-sha-256", "--no-locale",
                         "--encoding=UTF8", f"--pwfile={password_file}")
        finally:
            password_file.unlink()
        with (self.folder / "postgres.log").open("w") as log:
            server = subprocess.Popen(
                ["postgres", "-D", self.folder / "pgdata", "-h", "127.0.0.1", "-p", str(self.port), "-k", ""],
                stdout=log, stderr=subprocess.STDOUT, env=self.env,
            )
            try:
                deadline = monotonic() + 15
                while True:
                    require(server.poll() is None, "Local PostgreSQL did not start (port may have been taken)")
                    try:
                        with psycopg.connect(self._internal_dsn("postgres"), autocommit=True) as conn:
                            self.validate_connection(conn, "postgres")
                            for database in (self.source, self.restore):
                                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
                        break
                    except psycopg.OperationalError:
                        if monotonic() >= deadline:
                            raise RuntimeError("Generated local PostgreSQL did not become reachable") from None
                        sleep(0.1)
                for database in (self.source, self.restore):
                    with psycopg.connect(self.dsn(database)) as conn:
                        self.validate_connection(conn, database)
                yield
            finally:
                if server.poll() is None:
                    server.terminate()
                    try:
                        server.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait(timeout=10)

    def dump_restore(self) -> tuple[float, float]:
        archive = self.folder / "synthetic.dump"
        cli = ("-h", "127.0.0.1", "-p", str(self.port), "-U", self.role, "--no-password")
        start = monotonic()
        self.command("pg_dump", *cli, "-d", self.source, "--format=custom", "--no-owner", "--no-privileges",
                     "--file", archive, credentials=True)
        dumped = monotonic()
        self.command("pg_restore", *cli, "-d", self.restore, "--single-transaction", "--exit-on-error",
                     "--no-owner", "--no-privileges", archive, credentials=True)
        return dumped - start, monotonic() - dumped


def app_for(dsn, key, clock, *, migrations, fixture_budget):
    sms = MockSmsProvider()
    cfg = make_test_hope_settings(
        dsn, encryption_keys_raw=f"rehearsal={key}", sms_provider="mock",
        deepseek_api_key="", ai_day_attempt_budget=fixture_budget, api_pool_max=16, api_pool_min=2,
    )
    app = create_hope_app(cfg, clock=clock, sms_provider=sms, ai_provider=MockAIGuideProvider(), run_migrations=migrations)
    return app, cfg, sms


def body(response):
    if response.status_code != 200:
        # No credentials, private bodies, invitation URLs or payloads in report/errors.
        raise RuntimeError(f"Synthetic API returned HTTP {response.status_code}")
    return response.json()


def context(app, cfg, openid, path="/h5"):
    client = TestClient(app, base_url=cfg.public_base_url)
    response = client.get(path, params={"mock_openid": openid})
    require(response.status_code == 200, "Synthetic identity entry failed")
    session = body(client.get("/api/hope/session"))
    return client, {"X-Hope-CSRF": session["csrf"]}


def order(client, headers, intent, seats=2):
    return body(client.post("/api/hope/orders", headers=headers, json={
        "quote_day": "2026-12-24", "seat_count": seats, "unlock_date": "2027-12-24",
        "checkout_intent": intent, "terms_version":AFTER_SALES_TERMS_VERSION, "return_entry_saved": True, "agreed_after_sales": True,
    }))


def mock_confirmation(client, headers, out_trade_no):
    start = monotonic()
    result = body(client.post(f"/api/hope/mock/pay-success/{out_trade_no}", headers=headers, json={}))
    require(result["pay_status"] == "PAID", "Mock confirmation did not reach paid state")
    return result["experience_id"], monotonic() - start


def load(app, cfg, orders, clients):
    # Every synthetic order receives two confirmations. Cookie jars are never shared between worker threads.
    work = []
    for index in range(orders):
        openid = f"wx_synthetic_load_{index}"
        with_client, h = context(app, cfg, openid)
        try:
            row = order(with_client, h, f"ci_load_{index}")
            work.extend((openid, row["out_trade_no"]) for _ in range(2))
        finally:
            with_client.close()

    def confirm(args):
        openid, out_trade_no = args
        client, h = context(app, cfg, openid)
        try:
            return mock_confirmation(client, h, out_trade_no)
        finally:
            client.close()

    started = monotonic()
    with ThreadPoolExecutor(max_workers=clients) as pool:
        result = list(pool.map(confirm, work))
    elapsed = monotonic() - started
    ids = [exp_id for exp_id, _ in result]
    require(len(set(ids)) == orders and all(ids[i] == ids[i + 1] for i in range(0, len(ids), 2)),
            "Duplicate mock confirmations did not converge on exactly one experience per order")
    with app.state.hope_pg.transaction() as conn:
        totals = conn.execute(
            """SELECT count(DISTINCT o.id) AS orders, count(DISTINCT e.id) AS experiences, count(s.id) AS seats,
                      count(s.id) FILTER (WHERE s.role='BUYER') AS buyer,
                      count(DISTINCT o.id) FILTER (WHERE o.pay_status<>'PAID') AS unpaid
               FROM orders o LEFT JOIN experiences e ON e.order_id=o.id LEFT JOIN seats s ON s.experience_id=e.id"""
        ).fetchone()
        require(totals == dict(orders=orders, experiences=orders, seats=2 * orders, buyer=orders, unpaid=0),
                "Duplicate or missing paid orders / experiences / seats")
    latencies = sorted(d for _, d in result)
    return {"orders": orders, "duplicate_confirmations": orders, "clients": clients,
            "wall_seconds": round(elapsed, 3), "mock_confirmation_p95_ms": round(latencies[ceil(len(latencies) * .95) - 1] * 1000, 1)}


def seal(client, headers, seat, text):
    draft = f"/api/hope/seats/{seat}/draft"
    version = body(client.get(draft))["draft_version"]
    version = body(client.put(draft, headers=headers, json={"wish_text": text, "expected_draft_version": version}))["draft_version"]
    return body(client.post(f"/api/hope/seats/{seat}/seal", headers=headers, json={
        "confirmed_explicitly": True, "expected_draft_version": version,
    }))


def build_seed(app, cfg, sms):
    with closing(TestClient(app, base_url=cfg.public_base_url)) as admin:
        csrf = body(admin.post("/api/hope/admin/login", headers={"Origin": cfg.public_base_url},
                               json={"password": cfg.admin_password}))["csrf_token"]
        ah = {"Origin": cfg.public_base_url, "X-CSRF-Token": csrf}
        batch = body(admin.post("/api/hope/admin/promo-batches", headers=ah,
                                json={"batch_name": "SYNTHETIC", "prefix": "DR", "count": 1}))["items"][0]
        vendor, vh = context(app, cfg, "wx_synthetic_vendor",
                             f"/h5/vendor/activate/{batch['activation_token']}")
        try:
            body(vendor.post("/api/hope/vendor/activate", headers=vh, json={
                "activation_token": batch["activation_token"], "display_name": "合成摊位", "real_name": "合成姓名",
            }))
        finally:
            vendor.close()
        body(admin.post(f"/api/hope/admin/promo-codes/{batch['code']}/attest", headers=ah,
                        json={"evidence_ref": "SYNTHETIC-ONLY"}))

        buyer, bh = context(app, cfg, OWNER, f"/q/{batch['code']}")
        friend = None
        try:
            direct = order(buyer, bh, "ci_synthetic_main", seats=3)
            historical_order(app.state.hope_pg, direct)
            exp, _ = mock_confirmation(buyer, bh, direct["out_trade_no"])
            mine = body(buyer.get("/api/hope/wishes/mine"))["items"][0]["my_seat_id"]
            sent = body(buyer.get(f"/api/hope/experiences/{exp}/sent"))["seats"]
            invitations = [body(buyer.post(f"/api/hope/seats/{seat['seat_id']}/invite", headers=bh, json={
                "recipient_label": "合成收件人", "sender_display_name": "合成发送人",
            }))["token"] for seat in sent]
            owner_wish = seal(buyer, bh, mine, OWNER_TEXT)
            friend, fh = context(app, cfg, FRIEND, f"/h5/c/{invitations[0]}")
            companion = body(friend.post(f"/api/hope/invites/{invitations[0]}/claim", headers=fh,
                                         json={"claimer_display_name": "合成同伴"}))
            friend_wish = seal(friend, fh, companion["seat_id"], FRIEND_TEXT)
            body(buyer.post("/api/hope/sms/verify-code", headers=bh, json={"phone": PHONE, "experience_id": exp}))
            sub = body(buyer.post(f"/api/hope/experiences/{exp}/sms-reminder", headers=bh,
                                  json={"phone": PHONE, "code": sms.sent_codes[PHONE]}))
            # Financial evidence separate from providers: one in-process split and its original
            # channel identifier; completed synthetic refund on a different already-paid organic order.
            with app.state.hope_pg.transaction() as conn:
                split = conn.execute(
                    """UPDATE profit_sharing_intents SET status='PROCESSING', first_requested_at=%s
                       WHERE out_trade_no=%s RETURNING out_order_no,amount_fen""",
                    (START, direct["out_trade_no"]),
                ).fetchone()
                require(split is not None and split["amount_fen"] == 300, "Missing synthetic split")
                organic = conn.execute("SELECT id FROM orders WHERE NOT profit_sharing_enabled ORDER BY id LIMIT 1").fetchone()
                conn.execute(
                    """INSERT INTO refunds(out_refund_no,wx_refund_id,order_id,requested_fen,actual_refund_fen,
                          status,requested_at,succeeded_at,channel_event_at,created_at,updated_at)
                       VALUES ('synthetic_refund','synthetic_channel_refund',%s,100,100,'SUCCESS',%s,%s,%s,%s,%s)""",
                    (organic["id"], START, START, START, START, START),
                )
            require(not sms.sent_reminders, "Rehearsal unexpectedly attempted reminder delivery")
            return dict(exp=exp, owner=owner_wish["sealed_wish_id"], friend=friend_wish["sealed_wish_id"],
                        revoked_seat=sent[1]["seat_id"], revoked_token=invitations[1], sms=sub["subscription_id"])
        finally:
            buyer.close()
            if friend is not None:
                friend.close()


def build_current_seed(app, cfg):
    # Same buyer as the legacy order, a different contract and a pending request.
    buyer, headers = context(app, cfg, OWNER)
    try:
        new_order = order(buyer, headers, "ci_synthetic_current")
        require(new_order["product_version"] == 2, "New checkout did not freeze the current contract")
        exp, _ = mock_confirmation(buyer, headers, new_order["out_trade_no"])
        item = body(buyer.get(f"/api/hope/wishes/mine?experience_id={exp}"))["items"][0]
        seat = item["my_seat_id"]
        path = f"/api/hope/seats/{seat}"
        draft = body(buyer.get(path + "/draft"))
        guided = body(buyer.post(path + "/ai/turn", headers=headers, json={
            "expected_draft_version":draft["draft_version"], "request_id":"current-guidance",
            "processing_consent":True, "processing_provider":"deepseek",
            "user_input":"合成愿望：每周骑一次车", "finish_now":True,
        }))
        require(guided["type"] == "draft", "Missing current guidance")
        sealed = body(buyer.post(path + "/seal", headers=headers, json={
            "confirmed_explicitly":True, "expected_draft_version":guided["draft_version"],
        }))
        request = body(buyer.post("/api/hope/privacy/delete-mine", headers=headers, json={
            "experience_id":exp, "impact_acknowledged":True,
        }))
        require(request["status"] == "PENDING", "A request alone must not delete current content")
        return {"exp":exp, "wish":sealed["sealed_wish_id"], "text":guided["candidate_wish"],
                "request":request["request_no"], "deadline":item["write_deadline_at"], "unlock":item["unlock_date"]}
    finally:
        buyer.close()


def financial_state(pg):
    # Keep exact snapshots in memory for equality; report aggregate only.
    with pg.transaction() as conn:
        orders = conn.execute("""SELECT out_trade_no, pay_status, amount_fen, payer_total_fen, commission_fen
                                  FROM orders ORDER BY id""").fetchall()
        splits = conn.execute("""SELECT out_order_no, status, amount_fen, first_requested_at
                                  FROM profit_sharing_intents ORDER BY id""").fetchall()
        refunds = conn.execute("""SELECT out_refund_no, wx_refund_id, status, requested_fen, actual_refund_fen, channel_event_at
                                   FROM refunds ORDER BY id""").fetchall()
        return orders, splits, refunds


def confirm_source_privacy(app, cfg, ids, backup_at, clock):
    # Capture exact IDs/versions before performing the real source actions; emit only their confirmed receipts.
    with app.state.hope_pg.transaction() as c:
        sub=c.execute("""SELECT s.id,s.created_at,s.version,s.user_id,u.created_at AS user_at
                         FROM sms_subscriptions s JOIN users u ON u.id=s.user_id WHERE s.id=%s""",(ids["sms"],)).fetchone()
        inv=c.execute("""SELECT i.id,i.created_at,i.seat_version AS version,i.sender_user_id AS user_id,u.created_at AS user_at
                         FROM seat_invites i JOIN users u ON u.id=i.sender_user_id
                         WHERE i.seat_id=%s AND i.status='ACTIVE'""",(ids["revoked_seat"],)).fetchone()
        owner=c.execute("""SELECT u.id,u.created_at FROM sealed_wishes w JOIN users u ON u.id=w.owner_user_id
                           WHERE w.id=%s""",(ids["friend"],)).fetchone()
    buyer, bh = context(app, cfg, OWNER)
    friend, fh = context(app, cfg, FRIEND)
    try:
        body(buyer.delete(f"/api/hope/experiences/{ids['exp']}/sms-reminder", headers=bh))
        body(buyer.post(f"/api/hope/seats/{ids['revoked_seat']}/invite/revoke", headers=bh, json={}))
        receipt = body(friend.post("/api/hope/privacy/delete-mine", headers=fh, json={"impact_acknowledged": True}))
        require(receipt["status"] == "COMPLETED" and receipt["deleted_sealed_wishes"] == 1,
                "Post-backup synthetic deletion was not applied")
        def event(action, row, target=False):
            e={"event_id":str(uuid4()),"action":action,"confirmed_at":clock.now_utc().isoformat()}
            if target:
                e.update(user_id=row["user_id"],user_created_at=row["user_at"].isoformat(),target_id=row["id"],
                         target_created_at=row["created_at"].isoformat(),target_version=row["version"])
            else:
                e.update(user_id=row["id"],user_created_at=row["created_at"].isoformat(),deletion_receipt=receipt["request_no"])
            return e
        return {"version":1,"scope":"hope-privacy-recovery","backup_id":"synthetic-rehearsal",
                "realm":cfg.realm_key,"backup_at":backup_at.isoformat(),"through":clock.now_utc().isoformat(),
                "events":[event("CANCEL_SMS",sub,True),event("REVOKE_INVITE",inv,True),event("DELETE_OWN",owner)]}
    finally:
        buyer.close()
        friend.close()


def replay_signed_manifest(local, folder, doc):
    manifest=folder / "synthetic-privacy.json"
    signature=folder / "synthetic-privacy.sig"
    public_key=folder / "synthetic-privacy.pem"
    key=Ed25519PrivateKey.generate()
    raw=json.dumps(doc,separators=(",",":")).encode()
    manifest.write_bytes(raw)
    signature.write_bytes(key.sign(raw))
    public_key.write_bytes(key.public_key().public_bytes(Encoding.PEM,PublicFormat.SubjectPublicKeyInfo))
    command=[sys.executable,str(Path(__file__).with_name("replay_privacy_recovery.py")),"--manifest",str(manifest),
        "--signature",str(signature),"--trusted-key",str(public_key),"--backup-id",doc["backup_id"],
        "--isolated-confirmation","ISOLATED_NO_TRAFFIC_OR_WORKERS"]
    env={**local.env,"HOPE_RECOVERY_DATABASE_URL":local.dsn(local.restore)}
    def run(*extra):
        p=subprocess.run([*command,*extra],env=env,capture_output=True,text=True,timeout=60)
        return p.returncode,p.stdout
    code,out=run()
    require(code==0 and json.loads(out).get("preview") is True,"Signed replay preview failed")
    with psycopg.connect(local.dsn(local.restore)) as c:
        require(c.execute("SELECT count(*) FROM privacy_recovery_replayed").fetchone()[0]==0,
                "Preview wrote recovery audit rows")
    signature.write_bytes(key.sign(raw+b" "))
    require(run("--apply")[0]!=0,"Unverified signature did not stop replay")
    conflicting=json.loads(raw)
    conflicting["events"][1]["target_version"]+=1
    wrong=json.dumps(conflicting,separators=(",",":")).encode()
    manifest.write_bytes(wrong)
    signature.write_bytes(key.sign(wrong))
    require(run("--apply")[0]!=0,"Signed version conflict should stop the whole batch")
    with psycopg.connect(local.dsn(local.restore)) as c:
        require(c.execute("SELECT count(*) FROM privacy_recovery_replayed").fetchone()[0]==0,
                "Rejected replay leaked partial mutations or audit rows")
    # The restored buyer has both products. A signed legacy account-wide
    # deletion must roll back earlier operations in the same manifest.
    with psycopg.connect(local.dsn(local.restore)) as c:
        mixed = c.execute("""SELECT d.user_id,u.created_at,d.request_no FROM deletion_requests d
            JOIN users u ON u.id=d.user_id WHERE d.status='PENDING' AND d.experience_id IS NOT NULL""").fetchone()
        require(mixed is not None, "Missing pending scoped request")
    for receipt, reason in ((mixed[2], "原删除回执冲突"),
                            ("DEL20261224214000ABCD1234", "旧删除事件涉及新版体验")):
        unsafe = json.loads(raw)
        unsafe["events"][-1].update(user_id=mixed[0], user_created_at=mixed[1].isoformat(), deletion_receipt=receipt)
        encoded = json.dumps(unsafe,separators=(",",":")).encode()
        manifest.write_bytes(encoded)
        signature.write_bytes(key.sign(encoded))
        rejected = subprocess.run([*command, "--apply"],env=env,capture_output=True,text=True,timeout=60)
        require(rejected.returncode == 2 and reason in rejected.stderr, "Unsafe legacy replay was not refused")
        with psycopg.connect(local.dsn(local.restore)) as c:
            require(c.execute("SELECT count(*) FROM privacy_recovery_replayed").fetchone()[0] == 0,
                    "Mixed-account replay did not roll back")
    manifest.write_bytes(raw)
    signature.write_bytes(key.sign(raw))
    code,out=run("--apply")
    require(code==0 and json.loads(out).get("applied")==3,"Signed recovery replay failed")
    code,out=run("--apply")
    require(code==0 and json.loads(out).get("already_applied")==3,"Signed recovery replay was not idempotent")


def check_restored(app, cfg, sms, clock, ids):
    with app.state.hope_pg.transaction() as conn:
        deleted = conn.execute(
            "SELECT deleted_by_owner,final_wish_encrypted FROM sealed_wishes WHERE id=%s", (ids["friend"],)
        ).fetchone()
        require(deleted == {"deleted_by_owner": True, "final_wish_encrypted": ""}, "Deleted text survived replay")
        record = conn.execute(
            """SELECT count(*) AS n FROM deletion_requests d JOIN sealed_wishes w ON d.user_id=w.owner_user_id
               WHERE w.id=%s AND d.status='COMPLETED'""", (ids["friend"],)
        ).fetchone()
        require(record["n"] == 1, "Expected completed deletion record")
        reminder = conn.execute(
            "SELECT status,phone_encrypted,version FROM sms_subscriptions WHERE id=%s", (ids["sms"],)
        ).fetchone()
        require(reminder["status"] == "CANCELLED" and reminder["phone_encrypted"] == "" and reminder["version"] > 1,
                "Reminder cancellation and phone purge were not restored")
    stranger, _ = context(app, cfg, STRANGER)
    try:
        revoke = stranger.get(f"/api/hope/invites/{ids['revoked_token']}")
        require(revoke.status_code in (403, 404, 410) or revoke.json().get("status") == "REVOKED",
                "Revoked invite appeared valid after replay")
    finally:
        stranger.close()
    buyer, bh = context(app, cfg, OWNER)
    try:
        current = ids["current"]
        item = body(buyer.get(f"/api/hope/wishes/mine?experience_id={current['exp']}"))["items"][0]
        require(item["product_version"] == 2 and item["deletion_request_no"] == current["request"]
                and item["write_deadline_at"] == current["deadline"] and item["unlock_date"] == current["unlock"]
                and item["sealed_wish_id"] == current["wish"], "Current contract or pending request was changed")
        early = buyer.post(f"/api/hope/wishes/{current['wish']}/open", headers=bh, json={})
        require(early.status_code == 403 and current["text"] not in early.text, "Current wish opened early")
        locked = buyer.post(f"/api/hope/wishes/{ids['owner']}/open", headers=bh, json={})
        require(locked.status_code in (403, 409, 423) and OWNER_TEXT not in locked.text,
                "Restored wish became visible before its agreed open date")
    finally:
        buyer.close()
    clock.set(OPEN)
    buyer, bh = context(app, cfg, OWNER)
    friend, fh = context(app, cfg, FRIEND)
    try:
        restored_current = body(buyer.post(f"/api/hope/wishes/{current['wish']}/open", headers=bh, json={}))
        require(restored_current["final_wish"] == current["text"], "Pending deletion affected current wish")
        require(body(buyer.post(f"/api/hope/wishes/{ids['owner']}/open", headers=bh, json={}))["final_wish"] == OWNER_TEXT,
                "Restored surviving sealed wish did not open with its original key")
        denied = friend.post(f"/api/hope/wishes/{ids['owner']}/open", headers=fh, json={})
        require(denied.status_code in (403, 404) and OWNER_TEXT not in denied.text, "Companion access exposed another wish")
        gone = friend.post(f"/api/hope/wishes/{ids['friend']}/open", headers=fh, json={})
        require(gone.status_code in (403, 404, 410) and FRIEND_TEXT not in gone.text, "Deleted wish reopened")
        require(not sms.sent_reminders, "Restored application attempted reminder delivery")
    finally:
        buyer.close()
        friend.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--orders", type=int, default=12, help="Synthetic orders for duplicate confirmation sampling, 1–250")
    parser.add_argument("--clients", type=int, default=4, help="Concurrent local clients, 1–16")
    parser.add_argument("--temp-dir", help="Parent directory for scratch PostgreSQL data, logs and archive")
    options = parser.parse_args()
    if not 1 <= options.orders <= 250 or not 1 <= options.clients <= 16:
        parser.error("Expected --orders=1..250 and --clients=1..16")
    missing = [command for command in ("initdb", "postgres", "pg_dump", "pg_restore") if shutil.which(command) is None]
    if missing:
        parser.error("Put matching PostgreSQL server/client tools on PATH: " + ", ".join(missing))
    # Do not inherit libpq routing, external account options, or a PG password.
    for name in [n for n in os.environ if n.startswith("PG")]:
        del os.environ[name]
    with TemporaryDirectory(prefix="hope-rehearsal-", dir=options.temp_dir) as folder:
        local = LocalPostgres(Path(folder))
        key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
        with local.launch():
            clock = Clock(START)
            # Two seats per virtual load order, plus two seed orders of at most six.
            # This value exists only in our freshly-created local mock database.
            from app.hope.ai_capacity import ATTEMPTS_PER_PERSON
            budget=(2*options.orders+12)*ATTEMPTS_PER_PERSON
            source, cfg, sms = app_for(local.dsn(local.source), key, clock, migrations=True,fixture_budget=budget)
            try:
                sample = load(source, cfg, options.orders, options.clients)
                ids = build_seed(source, cfg, sms)
                ids["current"] = build_current_seed(source, cfg)
                finances = financial_state(source.state.hope_pg)
                backup_at=clock.now_utc()
                dump_s, restore_s = local.dump_restore()
                clock.advance(minutes=10)
                manifest=confirm_source_privacy(source,cfg,ids,backup_at,clock)
            finally:
                source.state.hope_pg.close()
            post_restore_start = monotonic()
            replay_signed_manifest(local,Path(folder),manifest)
            restored, cfg, sms = app_for(local.dsn(local.restore), key, clock, migrations=False,fixture_budget=budget)
            try:
                require(financial_state(restored.state.hope_pg) == finances, "Restored financial snapshot did not match")
                with restored.state.hope_pg.transaction() as conn:
                    old = conn.execute(
                        "SELECT deleted_by_owner,final_wish_encrypted FROM sealed_wishes WHERE id=%s", (ids["friend"],)
                    ).fetchone()
                    require(old is not None and old["deleted_by_owner"] and not old["final_wish_encrypted"],
                            "The signed replay did not remove content from the older restored copy")
                check_restored(restored, cfg, sms, clock, ids)
                require(financial_state(restored.state.hope_pg) == finances, "Privacy replay changed financial state")
            finally:
                restored.state.hope_pg.close()
            print(json.dumps({"status": "local-synthetic-pass", "sample": sample,
                              "local_dump_seconds": round(dump_s, 3), "local_restore_seconds": round(restore_s, 3),
                              "replay_and_verify_seconds": round(monotonic() - post_restore_start, 3),
                              "restored": {"orders": len(finances[0]), "in_flight_splits": len(finances[1]),
                                           "refunds": len(finances[2]), "privacy_replay": 3, "current_pending_preserved": True},
                              "external_calls": 0, "production_acceptance": False}, ensure_ascii=False))


if __name__ == "__main__":
    main()

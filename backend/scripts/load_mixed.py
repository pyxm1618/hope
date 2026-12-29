#!/usr/bin/env python3
"""Synthetic two-stage mixed workload. Always creates its own loopback PostgreSQL 18 cluster."""
from __future__ import annotations

import argparse
import base64
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
from datetime import timedelta
import json
import math
import os
from pathlib import Path
import secrets
import shutil
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic, sleep

import psycopg
from fastapi.testclient import TestClient
# Never import credentials or settings from a checkout .env in this isolated tool.
os.environ["HOPE_SKIP_DOTENV"] = "1"
from rehearse_local import LocalPostgres, START, require

from app.hope.config import AFTER_SALES_TERMS_VERSION, ATTEMPTS_PER_PERSON, MAX_AI_DAY_BUDGET
from app.hope.ai_guide import MockAIGuideProvider
from app.hope.clock import Clock
from app.hope.router import create_hope_app
from app.hope.sms import MockSmsProvider
from app.hope.worker import run_worker_cycle
from app.wechat_pay import WeChatPayGateway
from tests.pg_test_helper import make_test_hope_settings


class SyntheticClock(Clock):
    def __init__(self):
        super().__init__(START)
        self.origin = monotonic()

    def now_utc(self):
        return super().now_utc() + timedelta(seconds=monotonic() - self.origin)


class SlowModel(MockAIGuideProvider):
    def __init__(self, delay):
        super().__init__()
        self.delay = delay

    def next_step(self, **params):
        sleep(self.delay)
        return super().next_step(**params)


class RecordingGateway(WeChatPayGateway):
    def __init__(self, cfg, clock):
        require(cfg.mock_mode, "Gateway can only use synthetic configuration")
        super().__init__(cfg.base)
        self.clock = clock
        self.calls = defaultdict(list)
        self.lock = Lock()

    def request_profitsharing(self, **params):
        with self.lock:
            self.calls[params["transaction_id"]].append(self.clock.now_utc())
        return super().request_profitsharing(**params)


def p95(values):
    if not values:
        return None
    return round(sorted(values)[math.ceil(len(values) * .95) - 1], 4)


def call(client, method, route, **kwargs):
    response = client.request(method, route, **kwargs)
    if response.status_code != 200:
        # Permit counts and failure route families without echoing bodies/identities.
        raise RuntimeError(f"{method} /{route.split('/')[1]} HTTP {response.status_code}")
    return response


def enter(client, route, identity):
    call(client, "GET", route, params={"mock_openid": identity})
    sess = call(client, "GET", "/api/hope/session").json()
    return {"X-Hope-CSRF": sess["csrf"]}


def synthetic_code(pg, cfg, clock):
    # Prepare an already-authorized fictional seller. Activation is separately E2E tested.
    now = clock.now_utc()
    with pg.transaction() as conn:
        u = conn.execute("""INSERT INTO users(env_mode,appid,openid,created_at,updated_at)
            VALUES('mock',%s,'load-seller',%s,%s) RETURNING id""", (cfg.wx_appid, now, now)).fetchone()
        d = conn.execute("""INSERT INTO distributors(user_id,openid,display_name,identity_verified,
            receiver_added,receiver_verified_at,created_at,updated_at)
            VALUES(%s,'load-seller','合成摊主',TRUE,TRUE,%s,%s,%s) RETURNING id""",
            (u["id"], now, now, now)).fetchone()
        batch = conn.execute("""INSERT INTO code_batches(request_id,name,created_by,created_at)
            VALUES('load-fixture-01','合成批次','load-fixture',%s) RETURNING id""", (now,)).fetchone()
        conn.execute("""INSERT INTO promo_codes(code,label,batch_name,inventory_batch_id,activation_token,status,
            distributor_id,distributor_openid,bound_at,delivered_at,created_at,updated_at)
            VALUES('LOAD_TEST_CODE','合成推广码','合成批次',%s,'unused-load-fixture','BOUND',%s,'load-seller',%s,%s,%s,%s)""",
            (batch["id"],d["id"],now,now,now,now))
    return "LOAD_TEST_CODE"


def scenario(app, cfg, clock, promo, sample, prefix):
    identity = f"load-buyer-{prefix}-{sample}"
    with closing(TestClient(app, base_url=cfg.public_base_url)) as buyer, closing(
            TestClient(app, base_url=cfg.public_base_url)) as friend:
        h = enter(buyer, "/q/" + promo, identity)
        quote = call(buyer, "GET", "/api/hope/checkout/quote").json()
        order = call(buyer, "POST", "/api/hope/orders", headers=h, json={
            "checkout_intent": f"load-intent-{prefix}-{sample}", "seat_count": 2,
            "quote_day": quote["quote_day"], "unlock_date": quote["unlock_date_default"], "terms_version":AFTER_SALES_TERMS_VERSION,
            "displayed_terms_version": AFTER_SALES_TERMS_VERSION, "return_entry_saved": True, "agreed_after_sales": True,
        }).json()
        require(order["amount_fen"] == 1000 and order["commission_fen"] == 300, "Wrong price or attribution")
        ref = order["out_trade_no"]
        # Simulate delivery delay while other notifications and buyers continue.
        success_at = clock.now_utc()
        if sample % 5 == 0:
            sleep(.15)
        fact = {
            "appid": cfg.wx_appid, "mchid": cfg.wxpay_mchid, "out_trade_no": ref,
            "transaction_id": "TX_" + ref, "trade_state": "SUCCESS",
            "payer": {"openid": identity}, "amount": {"total": 1000, "payer_total": 1000, "currency": "CNY"},
            "success_time": success_at.isoformat(),
        }
        def notify(payload):
            tick = monotonic()
            result = buyer.post("/api/pay/notify", json={"event_type":"TRANSACTION.SUCCESS","resource":payload})
            if payload["trade_state"] == "SUCCESS":
                require(result.status_code == 200 and result.json()["code"] == "SUCCESS", "Valid notification rejected")
            else:
                require(result.status_code == 400 and result.json()["code"] == "FAIL", "Stale event was accepted")
            return monotonic() - tick
        primary = notify(fact)
        duplicate = notify(fact)
        wish = call(buyer,"GET","/api/hope/wishes/mine").json()["items"][0]
        sent = call(buyer, "GET", f"/api/hope/experiences/{wish['experience_id']}/sent").json()["seats"]
        invitation = call(buyer, "POST", f"/api/hope/seats/{sent[0]['seat_id']}/invite", headers=h,
                          json={"sender_display_name":"合成买家","recipient_label":"合成同伴",
                                "attached_note_body":"愿你登台顺利","confirmed_explicitly":True,
                                "expected_seat_version":sent[0]["seat_version"]}).json()
        between = monotonic()
        f = enter(friend, "/h5/c/" + invitation["token"], f"load-friend-{prefix}-{sample}")
        claim = call(friend, "POST", f"/api/hope/invites/{invitation['token']}/claim", headers=f,
                     json={"terms_version":AFTER_SALES_TERMS_VERSION, "claimer_display_name":"合成同伴"}).json()
        seat_path = f"/api/hope/seats/{claim['seat_id']}"
        draft = call(friend, "GET", seat_path + "/draft").json()
        friend_turn = call(friend, "POST", seat_path + "/ai/turn", headers=f, json={
            "request_id":f"friend-{prefix}-{sample}", "expected_draft_version":draft["draft_version"],
            "user_input":"合成愿望：明年登台唱歌", "finish_now":True, "processing_consent":True,
            "processing_provider":"deepseek",
        }).json()
        require(friend_turn["type"] == "draft", "Friend guidance did not complete")
        version = friend_turn["draft_version"]
        reply = call(friend, "PUT", seat_path + "/reply", headers=f, json={
            "expected_draft_version":version,"invite_id":invitation["invite_id"],
            "expected_reply_version":draft["reply_version"],"body":"祝你旅途愉快","signature":"合成同伴",
        }).json()
        call(friend, "POST", seat_path + "/seal", headers=f, json={
            "confirmed_explicitly":True,"expected_draft_version":version,
            "expected_reply_version":reply["reply_version"],"expected_invite_id":invitation["invite_id"],
        })
        claim_seal = monotonic() - between
        buyer_seat = wish["my_seat_id"]
        b_draft = call(buyer, "GET", f"/api/hope/seats/{buyer_seat}/draft").json()
        tick = monotonic()
        turn = call(buyer, "POST", f"/api/hope/seats/{buyer_seat}/ai/turn", headers=h, json={
            "request_id":f"ai-{prefix}-{sample}", "expected_draft_version":b_draft["draft_version"],
            "user_input":"合成测试文字，不发送给任何外部系统", "finish_now":True, "processing_consent":True,
            "processing_provider":"deepseek",
        }).json()
        ai = monotonic() - tick
        require(turn["type"] == "draft", "Mock AI failed to supply synthetic draft")
        call(buyer, "POST", f"/api/hope/seats/{buyer_seat}/seal", headers=h,
             json={"confirmed_explicitly":True,"expected_draft_version":turn["draft_version"]})
        # Delayed stale channel event must never undo the paid order.
        stale = notify({**fact,"trade_state":"CLOSED"})
        return ref, primary, duplicate, stale, claim_seal, ai


def stage(app, cfg, clock, gateway, promo, prefix, seconds, rate, clients):
    pg = app.state.hope_pg
    stop = Event()
    failures = Counter()
    values = defaultdict(list)
    refs = set()
    max_due = max_locks = 0
    def worker_loop():
        while not stop.is_set():
            try:
                result = run_worker_cycle(pg,gateway,app.state.hope_sms,cfg,clock,worker_id="synthetic-load")
                if any("error" in j for j in result["jobs"]):
                    failures["worker_job_error"] += 1
            except Exception as exc:
                failures[f"worker_{type(exc).__name__}"] += 1
                stop.set()
                break
            if not result["jobs"] and not result["sms"]:
                stop.wait(2.0)

    def sample_pressure():
        nonlocal max_due,max_locks
        with pg.transaction() as conn:
            data = conn.execute("""SELECT
              (SELECT count(*) FROM background_jobs WHERE job_type='PROFIT_SHARE'
                 AND status IN ('PENDING','RUNNING') AND run_after<=%s) AS due,
              (SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND wait_event_type='Lock') AS locks""",
              (clock.now_utc(),)).fetchone()
        max_due=max(max_due,data["due"])
        max_locks=max(max_locks,data["locks"])
        return data["due"]

    def collect(futures):
        for future in futures:
            try:
                ref,*metrics=future.result()
                refs.add(ref)
                for name,val in zip(("notify","duplicate","stale","claim_seal","mock_ai"),metrics,strict=True):
                    values[name].append(val)
            except Exception as exc:
                failures[str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__] += 1

    baseline = {n:getattr(pg,n+"_pool").get_stats() for n in ("api","notify","worker")}
    worker = Thread(target=worker_loop,daemon=True)
    worker.start()
    start = monotonic()
    admitted = offered = dropped = 0
    try:
        with ThreadPoolExecutor(max_workers=clients) as executor:
            active=set()
            next_sample=start
            while offered < math.ceil(seconds*rate):
                due=start+offered/rate
                sleep(max(0,due-monotonic()))
                done={f for f in active if f.done()}
                active.difference_update(done)
                collect(done)
                if len(active)>=clients*2:
                    dropped+=1
                else:
                    active.add(executor.submit(scenario,app,cfg,clock,promo,offered,prefix))
                    admitted+=1
                offered+=1
                if monotonic()>=next_sample:
                    sample_pressure()
                    next_sample=monotonic()+.25
            sleep(max(0,start+seconds-monotonic()))
            while active:
                done,active=wait(active,timeout=.25,return_when=FIRST_COMPLETED)
                collect(done)
                sample_pressure()
        drain_start=monotonic()
        # Stage boundary is independent of successful collection so partial failure
        # cannot hide persisted paid-but-unsealed rows or financial tasks.
        deadline=drain_start+cfg.split_delay_seconds+30
        while monotonic()<deadline and not stop.is_set():
            with pg.transaction() as conn:
                outstanding = conn.execute("""SELECT count(*) AS n FROM profit_sharing_intents i JOIN orders o ON o.id=i.order_id
                    WHERE o.checkout_intent LIKE %s AND i.status IN ('PENDING','PROCESSING')""",
                    (f"load-intent-{prefix}-%",)).fetchone()["n"]
            if not outstanding:
                break
            sample_pressure()
            sleep(.1)
        drain_elapsed=monotonic()-drain_start
    finally:
        stop.set()
        worker.join(30)
        require(not worker.is_alive(),"Synthetic worker did not stop")

    with pg.transaction() as conn:
        rows=conn.execute("""SELECT o.out_trade_no,o.pay_status,o.transaction_id,e.id AS experience_id,
            i.eligible_at,i.status, (SELECT count(*) FROM seats s WHERE s.experience_id=e.id) AS seats,
            (SELECT count(*) FROM sealed_wishes w WHERE w.experience_id=e.id AND w.ai_assisted_label) AS sealed,
            (SELECT count(DISTINCT n.recipient_user_id) FROM sealed_notes n
                JOIN seat_invites a ON a.id=n.attached_invite_id AND a.experience_id=e.id
                WHERE n.experience_id=e.id AND n.status='BOUND' AND n.body_encrypted<>''
                AND (n.sender_user_id,n.recipient_user_id) IN
                   ((o.buyer_user_id,a.claimed_by_user_id),(a.claimed_by_user_id,o.buyer_user_id))) AS recipients,
            (SELECT count(*) FROM sealed_notes n WHERE n.experience_id=e.id AND n.status='BOUND') AS letters,
            o.product_version
            FROM orders o LEFT JOIN experiences e ON e.order_id=o.id
            LEFT JOIN profit_sharing_intents i ON i.order_id=o.id
            WHERE o.checkout_intent LIKE %s""",(f"load-intent-{prefix}-%",)).fetchall()
    duplicate_dispatch=0
    for r in rows:
        recorded=gateway.calls.get(r["transaction_id"],[])
        if not (r["pay_status"]=="PAID" and r["experience_id"] and r["status"]=="SUCCESS" and r["seats"]==r["sealed"]==r["letters"]==r["recipients"]==r["product_version"]==2):
            failures["incomplete_persisted_flow"]+=1
        if len(recorded)!=1:
            duplicate_dispatch+=max(0,len(recorded)-1)
            failures["dispatch_count_not_one"]+=1
        elif r["eligible_at"]:
            delay=(recorded[0]-r["eligible_at"]).total_seconds()
            if delay<0: failures["dispatched_early"]+=1
            values["split_launch"].append(delay)
    if len(rows)!=admitted or len(refs)!=admitted:
        failures["admitted_vs_completed_or_recorded"]+=1
    p95s={name:p95(vals) for name,vals in values.items()}
    targets_ok=(p95s.get("notify",float("inf")) < 1 and p95s.get("split_launch",float("inf")) <= 5)
    stats={}
    for n,before in baseline.items():
        after=getattr(pg,n+"_pool").get_stats()
        stats[n]={k:after.get(k,0)-before.get(k,0) for k in ("requests_wait_ms","requests_queued","requests_errors")}
        stats[n]["pool_size_end"]=after["pool_size"]
    return {"label":prefix,"duration_s":seconds,"rate_orders_s":rate,"offered":offered,"admitted":admitted,
            "dropped":dropped,"persisted":len(rows),"completed":len(refs),"readiness_targets_met":targets_ok,
            "p95_seconds":p95s,"sample_counts":{k:len(v) for k,v in values.items()},"failures":dict(failures),
            "duplicate_mock_dispatches":duplicate_dispatch,"peak_sampled_due_split_jobs":max_due,
            "peak_sampled_lock_waiters":max_locks,"pool":stats,"tail_drain_seconds":round(drain_elapsed,3)}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--peak-orders-per-second",type=float,required=True)
    p.add_argument("--clients",type=int,default=16)
    p.add_argument("--slow-ai-seconds",type=float,default=.4)
    p.add_argument("--smoke",action="store_true",help="5 seconds per stage and 2-second split delay; not a capacity acceptance")
    p.add_argument("--check-only",action="store_true",help="Validate workload and print its mock budget without starting PostgreSQL")
    p.add_argument("--temp-dir",help="Parent directory for owned temporary PostgreSQL files")
    a=p.parse_args()
    if not 0 < a.peak_orders_per_second <= 100 or not 1 <= a.clients <= 64 or not 0 <= a.slow_ai_seconds <= 10:
        p.error("rate 0<r<=100; clients 1..64; slow AI 0..10 seconds")
    seconds = 5 if a.smoke else 900
    split_delay = 2 if a.smoke else 65
    rates = (("peak", a.peak_orders_per_second), ("double", 2 * a.peak_orders_per_second))
    orders = {label: math.ceil(seconds * rate) for label, rate in rates}
    # Friend and buyer each make one sequential call. Each client therefore
    # occupies at most one model slot, even when both stages use the same day.
    attempts = 2 * sum(orders.values())
    # Queued scenarios have no order yet. Each running order needs both seats'
    # full capacity until sealing, including the two calls already planned.
    in_flight = min(a.clients, max(orders.values()))
    reserve = in_flight * (2 * ATTEMPTS_PER_PERSON - 2)
    budget = attempts + reserve
    if budget > MAX_AI_DAY_BUDGET:
        p.error(f"模拟调用 {attempts} 次加在途预留 {reserve} 次，共需 {budget} 次，超过单日上限 {MAX_AI_DAY_BUDGET}，未启动演练")
    required_clients = max(1, math.ceil(2 * a.slow_ai_seconds * max(orders.values()) / seconds))
    if required_clients > a.clients:
        p.error(f"仅模拟 AI 延迟就至少需要 {required_clients} 个并发客户端，当前 {a.clients}，未启动演练")
    plan = {"orders": orders, "seconds_per_stage": seconds, "split_delay_seconds": split_delay,
            "mock_ai_attempts": attempts, "mock_ai_concurrency": a.clients,
            "mock_ai_in_flight_reserve": reserve, "mock_ai_day_attempt_budget": budget,
            "min_clients_for_ai_delay": required_clients}
    if a.check_only:
        print(json.dumps({"check_only": True, "plan": plan}))
        return 0
    if any(not shutil.which(c) for c in ("initdb","postgres")):
        p.error("put PostgreSQL 18 binaries on PATH")
    for n in [n for n in os.environ if n.startswith("PG")]:
        del os.environ[n]
    with TemporaryDirectory(prefix="hope-mixed-",dir=a.temp_dir) as temp:
        local=LocalPostgres(Path(temp))
        with local.launch():
            dsn=local.dsn(local.source)
            with psycopg.connect(dsn) as conn:
                version=conn.info.server_version
                require(version//10000==18,"PostgreSQL 18 required")
            cfg=make_test_hope_settings(dsn, api_pool_min=2,api_pool_max=min(a.clients+2,40),notify_pool_max=8,
                worker_pool_max=4, split_delay_seconds=split_delay,sms_provider="mock",
                ai_day_attempt_budget=budget, ai_max_concurrency=a.clients,
                encryption_keys_raw="load="+base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("="))
            clock=SyntheticClock()
            gateway=RecordingGateway(cfg,clock)
            sms=MockSmsProvider()
            app=create_hope_app(cfg,clock=clock,pay_gateway=gateway,sms_provider=sms,ai_provider=SlowModel(a.slow_ai_seconds))
            try:
                promo=synthetic_code(app.state.hope_pg,cfg,clock)
                stages=[stage(app,cfg,clock,gateway,promo,label,seconds,rate,a.clients)
                        for label,rate in rates]
                require(not sms.sent_reminders,"Unexpected SMS dispatch")
                with app.state.hope_pg.transaction("api") as conn:
                    used = conn.execute("SELECT COALESCE(sum(attempts),0) AS used FROM ai_daily_budgets").fetchone()["used"]
            finally:
                app.state.hope_pg.close()
    passed=used == attempts and all(not x["failures"] and not x["dropped"] and x["readiness_targets_met"] for x in stages)
    print(json.dumps({"synthetic_only":True,"mode":"smoke" if a.smoke else "local-capacity",
                      "postgres_version":version,"plan":plan,"observed_mock_ai_attempts":used,"pass":passed,"stages":stages},ensure_ascii=False,indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())

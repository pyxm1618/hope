"""The operator's three daily views. Keep activation secrets out of list and search results."""
from datetime import datetime, time, timedelta

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from .admin import get_financial_review_queue
from .clock import BJ_TZ
from .code_inventory_facts import RESERVED_PILOT_SQL, sellable_code_sql
from .codes_ops import _audit, _lock_code, _retire
from .desk_refunds import RefundDecision, approve, read_original, refund_terms
from .reporting import ORDER_BASE, ORDER_CONFIRMED_CASH


class CodeEdit(BaseModel, extra="forbid"):
    version: int = Field(ge=1, strict=True)
    note: str = Field(default="", max_length=240)


def stalls(conn, now):
    rows = conn.execute(f"""SELECT p.code,p.label,p.inventory_batch_id AS batch_id,
        p.delivery_note AS note, p.delivery_name, p.inventory_version AS version, p.bound_at,
        p.distributor_id AS vendor_id,d.display_name,p.status,p.paused_at,p.expires_at,
        {RESERVED_PILOT_SQL} AS restricted, {sellable_code_sql()} AS available,
        i.attempts,i.retired_at,i.expires_at AS valid_until,starts_with(i.token_digest,'pin:') AS pin,
        a.id AS registration_id,a.state AS registration_state,a.registration_started_at
        FROM promo_codes p LEFT JOIN distributors d ON d.id=p.distributor_id
        LEFT JOIN LATERAL (SELECT * FROM code_activation_invites WHERE code_id=p.id
                           ORDER BY id DESC LIMIT 1) i ON TRUE
        LEFT JOIN code_activation_applications a ON a.invite_id=i.id
          AND a.state IN ('REGISTERING','UNKNOWN') AND a.registration_attempt>0 AND i.retired_at IS NULL
        ORDER BY p.id DESC""",{"now":now}).fetchall()
    for r in rows:
        if r["status"]=="DISABLED":
            stage="作废"
        elif r["restricted"] or (r["expires_at"] and r["expires_at"]<=now):
            stage="不可用"
        elif r["paused_at"]:
            stage="暂停"
        elif r["registration_id"]:
            stage="待核实" if r["registration_state"]=="UNKNOWN" or (
                r["registration_started_at"] and r["registration_started_at"]<now-timedelta(minutes=2)) else "登记中"
        elif r["status"]=="BOUND":
            stage="已绑定" if r["available"] else "待核实"
        elif not r["valid_until"]:
            stage="未生成"
        elif r["attempts"]>=5:
            stage="输错失效"
        elif r["retired_at"]:
            stage="已撤销"
        elif r["valid_until"]<=now:
            stage="已过期"
        else:
            stage="待绑定" if r["pin"] else "旧邀请有效"
        r["stage"]=stage
        r["can_issue"]=stage in {"未生成","已撤销","已过期","输错失效"}
    return rows


def inbox(pg, cfg, codes):
    tasks=get_financial_review_queue(pg,cfg,desk=True)["items"]
    seen=set()
    items=[]
    for task in tasks:
        if task["reason"]=="REFUND" and task["status"] in ("PENDING","PROCESSING") and task["key"].startswith("REFUND:"):
            continue
        # Keep separate cases, refunds and bill evidence. Multiple watch signals
        # for the same order and reason have just one actionable destination.
        key=(task["out_trade_no"],task["reason"])
        if task["out_trade_no"] and task["key"].startswith("WATCH:"):
            if key in seen:
                continue
            seen.add(key)
        items.append(task)
    for s in codes:
        if s["stage"]=="待核实" or (s["registration_id"] and s["stage"]!="登记中"):
            items.append(dict(reason="BIND",code=s["code"],key="BIND:"+s["code"],
                              seen=s["registration_started_at"].isoformat() if s["registration_started_at"] else None))
    rank={"PAYMENT_REVIEW":0,"DUPLICATE_PAYMENT_REVIEW":0,"PAID_WITHOUT_ENTITLEMENT":0,
          "REFUND":1,"SPLIT_REVIEW":1,"APPEAL":1,"BIND":1}
    return sorted(items,key=lambda r:(rank.get(r["reason"],2),r["seen"] or "",r["key"]))


def home(pg,cfg,clock):
    now=clock.now_utc()
    start=datetime.combine(now.astimezone(BJ_TZ).date(),time.min,tzinfo=BJ_TZ)
    with pg.transaction("api") as conn:
        codes=stalls(conn,now)
        today=conn.execute(f"""SELECT count(*) AS paid_count,coalesce(sum(o.amount_fen),0) AS gross_fen
             FROM orders o WHERE o.paid_at >= %s AND o.paid_at < %s AND o.first_confirmed_at<=%s
             AND o.payment_mchid=%s AND o.payment_appid=%s AND NOT o.historical_payment_clock_review
             AND {ORDER_CONFIRMED_CASH}""",(start,start+timedelta(days=1),now,cfg.wxpay_mchid,cfg.wx_appid)).fetchone()
    return dict(stalls=codes,today=today,now=now,items=inbox(pg,cfg,codes))


def order_detail(pg,cfg,clock,gateway,no):
    with pg.transaction("api") as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        order,intent=read_original(conn,cfg,no)
        terms=refund_terms(conn,order,intent,cfg,gateway)
        amounts=conn.execute("SELECT expected_fen,payout,refund_fen,paid_verified FROM ("+
            ORDER_BASE+" AND o.id=%(id)s) current_order",dict(asof=clock.now_utc(),id=order["id"])).fetchone()
        refunds=conn.execute("""SELECT out_refund_no,status,channel,requested_fen,actual_refund_fen,
            requested_at,channel_event_at,succeeded_at FROM refunds WHERE order_id=%s ORDER BY id DESC""",
            (order["id"],)).fetchall()
        cases=conn.execute("""SELECT case_no,author_role,status FROM support_cases
                               WHERE order_id=%s ORDER BY id DESC""",(order["id"],)).fetchall()
        result={k:order[k] for k in ("out_trade_no","transaction_id","pay_status","seat_count","paid_at",
               "amount_fen","payer_total_fen","promo_code","distributor_id","channel_payment_verified")}
        result["split_at"]=intent["channel_event_at"] if intent else None
        result["split_dispatched"]=bool(intent and intent["request_dispatched"])
        result["split_no"]=intent["out_order_no"] if intent else None
        if order["historical_payment_clock_review"]:
            result["paid_at"]=None
    queue=get_financial_review_queue(pg,cfg,desk=True,order_no=no)
    return dict(result,**amounts,**terms,refunds=refunds,cases=cases,actions=queue["refunds"])


def register_desk(app,pg,cfg,clock,gateway,require_admin):
    path="/api/hope/admin/desk"

    @app.get(path)
    def overview(admin=Depends(require_admin)):
        return home(pg,cfg,clock)

    @app.get(path+"/orders/{number}")
    def details(number:str,admin=Depends(require_admin)):
        return order_detail(pg,cfg,clock,gateway,number)

    @app.post(path+"/orders/{number}/refund")
    def refund(number:str, req:RefundDecision,admin=Depends(require_admin)):
        return approve(pg,cfg,clock,gateway,number,req,str(admin["sub"]))

    @app.post(path+"/stalls/{code}/{action}")
    def change(code:str,action:str,req:CodeEdit,admin=Depends(require_admin)):
        now=clock.now_utc()
        with pg.transaction("api") as conn:
            r=_lock_code(conn,code)
            if r["inventory_version"]!=req.version or r["status"]=="DISABLED":
                raise HTTPException(409,"摊位状态已改变，请刷新")
            if conn.execute("""SELECT 1 FROM code_activation_invites i JOIN code_activation_applications a
                 ON a.invite_id=i.id WHERE i.code_id=%s AND i.retired_at IS NULL
                 AND a.state IN ('REGISTERING','UNKNOWN')""",(r["id"],)).fetchone():
                raise HTTPException(409,"原收款登记尚未确认，请先核查")
            if action=="note":
                conn.execute("UPDATE promo_codes SET delivery_note=%s WHERE id=%s",(req.note.strip(),r["id"]))
                # Editing a label changes the inventory revision, not the issued PIN.
                # Preserve attempts and deadline; never revive any older invitation.
                conn.execute("""UPDATE code_activation_invites SET generation=generation+1
                    WHERE code_id=%s AND generation=%s AND retired_at IS NULL AND expires_at>%s
                      AND attempts<5 AND starts_with(token_digest,'pin:')""",(r["id"],req.version,now))
            elif action=="cancel":
                if r["status"]!="UNBOUND" or not conn.execute("""SELECT 1 FROM code_activation_invites
                   WHERE code_id=%s AND retired_at IS NULL AND expires_at>%s""",(r["id"],now)).fetchone():
                    raise HTTPException(409,"当前没有可撤销的激活码")
                _retire(conn,r["id"],now)
            else:
                raise HTTPException(404,"不支持此操作")
            conn.execute("UPDATE promo_codes SET inventory_version=inventory_version+1,updated_at=%s WHERE id=%s",
                         (now,r["id"]))
            _audit(conn,now,admin["sub"],"STALL_"+action.upper(),code,version=req.version+1)
        return {"updated":True}

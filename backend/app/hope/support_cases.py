"""Operational case histories; only existing after-sales code may initiate a financial workflow."""
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from .profit_sharing import OPEN_APPEAL_STATUSES, _compute_committed_refund_fen, submit_after_sales_appeal

Status = Literal["SUBMITTED", "IN_REVIEW", "WAITING_EXTERNAL", "CLOSED"]


from .request_text import DatabaseTextModel as CaseText

class BuyerCase(CaseText):
    reason: Literal["DELIVERY", "DUPLICATE", "REFUND", "OTHER"]
    message: str = Field(min_length=1, max_length=1000)
    refund_consultation: bool = Field(default=False, strict=True)


class CompanionCase(CaseText, extra="forbid"):
    reason: Literal["EXPERIENCE_HELP"] = "EXPERIENCE_HELP"
    message: str = Field(min_length=1, max_length=300)


class VendorCase(CaseText):
    reason: Literal["NOT_RECEIVED", "AMOUNT_MISMATCH", "OTHER"]
    message: str = Field(min_length=1, max_length=1000)


class FollowUp(CaseText, extra="forbid"):
    message: str = Field(min_length=1, max_length=300)


class CaseAction(CaseText):
    last_public_id: int | None = Field(default=None, ge=0, strict=True)
    action: Literal["STATUS", "ASSIGN", "REPLY", "NOTE"]
    status: Status | None = None
    message: str = Field(default="", max_length=1000)
    assignee: str = Field(default="", max_length=64)


def _order(conn, ref, role, user, lock=False):
    suffix = " FOR UPDATE OF o" if lock else ""
    if role == "BUYER":
        sql = "SELECT o.* FROM orders o WHERE o.out_trade_no=%s AND o.buyer_user_id=%s"
        args = (ref, int(user["uid"]))
    elif role == "COMPANION":
        sql = """SELECT o.* FROM orders o JOIN experiences e ON e.order_id=o.id
                 JOIN seats s ON s.experience_id=e.id
                 WHERE e.id=%s AND o.product_version=2 AND s.role='COMPANION'
                   AND s.holder_user_id=%s AND s.status='CLAIMED'"""
        args = (ref, int(user["uid"]))
    else:
        try:
            vendor_ref = UUID(ref)
        except ValueError:
            raise HTTPException(404, "找不到该订单") from None
        sql = """SELECT o.* FROM orders o JOIN distributors d ON d.id=o.distributor_id
                 WHERE o.vendor_case_ref=%s AND d.openid=%s AND o.distributor_openid=d.openid
                   AND o.entry_source='DIRECT_SCAN' AND o.commission_fen=300"""
        args = (vendor_ref, user["openid"])
    row = conn.execute(sql + suffix, args).fetchone()
    if not row:
        raise HTTPException(404, "找不到该订单")
    return row


def _public_version(row, entries):
    """A legacy appeal's original message already existed at version zero."""
    public=[e for e in entries if e["visibility"]=="PUBLIC" and e["kind"]=="MESSAGE"]
    if not public:
        return 0
    if (len(public)==1 and row["appeal_no"] and row["reason"]=="APPEAL-"+row["appeal_no"]
            and public[0]["actor_role"]=="BUYER"):
        return 0
    return max(e["id"] for e in public)


def _serialize(conn, row, *, internal=False):
    statuses = conn.execute(
        "SELECT status FROM after_sales_appeals WHERE appeal_no=%s", (row["appeal_no"],)
    ).fetchone() if row["appeal_no"] else None
    entries = conn.execute(
        """SELECT id, actor_role, actor_ref, visibility, kind, body, created_at FROM support_case_entries
           WHERE case_id=%s AND (%s OR visibility='PUBLIC') ORDER BY id""", (row["id"], internal)
    ).fetchall()
    result = {key: row[key] for key in ("case_no", "author_role", "reason", "status", "created_at", "updated_at", "closed_at")}
    if row["appeal_no"]:
        result.update(appeal_no=row["appeal_no"], appeal_status=statuses["status"] if statuses else None)
    result["entries"] = [
        {key: value for key, value in entry.items() if key!="id" and (internal or key not in ("actor_ref", "visibility"))}
        for entry in entries
    ]
    if internal:
        result["last_public_id"]=_public_version(row,entries)
        order = conn.execute("SELECT out_trade_no,vendor_case_ref FROM orders WHERE id=%s",
                             (row["order_id"],)).fetchone()
        result.update(assigned_to=row["assigned_to"], order_no=order["out_trade_no"],
                      vendor_case_ref=str(order["vendor_case_ref"]))
    return jsonable_encoder(result)


def _entry(conn, row, role, actor, kind, body, now, *, visibility="PUBLIC"):
    conn.execute("""INSERT INTO support_case_entries
         (case_id,actor_role,actor_ref,visibility,kind,body,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s)""",
         (row["id"], role, actor, visibility, kind, body, now))


def _submit(pg, clock, ref, role, user, req):
    message = req.message.strip()
    if not message:
        raise HTTPException(422, "请填写工单说明")
    with pg.transaction("api") as conn:
        now = clock.now_utc()
        o = _order(conn, ref, role, user, lock=True)
        if role == "BUYER" and len(message) > 300:
            raise HTTPException(422, "申诉说明最多 300 字")
        if o["pay_status"] not in ("PAID", "REFUNDED", "ANOMALY_REVIEW"):
            raise HTTPException(400, "当前订单不支持提交")
        row = conn.execute(
            """SELECT * FROM support_cases WHERE order_id=%s AND author_role=%s AND reason=%s
               AND (author_role<>'COMPANION' OR author_user_id=%s) FOR UPDATE""",
            (o["id"], role, req.reason, int(user["uid"]))
        ).fetchone()
        if row and int(row["author_user_id"]) != int(user["uid"]):
            raise HTTPException(404, "找不到该工单")
        appeal_no = row["appeal_no"] if row else None
        previous_appeal = appeal_no
        if row and row["status"] != "CLOSED":
            # A repeat of the same message is harmless; different information
            # is appended to the same human-reviewed case. Never open a refund.
            duplicate=conn.execute("""SELECT 1 FROM support_case_entries WHERE case_id=%s AND actor_role=%s
                AND actor_ref=%s AND kind='MESSAGE' AND body=%s LIMIT 1""",(row["id"],role,str(user["uid"]),message)).fetchone()
            if not duplicate:
                _entry(conn,row,role,str(user["uid"]),"MESSAGE",message,now)
                row=conn.execute("UPDATE support_cases SET updated_at=%s WHERE id=%s RETURNING *",(now,row["id"])).fetchone()
            return _serialize(conn,row)
        prior=conn.execute("SELECT status FROM after_sales_appeals WHERE appeal_no=%s AND order_id=%s",(appeal_no,o["id"])).fetchone() if appeal_no else None
        reopen_rejected = bool(prior and prior["status"]=="REJECTED" and o["pay_status"]!="REFUNDED")
        # The order is locked. While the merchant's refund holds the money,
        # allow a buyer conversation without attaching it to the approval or
        # submitting a second financial request.
        consulting = False
        if role == "BUYER":
            # Settlement can happen while a consultation is being composed.
            # Preserve the writer's intent, even if the refund has just finished.
            merchant = conn.execute("""
                SELECT bool_or(a.status=ANY(%s)) AS pending
                FROM after_sales_appeals a JOIN refunds r ON r.appeal_id=a.id AND r.order_id=a.order_id
                WHERE a.order_id=%s AND a.appellant_user_id=%s AND a.reason_code='OPERATOR_REFUND'""",
                (list(OPEN_APPEAL_STATUSES), o["id"], int(user["uid"]))).fetchone()
            if req.refund_consultation and merchant["pending"] is None:
                raise HTTPException(409, "未找到原单的商家退款，请刷新后核对")
            consulting = req.refund_consultation or merchant["pending"]
        if consulting:
            appeal_no = None
        elif role == "BUYER" and (not appeal_no or reopen_rejected):
            # The common routine reuses a live receipt only for compatible case
            # types. A refund/support case cannot attach itself to a delivery election.
            appeal_no = submit_after_sales_appeal(
                pg, clock, order_out_trade_no=o["out_trade_no"], appellant_user_id=int(user["uid"]),
                reason_code=req.reason, reason_detail=message, existing_conn=conn,
            )["appeal_no"]
        if row:
            row = conn.execute("""UPDATE support_cases SET status='SUBMITTED', appeal_no=%s,
                                  closed_at=NULL, updated_at=%s WHERE id=%s RETURNING *""",
                               (appeal_no,now,row["id"])).fetchone()
            _entry(conn,row,role,str(user["uid"]),"STATUS","REOPENED",now)
            if previous_appeal and previous_appeal==appeal_no:
                _entry(conn,row,role,str(user["uid"]),"STATUS","ORIGINAL_APPEAL_FOLLOWUP",now)
            if previous_appeal and previous_appeal!=appeal_no:
                _entry(conn,row,role,str(user["uid"]),"STATUS",f"PRIOR_REVIEW: {previous_appeal}",now)
            if role=="BUYER" and not previous_appeal:
                _entry(conn,row,role,str(user["uid"]),"STATUS","PRIOR_CONSULTATION",now)
        else:
            row = conn.execute("""INSERT INTO support_cases
                (case_no,order_id,author_user_id,author_role,reason,appeal_no,status,created_at,updated_at)
                VALUES (%s,%s,%s,%s,%s,%s,'SUBMITTED',%s,%s) RETURNING *""",
                ("CASE-"+uuid4().hex[:20].upper(),o["id"],int(user["uid"]),role,req.reason,appeal_no,now,now)).fetchone()
        _entry(conn,row,role,str(user["uid"]),"MESSAGE",message,now)
        return _serialize(conn,row)


def _claim_thread(conn, claim_no, *, create=False):
    """Unlinked historical appeals gain a conversation on the first operator action."""
    lock = " FOR UPDATE OF o,a" if create else ""
    claim=conn.execute("""SELECT a.*,o.out_trade_no FROM after_sales_appeals a JOIN orders o ON a.order_id=o.id
        WHERE a.appeal_no=%s AND a.reason_code<>'OPERATOR_REFUND'""" + lock,(claim_no,)).fetchone()
    if not claim:
        raise HTTPException(404,"未找到申诉")
    existing=conn.execute("SELECT * FROM support_cases WHERE appeal_no=%s ORDER BY id DESC LIMIT 1"+
                         (" FOR UPDATE" if create else ""),(claim_no,)).fetchone()
    if existing:
        return existing if create else _serialize(conn,existing,internal=True)
    active=claim["status"] in ("SUBMITTED","UNDER_REVIEW")
    if not create:
        return jsonable_encoder(dict(case_no=claim_no,order_no=claim["out_trade_no"],author_role="BUYER",
            reason=claim["reason_code"],appeal_no=claim_no,appeal_status=claim["status"],
            status="SUBMITTED" if active else "CLOSED",last_public_id=0,entries=[dict(actor_role="BUYER",kind="MESSAGE",
            visibility="PUBLIC",body=claim["reason_detail"],created_at=claim["created_at"])]))
    if not active:
        raise HTTPException(409,"申诉状态已变化，请刷新")
    row=conn.execute("""INSERT INTO support_cases(case_no,order_id,author_user_id,author_role,reason,appeal_no,
            status,created_at,updated_at) VALUES (%s,%s,%s,'BUYER',%s,%s,'SUBMITTED',%s,%s) RETURNING *""",
        ("CASE-"+uuid4().hex[:20].upper(),claim["order_id"],claim["appellant_user_id"],
         "APPEAL-"+claim_no,claim_no,claim["created_at"],claim["updated_at"])).fetchone()
    _entry(conn,row,"BUYER",str(claim["appellant_user_id"]),"MESSAGE",claim["reason_detail"],claim["created_at"])
    return row


def _same_last_message(conn, row, role, text):
    last=conn.execute("""SELECT actor_role,body FROM support_case_entries WHERE case_id=%s
       AND visibility='PUBLIC' AND kind='MESSAGE' ORDER BY id DESC LIMIT 1""",(row["id"],)).fetchone()
    return last and last["actor_role"]==role and last["body"]==text


def merchant_refunds(conn, order_ids, buyer_id):
    """Public original-order receipts. Legacy resolution_note can contain private staff text."""
    records={}
    for row in conn.execute("""SELECT a.order_id,r.status,r.requested_fen,r.actual_refund_fen,
            r.channel_customer_refund_fen,r.channel_event_at,r.succeeded_at,r.requested_at,
            nullif(a.reason_detail,'运营发起原单退款') AS public_note
        FROM after_sales_appeals a JOIN refunds r ON r.appeal_id=a.id AND r.order_id=a.order_id
        JOIN orders o ON o.id=a.order_id
        WHERE a.reason_code='OPERATOR_REFUND' AND a.order_id=ANY(%s)
          AND a.appellant_user_id=%s AND o.buyer_user_id=%s ORDER BY r.id DESC""",
        (order_ids,buyer_id,buyer_id)).fetchall():
        done=row["status"] in ("SUCCESS","MANUAL_COMPLETED")
        amount=row["channel_customer_refund_fen"] if done else row["requested_fen"]
        if done and amount is None:
            amount=row["actual_refund_fen"]
        status="已退款" if done else "退款中" if row["status"] in ("PENDING","PROCESSING") else "待核实"
        records.setdefault(row["order_id"],[]).append(dict(status=status,amount_fen=amount,
            message=row["public_note"] or "",time=(row["channel_event_at"] or row["succeeded_at"]) if done else row["requested_at"]))
    return {
        k:jsonable_encoder(v) for k,v in records.items()
    }


def register_support_cases(app, pg, clock, current_user, require_admin, no_store, static, security_headers, ui_page):
    router = APIRouter()

    def mine(ref, role, user):
        with pg.transaction("api") as conn:
            o = _order(conn, ref, role, user)
            rows = conn.execute("""SELECT * FROM support_cases WHERE order_id=%s AND author_role=%s
                 AND author_user_id=%s ORDER BY updated_at DESC,id DESC""", (o["id"],role,int(user["uid"]))).fetchall()
            result = {"items": [_serialize(conn,row) for row in rows]}
            if role == "BUYER":
                result["product_version"] = o["product_version"]
                result["merchant_refunds"] = merchant_refunds(conn,[o["id"]],int(user["uid"])).get(o["id"],[])
            return no_store(result)

    @router.get("/api/hope/orders/{ref}/case")
    def buyer_cases(ref: str, user=Depends(current_user)):
        return mine(ref, "BUYER", user)

    @router.post("/api/hope/orders/{ref}/case")
    def buyer_submit(ref: str, req: BuyerCase, user=Depends(current_user)):
        return no_store(_submit(pg,clock,ref,"BUYER",user,req))

    @router.get("/api/hope/experiences/{experience_id}/help")
    def companion_cases(experience_id: int, user=Depends(current_user)):
        return mine(experience_id, "COMPANION", user)

    @router.post("/api/hope/experiences/{experience_id}/help")
    def companion_submit(experience_id: int, req: CompanionCase, user=Depends(current_user)):
        return no_store(_submit(pg, clock, experience_id, "COMPANION", user, req))

    @router.get("/api/hope/vendor/orders/{ref}/case")
    def vendor_cases(ref: str, user=Depends(current_user)):
        return mine(ref, "VENDOR", user)

    @router.post("/api/hope/vendor/orders/{ref}/case")
    def vendor_submit(ref: str, req: VendorCase, user=Depends(current_user)):
        return no_store(_submit(pg,clock,ref,"VENDOR",user,req))

    @router.post("/api/hope/cases/{case_no}/messages")
    def follow_up(case_no: str, req: FollowUp, user=Depends(current_user)):
        message=req.message.strip()
        if not message:
            raise HTTPException(422,"请填写回复")
        with pg.transaction("api") as conn:
            row=conn.execute("""SELECT * FROM support_cases WHERE case_no=%s AND author_user_id=%s FOR UPDATE""",
                             (case_no,int(user["uid"]))).fetchone()
            if not row:
                raise HTTPException(404,"找不到该申诉")
            if row["status"]=="CLOSED":
                raise HTTPException(409,"这条申诉已结束，请刷新")
            if not _same_last_message(conn,row,row["author_role"],message):
                now=clock.now_utc()
                _entry(conn,row,row["author_role"],str(user["uid"]),"MESSAGE",message,now)
                row=conn.execute("UPDATE support_cases SET updated_at=%s WHERE id=%s RETURNING *",
                                 (now,row["id"])).fetchone()
            return no_store(_serialize(conn,row))

    @router.get("/api/hope/admin/cases")
    def queue(status: Status | None = None, offset: int = 0, admin=Depends(require_admin)):
        if offset < 0:
            raise HTTPException(422,"偏移量不能小于零")
        with pg.transaction("api") as conn:
            rows = conn.execute("""SELECT * FROM support_cases
                 WHERE (%s::text IS NULL AND status != 'CLOSED') OR status=%s
                 ORDER BY updated_at DESC,id DESC LIMIT 51 OFFSET %s""",(status,status,offset)).fetchall()
            return no_store({"items":[_serialize(conn,row,internal=True) for row in rows[:50]],
                             "next_offset":offset+50 if len(rows)>50 else None})

    @router.get("/api/hope/admin/cases/{case_no}")
    def detail(case_no: str, admin=Depends(require_admin)):
        with pg.transaction("api") as conn:
            if case_no.startswith("AP"):
                return no_store(_claim_thread(conn,case_no))
            row = conn.execute("SELECT * FROM support_cases WHERE case_no=%s",(case_no,)).fetchone()
            if not row:
                raise HTTPException(404,"找不到该工单")
            return no_store(_serialize(conn,row,internal=True))

    @router.post("/api/hope/admin/cases/{case_no}")
    def handle(case_no: str, req: CaseAction, admin=Depends(require_admin)):
        actor = str(admin["sub"])
        with pg.transaction("api") as conn:
            row = (_claim_thread(conn,case_no,create=True) if case_no.startswith("AP") else
                   conn.execute("SELECT * FROM support_cases WHERE case_no=%s FOR UPDATE",(case_no,)).fetchone())
            if not row:
                raise HTTPException(404,"找不到该工单")
            now = clock.now_utc()
            if req.action == "STATUS":
                if not req.status:
                    raise HTTPException(422,"请选择处理进度")
                if req.status=="CLOSED":
                    # Every writer locks this case first. Compare the exact public
                    # message id, not a timestamp shared by multiple messages.
                    messages=conn.execute(
                        """SELECT id,actor_role,visibility,kind FROM support_case_entries
                           WHERE case_id=%s AND visibility='PUBLIC' AND kind='MESSAGE'
                           ORDER BY id DESC LIMIT 2""",(row["id"],)).fetchall()
                    latest=_public_version(row,messages)
                    if req.last_public_id!=latest:
                        raise HTTPException(409,"消息已变化，请先查看最新内容再结束申诉")
                if row["status"] != req.status:
                    row = conn.execute("""UPDATE support_cases SET status=%s,updated_at=%s,closed_at=%s
                                         WHERE id=%s RETURNING *""",
                                       (req.status,now,now if req.status=="CLOSED" else None,row["id"])).fetchone()
                    _entry(conn,row,"ADMIN",actor,"STATUS",req.status,now)
            elif req.action == "ASSIGN":
                who = req.assignee.strip()
                if not who:
                    raise HTTPException(422,"请填写经办人")
                row = conn.execute("""UPDATE support_cases SET assigned_to=%s,updated_at=%s
                                      WHERE id=%s RETURNING *""",(who,now,row["id"])).fetchone()
                _entry(conn,row,"ADMIN",actor,"ASSIGNED",who,now,visibility="INTERNAL")
            else:
                msg = req.message.strip()
                if not msg:
                    raise HTTPException(422,"请填写回复或内部备注")
                if req.action=="REPLY" and _same_last_message(conn,row,"ADMIN",msg):
                    return no_store(_serialize(conn,row,internal=True))
                _entry(conn,row,"ADMIN",actor,"MESSAGE",msg,now,
                       visibility="INTERNAL" if req.action=="NOTE" else "PUBLIC")
                row = conn.execute("UPDATE support_cases SET updated_at=%s WHERE id=%s RETURNING *",(now,row["id"])).fetchone()
            return no_store(_serialize(conn,row,internal=True))

    @router.get("/h5/cases")
    def case_page(request: Request):
        return ui_page(request, "cases.html")

    @router.get("/h5/cases.js")
    def case_script():
        return FileResponse(Path(static)/"cases.js", media_type="application/javascript", headers=security_headers)

    app.include_router(router)

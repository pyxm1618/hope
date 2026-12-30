"""Stall inventory, one-time activation and reconciliation of the original WeChat registration."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from datetime import timedelta

from fastapi import HTTPException
from psycopg.errors import UniqueViolation

from . import agreements
from .admin import _gen_unguessable_suffix
from .auth import reserved_pilot_code
from .code_inventory_facts import INVENTORY_FACTS, INVENTORY_SCOPE


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _audit(conn, now, actor, event, code, reason="", *, actor_type="ADMIN", **meta):
    conn.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,
        metadata_json,created_at) VALUES (%s,%s,%s,'PROMO_CODE',%s,%s,%s::jsonb,%s)""",
        (actor_type,actor,event,code,reason,json.dumps(meta),now))


def _lock_code(conn, code):
    r = conn.execute("SELECT * FROM promo_codes WHERE code=%s FOR UPDATE", (code,)).fetchone()
    if not r:
        raise HTTPException(404, "推广码不存在")
    return r


def _retire(conn, code_id, now):
    conn.execute("""UPDATE code_activation_applications SET state='RETIRED'
        WHERE invite_id IN (SELECT id FROM code_activation_invites WHERE code_id=%s AND retired_at IS NULL)
          AND state IN ('PENDING','REGISTERING','UNKNOWN')""", (code_id,))
    conn.execute("UPDATE code_activation_invites SET retired_at=%s WHERE code_id=%s AND retired_at IS NULL",
                 (now,code_id))


def make_batch(pg, clock, *, request_id, name, location, prefix, count, actor):
    if not 1 <= count <= 100:
        raise HTTPException(422,"单批最多 100 张")
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        batch = conn.execute("""INSERT INTO code_batches(request_id,name,location,created_by,created_at)
            VALUES (%s,%s,%s,%s,%s) ON CONFLICT(request_id) DO NOTHING RETURNING id""",
            (request_id,name,location,actor,now)).fetchone()
        if batch:
            batch_id = batch["id"]
            for i in range(1,count+1):
                label = f"{prefix}{batch_id}-{i:03}"
                conn.execute("""INSERT INTO promo_codes(code,label,batch_name,inventory_batch_id,activation_token,
                    created_at,updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                    (f"{label}_{_gen_unguessable_suffix()}",label,name,batch_id,"retired_"+secrets.token_urlsafe(24),now,now))
            _audit(conn,now,actor,"CODE_BATCH_GENERATED",str(batch_id),count=count)
        else:
            batch_id = conn.execute("SELECT id FROM code_batches WHERE request_id=%s",(request_id,)).fetchone()["id"]
        rows = conn.execute("SELECT code,label FROM promo_codes WHERE inventory_batch_id=%s ORDER BY id",(batch_id,)).fetchall()
        return {"batch_id":batch_id,"items":rows}


def inventory(pg, clock, *, batch_id, offset, limit, state=None, code=None, vendor_id=None, batch=None):
    with pg.transaction("api") as conn:
        return conn.execute("""WITH inventory AS (SELECT p.code,p.label,p.batch_name,p.inventory_batch_id AS batch_id,
            p.delivered_at,p.delivery_name,p.delivery_note,p.inventory_version AS version,
            p.bound_at,p.paused_at,p.status,p.distributor_id,(p.expires_at IS NOT NULL AND p.expires_at<=%(now)s) AS expired,
            (SELECT CASE WHEN starts_with(i.token_digest,'pin:') THEN 'CODE' ELSE 'LEGACY' END
             FROM code_activation_invites i WHERE i.code_id=p.id AND i.retired_at IS NULL
               AND i.expires_at>%(now)s AND i.attempts<5) AS activation_kind,
            (SELECT a.id FROM code_activation_invites i JOIN code_activation_applications a ON a.invite_id=i.id
             WHERE i.code_id=p.id AND i.retired_at IS NULL AND a.state IN ('REGISTERING','UNKNOWN')
               AND a.registration_started_at IS NOT NULL AND a.registration_attempt>0 LIMIT 1) AS original_registration_id,
            CASE WHEN p.status='DISABLED' THEN 'DISABLED' WHEN p.paused_at IS NOT NULL THEN 'PAUSED'
                 WHEN p.status='BOUND' THEN 'BOUND' WHEN p.delivered_at IS NOT NULL THEN 'DELIVERED' ELSE 'CREATED' END AS stage,
            p.id, """ + INVENTORY_FACTS + """
            FROM promo_codes p LEFT JOIN distributors d ON d.id=p.distributor_id
            WHERE """ + INVENTORY_SCOPE + """)
            SELECT * FROM inventory WHERE (%(state)s::text IS NULL
              OR (%(state)s IN ('CREATED','DELIVERED','BOUND') AND stage=%(state)s)
              OR (%(state)s='EVER_DELIVERED' AND ever_delivered)
              OR (%(state)s='EVER_BOUND' AND ever_bound)
              OR (%(state)s='AVAILABLE' AND available)
              OR (%(state)s='PAUSED' AND paused)
              OR (%(state)s='DISABLED' AND disabled))
             ORDER BY id DESC LIMIT %(limit)s OFFSET %(offset)s""",
            {"batch_id":batch_id,"batch":batch,"code":code,"vendor_id":vendor_id,"state":state,"now":clock.now_utc(),"limit":limit,"offset":offset}).fetchall()


def _pin_digest(secret, code_id, value):
    # Short secrets are always keyed and scoped to one printed QR. Never send this digest to a client.
    return "pin:" + hmac.new(secret.encode(), f"stall:{code_id}:{value}".encode(), "sha256").hexdigest()


def _issue_pin(conn, c, secret, now):
    if not secret:
        raise ValueError("Activation code signing key required")
    if reserved_pilot_code(conn, c["inventory_batch_id"], c["label"]):
        raise HTTPException(409, "该码不可用于绑定")
    # Do not recycle a previous value for the same printed code, even after expiry.
    while True:
        value = _gen_unguessable_suffix(6)
        if value.isalpha() or value.isdigit():
            continue
        digest = _pin_digest(secret, c["id"], value)
        if not conn.execute("SELECT 1 FROM code_activation_invites WHERE token_digest=%s", (digest,)).fetchone():
            break
    _retire(conn, c["id"], now)
    expires = now + timedelta(minutes=15)
    if c["expires_at"]:
        expires = min(expires, c["expires_at"])
    conn.execute("""INSERT INTO code_activation_invites(code_id,generation,token_digest,expires_at)
        VALUES (%s,%s,%s,%s)""", (c["id"], c["inventory_version"]+1, digest, expires))
    return {"activation_code": value, "expires_at": expires, "server_now": now}


def change_code(pg, clock, *, code, version, action, actor, reason="", name="", note="", delivered_at=None,
                pause_scope=None, secret=None):
    if pause_scope is not None and (action != "pause" or pause_scope not in ("NEW_ORDERS_ONLY","HOLD_EXISTING")):
        raise HTTPException(400,"暂停范围仅适用于暂停操作")
    result = {"code":code,"version":version+1}
    with pg.transaction("api") as conn:
        c = _lock_code(conn,code)
        now = clock.now_utc()
        if c["inventory_version"] != version or c["status"] == "DISABLED":
            raise HTTPException(409, "状态已变化，请刷新；作废码不可恢复")
        if action in ("deliver","invite","activation-code"):
            if c["status"] != "UNBOUND" or c["paused_at"] or (c["expires_at"] and c["expires_at"] <= now):
                raise HTTPException(409, "该码不能登记交付或生成激活码")
            if conn.execute("""SELECT 1 FROM code_activation_applications a JOIN code_activation_invites i ON i.id=a.invite_id
                WHERE i.code_id=%s AND i.retired_at IS NULL AND a.state IN ('REGISTERING','UNKNOWN')""",(c["id"],)).fetchone():
                raise HTTPException(409, "请先核查当前微信登记，不可换人")
        if action == "deliver":
            if not name or not delivered_at or delivered_at.utcoffset() is None or delivered_at > now:
                raise HTTPException(400, "需要实际接收人和不晚于当前的交付时间")
            _retire(conn,c["id"],now)
            _audit(conn,now,actor,"CODE_DELIVERY_PREVIOUS",code,reason,name=c["delivery_name"],note=c["delivery_note"],
                   delivered_at=c["delivered_at"].isoformat() if c["delivered_at"] else None)
            conn.execute("""UPDATE promo_codes SET delivered_at=%s,delivery_name=%s,delivery_note=%s,
                delivery_operator=%s WHERE id=%s""",(delivered_at,name,note,actor,c["id"]))
        elif action == "activation-code":
            result.update(_issue_pin(conn, c, secret, now))
        elif action == "invite":
            # Legacy fixtures only. New HTTP requests cannot create private invitations.
            if not c["delivered_at"]:
                raise HTTPException(409,"请先登记实际交付")
            _retire(conn,c["id"],now)
            token = result["activation_token"] = secrets.token_urlsafe(32)
            conn.execute("""INSERT INTO code_activation_invites(code_id,generation,token_digest,expires_at)
                VALUES (%s,%s,%s,%s)""",(c["id"],version+1,_digest(token),now+timedelta(minutes=15)))
        elif action == "resume":
            if not (c["paused_at"] and reason) or (c["expires_at"] and c["expires_at"]<=now):
                raise HTTPException(409,"仅仍有效的暂停码可凭核验编号恢复")
            if c["status"] == "BOUND":
                d = conn.execute("SELECT * FROM distributors WHERE id=%s FOR UPDATE",(c["distributor_id"],)).fetchone()
                if not d or not d["identity_verified"] or not d["receiver_added"] or d["status"]!="ACTIVE":
                    raise HTTPException(409,"接收状态未通过核验")
            conn.execute("UPDATE promo_codes SET paused_at=NULL WHERE id=%s",(c["id"],))
        elif action in ("pause","revoke"):
            if not reason:
                raise HTTPException(400,"请填写处理原因")
            if pause_scope == "NEW_ORDERS_ONLY" and c["paused_at"] is not None:
                raise HTTPException(409,"当前已暂停，须先核验恢复才能选择仅暂停新订单")
            uncertain = conn.execute("""SELECT i.id FROM code_activation_invites i JOIN code_activation_applications a
                ON a.invite_id=i.id WHERE i.code_id=%s AND i.retired_at IS NULL AND a.state IN ('REGISTERING','UNKNOWN')""",
                (c["id"],)).fetchone()
            if uncertain and action == "revoke":
                raise HTTPException(409, "原收款登记仍在核对，请先核清原登记再作废")
            if uncertain:
                # End the public application window, but keep the original
                # identity and submitted registration available to the operator.
                conn.execute("UPDATE code_activation_invites SET expires_at=LEAST(expires_at,%s) WHERE id=%s",(now,uncertain["id"]))
                conn.execute("UPDATE code_activation_applications SET state='RETIRED' WHERE invite_id=%s AND state='PENDING'",(uncertain["id"],))
            else:
                _retire(conn,c["id"],now)
            conn.execute("""UPDATE promo_codes SET paused_at=COALESCE(paused_at,%s),
                status=CASE WHEN %s THEN 'DISABLED' ELSE status END,
                disabled_reason=CASE WHEN %s THEN %s ELSE disabled_reason END WHERE id=%s""",
                (now,action=="revoke",action=="revoke",reason,c["id"]))
            conn.execute("UPDATE promo_entitlements SET status='REVOKED',updated_at=%s WHERE promo_code_id=%s AND status='ACTIVE'",(now,c["id"]))
        else:
            raise ValueError(action)
        conn.execute("UPDATE promo_codes SET inventory_version=inventory_version+1,updated_at=%s WHERE id=%s",(now,c["id"]))
        details = {"pause_scope":pause_scope or "HOLD_EXISTING"} if action=="pause" else {}
        event = "CODE_ACTIVATION_ISSUED" if action == "activation-code" else "CODE_"+action.upper()
        _audit(conn,now,actor,event,code,reason,version=version+1,**details)
    return result


def _proof(secret, invite_id, short):
    return hmac.new(secret.encode(), f"hope-code:{invite_id}:{short}".encode(), "sha256").hexdigest()


def apply(pg, clock, *, token, user_id, secret):
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        found = conn.execute("""SELECT p.code FROM code_activation_invites i JOIN promo_codes p ON p.id=i.code_id
            WHERE i.token_digest=%s""",(_digest(token),)).fetchone()
        if not found:
            raise HTTPException(404,"邀请无效或已失效")
        c = _lock_code(conn,found["code"])
        inv = conn.execute("""SELECT * FROM code_activation_invites WHERE token_digest=%s AND retired_at IS NULL
            AND expires_at>%s AND attempts<5""",(_digest(token),now)).fetchone()
        if (not inv or not c["delivered_at"] or c["status"]!="UNBOUND" or c["paused_at"]
                or (c["expires_at"] and c["expires_at"]<=now)):
            raise HTTPException(404,"邀请无效或已失效")
        # Derive a stable display code so retrying never stores or changes plaintext.
        short = _proof(secret,inv["id"],f"applicant:{token}:{user_id}")[:10].upper()
        application = conn.execute("""INSERT INTO code_activation_applications(invite_id,user_id,short_digest,created_at)
            VALUES (%s,%s,%s,%s) ON CONFLICT(invite_id,user_id) DO NOTHING RETURNING id""",
            (inv["id"],user_id,_proof(secret,inv["id"],short),now)).fetchone()
        if application:
            agreements.record_acceptance(conn, now, user_id, "vendor-v3", "CODE_APPLICATION", application["id"], "invite")
        return {"code":c["code"],"short_code":short,"expires_at":inv["expires_at"],"server_now":now}


def confirm(pg, clock, gateway, *, code, version, short, actor, evidence, secret, original_registration_id=None):
    now = clock.now_utc()
    candidate = None
    try:
        with pg.transaction("api") as conn:
            c = _lock_code(conn,code)
            # Some historical/test inventory has an absolute deadline. It can
            # never be published after expiry. A previously dispatched receipt,
            # however, must remain reconcilable under the original identity.
            expired=bool(c["expires_at"] and c["expires_at"]<=now)
            if c["status"] != "UNBOUND" or (c["paused_at"] and not expired) or c["inventory_version"] != version:
                raise HTTPException(409,"码状态已变化")
            inv = conn.execute("""SELECT * FROM code_activation_invites WHERE code_id=%s AND retired_at IS NULL""",
                               (c["id"],)).fetchone()
            if not inv:
                raise HTTPException(409,"邀请已过期")
            if original_registration_id is None:
                if inv["token_digest"].startswith("pin:"):
                    raise HTTPException(409, "请由摊主扫码输入激活码")
                candidate = conn.execute("""SELECT a.*,u.openid FROM code_activation_applications a JOIN users u ON u.id=a.user_id
                    WHERE a.invite_id=%s AND a.short_digest=%s""",(inv["id"],_proof(secret,inv["id"],short))).fetchone()
            else:
                # Only the identity already sent to WeChat can be reconciled.
                candidate = conn.execute("""SELECT a.*,u.openid FROM code_activation_applications a JOIN users u ON u.id=a.user_id
                    WHERE a.invite_id=%s AND a.id=%s AND a.state IN ('UNKNOWN','REGISTERING')
                      AND a.registration_started_at IS NOT NULL AND a.registration_attempt>0
                      AND EXISTS (SELECT 1 FROM audit_events e WHERE
                        (e.actor_type='ADMIN' OR (e.actor_type='USER' AND e.actor_id=a.user_id::text))
                        AND e.resource_type='PROMO_CODE' AND e.resource_id=%s
                        AND e.event_type='CODE_RECEIVER_REGISTRATION_STARTED' AND length(btrim(e.reason))>=3
                        AND e.metadata_json->>'application'=a.id::text)""",(inv["id"],original_registration_id,code)).fetchone()
                if not candidate:
                    raise HTTPException(409,"找不到已发出的原收款登记，请刷新核实")
            if expired and (not candidate or candidate["state"] not in {"REGISTERING","UNKNOWN"}):
                raise HTTPException(409,"推广码已过期，不发起新登记")
            if not candidate:
                if inv["expires_at"]<=now or inv["attempts"]>=5:
                    raise HTTPException(409,"邀请已过期或已达到核对次数")
                conn.execute("UPDATE code_activation_invites SET attempts=attempts+1 WHERE id=%s",(inv["id"],))
                if inv["attempts"]==4 and not conn.execute("""SELECT 1 FROM code_activation_applications
                    WHERE invite_id=%s AND state IN ('REGISTERING','UNKNOWN')""",(inv["id"],)).fetchone():
                    _retire(conn,c["id"],now)
                _audit(conn,now,actor,"CODE_CONFIRM_REJECTED",code)
            else:
                initial = candidate["state"]=="PENDING"
                if initial and (inv["expires_at"]<=now or inv["attempts"]>=5):
                    raise HTTPException(409,"邀请已过期或已达到核对次数")
                if not initial and candidate["state"] not in ("REGISTERING","UNKNOWN"):
                    raise HTTPException(409,"申请已在处理")
                if candidate["state"]=="REGISTERING" and candidate["registration_started_at"] and (
                        candidate["registration_started_at"] + timedelta(minutes=2)>now):
                    raise HTTPException(409,"登记进行中，请两分钟后核对原关系")
                # UNKNOWN remains on the same identity. An operator may corroborate
                # the relation, then rerun the identical provider registration.
                attempt = _start_registration(conn, candidate, now, actor, code, evidence, "ADMIN")
    except UniqueViolation as exc:
        raise HTTPException(409,"另一登记正在处理") from exc

    if not candidate:
        raise HTTPException(400,"核对码不匹配")
    return _finish_registration(pg, clock, gateway, candidate, attempt, code, version, actor, evidence, "ADMIN")


def _start_registration(conn, candidate, now, actor, code, evidence, actor_type):
    # Take the unique in-flight slot first. If another registration just finished
    # while this UPDATE was waiting, the next SELECT must see its bound QR.
    attempt = conn.execute("""UPDATE code_activation_applications SET state='REGISTERING',
        registration_started_at=%s,registration_attempt=registration_attempt+1
        WHERE id=%s RETURNING registration_attempt""",(now,candidate["id"])).fetchone()["registration_attempt"]
    active = conn.execute("SELECT 1 FROM promo_codes WHERE distributor_openid=%s AND status='BOUND'",
                          (candidate["openid"],)).fetchone()
    if active:
        raise HTTPException(409,"该摊主已有未作废的推广码")
    distributor = conn.execute("SELECT status FROM distributors WHERE openid=%s FOR UPDATE",
                               (candidate["openid"],)).fetchone()
    if distributor and distributor["status"] != "ACTIVE":
        raise HTTPException(409,"当前摊主状态不允许登记接收关系")
    _audit(conn,now,actor,"CODE_RECEIVER_REGISTRATION_STARTED",code,evidence,application=candidate["id"],actor_type=actor_type)
    return attempt


def _finish_registration(pg, clock, gateway, candidate, attempt, code, version, actor, evidence, actor_type):
    try:
        res = gateway.add_profitsharing_receiver(openid=candidate["openid"])
        success = (res.http_status in (200,201) and res.data.get("account") == candidate["openid"]
                   and res.data.get("type") == "PERSONAL_OPENID"
                   and res.data.get("relation_type") == "DISTRIBUTOR")
    except Exception:
        # The gateway may have accepted the request. Preserve the original applicant and receipt.
        success = False
    with pg.transaction("api") as conn:
        c = _lock_code(conn,code)
        now = clock.now_utc()
        a = conn.execute("""SELECT a.state,a.registration_attempt,i.retired_at FROM code_activation_applications a
            JOIN code_activation_invites i ON i.id=a.invite_id WHERE a.id=%s""",(candidate["id"],)).fetchone()
        expired=bool(c["expires_at"] and c["expires_at"]<=now)
        if (not a or a["state"]!="REGISTERING" or a["registration_attempt"]!=attempt
                or a["retired_at"] or c["status"]!="UNBOUND" or (c["paused_at"] and not expired)
                or c["inventory_version"]!=version):
            _audit(conn,now,actor,"CODE_RECEIVER_RESULT_AFTER_CHANGE",code,
                   application=candidate["id"], verified_registration=success,actor_type=actor_type)
            return {"code":code,"state":"REVIEW"}
        if not success:
            conn.execute("UPDATE code_activation_applications SET state='UNKNOWN' WHERE id=%s",(candidate["id"],))
            _audit(conn,now,actor,"CODE_RECEIVER_REGISTRATION_UNKNOWN",code,application=candidate["id"],actor_type=actor_type)
            return {"code":code,"state":"UNKNOWN"}
        if expired:
            # Same previously consented recipient/relationship returned by the
            # provider, not a new sale or authorization. Retain the application
            # and its audit references, retire the expired invite and release
            # this seller's in-flight slot. Never bind/reactivate the old code.
            _audit(conn,now,actor,"CODE_EXPIRED_ORIGINAL_RECEIVER_CONFIRMED",code,evidence,
                   application=candidate["id"],registration_attempt=attempt,verified_registration=True,
                   actor_type=actor_type)
            _retire(conn,c["id"],now)
            return {"code":code,"state":"VERIFIED_EXPIRED","version":version}
        name = c["delivery_name"] or "摊位 " + (c["label"] or c["code"])
        d = conn.execute("""INSERT INTO distributors(user_id,openid,display_name,identity_verified,
            receiver_added,receiver_verified_at,created_at,updated_at) VALUES (%s,%s,%s,TRUE,TRUE,%s,%s,%s)
            ON CONFLICT(openid) DO UPDATE SET identity_verified=TRUE,receiver_added=TRUE,display_name=EXCLUDED.display_name,
            receiver_verified_at=EXCLUDED.receiver_verified_at,updated_at=EXCLUDED.updated_at
             WHERE distributors.status='ACTIVE' RETURNING id,status""",
            (candidate["user_id"],candidate["openid"],name,now,now,now)).fetchone()
        if not d:
            conn.execute("UPDATE code_activation_applications SET state='UNKNOWN' WHERE id=%s",(candidate["id"],))
            return {"code":code,"state":"REVIEW"}
        # Generating a code alone is not proof of handover. A successful first binding is.
        if not c["delivered_at"]:
            conn.execute("""UPDATE promo_codes SET delivered_at=%s,delivery_name=%s,
                delivery_operator='AUTO_BIND' WHERE id=%s AND delivered_at IS NULL""", (now,name,c["id"]))
            _audit(conn,now,actor,"CODE_DELIVERED_ON_BIND",code,actor_type=actor_type)
        conn.execute("""UPDATE promo_codes SET status='BOUND',distributor_id=%s,distributor_openid=%s,bound_at=%s,
            inventory_version=inventory_version+1,updated_at=%s WHERE id=%s""",
            (d["id"],candidate["openid"],now,now,c["id"]))
        conn.execute("UPDATE code_activation_applications SET state='BOUND' WHERE id=%s",(candidate["id"],))
        _retire(conn,c["id"],now)
        _audit(conn,now,actor,"CODE_BOUND",code,evidence,vendor_id=d["id"],actor_type=actor_type)
    return {"code":code,"state":"BOUND","version":version+1}


def applicant_status(pg, clock, *, token, user_id):
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        r = conn.execute("""SELECT a.state,i.retired_at,i.expires_at FROM code_activation_applications a
            JOIN code_activation_invites i ON i.id=a.invite_id
            WHERE i.token_digest=%s AND a.user_id=%s AND a.created_at>%s""",
            (_digest(token),user_id,now-timedelta(days=1))).fetchone()
    if not r:
        raise HTTPException(404,"没有这份申请")
    if r["state"]=="BOUND":
        return {"state":"BOUND"}
    if r["retired_at"] or r["state"]=="RETIRED" or (r["state"]=="PENDING" and r["expires_at"]<=now):
        return {"state":"EXPIRED"}
    return {"state":"PENDING" if r["state"]=="PENDING" else "REVIEW"}


def preview(pg, clock, *, token):
    """Only return the delivery name to authenticated callers."""
    now=clock.now_utc()
    with pg.transaction("api") as conn:
        r=conn.execute("""SELECT p.code,p.label,p.delivery_name,i.expires_at FROM code_activation_invites i
            JOIN promo_codes p ON p.id=i.code_id WHERE i.token_digest=%s AND i.retired_at IS NULL
              AND i.expires_at>%s AND i.attempts<5 AND p.status='UNBOUND' AND p.paused_at IS NULL
              AND p.delivered_at IS NOT NULL AND (p.expires_at IS NULL OR p.expires_at>%s)""",
            (_digest(token),now,now)).fetchone()
    if not r:
        raise HTTPException(404,"邀请无效或已经失效")
    return {**r, "server_now":now}


def _binding_state(conn, c, user_id, now):
    if (c["paused_at"] or c["status"] == "DISABLED" or (c["expires_at"] and c["expires_at"] <= now)
            or reserved_pilot_code(conn, c["inventory_batch_id"], c["label"])):
        raise HTTPException(409, "二维码已停用或失效，请联系管理员。")
    if c["status"] == "BOUND":
        owner = conn.execute("SELECT user_id FROM distributors WHERE id=%s", (c["distributor_id"],)).fetchone()
        if owner and owner["user_id"] == user_id:
            return "BOUND"
        raise HTTPException(409, "该编号已绑定，请重新扫码。")
    pending = conn.execute("""SELECT a.user_id,a.state,a.registration_started_at FROM code_activation_invites i
        JOIN code_activation_applications a ON a.invite_id=i.id
        WHERE i.code_id=%s AND i.retired_at IS NULL AND a.state IN ('REGISTERING','UNKNOWN')""",
        (c["id"],)).fetchone()
    if pending:
        if pending["user_id"] != user_id:
            raise HTTPException(409, "该编号正在绑定中。")
        if (pending["state"] == "REGISTERING" and pending["registration_started_at"]
                and pending["registration_started_at"] + timedelta(minutes=2) > now):
            return "REGISTERING"
        return "REVIEW"
    return "READY"


def binding_status(pg, clock, *, code, user_id):
    with pg.transaction("api") as conn:
        c = _lock_code(conn, code)
        state = _binding_state(conn, c, user_id, clock.now_utc())
        return {"state": state, "label": c["label"] or c["code"]}


def bind_stall(pg, clock, gateway, *, code, user_id, activation_code, secret):
    if not re.fullmatch(r"[a-zA-Z0-9]{6}", activation_code):
        raise HTTPException(422, "请输入 6 位数字或字母。")
    actor = str(user_id)
    evidence = "摊主本人同意推广协议并验证激活码"
    try:
        with pg.transaction("api") as conn:
            c = _lock_code(conn, code)
            now = clock.now_utc()
            state = _binding_state(conn, c, user_id, now)
            if state != "READY":
                return {"state": state}
            inv = conn.execute("""SELECT id,token_digest,attempts FROM code_activation_invites
                WHERE code_id=%s AND retired_at IS NULL AND generation=%s
                  AND starts_with(token_digest,'pin:') AND expires_at>%s AND attempts<5""",
                (c["id"], c["inventory_version"], now)).fetchone()
            if not inv:
                raise HTTPException(400, "激活码无效，请向管理员索要新激活码。")
            proof = _pin_digest(secret, c["id"], activation_code.upper())
            matched = hmac.compare_digest(proof, inv["token_digest"])
            if not matched:
                conn.execute("UPDATE code_activation_invites SET attempts=attempts+1 WHERE id=%s", (inv["id"],))
                if inv["attempts"] == 4:
                    _retire(conn, c["id"], now)
                _audit(conn, now, actor, "CODE_ACTIVATION_REJECTED", code, actor_type="USER")
            else:
                candidate = conn.execute("""WITH app AS (
                    INSERT INTO code_activation_applications(invite_id,user_id,short_digest,created_at)
                    VALUES (%s,%s,%s,%s) RETURNING id,user_id)
                    SELECT app.id,app.user_id,u.openid FROM app JOIN users u ON u.id=app.user_id""",
                    (inv["id"], user_id, _proof(secret, inv["id"], f"consent:{user_id}"), now)).fetchone()
                agreements.record_acceptance(conn, now, user_id, "vendor-v3", "CODE_APPLICATION", candidate["id"], "bind")
                attempt = _start_registration(conn, candidate, now, actor, code, evidence, "USER")
    except UniqueViolation as exc:
        raise HTTPException(409, "当前微信正在绑定其他编号。") from exc
    # Raise only after the failed-attempt counter commits.
    if not matched:
        if inv["attempts"] == 4:
            raise HTTPException(400, "输错次数已达上限，请向管理员索要新激活码。")
        raise HTTPException(400, "激活码不正确，请重新输入。")
    receipt = _finish_registration(pg, clock, gateway, candidate, attempt, code,
                                   c["inventory_version"], actor, evidence, "USER")
    return {"state": receipt["state"]}

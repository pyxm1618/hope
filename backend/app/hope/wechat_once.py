"""Browser authorization for one service notification. No follow or SMS consent."""
from datetime import timedelta
import hashlib
import re
import secrets
from urllib.parse import urlencode

from fastapi import HTTPException

CALLBACK = "/h5/wechat-reminder/callback"


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def start(service, user, eid):
    provider = service.provider
    uid = int(user["uid"])
    if not user.get("sid") or provider.cfg.wx_appid != user["appid"]:
        raise HTTPException(401, "请从原微信重新进入")
    nonce = secrets.token_hex(32)
    with service.pg.transaction() as conn:
        # Separate requests by account, including concurrent tabs on different orders.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"wechat-once:{uid}",))
        service._owner(conn, uid, eid)
        if not service._ready(conn):
            raise HTTPException(503, "微信提醒暂未开放")
        if conn.execute("""SELECT 1 FROM wechat_unlock_reminders WHERE user_id=%s
                        AND experience_id=%s AND status<>'CANCELLED'""", (uid, eid)).fetchone():
            raise HTTPException(409, "这笔提醒已有记录，请重新核对")
        row = conn.execute("""SELECT scene FROM wechat_once_requests
            WHERE user_id=%s AND experience_id=%s FOR UPDATE""", (uid, eid)).fetchone()
        if not row:
            row = conn.execute("""SELECT candidate AS scene FROM generate_series(0,10000) AS candidate
                WHERE NOT EXISTS (SELECT 1 FROM wechat_once_requests r
                    WHERE r.user_id=%s AND r.scene=candidate) ORDER BY candidate LIMIT 1""",
                (uid,)).fetchone()
        if not row:
            raise HTTPException(409, "当前微信没有可用的提醒名额")
        conn.execute("""INSERT INTO wechat_once_requests
            (user_id,experience_id,scene,profile,session_hash,reserved_hash,expires_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(user_id,experience_id) DO UPDATE
            SET profile=excluded.profile,session_hash=excluded.session_hash,
                reserved_hash=excluded.reserved_hash,expires_at=excluded.expires_at,
                result_hash=NULL,result=NULL""",
            (uid, eid, row["scene"], provider.key, digest(user["sid"]), digest(nonce),
             service.clock.now_utc() + timedelta(minutes=5)))
    query = urlencode({"action": "get_confirm", "appid": user["appid"], "scene": row["scene"],
                       "template_id": provider.profile["template_id"], "reserved": nonce,
                       "redirect_url": provider.cfg.public_base_url.rstrip("/") + CALLBACK})
    return {"status": "REQUIRES_CONFIRMATION",
            "authorization_url": "https://mp.weixin.qq.com/mp/subscribemsg?" + query + "#wechat_redirect"}


def finish(service, user, params):
    """Only a current session can consume its own nonce. Never trust a displayed URL as a receipt."""
    nonce = params.get("reserved", "")
    if not service.one_time or not user.get("sid") or not re.fullmatch("[a-f0-9]{64}", nonce):
        return None
    uid = int(user["uid"])
    with service.pg.transaction() as conn:
        row = conn.execute("""UPDATE wechat_once_requests SET reserved_hash=NULL
            WHERE user_id=%s AND session_hash=%s AND reserved_hash=%s
            RETURNING experience_id,scene,profile,expires_at""",
            (uid, digest(user["sid"]), digest(nonce))).fetchone()
        if not row:
            return None
        provider = service.provider
        action = params.get("action")
        if (row["expires_at"] <= service.clock.now_utc() or row["profile"] != provider.key
                or user["appid"] != provider.cfg.wx_appid
                or any(len(params.getlist(key)) != 1 for key in params)
                or params.get("template_id") != provider.profile["template_id"]
                or params.get("scene") != str(row["scene"])
                or action not in ("confirm", "cancel")
                or (action == "confirm" and not params.get("openid"))
                or ("openid" in params and params["openid"] != user["openid"])):
            return None
        eid = row["experience_id"]
        outcome = "DECLINED"
        if action == "confirm":
            if not service._ready(conn):
                return None
            try:
                day = service._owner(conn, uid, eid)["unlock_date"]
            except HTTPException:
                return None
            now = service.clock.now_utc()
            activated = conn.execute("""INSERT INTO wechat_unlock_reminders
                (user_id,experience_id,scene,unlock_date,profile,consent_at,updated_at,status)
                VALUES (%s,%s,%s,%s,%s,%s,%s,'ACTIVE')
                ON CONFLICT(user_id,experience_id) DO UPDATE SET status='ACTIVE',
                    scene=excluded.scene,profile=excluded.profile,consent_at=excluded.consent_at,
                    authorization_instance=gen_random_uuid(),token_retries=0,
                    cancelled_at=NULL,next_check_at=NULL,updated_at=excluded.updated_at
                WHERE wechat_unlock_reminders.status='CANCELLED' RETURNING user_id""",
                (uid, eid, row["scene"], day, provider.key, now, now)).fetchone()
            if not activated:
                return None
            outcome = "CONFIRMED"
        receipt = secrets.token_hex(24)
        conn.execute("""UPDATE wechat_once_requests SET result=%s,result_hash=%s,expires_at=%s
                     WHERE user_id=%s AND experience_id=%s""",
                     (outcome, digest(receipt), service.clock.now_utc()+timedelta(minutes=2), uid, eid))
        return receipt


def result(service, user, receipt):
    if not user.get("sid") or not re.fullmatch("[a-f0-9]{48}", receipt):
        return {"status": "UNCONFIRMED"}
    with service.pg.transaction() as conn:
        row = conn.execute("""UPDATE wechat_once_requests SET result_hash=NULL
            WHERE result_hash=%s AND session_hash=%s AND user_id=%s AND expires_at>%s
            RETURNING result,experience_id,profile""",
            (digest(receipt), digest(user["sid"]), user["uid"], service.clock.now_utc())).fetchone()
        if row and row["result"] == "DECLINED":
            return {"status": "DECLINED"}
        if row and service.one_time and row["profile"] == service.provider.key and conn.execute(
            """SELECT 1 FROM wechat_unlock_reminders WHERE user_id=%s AND experience_id=%s
               AND profile=%s AND status='ACTIVE' AND scene IS NOT NULL""",
            (user["uid"], row["experience_id"], row["profile"])).fetchone():
            return {"status": "CONFIRMED"}
        return {"status": "UNCONFIRMED"}

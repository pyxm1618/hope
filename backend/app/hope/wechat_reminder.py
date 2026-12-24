"""Opt-in service-account template reminders. No OAuth consent inference or SMS fallback."""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import timedelta
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

from .clock import anniversary
from .experiences import require_participant_experience
from .sms import _user_has_unlockable_content

logger = logging.getLogger("hope.wechat_reminder")


class ChannelUnavailable(Exception):
    """No upstream response text, bearer credential or user identifier leaves this boundary."""


def approved_profile(cfg):
    if not cfg.wx_unlock_profile or cfg.mock_mode:
        return None
    try:
        profile = json.loads(cfg.wx_unlock_profile)
        origin = urlsplit(cfg.public_base_url)
        if not isinstance(profile, dict) or not (
            profile.get("approved_for_unlock") is True and profile.get("send_permission_verified") is True
            and profile.get("account") == "元漫科技" and profile.get("appid") == cfg.wx_appid
            and cfg.wx_appid and cfg.base.wx_appsecret and origin.scheme == "https" and origin.hostname
            and not origin.username and not origin.password and origin.path in ("", "/")
            and not origin.query and not origin.fragment
        ):
            raise ValueError
        if not all(isinstance(profile.get(k), str) and profile[k].strip()
                   for k in ("template_id", "title", "content")):
            raise ValueError
        if profile.get("mode") == "one_time":
            if (profile["title"] != "订阅模板消息" or profile["content"].strip() != "{{content.DATA}}"
                    or not re.fullmatch("[a-zA-Z0-9_-]+", profile["template_id"]) or "fields" in profile):
                raise ValueError
            return profile
        if profile.get("mode", "ordinary") != "ordinary":
            raise ValueError
        fields = profile.get("fields")
        keys = re.findall(r"\{\{([A-Za-z0-9_]+)\.DATA\}\}", profile["content"])
        if (not isinstance(fields, dict) or not keys or set(keys) != set(fields)
                or len(keys) != profile["content"].count("{{")
                or not all(source in ("date", "time", "product") for source in fields.values())
                or not {"date", "time"}.intersection(fields.values())):
            raise ValueError
    except ValueError:
        logger.warning("WX_UNLOCK_PROFILE_DISABLED")
        return None
    return profile


def profile_fingerprint(cfg,profile):
    return hashlib.sha256(json.dumps([profile,cfg.public_base_url],sort_keys=True).encode()).hexdigest()


class TemplateProvider:
    """One non-forcing stable-token cache per process. No transport retries."""
    def __init__(self, cfg, profile, *, transport=None):
        if cfg.mock_mode or not profile or profile != approved_profile(cfg):
            raise ValueError("Invalid WeChat reminder profile")
        self.cfg, self.profile, self.transport = cfg, profile, transport
        self.key = profile_fingerprint(cfg,profile)
        self.template_lock = Lock()
        self.template_expires = self.template_retry = 0.0
        self.lock = Lock()
        self.token = ""
        self.expires = 0.0
        self.permission_denied = False

    def _request(self, path, params=None, body=None):
        try:
            with httpx.Client(timeout=4, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                response = client.request("POST" if body is not None else "GET",
                                          "https://api.weixin.qq.com/cgi-bin/" + path,
                                          params=params, json=body)
            if response.status_code != 200:
                raise ChannelUnavailable
            result = response.json()
            if not isinstance(result, dict):
                raise ChannelUnavailable
            return result
        except (httpx.HTTPError, ValueError):
            raise ChannelUnavailable from None

    def _token(self):
        with self.lock:
            now = monotonic()
            if now >= self.expires:
                reply = self._request("stable_token", body={
                    "grant_type": "client_credential", "appid": self.cfg.wx_appid,
                    "secret": self.cfg.base.wx_appsecret, "force_refresh": False,
                })
                token, ttl = reply.get("access_token"), reply.get("expires_in")
                if (reply.get("errcode", 0) != 0 or not isinstance(token, str) or not token
                        or type(ttl) is not int or not 120 < ttl <= 7200):
                    raise ChannelUnavailable
                self.token, self.expires = token, now + ttl - 120
            return self.token

    def _token_rejected(self, token):
        with self.lock:
            if self.token == token:
                self.expires = 0
        return "TOKEN_REJECTED", None

    def verify_template(self):
        # A single bounded cache per process. No following or consent is cached.
        with self.template_lock:
            if self.permission_denied:
                raise ChannelUnavailable
            now = monotonic()
            if now < self.template_expires:
                return
            if now < self.template_retry:
                raise ChannelUnavailable
            self.template_retry = now + 60
            self._verify_template()
            self.template_expires = now + 600

    def _verify_template(self):
        reply = self._request("template/get_all_private_template", {"access_token": self._token()})
        items = reply.get("template_list")
        if (reply.get("errcode", 0) != 0 or not isinstance(items, list)
                or not any(isinstance(item, dict) and all(item.get(k) == self.profile[k]
                           for k in ("template_id", "title", "content")) for item in items)):
            raise ChannelUnavailable

    def follows(self, openid):
        reply = self._request("user/info", {"access_token": self._token(), "openid": openid, "lang": "zh_CN"})
        flag = reply.get("subscribe")
        if (reply.get("errcode", 0) != 0 or type(flag) is not int or flag not in (0, 1)
                or (flag and reply.get("openid") != openid)):
            raise ChannelUnavailable
        return flag == 1

    def send_once(self, openid, scene, *, annual):
        if type(scene) is not int or not 0 <= scene <= 10000:
            return "FAILED", None
        question = "一年前的心愿，后来实现了吗？" if annual else "当时许下的心愿，后来实现了吗？"
        token = self._token()
        reply = self._request("message/template/subscribe", {"access_token": token}, {
            "touser": openid, "template_id": self.profile["template_id"], "scene": str(scene),
            "url": self.cfg.public_base_url.rstrip("/") + "/h5", "title": "时光存折开封提醒",
            "data": {"content": {"value": question + "你的时光存折今天可以开封了。点这里，用原微信打开「我的存折」。"}},
        })
        code = reply.get("errcode")
        if type(code) is int and code == 0 and reply.get("errmsg") == "ok":
            return "ACCEPTED", None
        if code in (40014,42001):
            return self._token_rejected(token)
        if code == 48001:
            self.permission_denied = True
        return ("FAILED" if type(code) is int and code > 0 else "UNKNOWN"), None

    def send(self, openid, day):
        values = {"date": day.isoformat(), "time": day.isoformat() + " 00:00", "product": "时光存折"}
        token = self._token()
        result = self._request("message/template/send", {"access_token": token}, {
            "touser": openid, "template_id": self.profile["template_id"],
            "url": self.cfg.public_base_url.rstrip("/") + "/h5",
            "data": {name: {"value": values[source]} for name, source in self.profile["fields"].items()},
        })
        code, msgid = result.get("errcode"), result.get("msgid")
        if code in (40014,42001):
            return self._token_rejected(token)
        if code == 48001:
            self.permission_denied = True
        if type(code) is int and code > 0:
            return "FAILED", None
        if type(code) is int and code == 0 and re.fullmatch(r"[1-9][0-9]{0,31}", str(msgid)):
            return "ACCEPTED", str(msgid)
        return "UNKNOWN", None


class WechatReminders:
    def __init__(self, pg, cfg, clock):
        self.pg, self.cfg, self.clock = pg, cfg, clock
        profile = approved_profile(cfg)
        self.provider = TemplateProvider(cfg, profile) if profile else None

    @property
    def one_time(self):
        return bool(self.provider and self.provider.profile.get("mode") == "one_time")

    def _owner(self, conn, uid, eid):
        exp = require_participant_experience(conn, eid, uid)
        if exp["unlock_date"] <= self.clock.today_bj() or not _user_has_unlockable_content(conn, eid, uid):
            raise HTTPException(409, "当前没有待开封的内容")
        return exp

    def _ready(self, conn):
        return bool(self.provider and conn.execute(
            "SELECT 1 FROM wechat_reminder_workers WHERE profile=%s AND verified_at BETWEEN %s AND %s",
            (self.provider.key, self.clock.now_utc() - timedelta(minutes=3),
             self.clock.now_utc() + timedelta(seconds=5))).fetchone())

    def inspect(self, uid, eid, openid):
        with self.pg.transaction() as conn:
            self._owner(conn, uid, eid)
            row = conn.execute("SELECT status,profile,scene FROM wechat_unlock_reminders WHERE user_id=%s AND experience_id=%s",
                               (uid, eid)).fetchone()
            ready = self._ready(conn) and conn.execute("""
                SELECT has_table_privilege('wechat_reminder_receipts','INSERT') AND has_sequence_privilege(pg_get_serial_sequence('wechat_reminder_receipts','id'),'USAGE') AND
                has_table_privilege('wechat_unlock_reminders','INSERT') AND
                       has_table_privilege('wechat_unlock_reminders','UPDATE') AS writable
            """).fetchone()["writable"]
            if ready and self.one_time:
                ready = conn.execute("""SELECT has_table_privilege('wechat_once_requests','SELECT') AND
                    has_table_privilege('wechat_once_requests','INSERT') AND
                    has_table_privilege('wechat_once_requests','UPDATE') AS writable""").fetchone()["writable"]
        follows = None
        if self.provider:
            try:
                if not self.one_time:
                    follows = self.provider.follows(openid)
                if ready:
                    self.provider.verify_template()
            except ChannelUnavailable:
                ready = False
        active = bool(row and row["status"] == "ACTIVE")
        once = self.one_time or (active and row["scene"] is not None)
        return {**({"mode": "one_time"} if once else {}),
                "status": row["status"] if row else "OFF", "following": follows,
                "available": ready and (not active or row["profile"] == self.provider.key)}

    def enable(self, uid, eid, openid):
        state = self.inspect(uid, eid, openid)
        if not state["available"]:
            raise HTTPException(503, "微信提醒暂不可用，请保存回访凭证")
        if self.one_time:
            raise HTTPException(409, "请在微信确认本次提醒")
        if not state["following"]:
            raise HTTPException(409, "请先在微信关注服务号「元漫科技」，再回来核对")
        with self.pg.transaction() as conn:
            day = self._owner(conn, uid, eid)["unlock_date"]
            if not self._ready(conn):
                raise HTTPException(503, "微信提醒暂不可用")
            now = self.clock.now_utc()
            row = conn.execute("""INSERT INTO wechat_unlock_reminders
                (user_id,experience_id,unlock_date,profile,consent_at,updated_at,status)
                VALUES(%s,%s,%s,%s,%s,%s,'ACTIVE') ON CONFLICT(user_id,experience_id)
                DO UPDATE SET status='ACTIVE',scene=NULL,cancelled_at=NULL,next_check_at=NULL,token_retries=0,authorization_instance=gen_random_uuid(),profile=excluded.profile,
                    consent_at=excluded.consent_at,updated_at=excluded.updated_at
                WHERE wechat_unlock_reminders.status='CANCELLED' RETURNING status""",
                (uid, eid, day, self.provider.key, now, now)).fetchone()
            if not row and not conn.execute("""SELECT 1 FROM wechat_unlock_reminders
                    WHERE user_id=%s AND experience_id=%s AND status='ACTIVE' AND profile=%s""",
                    (uid, eid, self.provider.key)).fetchone():
                raise HTTPException(409, "提醒状态已变化，请重新查看")
        return {"status": "ACTIVE"}

    def cancel(self, uid, eid):
        now = self.clock.now_utc()
        with self.pg.transaction() as conn:
            row = conn.execute("""UPDATE wechat_unlock_reminders SET status='CANCELLED',
                cancelled_at=COALESCE(cancelled_at,%s),updated_at=%s
                WHERE user_id=%s AND experience_id=%s AND status IN ('ACTIVE','CANCELLED') RETURNING status""",
                (now, now, uid, eid)).fetchone()
            if not row:
                raise HTTPException(409, "没有可取消的微信提醒，已开始发送的消息不能撤回")
        return {"status": "CANCELLED"}

    def heartbeat(self):
        self.provider.verify_template()
        with self.pg.transaction("worker") as conn:
            permissions = conn.execute("""SELECT
                has_table_privilege('wechat_reminder_receipts','INSERT') AND has_sequence_privilege(pg_get_serial_sequence('wechat_reminder_receipts','id'),'USAGE') AND
                has_table_privilege('wechat_unlock_reminders','SELECT') AND
                has_table_privilege('wechat_unlock_reminders','UPDATE') AND
                has_column_privilege('users','id','SELECT') AND
                has_column_privilege('users','appid','SELECT') AND
                has_column_privilege('users','openid','SELECT') AS ready""").fetchone()
            if not permissions["ready"]:
                raise ChannelUnavailable
            conn.execute("""INSERT INTO wechat_reminder_workers(profile,verified_at) VALUES(%s,%s)
                ON CONFLICT(profile) DO UPDATE SET verified_at=excluded.verified_at""",
                (self.provider.key, self.clock.now_utc()))

    def _claim_preflight(self):
        # The user can still cancel during read-only WeChat checks. A lost
        # preflight has no outgoing message and may be reclaimed in two minutes.
        now = self.clock.now_utc()
        with self.pg.transaction("worker") as conn:
            conn.execute("""UPDATE wechat_unlock_reminders SET status='UNKNOWN',updated_at=%s,
                reason='INTERRUPTED' WHERE status='SENDING' AND started_at<%s""",
                (now, now - timedelta(minutes=5)))
            row = conn.execute("""SELECT r.*,u.openid,u.appid,e.paid_at,e.unlock_date AS actual_day
                FROM wechat_unlock_reminders r JOIN users u ON u.id=r.user_id
                JOIN experiences e ON e.id=r.experience_id
                WHERE r.status='ACTIVE' AND r.unlock_date<=%s AND r.profile=%s
                AND (r.next_check_at IS NULL OR r.next_check_at<=%s)
                ORDER BY r.unlock_date DESC,r.consent_at LIMIT 1 FOR UPDATE OF r SKIP LOCKED""",
                (self.clock.today_bj(), self.provider.key, now)).fetchone()
            if row:
                row["next_check_at"] = now + timedelta(minutes=2)
                conn.execute("""UPDATE wechat_unlock_reminders SET next_check_at=%s
                    WHERE user_id=%s AND experience_id=%s""",
                    (row["next_check_at"], row["user_id"], row["experience_id"]))
            return row

    def _begin_send(self, row, followed):
        uid, eid = row["user_id"], row["experience_id"]
        with self.pg.transaction("worker") as conn:
            current = conn.execute("""SELECT 1 FROM wechat_unlock_reminders
                WHERE user_id=%s AND experience_id=%s AND status='ACTIVE'
                  AND next_check_at=%s AND profile=%s AND authorization_instance=%s FOR UPDATE""",
                (uid, eid, row["next_check_at"], self.provider.key,row["authorization_instance"])).fetchone()
            if not current:
                return False
            now = self.clock.now_utc()
            eligible = (row["unlock_date"] == row["actual_day"] == self.clock.today_bj()
                        and row["appid"] == self.cfg.wx_appid and _user_has_unlockable_content(conn, eid, uid))
            status = "EXPIRED" if not eligible else "SENDING" if followed else "FAILED"
            conn.execute("""UPDATE wechat_unlock_reminders SET status=%s,started_at=%s,updated_at=%s,reason=%s
                         WHERE user_id=%s AND experience_id=%s""",
                         (status, now if status == "SENDING" else None, now,
                          "NOT_FOLLOWING" if status == "FAILED" else None, uid, eid))
            return status == "SENDING"

    def dispatch_one(self):
        if not self.provider or getattr(self.provider, "permission_denied", False):
            return False
        row = self._claim_preflight()
        if not row:
            return False
        try:
            follows = False
            if row["unlock_date"] == self.clock.today_bj() and row["appid"] == self.cfg.wx_appid:
                self.provider.verify_template()
                follows = self.one_time or self.provider.follows(row["openid"])
        except ChannelUnavailable:
            logger.warning("WX_REMINDER_PREFLIGHT_DELAYED")
            return False
        if not self._begin_send(row, follows):
            return True
        # The SENDING transaction is durable before network I/O. Even a crash
        # immediately after this point must never reopen a second send.
        try:
            if self.one_time:
                status, msgid = self.provider.send_once(
                    row["openid"], row["scene"], annual=anniversary(row["paid_at"]) == row["unlock_date"])
            else:
                status, msgid = self.provider.send(row["openid"], row["unlock_date"])
        except ChannelUnavailable:
            status, msgid = "UNKNOWN", None
        if status=="TOKEN_REJECTED":
            # Only documented explicit nonacceptance enters this path. A new
            # claim must recheck ownership, original authorization and local day.
            now=self.clock.now_utc()
            with self.pg.transaction("worker") as conn:
                repeat=(row["token_retries"]==0 and row["unlock_date"]==self.clock.today_bj())
                conn.execute("""UPDATE wechat_unlock_reminders SET status=%s,token_retries=1,
                    next_check_at=%s,reason=%s,updated_at=%s WHERE user_id=%s AND experience_id=%s
                    AND authorization_instance=%s AND status='SENDING'""",
                    ("ACTIVE" if repeat else "FAILED",now+timedelta(seconds=5),"TOKEN_RETRY" if repeat else "REJECTED",
                     now,row["user_id"],row["experience_id"],row["authorization_instance"]))
            return True
        reason = {"ACCEPTED": None, "FAILED": "REJECTED", "UNKNOWN": "UNCONFIRMED"}[status]
        with self.pg.transaction("worker") as conn:
            if getattr(self.provider, "permission_denied", False):
                conn.execute("UPDATE wechat_reminder_workers SET verified_at='-infinity' WHERE profile=%s",
                             (self.provider.key,))
            conn.execute("""UPDATE wechat_unlock_reminders SET status=%s,msgid=%s,reason=%s,updated_at=%s
                WHERE user_id=%s AND experience_id=%s AND status='SENDING' AND authorization_instance=%s""",
                (status, msgid, reason, self.clock.now_utc(), row["user_id"], row["experience_id"],row['authorization_instance']))
        return True

#!/usr/bin/env python3
"""Recovery-only: verify an offline signed receipt manifest and apply it to an isolated clone."""
from __future__ import annotations

import argparse
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

# Never import credentials or settings from a checkout .env in this isolated tool.
os.environ["HOPE_SKIP_DOTENV"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.hope.experiences import delete_own_private_content_in_tx

MAX_BYTES = 2_000_000
ID = Annotated[int, Field(strict=True,gt=0, le=2**63-1)]
NAME = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")]


class Refusal(ValueError):
    pass


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    confirmed_at: AwareDatetime
    action: Literal["REVOKE_INVITE", "DELETE_OWN", "CANCEL_SMS","WECHAT_STOP","DELETE_EXPERIENCE"]
    wx_grant: UUID | None = None
    wx_profile: Annotated[str,Field(pattern=r"^[a-f0-9]{64}$")] | None = None
    wx_consent: AwareDatetime | None = None
    wx_scene: Annotated[int,Field(strict=True,ge=0,le=10000000)] | None = None
    wx_result: Literal["CANCELLED","SENDING","ACCEPTED","FAILED","UNKNOWN","EXPIRED"] | None = None
    wx_msgid: Annotated[str,Field(min_length=1,max_length=128)] | None = None
    request_created_at: AwareDatetime | None = None
    user_id: ID
    user_created_at: AwareDatetime
    target_id: ID | None = None
    target_created_at: AwareDatetime | None = None
    target_version: ID | None = None
    deletion_receipt: Annotated[str, Field(pattern=r"^DEL[0-9]{14}[A-F0-9]{8}$")] | None = None


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1]
    scope: Literal["hope-privacy-recovery"]
    backup_id: NAME
    backup_at: AwareDatetime
    through: AwareDatetime
    realm: Annotated[str, Field(pattern=r"^h5\|[A-Za-z0-9_]+\|[A-Za-z0-9_]+\|(mock|live)$", max_length=140)]
    events: Annotated[list[Event], Field(max_length=5000)]


def positive_manifest(raw: bytes, signature: bytes, pem: bytes) -> Manifest:
    if not raw or len(raw)>MAX_BYTES or len(signature)!=64 or len(pem)>4096:
        raise Refusal("清单或签名大小无效")
    try:
        key=load_pem_public_key(pem)
        if not isinstance(key,Ed25519PublicKey):
            raise Refusal("签名公钥不是 Ed25519")
        key.verify(signature,raw)
    except (ValueError,TypeError,InvalidSignature):
        raise Refusal("清单签名验证失败") from None
    try:
        doc=Manifest.model_validate_json(raw)
    except ValidationError:
        raise Refusal("清单字段或格式无效") from None
    if doc.backup_at > doc.through:
        raise Refusal("清单时间窗口无效")
    seen=set()
    prev=doc.backup_at
    for event in doc.events:
        if not (doc.backup_at<event.confirmed_at<=doc.through) or event.confirmed_at<prev or event.event_id in seen:
            raise Refusal("事件乱序、重复或超出清单范围")
        if event.user_created_at>event.confirmed_at:
            raise Refusal("用户标记晚于确认时间")
        target=(event.target_id,event.target_created_at,event.target_version)
        wx=(event.wx_grant,event.wx_profile,event.wx_consent,event.wx_scene,event.wx_result,event.wx_msgid)
        if event.action!="WECHAT_STOP" and any(v is not None for v in wx): raise Refusal("微信字段与操作不匹配")
        if event.action!="DELETE_EXPERIENCE" and event.request_created_at is not None:raise Refusal("删除字段与操作不匹配")
        if event.action in ("WECHAT_STOP","DELETE_EXPERIENCE"):
            if not event.target_id or not event.target_created_at or event.target_created_at>event.confirmed_at or event.target_version is not None:
                raise Refusal("须绑定原体验的身份与创建时刻")
            if event.action=="WECHAT_STOP":
                if (not all((event.wx_grant,event.wx_profile,event.wx_consent,event.wx_result)) or
                    not event.target_created_at<=event.wx_consent<=event.confirmed_at or event.deletion_receipt or
                    ((event.wx_result=="ACCEPTED" and event.wx_scene is None)!=bool(event.wx_msgid))):
                    raise Refusal("微信回执缺少授权实例或发送证据")
            elif not event.deletion_receipt or not event.request_created_at or not event.target_created_at<=event.request_created_at<=event.confirmed_at:
                raise Refusal("按笔删除须绑定原申请和确认时间")
        elif event.action=="DELETE_OWN":
            if any(v is not None for v in target) or event.deletion_receipt is None:
                raise Refusal("删除必须使用原确认回执")
        elif any(v is None for v in target) or event.deletion_receipt is not None or event.target_created_at>event.confirmed_at:
            raise Refusal("撤回和退订必须绑定资源版本")
        prev=event.confirmed_at
        seen.add(event.event_id)
    return doc


def check_isolated_dsn(dsn: str) -> str:
    try:
        parts=conninfo_to_dict(dsn)
    except psycopg.Error:
        raise Refusal("恢复连接配置无效") from None
    if (parts.keys()-{"host","port","dbname","user","password","sslmode","connect_timeout"}
            or parts.get("host") not in {"127.0.0.1","::1"}
            or not re.fullmatch(r"hope_restore_[a-z0-9_]{1,49}",parts.get("dbname",""))
            or not parts.get("user") or not parts.get("port","").isdigit()
            or not 1<=int(parts["port"])<=65535):
        raise Refusal("只允许显式指定回环地址、端口和 hope_restore_* 隔离库")
    return dsn


def _apply(c, doc: Manifest, e: Event, manifest_hash: str) -> str:
    previous=c.execute("SELECT manifest_hash,backup_id,action,confirmed_at FROM privacy_recovery_replayed WHERE event_id=%s",
                       (e.event_id,)).fetchone()
    if previous:
        if (previous["manifest_hash"],previous["backup_id"],previous["action"],previous["confirmed_at"]) != (
                manifest_hash,doc.backup_id,e.action,e.confirmed_at):
            raise Refusal("事件编号与已回放事实不一致")
        return "already_applied"
    outcome="already_effective"
    _,appid,_,env=doc.realm.split("|")
    u=c.execute("SELECT created_at,appid,env_mode FROM users WHERE id=%s FOR UPDATE",(e.user_id,)).fetchone()
    if u is None:
        if e.user_created_at<=doc.backup_at:
            raise Refusal("备份中缺少预期用户")
        outcome="absent_after_backup"
    elif (u["created_at"],u["appid"],u["env_mode"]) != (e.user_created_at,appid,env):
        raise Refusal("用户身份或所属应用不匹配")
    elif e.action=="DELETE_OWN":
        receipt=c.execute("SELECT user_id,scope,status FROM deletion_requests WHERE request_no=%s",(e.deletion_receipt,)).fetchone()
        if receipt:
            if (receipt["user_id"],receipt["scope"],receipt["status"]) != (e.user_id,"OWN_PRIVATE_CONTENT","COMPLETED"):
                raise Refusal("原删除回执冲突")
        else:
            # Version 1 receipts authorize an account-wide legacy operation only.
            # Fail closed on mixed accounts instead of erasing another contract.
            mixed = c.execute("""SELECT 1 FROM experiences e JOIN orders o ON o.id=e.order_id
                WHERE o.product_version IS DISTINCT FROM 1 AND (e.buyer_user_id=%s OR EXISTS (
                    SELECT 1 FROM seats s WHERE s.experience_id=e.id AND s.holder_user_id=%s))
                LIMIT 1""", (e.user_id, e.user_id)).fetchone()
            if mixed:
                raise Refusal("旧删除事件涉及新版体验，须按笔核对，拒绝整户回放")
            newer=c.execute("""SELECT EXISTS(SELECT 1 FROM wish_drafts WHERE owner_user_id=%s AND updated_at>%s)
                 OR EXISTS(SELECT 1 FROM sealed_wishes WHERE owner_user_id=%s AND sealed_at>%s)
                 OR EXISTS(SELECT 1 FROM wish_openings WHERE owner_user_id=%s AND updated_at>%s)
                 OR EXISTS(SELECT 1 FROM wish_outcomes WHERE owner_user_id=%s AND updated_at>%s)
                 OR EXISTS(SELECT 1 FROM sms_subscriptions WHERE user_id=%s AND consented_at>%s)
                 OR EXISTS(SELECT 1 FROM wechat_unlock_reminders WHERE user_id=%s AND status='ACTIVE' AND consent_at>%s) AS found""",
                 (e.user_id,e.confirmed_at)*6).fetchone()["found"]
            if newer:
                raise Refusal("存在事件确认后产生的私密数据，拒绝扩大删除范围")
            delete_own_private_content_in_tx(c,now=e.confirmed_at,user_id=e.user_id,req_no=e.deletion_receipt)
            outcome="applied"
    elif e.action in ("DELETE_EXPERIENCE","WECHAT_STOP"):
        x=c.execute("SELECT created_at FROM experiences WHERE id=%s",(e.target_id,)).fetchone()
        if not x and e.target_created_at>doc.backup_at:
            outcome="absent_after_backup"
        elif not x or x["created_at"]!=e.target_created_at:
            raise Refusal("原体验来源不匹配")
        elif e.action=="DELETE_EXPERIENCE":
            from app.hope.privacy_cases import scoped_delete
            old=c.execute("SELECT user_id,experience_id,status,scope,created_at FROM deletion_requests WHERE request_no=%s FOR UPDATE",(e.deletion_receipt,)).fetchone()
            if old and (old["user_id"],old["experience_id"],old["scope"],old["created_at"])!=(e.user_id,e.target_id,"EXPERIENCE_PRIVATE_CONTENT",e.request_created_at):
                raise Refusal("按笔删除回执范围不符")
            if not old:
                if e.request_created_at<=doc.backup_at:raise Refusal("恢复库缺少预期按笔删除申请")
                c.execute("""INSERT INTO deletion_requests(request_no,user_id,experience_id,scope,impact_acknowledged,created_at)
                    VALUES(%s,%s,%s,'EXPERIENCE_PRIVATE_CONTENT',TRUE,%s)""",(e.deletion_receipt,e.user_id,e.target_id,e.request_created_at))
            if not old or old["status"]!="COMPLETED":
                from fastapi import HTTPException
                try: scoped_delete(c,uid=e.user_id,eid=e.target_id,request_no=e.deletion_receipt,now=e.confirmed_at,actor="SIGNED_RECOVERY",replay=True)
                except HTTPException: raise Refusal("按笔删除回放范围或时间不匹配") from None
                outcome="applied"
        else:
            row=c.execute("SELECT * FROM wechat_unlock_reminders WHERE user_id=%s AND experience_id=%s FOR UPDATE",(e.user_id,e.target_id)).fetchone()
            if not row:
                if e.wx_consent<=doc.backup_at:raise Refusal("缺少预期微信授权")
                outcome="absent_after_backup"
            elif (row["authorization_instance"],row["profile"],row["consent_at"],row["scene"])!=(e.wx_grant,e.wx_profile,e.wx_consent,e.wx_scene):
                # Do not transfer another grant's consent or status. An older
                # snapshot of a different grant will be quarantined below.
                if row["consent_at"]>=e.wx_consent: raise Refusal("微信授权版本不匹配")
            else:
                result="UNKNOWN" if e.wx_result=="SENDING" else e.wx_result
                if row["status"] in ("ACTIVE","SENDING","UNKNOWN") and row["status"]!=result:
                    c.execute("""UPDATE wechat_unlock_reminders SET status=%s,msgid=%s,cancelled_at=%s,
                       updated_at=%s,reason='SIGNED_RECOVERY' WHERE user_id=%s AND experience_id=%s""",
                       (result,e.wx_msgid,e.confirmed_at if result=="CANCELLED" else None,e.confirmed_at,e.user_id,e.target_id))
                    outcome="applied"
                elif row["status"]!=result or (result=="ACCEPTED" and row["msgid"]!=e.wx_msgid):
                    raise Refusal("恢复库微信终态与独立记录冲突")
    elif e.action=="REVOKE_INVITE":
        row=c.execute("""SELECT i.created_at,i.seat_version,i.sender_user_id,i.status,i.seat_id,
                   s.status AS seat_status,s.version, x.buyer_user_id
            FROM seat_invites i JOIN seats s ON s.id=i.seat_id JOIN experiences x ON x.id=i.experience_id
            WHERE i.id=%s FOR UPDATE OF i,s""",(e.target_id,)).fetchone()
        if row is None:
            if e.target_created_at<=doc.backup_at:
                raise Refusal("备份中缺少预期邀请")
            outcome="absent_after_backup"
        else:
            if (row["created_at"],row["seat_version"],row["sender_user_id"],row["buyer_user_id"]) != (
                    e.target_created_at,e.target_version,e.user_id,e.user_id):
                raise Refusal("邀请的所有者或版本不匹配")
            if row["status"]=="ACTIVE":
                if row["seat_status"]!="INVITED" or row["version"]!=e.target_version:
                    raise Refusal("恢复席位状态与已确认撤回冲突")
                c.execute("UPDATE seat_invites SET status='REVOKED',revoked_at=%s,updated_at=%s WHERE id=%s",
                          (e.confirmed_at,e.confirmed_at,e.target_id))
                c.execute("""UPDATE sealed_notes SET status='UNDELIVERED_VOID',void_reason='INVITE_REVOKED',
                             body_encrypted='',updated_at=%s WHERE attached_invite_id=%s AND status='PENDING_CLAIM'""",
                          (e.confirmed_at,e.target_id))
                c.execute("UPDATE seats SET mode='UNASSIGNED',status='AVAILABLE',version=version+1,updated_at=%s WHERE id=%s",
                          (e.confirmed_at,row["seat_id"]))
                outcome="applied"
            elif row["status"] not in ("REVOKED","EXPIRED"):
                raise Refusal("邀请已领取，拒绝替换参与人")
    else:
        row=c.execute("""SELECT user_id,created_at,version,status,consented_at
                          FROM sms_subscriptions WHERE id=%s FOR UPDATE""",(e.target_id,)).fetchone()
        if row is None:
            if e.target_created_at<=doc.backup_at:
                raise Refusal("备份中缺少预期订阅")
            outcome="absent_after_backup"
        else:
            if (row["user_id"],row["created_at"])!=(e.user_id,e.target_created_at):
                raise Refusal("短信订阅的所有者或来源不匹配")
            if row["consented_at"]>e.confirmed_at:
                raise Refusal("存在较新的短信同意，拒绝覆盖")
            if row["status"] in ("ACTIVE","SENDING","UNKNOWN_PENDING_QUERY"):
                if row["version"]!=e.target_version:
                    raise Refusal("短信订阅版本不匹配")
                c.execute("""UPDATE sms_subscriptions SET status='CANCELLED',version=version+1,
                       phone_encrypted='',lease_until=NULL,cancelled_at=%s,phone_purged_at=%s,updated_at=%s WHERE id=%s""",
                       (e.confirmed_at,e.confirmed_at,e.confirmed_at,e.target_id))
                outcome="applied"
            elif row["status"] not in ("CANCELLED","PURGED"):
                raise Refusal("订阅已发送或终止，须人工核对")
    c.execute("""INSERT INTO privacy_recovery_replayed(event_id,backup_id,manifest_hash,action,confirmed_at,outcome)
                 VALUES(%s,%s,%s,%s,%s,%s)""",(e.event_id,doc.backup_id,manifest_hash,e.action,e.confirmed_at,outcome))
    return outcome


def replay(conn, doc, manifest_hash, *, backup_id, preview=True):
    if backup_id!=doc.backup_id:
        raise Refusal("操作员确认的备份编号与清单不符")
    with conn.transaction(force_rollback=preview):
        # The command never starts the application or any worker. An operator must isolate ingress/egress first.
        conn.execute("SET LOCAL lock_timeout='2s'")
        conn.execute("SET LOCAL statement_timeout='45s'")
        if not conn.execute("SELECT pg_try_advisory_xact_lock(80870019) AS available").fetchone()["available"]:
            raise Refusal("同一恢复库正在进行另一项隐私回放")
        realm=conn.execute("SELECT realm_key FROM identity_realm WHERE id=1").fetchone()
        if realm is None or realm["realm_key"]!=doc.realm:
            raise Refusal("隔离库所属应用、商户或环境与清单不符")
        counts={"preview":preview,"already_applied":0,"already_effective":0,"applied":0,"absent_after_backup":0}
        for e in doc.events:
            counts[_apply(conn,doc,e,manifest_hash)]+=1
        # A backup alone cannot prove consent is still current. A signed
        # negative ledger also cannot prove there were no later revocations.
        # Never start a restored worker with legacy/outcome-unknown sends.
        # A future, never-dispatched authorization could not have been sent
        # under this transport's original-day rule. Retire its generation;
        # only a fresh, explicit consent can later schedule it.
        conn.execute("""UPDATE wechat_unlock_reminders w SET status='CANCELLED',cancelled_at=%s,updated_at=%s,
             reason='RESTORE_NEW_CONSENT_REQUIRED' FROM experiences e
             WHERE e.id=w.experience_id AND e.unlock_date=w.unlock_date AND w.status='ACTIVE'
             AND w.unlock_date>(GREATEST(%s::timestamptz,statement_timestamp()) AT TIME ZONE 'Asia/Shanghai')::date
             AND w.started_at IS NULL AND w.msgid IS NULL AND w.token_retries=0 AND NOT EXISTS (
             SELECT 1 FROM wechat_reminder_receipts r WHERE r.authorization_instance=w.authorization_instance
             AND r.status IN ('SENDING','ACCEPTED','UNKNOWN'))""",(doc.through,doc.through,doc.through))
        conn.execute("""UPDATE wechat_unlock_reminders SET status='UNKNOWN',reason='RESTORE_CONSENT_UNCONFIRMED',
           updated_at=%s WHERE status IN ('ACTIVE','SENDING')""",(doc.through,))
        return counts


def read_bounded(path, limit):
    with path.open("rb") as stream:
        return stream.read(limit+1)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--manifest",required=True,type=Path)
    p.add_argument("--signature",required=True,type=Path)
    p.add_argument("--trusted-key",required=True,type=Path)
    p.add_argument("--backup-id",required=True)
    p.add_argument("--apply",action="store_true")
    p.add_argument("--isolated-confirmation",choices=["ISOLATED_NO_TRAFFIC_OR_WORKERS"],required=True)
    args=p.parse_args()
    try:
        raw=read_bounded(args.manifest,MAX_BYTES)
        doc=positive_manifest(raw,read_bounded(args.signature,64),read_bounded(args.trusted_key,4096))
        dsn=check_isolated_dsn(os.environ.get("HOPE_RECOVERY_DATABASE_URL",""))
        # Ignore libpq ambient routing, proxy addresses and options before opening the isolated connection.
        for name in [name for name in os.environ if name.startswith("PG")]:
            del os.environ[name]
        target=conninfo_to_dict(dsn)
        with psycopg.connect(dsn,hostaddr=target["host"],row_factory=dict_row,autocommit=True) as conn:
            actual=conn.execute("SELECT current_database() AS db,host(inet_server_addr()) AS addr,inet_server_port() AS port").fetchone()
            if (actual["db"],actual["addr"],actual["port"]) != (target["dbname"],target["host"],int(target["port"])):
                raise Refusal("连接的实际隔离库地址不符")
            result=replay(conn,doc,sha256(raw).hexdigest(),backup_id=args.backup_id,preview=not args.apply)
        print(json.dumps(result,ensure_ascii=False))
        return 0
    except (Refusal, OSError, psycopg.Error) as exc:
        # Never echo validated input rows, SQL errors with row payloads, file paths, DSN or credentials.
        print(str(exc) if isinstance(exc,Refusal) else "恢复隐私回放失败；保持隔离，检查授权文件、迁移与数据库连接",
              file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())

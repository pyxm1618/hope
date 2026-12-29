"""HTTP adapter for inventory and signed-in, QR-scoped seller activation."""
from datetime import datetime
from typing import Literal

from fastapi import Depends, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, StrictBool

from ..qr_gen import build_qr_zip
from ..wechat_auth import AuthError, issue_token, verify_token
from .auth import set_secure_cookie
from . import agreements, codes_ops
from .cards import render_share_card_qr_png


def _resume_cookie(cfg):
    return "hope_activation_return" if cfg.mock_mode else "__Host-hope_activation_return"


def remember_activation(response, cfg, *, sid, token, state, code, terms_version):
    # Keep the signed edition from before OAuth, including its absence on old invitations.
    import hashlib
    payload = {"role": "activation_return", "sid": sid, "token": token, "terms_version": terms_version,
               "callback": hashlib.sha256((state + ":" + code).encode()).hexdigest()}
    value = issue_token(payload, cfg.app_secret, ttl_seconds=120)
    set_secure_cookie(response, _resume_cookie(cfg), value, max_age=120, cfg=cfg)


def activation_return(request, cfg, user):
    try:
        resume = verify_token(request.cookies.get(_resume_cookie(cfg), ""), cfg.app_secret, "activation_return")
    except AuthError:
        return {}
    if not user.get("sid") or resume.get("sid") != user["sid"]:
        return {}
    return resume


class Batch(BaseModel):
    request_id: str = Field(min_length=8,max_length=100)
    name: str = Field(min_length=1,max_length=60)
    location: str = Field(default="",max_length=100)
    prefix: str = Field(pattern=r"^[A-Z0-9]{1,8}$")
    count: int = Field(ge=1,le=100)


class Change(BaseModel):
    version: int = Field(ge=1)
    reason: str = Field(default="",max_length=150)
    name: str = Field(default="",max_length=60)
    note: str = Field(default="",max_length=240)
    delivered_at: datetime | None = None
    pause_scope: Literal["NEW_ORDERS_ONLY","HOLD_EXISTING"] | None = None


class Apply(BaseModel):
    terms_version: str = ""
    token: str = Field(min_length=32,max_length=100)
    agreed: StrictBool


class BindStall(BaseModel):
    terms_version: str = ""
    activation_code: str = Field(min_length=6, max_length=6, pattern=r"^[0-9A-Za-z]{6}$")
    agreed: StrictBool


class Confirm(BaseModel):
    version: int = Field(ge=1)
    short_code: str = Field(pattern=r"^[A-F0-9]{10}$")
    evidence: str = Field(min_length=3,max_length=120)


class RecheckRegistration(BaseModel):
    version: int = Field(ge=1)
    original_registration_id: int = Field(ge=1)
    evidence: str = Field(min_length=3,max_length=120)


def register_codes(app, *, pg, cfg, clock, gateway, admin_dep, user_dep):
    def result(data):
        return JSONResponse(jsonable_encoder(data),headers={"Cache-Control":"no-store"})

    @app.get("/api/hope/admin/codes")
    def listing(batch_id:int|None=Query(None,ge=1),offset:int=Query(0,ge=0),limit:int=Query(50,ge=1,le=200),
                state:Literal["AVAILABLE","PAUSED","BOUND","DISABLED","DELIVERED","CREATED","EVER_DELIVERED","EVER_BOUND"]|None=None,
                code:str|None=Query(None,max_length=64),batch:str|None=Query(None,max_length=60),
                vendor_id:int|None=Query(None,ge=1),admin=Depends(admin_dep)):
        return result({"items":codes_ops.inventory(pg,clock,batch_id=batch_id,offset=offset,limit=limit,
                                                  state=state,code=code,batch=batch,vendor_id=vendor_id)})

    @app.get("/api/hope/admin/codes/metrics")
    def metrics(batch_id:int|None=Query(None,ge=1),batch:str|None=Query(None,max_length=60),
                code:str|None=Query(None,max_length=64),vendor_id:int|None=Query(None,ge=1),
                admin=Depends(admin_dep)):
        from .code_inventory_facts import inventory_totals

        with pg.transaction("api") as conn:
            return result(inventory_totals(conn, clock.now_utc(), batch_id=batch_id,
                                          batch=batch, code=code, vendor_id=vendor_id))

    @app.post("/api/hope/admin/codes")
    def batching(req: Batch, admin=Depends(admin_dep)):
        return result(codes_ops.make_batch(pg,clock,actor=str(admin["sub"]),**req.model_dump()))

    @app.get("/api/hope/admin/codes/{code}/print.png")
    def print_one(code: str, admin=Depends(admin_dep)):
        with pg.transaction("api") as conn:
            row=conn.execute("SELECT code,label FROM promo_codes WHERE code=%s",(code,)).fetchone()
            if not row:
                raise HTTPException(404,"推广码不存在")
        png=render_share_card_qr_png(url=f"{cfg.public_base_url.rstrip('/')}/q/{row['code']}",
                                     header="HOPE 摊位推广码",subtitle=row["label"])
        return Response(png,media_type="image/png",headers={"Cache-Control":"no-store"})

    @app.get("/api/hope/admin/codes/batch/{batch_id}/print")
    def printing(batch_id: int, admin=Depends(admin_dep)):
        rows = codes_ops.inventory(pg,clock,batch_id=batch_id,offset=0,limit=200)
        if not rows:
            raise HTTPException(404,"批次不存在")
        items = [(r["label"],r["code"],f"{cfg.public_base_url.rstrip('/')}/q/{r['code']}") for r in rows]
        return Response(build_qr_zip(items),media_type="application/zip",
                        headers={"Cache-Control":"no-store","Content-Disposition":f'attachment; filename="codes-{batch_id}.zip"'})

    @app.post("/api/hope/admin/codes/{code}/confirm")
    def confirmation(code: str, req: Confirm, admin=Depends(admin_dep)):
        if len(req.evidence.strip())<3:
            raise HTTPException(400,"请输入现场核验凭证编号")
        return result(codes_ops.confirm(pg,clock,gateway,code=code,version=req.version,short=req.short_code,
                                       evidence=req.evidence.strip(),actor=str(admin["sub"]),secret=cfg.app_secret))

    @app.post("/api/hope/admin/codes/{code}/recheck-registration")
    def recheck(code: str, req: RecheckRegistration, admin=Depends(admin_dep)):
        evidence=req.evidence.strip()
        if len(evidence)<3:
            raise HTTPException(400,"请输入原登记的核验凭证编号")
        return result(codes_ops.confirm(pg,clock,gateway,code=code,version=req.version,short="",actor=str(admin["sub"]),
                                       evidence=evidence,secret=cfg.app_secret,original_registration_id=req.original_registration_id))

    @app.post("/api/hope/admin/codes/{code}/{action}")
    def mutate(code: str, action: str, req: Change, admin=Depends(admin_dep)):
        if action not in {"deliver","activation-code","pause","resume","revoke"}:
            raise HTTPException(404,"操作不存在")
        d = req.model_dump()
        for key in ("name","note","reason"):
            d[key] = d[key].strip()
        return result(codes_ops.change_code(pg,clock,code=code,action=action,actor=str(admin["sub"]),
                                            secret=cfg.app_secret,**d))

    def scanned_code(user):
        if user["entry"] != "DIRECT_SCAN" or not user.get("promo") or user.get("promo_entitlement"):
            raise HTTPException(403, "请用微信重新扫码绑定应用。")
        return user["promo"]

    @app.get("/api/hope/vendor/bind")
    def binding_status(user=Depends(user_dep)):
        info = codes_ops.binding_status(pg,clock,code=scanned_code(user),user_id=int(user["uid"]))
        return result({**info, "csrf": user["csrf"]})

    @app.post("/api/hope/vendor/bind")
    def bind_stall(req: BindStall, user=Depends(user_dep)):
        if not req.agreed:
            raise HTTPException(400, "请先同意《摊主推广协议》。")
        if req.terms_version != agreements.VENDOR_VERSION:
            raise HTTPException(409, "摊主推广协议已更新，请重新打开并核对")
        return result(codes_ops.bind_stall(pg,clock,gateway,code=scanned_code(user),user_id=int(user["uid"]),
                                           activation_code=req.activation_code,secret=cfg.app_secret))

    # Honor already-issued invitations until their original expiry. No new link issuance.
    @app.post("/api/hope/vendor/activation/apply")
    def application(req: Apply, user=Depends(user_dep)):
        if not req.agreed:
            raise HTTPException(400,"请先确认推广与收款规则")
        if req.terms_version != agreements.VENDOR_VERSION:
            raise HTTPException(409, "摊主推广协议已更新，请重新打开并核对")
        return result(codes_ops.apply(pg,clock,token=req.token,user_id=int(user["uid"]),secret=cfg.app_secret))

    @app.post("/api/hope/vendor/activation/status")
    def application_status(req: Apply, user=Depends(user_dep)):
        return result(codes_ops.applicant_status(pg,clock,token=req.token,user_id=int(user["uid"])))


    @app.post("/api/hope/vendor/activation/preview")
    def application_preview(request: Request, req: Apply, user=Depends(user_dep)):
        info = codes_ops.preview(pg,clock,token=req.token)
        info.pop("label")
        previous = activation_return(request, cfg, user)
        info["resume"] = (previous.get("token") == req.token
                          and previous.get("terms_version") == req.terms_version == agreements.VENDOR_VERSION)
        if info["resume"]:
            info["resume_terms_version"] = previous["terms_version"]
        return result(info)

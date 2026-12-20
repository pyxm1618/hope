from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .auth import SECURITY_HEADERS
from .bill_jobs import list_local_alerts, save_alert_review
from .bill_reconcile import MAX_BYTES, apply_bill, bill_status, disposition, recheck_bill

STATIC = Path(__file__).resolve().parent / "static"
BILL_PREFIX = "/api/hope/admin/bills"
Kind = Literal["TRANSACTION", "SPLIT"]


class AlertReview(BaseModel):
    assigned_to: str = Field(min_length=1,max_length=64)
    next_step: str = Field(min_length=1,max_length=300)


class DifferenceAction(BaseModel):
    status: Literal["OPEN", "IN_REVIEW", "WAITING_EXTERNAL", "RESOLVED"]
    next_step: str = Field(min_length=1, max_length=300)


def create_bill_router(pg: Any, cfg: Any, clock: Any, require_admin: Callable[..., Any]) -> APIRouter:
    router = APIRouter()

    def response(data: dict[str, Any]) -> JSONResponse:
        return JSONResponse(jsonable_encoder(data), headers={**SECURITY_HEADERS, "Cache-Control": "no-store"})

    @router.get("/h5/admin/bills")
    def page() -> FileResponse:
        return FileResponse(STATIC / "bills.html", media_type="text/html", headers=SECURITY_HEADERS)

    @router.get("/h5/admin/bills.js")
    def script() -> FileResponse:
        return FileResponse(STATIC / "bills.js", media_type="application/javascript", headers=SECURITY_HEADERS)

    @router.get(BILL_PREFIX)
    def statement(day: date, kind: Kind, after: int = Query(0, ge=0, le=2**63-1),
                  _: Any = Depends(require_admin)) -> JSONResponse:
        return response(bill_status(pg, cfg, clock, kind, day, after=after))

    @router.get(BILL_PREFIX + "/alerts")
    def alerts(after: int = Query(0, ge=0, le=2**63-1), include_cleared: bool = False,
               _: Any = Depends(require_admin)) -> JSONResponse:
        return response(list_local_alerts(pg, cfg, after=after, include_cleared=include_cleared))

    @router.post(BILL_PREFIX + "/alerts/{alert_id}/review")
    def review_alert(alert_id: int, req: AlertReview, admin: Any = Depends(require_admin)) -> JSONResponse:
        if not 0 < alert_id < 2**63 or not req.assigned_to.strip() or not req.next_step.strip():
            raise HTTPException(422,"请填写负责人和处理步骤")
        return response(save_alert_review(pg,cfg,clock,alert_id,operator=str(admin.get("sub","admin")),
                                        assigned_to=req.assigned_to.strip(),next_step=req.next_step.strip()))


    @router.post(BILL_PREFIX + "/preview")
    @router.post(BILL_PREFIX + "/import")
    async def upload(request: Request, day: date, kind: Kind,
                     digest: str | None = Header(default=None, alias="X-Reviewed-File-Digest"),
                     admin: Any = Depends(require_admin)) -> JSONResponse:
        commit = request.url.path.endswith("/import")
        if commit and (digest is None or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest)):
            raise HTTPException(422, "请先预览核对，再提交已复核的文件摘要")
        if request.headers.get("content-type", "").split(";")[0].strip().lower() not in {"text/csv", "text/plain"}:
            raise HTTPException(415, "上传须为 CSV 文本")
        # Bounded streaming; perform parse and DB work off the async event loop.
        content = bytearray()
        async for chunk in request.stream():
            if len(content) + len(chunk) > MAX_BYTES:
                raise HTTPException(413, "账单文件超过 2 MiB")
            content.extend(chunk)
        data = await run_in_threadpool(apply_bill, pg, cfg, clock, kind, day, bytes(content), digest if commit else None,
                                       operator=str(admin.get("sub", "admin")))
        return response(data)

    @router.post(BILL_PREFIX + "/recheck")
    def recheck(day: date, kind: Kind, admin: Any = Depends(require_admin)) -> JSONResponse:
        return response(recheck_bill(pg, cfg, clock, kind, day, operator=str(admin.get("sub", "admin"))))

    @router.post(BILL_PREFIX + "/differences/{row_id}/disposition")
    def handle(row_id: int, req: DifferenceAction, admin: Any = Depends(require_admin)) -> JSONResponse:
        if not 0 < row_id < 2**63:
            raise HTTPException(404, "差异不存在")
        return response(disposition(pg, cfg, clock, row_id, operator=str(admin.get("sub", "admin")),
                                    status=req.status, next_step=req.next_step))

    return router

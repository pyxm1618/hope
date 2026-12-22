"""Bounded browser policy and HTTP server logs. No request or exception text is formatted."""
import logging
import time

WECHAT_SDK = "https://res.wx.qq.com/open/js/jweixin-1.6.0.js"
SURFACES = {"health", "customer", "operator", "payment-notify", "api", "other"}
EVENTS = {
    "Waiting for application startup.": "startup.began",
    "Application startup complete.": "startup.ready",
    "Application shutdown complete.": "shutdown.complete",
    "Shutting down": "shutdown.began",
}


def browser_policy(*, sdk: bool) -> str:
    scripts = "'self' " + WECHAT_SDK if sdk else "'self'"
    return (f"default-src 'none'; script-src {scripts}; script-src-attr 'none'; "
            "connect-src 'self'; img-src 'self'; style-src 'self'; font-src 'self'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'; "
            "object-src 'none'; frame-src 'none'; worker-src 'none'")


def surface_for(path: str) -> str:
    if path in {"/healthz", "/readyz"}:
        return "health"
    if path in {"/api/pay/notify", "/api/pay/refund-notify"}:
        return "payment-notify"
    if path in {"/admin", "/h5/admin", "/h5/admin/bills"} or path.startswith("/api/hope/admin/"):
        return "operator"
    if path.startswith(("/h5", "/q/")) or path == "/vendor":
        return "customer"
    return "api" if path.startswith("/api/") else "other"


def request_finished(path: str, status: int, started: float) -> None:
    # Safe even in a local log handler not using SafeHttpFormatter.
    group = surface_for(path)
    elapsed = min(3_600_000, max(0, int((time.monotonic() - started) * 1000)))
    logging.getLogger("hope.http").info("http.completed", extra={
        "hope_group": group, "hope_status": status, "hope_elapsed": elapsed,
    })


class SafeHttpFormatter(logging.Formatter):
    """Explicit data allowlist for Uvicorn, application and dependency event streams."""
    def format(self, record):
        level = logging.getLevelName(record.levelno) if record.levelno in (10, 20, 30, 40, 50) else "EVENT"
        if record.name == "hope.http" and record.msg == "http.completed":
            group = getattr(record, "hope_group", None)
            status = getattr(record, "hope_status", None)
            ms = getattr(record, "hope_elapsed", None)
            if (type(group) is str and group in SURFACES and type(status) is int and 100 <= status <= 599
                    and type(ms) is int and 0 <= ms <= 3_600_000):
                return f"{level} http.completed surface={group} status={status} elapsed_ms={ms}"
        if record.name == "hope.worker" and type(record.msg) is str and record.msg in {
                "WORKER_POLL_OK","WORKER_DB_TRANSIENT","WORKER_DB_RETRIES_EXHAUSTED","WORKER_DB_RECOVERED","WORKER_SMS_ERROR"}:
            attempt=getattr(record,"hope_attempt",None)
            return f"{level} worker.{record.msg}" + (f" attempt={attempt}" if type(attempt) is int and 1<=attempt<=8 else "")
        if record.name == "hope.worker" and record.msg=="WORKER_JOB_ERROR":
            jid,kind=getattr(record,"hope_job_id",None),getattr(record,"hope_job_type",None)
            if type(jid) is int and jid>0 and type(kind) is str and kind in {"ORDER_EXPIRE_SYNC","PROFIT_SHARE","PROFIT_SHARE_UNFREEZE","REFUND_EXECUTE","REFUND_RECONCILE_SLOW","EXPERIENCE_DEADLINE_CLEANUP"}:
                return f"{level} worker.WORKER_JOB_ERROR stage=execute job={jid} type={kind}"
        if record.name == "hope.worker" and type(record.msg) is str and record.msg in {
                "WORKER_JOB_ERROR", "WORKER_UNKNOWN_JOB", "WORKER_STOPPED_ERROR",
                "HOPE background worker started", "HOPE background worker stopped"}:
            return f"{level} worker.{record.msg.replace(' ', '_')}"
        if record.name == "hope.alerts" and record.msg == "LOCAL_ALERT_SCAN_FAILED":
            return f"{level} alerts.LOCAL_ALERT_SCAN_FAILED"
        source = ("server" if record.name.startswith("uvicorn") else
                  "application" if record.name.startswith("hope.") else "dependency")
        event = (EVENTS.get(record.msg, "event") if source == "server" and type(record.msg) is str else "event")
        return f"{level} {source}.{event}"

from __future__ import annotations

import logging
import re

_SENSITIVE_QS_RE = re.compile(
    r"([?&](?:secret|access_token|apiv3_key)=)([^&\s\"']+)",
    flags=re.IGNORECASE,
)


def redact_secrets(text: str) -> str:
    """脱敏任意日志文本或异常信息中的微信 AppSecret / access_token。"""
    if not text:
        return ""
    return _SENSITIVE_QS_RE.sub(r"\1***", str(text))


class _SecretRedactingFilter(logging.Filter):
    """
    N09 / F21 彻底修复：
    同时挂载到 logger 与 root handlers，并脱敏 msg、args 以及 exc_info，
    确保 httpcore.connection 等所有子 logger 与应用 warning 异常日志均绝不泄露凭证。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.msg, str):
                record.msg = redact_secrets(record.msg)
            if record.args:
                if isinstance(record.args, tuple):
                    record.args = tuple(
                        redact_secrets(str(a)) if ("secret=" in str(a) or "access_token=" in str(a)) else a
                        for a in record.args
                    )
                elif isinstance(record.args, dict):
                    record.args = {
                        k: (redact_secrets(str(v)) if ("secret=" in str(v) or "access_token=" in str(v)) else v)
                        for k, v in record.args.items()
                    }
        except Exception:
            pass
        return True


class _RedactingRootFormatter(logging.Formatter):
    def __init__(self, base: logging.Formatter | None = None) -> None:
        super().__init__()
        self._base = base

    def format(self, record: logging.LogRecord) -> str:
        raw = self._base.format(record) if self._base else super().format(record)
        return redact_secrets(raw)


def install_httpx_redaction() -> None:
    filt = _SecretRedactingFilter()
    for name in (
        "",
        "httpx",
        "httpcore",
        "httpcore.http11",
        "httpcore.connection",
        "wx_dist",
        "wx_dist.api",
        "wx_dist.mini_api",
        "wx_dist.pay",
        "wx_dist.split_worker",
    ):
        lg = logging.getLogger(name)
        if not any(isinstance(f, _SecretRedactingFilter) for f in lg.filters):
            lg.addFilter(filt)
        if name.startswith(("httpx", "httpcore")) and (lg.level == logging.NOTSET or lg.level < logging.WARNING):
            lg.setLevel(logging.WARNING)
        for handler in lg.handlers:
            if not any(isinstance(f, _SecretRedactingFilter) for f in handler.filters):
                handler.addFilter(filt)
            if not isinstance(handler.formatter, _RedactingRootFormatter):
                handler.setFormatter(_RedactingRootFormatter(handler.formatter))

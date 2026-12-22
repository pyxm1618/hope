from __future__ import annotations

import logging
import re

# One vocabulary for structured pre-format fields and rendered HTTP/exception text.
_KEYS = ("secret", "appsecret", "app_secret", "client_secret", "access_token", "refresh_token",
         "apiv3_key", "api_v3_key", "api_key", "apikey", "authorization", "cookie", "set-cookie",
         "password", "session_token", "openid", "phone", "phone_number", "private_key")
_SENSITIVE = frozenset(_KEYS)
_NAMES = "|".join(re.escape(k) for k in sorted(_KEYS,key=len,reverse=True))
# Quoted assignment values may contain line breaks and escaped quotes. If a
# quoted value is incomplete, omit the remainder instead of emitting its tail.
_ASSIGN_RE = re.compile(
    rf"""(?ix)(?<![a-z0-9_-])(["']?(?:{_NAMES})["']?\s*[:=]\s*)
    (?:"(?:\\[\s\S]|[^"\\])*(?:"|$)|'(?:\\[\s\S]|[^'\\])*(?:'|$)|[^&,;\s}}\]]+)"""
)
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*")
_PRIVATE_BLOCK = re.compile(r"-----BEGIN ([A-Z0-9 ]*PRIVATE KEY)-----.*?(?:-----END \1-----|$)", re.DOTALL)
_HEADER = re.compile(r"(?im)(?<![a-z0-9_-])((?:authorization|cookie|set-cookie)[ \t]*:[ \t]*)[^\r\n]*(?:\r?\n[ \t]+[^\r\n]*)*")
_RECORD_FIELDS = frozenset(logging.makeLogRecord({}).__dict__) | {"message","asctime"}
def redact_secrets(text: str) -> str:
    if not text: return ""
    value=_PRIVATE_BLOCK.sub("***",str(text))
    value=_HEADER.sub(lambda m:m[1]+"***",value)
    value=_BEARER.sub("Bearer ***",value)
    def masked(m):
        v=m.group(0)[len(m[1]):]
        quote=v[:1] if v[:1] in ('"',"'") else ""
        return m[1]+quote+"***"+quote
    return _ASSIGN_RE.sub(masked,value)

def _redact(value):
    if isinstance(value,dict):
        return {k:("***" if str(k).lower() in _SENSITIVE else _redact(v)) for k,v in value.items()}
    if isinstance(value,list): return [_redact(x) for x in value]
    if isinstance(value,tuple): return tuple(_redact(x) for x in value)
    return redact_secrets(value) if isinstance(value,str) else value

class _SecretRedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Keep placeholders intact until logging has applied its native %-format.
        # Otherwise redacting e.g. "openid=%s" erases one placeholder but leaves
        # the producer's arguments, hiding the entire operational event.
        record.args=_redact(record.args)
        if record.args:
            try:
                rendered=record.getMessage()
            except (ValueError, TypeError, KeyError, OverflowError):
                rendered="Log details omitted: invalid format"
            record.args=()
            record.msg=redact_secrets(rendered)
        else:
            record.msg=_redact(record.msg)
        for k,v in list(record.__dict__.items()):
            if k in ("msg","args","exc_info","exc_text"): continue
            if k.lower() in _SENSITIVE: record.__dict__[k]="***"
            elif k not in _RECORD_FIELDS:record.__dict__[k]=_redact(v)
        return True


class _RedactingRootFormatter(logging.Formatter):
    def __init__(self, base: logging.Formatter | None = None) -> None:
        super().__init__()
        self._base = base

    def format(self, record: logging.LogRecord) -> str:
        try:
            raw = self._base.format(record) if self._base else super().format(record)
        except (ValueError, TypeError, KeyError, OverflowError):
            return "Log details omitted: invalid format"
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

from __future__ import annotations

from .config import load_hope_settings


def synthetic_app():
    # This direct entry point never starts live or includes raw configuration in errors.
    try:
        cfg = load_hope_settings(validate=False)
    except Exception:
        raise RuntimeError("Synthetic configuration invalid") from None
    if not cfg.mock_mode:
        raise RuntimeError("Use the staged release entry point for live API")
    from .router import create_hope_app

    return create_hope_app(cfg)


app = synthetic_app()

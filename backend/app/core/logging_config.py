"""30-day persistent rotating logging, structured JSONL events, and client log archival."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.constants import SHANGHAI_TZ

_DIGITS_10_PLUS_RE = re.compile(r"\d{10,}")
_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)

_EVENT_LOGGER_NAME = "flowpick.events"
_CLIENT_LOGGER_NAME = "flowpick.client"
_CONFIGURED = False


def mask_sensitive(value: str) -> str:
    """Redact 10+ digit account/card numbers and Bearer tokens."""
    masked = _BEARER_RE.sub("Bearer ***", value)
    return _DIGITS_10_PLUS_RE.sub("***", masked)


def _sanitize_value(val: Any) -> Any:
    if isinstance(val, str):
        return mask_sensitive(val)
    if isinstance(val, dict):
        return {str(k): _sanitize_value(v) for k, v in val.items()}
    if isinstance(val, (list, tuple)):
        return [_sanitize_value(item) for item in val]
    return val


def _build_rotating_handler(
    path: Path,
    retention_days: int,
    formatter: logging.Formatter,
) -> TimedRotatingFileHandler:
    handler = TimedRotatingFileHandler(
        filename=str(path),
        when="midnight",
        interval=1,
        backupCount=max(1, retention_days),
        encoding="utf-8",
    )
    handler.setFormatter(formatter)
    return handler


def _clear_named_handlers(target_logger: logging.Logger) -> None:
    for h in list(target_logger.handlers):
        target_logger.removeHandler(h)
        h.close()


def setup_logging(*, force: bool = False) -> None:
    """Configure root, structured JSONL event, and Android client rolling logs."""
    global _CONFIGURED
    if _CONFIGURED and not force:
        return

    level = getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)

    if settings.APP_ENV == "test":
        _CONFIGURED = True
        return

    log_dir = Path(settings.LOG_DIR)
    log_dir.mkdir(parents=True, exist_ok=True)
    retention = max(1, settings.LOG_RETENTION_DAYS)

    text_fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    if not any(
        isinstance(h, TimedRotatingFileHandler)
        and Path(h.baseFilename).name == "flowpick.log"
        for h in root.handlers
    ):
        app_handler = _build_rotating_handler(log_dir / "flowpick.log", retention, text_fmt)
        root.addHandler(app_handler)

    event_logger = logging.getLogger(_EVENT_LOGGER_NAME)
    _clear_named_handlers(event_logger)
    event_logger.setLevel(logging.INFO)
    event_logger.propagate = False
    event_logger.addHandler(
        _build_rotating_handler(
            log_dir / "events.jsonl",
            retention,
            logging.Formatter("%(message)s"),
        )
    )

    client_logger = logging.getLogger(_CLIENT_LOGGER_NAME)
    _clear_named_handlers(client_logger)
    client_logger.setLevel(logging.INFO)
    client_logger.propagate = False
    client_logger.addHandler(
        _build_rotating_handler(
            log_dir / "client_android.log",
            retention,
            logging.Formatter("%(asctime)s %(message)s"),
        )
    )

    _CONFIGURED = True


def log_event(category: str, action: str, **fields: Any) -> None:
    """Write a structured JSON event line and concise app summary."""
    sanitized = {k: _sanitize_value(v) for k, v in fields.items()}
    record = {
        "ts": datetime.now(SHANGHAI_TZ).isoformat(timespec="milliseconds"),
        "category": category,
        "action": action,
        **sanitized,
    }
    serialized = json.dumps(record, ensure_ascii=False, default=str)
    logging.getLogger(_EVENT_LOGGER_NAME).info(serialized)
    logging.getLogger(f"flowpick.{category}").info("[%s/%s] %s", category, action, sanitized)


def append_client_logs(
    user_id: int,
    device_model: str,
    app_version: str,
    lines: list[str],
) -> int:
    """Persist masked Android client diagnostic log lines to 30-day rotating storage."""
    if not settings.APP_ENV == "test":
        setup_logging()
    client_logger = logging.getLogger(_CLIENT_LOGGER_NAME)
    safe_device = mask_sensitive(device_model or "android")[:64]
    safe_ver = mask_sensitive(app_version or "-")[:32]
    saved = 0
    for raw_line in lines[:500]:
        cleaned = mask_sensitive(raw_line.strip())
        if not cleaned:
            continue
        client_logger.info(
            "[u=%s dev=%s ver=%s] %s",
            user_id,
            safe_device,
            safe_ver,
            cleaned[:2000],
        )
        saved += 1
    log_event(
        "client",
        "client_log_upload",
        user_id=user_id,
        device_model=safe_device,
        app_version=safe_ver,
        saved_lines=saved,
    )
    return saved


def read_recent_events(limit: int = 50) -> list[dict[str, Any]]:
    """Read up to the last `limit` parsed JSON lines from events.jsonl."""
    events_file = Path(settings.LOG_DIR) / "events.jsonl"
    if not events_file.is_file():
        return []
    try:
        raw_lines = events_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    items: list[dict[str, Any]] = []
    for line in raw_lines[-max(1, min(limit, 200)) :]:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                items.append(obj)
        except json.JSONDecodeError:
            continue
    return items

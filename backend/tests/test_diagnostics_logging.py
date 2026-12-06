"""Tests for 30-day persistent logging masking, client log upload, and event inspection."""

from __future__ import annotations

import json
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging_config import log_event, mask_sensitive, read_recent_events
from app.core.security import create_access_token
from app.models.user import User


def test_mask_sensitive_redacts_digits_and_bearer() -> None:
    raw = "Authorization: Bearer eyJhbGciOi.abc.def card 6222021234567890"
    masked = mask_sensitive(raw)
    assert "eyJhbGciOi" not in masked
    assert "6222021234567890" not in masked
    assert "Bearer ***" in masked
    assert "***" in masked


@pytest.mark.asyncio
async def test_diagnostics_client_logs_and_recent_events(
    async_client: AsyncClient,
    db_session: AsyncSession,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = User(
        username=f"diag_{uuid.uuid4().hex[:8]}",
        password_hash="hashed",
        display_name="Diag User",
    )
    db_session.add(user)
    await db_session.commit()
    token = create_access_token(str(user.id))
    headers = {"Authorization": f"Bearer {token}"}

    monkeypatch.setattr(settings, "LOG_DIR", str(tmp_path))

    upload_resp = await async_client.post(
        "/api/v1/diagnostics/client-logs",
        headers=headers,
        json={
            "device_model": "Honor Magic",
            "app_version": "0.1.0",
            "lines": [
                "2026-12-06 17:00:00 [A11y] card=6222021234567890 amt=12.50",
                "   ",
                "2026-12-06 17:00:02 [HTTP] status=201",
            ],
        },
    )
    assert upload_resp.status_code == 200
    assert upload_resp.json() == {"saved_lines": 2}

    events_file = tmp_path / "events.jsonl"
    events_file.write_text(
        json.dumps({"category": "parser", "action": "parsed", "amount_cents": 1250}) + "\n",
        encoding="utf-8",
    )

    events_resp = await async_client.get(
        "/api/v1/diagnostics/recent-events",
        headers=headers,
        params={"limit": 10},
    )
    assert events_resp.status_code == 200
    items = events_resp.json()["items"]
    assert len(items) == 1
    assert items[0]["category"] == "parser"
    assert items[0]["amount_cents"] == 1250

    log_event("http", "request", status_code=200)
    assert isinstance(read_recent_events(5), list)

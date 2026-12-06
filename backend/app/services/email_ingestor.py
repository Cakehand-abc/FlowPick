import asyncio
import email
import html as html_lib
import imaplib
import logging
import re
from datetime import UTC, datetime
from email.header import decode_header
from email.utils import parsedate_to_datetime

from fastapi import HTTPException, status
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.constants import SHANGHAI_TZ
from app.models.email_sync_state import EmailSyncState
from app.models.pending_transaction import PendingTransaction
from app.models.user import User
from app.schemas.pending import EmailSyncStatusOut, EmailSyncTriggerOut, PendingIngestRequest
from app.services.pending_service import ingest_candidate

logger = logging.getLogger(__name__)
_sync_lock = asyncio.Lock()


def _decode_mime_header(raw: str | None) -> str:
    if not raw:
        return ""
    parts = decode_header(raw)
    decoded: list[str] = []
    for chunk, charset in parts:
        if isinstance(chunk, bytes):
            decoded.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            decoded.append(chunk)
    return "".join(decoded).strip()


def _clean_html(raw_html: str) -> str:
    no_blocks = re.sub(
        r"<(script|style)[^>]*>.*?</\1>",
        " ",
        raw_html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    no_tags = re.sub(r"<[^>]+>", " ", no_blocks)
    return html_lib.unescape(no_tags)


def _extract_body_text(msg: email.message.Message) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype == "text/plain":
                payload = part.get_payload(decode=True)
                if payload:
                    return payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        for part in msg.walk():
            if part.get_content_type() == "text/html":
                payload = part.get_payload(decode=True)
                if payload:
                    raw_html = payload.decode(
                        part.get_content_charset() or "utf-8", errors="replace"
                    )
                    return _clean_html(raw_html)
        return ""

    payload = msg.get_payload(decode=True)
    if not payload:
        return ""
    text = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
    if msg.get_content_type() == "text/html":
        return _clean_html(text)
    return text


_IMAP_MONTHS = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


def _fetch_imap_messages_sync(
    last_uid: int,
    uid_validity: int | None,
) -> tuple[int, int | None, list[dict]]:
    allowlist = [
        item.strip().lower()
        for item in settings.IMAP_SENDER_ALLOWLIST.split(",")
        if item.strip()
    ]
    month_start_sh = datetime.now(SHANGHAI_TZ).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    )
    month_start_utc = month_start_sh.astimezone(UTC)

    client = imaplib.IMAP4_SSL(settings.IMAP_HOST, settings.IMAP_PORT, timeout=15)
    try:
        client.login(settings.IMAP_USERNAME, settings.IMAP_PASSWORD)
        typ, _ = client.select("INBOX", readonly=True)
        if typ != "OK":
            return last_uid, uid_validity, []

        _, uv_data = client.response("UIDVALIDITY")
        current_uv = int(uv_data[0]) if uv_data and uv_data[0] else uid_validity
        effective_last_uid = (
            0 if (uid_validity is not None and current_uv != uid_validity) else last_uid
        )

        if effective_last_uid == 0 and settings.IMAP_CURRENT_MONTH_ONLY:
            since_str = (
                f"{month_start_sh.day:02d}-"
                f"{_IMAP_MONTHS[month_start_sh.month - 1]}-"
                f"{month_start_sh.year}"
            )
            typ, msg_ids = client.uid("search", None, "SINCE", since_str)
        else:
            search_criteria = f"UID {effective_last_uid + 1}:*"
            typ, msg_ids = client.uid("search", None, search_criteria)
        if typ != "OK" or not msg_ids or not msg_ids[0]:
            return effective_last_uid, current_uv, []

        uids = [int(u) for u in msg_ids[0].split() if int(u) > effective_last_uid]
        batch_limit = 100 if effective_last_uid == 0 else 50
        if len(uids) > batch_limit:
            uids = uids[-batch_limit:]
        results: list[dict] = []
        max_uid = effective_last_uid
        for uid in uids:
            max_uid = max(max_uid, uid)
            typ, fetched = client.uid("fetch", str(uid), "(RFC822)")
            if typ != "OK" or not fetched or not isinstance(fetched[0], tuple):
                continue
            msg = email.message_from_bytes(fetched[0][1])
            sender = _decode_mime_header(msg.get("From"))
            if allowlist and not any(a in sender.lower() for a in allowlist):
                continue
            subject = _decode_mime_header(msg.get("Subject"))
            body = _extract_body_text(msg)
            msg_id = (msg.get("Message-ID") or "").strip()
            ext_id = msg_id or f"{current_uv or 0}:{uid}"
            occurred_at: datetime | None = None
            if msg.get("Date"):
                try:
                    dt = parsedate_to_datetime(msg.get("Date"))
                    occurred_at = dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
                except Exception:
                    occurred_at = None
            if (
                effective_last_uid == 0
                and settings.IMAP_CURRENT_MONTH_ONLY
                and occurred_at is not None
                and occurred_at < month_start_utc
            ):
                continue
            results.append(
                {
                    "external_id": ext_id[:255],
                    "subject": subject[:255],
                    "body": body[:20000],
                    "occurred_at": occurred_at,
                }
            )
        return max_uid, current_uv, results
    finally:
        try:
            client.logout()
        except Exception:
            pass


async def get_sync_status(db: AsyncSession, user_id: int) -> EmailSyncStatusOut:
    state = await db.scalar(select(EmailSyncState).where(EmailSyncState.user_id == user_id))
    total_captured = (
        await db.scalar(
            select(func.count())
            .select_from(PendingTransaction)
            .where(
                PendingTransaction.user_id == user_id,
                PendingTransaction.source == "email_imap",
            )
        )
        or 0
    )
    return EmailSyncStatusOut(
        imap_enabled=settings.IMAP_ENABLED,
        imap_host=settings.IMAP_HOST,
        mailbox=state.mailbox if state else "INBOX",
        last_uid=state.last_uid if state else 0,
        last_synced_at=state.last_synced_at if state else None,
        last_error=state.last_error if state else None,
        total_email_captured=int(total_captured),
    )


async def sync_user_mailbox(db: AsyncSession, user_id: int) -> EmailSyncTriggerOut:
    if not settings.IMAP_ENABLED or not settings.IMAP_HOST:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="IMAP email sync is not enabled",
        )

    async with _sync_lock:
        state = await db.scalar(select(EmailSyncState).where(EmailSyncState.user_id == user_id))
        if state is None:
            state = EmailSyncState(user_id=user_id, mailbox="INBOX", last_uid=0)
            db.add(state)
            await db.commit()
            await db.refresh(state)

        try:
            new_uid, new_uv, messages = await asyncio.to_thread(
                _fetch_imap_messages_sync, state.last_uid, state.uid_validity
            )
        except Exception as exc:
            state.last_error = str(exc)[:255]
            state.last_synced_at = datetime.now(UTC)
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"IMAP sync failed: {exc}",
            ) from exc

        created = 0
        merged = 0
        skipped = 0
        for item in messages:
            raw_text = (item["body"] or item["subject"] or "").strip()
            if not raw_text:
                skipped += 1
                continue
            try:
                _, action = await ingest_candidate(
                    db,
                    user_id,
                    PendingIngestRequest(
                        source="email_imap",
                        external_id=item["external_id"],
                        raw_subject=item["subject"],
                        raw_text=raw_text,
                        occurred_at=item["occurred_at"],
                    ),
                )
                if action == "created":
                    created += 1
                elif action == "merged":
                    merged += 1
                else:
                    skipped += 1
            except (HTTPException, ValidationError):
                skipped += 1

        state.last_uid = new_uid
        state.uid_validity = new_uv
        state.last_synced_at = datetime.now(UTC)
        state.last_error = None
        await db.commit()

        return EmailSyncTriggerOut(
            fetched=len(messages),
            created=created,
            merged=merged,
            skipped=skipped,
        )


async def sync_owner_mailbox(session_factory) -> None:
    if not settings.IMAP_ENABLED or not settings.IMAP_HOST:
        return
    async with session_factory() as db:
        owner_id = await db.scalar(
            select(User.id).where(User.username == settings.OWNER_USERNAME)
        )
        if owner_id is not None:
            try:
                await sync_user_mailbox(db, owner_id)
            except Exception as exc:
                logger.warning("Background IMAP poll failed: %s", exc)

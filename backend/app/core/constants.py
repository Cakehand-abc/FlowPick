from datetime import UTC, datetime, timedelta, timezone

SHANGHAI_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")
MAX_AMOUNT_CENTS = 9_999_999_999


def normalize_to_utc(value: datetime | None) -> datetime | None:
    """Normalize naive datetimes as Asia/Shanghai and convert aware datetimes to UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=SHANGHAI_TZ).astimezone(UTC)
    return value.astimezone(UTC)

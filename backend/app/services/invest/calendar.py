"""China A-share & US NYSE/NASDAQ trading calendar (2026-2027 holidays + weekends)."""

from __future__ import annotations

from datetime import date, timedelta

# 2026-2027 China statutory market holidays (excluding weekends, which are always closed)
_CN_HOLIDAYS: frozenset[date] = frozenset(
    {
        # 2026 New Year's Day
        date(2026, 1, 1),
        date(2026, 1, 2),
        # 2026 Spring Festival (Feb 15 - Feb 23)
        date(2026, 2, 16),
        date(2026, 2, 17),
        date(2026, 2, 18),
        date(2026, 2, 19),
        date(2026, 2, 20),
        date(2026, 2, 23),
        # 2026 Qingming
        date(2026, 4, 6),
        # 2026 Labor Day
        date(2026, 5, 1),
        date(2026, 5, 4),
        date(2026, 5, 5),
        # 2026 Dragon Boat
        date(2026, 6, 19),
        # 2026 Mid-Autumn
        date(2026, 9, 25),
        # 2026 National Day
        date(2026, 10, 1),
        date(2026, 10, 2),
        date(2026, 10, 5),
        date(2026, 10, 6),
        date(2026, 10, 7),
        # 2027 New Year's Day
        date(2027, 1, 1),
        # 2027 Spring Festival (approx Feb 6 - Feb 12)
        date(2027, 2, 8),
        date(2027, 2, 9),
        date(2027, 2, 10),
        date(2027, 2, 11),
        date(2027, 2, 12),
        # 2027 Qingming
        date(2027, 4, 5),
        # 2027 Labor Day
        date(2027, 5, 3),
        date(2027, 5, 4),
        date(2027, 5, 5),
        # 2027 National Day
        date(2027, 10, 1),
        date(2027, 10, 4),
        date(2027, 10, 5),
        date(2027, 10, 6),
        date(2027, 10, 7),
    }
)


def is_cn_trading_day(d: date) -> bool:
    """Return True if `d` is a China A-share trading day (Mon-Fri and not a statutory holiday)."""
    if d.weekday() >= 5:
        return False
    return d not in _CN_HOLIDAYS


# 2026-2027 US NYSE/NASDAQ market holidays (excluding weekends)
_US_HOLIDAYS: frozenset[date] = frozenset(
    {
        # 2026
        date(2026, 1, 1),    # New Year's Day
        date(2026, 1, 19),   # MLK Jr. Day
        date(2026, 2, 16),   # Presidents' Day
        date(2026, 4, 3),    # Good Friday
        date(2026, 5, 25),   # Memorial Day
        date(2026, 6, 19),   # Juneteenth
        date(2026, 7, 3),    # Independence Day (observed)
        date(2026, 9, 7),    # Labor Day
        date(2026, 11, 26),  # Thanksgiving Day
        date(2026, 12, 25),  # Christmas Day
        # 2027
        date(2027, 1, 1),    # New Year's Day
        date(2027, 1, 18),   # MLK Jr. Day
        date(2027, 2, 15),   # Presidents' Day
        date(2027, 3, 26),   # Good Friday
        date(2027, 5, 31),   # Memorial Day
        date(2027, 6, 18),   # Juneteenth (observed)
        date(2027, 7, 5),    # Independence Day (observed)
        date(2027, 9, 6),    # Labor Day
        date(2027, 11, 25),  # Thanksgiving Day
        date(2027, 12, 24),  # Christmas Day (observed)
    }
)


def is_us_trading_day(d: date) -> bool:
    """Return True if `d` is a US NYSE/NASDAQ trading day (Mon-Fri and not a US holiday)."""
    if d.weekday() >= 5:
        return False
    return d not in _US_HOLIDAYS


def is_qdii_us_trading_day(d: date) -> bool:
    """Return True only when both CN A-share and US stock markets are open."""
    return is_cn_trading_day(d) and is_us_trading_day(d)


def next_trading_day(d: date) -> date:
    """Return `d` if it is a CN trading day, otherwise the next CN trading day after `d`."""
    cur = d
    while not is_cn_trading_day(cur):
        cur += timedelta(days=1)
    return cur


def next_qdii_us_trading_day(d: date) -> date:
    """Return `d` if joint CN+US trading day, otherwise next joint CN+US trading day."""
    cur = d
    while not is_qdii_us_trading_day(cur):
        cur += timedelta(days=1)
    return cur

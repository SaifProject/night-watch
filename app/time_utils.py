from datetime import date, timedelta, timezone

from app.models import DHAKA, parse_ts


def epoch(ts: str) -> int:
    dt = parse_ts(ts)
    return int(dt.timestamp()) if dt is not None else 0


def dhaka_hour(ts: str) -> int:
    dt = parse_ts(ts)
    return dt.astimezone(DHAKA).hour if dt is not None else 0


def dhaka_date(ts: str) -> date:
    dt = parse_ts(ts)
    return dt.astimezone(DHAKA).date() if dt is not None else date(1970, 1, 1)


def hour_bucket(ts: str) -> tuple[str, int]:
    d = dhaka_date(ts)
    return (d.isoformat(), dhaka_hour(ts))


def floor_minutes(later: str, earlier: str) -> int:
    return (epoch(later) - epoch(earlier)) // 60


def days_since_dhaka(ts: str, first_seen_str: str) -> int:
    return (dhaka_date(ts) - date.fromisoformat(first_seen_str)).days
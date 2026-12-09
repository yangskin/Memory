from datetime import UTC, datetime


def utc_now() -> datetime:
    return datetime.now(UTC)


def with_timezone(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)

"""한국 시간과 요일. 여러 기능이 같은 기준을 쓰도록 여기에만 둔다."""

from datetime import UTC, date, datetime, timedelta, timezone

# 한국은 서머타임이 없어 고정 +9시간이면 된다 (ZoneInfo는 Windows에 tzdata가 없으면 실패)
KST = timezone(timedelta(hours=9), "KST")

DAYS = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")  # datetime.weekday() 순서
DAY_KO = dict(zip(DAYS, "월화수목금토일", strict=True))


def utc_now() -> datetime:
    return datetime.now(UTC)


def now_kst() -> datetime:
    return datetime.now(KST)


def today_kst(now: datetime | None = None) -> date:
    """한국 날짜. now를 주면 그 시각의 한국 날짜."""
    return (now or utc_now()).astimezone(KST).date()

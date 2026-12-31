from datetime import UTC, date, datetime

import pytest

from app.common.time import today_kst


@pytest.mark.parametrize(
    ("now_utc", "expected"),
    [
        (datetime(2026, 11, 20, 14, 59, tzinfo=UTC), date(2026, 11, 20)),  # 한국 23:59
        (datetime(2026, 11, 20, 15, 0, tzinfo=UTC), date(2026, 11, 21)),  # 한국 다음 날 0시
    ],
)
def test_today_kst_changes_at_korean_midnight(now_utc: datetime, expected: date) -> None:
    assert today_kst(now_utc) == expected

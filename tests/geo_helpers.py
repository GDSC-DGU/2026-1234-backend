"""현재 위치(GPS) 테스트 도우미. 지도 픽셀에서 거꾸로 위경도를 만든다."""

from datetime import UTC, datetime, timedelta

from app.programs.navigation import geo
from app.programs.schemas import UserLocation

# 명세 예시 좌표. 본관과 다향관 사이 실외이고, 가장 가까운 등록 장소는 다향관이다.
OUTDOOR_LAT, OUTDOOR_LNG = 37.55825, 127.00018
OUTDOOR_PLACE = "다향관"


def to_latlng(x: float, y: float) -> tuple[float, float]:
    """geo.to_pixel의 역변환 (2x2 연립방정식)."""
    dx, dy = x - geo.AX_OFFSET, y - geo.AY_OFFSET
    det = geo.AX_LNG * geo.AY_LAT - geo.AX_LAT * geo.AY_LNG
    dlng = (dx * geo.AY_LAT - geo.AX_LAT * dy) / det
    dlat = (geo.AX_LNG * dy - geo.AY_LNG * dx) / det
    return geo.ORIGIN_LAT + dlat, geo.ORIGIN_LNG + dlng


def seconds_ago(seconds: float) -> datetime:
    return datetime.now(UTC) - timedelta(seconds=seconds)


def outdoor(
    accuracy: float | None = 10, age: float | None = 10, floor: int | None = None
) -> UserLocation:
    """실외 위치. parametrize에는 age=None을 쓴다 (수집과 실행 사이에 시간이 흘러 만료되지 않게)."""
    return UserLocation(
        lat=OUTDOOR_LAT,
        lng=OUTDOOR_LNG,
        accuracy_meters=accuracy,
        captured_at=seconds_ago(age) if age is not None else None,
        floor=floor,
    )


def at_pixel(
    x: float, y: float, accuracy: float | None = 10, floor: int | None = None
) -> UserLocation:
    lat, lng = to_latlng(x, y)
    return UserLocation(lat=lat, lng=lng, accuracy_meters=accuracy, floor=floor)

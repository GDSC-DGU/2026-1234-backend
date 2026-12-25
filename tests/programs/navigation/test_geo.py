"""GPS → 캠퍼스 위치 판별 테스트."""

import math
from datetime import UTC, datetime, timedelta

import pytest

from app.programs.navigation import geo
from app.programs.navigation.geo import Confidence, UnavailableReason
from app.programs.navigation.graph import BuildingRecord, CampusGraph
from app.programs.navigation.repository import get_engine
from app.programs.schemas import UserLocation
from tests.geo_helpers import OUTDOOR_LAT, OUTDOOR_LNG, OUTDOOR_PLACE, at_pixel, outdoor, to_latlng

NOW = datetime(2026, 12, 26, 2, 10, tzinfo=UTC)


@pytest.fixture
def graph() -> CampusGraph:
    return get_engine().graph


def building(graph: CampusGraph, name: str) -> BuildingRecord:
    return next(b for b in graph.buildings.values() if b.name == name)


# ---- 좌표 변환 ----


def test_affine_constants_match_frontend() -> None:
    # 프론트 src/features/geolocation/campusCoords.ts와 같은 값이어야 한다. 한쪽만 바꾸지 않는다.
    assert (geo.ORIGIN_LAT, geo.ORIGIN_LNG) == (37.55831221, 127.00025389)
    assert (geo.AX_LNG, geo.AX_LAT, geo.AX_OFFSET) == (356431.555003, 1316.712912, 1418.352135)
    assert (geo.AY_LNG, geo.AY_LAT, geo.AY_OFFSET) == (3703.207511, -442629.442766, 2625.810066)
    assert geo.BASE_PIXELS_PER_METER == 4.011


def test_to_pixel_of_spec_example() -> None:
    assert geo.to_pixel(geo.ORIGIN_LAT, geo.ORIGIN_LNG) == (1418.352135, 2625.810066)
    assert geo.to_pixel(OUTDOOR_LAT, OUTDOOR_LNG) == pytest.approx((1391.9, 2653.1), abs=0.1)


def test_transform_scale_matches_real_meters() -> None:
    """위경도 1m가 지도에서 약 4.011px이고, 북쪽이 위·동쪽이 오른쪽이다."""
    lat_m = 1 / 110_990  # 위도 37.56도에서 1m에 해당하는 도
    lng_m = 1 / (111_320 * math.cos(math.radians(geo.ORIGIN_LAT)))
    x0, y0 = geo.to_pixel(geo.ORIGIN_LAT, geo.ORIGIN_LNG)
    east_x, _ = geo.to_pixel(geo.ORIGIN_LAT, geo.ORIGIN_LNG + 100 * lng_m)
    _, north_y = geo.to_pixel(geo.ORIGIN_LAT + 100 * lat_m, geo.ORIGIN_LNG)

    assert (east_x - x0) / 100 == pytest.approx(geo.BASE_PIXELS_PER_METER, rel=0.02)
    assert (y0 - north_y) / 100 == pytest.approx(geo.BASE_PIXELS_PER_METER, rel=0.02)


# OpenStreetMap 건물 중심 좌표 (2026-12-25 기준, © OpenStreetMap contributors, ODbL)
OSM_CENTERS = {
    "과학관": (37.5572806, 126.9998726),
    "다향관": (37.5586904, 127.0003948),
    "대운동장": (37.556487, 127.0006197),
    "명진관": (37.5576377, 126.9999376),
    "문화관": (37.5578606, 127.0030857),
    "본관": (37.5584993, 126.9995026),
    "사회과학관·경영관": (37.5572915, 127.0027382),
    "상록원": (37.55699, 126.9996313),
    "신공학관": (37.558153, 126.998435),
    "원흥관": (37.5589626, 126.998692),
    "정각원": (37.5574416, 127.001146),
    "정보문화관 P": (37.5595972, 126.9986263),
    "정보문화관 Q": (37.5597353, 126.9982899),
    "중앙도서관": (37.5578539, 126.9991109),
    "체육관": (37.559809, 127.000276),
    "학림관": (37.5602815, 126.9998291),
    "학생회관": (37.5600868, 126.9984477),
    "학술관": (37.558065, 127.0035796),
    "혜화관": (37.5576677, 127.0018667),
}
# 신공학관은 buildings.json의 중심이 OSM보다 서쪽에 있어 다른 건물보다 차이가 크다
OSM_TOLERANCE_METERS = {"신공학관": 18}


@pytest.mark.parametrize("name", OSM_CENTERS)
def test_real_world_coordinates_land_on_the_building(graph: CampusGraph, name: str) -> None:
    b = building(graph, name)
    x, y = geo.to_pixel(*OSM_CENTERS[name])

    distance = math.hypot(x - b.x, y - b.y) / geo.BASE_PIXELS_PER_METER
    assert distance <= OSM_TOLERANCE_METERS.get(name, 10)
    assert b.image_bounds is not None
    assert b.image_bounds.x <= x <= b.image_bounds.x + b.image_bounds.width
    assert b.image_bounds.y <= y <= b.image_bounds.y + b.image_bounds.height


@pytest.mark.parametrize("name", OSM_CENTERS)
def test_real_world_coordinates_are_grounded_to_the_building(graph: CampusGraph, name: str) -> None:
    # 정각원은 법학관·만해관과 범위가 겹치지만 정각원으로 봐야 한다
    lat, lng = OSM_CENTERS[name]

    here = geo.ground_location(graph, UserLocation(lat=lat, lng=lng, accuracy_meters=10))

    assert here.place is not None and here.place.name == name


@pytest.mark.parametrize("name", ["본관", "신공학관", "혜화관", "상록원", "중앙도서관"])
def test_building_center_is_grounded_to_that_building(graph: CampusGraph, name: str) -> None:
    b = building(graph, name)
    assert geo.to_pixel(*to_latlng(b.x, b.y)) == pytest.approx((b.x, b.y), abs=0.01)

    here = geo.ground_location(graph, at_pixel(b.x, b.y))

    assert here.place is not None
    assert here.place.building_id == b.id


# ---- 사용 불가 ----


def test_no_location_is_unavailable(graph: CampusGraph) -> None:
    here = geo.ground_location(graph, None)

    assert here.confidence is Confidence.UNAVAILABLE
    assert here.reason is UnavailableReason.NOT_PROVIDED


@pytest.mark.parametrize(
    ("age_seconds", "usable"), [(0, True), (120, True), (121, False), (-60, True), (-61, False)]
)
def test_captured_at_limit(graph: CampusGraph, age_seconds: int, usable: bool) -> None:
    location = UserLocation(
        lat=OUTDOOR_LAT,
        lng=OUTDOOR_LNG,
        accuracy_meters=10,
        captured_at=NOW - timedelta(seconds=age_seconds),
    )

    here = geo.ground_location(graph, location, now=NOW)

    assert (here.confidence is Confidence.HIGH_CONFIDENCE) is usable
    assert (here.reason is UnavailableReason.STALE) is not usable


def test_naive_captured_at_is_read_as_utc(graph: CampusGraph) -> None:
    location = UserLocation(lat=OUTDOOR_LAT, lng=OUTDOOR_LNG, captured_at=NOW.replace(tzinfo=None))

    here = geo.ground_location(graph, location, now=NOW)

    assert here.confidence is Confidence.HIGH_CONFIDENCE


@pytest.mark.parametrize(
    ("accuracy", "confidence"),
    [
        (None, Confidence.HIGH_CONFIDENCE),
        (30.0, Confidence.HIGH_CONFIDENCE),
        (30.1, Confidence.NEEDS_CONFIRMATION),
        (50.0, Confidence.NEEDS_CONFIRMATION),
        (50.1, Confidence.UNAVAILABLE),
        (250, Confidence.UNAVAILABLE),
    ],
)
def test_accuracy_limits(
    graph: CampusGraph, accuracy: float | None, confidence: Confidence
) -> None:
    assert geo.ground_location(graph, outdoor(accuracy)).confidence is confidence


def test_off_campus_is_unavailable(graph: CampusGraph) -> None:
    here = geo.ground_location(graph, UserLocation(lat=37.5, lng=127.03, accuracy_meters=15))

    assert here.reason is UnavailableReason.OFF_CAMPUS


def test_on_map_but_far_from_walkways_is_unavailable(graph: CampusGraph) -> None:
    x, y = 200.0, 5000.0  # 지도 이미지 안이지만 캠퍼스 남쪽 바깥
    assert graph.snap_location(x, y).distance_px > geo.MAX_SNAP_DISTANCE_PX

    here = geo.ground_location(graph, at_pixel(x, y))

    assert here.reason is UnavailableReason.OFF_CAMPUS


# ---- 실외 고신뢰 ----


def test_outdoor_uses_nearest_place(graph: CampusGraph) -> None:
    here = geo.ground_location(graph, outdoor())

    assert here.confidence is Confidence.HIGH_CONFIDENCE
    assert here.place is not None and here.place.name == OUTDOOR_PLACE
    assert here.accuracy_meters == 10
    assert here.distance_meters == pytest.approx(51, abs=1)


# ---- 건물 안 추정 ----


def test_inside_building_needs_confirmation_with_floors(graph: CampusGraph) -> None:
    b = building(graph, "신공학관")

    here = geo.ground_location(graph, at_pixel(b.x, b.y))

    assert here.confidence is Confidence.NEEDS_CONFIRMATION
    assert here.building == b
    assert [p.name for p in here.candidates] == [
        "신공학관",
        "신공학관 1층",
        "신공학관 3층",
        "신공학관 4층",
        "신공학관 7층",
        "신공학관 9층",
    ]


def test_low_accuracy_outdoor_offers_nearby_places(graph: CampusGraph) -> None:
    here = geo.ground_location(graph, outdoor(accuracy=40))

    assert here.building is None
    assert [p.name for p in here.candidates] == ["다향관", "본관", "명진관"]


def test_building_without_floor_places_offers_only_itself(graph: CampusGraph) -> None:
    # 과학관은 층 도면은 있지만 층별 길안내 장소가 없다
    b = building(graph, "과학관")

    here = geo.ground_location(graph, at_pixel(b.x, b.y))

    assert here.confidence is Confidence.NEEDS_CONFIRMATION
    assert [p.name for p in here.candidates] == ["과학관"]


# ---- 층을 함께 보낸 경우 ----


def test_given_floor_picks_floor_place_of_that_building(graph: CampusGraph) -> None:
    b = building(graph, "신공학관")

    here = geo.ground_location(graph, at_pixel(b.x, b.y, accuracy=40, floor=3))

    assert here.confidence is Confidence.HIGH_CONFIDENCE
    assert here.place is not None and here.place.name == "신공학관 3층"


def test_given_floor_zero_means_outdoor(graph: CampusGraph) -> None:
    b = building(graph, "신공학관")

    here = geo.ground_location(graph, at_pixel(b.x, b.y, floor=0))

    assert here.confidence is Confidence.HIGH_CONFIDENCE
    assert here.place is not None and here.place.floor == 0


def test_given_floor_that_building_does_not_have_needs_confirmation(graph: CampusGraph) -> None:
    # 다른 건물의 같은 층으로 멀리 붙이지 않는다
    b = building(graph, "신공학관")

    inside = geo.ground_location(graph, at_pixel(b.x, b.y, floor=5))
    outside = geo.ground_location(graph, outdoor(floor=3))

    assert inside.confidence is Confidence.NEEDS_CONFIRMATION
    assert inside.building == b
    assert outside.confidence is Confidence.NEEDS_CONFIRMATION
    assert outside.building is None

"""브라우저 GPS(위경도)를 캠퍼스 지도 위의 위치로 바꾸고, 믿을 만한지 판단한다.

LLM 없이 항상 같은 규칙으로 계산한다. 결과는 세 단계다.
- HIGH_CONFIDENCE: 출발지로 바로 쓴다.
- NEEDS_CONFIRMATION: 건물 안일 수 있거나 오차가 커서 사용자에게 확인한다 (GPS로는 층을 모른다).
- UNAVAILABLE: 쓰지 않는다 (오래됨, PC처럼 부정확함, 캠퍼스 밖).
"""

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from app.programs.navigation.graph import BuildingRecord, CampusGraph, PlaceRecord
from app.programs.navigation.search import find_nearest_place
from app.programs.schemas import UserLocation

# WGS84 → campus.png(3000×5333) 픽셀 변환 계수. OSM 건물 중심과 buildings.json을 맞춘 값이다.
# 프론트 src/features/geolocation/campusCoords.ts와 같은 값이므로 한쪽만 바꾸지 않는다.
ORIGIN_LAT = 37.55831221
ORIGIN_LNG = 127.00025389
AX_LNG = 356431.555003
AX_LAT = 1316.712912
AX_OFFSET = 1418.352135
AY_LNG = 3703.207511
AY_LAT = -442629.442766
AY_OFFSET = 2625.810066
BASE_PIXELS_PER_METER = 4.011

# 판별 기준 (실제로 써 보면서 조정한다)
MAX_AGE_SECONDS = 120  # 이보다 오래된 위치는 버린다
MAX_FUTURE_SKEW_SECONDS = 60  # 기기 시계가 빠른 정도까지는 봐준다
CONFIRM_ACCURACY_METERS = 30.0  # 오차가 이보다 크면 확인한다
MAX_ACCURACY_METERS = 50.0  # 오차가 이보다 크면 버린다 (PC의 IP 추정 등)
MAP_MARGIN_PX = 100.0
MAX_SNAP_DISTANCE_PX = 240.0  # 실외 보행로에서 약 60m
NEARBY_CANDIDATE_LIMIT = 3


class Confidence(StrEnum):
    HIGH_CONFIDENCE = "HIGH_CONFIDENCE"
    NEEDS_CONFIRMATION = "NEEDS_CONFIRMATION"
    UNAVAILABLE = "UNAVAILABLE"


class UnavailableReason(StrEnum):
    NOT_PROVIDED = "NOT_PROVIDED"
    STALE = "STALE"
    LOW_ACCURACY = "LOW_ACCURACY"
    OFF_CAMPUS = "OFF_CAMPUS"


@dataclass(frozen=True, slots=True)
class GroundedLocation:
    """GPS를 캠퍼스 장소로 해석한 결과. 원래 위경도는 담지 않는다."""

    confidence: Confidence
    reason: UnavailableReason | None = None  # UNAVAILABLE일 때만
    place: PlaceRecord | None = None  # 가장 가까운 기준 장소. UNAVAILABLE이면 None
    building: BuildingRecord | None = None  # 안에 있을 수 있는 건물. NEEDS_CONFIRMATION일 때만
    candidates: tuple[PlaceRecord, ...] = ()  # 확인할 때 보여 줄 장소. NEEDS_CONFIRMATION일 때만
    accuracy_meters: float | None = None
    distance_meters: float | None = None  # place까지 직선거리


def to_pixel(lat: float, lng: float) -> tuple[float, float]:
    """위경도를 지도 픽셀 (x, y)로 바꾼다."""
    dlat, dlng = lat - ORIGIN_LAT, lng - ORIGIN_LNG
    return (
        AX_LNG * dlng + AX_LAT * dlat + AX_OFFSET,
        AY_LNG * dlng + AY_LAT * dlat + AY_OFFSET,
    )


def ground_location(
    graph: CampusGraph, location: UserLocation | None, now: datetime | None = None
) -> GroundedLocation:
    """GPS를 캠퍼스 장소로 해석하고 세 단계 중 하나로 판별한다."""
    if location is None:
        return _unavailable(UnavailableReason.NOT_PROVIDED)
    if _is_stale(location.captured_at, now or datetime.now(UTC)):
        return _unavailable(UnavailableReason.STALE)
    accuracy = location.accuracy_meters
    if accuracy is not None and accuracy > MAX_ACCURACY_METERS:
        return _unavailable(UnavailableReason.LOW_ACCURACY)
    x, y = to_pixel(location.lat, location.lng)
    if not _is_on_campus(graph, x, y):
        return _unavailable(UnavailableReason.OFF_CAMPUS)

    if location.floor:
        place = _floor_place_at(graph, x, y, location.floor)
        # 그 자리 건물에 그 층이 없으면, 멀리 있는 다른 건물의 같은 층에 붙이지 않고 확인한다
        return _confident(place, x, y, accuracy) if place else _uncertain(graph, x, y, accuracy)
    if location.floor is None and (
        (accuracy is not None and accuracy > CONFIRM_ACCURACY_METERS)
        or _indoor_building_at(graph, x, y)
    ):
        return _uncertain(graph, x, y, accuracy)

    nearest = find_nearest_place(graph, x, y, floor=0)["place"]
    return _confident(graph.places[nearest["id"]], x, y, accuracy)


def _unavailable(reason: UnavailableReason) -> GroundedLocation:
    return GroundedLocation(confidence=Confidence.UNAVAILABLE, reason=reason)


def _confident(place: PlaceRecord, x: float, y: float, accuracy: float | None) -> GroundedLocation:
    return GroundedLocation(
        confidence=Confidence.HIGH_CONFIDENCE,
        place=place,
        accuracy_meters=accuracy,
        distance_meters=_meters_to(place, x, y),
    )


def _uncertain(graph: CampusGraph, x: float, y: float, accuracy: float | None) -> GroundedLocation:
    building = _indoor_building_at(graph, x, y)
    candidates = (
        _building_candidates(graph, building)
        if building is not None
        else _nearby_outdoor_places(graph, x, y)
    )
    return GroundedLocation(
        confidence=Confidence.NEEDS_CONFIRMATION,
        place=candidates[0],
        building=building,
        candidates=candidates,
        accuracy_meters=accuracy,
        distance_meters=_meters_to(candidates[0], x, y),
    )


def _is_stale(captured_at: datetime | None, now: datetime) -> bool:
    if captured_at is None:
        return False
    if captured_at.tzinfo is None:
        captured_at = captured_at.replace(tzinfo=UTC)
    age = (now - captured_at).total_seconds()
    return age > MAX_AGE_SECONDS or age < -MAX_FUTURE_SKEW_SECONDS


def _is_on_campus(graph: CampusGraph, x: float, y: float) -> bool:
    spec = graph.map_spec
    if not (
        -MAP_MARGIN_PX <= x <= spec.width + MAP_MARGIN_PX
        and -MAP_MARGIN_PX <= y <= spec.height + MAP_MARGIN_PX
    ):
        return False
    return graph.snap_location(x, y, floor=0).distance_px <= MAX_SNAP_DISTANCE_PX


def _meters_to(place: PlaceRecord, x: float, y: float) -> float:
    return math.hypot(x - place.x, y - place.y) / BASE_PIXELS_PER_METER


def _buildings_at(graph: CampusGraph, x: float, y: float) -> list[BuildingRecord]:
    """이 점을 포함하는 건물. 가운데에 가까운 건물부터.

    건물 범위는 사각형이라 이웃 건물끼리 겹친다(예: 정각원과 법학관·만해관).
    건물마다 크기가 다르므로 범위 크기에 견준 거리로 비교한다.
    """
    found: list[tuple[float, BuildingRecord]] = []
    for building in graph.buildings.values():
        bounds = building.image_bounds
        if bounds is None:
            continue
        half_w, half_h = bounds.width / 2, bounds.height / 2
        offset = max(
            abs(x - bounds.x - half_w) / half_w,
            abs(y - bounds.y - half_h) / half_h,
        )
        if offset <= 1:
            found.append((offset, building))
    return [building for _, building in sorted(found, key=lambda item: item[0])]


def _indoor_building_at(graph: CampusGraph, x: float, y: float) -> BuildingRecord | None:
    """이 점이 속한 건물에 층 데이터가 있으면 그 건물. 없으면 층을 물을 필요가 없어 None."""
    building = next(iter(_buildings_at(graph, x, y)), None)
    return building if building is not None and building.floors else None


def _floor_places(graph: CampusGraph, building: BuildingRecord) -> list[PlaceRecord]:
    """건물의 층 대표 장소(예: "신공학관 3층"). 강의실은 넣지 않는다."""
    return [
        p
        for p in graph.places.values()
        if p.building_id == building.id and p.category == "BUILDING" and p.floor != 0
    ]


def _floor_place_at(graph: CampusGraph, x: float, y: float, floor: int) -> PlaceRecord | None:
    for building in _buildings_at(graph, x, y):
        places = [p for p in _floor_places(graph, building) if p.floor == floor]
        if places:
            # 동이 나뉜 건물(법학관·만해관)은 가까운 동을 고른다
            return min(places, key=lambda p: _meters_to(p, x, y))
    return None


def _building_candidates(graph: CampusGraph, building: BuildingRecord) -> tuple[PlaceRecord, ...]:
    """건물(실외)과 층 대표 장소. 층별 장소가 없는 건물(과학관 등)은 건물만 돌려준다."""
    outdoor = [p for p in graph.places.values() if p.building_id == building.id and p.floor == 0]
    floors = sorted(_floor_places(graph, building), key=lambda p: (p.floor, p.name))
    return (*outdoor, *floors)


def _nearby_outdoor_places(graph: CampusGraph, x: float, y: float) -> tuple[PlaceRecord, ...]:
    outdoor = [p for p in graph.places.values() if p.floor == 0]
    return tuple(sorted(outdoor, key=lambda p: _meters_to(p, x, y))[:NEARBY_CANDIDATE_LIMIT])

"""길안내 로직. 엔진을 부르고, 에러와 이미지 URL을 우리 API 형식으로 바꾼다.

API(router.py)가 쓰는 함수는 위쪽에, 다른 기능(시간표, 채팅)이 쓰는 함수는 아래쪽에 있다.
AI tool은 tool_service.py, 이름으로 장소를 찾는 부분은 place_lookup.py,
경로 저장·공유는 saved_route_service.py에 있다.
"""

from collections.abc import Callable
from functools import lru_cache
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.exceptions import AppException
from app.common.schemas import ItemsResponse
from app.programs.navigation import geo, place_lookup, repository, saved_route_repository
from app.programs.navigation.engine import Engine
from app.programs.navigation.geo import Confidence, UnavailableReason
from app.programs.navigation.graph import NavigationError
from app.programs.navigation.graph import floor_label as floor_label  # 시간표가 여기서 가져다 쓴다
from app.programs.navigation.place_lookup import to_summary
from app.programs.navigation.schemas import (
    BuildingDetailResponse,
    BuildingSummary,
    MapInfoResponse,
    NearestPlaceResponse,
    PlaceCategory,
    PlaceSummary,
    RoomLocation,
    RouteMode,
    RouteRequest,
    RouteResponse,
)
from app.programs.schemas import UserLocation

# 엔진 데이터의 이미지 URL은 `/static/...`이다. 배포 시 Firebase Hosting이 `/api/**`만
# 백엔드로 넘기므로 `/api/static/...`으로 바꿔서 준다 (app/main.py의 mount와 짝).
ENGINE_STATIC_PREFIX = "/static/"
PUBLIC_STATIC_PREFIX = "/api/static/"


def to_public_url(url: str | None) -> str | None:
    if url is not None and url.startswith(ENGINE_STATIC_PREFIX):
        return PUBLIC_STATIC_PREFIX + url.removeprefix(ENGINE_STATIC_PREFIX)
    return url


def _call[T](fn: Callable[[], T]) -> T:
    """엔진의 NavigationError를 공용 예외로 바꾼다. 상태 코드와 에러 코드는 그대로다."""
    try:
        return fn()
    except NavigationError as exc:
        raise AppException(exc.status, exc.code, exc.message) from exc


def _with_public_urls(data: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {**data, **{key: to_public_url(data.get(key)) for key in keys if key in data}}


def get_map(engine: Engine) -> MapInfoResponse:
    data = _call(engine.get_map)
    return MapInfoResponse.model_validate(_with_public_urls(data, "imageUrl"))


def search_places(
    engine: Engine,
    q: str,
    category: PlaceCategory | None,
    building_id: int | None,
    limit: int,
) -> ItemsResponse[PlaceSummary]:
    data = _call(lambda: engine.search_places(q, category, building_id, limit))
    return ItemsResponse[PlaceSummary].model_validate(data)


def nearest_place(engine: Engine, x: float, y: float, floor: int) -> NearestPlaceResponse:
    data = _call(lambda: engine.nearest_place(x, y, floor))
    return NearestPlaceResponse.model_validate(data)


def find_route(engine: Engine, request: RouteRequest) -> RouteResponse:
    body = request.model_dump(by_alias=True)
    data = _call(lambda: engine.route(body))
    data["segments"] = [_with_public_urls(s, "floorImageUrl") for s in data["segments"]]
    return RouteResponse.model_validate(data)


def list_buildings(engine: Engine) -> ItemsResponse[BuildingSummary]:
    data = _call(engine.list_buildings)
    items = [_with_public_urls(b, "thumbnailUrl") for b in data["items"]]
    return ItemsResponse[BuildingSummary].model_validate({"items": items})


def get_building(engine: Engine, building_id: int) -> BuildingDetailResponse:
    data = _call(lambda: engine.building_detail(building_id))
    data = _with_public_urls(data, "photoUrl")
    data["floors"] = [_with_public_urls(f, "floorImageUrl") for f in data["floors"]]
    return BuildingDetailResponse.model_validate(data)


# ---- 다른 기능이 쓰는 함수 ----

# (프롬프트에 넣을 짧은 이유, 사용자에게 되물을 때의 이유)
UNAVAILABLE_TEXT: dict[UnavailableReason, tuple[str, str]] = {
    UnavailableReason.NOT_PROVIDED: ("제공되지 않음", "현재 위치를 받지 못했어요."),
    UnavailableReason.STALE: (
        "사용할 수 없음 (위치 정보가 오래됨)",
        "현재 위치 정보가 오래되어 쓸 수 없어요.",
    ),
    UnavailableReason.LOW_ACCURACY: (
        "사용할 수 없음 (정확도 낮음)",
        "현재 위치의 정확도가 낮아 출발지를 확인할 수 없어요.",
    ),
    UnavailableReason.OFF_CAMPUS: (
        "사용할 수 없음 (캠퍼스 밖)",
        "현재 위치가 캠퍼스 밖이거나 캠퍼스 보행로에서 멀어요.",
    ),
}


def round_meters(value: float | None) -> int | None:
    return round(value) if value is not None else None


@lru_cache(maxsize=1024)
def locate_room(
    building_name: str | None,
    floor: int | None,
    room_number: str | None = None,
) -> RoomLocation | None:
    """건물 이름과 층(및 선택적 호실 번호)을 길안내 장소로 바꾼다. 건물을 못 찾으면 None.

    시간표를 볼 때마다 수업 수만큼 불린다. 길안내 데이터는 서버가 켜져 있는 동안 바뀌지 않으므로
    찾은 결과를 기억해 둔다.
    """
    return place_lookup.locate_room(repository.get_engine(), building_name, floor, room_number)


def describe_location(location: UserLocation | None) -> str:
    """AI 프롬프트에 넣을 현재 위치 한 줄. 위경도는 넣지 않는다."""
    here = geo.ground_location(repository.get_engine().graph, location)
    if here.reason is not None:
        return f"현재 위치: {UNAVAILABLE_TEXT[here.reason][0]}"
    assert here.place is not None  # reason이 없으면 항상 장소가 있다
    meters = round_meters(here.accuracy_meters)
    accuracy = f"정확도 약 {meters}m" if meters is not None else "정확도 모름"
    if here.confidence is Confidence.NEEDS_CONFIRMATION:
        indoor = "실내 가능, " if here.building is not None else ""
        return f"현재 위치: {here.place.name} 인근 추정 ({indoor}{accuracy})"
    outdoor = " 실외" if here.place.floor == 0 else ""
    return f"현재 위치: {here.place.name} 인근{outdoor} ({accuracy})"


def current_place(location: UserLocation | None) -> PlaceSummary | None:
    """현재 위치를 출발지로 바로 써도 될 때만 가장 가까운 장소를 돌려준다."""
    here = geo.ground_location(repository.get_engine().graph, location)
    if here.confidence is not Confidence.HIGH_CONFIDENCE or here.place is None:
        return None
    return to_summary(here.place)


def get_place(place_id: int) -> PlaceSummary | None:
    place = repository.get_engine().places.get(place_id)
    return PlaceSummary.model_validate(place) if place is not None else None


def route_between(
    from_place_id: int,
    to_place_id: int,
    *,
    mode: RouteMode = "FASTEST",
    avoid_road: bool = False,
    avoid_stairs: bool = False,
) -> RouteResponse:
    """장소 id 두 개 사이의 경로. 실패하면 AppException(NO_ROUTE, SAME_PLACE 등)."""
    request = RouteRequest.model_validate(
        {
            "from": {"placeId": from_place_id},
            "to": {"placeId": to_place_id},
            "options": {"mode": mode, "avoidRoad": avoid_road, "avoidStairs": avoid_stairs},
        }
    )
    return find_route(repository.get_engine(), request)


async def delete_user_data(session: AsyncSession, user_id: int) -> None:
    """회원 탈퇴: 저장한 경로를 지운다 (커밋은 부른 쪽이 한다)."""
    await saved_route_repository.delete_for_user(session, user_id)

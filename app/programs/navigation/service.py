"""길안내 로직. 엔진을 부르고, 에러와 이미지 URL을 우리 API 형식으로 바꾼다.

API(router.py)와 AI tool(tools.py)이 함께 쓴다. tool용 함수는 아래쪽에,
다른 기능(시간표 등)이 쓰는 함수는 맨 아래에 있다.
"""

from collections.abc import Callable
from typing import Any

from app.common.exceptions import AppException
from app.common.schemas import ItemsResponse
from app.programs.navigation import geo, repository
from app.programs.navigation.engine import ApiError, Engine
from app.programs.navigation.geo import Confidence, GroundedLocation, UnavailableReason
from app.programs.navigation.graph import PlaceRecord
from app.programs.navigation.schemas import (
    BuildingDetailResponse,
    BuildingSummary,
    FindRouteInput,
    GetBuildingInput,
    MapInfoResponse,
    NearestPlaceResponse,
    PlaceCategory,
    PlaceSummary,
    RoomLocation,
    RouteMode,
    RouteRequest,
    RouteResponse,
    SearchPlaceInput,
)
from app.programs.schemas import (
    Candidate,
    ToolError,
    ToolNeedClarification,
    ToolOk,
    UserLocation,
)

# 엔진 데이터의 이미지 URL은 `/static/...`이다. 배포 시 Firebase Hosting이 `/api/**`만
# 백엔드로 넘기므로 `/api/static/...`으로 바꿔서 준다 (app/main.py의 mount와 짝).
ENGINE_STATIC_PREFIX = "/static/"
PUBLIC_STATIC_PREFIX = "/api/static/"


def to_public_url(url: str | None) -> str | None:
    if url is not None and url.startswith(ENGINE_STATIC_PREFIX):
        return PUBLIC_STATIC_PREFIX + url.removeprefix(ENGINE_STATIC_PREFIX)
    return url


def _call[T](fn: Callable[[], T]) -> T:
    """엔진의 ApiError를 공용 예외로 바꾼다. 응답 형식은 같다 ({"error": {code, message}})."""
    try:
        return fn()
    except ApiError as exc:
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


# ---- AI tool용 ----
# llm에는 답변 문장에 필요한 요약만 넣는다. 좌표·이미지 같은 화면용 데이터는 ui에 넣는다.

CANDIDATE_LIMIT = 8


def _tool_call[T](fn: Callable[[], T]) -> T:
    """공용 예외를 tool 에러로 바꾼다. 예: NO_ROUTE, SAME_PLACE."""
    try:
        return fn()
    except AppException as exc:
        raise ToolError(exc.code, exc.message) from exc


def floor_label(floor: int) -> str:
    if floor == 0:
        return "실외"
    return f"B{-floor}층" if floor < 0 else f"{floor}층"


def _place_llm(place: PlaceSummary) -> dict[str, Any]:
    return {
        "name": place.name,
        "category": place.category,
        "building": place.building_name,
        "floor": floor_label(place.floor),
    }


def _place_candidate(place: PlaceSummary) -> Candidate:
    extra = [
        text
        for text in (
            place.building_name if place.building_name != place.name else None,
            floor_label(place.floor) if place.floor != 0 else None,
        )
        if text
    ]
    return Candidate(value=place.name, label=place.name, description=", ".join(extra) or None)


def resolve_place(engine: Engine, query: str, field: str) -> PlaceSummary | ToolNeedClarification:
    """장소 이름(줄임말 포함)을 장소 하나로 정한다. 애매하면 후보를 돌려준다."""
    text = query.strip()
    places = _tool_call(lambda: search_places(engine, text, None, None, CANDIDATE_LIMIT)).items
    exact = [p for p in places if p.name == text]
    if len(exact) == 1:
        return exact[0]
    if len(places) == 1:
        return places[0]
    norm_q = _normalize(text)
    exact_room = [
        p
        for p in places
        if p.category == "CLASSROOM"
        and (entry := engine.graph.places.get(p.id)) is not None
        and norm_q in {_normalize(a) for a in (entry.name, *entry.aliases)}
    ]
    if len(exact_room) == 1:
        return exact_room[0]
    if not places:
        raise ToolError("PLACE_NOT_FOUND", f"'{text}'에 맞는 장소가 없습니다.")
    return ToolNeedClarification(
        field=field,
        message="어느 장소인지 골라 주세요.",
        candidates=[_place_candidate(p) for p in places],
    )


# 현재 위치를 못 쓸 때 출발지 후보로 보여 줄 캠퍼스 입구 (places.json의 이름)
DEFAULT_ORIGINS = ("정문", "후문", "동대입구 방향 입구", "충무로 방향 입구")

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


def _to_summary(place: PlaceRecord) -> PlaceSummary:
    return PlaceSummary.model_validate(place.to_summary_dict())


def _meters(value: float | None) -> int | None:
    return round(value) if value is not None else None


def _ask_origin(here: GroundedLocation) -> ToolNeedClarification:
    """현재 위치를 출발지로 바로 쓸 수 없을 때 되묻는다."""
    if here.reason is not None:
        return ToolNeedClarification(
            field="from_place",
            message=f"{UNAVAILABLE_TEXT[here.reason][1]} 출발할 장소(예: 정문)를 알려 주세요.",
            candidates=[Candidate(value=name, label=name) for name in DEFAULT_ORIGINS],
        )
    candidates = [_place_candidate(_to_summary(p)) for p in here.candidates]
    if here.building is None:
        message = "현재 위치가 정확하지 않아요. 가까운 곳 중 어디에서 출발하시나요?"
    elif len(candidates) > 1:
        name = here.building.name
        candidates[0] = candidates[0].model_copy(update={"label": f"{name}(실외)"})
        message = f"현재 {name} 부근으로 확인돼요. 실외이신가요, 아니면 몇 층에 계신가요?"
    else:
        name = here.building.name
        message = f"현재 {name} 부근으로 확인돼요. {name}에서 출발할까요?"
    return ToolNeedClarification(field="from_place", message=message, candidates=candidates)


# LLM이 from_place를 비우지 않고 이런 말을 그대로 넣어도 현재 위치로 본다 (띄어쓰기 무시)
CURRENT_LOCATION_WORDS = frozenset(
    {"현재위치", "내위치", "지금위치", "여기", "이곳", "지금여기", "현위치", "내현재위치"}
)


def _means_current_location(from_place: str) -> bool:
    return _normalize(from_place) in CURRENT_LOCATION_WORDS


def _resolve_origin(
    engine: Engine, from_place: str | None, location: UserLocation | None
) -> tuple[PlaceSummary, dict[str, Any]] | ToolNeedClarification:
    """(출발지, llm에 넣을 출발지 근거). 사용자가 말한 출발지가 현재 위치보다 먼저다."""
    if from_place is not None and _means_current_location(from_place):
        from_place = None
    if from_place is not None:
        origin = resolve_place(engine, from_place, "from_place")
        if isinstance(origin, ToolNeedClarification):
            return origin
        return origin, {"originSource": "place"}

    here = geo.ground_location(engine.graph, location)
    if here.confidence is not Confidence.HIGH_CONFIDENCE or here.place is None:
        return _ask_origin(here)
    return _to_summary(here.place), {
        "originSource": "current_location",
        "originNote": f"현재 위치({here.place.name} 인근) 기준",
        "originAccuracyMeters": _meters(here.accuracy_meters),
        "originDistanceMeters": _meters(here.distance_meters),
    }


def find_route_tool(
    engine: Engine, args: FindRouteInput, location: UserLocation | None = None
) -> ToolOk | ToolNeedClarification:
    resolved = _resolve_origin(engine, args.from_place, location)
    if isinstance(resolved, ToolNeedClarification):
        return resolved
    origin, origin_info = resolved
    destination = resolve_place(engine, args.to_place, "to_place")
    if isinstance(destination, ToolNeedClarification):
        return destination
    if origin.id == destination.id:
        if origin_info["originSource"] == "current_location":
            raise ToolError("SAME_PLACE", f"현재 위치가 이미 {destination.name} 인근입니다.")
        raise ToolError("SAME_PLACE", "출발지와 도착지가 같습니다.")

    request = RouteRequest.model_validate(
        {
            "from": {"placeId": origin.id},
            "to": {"placeId": destination.id},
            "options": {
                "mode": args.mode,
                "avoidRoad": args.avoid_road,
                "avoidStairs": args.avoid_stairs,
                "compare": True,
            },
        }
    )
    route = _tool_call(lambda: find_route(engine, request))
    summary = route.summary
    llm = {
        "from": _place_llm(origin),
        "to": _place_llm(destination),
        **origin_info,
        "options": {
            "mode": args.mode,
            "avoidRoad": args.avoid_road,
            "avoidStairs": args.avoid_stairs,
        },
        "totalSeconds": summary.total_seconds,
        "floorChanges": summary.floor_changes,
        "usesRoad": summary.uses_road,
        "usesShortcut": summary.uses_shortcut,
        "savedSeconds": summary.saved_seconds,
        "steps": [
            {"action": step.action, "text": step.text, "seconds": step.seconds}
            for step in route.steps
        ],
        # 호실·층 데이터가 없으면 건물까지 안내하므로, 요청한 이름과 to.name을 비교할 수 있게 둔다
        "requested": {"from": args.from_place, "to": args.to_place},
        "note": (
            "지도와 경로선은 화면 카드로 함께 보여 준다. 답변에는 걸리는 시간과 주요 단계만 쓴다. "
            "requested의 호실·층과 from/to의 이름이 다르면, 그 호실·층은 길안내 데이터가 없어 "
            "건물(또는 층)까지만 안내한다고 짧게 알린다."
        ),
    }
    ui = {
        "request": request.model_dump(mode="json", by_alias=True),
        "route": route.model_dump(mode="json", by_alias=True),
    }
    return ToolOk(llm=llm, ui=ui)


def get_current_location_tool(engine: Engine, location: UserLocation | None) -> ToolOk:
    here = geo.ground_location(engine.graph, location)
    if here.reason is not None:
        note = f"{UNAVAILABLE_TEXT[here.reason][1]} 위치를 지어내지 말고 이 이유를 알려 준다."
    elif here.confidence is Confidence.NEEDS_CONFIRMATION:
        note = "추정한 위치다. 추정이라고 밝힌다. 몇 층인지는 GPS로 알 수 없다."
    else:
        note = "'OO 인근'이라고 답한다. 정확한 지점이 아니라 가장 가까운 장소다."
    return ToolOk(
        llm={
            "confidence": here.confidence.value,
            "place": _place_llm(_to_summary(here.place)) if here.place else None,
            "accuracyMeters": _meters(here.accuracy_meters),
            "distanceMeters": _meters(here.distance_meters),
            "candidates": [p.name for p in here.candidates],
            "note": note,
        }
    )


def search_place_tool(engine: Engine, args: SearchPlaceInput) -> ToolOk:
    places = _tool_call(lambda: search_places(engine, args.query, None, None, args.limit)).items
    return ToolOk(
        llm={
            "query": args.query,
            "places": [_place_llm(p) for p in places],
            "note": None if places else "맞는 장소가 없습니다. 다른 이름이나 줄임말로 다시 찾는다.",
        }
    )


def _normalize(text: str) -> str:
    return "".join(ch for ch in text if not ch.isspace() and ch not in "·_").lower()


def resolve_building(engine: Engine, query: str) -> BuildingSummary | ToolNeedClarification:
    """건물 이름이나 별칭으로 건물 하나를 정한다. 애매하면 후보를 돌려준다."""
    q = _normalize(query)
    buildings = list_buildings(engine).items
    exact = [b for b in buildings if q in {_normalize(n) for n in (b.name, *b.aliases)}]
    if len(exact) == 1:
        return exact[0]
    partial = exact or [
        b for b in buildings if any(q in _normalize(n) for n in (b.name, *b.aliases))
    ]
    if len(partial) == 1:
        return partial[0]
    if not partial:
        raise ToolError("BUILDING_NOT_FOUND", f"'{query.strip()}'에 맞는 건물이 없습니다.")
    return ToolNeedClarification(
        field="building",
        message="어느 건물인지 골라 주세요.",
        candidates=[Candidate(value=b.name, label=b.name) for b in partial[:CANDIDATE_LIMIT]],
    )


def get_building_tool(engine: Engine, args: GetBuildingInput) -> ToolOk | ToolNeedClarification:
    building = resolve_building(engine, args.building)
    if isinstance(building, ToolNeedClarification):
        return building
    detail = _tool_call(lambda: get_building(engine, building.id))
    llm = {
        "name": detail.name,
        "aliases": detail.aliases,
        "phone": detail.phone,
        "operatingHours": detail.operating_hours,
        "floorsWithGuide": [f.label for f in detail.floors],
        "facilities": [
            {"type": f.type, "name": f.name, "floor": f.floor_description}
            for f in detail.facilities
        ],
        "note": "floorsWithGuide는 길안내 데이터가 있는 층이다. 건물의 실제 층수와 다를 수 있다.",
    }
    return ToolOk(llm=llm, ui=detail.model_dump(mode="json", by_alias=True))


# ---- 다른 기능이 쓰는 함수 ----


def _exact_place(engine: Engine, name: str, building_id: int) -> PlaceSummary | None:
    places = search_places(engine, name, None, building_id, 30).items
    return next((p for p in places if p.name == name), None)


def _floor_place(
    engine: Engine, building: BuildingSummary, query: str, floor: int
) -> PlaceSummary | None:
    """그 층의 길안내 장소를 찾는다.

    한 건물에 동이 나뉜 경우(사회과학관·경영관)는 층 장소 이름이 동 이름으로 되어 있다
    (예: "경영관 2층"). 그래서 사용자가 쓴 이름 → 건물 이름 순으로 찾고, 그래도 없으면
    동 이름(별칭) 중 그 층이 있는 곳이 하나뿐일 때만 고른다.
    둘 이상이면 어느 동인지 몰라 고르지 않는다.
    """
    label = floor_label(floor)
    for name in dict.fromkeys((f"{query} {label}", f"{building.name} {label}")):
        place = _exact_place(engine, name, building.id)
        if place is not None:
            return place
    by_alias = {
        place.id: place
        for alias in building.aliases
        if (place := _exact_place(engine, f"{alias} {label}", building.id)) is not None
    }
    return next(iter(by_alias.values())) if len(by_alias) == 1 else None


def locate_room(
    building_name: str | None,
    floor: int | None,
    room_number: str | None = None,
) -> RoomLocation | None:
    """건물 이름과 층(및 선택적 호실 번호)을 길안내 장소로 바꾼다. 건물을 못 찾으면 None.

    등록된 호실이나 그 층의 장소가 있으면 층 단위(FLOOR), 없으면 건물까지(BUILDING) 안내한다.
    """
    if not building_name:
        return None
    engine = repository.get_engine()
    try:
        building = resolve_building(engine, building_name)
    except ToolError:
        return None
    if isinstance(building, ToolNeedClarification):
        return None

    if room_number:
        clean_room = room_number.strip().removesuffix("호").upper()
        matched_room = next(
            (
                p
                for p in engine.graph.places.values()
                if p.building_id == building.id
                and p.category == "CLASSROOM"
                and p.room_number == clean_room
            ),
            None,
        )
        if matched_room is not None:
            return RoomLocation(
                building_id=building.id,
                building_name=building.name,
                floor=matched_room.floor,
                place_id=matched_room.id,
                place_name=matched_room.name,
                precision="FLOOR",
            )

    if floor is not None and floor != 0:
        floor_place = _floor_place(engine, building, building_name.strip(), floor)
        if floor_place is not None:
            return RoomLocation(
                building_id=building.id,
                building_name=building.name,
                floor=floor,
                place_id=floor_place.id,
                place_name=floor_place.name,
                precision="FLOOR",
            )
    building_place = _exact_place(engine, building.name, building.id)
    return RoomLocation(
        building_id=building.id,
        building_name=building.name,
        floor=floor,
        place_id=building_place.id if building_place else None,
        place_name=building_place.name if building_place else None,
        precision="BUILDING",
    )


def describe_location(location: UserLocation | None) -> str:
    """AI 프롬프트에 넣을 현재 위치 한 줄. 위경도는 넣지 않는다."""
    here = geo.ground_location(repository.get_engine().graph, location)
    if here.reason is not None:
        return f"현재 위치: {UNAVAILABLE_TEXT[here.reason][0]}"
    assert here.place is not None  # reason이 없으면 항상 장소가 있다
    meters = _meters(here.accuracy_meters)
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
    return _to_summary(here.place)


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

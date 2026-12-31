"""길안내 AI tool의 로직. 입구는 tools.py다.

llm에는 답변 문장에 필요한 요약만 넣는다. 좌표·이미지 같은 화면용 데이터는 ui에 넣는다.
"""

from collections.abc import Callable
from typing import Any

from app.common.exceptions import AppException
from app.programs.navigation import geo, service
from app.programs.navigation.engine import Engine
from app.programs.navigation.geo import Confidence, GroundedLocation
from app.programs.navigation.graph import floor_label
from app.programs.navigation.place_lookup import (
    normalize_name,
    place_candidate,
    resolve_building,
    resolve_place,
    to_summary,
)
from app.programs.navigation.schemas import (
    FindRouteInput,
    GetBuildingInput,
    PlaceSummary,
    RouteRequest,
    SearchPlaceInput,
)
from app.programs.navigation.service import UNAVAILABLE_TEXT, round_meters
from app.programs.schemas import (
    Candidate,
    ToolError,
    ToolNeedClarification,
    ToolOk,
    UserLocation,
)


def _tool_call[T](fn: Callable[[], T]) -> T:
    """공용 예외를 tool 에러로 바꾼다. 예: NO_ROUTE, SAME_PLACE."""
    try:
        return fn()
    except AppException as exc:
        raise ToolError(exc.code, exc.message) from exc


def _place_llm(place: PlaceSummary) -> dict[str, Any]:
    return {
        "name": place.name,
        "category": place.category,
        "building": place.building_name,
        "floor": floor_label(place.floor),
    }


# 현재 위치를 못 쓸 때 출발지 후보로 보여 줄 캠퍼스 입구 (places.json의 이름)
DEFAULT_ORIGINS = ("정문", "후문", "동대입구 방향 입구", "충무로 방향 입구")


def _ask_origin(here: GroundedLocation) -> ToolNeedClarification:
    """현재 위치를 출발지로 바로 쓸 수 없을 때 되묻는다."""
    if here.reason is not None:
        return ToolNeedClarification(
            field="from_place",
            message=f"{UNAVAILABLE_TEXT[here.reason][1]} 출발할 장소(예: 정문)를 알려 주세요.",
            candidates=[Candidate(value=name, label=name) for name in DEFAULT_ORIGINS],
        )
    candidates = [place_candidate(to_summary(p)) for p in here.candidates]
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
    return normalize_name(from_place) in CURRENT_LOCATION_WORDS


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
    return to_summary(here.place), {
        "originSource": "current_location",
        "originNote": f"현재 위치({here.place.name} 인근) 기준",
        "originAccuracyMeters": round_meters(here.accuracy_meters),
        "originDistanceMeters": round_meters(here.distance_meters),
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
    route = _tool_call(lambda: service.find_route(engine, request))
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
            "place": _place_llm(to_summary(here.place)) if here.place else None,
            "accuracyMeters": round_meters(here.accuracy_meters),
            "distanceMeters": round_meters(here.distance_meters),
            "candidates": [p.name for p in here.candidates],
            "note": note,
        }
    )


def search_place_tool(engine: Engine, args: SearchPlaceInput) -> ToolOk:
    places = _tool_call(
        lambda: service.search_places(engine, args.query, None, None, args.limit)
    ).items
    return ToolOk(
        llm={
            "query": args.query,
            "places": [_place_llm(p) for p in places],
            "note": None if places else "맞는 장소가 없습니다. 다른 이름이나 줄임말로 다시 찾는다.",
        }
    )


def get_building_tool(engine: Engine, args: GetBuildingInput) -> ToolOk | ToolNeedClarification:
    building = resolve_building(engine, args.building)
    if isinstance(building, ToolNeedClarification):
        return building
    detail = _tool_call(lambda: service.get_building(engine, building.id))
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

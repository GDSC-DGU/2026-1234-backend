"""이름(줄임말 포함)으로 장소·건물·강의실을 찾는다. service.py와 tool_service.py가 함께 쓴다."""

from app.programs.navigation.engine import Engine
from app.programs.navigation.graph import (
    BuildingRecord,
    NavigationError,
    PlaceRecord,
    floor_label,
)
from app.programs.navigation.schemas import PlaceSummary, RoomLocation
from app.programs.schemas import Candidate, ToolError, ToolNeedClarification

CANDIDATE_LIMIT = 8


def to_summary(place: PlaceRecord) -> PlaceSummary:
    return PlaceSummary.model_validate(place.to_summary_dict())


def place_candidate(place: PlaceSummary) -> Candidate:
    extra = [
        text
        for text in (
            place.building_name if place.building_name != place.name else None,
            floor_label(place.floor) if place.floor != 0 else None,
        )
        if text
    ]
    return Candidate(value=place.name, label=place.name, description=", ".join(extra) or None)


def _search(engine: Engine, query: str, building_id: int | None, limit: int) -> list[PlaceSummary]:
    try:
        found = engine.search_places(query, None, building_id, limit)
    except NavigationError as exc:
        raise ToolError(exc.code, exc.message) from exc
    return [PlaceSummary.model_validate(item) for item in found["items"]]


def normalize_name(text: str) -> str:
    """이름이 같은지 비교할 때 쓴다. 검색용 search.normalize_token과 달리 괄호와 -는 남긴다.

    둘을 합치면 "법학관-만해관"처럼 지금은 못 찾는 이름의 결과가 바뀌어서 따로 둔다.
    """
    return "".join(ch for ch in text if not ch.isspace() and ch not in "·_").lower()


def resolve_place(engine: Engine, query: str, field: str) -> PlaceSummary | ToolNeedClarification:
    """장소 이름(줄임말 포함)을 장소 하나로 정한다. 애매하면 후보를 돌려준다."""
    text = query.strip()
    places = _search(engine, text, None, CANDIDATE_LIMIT)
    exact = [p for p in places if p.name == text]
    if len(exact) == 1:
        return exact[0]
    if len(places) == 1:
        return places[0]
    norm_q = normalize_name(text)
    exact_room = [
        p
        for p in places
        if p.category == "CLASSROOM"
        and (entry := engine.graph.places.get(p.id)) is not None
        and norm_q in {normalize_name(a) for a in (entry.name, *entry.aliases)}
    ]
    if len(exact_room) == 1:
        return exact_room[0]
    if not places:
        raise ToolError("PLACE_NOT_FOUND", f"'{text}'에 맞는 장소가 없습니다.")
    return ToolNeedClarification(
        field=field,
        message="어느 장소인지 골라 주세요.",
        candidates=[place_candidate(p) for p in places],
    )


def resolve_building(engine: Engine, query: str) -> BuildingRecord | ToolNeedClarification:
    """건물 이름이나 별칭으로 건물 하나를 정한다. 애매하면 후보를 돌려준다."""
    q = normalize_name(query)
    if not q:  # 빈 글자는 모든 건물 이름에 들어 있어, 그대로 찾으면 전부 후보가 된다
        raise ToolError("BUILDING_NOT_FOUND", "건물 이름이 비어 있습니다.")
    buildings = engine.graph.buildings.values()
    exact = [b for b in buildings if q in {normalize_name(n) for n in (b.name, *b.aliases)}]
    if len(exact) == 1:
        return exact[0]
    partial = exact or [
        b for b in buildings if any(q in normalize_name(n) for n in (b.name, *b.aliases))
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


def _exact_place(engine: Engine, name: str, building_id: int) -> PlaceSummary | None:
    places = _search(engine, name, building_id, 30)
    return next((p for p in places if p.name == name), None)


def _floor_place(
    engine: Engine, building: BuildingRecord, query: str, floor: int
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
    engine: Engine,
    building_name: str | None,
    floor: int | None,
    room_number: str | None,
) -> RoomLocation | None:
    """건물 이름과 층(및 선택적 호실 번호)을 길안내 장소로 바꾼다. 건물을 못 찾으면 None.

    등록된 호실이나 그 층의 장소가 있으면 층 단위(FLOOR), 없으면 건물까지(BUILDING) 안내한다.
    """
    if not building_name:
        return None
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

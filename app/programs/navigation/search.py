"""캠퍼스 장소·건물·층·호실 스마트 검색 모듈.

지원 기능:
- 건물명·줄임말·동 이름(예: 경영관 ↔ 사회과학관·경영관, 법학관 ↔ 법학관·만해관) 통합 매칭
- 띄어쓰기 무시 매칭 ("신공4층", "혜화관301", "신공 4142호")
- 검색 결과 랭킹: 건물 대표(실외) → 출입구·랜드마크 → 층 대표 → 개별 강의실(CLASSROOM) 순으로 정렬해
  프론트 자동완성(limit=8)과 건물 출발/도착 지정(limit=20)이 호실 목록에 묻히지 않게 보장
- 미등록 호실 번호·층을 검색해도 해당 건물의 층 대표 장소로 폴백 매칭
  (그 층의 길안내 데이터도 없으면 건물 대표 장소로)
"""

from __future__ import annotations

import math
import re
from typing import Any

from app.programs.navigation.graph import CampusGraph, NavigationError, PlaceRecord

COMPACT_STRIP_RE = re.compile(r"[\s·_()-]+")
# bldg는 공백이 아닌 글자로 끝낸다. `.+?\s*`로 쓰면 둘 다 공백을 먹을 수 있어서
# 공백이 길게 이어질 때 시간이 길이의 제곱으로 늘어난다.
ROOM_QUERY_RE = re.compile(
    r"^(?P<bldg>.*?\S)\s*(?P<bsmt>B?)(?P<floor>[1-9])(?P<rest>\d{2,3})호?$", re.I
)
# '신공학관 5층', '혜화관 B1층', '혜화관 지하1층'
FLOOR_QUERY_RE = re.compile(
    r"^(?P<bldg>.*?\S)\s*(?P<bsmt>B|지하\s*)?(?P<floor>[1-9]\d?)\s*층$", re.I
)


def normalize_token(text: str) -> str:
    return COMPACT_STRIP_RE.sub("", text).lower()


def _category_tier(place: PlaceRecord) -> int:
    """같은 매칭 점수일 때 상위 대표 장소를 먼저 보여 주기 위한 우선순위."""
    if place.category in ("BUILDING", "LIBRARY", "CAFETERIA") and place.floor == 0:
        return 0
    if place.category in ("LANDMARK", "ENTRANCE"):
        return 1
    if place.category == "BUILDING" and place.floor != 0:
        return 2
    if place.category == "FACILITY":
        return 3
    return 4  # CLASSROOM


def _place_search_blob(graph: CampusGraph, place: PlaceRecord) -> tuple[str, str]:
    building = graph.buildings.get(place.building_id) if place.building_id else None
    parts = [
        place.name,
        *place.aliases,
        *(building.aliases if building else ()),
        building.name if building else "",
        place.room_number or "",
        f"{place.room_number}호" if place.room_number else "",
    ]
    spaced = " ".join(p for p in parts if p).lower()
    # 띄어쓰기 없는 검색("혜화관301", "신공4142호")을 위해 건물 이름 + 호실 조합을 따로 넣는다.
    # 조각을 '|'로 나눠 두어야 이웃한 조각이 이어 붙어 생기는 거짓 일치가 없다
    # (예: '514' + '514호' → '514514호' 안에 '5145'가 들어 있어 '5145호' 검색에 걸렸다).
    if place.room_number and building:
        parts += [f"{b}{place.room_number}" for b in (building.name, *building.aliases)]
    compact = "|".join(normalize_token(p) for p in parts if p)
    return spaced, compact


def _score_place(
    graph: CampusGraph,
    place: PlaceRecord,
    raw_q_lower: str,
    compact_q: str,
    words: list[str],
    compact_words: list[str],
) -> tuple[int, int, int, str] | None:
    spaced_hay, compact_hay = _place_search_blob(graph, place)
    if not (
        all(w in spaced_hay for w in words) or all(cw in compact_hay for cw in compact_words if cw)
    ):
        return None

    name_lower = place.name.lower()
    compact_name = normalize_token(place.name)
    compact_aliases = {normalize_token(a) for a in place.aliases}
    if place.room_number:
        compact_aliases.add(place.room_number.lower())
        compact_aliases.add(f"{place.room_number.lower()}호")

    if name_lower == raw_q_lower or compact_name == compact_q:
        match_rank = 0
    elif compact_q in compact_aliases:
        match_rank = 1
    elif name_lower.startswith(raw_q_lower) or compact_name.startswith(compact_q):
        match_rank = 2
    elif any(a.startswith(compact_q) for a in compact_aliases):
        match_rank = 3
    else:
        match_rank = 4

    return (match_rank, _category_tier(place), abs(place.floor), place.name)


def _fallback_floor_places_for_room(
    graph: CampusGraph,
    raw_query: str,
    category: str | None,
    building_id: int | None,
) -> list[PlaceRecord]:
    """등록되지 않은 호실·층(예: '본관 205호', '신공학관 5층')을 검색하면 해당 층 장소를,
    그 층의 길안내 데이터도 없으면 건물 대표 장소를 돌려준다."""
    if category not in (None, "BUILDING", "CLASSROOM"):
        return []
    match = ROOM_QUERY_RE.match(raw_query.strip()) or FLOOR_QUERY_RE.match(raw_query.strip())
    if not match:
        return []
    bldg_q = normalize_token(match.group("bldg"))
    if not bldg_q:
        return []
    floor_num = int(match.group("floor"))
    target_floor = -floor_num if match.group("bsmt") else floor_num

    matched_buildings = [
        b.id
        for b in graph.buildings.values()
        if (building_id is None or b.id == building_id)
        and any(
            bldg_q == normalize_token(cand) or bldg_q in normalize_token(cand)
            for cand in (b.name, *b.aliases)
        )
    ]
    if not matched_buildings:
        return []

    bset = set(matched_buildings)
    floor_places = [
        p
        for p in graph.places.values()
        if p.building_id in bset and p.floor == target_floor and p.category == "BUILDING"
    ]
    # 동이 나뉜 건물(예: 사회과학관·경영관)은 입력한 동 이름이 들어간 층 장소를 먼저 보여 준다
    floor_places.sort(key=lambda p: (bldg_q not in normalize_token(p.name), p.name))
    if floor_places:
        return floor_places

    # 그 층의 길안내 데이터가 없다 (예: 신공학관 5층) → 건물 대표 장소까지 안내한다
    building_names = {b.id: b.name for b in graph.buildings.values() if b.id in bset}
    return sorted(
        (
            p
            for p in graph.places.values()
            if p.building_id in bset
            and p.category == "BUILDING"
            and p.name == building_names[p.building_id]
        ),
        key=lambda p: p.name,
    )


def search_places(
    graph: CampusGraph,
    q: str,
    category: str | None = None,
    building_id: int | None = None,
    limit: int = 10,
) -> dict[str, list[dict[str, Any]]]:
    cleaned = (q or "").strip()
    if not cleaned:
        raise NavigationError(400, "VALIDATION_ERROR", "q는 1글자 이상이어야 합니다.")

    clamped_limit = max(1, min(30, limit))
    raw_q_lower = cleaned.lower()
    compact_q = normalize_token(cleaned)
    if not compact_q:
        # '·', '-' 같은 구분자만 들어오면 모든 장소가 매칭되므로 결과를 비운다
        return {"items": []}
    # '4142호' -> '4142' 호실 접미사 유연성 확보
    words = [
        w.removesuffix("호") if len(w) >= 4 and w.endswith("호") else w for w in raw_q_lower.split()
    ]
    compact_words = [normalize_token(w) for w in words]

    scored: list[tuple[tuple[int, int, int, str], PlaceRecord]] = []
    for place in graph.places.values():
        if category and place.category != category:
            continue
        if building_id is not None and place.building_id != building_id:
            continue
        rank_key = _score_place(graph, place, raw_q_lower, compact_q, words, compact_words)
        if rank_key is not None:
            scored.append((rank_key, place))

    scored.sort(key=lambda item: item[0])
    results = [place.to_summary_dict() for _, place in scored[:clamped_limit]]

    if not results:
        fallback = _fallback_floor_places_for_room(graph, cleaned, category, building_id)
        results = [place.to_summary_dict() for place in fallback[:clamped_limit]]

    return {"items": results}


def find_nearest_place(
    graph: CampusGraph,
    x: float,
    y: float,
    floor: int = 0,
) -> dict[str, Any]:
    candidates = [p for p in graph.places.values() if p.floor == floor]
    if not candidates:
        raise NavigationError(404, "PLACE_NOT_FOUND", f"floor={floor}에 등록된 장소가 없습니다.")

    best = min(candidates, key=lambda p: (math.hypot(x - p.x, y - p.y), _category_tier(p)))
    dist = math.hypot(x - best.x, y - best.y)
    return {
        "place": best.to_summary_dict(),
        "distancePx": round(dist, 1),
    }

"""새로 작성한 길찾기 엔진(`graph`, `search`, `pathfinder`, `formatter`)과
`chore/map_plus` 구조도 기반 신규 층·강의실·지름길·실내 좌표 스냅 검증 테스트.
"""

from dataclasses import FrozenInstanceError
from typing import Any

import pytest
from httpx import AsyncClient

from app.programs.navigation import place_lookup, service
from app.programs.navigation.formatter import FLAT_WALK_KCAL_PER_SECOND, format_route_response
from app.programs.navigation.repository import STATIC_DIR, get_engine
from app.programs.navigation.schemas import RoomLocation
from app.programs.navigation.search import search_places

pytestmark = pytest.mark.anyio


def test_graph_models_are_immutable() -> None:
    engine = get_engine()
    first_node = next(iter(engine.graph.nodes.values()))
    first_edge = engine.graph.edges[0]

    with pytest.raises(FrozenInstanceError):
        first_node.floor = 99  # type: ignore[misc]

    with pytest.raises(FrozenInstanceError):
        first_edge.seconds = 0.0  # type: ignore[misc]


def test_all_edges_are_bidirectional_and_valid() -> None:
    graph = get_engine().graph
    pairs = {(e.from_node_id, e.to_node_id) for e in graph.edges}

    for u, v in pairs:
        assert u in graph.nodes
        assert v in graph.nodes
        assert (v, u) in pairs, f"단방향 누락 간선 발견: {u} -> {v}"


@pytest.mark.parametrize(
    ("building_id", "expected_floors"),
    [
        (7, [1, 2, 3, 4]),  # 법학관·만해관 1~4F
        (9, [-1, 1, 2, 3, 4, 5]),  # 사회과학관·경영관 B1, 1~5F
        (11, [1, 3, 4, 7, 9]),  # 신공학관
        (12, [1, 2, 3, 4, 5]),  # 원흥관 1~5F
        (21, [1, 2, 3, 4, 5]),  # 혜화관 1~5F
    ],
)
async def test_updated_buildings_serve_all_floor_images(
    client: AsyncClient,
    building_id: int,
    expected_floors: list[int],
) -> None:
    response = await client.get(f"/api/v1/buildings/{building_id}")
    assert response.status_code == 200
    body = response.json()

    assert [f["floor"] for f in body["floors"]] == expected_floors
    for fl in body["floors"]:
        assert fl["floorImageUrl"].startswith("/api/static/floor/")
        assert fl["floorImageBounds"]["width"] > 0
        assert fl["floorImageBounds"]["height"] > 0
        rel_path = fl["floorImageUrl"].removeprefix("/api/static/")
        assert (STATIC_DIR / rel_path).is_file()

        img_resp = await client.get(fl["floorImageUrl"])
        assert img_resp.status_code == 200
        assert img_resp.headers["content-type"] == "image/png"


async def test_search_ranking_keeps_building_and_floors_above_classrooms(
    client: AsyncClient,
) -> None:
    # 프론트 건물 출발/도착 지정(limit=20)과 자동완성(limit=8)이 수십 개 강의실에 묻히지 않아야 한다
    res = await client.get("/api/v1/places", params={"q": "신공학관", "limit": 8})
    items = res.json()["items"]

    assert items[0]["name"] == "신공학관"
    assert items[0]["floor"] == 0
    floor_names = {it["name"] for it in items[1:6]}
    assert {"신공학관 1층", "신공학관 3층", "신공학관 4층"} <= floor_names


@pytest.mark.parametrize(
    ("query", "expected_substr", "expected_floor"),
    [
        ("신공 4142", "신공학관 4142호", 4),
        ("대강당", "신공학관 4142호", 4),
        ("혜화관301", "혜화관 301호", 3),
        ("혜화관 530호", "혜화관 530호", 5),
        ("법학관 451", "법학관 451호", 4),
        ("경영관 B191", "경영관 B191호", -1),
        ("경영관 571호", "경영관 571호", 5),
        ("사회과학관 309호", "사회과학관 309호", 3),
        ("원흥관 505호", "원흥관 505호", 5),
        # 개별 호실 미등록 건물이라도 층 데이터가 있으면 해당 층 대표 장소로 폴백
        ("본관 205호", "본관 2층", 2),
    ],
)
async def test_smart_classroom_and_fallback_search(
    client: AsyncClient,
    query: str,
    expected_substr: str,
    expected_floor: int,
) -> None:
    res = await client.get("/api/v1/places", params={"q": query, "limit": 5})
    assert res.status_code == 200
    items = res.json()["items"]
    assert items, f"No search result for {query!r}"
    assert expected_substr in items[0]["name"]
    assert items[0]["floor"] == expected_floor


async def test_classroom_to_classroom_route_includes_floor_plans_and_arrival_hint(
    client: AsyncClient,
) -> None:
    from_res = await client.get("/api/v1/places", params={"q": "혜화관 218호", "limit": 3})
    to_res = await client.get("/api/v1/places", params={"q": "신공 4142호", "limit": 3})
    from_id = from_res.json()["items"][0]["id"]
    to_id = to_res.json()["items"][0]["id"]

    route_res = await client.post(
        "/api/v1/routes",
        json={
            "from": {"placeId": from_id},
            "to": {"placeId": to_id},
            "options": {"mode": "FASTEST", "compare": True},
        },
    )
    assert route_res.status_code == 200
    route = route_res.json()

    floor_urls = [s["floorImageUrl"] for s in route["segments"] if s["floorImageUrl"]]
    assert "/api/static/floor/hyehwa_2.png" in floor_urls
    assert "/api/static/floor/shingong_4.png" in floor_urls

    arrive_step = route["steps"][-1]
    assert arrive_step["action"] == "ARRIVE"
    assert "4142호" in arrive_step["text"]
    assert "엘리베이터" in arrive_step["text"]


async def test_shortcut_route_activates_shortcut_flags_and_saved_seconds(
    client: AsyncClient,
) -> None:
    # 원흥관 509호 -> 신공학관 9101호: 원흥관-신공학관 5층 야외 연결통로 지름길 이용
    from_id = (await client.get("/api/v1/places", params={"q": "원흥관 509호", "limit": 1})).json()[
        "items"
    ][0]["id"]
    to_id = (await client.get("/api/v1/places", params={"q": "신공 9101호", "limit": 1})).json()[
        "items"
    ][0]["id"]

    res = await client.post(
        "/api/v1/routes",
        json={
            "from": {"placeId": from_id},
            "to": {"placeId": to_id},
            "options": {"compare": True},
        },
    )
    assert res.status_code == 200
    body = res.json()

    assert body["summary"]["usesShortcut"] is True
    assert body["summary"]["savedSeconds"] is not None
    assert body["summary"]["savedSeconds"] > 30
    shortcut_names = {s["name"] for s in body["segments"] if s["isShortcut"]}
    assert "원흥관-신공학관 연결통로" in shortcut_names


def test_locate_room_supports_newly_added_floors_and_rooms() -> None:
    hyehwa_3f = service.locate_room("혜화관", 3)
    assert hyehwa_3f is not None
    assert hyehwa_3f.precision == "FLOOR"
    assert hyehwa_3f.place_name == "혜화관 3층"

    law_4f = service.locate_room("법학관", 4)
    assert law_4f is not None
    assert law_4f.precision == "FLOOR"
    assert law_4f.place_name == "법학관 4층"

    biz_b1 = service.locate_room("경영관", -1)
    assert biz_b1 is not None
    assert biz_b1.precision == "FLOOR"
    assert biz_b1.place_name == "경영관 B1층"

    exact_room = service.locate_room("신공", 4, "4142")
    assert exact_room is not None
    assert exact_room.precision == "FLOOR"
    assert exact_room.place_name is not None
    assert "4142호" in exact_room.place_name


def test_snap_location_projects_arbitrary_indoor_coordinate_onto_corridor() -> None:
    engine = get_engine()
    snapped = engine.snap_location(x=1978.0, y=2940.0, floor=3, building_id=21)

    assert snapped.floor == 3
    assert snapped.building_id == 21
    assert snapped.nearest_node_id in engine.graph.nodes
    assert snapped.distance_px < 30.0


@pytest.mark.parametrize(
    ("query", "first"),
    [("사회과학관 205호", "사회과학관 2층"), ("경영관 205호", "경영관 2층")],
)
def test_room_fallback_puts_typed_wing_first(query: str, first: str) -> None:
    # 동이 나뉜 건물은 입력한 동 이름이 들어간 층을 먼저 보여 준다 (이름순이면 경영관이 늘 먼저)
    items = search_places(get_engine().graph, query)["items"]

    assert items[0]["name"] == first


@pytest.mark.parametrize("query", ["·", "-", " - ", "()"])
def test_separator_only_query_returns_nothing(query: str) -> None:
    assert search_places(get_engine().graph, query)["items"] == []


def test_same_node_rooms_have_kcal_matching_walk_time() -> None:
    # 같은 복도 노드를 쓰는 옆 강의실(혜화관 105호 → 107호)은 간선이 없어도
    # 시간·칼로리를 함께 보정한다
    graph = get_engine().graph
    src = next(p for p in graph.places.values() if p.name == "혜화관 105호")
    dst = next(p for p in graph.places.values() if p.name == "혜화관 107호")
    assert src.node_id == dst.node_id

    summary = format_route_response(graph, src, dst, [])["summary"]

    assert summary["totalSeconds"] >= 5
    assert summary["totalKcal"] == round(summary["totalSeconds"] * FLAT_WALK_KCAL_PER_SECOND, 1)
    assert summary["totalKcal"] > 0


@pytest.mark.parametrize(
    "query",
    ["신공학관 5145", "신공학관 5145호", "신공학관5145", "신공학관 5층", "신공 6층"],
)
def test_room_or_floor_without_guide_data_falls_back_to_building(query: str) -> None:
    # 신공학관 5·6층은 길안내 데이터가 없다 → 못 찾는다고 하지 않고 건물까지 안내한다
    items = search_places(get_engine().graph, query)["items"]

    assert [item["name"] for item in items] == ["신공학관"]


def test_floor_query_uses_floor_place_when_it_exists() -> None:
    items = search_places(get_engine().graph, "혜화관 3층")["items"]

    assert items[0]["name"] == "혜화관 3층"


@pytest.mark.parametrize("query", ["5145호", "5145"])
def test_room_number_does_not_match_across_joined_words(query: str) -> None:
    # 예전에는 '514' + '514호'가 이어 붙어 '514514호' 안의 '5145'로 혜화관 514호가 걸렸다
    names = [item["name"] for item in search_places(get_engine().graph, query)["items"]]

    assert "혜화관 514호" not in names
    assert "법학관 451호" not in names


@pytest.mark.parametrize("query", ["혜화관301", "혜화관 301"])
def test_compact_building_and_room_still_match(query: str) -> None:
    items = search_places(get_engine().graph, query)["items"]

    assert items[0]["name"] == "혜화관 301호"


@pytest.mark.parametrize(("from_id", "to_id"), [(125, 25), (25, 125)])
async def test_manhae_first_floor_links_to_hyehwa_fourth_floor(
    client: AsyncClient, from_id: int, to_id: int
) -> None:
    # 만해관 동측 입구는 1층으로 들어간다 (만해관 1층 = 125, 혜화관 4층 = 25).
    # 혜화관 4층 입구와 이어진 길로, 건물 안에서 층을 오르내리지 않고 바로 오간다
    response = await client.post(
        "/api/v1/routes", json={"from": {"placeId": from_id}, "to": {"placeId": to_id}}
    )

    assert response.status_code == 200
    route = response.json()
    assert route["summary"]["floorChanges"] == 0
    assert route["summary"]["totalSeconds"] < 60
    assert all(seg["floor"] in (0, 1) for seg in route["segments"] if seg["buildingId"] == 7)


async def test_floor_changes_ignore_floor_difference_across_outdoors(client: AsyncClient) -> None:
    # 문화관 1층(47) → 만해관 2층(127). 가는 길에 건물 안에서 층을 옮기는 것은 1→3, 1→2 두 번뿐이다.
    # 밖으로 나갔다가 다른 건물의 다른 층으로 들어가는 것은 세지 않는다
    response = await client.post(
        "/api/v1/routes", json={"from": {"placeId": 47}, "to": {"placeId": 127}}
    )

    assert response.status_code == 200
    assert response.json()["summary"]["floorChanges"] == 2


async def test_hyehwa_103_from_fourth_floor_entrance_uses_central_stairs(
    client: AsyncClient,
) -> None:
    # 혜화관 103호는 1층 엘리베이터 앞 남측 복도에 있다 (혜화관 4층 = 25, 103호 = 61).
    # 4층 입구 옆 중앙 계단(4층 728 → 1층 722)으로 내려가야 한다.
    # 끝의 서측 비상계단(779)은 돌아가는 길이다
    response = await client.post(
        "/api/v1/routes", json={"from": {"placeId": 25}, "to": {"placeId": 61}}
    )

    assert response.status_code == 200
    node_ids = [p["nodeId"] for seg in response.json()["segments"] for p in seg["points"]]
    assert {728, 722} <= set(node_ids)
    assert 779 not in node_ids
    assert node_ids[-1] == 754


def test_locate_room_searches_same_room_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    # 시간표를 볼 때마다 수업 수만큼 불려서, 같은 강의실은 다시 찾지 않는다
    searched = []
    original = place_lookup.locate_room

    def counting(*args: Any) -> RoomLocation | None:
        searched.append(args[1:])
        return original(*args)

    monkeypatch.setattr(place_lookup, "locate_room", counting)
    service.locate_room.cache_clear()

    first = service.locate_room("신공학관", 4, "4142")
    second = service.locate_room("신공학관", 4, "4142")
    other = service.locate_room("신공학관", 5, "5145")

    assert first == second
    assert other != first
    assert searched == [("신공학관", 4, "4142"), ("신공학관", 5, "5145")]

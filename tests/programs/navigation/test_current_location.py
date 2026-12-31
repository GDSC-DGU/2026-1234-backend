"""현재 위치로 출발지를 정하는 길안내 tool 테스트."""

import json

import pytest
from httpx import AsyncClient

from app.core.config import Settings
from app.programs.navigation import service, tool_service
from app.programs.navigation.repository import get_engine
from app.programs.navigation.schemas import FindRouteInput
from app.programs.schemas import ToolError, ToolNeedClarification, ToolOk, UserLocation
from tests.geo_helpers import OUTDOOR_LAT, OUTDOOR_LNG, OUTDOOR_PLACE, at_pixel, outdoor

KEY = "test-key"
HEADERS = {"X-Service-Key": KEY}
OFF_CAMPUS = UserLocation(lat=37.5, lng=127.03, accuracy_meters=15)


@pytest.fixture
def settings() -> Settings:
    return Settings(database_url="sqlite+aiosqlite://", service_api_key=KEY)


def inside(name: str, accuracy: float = 35) -> UserLocation:
    b = next(b for b in get_engine().graph.buildings.values() if b.name == name)
    return at_pixel(b.x, b.y, accuracy)


def find(
    location: UserLocation | None, to: str, from_place: str | None = None
) -> ToolOk | ToolNeedClarification:
    args = FindRouteInput(from_place=from_place, to_place=to)
    return tool_service.find_route_tool(get_engine(), args, location)


# ---- 출발지 자동 적용 ----


def test_omitted_origin_uses_current_location() -> None:
    result = find(outdoor(accuracy=12.4), "상록원")

    assert isinstance(result, ToolOk)
    assert result.llm["originSource"] == "current_location"
    assert result.llm["originNote"] == f"현재 위치({OUTDOOR_PLACE} 인근) 기준"
    assert result.llm["originAccuracyMeters"] == 12
    assert result.llm["originDistanceMeters"] == 51


@pytest.mark.parametrize("words", ["현재 위치", "현재위치", "여기", "내 위치"])
def test_current_location_words_in_origin_use_gps(words: str) -> None:
    # LLM이 from_place를 비우지 않고 "현재 위치"를 그대로 넣어도 GPS로 출발한다
    result = find(outdoor(), "상록원", from_place=words)

    assert isinstance(result, ToolOk)
    assert result.llm["originSource"] == "current_location"
    assert result.llm["from"]["name"] == OUTDOOR_PLACE


def test_current_location_words_without_gps_ask_origin() -> None:
    result = find(None, "상록원", from_place="현재 위치")

    assert isinstance(result, ToolNeedClarification)
    assert result.field == "from_place"


def test_current_location_card_has_same_shape_as_named_origin() -> None:
    here = find(outdoor(), "상록원")
    named = find(None, "상록원", from_place=OUTDOOR_PLACE)

    assert isinstance(here, ToolOk) and isinstance(named, ToolOk)
    assert here.ui == named.ui
    assert here.ui is not None
    assert here.ui["request"]["from"] == {"placeId": 2}
    assert here.ui["route"]["summary"]["from"] == {"id": 2, "name": OUTDOOR_PLACE}


def test_result_never_contains_raw_gps() -> None:
    result = find(outdoor(), "상록원")

    text = result.model_dump_json()
    assert str(OUTDOOR_LAT) not in text
    assert str(OUTDOOR_LNG) not in text


def test_named_origin_ignores_location() -> None:
    result = find(outdoor(), "상록원", from_place="혜화관")

    assert isinstance(result, ToolOk)
    assert result.llm["from"]["name"] == "혜화관"
    assert result.llm["originSource"] == "place"
    assert "originNote" not in result.llm


def test_already_at_destination() -> None:
    with pytest.raises(ToolError) as exc:
        find(inside("상록원", accuracy=10), "상록원")

    assert exc.value.code == "SAME_PLACE"
    assert "현재 위치" in exc.value.message


# ---- 되묻기 ----


def test_inside_building_asks_floor() -> None:
    result = find(inside("신공학관"), "중앙도서관")

    assert isinstance(result, ToolNeedClarification)
    assert result.field == "from_place"
    assert result.message == (
        "현재 신공학관 부근으로 확인돼요. 실외이신가요, 아니면 몇 층에 계신가요?"
    )
    assert [c.label for c in result.candidates][:3] == [
        "신공학관(실외)",
        "신공학관 1층",
        "신공학관 3층",
    ]


@pytest.mark.parametrize(
    "location",
    [
        inside("신공학관"),
        inside("사회과학관·경영관"),
        inside("과학관"),
        outdoor(40, age=None),
        None,
    ],
    ids=["floors", "two-wings", "no-floor-places", "low-accuracy", "missing"],
)
def test_every_candidate_can_be_used_as_origin(location: UserLocation | None) -> None:
    result = find(location, "정각원")

    assert isinstance(result, ToolNeedClarification)
    assert result.candidates
    for candidate in result.candidates:
        assert isinstance(find(None, "정각원", from_place=candidate.value), ToolOk)


def test_building_without_floor_places_does_not_ask_floor() -> None:
    result = find(inside("과학관"), "정문")

    assert isinstance(result, ToolNeedClarification)
    assert "몇 층" not in result.message


@pytest.mark.parametrize(
    ("location", "text"),
    [
        (None, "받지 못했"),
        (OFF_CAMPUS, "캠퍼스 밖"),
        (outdoor(accuracy=250, age=None), "정확도가 낮"),
        (outdoor(age=600), "오래"),
    ],
    ids=["missing", "off-campus", "pc", "stale"],
)
def test_unavailable_location_asks_origin(location: UserLocation | None, text: str) -> None:
    result = find(location, "상록원")

    assert isinstance(result, ToolNeedClarification)
    assert result.field == "from_place"
    assert text in result.message
    assert "정문" in [c.value for c in result.candidates]


# ---- 나 지금 어디야 ----


def test_get_current_location() -> None:
    result = tool_service.get_current_location_tool(get_engine(), outdoor())

    assert result.ui is None
    assert result.llm["confidence"] == "HIGH_CONFIDENCE"
    assert result.llm["place"]["name"] == OUTDOOR_PLACE
    assert result.llm["accuracyMeters"] == 10


def test_get_current_location_inside_building_is_an_estimate() -> None:
    result = tool_service.get_current_location_tool(get_engine(), inside("신공학관"))

    assert result.llm["confidence"] == "NEEDS_CONFIRMATION"
    assert result.llm["place"]["name"] == "신공학관"
    assert "신공학관 3층" in result.llm["candidates"]
    assert "추정" in result.llm["note"]


def test_get_current_location_unavailable() -> None:
    result = tool_service.get_current_location_tool(get_engine(), OFF_CAMPUS)

    assert result.llm["confidence"] == "UNAVAILABLE"
    assert result.llm["place"] is None
    assert "캠퍼스 밖" in result.llm["note"]


# ---- 프롬프트용 한 줄 ----


@pytest.mark.parametrize(
    ("location", "line"),
    [
        (outdoor(12.4, age=None), "현재 위치: 다향관 인근 실외 (정확도 약 12m)"),
        (outdoor(None, age=None), "현재 위치: 다향관 인근 실외 (정확도 모름)"),
        (inside("신공학관", 38), "현재 위치: 신공학관 인근 추정 (실내 가능, 정확도 약 38m)"),
        (outdoor(38, age=None), "현재 위치: 다향관 인근 추정 (정확도 약 38m)"),
        (None, "현재 위치: 제공되지 않음"),
        (OFF_CAMPUS, "현재 위치: 사용할 수 없음 (캠퍼스 밖)"),
    ],
)
def test_describe_location(location: UserLocation | None, line: str) -> None:
    assert service.describe_location(location) == line


# ---- /api/v1/skills ----


@pytest.mark.anyio
async def test_skills_api_keeps_find_route_without_location(client: AsyncClient) -> None:
    listed = (await client.get("/api/v1/skills", headers=HEADERS)).json()["items"]
    response = await client.post(
        "/api/v1/skills/navigation_find_route/invoke",
        json={"arguments": {"to_place": "상록원"}},
        headers=HEADERS,
    )

    tools = {t["name"]: t for t in listed}
    assert tools["navigation_find_route"]["inputSchema"]["required"] == ["to_place"]
    # 이 경로에는 위치도 사용자도 없으므로 항상 실패할 tool은 보여 주지 않는다
    assert "navigation_get_current_location" not in tools
    assert not [name for name in tools if name.startswith("timetable_")]
    body = response.json()
    assert body["status"] == "need_clarification"
    assert body["field"] == "from_place"
    assert "position" not in json.dumps(body)

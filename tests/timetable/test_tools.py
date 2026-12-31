"""채팅 tool로 시간표 보기 테스트. 에이전트가 부르는 길(invoke_tool + ToolContext)을 그대로 쓴다.

샘플 시간표는 test_next.py와 같다 (월·수 3개, 화·목 2개, 모두 신공학관).
"""

import dataclasses
import json
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.auth.models import User
from app.chat import dependencies
from app.chat.agent import LlmStep, ToolCall, ToolResults, ToolSpec, TranscriptItem
from app.core.config import Settings
from app.core.database import get_session
from app.main import app
from app.programs import service as programs_service
from app.programs.registry import default_registry, load_programs
from app.programs.result_store import MemoryResultStore
from app.programs.schemas import (
    InvokeErrorResponse,
    InvokeOkResponse,
    InvokeResponse,
    ToolContext,
)
from app.timetable import service as timetable_service
from app.timetable.service import KST
from tests.conftest import auth
from tests.geo_helpers import OUTDOOR_PLACE, at_pixel, outdoor

pytestmark = pytest.mark.anyio

ALICE_EMAIL = "alice@dgu.ac.kr"
ALICE = auth(ALICE_EMAIL)
EXCEL_GRID = (Path(__file__).parent / "fixtures" / "excel_grid_paste.txt").read_text(
    encoding="utf-8"
)


def kst(day: int, hour: int, minute: int = 0) -> datetime:
    """2026-11-23(월) ~ 29(일) 중 하루."""
    return datetime(2026, 11, day, hour, minute, tzinfo=KST)


@pytest.fixture
def set_now(monkeypatch: pytest.MonkeyPatch) -> Callable[[datetime], None]:
    def setter(value: datetime) -> None:
        monkeypatch.setattr(timetable_service, "now_kst", lambda: value)

    return setter


@pytest.fixture
async def ctx(client: AsyncClient) -> AsyncIterator[ToolContext]:
    """alice의 채팅 문맥. API를 한 번 불러 사용자를 만든 뒤, 같은 DB의 세션을 연다."""
    await client.get("/api/v1/timetables/me", headers=ALICE)
    sessions = app.dependency_overrides[get_session]()
    session = await anext(sessions)  # type: ignore[call-overload]
    user = (await session.execute(select(User).where(User.email == ALICE_EMAIL))).scalar_one()
    yield ToolContext(user=user, session=session)
    await sessions.aclose()  # type: ignore[attr-defined]


@pytest.fixture
async def timetable(client: AsyncClient) -> None:
    preview = await client.post(
        "/api/v1/timetables/parse", json={"text": EXCEL_GRID}, headers=ALICE
    )
    await client.put(
        "/api/v1/timetables/me", json={"courses": preview.json()["courses"]}, headers=ALICE
    )


async def invoke(
    name: str, arguments: dict[str, Any], context: ToolContext | None
) -> InvokeResponse:
    load_programs()
    store = MemoryResultStore(ttl_seconds=60, max_items=10)
    return await programs_service.invoke_tool(default_registry, store, name, arguments, 5, context)


async def invoke_ok(name: str, ctx: ToolContext, **arguments: Any) -> InvokeOkResponse:
    response = await invoke(name, arguments, ctx)
    assert isinstance(response, InvokeOkResponse), response
    return response


@pytest.mark.parametrize("name", ["timetable_get_courses", "timetable_get_next_course"])
async def test_needs_logged_in_user(name: str) -> None:
    # AI 서비스가 /api/v1/skills로 부르면 사용자를 모른다
    response = await invoke(name, {}, None)

    assert isinstance(response, InvokeErrorResponse)
    assert response.error.code == "LOGIN_REQUIRED"


async def test_empty_timetable_tells_how_to_register(ctx: ToolContext, set_now: Callable) -> None:
    set_now(kst(23, 9))

    courses = await invoke_ok("timetable_get_courses", ctx)
    upcoming = await invoke_ok("timetable_get_next_course", ctx)

    assert courses.llm["courses"] == []
    assert "등록된 시간표가 없다" in courses.llm["note"]
    assert upcoming.llm["next"] is None
    assert upcoming.result_id is None


async def test_courses_of_one_day_in_time_order(ctx: ToolContext, timetable: None) -> None:
    response = await invoke_ok("timetable_get_courses", ctx, date="2026-11-24")  # 화

    assert response.llm["day"] == "화요일"
    names = [c["name"] for c in response.llm["courses"]]
    assert names == ["암호학과네트워크보안", "데이터베이스설계"]
    first = response.llm["courses"][0]
    assert first["startTime"] == "13:00"
    assert first["building"] == "신공학관"
    assert first["placeName"] == "신공학관"
    # 수업 사이 길안내에는 placeName을 쓰라고 알려 준다
    assert "placeName" in response.llm["note"]
    assert "navigation_find_route" in response.llm["note"]


async def test_whole_week_and_day_without_classes(ctx: ToolContext, timetable: None) -> None:
    week = await invoke_ok("timetable_get_courses", ctx)
    sunday = await invoke_ok("timetable_get_courses", ctx, date="2026-11-29")

    assert week.llm["day"] == "전체"
    assert week.llm["courses"][0]["name"] == "소프트웨어공학"  # 월 10:30이 가장 먼저
    assert [c["day"] for c in week.llm["courses"]][-1] == "목요일"
    assert sunday.llm["courses"] == []
    assert sunday.llm["note"] == "이 요일에는 수업이 없다."


async def test_next_course_without_origin_points_to_navigation(
    ctx: ToolContext, set_now: Callable, timetable: None
) -> None:
    set_now(kst(23, 9))  # 월 09:00, 첫 수업 전

    response = await invoke_ok("timetable_get_next_course", ctx)

    assert response.llm["next"]["name"] == "소프트웨어공학"
    assert response.llm["startsInMinutes"] == 90
    assert response.llm["origin"] is None
    assert response.llm["route"] is None
    assert "navigation_find_route" in response.llm["note"]
    assert response.result_id is not None  # 다음 수업 카드는 경로가 없어도 나간다


async def test_next_course_with_route_from_previous_class(
    client: AsyncClient, ctx: ToolContext, set_now: Callable, timetable: None
) -> None:
    extra = {
        "name": "교양",
        "day": "MON",
        "startTime": "18:00",
        "endTime": "19:00",
        "buildingName": "혜화관",
        "roomNumber": "301",
    }
    await client.post("/api/v1/timetables/me/courses", json=extra, headers=ALICE)
    set_now(kst(23, 17, 30))  # 월 17:30, 인공지능(신공학관) 끝남

    response = await invoke_ok("timetable_get_next_course", ctx, avoid_stairs=False)

    assert response.llm["next"]["name"] == "교양"
    assert response.llm["origin"] == {"placeName": "신공학관", "source": "PREVIOUS_CLASS"}
    assert response.llm["route"]["totalSeconds"] > 0
    assert response.llm["route"]["steps"]
    assert "화면 카드" in response.llm["note"]
    assert "신공학관에서 걸어서 약" in response.llm["summary"]


async def test_next_course_uses_current_location_without_class_origin(
    ctx: ToolContext, set_now: Callable, timetable: None
) -> None:
    set_now(kst(23, 9))  # 월 09:00, 첫 수업 전이라 수업 출발지가 없다
    here = dataclasses.replace(ctx, location=outdoor())

    response = await invoke_ok("timetable_get_next_course", here)

    assert response.llm["origin"] == {"placeName": OUTDOOR_PLACE, "source": "CURRENT_LOCATION"}
    assert response.llm["route"]["totalSeconds"] > 0
    assert f"현재 위치({OUTDOOR_PLACE} 인근)에서 걸어서 약" in response.llm["summary"]


async def test_next_course_prefers_previous_class_over_location(
    client: AsyncClient, ctx: ToolContext, set_now: Callable, timetable: None
) -> None:
    set_now(kst(23, 12, 1))
    before = await invoke_ok("timetable_get_next_course", ctx)
    assert before.llm["origin"] is not None

    after = await invoke_ok(
        "timetable_get_next_course", dataclasses.replace(ctx, location=outdoor())
    )

    assert after.llm == before.llm


async def test_next_course_from_current_location_beats_previous_class(
    ctx: ToolContext, set_now: Callable, timetable: None
) -> None:
    # 오전 수업이 끝나고 실외에 있을 때 "현재 위치에서 다음 수업 가는 길"을 물은 경우
    set_now(kst(23, 12, 1))
    here = dataclasses.replace(ctx, location=outdoor())

    response = await invoke_ok("timetable_get_next_course", here, from_current_location=True)

    assert response.llm["origin"] == {"placeName": OUTDOOR_PLACE, "source": "CURRENT_LOCATION"}
    assert response.llm["route"]["totalSeconds"] > 0
    assert f"현재 위치({OUTDOOR_PLACE} 인근)에서 걸어서 약" in response.llm["summary"]


async def test_next_course_from_current_location_without_gps_does_not_use_classroom(
    ctx: ToolContext, set_now: Callable, timetable: None
) -> None:
    # 현재 위치를 못 쓰면 직전 수업 강의실로 대신하지 않고, 못 쓴 이유와 함께 출발지를 묻는다
    set_now(kst(23, 12, 1))
    here = dataclasses.replace(ctx, location=outdoor(accuracy=40))

    response = await invoke_ok("timetable_get_next_course", here, from_current_location=True)

    assert response.llm["origin"] is None
    assert response.llm["route"] is None
    assert "현재 위치에서 출발하길 원했지만" in response.llm["note"]
    assert "navigation_find_route" in response.llm["note"]


async def test_next_course_ignores_uncertain_location(
    ctx: ToolContext, set_now: Callable, timetable: None
) -> None:
    set_now(kst(23, 9))
    here = dataclasses.replace(ctx, location=outdoor(accuracy=40))

    response = await invoke_ok("timetable_get_next_course", here)

    assert response.llm["origin"] is None
    assert "navigation_find_route" in response.llm["note"]


async def test_next_course_when_already_near_classroom(
    ctx: ToolContext, set_now: Callable, timetable: None
) -> None:
    set_now(kst(23, 9))
    here = dataclasses.replace(ctx, location=at_pixel(703, 2696, floor=0))  # 신공학관

    response = await invoke_ok("timetable_get_next_course", here)

    assert response.llm["routeError"] == "SAME_PLACE"
    assert "이미 신공학관 인근" in response.llm["summary"]


class ScriptedLlm:
    """정해 둔 응답을 차례로 돌려주는 가짜 LLM (실제 게이트웨이를 부르지 않는다)."""

    def __init__(self, steps: list[LlmStep]) -> None:
        self._steps = list(steps)
        self.transcripts: list[list[TranscriptItem]] = []

    async def next_step(
        self, system: str, transcript: list[TranscriptItem], tools: list[ToolSpec]
    ) -> LlmStep:
        self.transcripts.append(list(transcript))
        return self._steps.pop(0)


async def test_chat_reads_my_timetable_through_agent(
    client: AsyncClient,
    settings: Settings,
    set_now: Callable,
    timetable: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """채팅 API → 에이전트 → 시간표 tool이 질문한 사용자의 시간표를 읽고 카드를 붙인다."""
    settings.llm_base_url = "https://gw.test/v1"
    settings.llm_model = "m"
    settings.llm_api_key = "k"
    call = ToolCall(id="c1", name="timetable_get_next_course", arguments={})
    llm = ScriptedLlm(
        [LlmStep(text="", tool_calls=[call]), LlmStep(text="10:30 소프트웨어공학이에요.")]
    )
    monkeypatch.setattr(dependencies, "OpenAiCompatibleLlm", lambda *args, **kwargs: llm)
    set_now(kst(23, 9))  # 월 09:00
    created = await client.post("/api/v1/conversations", json={}, headers=ALICE)
    conversation_id = created.json()["id"]

    response = await client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": "다음 수업 어디야?"},
        headers=ALICE,
    )

    assert response.status_code == 201, response.text
    assistant = response.json()["assistantMessage"]
    assert assistant["content"] == "10:30 소프트웨어공학이에요."
    results = llm.transcripts[1][-1]
    assert isinstance(results, ToolResults)
    body = json.loads(results.results[0].content)
    assert body["status"] == "ok"
    assert body["result"]["next"]["name"] == "소프트웨어공학"
    assert [card["toolName"] for card in assistant["cards"]] == ["timetable_get_next_course"]
    assert assistant["cards"][0]["ui"]["next"]["name"] == "소프트웨어공학"

"""채팅 요청의 현재 위치가 AI와 tool까지 전달되고, 저장되지 않는지 테스트."""

import datetime as dt
import json
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import text

from app.chat import dependencies
from app.chat.agent import (
    SYSTEM_PROMPT,
    LlmStep,
    ToolCall,
    ToolResults,
    ToolSpec,
    TranscriptItem,
    build_system_prompt,
)
from app.chat.ai_client import FakeAiClient, HttpAiClient
from app.chat.ai_types import ChatTurn
from app.core.config import Settings
from app.core.database import Base, get_session
from app.main import app
from tests.conftest import auth
from tests.geo_helpers import OUTDOOR_LAT, OUTDOOR_LNG, OUTDOOR_PLACE, outdoor, seconds_ago

pytestmark = pytest.mark.anyio

ALICE = auth("alice@dgu.ac.kr")


class ScriptedLlm:
    def __init__(self, steps: list[LlmStep]) -> None:
        self._steps = list(steps)
        self.systems: list[str] = []
        self.transcripts: list[list[TranscriptItem]] = []

    async def next_step(
        self, system: str, transcript: list[TranscriptItem], tools: list[ToolSpec]
    ) -> LlmStep:
        self.systems.append(system)
        self.transcripts.append(list(transcript))
        return self._steps.pop(0)


@pytest.fixture
def llm(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> ScriptedLlm:
    """출발지 없이 길안내 tool을 부른 뒤 답하는 LLM."""
    settings.llm_base_url = "https://gw.test/v1"
    settings.llm_model = "m"
    settings.llm_api_key = "k"
    call = ToolCall(id="c1", name="navigation_find_route", arguments={"to_place": "상록원"})
    scripted = ScriptedLlm([LlmStep(text="", tool_calls=[call]), LlmStep(text="안내할게요.")])
    monkeypatch.setattr(dependencies, "OpenAiCompatibleLlm", lambda *args, **kwargs: scripted)
    return scripted


def gps(**changes: Any) -> dict[str, Any]:
    return {
        "lat": OUTDOOR_LAT,
        "lng": OUTDOOR_LNG,
        "accuracyMeters": 10,
        "capturedAt": seconds_ago(10).isoformat(),
        "floor": None,
        **changes,
    }


async def send(client: AsyncClient, **body: Any) -> httpx.Response:
    created = await client.post("/api/v1/conversations", json={}, headers=ALICE)
    return await client.post(
        f"/api/v1/conversations/{created.json()['id']}/messages",
        json={"content": "상록원 어떻게 가?", **body},
        headers=ALICE,
    )


def tool_body(llm: ScriptedLlm) -> dict[str, Any]:
    results = llm.transcripts[1][-1]
    assert isinstance(results, ToolResults)
    return json.loads(results.results[0].content)


async def test_location_becomes_route_origin(client: AsyncClient, llm: ScriptedLlm) -> None:
    response = await send(client, location=gps())

    assert response.status_code == 201, response.text
    body = tool_body(llm)
    assert body["status"] == "ok"
    assert body["result"]["originSource"] == "current_location"
    card = response.json()["assistantMessage"]["cards"][0]
    assert card["toolName"] == "navigation_find_route"
    assert card["ui"]["route"]["summary"]["from"]["name"] == OUTDOOR_PLACE
    # LLM은 좌표가 아니라 요약 한 줄만 본다
    last_line = llm.systems[0].splitlines()[-1]
    assert last_line == f"현재 위치: {OUTDOOR_PLACE} 인근 실외 (정확도 약 10m)"
    assert str(OUTDOOR_LAT) not in llm.systems[0] + json.dumps(body)


@pytest.mark.parametrize("body", [{}, {"location": None}], ids=["missing", "null"])
async def test_location_is_optional(client: AsyncClient, llm: ScriptedLlm, body: dict) -> None:
    response = await send(client, **body)

    assert response.status_code == 201
    assert tool_body(llm)["status"] == "need_clarification"
    assert response.json()["assistantMessage"]["cards"] == []


@pytest.mark.parametrize(
    "bad",
    [{"lat": 91}, {"lat": -91}, {"lng": 181}, {"lng": -181}, {"accuracyMeters": -1}],
    ids=str,
)
async def test_out_of_range_location_is_rejected(client: AsyncClient, bad: dict) -> None:
    response = await send(client, location=gps(**bad))

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_raw_gps_is_not_stored(client: AsyncClient, llm: ScriptedLlm) -> None:
    await send(client, location=gps())

    sessions = app.dependency_overrides[get_session]()
    session = await anext(sessions)  # type: ignore[call-overload]
    rows = [
        str(row)
        for table in Base.metadata.sorted_tables
        for row in (await session.execute(text(f'SELECT * FROM "{table.name}"'))).all()
    ]
    await sessions.aclose()  # type: ignore[attr-defined]

    assert any("상록원 어떻게 가?" in row for row in rows)
    assert not [row for row in rows if str(OUTDOOR_LAT) in row or str(OUTDOOR_LNG) in row]


def test_location_line_is_last_so_prompt_prefix_is_stable() -> None:
    today = dt.date(2026, 12, 26)

    prompt = build_system_prompt(today, "현재 위치: 제공되지 않음")

    assert prompt.startswith(SYSTEM_PROMPT)
    assert prompt == build_system_prompt(today) + "\n현재 위치: 제공되지 않음"


async def test_http_client_sends_location_only_when_given() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"reply": "네"})

    ai = HttpAiClient("https://agent.test", "k", 5, transport=httpx.MockTransport(handler))
    turns = [ChatTurn("user", "상록원 어떻게 가?")]
    await ai.respond(1, turns)
    await ai.respond(1, turns, location=outdoor())

    assert "location" not in bodies[0]
    assert bodies[1]["location"]["lat"] == OUTDOOR_LAT
    assert bodies[1]["location"]["accuracyMeters"] == 10


async def test_fake_client_accepts_location() -> None:
    reply = await FakeAiClient().respond(1, [ChatTurn("user", "안녕")], location=outdoor())

    assert "안녕" in reply.reply

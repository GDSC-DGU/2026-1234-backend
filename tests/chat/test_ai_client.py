import asyncio
import json
import traceback

import httpx
import pytest

from app.chat.agent import AgentAiClient
from app.chat.ai_client import FakeAiClient, HttpAiClient
from app.chat.ai_types import AiWorkedThenFailed, ChatTurn
from app.chat.dependencies import get_ai_client
from app.core.config import Settings
from app.programs.registry import ToolRegistry
from app.programs.result_store import MemoryResultStore
from app.programs.schemas import ToolContext

pytestmark = pytest.mark.anyio

TURNS = [ChatTurn(role="user", content="오늘 점심 뭐야?")]


def client_with(handler: httpx.MockTransport) -> HttpAiClient:
    return HttpAiClient("https://agent.test/", "secret", 5, transport=handler)


async def test_http_client_sends_spec_request_and_reads_reply() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("X-Service-Key")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"reply": "제육볶음이에요.", "resultIds": ["r_1"]})

    reply = await client_with(httpx.MockTransport(handler)).respond(12, TURNS)

    assert seen["url"] == "https://agent.test/agent/respond"
    assert seen["key"] == "secret"
    assert seen["body"] == {
        "conversationId": 12,
        "messages": [{"role": "user", "content": "오늘 점심 뭐야?"}],
    }
    assert (reply.reply, reply.result_ids) == ("제육볶음이에요.", ["r_1"])


async def test_http_client_result_ids_are_optional() -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"reply": "네"}))

    reply = await client_with(transport).respond(1, TURNS)

    assert reply.result_ids == []


@pytest.mark.parametrize(
    "response",
    [httpx.Response(500, json={}), httpx.Response(200, json={"text": "형식이 다름"})],
)
async def test_http_client_raises_on_error(response: httpx.Response) -> None:
    transport = httpx.MockTransport(lambda _: response)

    with pytest.raises(Exception):  # noqa: B017  채팅이 어떤 예외든 502로 바꾼다
        await client_with(transport).respond(1, TURNS)


async def test_http_client_read_timeout_means_ai_worked() -> None:
    def too_slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    with pytest.raises(AiWorkedThenFailed):
        await client_with(httpx.MockTransport(too_slow)).respond(1, TURNS)


def pick(**values: str) -> object:
    # _env_file=None: 개발자의 backend/.env(실제 키)를 읽지 않게 한다
    settings = Settings(_env_file=None, **values)  # type: ignore[call-arg]
    store = MemoryResultStore(ttl_seconds=60, max_items=10)
    return get_ai_client(settings, store, ToolRegistry(), ToolContext())


def test_fake_client_when_nothing_is_set() -> None:
    assert isinstance(pick(), FakeAiClient)


def test_http_client_when_url_is_set() -> None:
    assert isinstance(pick(ai_service_url="https://agent.test", ai_service_key="k"), HttpAiClient)


def test_agent_client_when_llm_is_set() -> None:
    llm = {"llm_base_url": "https://gw.test/v1", "llm_model": "m", "llm_api_key": "k"}

    assert isinstance(pick(**llm), AgentAiClient)
    # 별도 AI 서비스 주소가 있으면 그쪽이 먼저다
    assert isinstance(pick(ai_service_url="https://agent.test", **llm), HttpAiClient)


@pytest.mark.parametrize("missing", ["llm_base_url", "llm_model", "llm_api_key"])
def test_fake_client_when_llm_setting_is_missing(missing: str) -> None:
    llm = {"llm_base_url": "https://gw.test/v1", "llm_model": "m", "llm_api_key": "k"}
    llm[missing] = " "

    assert isinstance(pick(**llm), FakeAiClient)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"text": "월요일 인공지능 수업"}),
        httpx.Response(200, text="<p>월요일 인공지능 수업</p>"),
    ],
    ids=["other-keys", "not-json"],
)
async def test_http_client_unreadable_answer_means_ai_worked(response: httpx.Response) -> None:
    with pytest.raises(AiWorkedThenFailed) as error:
        await client_with(httpx.MockTransport(lambda _: response)).respond(1, TURNS)

    # 이 오류는 로그에 남는다. 답변 내용은 남기지 않는다
    assert "인공지능" not in "".join(traceback.format_exception(error.value))


async def test_http_client_limits_total_time() -> None:
    # httpx의 timeout은 데이터를 받는 간격이라, 조금씩 오래 보내면 전체 시간은 끝없이 길어진다
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200, json={"reply": "늦은 답"})

    ai = HttpAiClient("https://agent.test", "k", 0.05, transport=httpx.MockTransport(slow))

    async with asyncio.timeout(2):
        with pytest.raises(AiWorkedThenFailed):
            await ai.respond(1, [ChatTurn("user", "안녕")])

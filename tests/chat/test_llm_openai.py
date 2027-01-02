"""OpenAI 호환 어댑터 테스트. 실제 게이트웨이 대신 httpx.MockTransport를 쓴다 (크레딧 없음)."""

import json
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from app.chat.agent import (
    AgentAiClient,
    HistoryTurn,
    LlmStep,
    ToolCall,
    ToolResult,
    ToolResults,
    ToolSpec,
)
from app.chat.ai_types import AiWorkedThenFailed, ChatTurn
from app.chat.llm_openai import OpenAiCompatibleLlm, inline_refs, parse_step, to_openai_tools
from app.programs.notice.schemas import DetailInput
from app.programs.registry import ToolRegistry
from app.programs.result_store import MemoryResultStore
from app.programs.schemas import ToolOk

pytestmark = pytest.mark.anyio

MENU_TOOL = ToolSpec(
    name="demo_menu",
    description="학식 메뉴",
    input_schema={"type": "object", "properties": {"date": {"type": "string"}}},
)


def completion(message: dict[str, Any]) -> dict[str, Any]:
    return {"id": "x", "choices": [{"index": 0, "message": message, "finish_reason": "stop"}]}


def text_reply(text: str) -> dict[str, Any]:
    return completion({"role": "assistant", "content": text})


def tool_reply(call_id: str, name: str, arguments: str) -> dict[str, Any]:
    call = {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}
    return completion({"role": "assistant", "content": None, "tool_calls": [call]})


class Gateway:
    """받은 요청을 기록하고 정해 둔 응답을 차례로 돌려주는 가짜 게이트웨이."""

    def __init__(self, replies: list[dict[str, Any]], status: int = 200) -> None:
        self.replies = list(replies)
        self.status = status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json=self.replies.pop(0) if self.replies else {})

    def body(self, index: int) -> dict[str, Any]:
        return json.loads(self.requests[index].content)


def make_llm(gateway: Gateway) -> OpenAiCompatibleLlm:
    return OpenAiCompatibleLlm(
        "https://gw.test/v1/", "secret-key", "test-model", 5, transport=httpx.MockTransport(gateway)
    )


async def test_request_format() -> None:
    gateway = Gateway([text_reply("안녕하세요")])
    transcript = [
        HistoryTurn("user", "안녕"),
        HistoryTurn("assistant", "네"),
        HistoryTurn("user", "?"),
    ]

    step = await make_llm(gateway).next_step("시스템", transcript, [MENU_TOOL])

    request = gateway.requests[0]
    assert str(request.url) == "https://gw.test/v1/chat/completions/"
    assert request.headers["authorization"] == "Bearer secret-key"
    body = gateway.body(0)
    assert body["model"] == "test-model"
    assert body["messages"] == [
        {"role": "system", "content": "시스템"},
        {"role": "user", "content": "안녕"},
        {"role": "assistant", "content": "네"},
        {"role": "user", "content": "?"},
    ]
    assert body["tool_choice"] == "auto"
    assert body["tools"][0] == {
        "type": "function",
        "function": {
            "name": "demo_menu",
            "description": "학식 메뉴",
            "parameters": {"type": "object", "properties": {"date": {"type": "string"}}},
        },
    }
    assert step == LlmStep(
        text="안녕하세요",
        tool_calls=[],
        provider_payload={"role": "assistant", "content": "안녕하세요"},
    )


async def test_custom_chat_path() -> None:
    gateway = Gateway([text_reply("ok")])
    llm = OpenAiCompatibleLlm(
        "https://api.test/v1",
        "k",
        "m",
        5,
        chat_path="chat/completions",
        transport=httpx.MockTransport(gateway),
    )

    await llm.next_step("s", [HistoryTurn("user", "q")], [])

    assert str(gateway.requests[0].url) == "https://api.test/v1/chat/completions"
    assert gateway.body(0)["max_tokens"] == 8192


async def test_no_tools_field_when_tools_empty() -> None:
    gateway = Gateway([text_reply("끝")])

    await make_llm(gateway).next_step("s", [HistoryTurn("user", "q")], [])

    assert "tools" not in gateway.body(0) and "tool_choice" not in gateway.body(0)


async def test_tool_call_round_trip_messages() -> None:
    first = tool_reply("call_1", "demo_menu", '{"date": "2026-12-16"}')
    step = parse_step(first)
    assert step.tool_calls == [ToolCall("call_1", "demo_menu", {"date": "2026-12-16"})]

    gateway = Gateway([text_reply("제육볶음")])
    transcript = [
        HistoryTurn("user", "내일 학식"),
        step,
        ToolResults([ToolResult("call_1", "demo_menu", '{"status": "ok"}', is_error=False)]),
    ]
    await make_llm(gateway).next_step("s", transcript, [MENU_TOOL])

    messages = gateway.body(0)["messages"]
    assert messages[2] == first["choices"][0]["message"]  # assistant 메시지를 그대로 되돌림
    assert messages[3] == {"role": "tool", "tool_call_id": "call_1", "content": '{"status": "ok"}'}


@pytest.mark.parametrize("arguments", ['{"date": ', "[1, 2]"])
def test_broken_arguments_are_marked(arguments: str) -> None:
    step = parse_step(tool_reply("c", "demo_menu", arguments))

    assert step.tool_calls[0].parse_error is not None
    assert step.tool_calls[0].arguments == {}


def test_unexpected_response_raises() -> None:
    with pytest.raises(ValueError):
        parse_step({"error": "nope"})


async def test_http_error_raises() -> None:
    with pytest.raises(httpx.HTTPStatusError):
        await make_llm(Gateway([{}], status=401)).next_step("s", [HistoryTurn("user", "q")], [])


async def test_read_timeout_means_ai_worked() -> None:
    def too_slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    llm = OpenAiCompatibleLlm(
        "https://gw.test/v1/", "key", "model", 5, transport=httpx.MockTransport(too_slow)
    )

    with pytest.raises(AiWorkedThenFailed):
        await llm.next_step("s", [HistoryTurn("user", "q")], [])


async def test_connect_failure_is_not_marked_as_worked() -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("no answer", request=request)

    llm = OpenAiCompatibleLlm(
        "https://gw.test/v1/", "key", "model", 5, transport=httpx.MockTransport(refused)
    )

    with pytest.raises(httpx.ConnectTimeout):
        await llm.next_step("s", [HistoryTurn("user", "q")], [])


def test_inline_refs_for_real_tool_schema() -> None:
    schema = inline_refs(DetailInput.model_json_schema())

    assert "$defs" not in json.dumps(schema) and "$ref" not in json.dumps(schema)
    board = schema["properties"]["board"]
    assert "general" in board["enum"]
    assert board["description"] == "notice_search 결과의 board"


def test_openai_tools_from_registry_have_no_refs() -> None:
    from app.programs.registry import default_registry, load_programs

    load_programs()
    specs = [ToolSpec(t.name, t.description, t.input_schema()) for t in default_registry.all()]

    assert "$ref" not in json.dumps(to_openai_tools(specs))


class MenuInput(BaseModel):
    date: str


async def get_menu(args: MenuInput) -> ToolOk:
    return ToolOk(llm={"menu": "제육볶음"}, ui={"card": "menu"})


async def test_agent_with_adapter_end_to_end() -> None:
    registry = ToolRegistry()
    registry.register("demo_menu", "학식 메뉴", get_menu)
    store = MemoryResultStore(ttl_seconds=60, max_items=10)
    gateway = Gateway(
        [
            tool_reply("call_1", "demo_menu", '{"date": "2026-12-16"}'),
            text_reply("내일은 제육볶음이에요."),
        ]
    )
    agent = AgentAiClient(make_llm(gateway), registry, store, tool_timeout_seconds=5)

    reply = await agent.respond(1, [ChatTurn("user", "내일 학식 뭐야?")])

    assert reply.reply == "내일은 제육볶음이에요."
    assert len(reply.result_ids) == 1
    tool_message = gateway.body(1)["messages"][-1]
    assert tool_message["role"] == "tool" and tool_message["tool_call_id"] == "call_1"
    assert json.loads(tool_message["content"]) == {"status": "ok", "result": {"menu": "제육볶음"}}


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"answer": "형식이 다름"}),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"choices": [{"message": None}]}),
        httpx.Response(200, json=["목록"]),
        httpx.Response(200, text="<html>점검 중</html>"),
    ],
    ids=["other-keys", "no-choices", "null-message", "list", "not-json"],
)
async def test_unreadable_answer_means_ai_worked(response: httpx.Response) -> None:
    # 200을 받았으면 비용이 들었다. 하루 횟수를 돌려주면 한도 없이 보낼 수 있다
    llm = OpenAiCompatibleLlm(
        "https://gw.test/v1/", "key", "model", 5, transport=httpx.MockTransport(lambda _: response)
    )

    with pytest.raises(AiWorkedThenFailed):
        await llm.next_step("s", [HistoryTurn("user", "q")], [])


def test_unexpected_response_error_has_no_answer_text() -> None:
    # 이 오류는 로그에 남는다. 답변에는 시간표 같은 개인 정보가 있을 수 있다
    with pytest.raises(ValueError) as error:
        parse_step({"answer": "월요일 인공지능 수업"})

    assert "answer" in str(error.value)
    assert "인공지능" not in str(error.value)


async def test_missing_tool_call_ids_match_between_request_and_result() -> None:
    def no_id_reply() -> dict[str, Any]:
        reply = tool_reply("", "demo_menu", '{"date": "2026-12-16"}')
        calls = reply["choices"][0]["message"]["tool_calls"]
        del calls[0]["id"]
        calls.append({**calls[0], "id": None})
        return reply

    registry = ToolRegistry()
    registry.register("demo_menu", "학식 메뉴", get_menu)
    store = MemoryResultStore(ttl_seconds=60, max_items=10)
    gateway = Gateway([no_id_reply(), no_id_reply(), text_reply("제육볶음이에요.")])

    await AgentAiClient(make_llm(gateway), registry, store, tool_timeout_seconds=5).respond(
        1, [ChatTurn("user", "학식")]
    )

    messages = gateway.body(2)["messages"]
    requested = [c["id"] for m in messages if "tool_calls" in m for c in m["tool_calls"]]
    answered = [m["tool_call_id"] for m in messages if m["role"] == "tool"]
    assert requested == answered
    assert len(set(requested)) == 4  # 왕복이 달라도 겹치지 않는다


class CountingTransport(httpx.MockTransport):
    """닫힌 횟수 = 이 transport를 쓴 httpx 클라이언트 수."""

    closed = 0

    async def aclose(self) -> None:
        self.closed += 1


@pytest.mark.parametrize("status", [200, 500], ids=["ok", "failed"])
async def test_one_answer_uses_one_connection_client(status: int) -> None:
    registry = ToolRegistry()
    registry.register("demo_menu", "학식 메뉴", get_menu)
    store = MemoryResultStore(ttl_seconds=60, max_items=10)
    gateway = Gateway([tool_reply("c", "demo_menu", '{"date": "2026-12-16"}'), text_reply("끝")])

    def reply(request: httpx.Request) -> httpx.Response:
        response = gateway(request)
        return (
            response
            if len(gateway.requests) == 1
            else httpx.Response(status, json=text_reply("끝"))
        )

    transport = CountingTransport(reply)
    llm = OpenAiCompatibleLlm("https://gw.test/v1/", "key", "model", 5, transport=transport)
    agent = AgentAiClient(llm, registry, store, tool_timeout_seconds=5)

    if status == 200:
        await agent.respond(1, [ChatTurn("user", "학식")])
    else:
        with pytest.raises(AiWorkedThenFailed):
            await agent.respond(1, [ChatTurn("user", "학식")])

    assert len(gateway.requests) == 2
    assert transport.closed == 1

"""OpenAI 호환 API(`POST {base_url}{chat_path}`)용 LLM 어댑터.

동국 AI CHAT API Gateway처럼 OpenAI 형식을 따르는 게이트웨이에 Base URL, 모델, 키만 바꿔 붙인다.
에이전트 반복부(`app/chat/agent.py`)의 `LlmClient` 약속을 지킨다.
"""

import copy
import json
import uuid
from typing import Any, Self

import httpx

from app.chat.agent import HistoryTurn, LlmStep, ToolCall, ToolResults, ToolSpec, TranscriptItem
from app.chat.ai_types import AiWorkedThenFailed

# 생각(reasoning) 토큰도 여기에 포함되는 모델이 있어 넉넉히 둔다 (쓴 만큼만 과금된다)
DEFAULT_MAX_TOKENS = 8192
# 동국 AI CHAT(BAZE) 게이트웨이는 끝에 /가 붙은 경로를 쓴다
DEFAULT_CHAT_PATH = "/chat/completions/"


def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """JSON Schema의 `$ref`/`$defs`를 펼친다.

    Pydantic 스키마는 enum 등을 `$defs`로 빼는데, 게이트웨이 뒤의 모델에 따라
    `$ref`를 받지 못하는 경우가 있어 모두 안으로 넣는다.
    """
    defs = schema.get("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                target = copy.deepcopy(defs[ref.removeprefix("#/$defs/")])
                extra = {k: v for k, v in node.items() if k != "$ref"}
                return resolve({**target, **extra})
            return {k: resolve(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [resolve(item) for item in node]
        return node

    return resolve(schema)


def to_openai_tools(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": inline_refs(t.input_schema),
            },
        }
        for t in tools
    ]


def to_openai_messages(system: str, transcript: list[TranscriptItem]) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for item in transcript:
        if isinstance(item, HistoryTurn):
            messages.append({"role": item.role, "content": item.content})
        elif isinstance(item, LlmStep):
            # 받은 assistant 메시지를 그대로 되돌려 보낸다 (tool_calls의 id가 맞아야 한다)
            if isinstance(item.provider_payload, dict):
                messages.append(item.provider_payload)
            else:
                messages.append({"role": "assistant", "content": item.text or None})
        elif isinstance(item, ToolResults):
            for result in item.results:
                messages.append(
                    {"role": "tool", "tool_call_id": result.call_id, "content": result.content}
                )
    return messages


def parse_step(body: dict[str, Any]) -> LlmStep:
    """chat/completions 응답에서 첫 번째 답변을 읽는다. 형식이 다르면 ValueError.

    오류는 로그에 남으므로 답변 내용은 넣지 않고 어떤 키가 왔는지만 알린다.
    """
    try:
        message = body["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        message = None
    if not isinstance(message, dict):
        keys = sorted(body) if isinstance(body, dict) else type(body).__name__
        raise ValueError(f"예상하지 못한 응답 형식입니다 (키: {keys})")

    # id가 없는 응답이면 만들어 넣는다. 되돌려 보낼 원본과 tool 결과가 같은 id를 써야 한다.
    raw_calls = [
        {**raw, "id": str(raw.get("id") or f"call_{uuid.uuid4().hex}")}
        for raw in message.get("tool_calls") or []
    ]
    calls = []
    for raw in raw_calls:
        function = raw.get("function") or {}
        arguments_text = function.get("arguments") or "{}"
        try:
            arguments = json.loads(arguments_text)
            error = None if isinstance(arguments, dict) else "입력이 JSON 객체가 아닙니다"
        except json.JSONDecodeError as exc:
            arguments, error = {}, str(exc)
        calls.append(
            ToolCall(
                id=raw["id"],
                name=str(function.get("name") or ""),
                arguments=arguments if isinstance(arguments, dict) else {},
                parse_error=error,
            )
        )

    payload: dict[str, Any] = {"role": "assistant", "content": message.get("content")}
    if raw_calls:
        payload["tool_calls"] = raw_calls
    return LlmStep(text=message.get("content") or "", tool_calls=calls, provider_payload=payload)


class OpenAiCompatibleLlm:
    """`LlmClient` 구현. 실패하면 예외를 던진다 (채팅이 502 AI_UNAVAILABLE로 바꾼다).

    `async with` 안에서는 여러 번 불러도 연결 하나를 다시 쓴다. 밖에서 부르면 매번 새로 연결한다.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        chat_path: str = DEFAULT_CHAT_PATH,
        transport: httpx.AsyncBaseTransport | None = None,  # 테스트용
    ) -> None:
        self._url = base_url.rstrip("/") + "/" + chat_path.lstrip("/")
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._model = model
        self._timeout = timeout_seconds
        self._max_tokens = max_tokens
        self._transport = transport
        self._client: httpx.AsyncClient | None = None  # async with 안에서만 있다

    def _new_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self._timeout, transport=self._transport)

    async def __aenter__(self) -> Self:
        self._client = self._new_client()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    async def next_step(
        self, system: str, transcript: list[TranscriptItem], tools: list[ToolSpec]
    ) -> LlmStep:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": to_openai_messages(system, transcript),
            "max_tokens": self._max_tokens,
        }
        if tools:
            payload["tools"] = to_openai_tools(tools)
            payload["tool_choice"] = "auto"
        if self._client is not None:
            response = await self._post(self._client, payload)
        else:
            async with self._new_client() as client:
                response = await self._post(client, payload)
        try:
            return parse_step(response.json())
        except Exception as exc:  # 200을 받았으니 읽지 못해도 비용은 들었다
            raise AiWorkedThenFailed from exc

    async def _post(self, client: httpx.AsyncClient, payload: dict[str, Any]) -> httpx.Response:
        try:
            response = await client.post(self._url, json=payload, headers=self._headers)
        except httpx.ReadTimeout as exc:  # 요청은 전달됐다. AI는 답을 만들고 있었다
            raise AiWorkedThenFailed from exc
        response.raise_for_status()
        return response

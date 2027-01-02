import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.chat.ai_types import AiReply, AiWorkedThenFailed, ChatTurn
from app.chat.dependencies import get_ai_client
from app.chat.models import Message
from app.core.config import Settings
from app.core.database import get_session
from app.main import app
from app.programs.dependencies import get_result_store
from app.programs.result_store import MemoryResultStore
from app.programs.schemas import UserLocation
from tests.conftest import auth

pytestmark = pytest.mark.anyio

ALICE = auth("alice@dgu.ac.kr")
BOB = auth("bob@dgu.ac.kr")


class RecordingAi:
    """받은 대화를 기록하고, 정해 둔 답변과 skill 결과 ID를 돌려주는 가짜 AI."""

    def __init__(self) -> None:
        self.calls: list[list[ChatTurn]] = []
        self.result_ids: list[str] = []
        self.fail = False
        self.error: Exception | None = None
        # 답변을 기다리는 동안 일어나는 일 (다른 요청이 대화를 지우는 경우 등)
        self.meanwhile: Callable[[], Awaitable[object]] | None = None

    async def respond(
        self,
        conversation_id: int,
        messages: list[ChatTurn],
        *,
        location: UserLocation | None = None,
    ) -> AiReply:
        if self.meanwhile is not None:
            await self.meanwhile()
        if self.fail:
            raise RuntimeError("AI down")
        if self.error is not None:
            raise self.error
        self.calls.append(messages)
        return AiReply(reply=f"답변 {len(self.calls)}", result_ids=self.result_ids)


@pytest.fixture
def ai() -> RecordingAi:
    return RecordingAi()


@pytest.fixture
def store() -> MemoryResultStore:
    return MemoryResultStore(ttl_seconds=60, max_items=10)


@pytest.fixture(autouse=True)
def chat_overrides(
    client: AsyncClient, ai: RecordingAi, store: MemoryResultStore
) -> Iterator[None]:
    # client 픽스처가 먼저 만들어진 뒤에 덮어써야 지워지지 않는다.
    app.dependency_overrides[get_ai_client] = lambda: ai
    app.dependency_overrides[get_result_store] = lambda: store
    yield


async def new_conversation(client: AsyncClient, headers: dict[str, str] = ALICE) -> int:
    response = await client.post("/api/v1/conversations", json={}, headers=headers)
    assert response.status_code == 201
    return response.json()["id"]


async def test_requires_login(client: AsyncClient) -> None:
    response = await client.get("/api/v1/conversations")

    assert response.status_code == 401


async def test_create_and_list_conversations(client: AsyncClient) -> None:
    first = await new_conversation(client)
    second = await new_conversation(client)

    response = await client.get("/api/v1/conversations", headers=ALICE)

    assert response.status_code == 200
    items = response.json()["items"]
    assert [c["id"] for c in items] == [second, first]
    assert items[0]["title"] == "새 대화"
    assert {"createdAt", "updatedAt"} <= items[0].keys()


async def test_list_conversations_by_page(client: AsyncClient) -> None:
    ids = [await new_conversation(client) for _ in range(5)]
    await new_conversation(client, BOB)
    newest_first = ids[::-1]

    async def page(**params: int) -> list[int]:
        response = await client.get("/api/v1/conversations", params=params, headers=ALICE)
        assert response.status_code == 200
        return [c["id"] for c in response.json()["items"]]

    assert await page(limit=2) == newest_first[:2]
    assert await page(limit=2, offset=2) == newest_first[2:4]
    assert await page(limit=2, offset=4) == newest_first[4:]  # limit보다 적으면 마지막 쪽
    assert await page(limit=2, offset=6) == []
    assert await page(offset=3) == newest_first[3:]
    assert await page() == newest_first  # 안 보내면 전체


async def test_read_messages_by_page(client: AsyncClient) -> None:
    conversation_id = await new_conversation(client)
    url = f"/api/v1/conversations/{conversation_id}"
    for number in range(3):
        await client.post(f"{url}/messages", json={"content": f"질문 {number}"}, headers=ALICE)

    async def page(**params: int) -> list[int]:
        response = await client.get(url, params=params, headers=ALICE)
        assert response.status_code == 200
        assert response.json()["title"] == "질문 0"
        return [m["id"] for m in response.json()["messages"]]

    everything = await page()
    assert len(everything) == 6 and everything == sorted(everything)
    # 가장 최근 것부터 나눠 받되, 한 쪽 안에서는 오래된 것부터다
    assert await page(limit=4) == everything[2:]
    assert await page(limit=4, beforeId=everything[2]) == everything[:2]
    assert await page(limit=4, beforeId=everything[0]) == []
    assert await page(beforeId=everything[3]) == everything[:3]


async def test_new_message_does_not_shift_older_page(client: AsyncClient) -> None:
    conversation_id = await new_conversation(client)
    url = f"/api/v1/conversations/{conversation_id}"
    for number in range(2):
        await client.post(f"{url}/messages", json={"content": f"질문 {number}"}, headers=ALICE)
    latest = (await client.get(url, params={"limit": 2}, headers=ALICE)).json()["messages"]

    await client.post(f"{url}/messages", json={"content": "그사이 온 질문"}, headers=ALICE)
    params = {"limit": 2, "beforeId": latest[0]["id"]}
    older = (await client.get(url, params=params, headers=ALICE)).json()["messages"]

    assert [m["content"] for m in older + latest] == ["질문 0", "답변 1", "질문 1", "답변 2"]


async def test_cannot_page_other_users_conversation(client: AsyncClient) -> None:
    conversation_id = await new_conversation(client)

    response = await client.get(
        f"/api/v1/conversations/{conversation_id}", params={"limit": 10}, headers=BOB
    )

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("path", "name", "value"),
    [
        ("", "limit", 0),
        ("", "limit", 101),
        ("", "offset", -1),
        ("", "offset", 2**31),
        ("/1", "limit", 0),
        ("/1", "limit", 101),
        ("/1", "beforeId", 0),
        ("/1", "beforeId", 2**31),  # DB의 정수 범위를 넘는다
    ],
)
async def test_out_of_range_page_is_rejected(
    client: AsyncClient, path: str, name: str, value: int
) -> None:
    response = await client.get(f"/api/v1/conversations{path}", params={name: value}, headers=ALICE)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_send_message_saves_both_and_sets_title(client: AsyncClient, ai: RecordingAi) -> None:
    conversation_id = await new_conversation(client)

    response = await client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": "정문에서 중도 어떻게 가?"},
        headers=ALICE,
    )

    assert response.status_code == 201
    body = response.json()
    assert body["userMessage"]["role"] == "user"
    assert body["userMessage"]["content"] == "정문에서 중도 어떻게 가?"
    assert body["assistantMessage"]["role"] == "assistant"
    assert body["assistantMessage"]["content"] == "답변 1"
    assert body["remainingToday"] == 49

    detail = (await client.get(f"/api/v1/conversations/{conversation_id}", headers=ALICE)).json()
    assert detail["title"] == "정문에서 중도 어떻게 가?"
    assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]


async def test_ai_receives_previous_turns(client: AsyncClient, ai: RecordingAi) -> None:
    conversation_id = await new_conversation(client)
    url = f"/api/v1/conversations/{conversation_id}/messages"

    await client.post(url, json={"content": "첫 질문"}, headers=ALICE)
    await client.post(url, json={"content": "두 번째 질문"}, headers=ALICE)

    last_call = ai.calls[-1]
    assert [(t.role, t.content) for t in last_call] == [
        ("user", "첫 질문"),
        ("assistant", "답변 1"),
        ("user", "두 번째 질문"),
    ]


async def test_history_is_limited(client: AsyncClient, ai: RecordingAi, settings: Settings) -> None:
    settings.chat_history_limit = 3
    conversation_id = await new_conversation(client)
    url = f"/api/v1/conversations/{conversation_id}/messages"

    for i in range(3):
        await client.post(url, json={"content": f"질문 {i}"}, headers=ALICE)

    assert len(ai.calls[-1]) == 3
    assert ai.calls[-1][-1].content == "질문 2"


async def test_skill_results_are_saved_as_cards(
    client: AsyncClient, ai: RecordingAi, store: MemoryResultStore
) -> None:
    result_id = await store.put("navigation_find_route", {"segments": [1, 2]})
    ai.result_ids = [result_id, "r_missing"]
    conversation_id = await new_conversation(client)

    await client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": "길 알려줘"},
        headers=ALICE,
    )

    detail = (await client.get(f"/api/v1/conversations/{conversation_id}", headers=ALICE)).json()
    cards = detail["messages"][1]["cards"]
    assert cards == [{"toolName": "navigation_find_route", "ui": {"segments": [1, 2]}}]


async def test_cannot_see_or_use_other_users_conversation(client: AsyncClient) -> None:
    conversation_id = await new_conversation(client, ALICE)

    read = await client.get(f"/api/v1/conversations/{conversation_id}", headers=BOB)
    send = await client.post(
        f"/api/v1/conversations/{conversation_id}/messages", json={"content": "hi"}, headers=BOB
    )
    delete = await client.delete(f"/api/v1/conversations/{conversation_id}", headers=BOB)
    listed = await client.get("/api/v1/conversations", headers=BOB)

    assert read.status_code == send.status_code == delete.status_code == 404
    assert read.json()["error"]["code"] == "CONVERSATION_NOT_FOUND"
    assert listed.json()["items"] == []


async def test_delete_conversation_removes_messages(client: AsyncClient) -> None:
    conversation_id = await new_conversation(client)
    await client.post(
        f"/api/v1/conversations/{conversation_id}/messages", json={"content": "hi"}, headers=ALICE
    )

    deleted = await client.delete(f"/api/v1/conversations/{conversation_id}", headers=ALICE)
    after = await client.get(f"/api/v1/conversations/{conversation_id}", headers=ALICE)

    assert deleted.status_code == 204
    assert after.status_code == 404


async def test_daily_limit(client: AsyncClient, settings: Settings) -> None:
    settings.daily_message_limit = 2
    conversation_id = await new_conversation(client)
    url = f"/api/v1/conversations/{conversation_id}/messages"

    first = await client.post(url, json={"content": "1"}, headers=ALICE)
    second = await client.post(url, json={"content": "2"}, headers=ALICE)
    third = await client.post(url, json={"content": "3"}, headers=ALICE)
    other_user = await client.post(
        f"/api/v1/conversations/{await new_conversation(client, BOB)}/messages",
        json={"content": "1"},
        headers=BOB,
    )

    assert first.json()["remainingToday"] == 1
    assert second.json()["remainingToday"] == 0
    assert third.status_code == 429
    assert third.json()["error"]["code"] == "DAILY_LIMIT_EXCEEDED"
    assert other_user.status_code == 201


async def test_ai_failure_returns_502_and_saves_nothing(
    client: AsyncClient, ai: RecordingAi
) -> None:
    ai.fail = True
    conversation_id = await new_conversation(client)

    response = await client.post(
        f"/api/v1/conversations/{conversation_id}/messages", json={"content": "hi"}, headers=ALICE
    )

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "AI_UNAVAILABLE"
    detail = (await client.get(f"/api/v1/conversations/{conversation_id}", headers=ALICE)).json()
    assert detail["messages"] == []


@pytest.mark.parametrize("content", ["", "   ", "\n\t "], ids=["empty", "spaces", "newline-tab"])
async def test_blank_message_is_rejected(
    client: AsyncClient, ai: RecordingAi, content: str
) -> None:
    conversation_id = await new_conversation(client)

    response = await client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": content},
        headers=ALICE,
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert ai.calls == []


# ---- 검수 반영: 하루 사용량은 메시지 기록과 따로 센다 ----


async def test_deleting_conversation_does_not_restore_daily_limit(
    client: AsyncClient, settings: Settings
) -> None:
    settings.daily_message_limit = 1
    conversation_id = await new_conversation(client)
    url = f"/api/v1/conversations/{conversation_id}/messages"
    await client.post(url, json={"content": "1"}, headers=ALICE)

    await client.delete(f"/api/v1/conversations/{conversation_id}", headers=ALICE)
    again = await client.post(
        f"/api/v1/conversations/{await new_conversation(client)}/messages",
        json={"content": "2"},
        headers=ALICE,
    )

    assert again.status_code == 429
    assert again.json()["error"]["code"] == "DAILY_LIMIT_EXCEEDED"


async def test_concurrent_requests_cannot_share_last_slot(
    client: AsyncClient, settings: Settings
) -> None:
    settings.daily_message_limit = 1
    url = f"/api/v1/conversations/{await new_conversation(client)}/messages"

    responses = await asyncio.gather(
        *(client.post(url, json={"content": str(i)}, headers=ALICE) for i in range(3))
    )

    assert sorted(r.status_code for r in responses) == [201, 429, 429]


async def test_ai_failure_does_not_use_daily_limit(
    client: AsyncClient, ai: RecordingAi, settings: Settings
) -> None:
    settings.daily_message_limit = 1
    url = f"/api/v1/conversations/{await new_conversation(client)}/messages"
    ai.fail = True
    failed = await client.post(url, json={"content": "1"}, headers=ALICE)

    ai.fail = False
    ok = await client.post(url, json={"content": "2"}, headers=ALICE)

    assert failed.status_code == 502
    assert ok.status_code == 201
    assert ok.json()["remainingToday"] == 0


# ---- 카드 소유자: 다른 사용자가 만든 tool 결과는 카드로 붙지 않는다 ----


async def test_other_users_result_is_not_attached_as_card(
    client: AsyncClient, ai: RecordingAi, store: MemoryResultStore
) -> None:
    bob_id = (await client.get("/api/v1/users/me", headers=BOB)).json()["id"]
    alice_id = (await client.get("/api/v1/users/me", headers=ALICE)).json()["id"]
    bobs = await store.put("timetable_get_next_course", {"next": "밥의 수업"}, owner_id=bob_id)
    mine = await store.put("timetable_get_next_course", {"next": "내 수업"}, owner_id=alice_id)
    ai.result_ids = [bobs, mine]
    conversation_id = await new_conversation(client)

    await client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": "다음 수업 어디야?"},
        headers=ALICE,
    )

    detail = (await client.get(f"/api/v1/conversations/{conversation_id}", headers=ALICE)).json()
    assert [c["ui"] for c in detail["messages"][1]["cards"]] == [{"next": "내 수업"}]


@pytest.mark.parametrize("error", [AiWorkedThenFailed(), TimeoutError()], ids=["worked", "timeout"])
async def test_failure_after_ai_worked_uses_daily_limit(
    client: AsyncClient, ai: RecordingAi, settings: Settings, error: Exception
) -> None:
    settings.daily_message_limit = 2
    url = f"/api/v1/conversations/{await new_conversation(client)}/messages"
    ai.error = error

    statuses = [
        (await client.post(url, json={"content": "질문"}, headers=ALICE)).status_code
        for _ in range(3)
    ]

    assert statuses == [502, 502, 429]


# ---- AI 답변을 기다리는 동안 대화나 계정이 지워지거나, DB 세션이 깨진 경우 ----


async def count_messages() -> int:
    async for session in app.dependency_overrides[get_session]():
        return await session.scalar(select(func.count()).select_from(Message)) or 0
    raise AssertionError("세션이 없습니다")


@pytest.mark.parametrize("target", ["conversation", "account"])
async def test_deleted_while_waiting_for_ai_is_404(
    client: AsyncClient, ai: RecordingAi, target: str
) -> None:
    conversation_id = await new_conversation(client)
    urls = {
        "conversation": f"/api/v1/conversations/{conversation_id}",
        "account": "/api/v1/users/me",
    }

    async def delete() -> None:
        assert (await client.delete(urls[target], headers=ALICE)).status_code == 204

    ai.meanwhile = delete

    response = await client.post(
        f"/api/v1/conversations/{conversation_id}/messages", json={"content": "hi"}, headers=ALICE
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CONVERSATION_NOT_FOUND"
    assert await count_messages() == 0  # 주인 없는 메시지가 남지 않는다


async def test_deleted_while_waiting_for_ai_still_uses_daily_limit(
    client: AsyncClient, ai: RecordingAi, settings: Settings
) -> None:
    # AI가 답했으니 비용이 들었다. 돌려주면 대화를 지우면서 한도 없이 보낼 수 있다
    settings.daily_message_limit = 1
    conversation_id = await new_conversation(client)
    ai.meanwhile = lambda: client.delete(f"/api/v1/conversations/{conversation_id}", headers=ALICE)
    await client.post(
        f"/api/v1/conversations/{conversation_id}/messages", json={"content": "1"}, headers=ALICE
    )

    ai.meanwhile = None
    again = await client.post(
        f"/api/v1/conversations/{await new_conversation(client)}/messages",
        json={"content": "2"},
        headers=ALICE,
    )

    assert again.status_code == 429


async def test_ai_failure_with_broken_session_is_still_502(
    client: AsyncClient, ai: RecordingAi, settings: Settings
) -> None:
    """tool이 채팅과 같은 세션에서 저장에 실패하면, rollback하기 전에는 세션을 쓸 수 없다."""
    settings.daily_message_limit = 1
    url = f"/api/v1/conversations/{await new_conversation(client)}/messages"
    sessions: list[AsyncSession] = []
    original = app.dependency_overrides[get_session]

    async def recording_session() -> AsyncIterator[AsyncSession]:
        async for session in original():
            sessions.append(session)
            yield session

    async def break_session() -> None:
        sessions[-1].add(User(firebase_uid="uid-alice@dgu.ac.kr", email="중복"))
        with pytest.raises(IntegrityError):
            await sessions[-1].flush()

    app.dependency_overrides[get_session] = recording_session
    ai.meanwhile, ai.fail = break_session, True
    failed = await client.post(url, json={"content": "1"}, headers=ALICE)

    ai.meanwhile, ai.fail = None, False
    ok = await client.post(url, json={"content": "2"}, headers=ALICE)

    assert failed.status_code == 502
    assert failed.json()["error"]["code"] == "AI_UNAVAILABLE"
    assert ok.status_code == 201  # 실패한 질문의 횟수는 돌려받았다


async def test_ai_failure_is_502_even_if_usage_cannot_be_given_back(
    client: AsyncClient, ai: RecordingAi, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def db_down(*args: object) -> None:
        raise OperationalError("UPDATE daily_usage", {}, Exception("연결 끊김"))

    monkeypatch.setattr("app.chat.repository.release_daily_message", db_down)
    ai.fail = True

    response = await client.post(
        f"/api/v1/conversations/{await new_conversation(client)}/messages",
        json={"content": "hi"},
        headers=ALICE,
    )

    assert response.status_code == 502


async def test_duplicate_and_excess_cards_are_dropped(
    client: AsyncClient, ai: RecordingAi, settings: Settings
) -> None:
    store = MemoryResultStore(ttl_seconds=60, max_items=50)
    app.dependency_overrides[get_result_store] = lambda: store
    ids = [await store.put("demo_menu", {"n": n}) for n in range(12)]
    ai.result_ids = [ids[0], *ids]

    response = await client.post(
        f"/api/v1/conversations/{await new_conversation(client)}/messages",
        json={"content": "hi"},
        headers=ALICE,
    )

    cards = response.json()["assistantMessage"]["cards"]
    assert [c["ui"]["n"] for c in cards] == list(range(10))

import pytest
from httpx import AsyncClient

import app.programs.guide.tools  # noqa: F401  (tool 등록)
from app.core.config import Settings

pytestmark = pytest.mark.anyio

KEY = "test-key"
HEADERS = {"X-Service-Key": KEY}


@pytest.fixture
def settings() -> Settings:
    return Settings(database_url="sqlite+aiosqlite://", service_api_key=KEY)


async def invoke(client: AsyncClient, **arguments: object) -> dict:
    response = await client.post(
        "/api/v1/skills/guide_get_usage/invoke", json={"arguments": arguments}, headers=HEADERS
    )
    assert response.status_code == 200
    return response.json()


async def test_listed_for_ai_service(client: AsyncClient) -> None:
    response = await client.get("/api/v1/skills", headers=HEADERS)

    assert "guide_get_usage" in [t["name"] for t in response.json()["items"]]


async def test_all_topics_by_default(client: AsyncClient) -> None:
    body = await invoke(client)

    assert body["status"] == "ok"
    titles = [s["title"] for s in body["llm"]["sections"]]
    assert titles == [
        "채팅으로 물어볼 수 있는 것",
        "캠퍼스 길안내",
        "내 시간표",
        "현재 위치(GPS)",
        "로그인·대화 저장·탈퇴",
    ]
    assert "안내에 없는 기능" in body["llm"]["note"]


async def test_one_topic(client: AsyncClient) -> None:
    body = await invoke(client, topic="TIMETABLE")

    sections = body["llm"]["sections"]
    assert [s["title"] for s in sections] == ["내 시간표"]
    assert any("nDRIMS" in item for item in sections[0]["items"])


async def test_daily_limit_follows_settings(client: AsyncClient) -> None:
    body = await invoke(client, topic="CHAT")

    limit = Settings().daily_message_limit
    assert any(f"하루 {limit}개" in item for item in body["llm"]["sections"][0]["items"])


async def test_unknown_topic_is_rejected(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/skills/guide_get_usage/invoke",
        json={"arguments": {"topic": "SHOPPING"}},
        headers=HEADERS,
    )

    assert response.json()["status"] == "error"

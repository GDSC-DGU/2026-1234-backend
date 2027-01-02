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


async def test_timetable_guide_explains_transfer_check(client: AsyncClient) -> None:
    body = await invoke(client, topic="TIMETABLE")

    assert any(
        "연강" in item and "쉬는 시간" in item for item in body["llm"]["sections"][0]["items"]
    )
    assert "연강 이동 괜찮아?" in body["llm"]["examples"]


async def test_navigation_guide_explains_saving_and_sharing(client: AsyncClient) -> None:
    body = await invoke(client, topic="NAVIGATION")

    items = body["llm"]["sections"][0]["items"]
    assert any("저장" in item and "로그인 필요" in item for item in items)
    assert any("공유" in item and "로그인 없이" in item for item in items)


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


# ---- GET /api/v1/guides/usage (추천 질문 버튼용, 로그인 불필요) ----


async def test_usage_api_without_login(client: AsyncClient) -> None:
    response = await client.get("/api/v1/guides/usage")

    assert response.status_code == 200
    body = response.json()
    assert body["topic"] == "ALL"
    assert body["title"] == "아코봇 처음 쓰는 법"
    assert len(body["sections"]) == 5
    assert body["examples"]
    assert body["markdown"].startswith("**아코봇 처음 쓰는 법**")
    assert "- 왼쪽 메뉴 '내 시간표'" in body["markdown"]
    assert "이렇게 물어보세요" in body["markdown"]


async def test_usage_api_one_topic(client: AsyncClient) -> None:
    body = (await client.get("/api/v1/guides/usage", params={"topic": "LOCATION"})).json()

    assert [s["title"] for s in body["sections"]] == ["현재 위치(GPS)"]
    assert "캠퍼스 길안내" not in body["markdown"]


async def test_usage_api_rejects_unknown_topic(client: AsyncClient) -> None:
    response = await client.get("/api/v1/guides/usage", params={"topic": "SHOPPING"})

    assert response.status_code == 400


async def test_api_and_tool_share_the_same_text(client: AsyncClient) -> None:
    api = (await client.get("/api/v1/guides/usage")).json()
    tool = (await invoke(client))["llm"]

    assert tool["sections"] == api["sections"]
    assert tool["examples"] == api["examples"]

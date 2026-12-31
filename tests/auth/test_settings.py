import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import repository
from app.auth.models import UserSettings
from tests.conftest import auth

pytestmark = pytest.mark.anyio

URL = "/api/v1/users/me/settings"
ALICE = auth("alice@dgu.ac.kr")
BOB = auth("bob@dgu.ac.kr")


async def test_settings_are_empty_before_choosing(client: AsyncClient) -> None:
    response = await client.get(URL, headers=ALICE)

    assert response.status_code == 200
    assert response.json() == {"character": None, "homeWidgets": None}


async def test_settings_are_saved_per_user(client: AsyncClient) -> None:
    body = {"character": "akonyang", "homeWidgets": ["search", "cafeteria", "timetable"]}

    saved = await client.patch(URL, json=body, headers=ALICE)

    assert saved.status_code == 200
    assert saved.json() == body
    assert (await client.get(URL, headers=ALICE)).json() == body
    assert (await client.get(URL, headers=BOB)).json() == {"character": None, "homeWidgets": None}


async def test_patch_changes_only_sent_fields(client: AsyncClient) -> None:
    await client.patch(URL, json={"character": "akonyang"}, headers=ALICE)
    await client.patch(URL, json={"homeWidgets": ["search"]}, headers=ALICE)

    changed = await client.patch(URL, json={"character": "gamdeok"}, headers=ALICE)

    assert changed.json() == {"character": "gamdeok", "homeWidgets": ["search"]}


async def test_null_returns_to_default_and_empty_home_is_kept(client: AsyncClient) -> None:
    await client.patch(
        URL, json={"character": "akonyang", "homeWidgets": ["search"]}, headers=ALICE
    )

    changed = await client.patch(URL, json={"character": None, "homeWidgets": []}, headers=ALICE)

    assert changed.json() == {"character": None, "homeWidgets": []}


@pytest.mark.parametrize(
    "body",
    [
        {"character": ""},
        {"character": "<script>"},
        {"character": "a" * 31},
        {"homeWidgets": ["search", "search"]},
        {"homeWidgets": ["잘못된 이름"]},
        {"homeWidgets": [f"w{i}" for i in range(21)]},
    ],
)
async def test_invalid_settings_are_rejected(client: AsyncClient, body: dict[str, object]) -> None:
    response = await client.patch(URL, json=body, headers=ALICE)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_settings_require_login(client: AsyncClient) -> None:
    assert (await client.get(URL)).status_code == 401
    assert (await client.patch(URL, json={"character": "akonyang"})).status_code == 401


async def test_delete_me_removes_settings(client: AsyncClient) -> None:
    await client.patch(URL, json={"character": "akonyang"}, headers=ALICE)

    assert (await client.delete("/api/v1/users/me", headers=ALICE)).status_code == 204

    # SQLite는 지운 사용자의 id를 다시 쓸 수 있어서, 설정이 남으면 새 사용자에게 보인다
    assert (await client.get(URL, headers=ALICE)).json()["character"] is None


async def test_first_saves_at_the_same_time_are_merged(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """내가 조회한 직후 다른 요청이 먼저 저장한 상황: 조회가 한 번 비어 있게 만든다."""
    await client.patch(URL, json={"character": "akonyang"}, headers=ALICE)
    real, calls = repository.get_settings, 0

    async def stale_once(session: AsyncSession, user_id: int) -> UserSettings | None:
        nonlocal calls
        calls += 1
        return None if calls == 1 else await real(session, user_id)

    monkeypatch.setattr(repository, "get_settings", stale_once)

    response = await client.patch(URL, json={"homeWidgets": ["search"]}, headers=ALICE)

    assert response.status_code == 200
    assert response.json() == {"character": "akonyang", "homeWidgets": ["search"]}

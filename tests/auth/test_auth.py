import pytest
from httpx import AsyncClient

from app.auth import firebase
from app.common.exceptions import UnauthorizedException
from app.core.config import Settings
from tests.conftest import ADMIN_EMAIL, auth

pytestmark = pytest.mark.anyio


async def test_no_token_returns_401(client: AsyncClient) -> None:
    response = await client.get("/api/v1/users/me")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"


async def test_first_login_creates_user(client: AsyncClient) -> None:
    first = await client.get("/api/v1/users/me", headers=auth("alice@dgu.ac.kr"))
    second = await client.get("/api/v1/users/me", headers=auth("alice@dgu.ac.kr"))

    assert first.status_code == 200
    body = first.json()
    assert body["email"] == "alice@dgu.ac.kr"
    assert body["name"] == "alice"
    assert body["isAdmin"] is False
    assert {"pictureUrl", "createdAt"} <= body.keys()
    assert second.json()["id"] == body["id"]


async def test_admin_email_is_admin(client: AsyncClient) -> None:
    response = await client.get("/api/v1/users/me", headers=auth(ADMIN_EMAIL))

    assert response.json()["isAdmin"] is True


async def test_admin_can_list_users(client: AsyncClient) -> None:
    await client.get("/api/v1/users/me", headers=auth("alice@dgu.ac.kr"))

    response = await client.get("/api/v1/admin/users", headers=auth(ADMIN_EMAIL))

    assert response.status_code == 200
    emails = [user["email"] for user in response.json()["items"]]
    assert emails == ["alice@dgu.ac.kr", ADMIN_EMAIL]


async def test_non_admin_cannot_list_users(client: AsyncClient) -> None:
    response = await client.get("/api/v1/admin/users", headers=auth("alice@dgu.ac.kr"))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"


async def test_email_domain_restriction(client: AsyncClient, settings: Settings) -> None:
    settings.allowed_email_domains = ["dgu.ac.kr"]

    blocked = await client.get("/api/v1/users/me", headers=auth("bob@gmail.com"))
    allowed = await client.get("/api/v1/users/me", headers=auth("alice@dgu.ac.kr"))

    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "EMAIL_NOT_ALLOWED"
    assert allowed.status_code == 200


@pytest.fixture
def project_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        firebase, "get_settings", lambda: Settings(firebase_project_id="test-project")
    )


def fake_claims(**overrides: object) -> dict[str, object]:
    claims: dict[str, object] = {
        "iss": "https://securetoken.google.com/test-project",
        "sub": "uid-1",
        "email": "Alice@DGU.ac.kr",
        "name": "Alice",
    }
    return claims | overrides


async def test_valid_firebase_token(
    monkeypatch: pytest.MonkeyPatch, project_settings: None
) -> None:
    monkeypatch.setattr(firebase, "_verify", lambda token, project_id: fake_claims())

    identity = await firebase.verify_id_token("token")

    assert identity == firebase.FirebaseIdentity(
        uid="uid-1", email="alice@dgu.ac.kr", name="Alice", picture_url=None
    )


async def test_invalid_firebase_token_is_unauthorized(
    monkeypatch: pytest.MonkeyPatch, project_settings: None
) -> None:
    def raise_invalid(token: str, project_id: str) -> dict[str, object]:
        raise ValueError("Token expired")

    monkeypatch.setattr(firebase, "_verify", raise_invalid)

    with pytest.raises(UnauthorizedException):
        await firebase.verify_id_token("token")


async def test_token_from_other_project_is_unauthorized(
    monkeypatch: pytest.MonkeyPatch, project_settings: None
) -> None:
    other = fake_claims(iss="https://securetoken.google.com/other-project")
    monkeypatch.setattr(firebase, "_verify", lambda token, project_id: other)

    with pytest.raises(UnauthorizedException):
        await firebase.verify_id_token("token")


def test_settings_parse_comma_lists_and_db_url() -> None:
    settings = Settings(
        admin_emails="Admin@DGU.ac.kr, b@dgu.ac.kr",  # type: ignore[arg-type]
        database_url="  postgresql://u:p@host/db?sslmode=require&channel_binding=require\n",
    )

    assert settings.admin_emails == ["admin@dgu.ac.kr", "b@dgu.ac.kr"]
    assert settings.database_url == "postgresql+asyncpg://u:p@host/db?ssl=require"
    assert Settings(database_url="").database_url.startswith("sqlite+aiosqlite")


# ---- 회원 탈퇴 ----

ALICE = auth("alice@dgu.ac.kr")
BOB = auth("bob@dgu.ac.kr")
COURSE = {"name": "인공지능", "day": "MON", "startTime": "15:00", "endTime": "17:00"}


async def make_data(client: AsyncClient, headers: dict[str, str]) -> None:
    conversation = (await client.post("/api/v1/conversations", json={}, headers=headers)).json()
    sent = await client.post(
        f"/api/v1/conversations/{conversation['id']}/messages",
        json={"content": "안녕"},
        headers=headers,
    )
    assert sent.status_code == 201
    added = await client.post("/api/v1/timetables/me/courses", json=COURSE, headers=headers)
    assert added.status_code == 201


async def test_delete_me_removes_all_my_data(client: AsyncClient, settings: Settings) -> None:
    settings.daily_message_limit = 5
    old_id = (await client.get("/api/v1/users/me", headers=ALICE)).json()["id"]
    await make_data(client, ALICE)
    await make_data(client, BOB)

    deleted = await client.delete("/api/v1/users/me", headers=ALICE)

    assert deleted.status_code == 204
    # 같은 Google 계정으로 다시 오면 새 사용자로 가입된다 (예전 데이터는 없다)
    again = (await client.get("/api/v1/users/me", headers=ALICE)).json()
    assert again["id"] != old_id
    assert (await client.get("/api/v1/conversations", headers=ALICE)).json()["items"] == []
    assert (await client.get("/api/v1/timetables/me", headers=ALICE)).json()["courses"] == []
    conversation = (await client.post("/api/v1/conversations", json={}, headers=ALICE)).json()
    sent = await client.post(
        f"/api/v1/conversations/{conversation['id']}/messages",
        json={"content": "다시 안녕"},
        headers=ALICE,
    )
    assert sent.json()["remainingToday"] == 4  # 하루 사용량도 지워졌다

    # 다른 사용자의 데이터는 그대로다
    assert len((await client.get("/api/v1/conversations", headers=BOB)).json()["items"]) == 1
    assert len((await client.get("/api/v1/timetables/me", headers=BOB)).json()["courses"]) == 1


async def test_delete_me_requires_login(client: AsyncClient) -> None:
    response = await client.delete("/api/v1/users/me")

    assert response.status_code == 401

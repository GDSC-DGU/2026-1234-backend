from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Barrier, Thread
from typing import Any

import pytest
import requests
from google.auth.exceptions import TransportError
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import firebase
from app.auth.dependencies import get_identity
from app.auth.models import User, WithdrawnAccount
from app.chat import service as chat_service
from app.common.exceptions import AppException, UnauthorizedException
from app.common.time import utc_now
from app.core.config import Settings
from app.core.database import get_session
from app.main import app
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


async def test_admin_can_list_users_by_page(client: AsyncClient) -> None:
    for name in ("a", "b", "c"):
        await client.get("/api/v1/users/me", headers=auth(f"{name}@dgu.ac.kr"))

    async def page(**params: int) -> list[str]:
        response = await client.get("/api/v1/admin/users", params=params, headers=auth(ADMIN_EMAIL))
        assert response.status_code == 200
        return [user["email"] for user in response.json()["items"]]

    assert await page(limit=2) == ["a@dgu.ac.kr", "b@dgu.ac.kr"]
    assert await page(limit=3, offset=2) == ["c@dgu.ac.kr", ADMIN_EMAIL]
    assert await page(limit=3, offset=5) == []


@pytest.mark.parametrize(
    ("name", "value"), [("limit", 0), ("limit", 101), ("offset", -1), ("offset", 2**31)]
)
async def test_out_of_range_user_page_is_rejected(
    client: AsyncClient, name: str, value: int
) -> None:
    response = await client.get(
        "/api/v1/admin/users", params={name: value}, headers=auth(ADMIN_EMAIL)
    )

    assert response.status_code == 400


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
        "email_verified": True,
        "auth_time": 1_798_000_000,
        "name": "Alice",
    }
    return claims | overrides


async def test_valid_firebase_token(
    monkeypatch: pytest.MonkeyPatch, project_settings: None
) -> None:
    monkeypatch.setattr(firebase, "_verify", lambda token, project_id: fake_claims())

    identity = await firebase.verify_id_token("token")

    assert identity == firebase.FirebaseIdentity(
        uid="uid-1",
        email="alice@dgu.ac.kr",
        name="Alice",
        picture_url=None,
        auth_time=datetime.fromtimestamp(1_798_000_000, UTC),
    )


@pytest.mark.parametrize("verified", [False, None, "true"])
async def test_unverified_email_is_unauthorized(
    monkeypatch: pytest.MonkeyPatch, project_settings: None, verified: object
) -> None:
    claims = fake_claims(email_verified=verified)
    monkeypatch.setattr(firebase, "_verify", lambda token, project_id: claims)

    with pytest.raises(UnauthorizedException):
        await firebase.verify_id_token("token")


async def test_google_key_server_down_is_503(
    monkeypatch: pytest.MonkeyPatch, project_settings: None
) -> None:
    def raise_transport(token: str, project_id: str) -> dict[str, object]:
        raise TransportError("connection failed")

    monkeypatch.setattr(firebase, "_verify", raise_transport)

    with pytest.raises(AppException) as caught:
        await firebase.verify_id_token("token")
    assert (caught.value.status_code, caught.value.code) == (503, "AUTH_UNAVAILABLE")


@pytest.mark.parametrize("claims", [fake_claims(auth_time=None), fake_claims(auth_time=0)])
async def test_empty_auth_time_is_treated_as_oldest(
    monkeypatch: pytest.MonkeyPatch, project_settings: None, claims: dict[str, object]
) -> None:
    monkeypatch.setattr(firebase, "_verify", lambda token, project_id: claims)

    identity = await firebase.verify_id_token("token")

    assert identity.auth_time == datetime.fromtimestamp(0, UTC)


async def test_slow_google_key_server_is_503_after_short_timeout(
    monkeypatch: pytest.MonkeyPatch, project_settings: None
) -> None:
    timeouts: list[object] = []

    def too_slow(
        self: object, request: object, stream: bool = False, timeout: object = None, *args: object
    ) -> None:
        timeouts.append(timeout)
        raise requests.ConnectTimeout("too slow")

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", too_slow)

    with pytest.raises(AppException) as caught:
        await firebase.verify_id_token("token")

    assert (caught.value.status_code, caught.value.code) == (503, "AUTH_UNAVAILABLE")
    assert timeouts == [5.0]


def test_threads_share_google_keys_but_not_connections() -> None:
    # 토큰은 여러 스레드에서 동시에 검증한다. requests.Session은 스레드끼리 나눠 쓰면 안 된다
    fetched: list[str] = []

    class KeyServer(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            fetched.append(self.path)
            self.send_response(200)
            self.send_header("Cache-Control", "public, max-age=3600")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, format: str, *args: object) -> None:
            pass

    both_running = Barrier(2, timeout=5)

    def get_request(_: int) -> Callable[..., Any]:
        both_running.wait()
        return firebase._cached_request()

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(get_request, range(2))
    assert first is not second

    with HTTPServer(("127.0.0.1", 0), KeyServer) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/certs"
        try:
            keys = [request(url, method="GET").data for request in (first, second)]
        finally:
            server.shutdown()

    assert keys == [b"{}", b"{}"]
    assert fetched == ["/certs"]  # 두 번째는 첫 번째가 받은 키를 다시 쓴다


def test_small_clock_difference_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    received: dict[str, object] = {}

    def record(token: str, request: object, **options: object) -> dict[str, object]:
        received.update(options)
        return {}

    monkeypatch.setattr(firebase.id_token, "verify_firebase_token", record)

    firebase._verify("token", "test-project")

    assert received == {"audience": "test-project", "clock_skew_in_seconds": 10}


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
    assert sent.json()["remainingToday"] == 3  # 탈퇴 전에 쓴 1번도 센다

    # 다른 사용자의 데이터는 그대로다
    assert len((await client.get("/api/v1/conversations", headers=BOB)).json()["items"]) == 1
    assert len((await client.get("/api/v1/timetables/me", headers=BOB)).json()["courses"]) == 1


async def test_delete_me_requires_login(client: AsyncClient) -> None:
    response = await client.delete("/api/v1/users/me")

    assert response.status_code == 401


def log_in_at(auth_time: datetime) -> None:
    """ALICE가 auth_time에 로그인해서 받은 토큰을 쓰는 것처럼 만든다."""
    app.dependency_overrides[get_identity] = lambda: firebase.FirebaseIdentity(
        uid="uid-alice",
        email="alice@dgu.ac.kr",
        name="alice",
        picture_url=None,
        auth_time=auth_time,
    )


async def send(client: AsyncClient) -> int:
    """메시지를 하나 보내고 남은 횟수를 돌려준다. 한도를 넘으면 -1."""
    conversation = (await client.post("/api/v1/conversations", json={})).json()
    sent = await client.post(
        f"/api/v1/conversations/{conversation['id']}/messages", json={"content": "안녕"}
    )
    return -1 if sent.status_code == 429 else sent.json()["remainingToday"]


async def test_token_from_before_withdrawal_cannot_sign_up_again(client: AsyncClient) -> None:
    log_in_at(utc_now() - timedelta(minutes=5))
    await client.get("/api/v1/users/me")
    assert (await client.delete("/api/v1/users/me")).status_code == 204

    refused = [await client.get("/api/v1/users/me") for _ in range(2)]

    assert [r.status_code for r in refused] == [401, 401]

    log_in_at(utc_now() + timedelta(seconds=1))  # Google로 다시 로그인
    assert (await client.get("/api/v1/users/me")).status_code == 200


async def test_repeated_withdrawal_does_not_reset_daily_limit(
    client: AsyncClient, settings: Settings
) -> None:
    settings.daily_message_limit = 3
    remaining = []
    for _ in range(4):
        log_in_at(utc_now() + timedelta(seconds=1))
        remaining.append(await send(client))
        assert (await client.delete("/api/v1/users/me")).status_code == 204

    assert remaining == [2, 1, 0, -1]


async def test_usage_before_withdrawal_is_not_counted_next_day(
    client: AsyncClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.daily_message_limit = 3
    log_in_at(utc_now())
    await send(client)
    assert (await client.delete("/api/v1/users/me")).status_code == 204
    log_in_at(utc_now() + timedelta(seconds=1))  # 탈퇴한 뒤에 다시 로그인

    tomorrow = (datetime.now(UTC) + timedelta(days=1, hours=9)).date()
    monkeypatch.setattr("app.auth.service.today_kst", lambda: tomorrow)
    monkeypatch.setattr("app.chat.service.today_kst", lambda: tomorrow)

    assert await send(client) == 2


async def test_withdrawal_record_has_no_personal_data_and_expires(client: AsyncClient) -> None:
    old = WithdrawnAccount(
        uid_hash="0" * 64,
        withdrawn_at=utc_now() - timedelta(hours=25),
        day=utc_now().date() - timedelta(days=1),
        used=3,
    )
    async for session in app.dependency_overrides[get_session]():
        session.add(old)
        await session.commit()

    log_in_at(utc_now())
    await client.get("/api/v1/users/me")
    await client.delete("/api/v1/users/me")

    async for session in app.dependency_overrides[get_session]():
        records = (await session.execute(select(WithdrawnAccount))).scalars().all()
    # 하루 지난 기록은 지워지고, 방금 탈퇴한 기록에는 원래 uid가 그대로 남지 않는다
    assert len(records) == 1
    assert len(records[0].uid_hash) == 64
    assert "uid-alice" not in records[0].uid_hash


@pytest.mark.filterwarnings("error::sqlalchemy.exc.SAWarning")
async def test_overlapping_withdrawals_both_succeed(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """탈퇴 버튼을 두 번 누른 경우: 한 요청이 지우기 직전에 다른 요청이 먼저 탈퇴를 끝낸다."""
    log_in_at(utc_now() + timedelta(seconds=1))
    await send(client)
    original = chat_service.delete_user_data
    first_done: list[int] = []

    async def finish_other_first(session: AsyncSession, user_id: int, day: date) -> int:
        monkeypatch.setattr(chat_service, "delete_user_data", original)
        first_done.append((await client.delete("/api/v1/users/me")).status_code)
        return await original(session, user_id, day)

    monkeypatch.setattr(chat_service, "delete_user_data", finish_other_first)

    second = await client.delete("/api/v1/users/me")

    assert (first_done, second.status_code) == ([204], 204)
    async for session in app.dependency_overrides[get_session]():
        assert (await session.execute(select(User))).scalars().all() == []
        record = (await session.execute(select(WithdrawnAccount))).scalars().one()
    assert record.used == 1  # 나중 요청이 읽은 0으로 덮어쓰지 않는다

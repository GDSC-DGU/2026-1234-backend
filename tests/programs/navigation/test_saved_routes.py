"""경로 저장·공유 테스트. 실제 길안내 데이터를 쓴다 (정문 22, 중앙도서관 16)."""

from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.programs.navigation import saved_route_repository, saved_route_service
from app.programs.navigation.models import SavedRoute
from tests.conftest import auth

pytestmark = pytest.mark.anyio

URL = "/api/v1/saved-routes"
ALICE = auth("alice@dgu.ac.kr")
BOB = auth("bob@dgu.ac.kr")
FRONT_GATE, LIBRARY = 22, 16


def body(start: int = FRONT_GATE, goal: int = LIBRARY, **extra: Any) -> dict[str, Any]:
    return {"from": {"placeId": start}, "to": {"placeId": goal}, **extra}


async def save(client: AsyncClient, **extra: Any) -> dict[str, Any]:
    response = await client.post(URL, json=body(**extra), headers=ALICE)
    assert response.status_code == 201, response.text
    return response.json()


async def items(client: AsyncClient, headers: dict[str, str] = ALICE) -> list[dict[str, Any]]:
    response = await client.get(URL, headers=headers)
    assert response.status_code == 200
    return response.json()["items"]


# ---- 저장 ----


async def test_save_and_list(client: AsyncClient) -> None:
    route = (await client.post("/api/v1/routes", json=body())).json()

    saved = await save(client)

    assert saved["from"] == {"id": FRONT_GATE, "name": "정문"}
    assert saved["to"]["id"] == LIBRARY
    assert saved["title"] == f"정문 → {saved['to']['name']}"  # 이름을 안 주면 자동으로 붙인다
    assert saved["totalSeconds"] == route["summary"]["totalSeconds"]
    assert saved["options"]["mode"] == "FASTEST"
    assert saved["shareToken"] is None
    assert await items(client) == [saved]
    assert await items(client, BOB) == []


async def test_saved_route_can_be_sent_to_routes_api(client: AsyncClient) -> None:
    saved = await save(client, options={"mode": "EASIEST", "avoidStairs": True})

    request = {
        "from": {"placeId": saved["from"]["id"]},
        "to": {"placeId": saved["to"]["id"]},
        "options": saved["options"],
    }
    route = (await client.post("/api/v1/routes", json=request)).json()

    assert route["summary"]["totalSeconds"] == saved["totalSeconds"]


async def test_newest_first(client: AsyncClient) -> None:
    first = await save(client)
    second = await save(client, start=LIBRARY, goal=FRONT_GATE)

    assert [r["id"] for r in await items(client)] == [second["id"], first["id"]]


async def test_same_route_is_saved_once_and_can_be_renamed(client: AsyncClient) -> None:
    first = await save(client, title="등굣길")
    again = await save(client)
    renamed = await save(client, title="지름길")
    other = await save(client, options={"avoidStairs": True})

    assert again == first  # 이름을 안 보내면 그대로다
    assert (renamed["id"], renamed["title"]) == (first["id"], "지름길")
    assert other["id"] != first["id"]  # 옵션이 다르면 다른 경로다
    assert len(await items(client)) == 2


async def test_first_saves_at_the_same_time_make_one(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """같은 버튼을 빠르게 두 번 누른 상황: 첫 조회가 비어 있게 만든다."""
    first = await save(client)
    real, calls = saved_route_repository.find_same, 0

    async def stale_once(session: AsyncSession, route: SavedRoute) -> SavedRoute | None:
        nonlocal calls
        calls += 1
        return None if calls == 1 else await real(session, route)

    monkeypatch.setattr(saved_route_repository, "find_same", stale_once)

    assert await save(client) == first
    assert len(await items(client)) == 1


@pytest.mark.parametrize(
    ("payload", "status", "code"),
    [
        (body(goal=FRONT_GATE), 400, "SAME_PLACE"),
        (body(goal=999_999), 404, "PLACE_NOT_FOUND"),
        (body(title="   "), 400, "VALIDATION_ERROR"),
        (body(title="가" * 101), 400, "VALIDATION_ERROR"),
    ],
)
async def test_invalid_route_is_not_saved(
    client: AsyncClient, payload: dict[str, Any], status: int, code: str
) -> None:
    response = await client.post(URL, json=payload, headers=ALICE)

    assert (response.status_code, response.json()["error"]["code"]) == (status, code)
    assert await items(client) == []


async def test_limit(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(saved_route_service, "MAX_SAVED_ROUTES", 1)
    first = await save(client)

    response = await client.post(URL, json=body(LIBRARY, FRONT_GATE), headers=ALICE)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "TOO_MANY_SAVED_ROUTES"
    assert await save(client) == first  # 이미 저장한 경로는 가득 차도 된다


async def test_delete_only_my_route(client: AsyncClient) -> None:
    saved = await save(client)

    denied = await client.delete(f"{URL}/{saved['id']}", headers=BOB)
    assert (denied.status_code, denied.json()["error"]["code"]) == (404, "SAVED_ROUTE_NOT_FOUND")
    assert len(await items(client)) == 1

    assert (await client.delete(f"{URL}/{saved['id']}", headers=ALICE)).status_code == 204
    assert await items(client) == []


async def test_requires_login(client: AsyncClient) -> None:
    assert (await client.get(URL)).status_code == 401
    assert (await client.post(URL, json=body())).status_code == 401
    assert (await client.delete(f"{URL}/1")).status_code == 401
    assert (await client.post(f"{URL}/1/share")).status_code == 401
    assert (await client.delete(f"{URL}/1/share")).status_code == 401


# ---- 공유 ----


async def share(client: AsyncClient, route_id: int) -> str:
    response = await client.post(f"{URL}/{route_id}/share", headers=ALICE)
    assert response.status_code == 200, response.text
    return response.json()["shareToken"]


async def test_shared_route_opens_without_login_or_owner_info(client: AsyncClient) -> None:
    saved = await save(client, title="등굣길", options={"avoidStairs": True})
    token = await share(client, saved["id"])

    response = await client.get(f"/api/v1/shared-routes/{token}")

    assert response.status_code == 200
    shared = response.json()
    assert shared.keys() == {"title", "from", "to", "options", "route"}  # 만든 사람은 알리지 않는다
    assert (shared["title"], shared["from"]) == ("등굣길", saved["from"])
    assert shared["options"]["avoidStairs"] is True
    assert shared["route"]["summary"]["totalSeconds"] == saved["totalSeconds"]
    assert shared["route"]["steps"]
    assert "alice" not in response.text


async def test_share_twice_keeps_the_link(client: AsyncClient) -> None:
    saved = await save(client)

    token = await share(client, saved["id"])

    assert len(token) >= 20
    assert await share(client, saved["id"]) == token
    assert (await items(client))[0]["shareToken"] == token


async def test_stop_sharing_and_share_again_makes_a_new_link(client: AsyncClient) -> None:
    saved = await save(client)
    old = await share(client, saved["id"])

    stopped = await client.delete(f"{URL}/{saved['id']}/share", headers=ALICE)

    assert stopped.status_code == 204
    closed = await client.get(f"/api/v1/shared-routes/{old}")
    assert (closed.status_code, closed.json()["error"]["code"]) == (404, "SHARED_ROUTE_NOT_FOUND")
    assert await share(client, saved["id"]) != old


async def test_other_user_cannot_change_sharing(client: AsyncClient) -> None:
    saved = await save(client)
    token = await share(client, saved["id"])

    assert (await client.post(f"{URL}/{saved['id']}/share", headers=BOB)).status_code == 404
    assert (await client.delete(f"{URL}/{saved['id']}/share", headers=BOB)).status_code == 404
    assert (await client.get(f"/api/v1/shared-routes/{token}")).status_code == 200


async def test_link_closes_when_route_or_account_is_deleted(client: AsyncClient) -> None:
    first = await save(client)
    second = await save(client, start=LIBRARY, goal=FRONT_GATE)
    first_token, second_token = await share(client, first["id"]), await share(client, second["id"])

    await client.delete(f"{URL}/{first['id']}", headers=ALICE)
    assert (await client.get(f"/api/v1/shared-routes/{first_token}")).status_code == 404

    assert (await client.delete("/api/v1/users/me", headers=ALICE)).status_code == 204
    assert (await client.get(f"/api/v1/shared-routes/{second_token}")).status_code == 404
    assert await items(client) == []


# ---- 입력 정리, 동시 요청 ----


async def test_title_spaces_are_removed(client: AsyncClient) -> None:
    saved = await save(client, title="  집 가는 길 ")

    assert saved["title"] == "집 가는 길"


def run_after_first_read(
    monkeypatch: pytest.MonkeyPatch, meanwhile: Callable[[], Awaitable[None]]
) -> None:
    """요청이 경로를 처음 읽은 직후에, 다른 요청(meanwhile)이 먼저 끝나게 한다."""
    original = saved_route_repository.get

    async def read(session: AsyncSession, user_id: int, route_id: int) -> SavedRoute | None:
        route = await original(session, user_id, route_id)
        monkeypatch.setattr(saved_route_repository, "get", original)
        await meanwhile()
        return route

    monkeypatch.setattr(saved_route_repository, "get", read)


async def test_sharing_twice_at_once_gives_one_link(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"{URL}/{(await save(client))['id']}/share"
    tokens: list[str] = []

    async def share() -> None:
        tokens.append((await client.post(url, headers=ALICE)).json()["shareToken"])

    run_after_first_read(monkeypatch, share)
    await share()

    assert len(tokens) == 2
    assert tokens[0] == tokens[1]
    assert (await client.get(f"/api/v1/shared-routes/{tokens[0]}")).status_code == 200


async def test_sharing_a_route_deleted_meanwhile_is_404(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"{URL}/{(await save(client))['id']}"

    async def delete() -> None:
        assert (await client.delete(url, headers=ALICE)).status_code == 204

    run_after_first_read(monkeypatch, delete)
    response = await client.post(f"{url}/share", headers=ALICE)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "SAVED_ROUTE_NOT_FOUND"


async def test_stop_sharing_a_route_deleted_meanwhile_does_not_fail(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"{URL}/{(await save(client))['id']}"
    await client.post(f"{url}/share", headers=ALICE)

    async def delete() -> None:
        assert (await client.delete(url, headers=ALICE)).status_code == 204

    run_after_first_read(monkeypatch, delete)
    response = await client.delete(f"{url}/share", headers=ALICE)

    assert response.status_code in (204, 404)  # 어느 요청이 먼저 끝났는지에 따라 다르다

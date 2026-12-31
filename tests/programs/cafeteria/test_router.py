import datetime as dt

import pytest
from httpx import AsyncClient

from app.programs.cafeteria import service
from app.programs.cafeteria.service import ALL_CLOSED_NOTE
from tests.programs.cafeteria.conftest import FakeCoop

pytestmark = pytest.mark.anyio

URL = "/api/v1/cafeterias/today"


@pytest.fixture(autouse=True)
def today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "today_kst", lambda: dt.date(2026, 11, 19))


async def test_today_menu_without_login(client: AsyncClient, coop: FakeCoop) -> None:
    response = await client.get(URL)

    assert response.status_code == 200
    body = response.json()
    assert body["date"] == "2026-11-19"
    assert body["stale"] is False
    assert body["note"] is None
    assert body["url"].endswith("sday=1795014000")
    assert [c["name"] for c in body["cafeterias"]] == [
        "상록원3층식당",
        "상록원2층식당",
        "상록원1층식당(솥앤누들)",
    ]
    open_cafeteria = next(c for c in body["cafeterias"] if not c["closed"])
    assert open_cafeteria["meals"][0].keys() == {"meal", "corner", "menu"}


async def test_today_menu_when_all_closed(
    client: AsyncClient, coop: FakeCoop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "today_kst", lambda: dt.date(2026, 11, 22))

    body = (await client.get(URL)).json()

    assert body["note"] == ALL_CLOSED_NOTE
    assert all(c["closed"] for c in body["cafeterias"])


async def test_today_menu_uses_cache(client: AsyncClient, coop: FakeCoop) -> None:
    await client.get(URL)
    await client.get(URL)

    assert coop.requests == 1


async def test_site_down_is_503(client: AsyncClient, coop: FakeCoop) -> None:
    coop.down = True

    response = await client.get(URL)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SOURCE_UNAVAILABLE"


async def test_changed_page_is_503(client: AsyncClient, coop: FakeCoop) -> None:
    coop.broken = True

    response = await client.get(URL)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SOURCE_CHANGED"

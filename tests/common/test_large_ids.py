"""경로의 정수 id가 DB의 INTEGER 범위를 넘으면 없는 id와 같은 404를 주는지 확인한다."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat.models import Conversation
from tests.conftest import auth

pytestmark = pytest.mark.anyio

ALICE = auth("alice@dgu.ac.kr")

COURSE = {"name": "자료구조", "day": "MON", "startTime": "09:00", "endTime": "10:30"}

# DB를 정수 id로 조회하는 모든 엔드포인트와, id가 없을 때의 에러 코드
ENDPOINTS: list[tuple[str, str, dict[str, Any] | None, str]] = [
    ("GET", "/api/v1/conversations/{id}", None, "CONVERSATION_NOT_FOUND"),
    ("DELETE", "/api/v1/conversations/{id}", None, "CONVERSATION_NOT_FOUND"),
    ("POST", "/api/v1/conversations/{id}/messages", {"content": "안녕"}, "CONVERSATION_NOT_FOUND"),
    ("DELETE", "/api/v1/saved-routes/{id}", None, "SAVED_ROUTE_NOT_FOUND"),
    ("POST", "/api/v1/saved-routes/{id}/share", None, "SAVED_ROUTE_NOT_FOUND"),
    ("DELETE", "/api/v1/saved-routes/{id}/share", None, "SAVED_ROUTE_NOT_FOUND"),
    ("PUT", "/api/v1/timetables/me/courses/{id}", COURSE, "COURSE_NOT_FOUND"),
    ("DELETE", "/api/v1/timetables/me/courses/{id}", None, "COURSE_NOT_FOUND"),
]


# PostgreSQL은 2^31부터, SQLite는 2^63부터 오류가 났다. 음수도 범위를 벗어날 수 있다.
# 2^31-1은 DB에 넣을 수 있는 가장 큰 id다.
@pytest.mark.parametrize("missing_id", [2**31 - 1, 2**31, 2**63, -(2**31) - 1, -(2**63) - 1])
@pytest.mark.parametrize(("method", "path", "body", "code"), ENDPOINTS)
async def test_id_out_of_db_range_is_404(
    client: AsyncClient,
    method: str,
    path: str,
    body: dict[str, Any] | None,
    code: str,
    missing_id: int,
) -> None:
    response = await client.request(method, path.format(id=missing_id), json=body, headers=ALICE)

    assert (response.status_code, response.json()["error"]["code"]) == (404, code)


async def test_largest_db_id_still_works(client: AsyncClient, session: AsyncSession) -> None:
    me = (await client.get("/api/v1/users/me", headers=ALICE)).json()
    session.add(Conversation(id=2**31 - 1, user_id=me["id"], title="마지막 대화"))
    await session.commit()

    response = await client.get(f"/api/v1/conversations/{2**31 - 1}", headers=ALICE)

    assert (response.status_code, response.json()["title"]) == (200, "마지막 대화")

from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient

from app.core.database import get_session
from app.main import app
from app.programs.navigation.service import locate_room
from app.timetable.models import TimetableCourse
from app.timetable.schemas import MAX_COURSES, MAX_PASTE_LENGTH
from tests.conftest import auth

pytestmark = pytest.mark.anyio

ALICE = auth("alice@dgu.ac.kr")
BOB = auth("bob@dgu.ac.kr")
COURSES = "/api/v1/timetables/me/courses"
MINE = "/api/v1/timetables/me"
EXCEL_GRID = (Path(__file__).parent / "fixtures" / "excel_grid_paste.txt").read_text(
    encoding="utf-8"
)

MANUAL = {
    "name": "소프트웨어공학",
    "day": "MON",
    "startTime": "10:30",
    "endTime": "12:00",
    "buildingName": "신공학관",
    "roomNumber": "4142",
}


def without_id(courses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in c.items() if k != "id"} for c in courses]


async def add(client: AsyncClient, course: dict[str, Any], headers: dict = ALICE) -> dict:
    response = await client.post(COURSES, json=course, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


async def parse(client: AsyncClient, text: str = EXCEL_GRID) -> dict:
    response = await client.post("/api/v1/timetables/parse", json={"text": text}, headers=ALICE)
    assert response.status_code == 200
    return response.json()


async def test_parse_text_over_limit_is_400(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/timetables/parse", json={"text": "가" * (MAX_PASTE_LENGTH + 1)}, headers=ALICE
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


# ---- 직접 입력 (기본) ----


async def test_add_course_minimal(client: AsyncClient) -> None:
    course = await add(
        client, {"name": "채플", "day": "WED", "startTime": "12:00", "endTime": "13:00"}
    )

    assert course["id"] is not None
    assert (course["buildingName"], course["floor"], course["location"]) == (None, None, None)


async def test_add_course_links_navigation(client: AsyncClient) -> None:
    course = await add(client, MANUAL)

    assert course["floor"] == 4
    # 4142호는 길안내에 강의실로 등록돼 있어서 그 강의실까지 안내한다
    assert course["location"]["precision"] == "FLOOR"
    assert course["location"]["placeName"] == "신공학관 4142호 (대강당)"


async def test_add_course_with_alias_building(client: AsyncClient) -> None:
    course = await add(client, {**MANUAL, "buildingName": "신공"})

    assert course["location"]["buildingName"] == "신공학관"


async def test_list_is_sorted_by_day_and_time(client: AsyncClient) -> None:
    await add(client, {**MANUAL, "name": "목요일", "day": "THU"})
    await add(client, {**MANUAL, "name": "월요일 오후", "startTime": "15:00", "endTime": "16:00"})
    await add(client, MANUAL)

    response = await client.get(MINE, headers=ALICE)

    names = [c["name"] for c in response.json()["courses"]]
    assert names == ["소프트웨어공학", "월요일 오후", "목요일"]
    assert response.json()["updatedAt"] is not None


async def test_update_course(client: AsyncClient) -> None:
    course = await add(client, MANUAL)

    response = await client.put(
        f"{COURSES}/{course['id']}",
        json={**MANUAL, "day": "TUE", "buildingName": "혜화관", "roomNumber": "301"},
        headers=ALICE,
    )

    updated = response.json()
    assert response.status_code == 200
    assert updated["id"] == course["id"]
    assert (updated["day"], updated["floor"]) == ("TUE", 3)
    assert updated["location"]["buildingName"] == "혜화관"


async def test_delete_course(client: AsyncClient) -> None:
    keep = await add(client, MANUAL)
    gone = await add(client, {**MANUAL, "name": "지울 과목"})

    deleted = await client.delete(f"{COURSES}/{gone['id']}", headers=ALICE)
    response = await client.get(MINE, headers=ALICE)

    assert deleted.status_code == 204
    assert [c["id"] for c in response.json()["courses"]] == [keep["id"]]


async def test_other_users_course_is_not_found(client: AsyncClient) -> None:
    course = await add(client, MANUAL)

    updated = await client.put(f"{COURSES}/{course['id']}", json=MANUAL, headers=BOB)
    deleted = await client.delete(f"{COURSES}/{course['id']}", headers=BOB)
    bobs = await client.get(MINE, headers=BOB)

    assert updated.status_code == 404
    assert updated.json()["error"]["code"] == "COURSE_NOT_FOUND"
    assert deleted.status_code == 404
    assert bobs.json()["courses"] == []


@pytest.mark.parametrize(
    "bad",
    [
        {"endTime": "09:00"},  # 끝이 시작보다 빠름
        {"startTime": "25:00"},
        {"day": "월"},
        {"name": ""},
    ],
)
async def test_add_course_validation(client: AsyncClient, bad: dict[str, str]) -> None:
    response = await client.post(COURSES, json={**MANUAL, **bad}, headers=ALICE)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_add_course_limit(client: AsyncClient) -> None:
    await client.put(MINE, json={"courses": [MANUAL] * MAX_COURSES}, headers=ALICE)

    response = await client.post(COURSES, json=MANUAL, headers=ALICE)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "TOO_MANY_COURSES"


async def test_requires_login(client: AsyncClient) -> None:
    assert (await client.get(MINE)).status_code == 401
    assert (await client.post(COURSES, json=MANUAL)).status_code == 401


# ---- 엑셀 붙여넣기 (편의 기능) ----


async def test_parse_excel_paste(client: AsyncClient) -> None:
    body = await parse(client)

    assert body["warnings"] == []
    assert len(body["courses"]) == 10
    first = body["courses"][0]
    assert first["id"] is None
    assert first["name"] == "소프트웨어공학"
    assert (first["day"], first["startTime"], first["endTime"]) == ("MON", "10:30", "12:00")
    assert (first["roomNumber"], first["buildingName"], first["floor"]) == ("5145", "신공학관", 5)


async def test_parse_links_building_for_navigation(client: AsyncClient) -> None:
    body = await parse(client)

    location = body["courses"][0]["location"]
    assert location["buildingName"] == "신공학관"
    # 신공학관 5층은 아직 길안내 데이터가 없어서 건물까지만 안내한다
    assert location["precision"] == "BUILDING"
    assert location["placeName"] == "신공학관"
    assert location["placeId"] is not None


async def test_parse_does_not_save(client: AsyncClient) -> None:
    await parse(client)

    response = await client.get(MINE, headers=ALICE)
    assert response.json() == {"courses": [], "updatedAt": None}


async def test_parse_garbage_gives_warnings(client: AsyncClient) -> None:
    body = await parse(client, "아무 글자")

    assert body["courses"] == []
    assert body["warnings"]


async def test_parse_requires_login(client: AsyncClient) -> None:
    response = await client.post("/api/v1/timetables/parse", json={"text": EXCEL_GRID})

    assert response.status_code == 401


async def test_parse_empty_text_is_rejected(client: AsyncClient) -> None:
    response = await client.post("/api/v1/timetables/parse", json={"text": ""}, headers=ALICE)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_save_parsed_timetable(client: AsyncClient) -> None:
    preview = await parse(client)

    saved = await client.put(MINE, json={"courses": preview["courses"]}, headers=ALICE)
    mine = await client.get(MINE, headers=ALICE)

    assert saved.status_code == 200
    assert without_id(saved.json()["courses"]) == without_id(preview["courses"])
    assert all(c["id"] is not None for c in mine.json()["courses"])
    assert mine.json()["courses"] == saved.json()["courses"]


async def test_save_replaces_whole_timetable(client: AsyncClient) -> None:
    await add(client, {**MANUAL, "name": "직접 넣은 과목"})
    preview = await parse(client)

    await client.put(MINE, json={"courses": preview["courses"][:1]}, headers=ALICE)

    response = await client.get(MINE, headers=ALICE)
    assert [c["name"] for c in response.json()["courses"]] == ["소프트웨어공학"]


async def test_save_fills_room_fields_from_raw_room(client: AsyncClient) -> None:
    course = {
        "name": "엑셀 과목",
        "day": "FRI",
        "startTime": "09:00",
        "endTime": "10:30",
        "room": "301(혜화관 402-301 강의실)",
    }

    response = await client.put(MINE, json={"courses": [course]}, headers=ALICE)

    saved = response.json()["courses"][0]
    assert (saved["roomNumber"], saved["buildingName"], saved["floor"]) == ("301", "혜화관", 3)
    assert saved["location"]["buildingName"] == "혜화관"


async def test_timetables_are_per_user(client: AsyncClient) -> None:
    preview = await parse(client)
    await client.put(MINE, json={"courses": preview["courses"]}, headers=ALICE)

    response = await client.get(MINE, headers=BOB)

    assert response.json()["courses"] == []


async def test_delete_whole_timetable(client: AsyncClient) -> None:
    await add(client, MANUAL)

    deleted = await client.delete(MINE, headers=ALICE)
    response = await client.get(MINE, headers=ALICE)

    assert deleted.status_code == 204
    assert response.json()["courses"] == []


# ---- 길안내 장소 연결 ----


def test_locate_room_floor_with_data() -> None:
    location = locate_room("신공학관", 4)

    assert location is not None
    assert (location.precision, location.place_name) == ("FLOOR", "신공학관 4층")


def test_locate_room_unknown_building() -> None:
    assert locate_room("없는건물", 1) is None
    assert locate_room(None, 1) is None


# ---- 검수 반영: 파생값 검증 (실패하면 아무것도 바뀌지 않는다) ----

LONG_ROOM = "A" * 30 + "(신공학관 401-5145 강의실)"  # 원문에서 뽑은 호실이 20자를 넘는다


async def test_add_rejects_room_with_too_long_derived_value(client: AsyncClient) -> None:
    keep = await add(client, MANUAL)

    response = await client.post(
        COURSES,
        json={**MANUAL, "room": LONG_ROOM, "roomNumber": None, "buildingName": None},
        headers=ALICE,
    )
    mine = await client.get(MINE, headers=ALICE)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "호실" in response.json()["error"]["message"]
    assert [c["id"] for c in mine.json()["courses"]] == [keep["id"]]


async def test_update_rejects_too_long_derived_value_and_keeps_course(client: AsyncClient) -> None:
    course = await add(client, MANUAL)
    bad = {**MANUAL, "room": LONG_ROOM, "roomNumber": None, "buildingName": None}

    response = await client.put(f"{COURSES}/{course['id']}", json=bad, headers=ALICE)
    again = await client.put(
        f"{COURSES}/{course['id']}", json={**MANUAL, "name": "수정됨"}, headers=ALICE
    )

    assert response.status_code == 400
    assert again.status_code == 200
    assert again.json()["name"] == "수정됨"


async def test_save_all_rejects_bad_course_and_keeps_existing(client: AsyncClient) -> None:
    keep = await add(client, MANUAL)
    bad = {**MANUAL, "room": LONG_ROOM, "roomNumber": None, "buildingName": None}

    response = await client.put(MINE, json={"courses": [MANUAL, bad]}, headers=ALICE)
    mine = await client.get(MINE, headers=ALICE)

    assert response.status_code == 400
    assert response.json()["error"]["message"].startswith("2번째 수업: ")
    assert [c["id"] for c in mine.json()["courses"]] == [keep["id"]]


# ---- 검수 반영: 엑셀 미리보기는 잘못된 행만 빼고 보여 준다 ----

CELL = '"1주차~15주차\n과목\n301(혜화관 402-301 강의실)"'


async def test_parse_skips_reversed_time_row(client: AsyncClient) -> None:
    text = f"09:00-09:30\t{CELL}\n15:00-14:30\t\t{CELL}\n"

    body = await parse(client, text)

    assert [(c["day"], c["startTime"]) for c in body["courses"]] == [("MON", "09:00")]
    assert any("시간이 올바르지 않아" in w for w in body["warnings"])


async def test_parse_skips_course_with_too_long_room(client: AsyncClient) -> None:
    long_cell = '"과목B\n' + "A" * 30 + '(혜화관 402-301 강의실)"'
    text = f"09:00-09:30\t{CELL}\t{long_cell}\n"

    body = await parse(client, text)

    assert [c["name"] for c in body["courses"]] == ["과목"]
    assert any("과목B" in w and "호실" in w for w in body["warnings"])


# ---- 검수 반영: 동이 나뉜 건물의 층 ----


@pytest.mark.parametrize(
    ("building", "floor", "place", "precision"),
    [
        ("경영관", 2, "경영관 2층", "FLOOR"),
        ("사회과학관", 3, "사회과학관 3층", "FLOOR"),
        # 통합 이름만으로는 어느 동인지 몰라 건물까지만
        ("사회과학관·경영관", 2, "사회과학관·경영관", "BUILDING"),
    ],
)
def test_locate_room_keeps_wing_name(building: str, floor: int, place: str, precision: str) -> None:
    location = locate_room(building, floor)

    assert location is not None
    assert (location.place_name, location.precision) == (place, precision)
    assert location.building_name == "사회과학관·경영관"


async def test_blank_name_is_rejected(client: AsyncClient) -> None:
    blank = {**MANUAL, "name": "   "}

    one = await client.post(COURSES, json=blank, headers=ALICE)
    many = await client.put(MINE, json={"courses": [blank]}, headers=ALICE)

    assert [one.status_code, many.status_code] == [400, 400]
    assert (await client.get(MINE, headers=ALICE)).json()["courses"] == []


async def test_name_spaces_are_removed(client: AsyncClient) -> None:
    assert (await add(client, {**MANUAL, "name": "  인공지능 "}))["name"] == "인공지능"


async def test_blank_name_saved_before_can_still_be_read(client: AsyncClient) -> None:
    # 이름을 검증하기 전에 저장된 수업이 있어도 시간표는 열려야 한다
    course = await add(client, MANUAL)
    async for session in app.dependency_overrides[get_session]():
        saved = await session.get(TimetableCourse, course["id"])
        saved.name = "   "
        await session.commit()

    response = await client.get(MINE, headers=ALICE)

    assert response.status_code == 200
    assert [c["name"] for c in response.json()["courses"]] == ["   "]

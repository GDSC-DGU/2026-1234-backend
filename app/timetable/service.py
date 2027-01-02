import math
import re
from datetime import datetime
from typing import Any

from fastapi import status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.common.exceptions import AppException, NotFoundException
from app.common.time import DAY_KO, DAYS, KST
from app.common.time import now_kst as now_kst  # router.py, tools.py와 테스트가 여기서 가져다 쓴다
from app.programs.navigation import service as navigation
from app.programs.navigation.schemas import RouteMode, RouteResponse
from app.programs.schemas import ToolContext, ToolError, ToolOk, UserLocation
from app.timetable import repository
from app.timetable.models import TimetableCourse
from app.timetable.parser import parse_pasted_timetable, parse_room
from app.timetable.schemas import (
    MAX_COURSES,
    Course,
    CourseFields,
    CourseInput,
    GetCoursesInput,
    GetNextCourseInput,
    NextCourseResponse,
    NextOrigin,
    OriginSource,
    ParseTimetableResponse,
    SaveTimetableRequest,
    TimetableResponse,
)

# 동국대 호실 번호는 앞자리가 층이다. 예: 5145 → 5층, 301 → 3층, B101 → 지하 1층
ROOM_FLOOR = re.compile(r"^(?P<basement>B?)(?P<floor>[1-9])\d{2,3}$", re.IGNORECASE)


def guess_floor(room_number: str | None) -> int | None:
    match = ROOM_FLOOR.match(room_number or "")
    if match is None:
        return None
    floor = int(match["floor"])
    return -floor if match["basement"] else floor


FIELD_LABELS = {
    "name": "과목명",
    "day": "요일",
    "start_time": "시작 시간",
    "end_time": "끝 시간",
    "building_name": "건물",
    "room_number": "호실",
    "room_description": "강의실 설명",
    "weeks": "주차",
    "room": "강의실",
}


def validation_message(exc: ValidationError) -> str:
    """Pydantic 검증 오류를 사람이 읽을 문장으로 바꾼다."""
    parts = []
    for error in exc.errors(include_url=False):
        field = str(error["loc"][0]) if error["loc"] else ""
        label = FIELD_LABELS.get(field, field)
        if error["type"] == "string_too_long":
            max_length = (error.get("ctx") or {}).get("max_length")
            parts.append(f"{label}은(는) {max_length}자 이하여야 합니다")
        elif label:
            parts.append(f"{label}: {error['msg']}")
        else:
            parts.append(str(error["msg"]).removeprefix("Value error, "))
    return ", ".join(parts)


def _filled(course: CourseInput) -> CourseInput:
    """엑셀 강의실 원문만 있고 건물·호실이 비어 있으면 원문에서 채운다."""
    if course.room and not (course.room_number or course.building_name):
        number, building, description = parse_room(course.room)
        return course.model_copy(
            update={
                "room_number": number,
                "building_name": building,
                "room_description": course.room_description or description,
            }
        )
    return course


def _checked(course: CourseInput, label: str = "") -> CourseInput:
    """원문에서 채운 값까지 포함해 다시 검증한다. 실패하면 400이고, 아무것도 저장하지 않는다.

    model_copy는 검증을 하지 않아서, 원문에서 뽑은 호실·건물·설명이 길이 제한을 넘을 수 있다.
    """
    try:
        return CourseInput.model_validate(_filled(course).model_dump())
    except ValidationError as exc:
        raise AppException(
            status.HTTP_400_BAD_REQUEST,
            "VALIDATION_ERROR",
            f"{label}{validation_message(exc)}",
        ) from exc


def _to_course(course: CourseFields, course_id: int | None = None) -> Course:
    floor = guess_floor(course.room_number)
    return Course(
        **course.model_dump(),
        id=course_id,
        floor=floor,
        location=navigation.locate_room(course.building_name, floor, course.room_number),
    )


def _from_model(model: TimetableCourse) -> Course:
    course = CourseFields.model_validate(model, from_attributes=True)
    return _to_course(course, model.id)


def _too_many() -> AppException:
    return AppException(
        status.HTTP_400_BAD_REQUEST,
        "TOO_MANY_COURSES",
        f"시간표에는 수업을 {MAX_COURSES}개까지 넣을 수 있습니다.",
    )


async def _get_own_course(session: AsyncSession, user: User, course_id: int) -> TimetableCourse:
    course = await repository.get_course(session, user.id, course_id)
    if course is None:
        raise NotFoundException("COURSE_NOT_FOUND", "수업을 찾을 수 없습니다.")
    return course


# ---- 조회 ----


async def get_timetable(session: AsyncSession, user: User) -> TimetableResponse:
    models = await repository.list_courses(session, user.id)
    return TimetableResponse(
        courses=[_from_model(m) for m in models],
        updated_at=max((m.updated_at for m in models), default=None),
    )


# ---- 직접 입력 (수업 하나씩) ----


async def add_course(session: AsyncSession, user: User, body: CourseInput) -> Course:
    if await repository.count_courses(session, user.id) >= MAX_COURSES:
        raise _too_many()
    model = TimetableCourse(user_id=user.id, **_checked(body).model_dump())
    return _from_model(await repository.add_course(session, model))


async def update_course(
    session: AsyncSession, user: User, course_id: int, body: CourseInput
) -> Course:
    model = await _get_own_course(session, user, course_id)
    values = _checked(body).model_dump()  # 검증을 먼저 끝내고 바꾼다
    updated = await repository.update_course(session, model, values)
    return _from_model(updated)


async def delete_course(session: AsyncSession, user: User, course_id: int) -> None:
    model = await _get_own_course(session, user, course_id)
    await repository.delete_course(session, model)


# ---- 엑셀 붙여넣기 (편의 기능) ----


def parse_timetable(text: str) -> ParseTimetableResponse:
    """붙여넣은 엑셀 시간표를 읽어 미리보기로 돌려준다. 저장하지 않는다."""
    result = parse_pasted_timetable(text)
    warnings = list(result.warnings)
    courses = []
    # 수업 단위로 검증해서, 잘못된 수업은 빼고 경고로 알린다 (나머지 수업은 그대로 보여 준다).
    for c in result.courses:
        try:
            course = CourseInput(
                name=c.name[:100],
                day=c.day,  # type: ignore[arg-type]  # 파서가 MON~SUN만 만든다
                start_time=c.start_time,
                end_time=c.end_time,
                weeks=c.weeks,
                room=c.room,
                room_number=c.room_number,
                building_name=c.building_name,
                room_description=c.room_description,
            )
        except ValidationError as exc:
            when = f"{DAY_KO.get(c.day, c.day)} {c.start_time}~{c.end_time}"
            warnings.append(
                f"{when} '{c.name[:30]}' 수업을 건너뛰었습니다: {validation_message(exc)}"
            )
            continue
        courses.append(_to_course(course))
    return ParseTimetableResponse(courses=courses, warnings=warnings)


async def save_timetable(
    session: AsyncSession, user: User, body: SaveTimetableRequest
) -> TimetableResponse:
    """시간표 전체를 한 번에 바꾼다. 엑셀 미리보기를 확인한 뒤 등록할 때 쓴다.

    모든 수업을 먼저 검증한다. 하나라도 틀리면 400이고, 기존 시간표는 그대로 둔다.
    """
    checked = [_checked(course, f"{i}번째 수업: ") for i, course in enumerate(body.courses, 1)]
    models = [TimetableCourse(user_id=user.id, **course.model_dump()) for course in checked]
    await repository.replace_courses(session, user.id, models)
    return await get_timetable(session, user)


async def delete_timetable(session: AsyncSession, user: User) -> None:
    await repository.delete_courses(session, user.id)


# ---- 다음 수업 (AI 없이 현재 시간으로 판단) ----


def _minutes(hhmm: str) -> int:
    hour, minute = hhmm.split(":")
    return int(hour) * 60 + int(minute)


def _place_of(course: Course | None) -> tuple[int, str] | None:
    location = course.location if course else None
    if location and location.place_id is not None and location.place_name:
        return location.place_id, location.place_name
    return None


def _where(course: Course) -> str:
    parts = [p for p in (course.building_name, course.room_number) if p]
    return " ".join(parts) or "강의실 미정"


def _after(minutes: int) -> str:
    hours, rest = divmod(minutes, 60)
    if hours == 0:
        return f"{rest}분 후"
    return f"{hours}시간 {rest}분 후" if rest else f"{hours}시간 후"


def _when(course: Course, days_ahead: int, starts_in: int) -> str:
    if days_ahead == 0:
        return f"오늘 {course.start_time} ({_after(starts_in)})"
    if days_ahead == 1:
        return f"내일({DAY_KO[course.day]}) {course.start_time}"
    return f"{DAY_KO[course.day]}요일 {course.start_time}"


def _find_next(courses: list[Course], now: datetime) -> tuple[Course | None, int, int]:
    """(다음 수업, 며칠 뒤, 남은 분). 오늘 남은 수업부터 일주일 뒤 같은 요일까지 찾는다."""
    now_min = now.hour * 60 + now.minute
    for days_ahead in range(8):
        day = DAYS[(now.weekday() + days_ahead) % 7]
        candidates = [
            c
            for c in courses
            if c.day == day and (days_ahead > 0 or _minutes(c.start_time) > now_min)
        ]
        if candidates:
            course = min(candidates, key=lambda c: _minutes(c.start_time))
            return course, days_ahead, days_ahead * 24 * 60 + _minutes(course.start_time) - now_min
    return None, 0, 0


def _today_classes(courses: list[Course], now: datetime) -> tuple[Course | None, Course | None]:
    """(지금 듣는 수업, 오늘 가장 최근에 끝난 수업)."""
    now_min = now.hour * 60 + now.minute
    today = [c for c in courses if c.day == DAYS[now.weekday()]]
    current = max(
        (c for c in today if _minutes(c.start_time) <= now_min < _minutes(c.end_time)),
        key=lambda c: _minutes(c.start_time),
        default=None,
    )
    previous = max(
        (c for c in today if _minutes(c.end_time) <= now_min),
        key=lambda c: _minutes(c.end_time),
        default=None,
    )
    return current, previous


def _requested_origin(place_id: int) -> NextOrigin:
    place = navigation.get_place(place_id)
    if place is None:
        raise NotFoundException("PLACE_NOT_FOUND", f"존재하지 않는 장소입니다. ({place_id})")
    return NextOrigin(place_id=place.id, place_name=place.name, source="REQUEST")


def _location_origin(location: UserLocation | None) -> NextOrigin | None:
    here = navigation.current_place(location)
    if here is None:
        return None
    return NextOrigin(place_id=here.id, place_name=here.name, source="CURRENT_LOCATION")


def _class_origin(
    current: Course | None, previous: Course | None
) -> tuple[NextOrigin, Course] | None:
    """지금 듣는 수업, 없으면 직전 수업의 강의실. 층을 비교할 수 있게 그 수업도 함께 준다."""
    sources: tuple[tuple[Course | None, OriginSource], ...] = (
        (current, "CURRENT_CLASS"),
        (previous, "PREVIOUS_CLASS"),
    )
    for course, source in sources:
        place = _place_of(course)
        if course is not None and place is not None:
            return NextOrigin(place_id=place[0], place_name=place[1], source=source), course
    return None


def _plan_route(
    origin: NextOrigin | None,
    origin_course: Course | None,
    upcoming: Course,
    mode: RouteMode,
    avoid_stairs: bool,
) -> tuple[RouteResponse | None, str | None]:
    """(경로, 경로를 못 만든 이유). 출발지를 모르면 둘 다 None이다."""
    destination = _place_of(upcoming)
    if destination is None:
        return None, "NO_LOCATION"
    if origin is None:
        return None, None
    if origin.place_id == destination[0]:
        # 같은 장소(보통 같은 건물 마커)라도 층이 다르면 층 사이를 옮겨야 한다.
        # 그 층들의 길안내 데이터가 없어서 같은 마커로 묶인 것이므로 안내할 수 없다고 알린다.
        from_floor = origin_course.floor if origin_course else None
        moves_floor = None not in (from_floor, upcoming.floor) and from_floor != upcoming.floor
        return None, "FLOOR_ROUTE_UNAVAILABLE" if moves_floor else "SAME_PLACE"
    try:
        route = navigation.route_between(
            origin.place_id, destination[0], mode=mode, avoid_stairs=avoid_stairs
        )
    except AppException as exc:
        return None, exc.code
    return route, None


def _route_text(
    origin: NextOrigin | None,
    origin_course: Course | None,
    upcoming: Course,
    route: RouteResponse | None,
    route_error: str | None,
) -> list[str]:
    """안내 문구 중 가는 길 부분."""
    building = upcoming.location.building_name if upcoming.location else ""
    from_here = origin is not None and origin.source == "CURRENT_LOCATION"
    if route is not None and origin is not None:
        minutes = max(1, math.ceil(route.summary.total_seconds / 60))
        start = f"현재 위치({origin.place_name} 인근)" if from_here else origin.place_name
        parts = [f"{start}에서 걸어서 약 {minutes}분"]
        if upcoming.location and upcoming.location.precision == "BUILDING" and upcoming.floor:
            label = navigation.floor_label(upcoming.floor)
            parts.append(f"{label} 안내 데이터가 없어 {building}까지 안내합니다")
        return parts
    if route_error == "FLOOR_ROUTE_UNAVAILABLE" and origin_course is not None:
        return [
            f"같은 건물({building}) {navigation.floor_label(origin_course.floor or 0)} → "
            f"{navigation.floor_label(upcoming.floor or 0)} 이동이에요. "
            "층 사이 길안내 데이터는 아직 없습니다"
        ]
    if route_error == "SAME_PLACE":
        if from_here:
            return [f"이미 {building} 인근입니다"]
        if origin is not None and origin.source == "REQUEST":
            return ["출발지와 수업 장소가 같은 곳입니다"]
        return ["같은 곳에서 이어지는 수업입니다"]
    if route_error == "NO_LOCATION":
        return ["강의실 건물을 몰라 길안내를 할 수 없습니다"]
    if origin is None:
        return ["출발지를 고르면 길을 알려 드립니다"]
    return []


async def next_course(
    session: AsyncSession,
    user: User,
    now: datetime,
    from_place_id: int | None = None,
    mode: RouteMode = "FASTEST",
    avoid_stairs: bool = False,
    location: UserLocation | None = None,
    prefer_location: bool = False,
) -> NextCourseResponse:
    """지금 시간과 시간표로 다음 수업을 찾고, 출발지를 정할 수 있으면 경로도 만든다.

    출발지: 요청한 장소 > 지금 듣는 수업 강의실 > 오늘 직전 수업 강의실 > 현재 위치(GPS)
    (요청한 장소 말고는 다음 수업이 오늘일 때만). 못 정하면 경로 없이 돌려준다.
    현재 위치는 확실할 때만 쓴다. 건물 안이거나 부정확하면 쓰지 않는다.
    prefer_location이면 (사용자가 "현재 위치에서"라고 했으면) 요청한 장소 다음으로 현재 위치를
    먼저 쓴다. 현재 위치를 못 쓰면 수업 강의실로 대신하지 않고 출발지 없이 돌려준다.
    """
    now = now.astimezone(KST)
    courses = (await get_timetable(session, user)).courses
    upcoming, days_ahead, starts_in = _find_next(courses, now)
    if upcoming is None:
        return NextCourseResponse(
            now=now,
            current=None,
            next=None,
            starts_in_minutes=None,
            origin=None,
            route=None,
            route_error=None,
            message="등록된 시간표가 없습니다.",
        )
    current, previous = _today_classes(courses, now)

    origin: NextOrigin | None = None
    origin_course: Course | None = None  # 출발지가 수업 강의실일 때 그 수업 (층 비교용)
    if from_place_id is not None:
        origin = _requested_origin(from_place_id)
    elif prefer_location:
        origin = _location_origin(location)
    elif days_ahead == 0:
        if (from_class := _class_origin(current, previous)) is not None:
            origin, origin_course = from_class
        else:
            origin = _location_origin(location)

    route, route_error = _plan_route(origin, origin_course, upcoming, mode, avoid_stairs)

    parts = [f"지금 수업: {current.name} ({current.end_time}까지)"] if current else []
    parts.append(
        f"다음 수업: {_when(upcoming, days_ahead, starts_in)} {upcoming.name} · {_where(upcoming)}"
    )
    parts += _route_text(origin, origin_course, upcoming, route, route_error)

    return NextCourseResponse(
        now=now,
        current=current,
        next=upcoming,
        starts_in_minutes=starts_in,
        origin=origin,
        route=route,
        route_error=route_error,
        message=" · ".join(parts),
    )


# ---- 채팅 tool (LLM이 부른다. 입구는 tools.py) ----

# 수업 사이 길을 물으면 LLM이 building+room("신공학관 5145")을 붙여 넣지 않고 placeName을 쓰게 한다
ROUTE_BETWEEN_COURSES_NOTE = (
    "수업 사이 길을 물으면 두 수업의 placeName을 그대로 navigation_find_route의 "
    "from_place, to_place로 넣는다. placeName이 null이면 building을 넣는다."
)

NO_TIMETABLE_NOTE = (
    "등록된 시간표가 없다. 시간표 화면에서 직접 입력하거나 nDRIMS 엑셀을 붙여넣어 "
    "등록할 수 있다고 짧게 안내한다."
)


def _owner(ctx: ToolContext) -> tuple[AsyncSession, User]:
    if ctx.user is None or ctx.session is None:
        raise ToolError("LOGIN_REQUIRED", "로그인한 사용자의 채팅에서만 시간표를 볼 수 있습니다.")
    return ctx.session, ctx.user


def _course_llm(course: Course) -> dict[str, Any]:
    return {
        "name": course.name,
        "day": f"{DAY_KO[course.day]}요일",
        "startTime": course.start_time,
        "endTime": course.end_time,
        "building": course.building_name,
        "room": course.room_number,
        "floor": navigation.floor_label(course.floor) if course.floor is not None else None,
        # 길안내 장소 이름. navigation_find_route의 도착지로 그대로 쓸 수 있다.
        "placeName": course.location.place_name if course.location else None,
    }


def _sort_key(course: Course) -> tuple[int, int]:
    return DAYS.index(course.day), _minutes(course.start_time)


async def courses_tool(ctx: ToolContext, args: GetCoursesInput) -> ToolOk:
    """내 시간표 수업 목록. 날짜를 주면 그 요일 수업만."""
    session, user = _owner(ctx)
    courses = (await get_timetable(session, user)).courses
    if not courses:
        return ToolOk(llm={"courses": [], "note": NO_TIMETABLE_NOTE})

    day = DAYS[args.date.weekday()] if args.date else None
    picked = sorted((c for c in courses if day is None or c.day == day), key=_sort_key)
    llm: dict[str, Any] = {
        "date": args.date.isoformat() if args.date else None,
        "day": f"{DAY_KO[day]}요일" if day else "전체",
        "courses": [_course_llm(c) for c in picked],
        "note": ROUTE_BETWEEN_COURSES_NOTE if picked else "이 요일에는 수업이 없다.",
    }
    return ToolOk(llm=llm)


async def next_course_tool(ctx: ToolContext, args: GetNextCourseInput, now: datetime) -> ToolOk:
    """지금 수업·다음 수업과, 지금·직전 수업 강의실(없으면 현재 위치)에서 출발하는 경로."""
    session, user = _owner(ctx)
    result = await next_course(
        session,
        user,
        now,
        avoid_stairs=args.avoid_stairs,
        location=ctx.location,
        prefer_location=args.from_current_location,
    )
    if result.next is None:
        return ToolOk(llm={"next": None, "note": NO_TIMETABLE_NOTE})

    route = result.route
    notes = []
    if route is not None:
        notes.append("지도와 경로선은 화면 카드로 함께 보여 준다. 답변에는 걸리는 시간만 쓴다.")
    elif result.origin is None and result.route_error is None:
        if args.from_current_location:
            # 사용자가 원한 출발지(현재 위치)를 못 썼다는 걸 먼저 알리게 한다
            notes.append(
                "사용자는 현재 위치에서 출발하길 원했지만 현재 위치를 출발지로 쓸 수 없다 "
                f"({navigation.describe_location(ctx.location)}). 이 사실을 먼저 짧게 알린다."
            )
        notes.append(
            "출발지를 몰라 경로가 없다. 길을 물었다면 지금 어디인지 묻고, "
            "답을 받으면 next.placeName을 도착지로 navigation_find_route를 부른다."
        )
    llm: dict[str, Any] = {
        "now": result.now.isoformat(timespec="minutes"),
        "current": _course_llm(result.current) if result.current else None,
        "next": _course_llm(result.next),
        "startsInMinutes": result.starts_in_minutes,
        "origin": (
            {"placeName": result.origin.place_name, "source": result.origin.source}
            if result.origin
            else None
        ),
        "route": (
            {
                "totalSeconds": route.summary.total_seconds,
                "steps": [{"text": step.text, "seconds": step.seconds} for step in route.steps],
            }
            if route
            else None
        ),
        "routeError": result.route_error,
        "summary": result.message,
    }
    if notes:
        llm["note"] = " ".join(notes)
    # 화면 카드는 GET /api/v1/timetables/me/next 응답과 같은 형식이다.
    return ToolOk(llm=llm, ui=result.model_dump(mode="json", by_alias=True))


async def delete_user_data(session: AsyncSession, user_id: int) -> None:
    """회원 탈퇴: 시간표를 지운다 (커밋은 부른 쪽이 한다)."""
    await repository.delete_courses_for_user(session, user_id)

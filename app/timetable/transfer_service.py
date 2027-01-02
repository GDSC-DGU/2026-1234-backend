"""연강 이동 체크: 쉬는 시간이 짧은 두 수업 사이를 제시간에 갈 수 있는지 본다."""

import datetime as dt
import math
from functools import lru_cache

from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.common.exceptions import AppException
from app.programs.navigation import service as navigation
from app.programs.schemas import ToolContext, ToolError, ToolOk
from app.timetable import service
from app.timetable.schemas import (
    CheckTransfersInput,
    Course,
    Transfer,
    TransfersResponse,
    TransferStatus,
)

MAX_BREAK_MINUTES = 30  # 쉬는 시간이 이보다 길면 연강으로 보지 않는다
SPARE_MINUTES = 5  # 걷고 나서 이만큼 남지 않으면 빠듯하다고 본다
NO_TIMETABLE = "등록된 시간표가 없습니다."

STATUS_TEXT: dict[TransferStatus, str] = {
    "OK": "여유 있어요",
    "TIGHT": "빠듯해요",
    "LATE": "늦을 수 있어요",
}
ERROR_TEXT = {
    "NO_LOCATION": "강의실 건물을 몰라 이동 시간을 계산할 수 없어요",
    "FLOOR_ROUTE_UNAVAILABLE": (
        "같은 건물의 다른 층인데 층 사이 데이터가 없어 이동 시간을 계산할 수 없어요"
    ),
}


def _minutes(hhmm: str) -> int:
    hour, minute = hhmm.split(":")
    return int(hour) * 60 + int(minute)


def _walk_minutes(seconds: int) -> int:
    return math.ceil(seconds / 60)


def _pairs(courses: list[Course]) -> list[tuple[Course, Course, int]]:
    """같은 요일에 이어지는 (앞 수업, 뒤 수업, 쉬는 시간). 시간이 겹치는 수업끼리는 잇지 않는다."""
    ordered = sorted(courses, key=lambda c: (service.DAYS.index(c.day), _minutes(c.start_time)))
    pairs = []
    for index, course in enumerate(ordered):
        end = _minutes(course.end_time)
        following = next(
            (
                c
                for c in ordered[index + 1 :]
                if c.day == course.day and _minutes(c.start_time) >= end
            ),
            None,
        )
        if following is None:
            continue
        break_minutes = _minutes(following.start_time) - end
        if break_minutes <= MAX_BREAK_MINUTES:
            pairs.append((course, following, break_minutes))
    return pairs


@lru_cache(maxsize=4096)
def _route_seconds(
    from_place_id: int, to_place_id: int, avoid_stairs: bool
) -> tuple[int | None, str | None]:
    """(걷는 시간, 못 구한 이유). 길안내 데이터는 서버가 켜져 있는 동안 바뀌지 않아 기억해 둔다."""
    try:
        route = navigation.route_between(from_place_id, to_place_id, avoid_stairs=avoid_stairs)
    except AppException as exc:
        return None, exc.code
    return route.summary.total_seconds, None


def _walk(before: Course, after: Course, avoid_stairs: bool) -> tuple[int | None, str | None]:
    start = before.location.place_id if before.location else None
    goal = after.location.place_id if after.location else None
    if start is None or goal is None:
        return None, "NO_LOCATION"
    if start == goal:
        # 층 데이터가 없는 강의실은 층이 달라도 같은 건물 장소로 묶인다 (다음 수업 API와 같은 규칙)
        moves_floor = None not in (before.floor, after.floor) and before.floor != after.floor
        return (None, "FLOOR_ROUTE_UNAVAILABLE") if moves_floor else (0, None)
    return _route_seconds(start, goal, avoid_stairs)


def _status(walk_seconds: int | None, break_minutes: int) -> TransferStatus:
    if walk_seconds is None:
        return "UNKNOWN"
    spare = break_minutes * 60 - walk_seconds
    if spare < 0:
        return "LATE"
    if walk_seconds > 0 and spare < SPARE_MINUTES * 60:
        return "TIGHT"
    return "OK"


def _message(transfer_status: TransferStatus, walk: int | None, error: str | None) -> str:
    if walk is None:
        return ERROR_TEXT.get(error or "", "갈 수 있는 길을 찾지 못해 이동 시간을 계산할 수 없어요")
    if walk == 0:
        return "같은 곳에서 이어지는 수업이에요"
    return f"걸어서 약 {_walk_minutes(walk)}분, {STATUS_TEXT[transfer_status]}"


def _to_transfer(before: Course, after: Course, break_minutes: int, avoid_stairs: bool) -> Transfer:
    walk, error = _walk(before, after, avoid_stairs)
    transfer_status = _status(walk, break_minutes)
    approximate = walk is not None and any(
        c.location is not None and c.location.precision == "BUILDING" for c in (before, after)
    )
    message = f"쉬는 시간 {break_minutes}분 · {_message(transfer_status, walk, error)}"
    if approximate and walk:
        message += " (층 데이터가 없는 강의실은 건물까지만 계산해서 더 걸릴 수 있어요)"
    return Transfer(
        day=before.day,
        from_course=before,
        to_course=after,
        break_minutes=break_minutes,
        walk_seconds=walk,
        status=transfer_status,
        route_error=error,
        approximate=approximate,
        message=message,
    )


def _summary(transfers: list[Transfer]) -> str:
    if not transfers:
        return f"쉬는 시간이 {MAX_BREAK_MINUTES}분 이하인 연강이 없어요."
    late = sum(t.status == "LATE" for t in transfers)
    tight = sum(t.status == "TIGHT" for t in transfers)
    unknown = sum(t.status == "UNKNOWN" for t in transfers)
    parts = []
    if late and tight:
        parts.append(
            f"연강 {len(transfers)}개 중 {late}개는 늦을 수 있고, {tight}개는 이동 시간이 빠듯해요."
        )
    elif late:
        parts.append(f"연강 {len(transfers)}개 중 {late}개는 늦을 수 있어요.")
    elif tight:
        parts.append(f"연강 {len(transfers)}개 중 {tight}개는 이동 시간이 빠듯해요.")
    elif unknown < len(transfers):
        parts.append(f"연강 {len(transfers) - unknown}개는 이동 시간이 넉넉해요.")
    if unknown:
        parts.append(f"{unknown}개는 이동 시간을 계산할 수 없어요.")
    return " ".join(parts)


async def check_transfers(
    session: AsyncSession, user: User, *, avoid_stairs: bool = False, day: str | None = None
) -> TransfersResponse:
    """내 시간표의 연강을 요일·시간 순으로 확인한다. day를 주면 그 요일만 본다."""
    courses = (await service.get_timetable(session, user)).courses
    if not courses:
        return TransfersResponse(transfers=[], message=NO_TIMETABLE)
    picked = [c for c in courses if day is None or c.day == day]
    transfers = [
        _to_transfer(before, after, break_minutes, avoid_stairs)
        for before, after, break_minutes in _pairs(picked)
    ]
    return TransfersResponse(transfers=transfers, message=_summary(transfers))


# ---- 채팅 tool (LLM이 부른다. 입구는 tools.py) ----

TRANSFERS_NOTE = (
    "walkMinutes는 어림값이다. approximate가 true면 건물까지만 계산해서 실제로는 더 걸릴 수 있다고 "
    "알린다. 길을 물으면 두 placeName을 navigation_find_route의 from_place, to_place로 넣는다."
)


async def transfers_tool(ctx: ToolContext, args: CheckTransfersInput) -> ToolOk:
    """연강 이동 체크. 프론트에 맞는 카드가 없어서 ui 없이 답변용 데이터만 준다."""
    if ctx.user is None or ctx.session is None:
        raise ToolError("LOGIN_REQUIRED", "로그인한 사용자의 채팅에서만 시간표를 볼 수 있습니다.")
    day = _day_of(args.date)
    result = await check_transfers(ctx.session, ctx.user, avoid_stairs=args.avoid_stairs, day=day)
    if not result.transfers:
        empty = result.message == NO_TIMETABLE
        note = service.NO_TIMETABLE_NOTE if empty else result.message
        return ToolOk(llm={"transfers": [], "note": note})
    return ToolOk(
        llm={
            "transfers": [
                {
                    "day": f"{service.DAY_KO[t.day]}요일",
                    "from": {
                        "name": t.from_course.name,
                        "endTime": t.from_course.end_time,
                        "placeName": _place_name(t.from_course),
                    },
                    "to": {
                        "name": t.to_course.name,
                        "startTime": t.to_course.start_time,
                        "placeName": _place_name(t.to_course),
                    },
                    "breakMinutes": t.break_minutes,
                    "walkMinutes": (
                        _walk_minutes(t.walk_seconds) if t.walk_seconds is not None else None
                    ),
                    "status": t.status,
                    "approximate": t.approximate,
                    "message": t.message,
                }
                for t in result.transfers
            ],
            "summary": result.message,
            "note": TRANSFERS_NOTE,
        }
    )


def _day_of(date: dt.date | None) -> str | None:
    return service.DAYS[date.weekday()] if date else None


def _place_name(course: Course) -> str | None:
    return course.location.place_name if course.location else None

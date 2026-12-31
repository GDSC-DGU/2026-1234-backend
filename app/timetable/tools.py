from app.programs.registry import tool
from app.programs.schemas import ToolContext, ToolOk
from app.timetable import service, transfer_service
from app.timetable.schemas import CheckTransfersInput, GetCoursesInput, GetNextCourseInput


@tool(
    name="timetable_get_courses",
    description=(
        "사용자가 등록한 내 시간표에서 수업 목록(과목, 요일, 시간, 강의실)을 가져온다. "
        "날짜를 주면 그 요일 수업만 준다. 결과의 placeName은 navigation_find_route에 "
        "그대로 넣을 수 있는 장소 이름이다."
    ),
    requires_user=True,
)
async def get_courses(args: GetCoursesInput, ctx: ToolContext) -> ToolOk:
    return await service.courses_tool(ctx, args)


@tool(
    name="timetable_get_next_course",
    description=(
        "지금 시각(한국 시간) 기준으로 사용자의 지금 수업, 다음 수업, 남은 시간, "
        "강의실을 알려 준다. 지금·직전 수업 강의실(없으면 현재 위치)에서 다음 강의실까지 "
        "걸어가는 길도 함께 만든다. 사용자가 '현재 위치에서', '여기서'라고 하면 "
        "from_current_location을 true로 한다. "
        "사용자가 다른 출발지를 말하면 결과의 next.placeName을 도착지로 "
        "navigation_find_route를 부른다."
    ),
    requires_user=True,
)
async def get_next_course(args: GetNextCourseInput, ctx: ToolContext) -> ToolOk:
    # service.now_kst를 모듈 이름으로 불러야 테스트에서 시각을 바꿔 넣을 수 있다
    return await service.next_course_tool(ctx, args, now=service.now_kst())


@tool(
    name="timetable_check_transfers",
    description=(
        "사용자 시간표에서 연강(쉬는 시간 30분 이하)마다 다음 강의실까지 제시간에 걸어갈 수 있는지 "
        "확인한다. '연강 괜찮아?', '쉬는 시간에 이동할 수 있어?', '빠듯한 수업 있어?'처럼 "
        "물을 때 쓴다."
    ),
    requires_user=True,
)
async def check_transfers(args: CheckTransfersInput, ctx: ToolContext) -> ToolOk:
    return await transfer_service.transfers_tool(ctx, args)

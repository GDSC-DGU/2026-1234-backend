from app.programs.navigation import tool_service
from app.programs.navigation.repository import get_engine
from app.programs.navigation.schemas import (
    FindRouteInput,
    GetBuildingInput,
    GetCurrentLocationInput,
    SearchPlaceInput,
)
from app.programs.registry import tool
from app.programs.schemas import ToolContext, ToolNeedClarification, ToolOk


@tool(
    name="navigation_find_route",
    description=(
        "동국대 서울캠퍼스 안에서 출발 장소부터 도착 장소까지 걸어가는 길을 찾는다. "
        "건물 안 층 이동(계단·엘리베이터)을 포함한다. 장소는 이름이나 줄임말로 넣는다. "
        "사용자가 출발지를 말하지 않았으면 먼저 묻지 말고 from_place를 비워서 부른다. "
        "그러면 현재 위치에서 출발하고, 현재 위치를 확실히 모르면 되물을 후보를 돌려준다. "
        "결과의 originSource가 current_location이면 답변에 originNote를 함께 밝힌다. "
        "지도와 경로선은 화면 카드로 나가므로 답변에는 걸리는 시간과 주요 단계만 쓴다."
    ),
)
async def find_route(args: FindRouteInput, ctx: ToolContext) -> ToolOk | ToolNeedClarification:
    return tool_service.find_route_tool(get_engine(), args, ctx.location)


@tool(
    name="navigation_get_current_location",
    description=(
        "사용자가 지금 캠퍼스 어디쯤 있는지 알려 준다. '나 지금 어디야?', '현재 위치 확인해줘'처럼 "
        "위치만 물을 때 쓴다. 길을 물으면 이 tool 대신 navigation_find_route를 바로 부른다."
    ),
    requires_location=True,
)
async def get_current_location(args: GetCurrentLocationInput, ctx: ToolContext) -> ToolOk:
    return tool_service.get_current_location_tool(get_engine(), ctx.location)


@tool(
    name="navigation_search_place",
    description=(
        "동국대 서울캠퍼스에서 길안내할 수 있는 장소(건물, 건물의 층, 강의실 호실, 입구, 광장)를 "
        "이름이나 호실 번호로 찾는다. 어떤 장소가 있는지 확인하거나 이름이 애매할 때 쓴다."
    ),
)
async def search_place(args: SearchPlaceInput) -> ToolOk:
    return tool_service.search_place_tool(get_engine(), args)


@tool(
    name="navigation_get_building",
    description=(
        "동국대 서울캠퍼스 건물 정보(전화번호, 운영 시간, 편의시설, 길안내가 되는 층)를 가져온다."
    ),
)
async def get_building(args: GetBuildingInput) -> ToolOk | ToolNeedClarification:
    return tool_service.get_building_tool(get_engine(), args)

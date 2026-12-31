from fastapi import APIRouter, status

from app.common.exceptions import AppException
from app.programs.cafeteria import service
from app.programs.cafeteria.schemas import TodayMenuResponse
from app.programs.schemas import ToolError

router = APIRouter(prefix="/api/v1/cafeterias", tags=["cafeterias"])


@router.get(
    "/today",
    response_model=TodayMenuResponse,
    status_code=status.HTTP_200_OK,
    summary="오늘의 학식 (로그인 불필요, AI·하루 한도와 무관)",
)
async def read_today_menu() -> TodayMenuResponse:
    try:
        # service.today_kst를 모듈 이름으로 불러야 테스트에서 날짜를 바꿔 넣을 수 있다
        return await service.get_today_menu(service.today_kst())
    except ToolError as exc:
        raise AppException(status.HTTP_503_SERVICE_UNAVAILABLE, exc.code, exc.message) from exc

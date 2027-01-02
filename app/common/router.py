from fastapi import APIRouter, status

from app.common.schemas import HealthResponse

router = APIRouter(prefix="/api/v1", tags=["health"])


@router.get(
    "/health",
    response_model=HealthResponse,
    status_code=status.HTTP_200_OK,
    summary="서버가 켜져 있는지 확인 (로그인 불필요)",
)
async def read_health() -> HealthResponse:
    # DB는 일부러 조회하지 않는다. DB 장애를 서버 장애로 보고 서버까지 다시 켜는 일을 막는다.
    return HealthResponse(status="ok")

from typing import Annotated

from fastapi import APIRouter, Query, status

from app.programs.guide import service
from app.programs.guide.schemas import TOPIC_DESCRIPTION, GuideResponse, GuideTopic

router = APIRouter(prefix="/api/v1/guides", tags=["guide"])


@router.get(
    "/usage",
    response_model=GuideResponse,
    status_code=status.HTTP_200_OK,
    summary="아코봇 사용법 (로그인 불필요, AI·하루 한도와 무관)",
)
async def read_usage_guide(
    topic: Annotated[GuideTopic, Query(description=TOPIC_DESCRIPTION)] = "ALL",
) -> GuideResponse:
    return service.build_guide(topic)

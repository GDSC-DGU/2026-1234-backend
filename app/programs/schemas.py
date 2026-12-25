from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.common.schemas import CamelModel

if TYPE_CHECKING:
    # 타입 검사 때만 import한다. 실제로 import하면 공용 스키마만 써도 auth 모델과
    # DB 엔진(app.core.database)까지 따라 올라와 DATABASE_URL이 필요해진다.
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.auth.models import User

# ---- tool 함수가 받는 문맥 ----


class UserLocation(CamelModel):
    """브라우저 GPS 위치 (WGS84). 요청을 처리하는 동안만 쓰고 DB에 저장하지 않는다."""

    model_config = ConfigDict(frozen=True)

    lat: float = Field(ge=-90, le=90, description="위도")
    lng: float = Field(ge=-180, le=180, description="경도")
    accuracy_meters: float | None = Field(None, ge=0, description="오차 반경(m)")
    captured_at: datetime | None = Field(
        None, description="위치를 잰 시각. 시간대가 없으면 UTC로 본다. 120초가 지나면 쓰지 않는다"
    )
    floor: int | None = Field(None, description="층을 알 때만. 0=실외, -1=지하 1층")


@dataclass(frozen=True)
class ToolContext:
    """tool을 부른 사람, DB 세션, 현재 위치. 사용자마다 다른 데이터를 볼 때 쓴다.

    tool 함수가 두 번째 인자로 `ctx: ToolContext`를 받으면 넘겨준다.
    채팅에서 부르면 user와 session이 들어 있고, location은 화면이 보냈을 때만 있다.
    AI 서비스가 /api/v1/skills로 부르면 모두 None이다.
    """

    user: "User | None" = None
    session: "AsyncSession | None" = None
    location: UserLocation | None = None


# ---- tool 함수가 반환하는 결과 ----


class Candidate(CamelModel):
    value: str
    label: str
    description: str | None = None


class ToolOk(BaseModel):
    """tool 성공 결과. llm은 AI에게 주고, ui는 백엔드가 보관한다."""

    llm: dict[str, Any]
    ui: dict[str, Any] | None = None


class ToolNeedClarification(BaseModel):
    """입력이 애매할 때. 후보만 주고, 되묻는 문장은 AI가 쓴다."""

    field: str
    message: str
    candidates: list[Candidate]


ToolResult = ToolOk | ToolNeedClarification


class ToolError(Exception):
    """tool 안에서 예상된 실패를 알릴 때 던진다. 예: 메뉴 없음."""

    def __init__(
        self, code: str, message: str, details: list[dict[str, Any]] | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


# ---- API 요청/응답 (JSON은 camelCase) ----


class ToolInfo(CamelModel):
    name: str
    description: str
    input_schema: dict[str, Any]


class InvokeRequest(CamelModel):
    arguments: dict[str, Any] = Field(default_factory=dict)


class ErrorInfo(CamelModel):
    code: str
    message: str
    details: list[dict[str, Any]] | None = None


class InvokeOkResponse(CamelModel):
    status: Literal["ok"] = "ok"
    llm: dict[str, Any]
    result_id: str | None


class InvokeNeedClarificationResponse(CamelModel):
    status: Literal["need_clarification"] = "need_clarification"
    field: str
    message: str
    candidates: list[Candidate]


class InvokeErrorResponse(CamelModel):
    status: Literal["error"] = "error"
    error: ErrorInfo


InvokeResponse = Annotated[
    InvokeOkResponse | InvokeNeedClarificationResponse | InvokeErrorResponse,
    Field(discriminator="status"),
]

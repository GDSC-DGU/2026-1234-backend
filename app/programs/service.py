import asyncio
import logging
from typing import Any

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.exceptions import NotFoundException
from app.programs import result_store
from app.programs.registry import ToolRegistry
from app.programs.result_store import ResultStore, StoredResult
from app.programs.schemas import (
    ErrorInfo,
    InvokeErrorResponse,
    InvokeNeedClarificationResponse,
    InvokeOkResponse,
    InvokeResponse,
    ToolContext,
    ToolError,
    ToolInfo,
    ToolNeedClarification,
    ToolOk,
)

logger = logging.getLogger(__name__)


def list_tools(registry: ToolRegistry) -> list[ToolInfo]:
    return [
        ToolInfo(name=t.name, description=t.description, input_schema=t.input_schema())
        for t in registry.all()
    ]


def _error(
    code: str, message: str, details: list[dict[str, Any]] | None = None
) -> InvokeErrorResponse:
    return InvokeErrorResponse(error=ErrorInfo(code=code, message=message, details=details))


async def invoke_tool(
    registry: ToolRegistry,
    store: ResultStore,
    name: str,
    arguments: dict[str, Any],
    default_timeout: float,
    context: ToolContext | None = None,
) -> InvokeResponse:
    """tool을 실행한다. context는 ToolContext를 받는 tool에만 넘긴다 (없으면 빈 문맥)."""
    registered = registry.get(name)
    if registered is None:
        raise NotFoundException("TOOL_NOT_FOUND", f"'{name}' tool이 없습니다.")

    try:
        args = registered.input_model.model_validate(arguments)
    except ValidationError as exc:
        details = exc.errors(include_url=False, include_context=False)
        return _error("INVALID_ARGUMENTS", "입력값이 올바르지 않습니다.", list(details))

    timeout = registered.timeout if registered.timeout is not None else default_timeout
    try:
        call = (
            registered.func(args, context or ToolContext())
            if registered.wants_context
            else registered.func(args)
        )
        result = await asyncio.wait_for(call, timeout=timeout)
    except TimeoutError:
        return _error("TOOL_TIMEOUT", f"{timeout}초 안에 끝나지 않았습니다.")
    except ToolError as exc:
        return _error(exc.code, exc.message, exc.details)
    except Exception:
        logger.exception("tool 실행 실패: %s", name)
        return _error("TOOL_FAILED", "tool 실행 중 오류가 났습니다.")

    if isinstance(result, ToolNeedClarification):
        return InvokeNeedClarificationResponse(
            field=result.field, message=result.message, candidates=result.candidates
        )
    if not isinstance(result, ToolOk):
        logger.error("tool이 ToolOk/ToolNeedClarification이 아닌 값을 반환했습니다: %s", name)
        return _error("TOOL_FAILED", "tool 실행 중 오류가 났습니다.")

    # 채팅에서 부른 tool이면 결과에 사용자를 기록해, 그 사용자의 채팅에만 카드로 붙게 한다.
    owner_id = context.user.id if context is not None and context.user is not None else None
    result_id = (
        await store.put(name, result.ui, owner_id=owner_id) if result.ui is not None else None
    )
    return InvokeOkResponse(llm=result.llm, result_id=result_id)


async def get_ui_result(
    store: ResultStore, result_id: str, owner_id: int | None = None
) -> StoredResult | None:
    """채팅 창구가 result_id로 ui를 꺼낼 때 쓴다. 다른 사용자의 결과는 없는 것으로 본다."""
    return await store.get(result_id, owner_id)


async def delete_user_results(session: AsyncSession, user_id: int) -> None:
    """회원 탈퇴: 사용자가 만든 tool 결과를 지운다 (커밋은 부른 쪽이 한다)."""
    await result_store.delete_results_for_user(session, user_id)

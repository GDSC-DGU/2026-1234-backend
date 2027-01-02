from typing import Annotated

from fastapi import APIRouter, Query, status

from app.auth import service
from app.auth.dependencies import AdminUser, CurrentUser, SessionDep, SettingsDep
from app.auth.schemas import UpdateUserSettingsRequest, UserResponse, UserSettingsResponse
from app.common.schemas import ItemsResponse

router = APIRouter(prefix="/api/v1")


@router.get(
    "/users/me",
    response_model=UserResponse,
    status_code=status.HTTP_200_OK,
    tags=["users"],
    summary="내 정보 (처음 호출하면 회원가입)",
)
async def read_me(user: CurrentUser, settings: SettingsDep) -> UserResponse:
    return service.to_response(user, settings)


@router.delete(
    "/users/me",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["users"],
    summary="회원 탈퇴 (내 대화·시간표 등 모든 데이터 삭제)",
    description=(
        "탈퇴 시각과 오늘 보낸 메시지 수만 하루 동안 남긴다 (이메일·이름은 남기지 않는다). "
        "탈퇴 전에 받은 토큰은 401이고, Google로 다시 로그인하면 새로 가입된다."
    ),
)
async def delete_me(user: CurrentUser, session: SessionDep) -> None:
    await service.delete_account(session, user)


@router.get(
    "/users/me/settings",
    response_model=UserSettingsResponse,
    status_code=status.HTTP_200_OK,
    tags=["users"],
    summary="내 화면 설정 (캐릭터, 홈 화면 구성)",
)
async def read_my_settings(user: CurrentUser, session: SessionDep) -> UserSettingsResponse:
    return await service.get_user_settings(session, user)


@router.patch(
    "/users/me/settings",
    response_model=UserSettingsResponse,
    status_code=status.HTTP_200_OK,
    tags=["users"],
    summary="내 화면 설정 바꾸기 (보낸 필드만 바뀐다)",
)
async def update_my_settings(
    body: UpdateUserSettingsRequest, user: CurrentUser, session: SessionDep
) -> UserSettingsResponse:
    return await service.update_user_settings(session, user, body)


@router.get(
    "/admin/users",
    response_model=ItemsResponse[UserResponse],
    status_code=status.HTTP_200_OK,
    tags=["admin"],
    summary="전체 사용자 목록 (관리자 전용)",
)
async def list_users(
    _: AdminUser,
    session: SessionDep,
    settings: SettingsDep,
    limit: Annotated[int | None, Query(ge=1, le=100, description="최대 인원. 없으면 전체")] = None,
    # 최댓값은 PostgreSQL INTEGER 범위다
    offset: Annotated[int, Query(ge=0, le=2**31 - 1, description="건너뛸 인원")] = 0,
) -> ItemsResponse[UserResponse]:
    users = await service.list_users(session, limit=limit, offset=offset)
    return ItemsResponse(items=[service.to_response(user, settings) for user in users])

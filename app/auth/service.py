from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import repository
from app.auth.firebase import FirebaseIdentity
from app.auth.models import User, UserSettings
from app.auth.schemas import UpdateUserSettingsRequest, UserResponse, UserSettingsResponse
from app.common.exceptions import EmailNotAllowedException
from app.core.config import Settings


def check_email_allowed(email: str, settings: Settings) -> None:
    """허용 도메인이 설정되어 있으면 그 도메인의 이메일만 받는다. 비어 있으면 모두 허용."""
    if not settings.allowed_email_domains:
        return
    domain = email.rsplit("@", 1)[-1]
    if domain not in settings.allowed_email_domains:
        raise EmailNotAllowedException(email)


def is_admin(user: User, settings: Settings) -> bool:
    return user.email.lower() in settings.admin_emails


async def get_or_create_user(
    session: AsyncSession, identity: FirebaseIdentity, settings: Settings
) -> User:
    """로그인한 사용자를 돌려준다. 처음 로그인하면 저장한다 (= 회원가입)."""
    check_email_allowed(identity.email, settings)

    user = await repository.get_by_firebase_uid(session, identity.uid)
    if user is None:
        new_user = User(
            firebase_uid=identity.uid,
            email=identity.email,
            name=identity.name,
            picture_url=identity.picture_url,
        )
        try:
            return await repository.add(session, new_user)
        except IntegrityError:
            # 같은 사용자의 첫 요청 두 개가 동시에 들어온 경우: 먼저 저장된 쪽을 쓴다.
            await session.rollback()
            user = await repository.get_by_firebase_uid(session, identity.uid)
            if user is None:
                raise
            return user

    # Google 계정의 이름·사진이 바뀌었을 때만 갱신한다.
    if (user.email, user.name, user.picture_url) != (
        identity.email,
        identity.name,
        identity.picture_url,
    ):
        user.email = identity.email
        user.name = identity.name
        user.picture_url = identity.picture_url
        user = await repository.save(session, user)
    return user


async def list_users(session: AsyncSession) -> list[User]:
    return list(await repository.list_all(session))


def to_response(user: User, settings: Settings) -> UserResponse:
    return UserResponse(
        id=user.id,
        email=user.email,
        name=user.name,
        picture_url=user.picture_url,
        is_admin=is_admin(user, settings),
        created_at=user.created_at,
    )


async def get_user_settings(session: AsyncSession, user: User) -> UserSettingsResponse:
    saved = await repository.get_settings(session, user.id)
    if saved is None:
        return UserSettingsResponse()
    return UserSettingsResponse(character=saved.character, home_widgets=saved.home_widgets)


async def update_user_settings(
    session: AsyncSession, user: User, request: UpdateUserSettingsRequest
) -> UserSettingsResponse:
    """보낸 필드만 바꾼다."""
    user_id = user.id
    changes = request.model_dump(exclude_unset=True)
    try:
        saved = await _save_settings(session, user_id, changes)
    except IntegrityError:
        # 같은 사용자의 첫 저장 두 개가 동시에 들어온 경우: 먼저 저장된 행에 이어서 바꾼다.
        await session.rollback()
        saved = await _save_settings(session, user_id, changes)
    return UserSettingsResponse(character=saved.character, home_widgets=saved.home_widgets)


async def _save_settings(
    session: AsyncSession, user_id: int, changes: dict[str, Any]
) -> UserSettings:
    saved = await repository.get_settings(session, user_id) or UserSettings(user_id=user_id)
    for field, value in changes.items():
        setattr(saved, field, value)
    return await repository.save_settings(session, saved)


async def delete_account(session: AsyncSession, user: User) -> None:
    """회원 탈퇴: 사용자와 그 사용자의 모든 데이터를 한 번에 지운다.

    지우는 것: 대화·메시지, 하루 사용량, 시간표, 채팅에서 만든 tool 결과(카드 데이터), 화면 설정,
    저장한 경로(공유 링크 포함), 사용자 정보.
    한 트랜잭션이라 중간에 실패하면 아무것도 지워지지 않는다.
    Firebase(Google) 계정은 지우지 않는다. 같은 계정으로 다시 로그인하면 새 사용자로 가입된다.
    """
    # 함수 안에서 import한다: chat이 auth.dependencies를 import해서, 모듈 맨 위에 두면
    # auth.dependencies → auth.service → chat → auth.dependencies 순환 import가 된다.
    from app.chat import service as chat_service
    from app.programs import service as programs_service
    from app.programs.navigation import service as navigation_service
    from app.timetable import service as timetable_service

    user_id = user.id
    await chat_service.delete_user_data(session, user_id)
    await timetable_service.delete_user_data(session, user_id)
    await programs_service.delete_user_results(session, user_id)
    await navigation_service.delete_user_data(session, user_id)
    await repository.delete_settings(session, user_id)
    await repository.delete(session, user)
    await session.commit()

"""저장한 경로의 DB 접근. (repository.py는 길안내 JSON 데이터를 읽는다)"""

from collections.abc import Sequence

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.programs.navigation.models import SavedRoute


async def list_for_user(session: AsyncSession, user_id: int) -> Sequence[SavedRoute]:
    """최근에 저장한 것부터."""
    result = await session.execute(
        select(SavedRoute).where(SavedRoute.user_id == user_id).order_by(SavedRoute.id.desc())
    )
    return result.scalars().all()


async def count_for_user(session: AsyncSession, user_id: int) -> int:
    result = await session.execute(
        select(func.count()).select_from(SavedRoute).where(SavedRoute.user_id == user_id)
    )
    return result.scalar_one()


async def get(session: AsyncSession, user_id: int, route_id: int) -> SavedRoute | None:
    result = await session.execute(
        select(SavedRoute).where(SavedRoute.id == route_id, SavedRoute.user_id == user_id)
    )
    return result.scalar_one_or_none()


async def find_same(session: AsyncSession, route: SavedRoute) -> SavedRoute | None:
    """같은 사용자가 이미 저장한, 출발·도착·옵션이 모두 같은 경로."""
    result = await session.execute(
        select(SavedRoute).where(
            SavedRoute.user_id == route.user_id,
            SavedRoute.from_place_id == route.from_place_id,
            SavedRoute.to_place_id == route.to_place_id,
            SavedRoute.mode == route.mode,
            SavedRoute.avoid_road == route.avoid_road,
            SavedRoute.avoid_stairs == route.avoid_stairs,
        )
    )
    return result.scalar_one_or_none()


async def find_by_token(session: AsyncSession, token: str) -> SavedRoute | None:
    result = await session.execute(select(SavedRoute).where(SavedRoute.share_token == token))
    return result.scalar_one_or_none()


async def save(session: AsyncSession, route: SavedRoute) -> SavedRoute:
    session.add(route)
    await session.commit()
    await session.refresh(route)
    return route


async def remove(session: AsyncSession, route: SavedRoute) -> None:
    await session.delete(route)
    await session.commit()


async def delete_for_user(session: AsyncSession, user_id: int) -> None:
    """회원 탈퇴: 저장한 경로를 모두 지운다 (커밋은 부른 쪽이 한다)."""
    await session.execute(delete(SavedRoute).where(SavedRoute.user_id == user_id))

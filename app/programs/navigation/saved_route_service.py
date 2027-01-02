"""경로 저장과 공유. 경로는 저장하지 않고 출발·도착·옵션으로 매번 다시 계산한다."""

import secrets

from fastapi import status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.common.exceptions import AppException, NotFoundException
from app.common.schemas import ItemsResponse
from app.programs.navigation import saved_route_repository, service
from app.programs.navigation.engine import Engine
from app.programs.navigation.models import SavedRoute
from app.programs.navigation.schemas import (
    PlaceRef,
    RouteOptions,
    RouteRequest,
    SavedRouteResponse,
    SaveRouteRequest,
    SharedRouteResponse,
)

MAX_SAVED_ROUTES = 100


def _request(route: SavedRoute) -> RouteRequest:
    return RouteRequest.model_validate(
        {
            "from": {"placeId": route.from_place_id},
            "to": {"placeId": route.to_place_id},
            "options": {
                "mode": route.mode,
                "avoidRoad": route.avoid_road,
                "avoidStairs": route.avoid_stairs,
            },
        }
    )


def _options(route: SavedRoute) -> RouteOptions:
    return _request(route).options


def _to_response(route: SavedRoute) -> SavedRouteResponse:
    return SavedRouteResponse(
        id=route.id,
        title=route.title,
        from_=PlaceRef(id=route.from_place_id, name=route.from_name),
        to=PlaceRef(id=route.to_place_id, name=route.to_name),
        options=_options(route),
        total_seconds=route.total_seconds,
        share_token=route.share_token,
        created_at=route.created_at,
    )


def _not_found() -> NotFoundException:
    return NotFoundException("SAVED_ROUTE_NOT_FOUND", "저장한 경로를 찾을 수 없습니다.")


async def _get_own(session: AsyncSession, user: User, route_id: int) -> SavedRoute:
    route = await saved_route_repository.get(session, user.id, route_id)
    if route is None:
        raise _not_found()
    return route


# ---- 저장 ----


async def list_routes(session: AsyncSession, user: User) -> ItemsResponse[SavedRouteResponse]:
    routes = await saved_route_repository.list_for_user(session, user.id)
    return ItemsResponse(items=[_to_response(route) for route in routes])


async def save_route(
    session: AsyncSession, user: User, engine: Engine, body: SaveRouteRequest
) -> SavedRouteResponse:
    """경로를 저장한다. 이미 저장한 경로면 새로 만들지 않고, 이름을 보냈을 때 이름만 바꾼다."""
    user_id = user.id
    # 갈 수 없는 경로(NO_ROUTE, SAME_PLACE 등)는 여기서 걸러진다
    request = RouteRequest(from_=body.from_, to=body.to, options=body.options)
    summary = service.find_route(engine, request).summary

    def new_route() -> SavedRoute:
        return SavedRoute(
            user_id=user_id,
            title=body.title or f"{summary.from_.name} → {summary.to.name}"[:100],
            from_place_id=body.from_.place_id,
            from_name=summary.from_.name,
            to_place_id=body.to.place_id,
            to_name=summary.to.name,
            mode=body.options.mode,
            avoid_road=body.options.avoid_road,
            avoid_stairs=body.options.avoid_stairs,
            total_seconds=summary.total_seconds,
        )

    try:
        return _to_response(await _save(session, new_route(), body.title))
    except IntegrityError:
        # 저장 버튼을 빠르게 두 번 누른 경우: 먼저 저장된 경로를 쓴다.
        await session.rollback()
        return _to_response(await _save(session, new_route(), body.title))


async def _save(session: AsyncSession, route: SavedRoute, title: str | None) -> SavedRoute:
    same = await saved_route_repository.find_same(session, route)
    if same is not None:
        if title is None or title == same.title:
            return same
        same.title = title
        return await saved_route_repository.save(session, same)
    if await saved_route_repository.count_for_user(session, route.user_id) >= MAX_SAVED_ROUTES:
        raise AppException(
            status.HTTP_400_BAD_REQUEST,
            "TOO_MANY_SAVED_ROUTES",
            f"경로는 {MAX_SAVED_ROUTES}개까지 저장할 수 있습니다.",
        )
    return await saved_route_repository.save(session, route)


async def delete_route(session: AsyncSession, user: User, route_id: int) -> None:
    """저장한 경로를 지운다. 공유 중이었다면 링크도 닫힌다."""
    await saved_route_repository.remove(session, await _get_own(session, user, route_id))


# ---- 공유 ----


async def start_sharing(session: AsyncSession, user: User, route_id: int) -> SavedRouteResponse:
    """공유 토큰을 만든다. 이미 공유 중이면 쓰던 토큰을 그대로 준다."""
    route = await _get_own(session, user, route_id)
    if route.share_token is None:
        token = secrets.token_urlsafe(16)  # 추측할 수 없는 22글자
        await saved_route_repository.set_share_token_if_empty(session, user.id, route_id, token)
        # 동시에 온 다른 요청이 먼저 공유했거나 경로를 지웠을 수 있어 다시 읽는다
        route = await _get_own(session, user, route_id)
    return _to_response(route)


async def stop_sharing(session: AsyncSession, user: User, route_id: int) -> None:
    if not await saved_route_repository.clear_share_token(session, user.id, route_id):
        raise _not_found()


async def read_shared(session: AsyncSession, engine: Engine, token: str) -> SharedRouteResponse:
    """공유 링크로 연 경로. 로그인 없이 보므로 만든 사람 정보는 넣지 않는다."""
    route = await saved_route_repository.find_by_token(session, token)
    if route is None:
        raise NotFoundException("SHARED_ROUTE_NOT_FOUND", "공유가 끝났거나 없는 경로입니다.")
    return SharedRouteResponse(
        title=route.title,
        from_=PlaceRef(id=route.from_place_id, name=route.from_name),
        to=PlaceRef(id=route.to_place_id, name=route.to_name),
        options=_options(route),
        route=service.find_route(engine, _request(route)),
    )

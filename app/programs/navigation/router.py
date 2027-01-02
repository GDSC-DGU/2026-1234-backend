"""길안내 API 6개 (위키 API 명세서 v0.4 1~7장)와 경로 저장·공유 API.

불변(Immutable) 인메모리 그래프(`CampusGraph`)를 사용하므로 공유 데이터 수정 없이
여러 요청을 동시에 안전하게 처리한다.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.auth.dependencies import CurrentUser, SessionDep
from app.common.ids import DbId
from app.common.schemas import ItemsResponse
from app.programs.navigation import saved_route_service, service
from app.programs.navigation.engine import Engine
from app.programs.navigation.repository import get_engine
from app.programs.navigation.schemas import (
    MAX_SEARCH_QUERY_LENGTH,
    BuildingDetailResponse,
    BuildingSummary,
    MapInfoResponse,
    NearestPlaceResponse,
    PlaceCategory,
    PlaceSummary,
    RouteRequest,
    RouteResponse,
    SavedRouteResponse,
    SaveRouteRequest,
    SharedRouteResponse,
)

router = APIRouter(prefix="/api/v1")

EngineDep = Annotated[Engine, Depends(get_engine)]


@router.get(
    "/map",
    response_model=MapInfoResponse,
    status_code=status.HTTP_200_OK,
    tags=["navigation"],
    summary="지도 이미지 정보",
)
async def read_map(engine: EngineDep) -> MapInfoResponse:
    return service.get_map(engine)


@router.get(
    "/places",
    response_model=ItemsResponse[PlaceSummary],
    status_code=status.HTTP_200_OK,
    tags=["navigation"],
    summary="장소 검색 (자동완성)",
)
async def search_places(
    engine: EngineDep,
    q: Annotated[
        str,
        Query(
            min_length=1,
            max_length=MAX_SEARCH_QUERY_LENGTH,
            description="검색어. 별칭도 검색된다",
        ),
    ],
    category: PlaceCategory | None = None,
    building_id: Annotated[int | None, Query(alias="buildingId")] = None,
    limit: Annotated[int, Query(description="기본 10, 1~30으로 맞춘다")] = 10,
) -> ItemsResponse[PlaceSummary]:
    return service.search_places(engine, q, category, building_id, limit)


# 지도 밖을 클릭해도 되지만, 거리를 계산할 수 없는 값(NaN, 무한대, 너무 큰 수)은 받지 않는다
MapCoordinate = Annotated[
    float, Query(ge=-1_000_000, le=1_000_000, allow_inf_nan=False, description="지도 픽셀 좌표")
]


@router.get(
    "/places/nearest",
    response_model=NearestPlaceResponse,
    status_code=status.HTTP_200_OK,
    tags=["navigation"],
    summary="지도에서 클릭한 곳과 가장 가까운 장소",
)
async def read_nearest_place(
    engine: EngineDep,
    x: MapCoordinate,
    y: MapCoordinate,
    floor: int = 0,
) -> NearestPlaceResponse:
    return service.nearest_place(engine, x, y, floor)


@router.post(
    "/routes",
    response_model=RouteResponse,
    status_code=status.HTTP_200_OK,
    tags=["navigation"],
    summary="경로 계산",
)
async def create_route(engine: EngineDep, body: RouteRequest) -> RouteResponse:
    return service.find_route(engine, body)


@router.get(
    "/buildings",
    response_model=ItemsResponse[BuildingSummary],
    status_code=status.HTTP_200_OK,
    tags=["navigation"],
    summary="건물 목록",
)
async def list_buildings(engine: EngineDep) -> ItemsResponse[BuildingSummary]:
    return service.list_buildings(engine)


@router.get(
    "/buildings/{building_id}",
    response_model=BuildingDetailResponse,
    status_code=status.HTTP_200_OK,
    tags=["navigation"],
    summary="건물 상세 (층, 편의시설)",
)
async def read_building(engine: EngineDep, building_id: int) -> BuildingDetailResponse:
    return service.get_building(engine, building_id)


# ---- 경로 저장·공유 ----


@router.get(
    "/saved-routes",
    response_model=ItemsResponse[SavedRouteResponse],
    status_code=status.HTTP_200_OK,
    tags=["saved-routes"],
    summary="저장한 경로 목록 (최근에 저장한 것부터)",
)
async def list_saved_routes(
    user: CurrentUser, session: SessionDep
) -> ItemsResponse[SavedRouteResponse]:
    return await saved_route_service.list_routes(session, user)


@router.post(
    "/saved-routes",
    response_model=SavedRouteResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["saved-routes"],
    summary="경로 저장 (이미 저장한 경로면 그 경로를 돌려준다)",
)
async def save_route(
    engine: EngineDep, body: SaveRouteRequest, user: CurrentUser, session: SessionDep
) -> SavedRouteResponse:
    return await saved_route_service.save_route(session, user, engine, body)


@router.delete(
    "/saved-routes/{route_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["saved-routes"],
    summary="저장한 경로 삭제 (공유 링크도 닫힌다)",
)
async def delete_saved_route(route_id: DbId, user: CurrentUser, session: SessionDep) -> None:
    await saved_route_service.delete_route(session, user, route_id)


@router.post(
    "/saved-routes/{route_id}/share",
    response_model=SavedRouteResponse,
    status_code=status.HTTP_200_OK,
    tags=["saved-routes"],
    summary="공유 시작 (응답의 shareToken으로 링크를 만든다)",
)
async def share_saved_route(
    route_id: DbId, user: CurrentUser, session: SessionDep
) -> SavedRouteResponse:
    return await saved_route_service.start_sharing(session, user, route_id)


@router.delete(
    "/saved-routes/{route_id}/share",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["saved-routes"],
    summary="공유 끄기 (전에 보낸 링크는 열리지 않는다)",
)
async def unshare_saved_route(route_id: DbId, user: CurrentUser, session: SessionDep) -> None:
    await saved_route_service.stop_sharing(session, user, route_id)


@router.get(
    "/shared-routes/{token}",
    response_model=SharedRouteResponse,
    status_code=status.HTTP_200_OK,
    tags=["saved-routes"],
    summary="공유받은 경로 보기 (로그인 불필요)",
)
async def read_shared_route(
    engine: EngineDep, token: str, session: SessionDep
) -> SharedRouteResponse:
    return await saved_route_service.read_shared(session, engine, token)

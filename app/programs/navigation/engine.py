"""캠퍼스 실내외 길안내 엔진 파사드.

기존 프로토타입 복사본을 대체하여 불변 그래프(`graph.py`), 스마트 장소·호실 검색(`search.py`),
비용 정책 기반 다익스트라 탐색(`pathfinder.py`), 포매터(`formatter.py`)를 조합한다.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.programs.navigation import formatter, pathfinder, search
from app.programs.navigation.graph import CampusGraph, NavigationError, SnappedLocation
from app.programs.navigation.pathfinder import CostPolicy

# 기존 service.py 호환 별칭
ApiError = NavigationError


class NavigationEngine:
    def __init__(self, data_dir: Path) -> None:
        self.graph = CampusGraph.from_data_dir(data_dir)
        self.places: dict[int, dict[str, Any]] = {
            pid: place.to_summary_dict() for pid, place in self.graph.places.items()
        }

    def get_map(self) -> dict[str, Any]:
        return self.graph.map_spec.to_dict()

    def search_places(
        self,
        q: str,
        category: str | None = None,
        building_id: int | None = None,
        limit: int = 10,
    ) -> dict[str, list[dict[str, Any]]]:
        return search.search_places(self.graph, q, category, building_id, limit)

    def nearest_place(self, x: float, y: float, floor: int = 0) -> dict[str, Any]:
        return search.find_nearest_place(self.graph, x, y, floor)

    def snap_location(
        self, x: float, y: float, floor: int = 0, building_id: int | None = None
    ) -> SnappedLocation:
        return self.graph.snap_location(x, y, floor, building_id)

    def list_buildings(self) -> dict[str, list[dict[str, Any]]]:
        return {
            "items": [b.to_summary_dict() for b in self.graph.buildings.values()],
        }

    def building_detail(self, building_id: int) -> dict[str, Any]:
        building = self.graph.buildings.get(building_id)
        if building is None:
            raise NavigationError(
                404,
                "BUILDING_NOT_FOUND",
                f"존재하지 않는 건물입니다. (buildingId={building_id})",
            )
        return building.to_detail_dict()

    def route(self, body: dict[str, Any]) -> dict[str, Any]:
        try:
            from_id = int(body["from"]["placeId"])
            to_id = int(body["to"]["placeId"])
        except (KeyError, TypeError, ValueError) as err:
            raise NavigationError(
                400, "VALIDATION_ERROR", "from.placeId와 to.placeId는 필수 정수입니다."
            ) from err

        opts = body.get("options") or {}
        mode = opts.get("mode", "FASTEST")
        if mode not in ("FASTEST", "EASIEST"):
            raise NavigationError(400, "VALIDATION_ERROR", f"알 수 없는 mode: {mode}")
        avoid_road = bool(opts.get("avoidRoad", False))
        avoid_stairs = bool(opts.get("avoidStairs", False))
        compare = bool(opts.get("compare", False))

        if from_id == to_id:
            raise NavigationError(400, "SAME_PLACE", "출발지와 도착지가 같습니다.")

        src = self.graph.places.get(from_id)
        dst = self.graph.places.get(to_id)
        if src is None or dst is None:
            missing_id = from_id if src is None else to_id
            raise NavigationError(
                404, "PLACE_NOT_FOUND", f"존재하지 않는 장소입니다. (placeId={missing_id})"
            )

        primary_policy = CostPolicy(
            mode=mode,
            avoid_road=avoid_road,
            avoid_stairs=avoid_stairs,
            allow_shortcuts=True,
        )
        path_edges = pathfinder.find_shortest_edges(
            self.graph, src.node_id, dst.node_id, primary_policy
        )
        if path_edges is None:
            raise NavigationError(422, "NO_ROUTE", "현재 옵션으로는 경로가 없습니다.")

        baseline_edges = None
        if compare:
            baseline_policy = CostPolicy(
                mode=mode,
                avoid_road=avoid_road,
                avoid_stairs=avoid_stairs,
                allow_shortcuts=False,
            )
            baseline_edges = pathfinder.find_shortest_edges(
                self.graph, src.node_id, dst.node_id, baseline_policy
            )

        return formatter.format_route_response(self.graph, src, dst, path_edges, baseline_edges)


Engine = NavigationEngine

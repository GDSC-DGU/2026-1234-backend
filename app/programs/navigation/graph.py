"""캠퍼스 실내·실외 길찾기용 불변(Immutable) 그래프 도메인 모델.

런타임 중 노드·간선 데이터를 절대 수정하지 않으므로 멀티스레드·비동기 동시 요청에 안전하다.
실시간 실내 측위 연동을 위해 임의 좌표 (x, y, floor)를 그래프 노드·간선에 투영하는 기능도 제공한다.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOM_NUMBER_PATTERN = re.compile(r"(B?\d{3,4}(?:-\d+)?)\s*호?$")


class NavigationError(Exception):
    """길찾기 도메인 예외. service 계층에서 공용 AppException으로 변환한다."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message

    def body(self) -> dict[str, dict[str, str]]:
        return {"error": {"code": self.code, "message": self.message}}


@dataclass(frozen=True, slots=True)
class BoundsSpec:
    x: float
    y: float
    width: float
    height: float

    def to_dict(self) -> dict[str, float]:
        return {
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
        }


@dataclass(frozen=True, slots=True)
class MapSpec:
    image_url: str
    width: int
    height: int
    default_center_x: float
    default_center_y: float
    min_zoom: int
    max_zoom: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "imageUrl": self.image_url,
            "width": self.width,
            "height": self.height,
            "defaultCenter": {"x": self.default_center_x, "y": self.default_center_y},
            "minZoom": self.min_zoom,
            "maxZoom": self.max_zoom,
        }


@dataclass(frozen=True, slots=True)
class FloorSpec:
    floor: int
    label: str
    floor_image_url: str | None
    image_bounds: BoundsSpec | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "floor": self.floor,
            "label": self.label,
            "floorImageUrl": self.floor_image_url,
            "floorImageBounds": self.image_bounds.to_dict() if self.image_bounds else None,
        }


@dataclass(frozen=True, slots=True)
class FacilitySpec:
    type: str
    name: str
    floor_description: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "name": self.name,
            "floorDescription": self.floor_description,
        }


@dataclass(frozen=True, slots=True)
class BuildingRecord:
    id: int
    name: str
    slug: str
    aliases: tuple[str, ...]
    x: float
    y: float
    image_bounds: BoundsSpec | None
    thumbnail_url: str | None
    photo_url: str | None
    phone: str | None
    operating_hours: str | None
    floors: tuple[FloorSpec, ...]
    facilities: tuple[FacilitySpec, ...]

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "aliases": list(self.aliases),
            "position": {"x": self.x, "y": self.y},
            "thumbnailUrl": self.thumbnail_url,
        }

    def to_detail_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "aliases": list(self.aliases),
            "position": {"x": self.x, "y": self.y},
            "photoUrl": self.photo_url,
            "phone": self.phone,
            "operatingHours": self.operating_hours,
            "floors": [f.to_dict() for f in self.floors],
            "facilities": [fac.to_dict() for fac in self.facilities],
        }


@dataclass(frozen=True, slots=True)
class GraphNode:
    id: int
    name: str
    x: float
    y: float
    floor: int
    building_id: int | None
    show_detail: bool
    is_hub: bool


@dataclass(frozen=True, slots=True)
class GraphEdge:
    id: int
    from_node_id: int
    to_node_id: int
    seconds: float
    kcal: float
    edge_type: str
    is_road: bool
    is_shortcut: bool
    shortcut_name: str | None


@dataclass(frozen=True, slots=True)
class PlaceRecord:
    id: int
    name: str
    category: str
    aliases: tuple[str, ...]
    building_id: int | None
    building_name: str | None
    floor: int
    x: float
    y: float
    node_id: int
    hint: str | None
    room_number: str | None

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "buildingId": self.building_id,
            "buildingName": self.building_name,
            "floor": self.floor,
            "position": {"x": self.x, "y": self.y},
        }


@dataclass(frozen=True, slots=True)
class SnappedLocation:
    """실시간 실내외 좌표 (x, y, floor)를 보행 그래프 위에 스냅한 결과."""

    x: float
    y: float
    floor: int
    building_id: int | None
    nearest_node_id: int
    distance_px: float


def _parse_bounds(raw: dict[str, Any] | None) -> BoundsSpec | None:
    if not raw:
        return None
    return BoundsSpec(
        x=float(raw["x"]),
        y=float(raw["y"]),
        width=float(raw["width"]),
        height=float(raw["height"]),
    )


def _extract_room_number(name: str, aliases: tuple[str, ...]) -> str | None:
    for text in (name, *aliases):
        match = ROOM_NUMBER_PATTERN.search(text.strip())
        if match:
            return match.group(1).upper()
    return None


class CampusGraph:
    """메모리 상주 불변 캠퍼스 그래프."""

    def __init__(
        self,
        map_spec: MapSpec,
        buildings: dict[int, BuildingRecord],
        nodes: dict[int, GraphNode],
        edges: tuple[GraphEdge, ...],
        places: dict[int, PlaceRecord],
    ) -> None:
        self.map_spec = map_spec
        self.buildings = buildings
        self.nodes = nodes
        self.edges = edges
        self.places = places

        adj: dict[int, list[GraphEdge]] = {nid: [] for nid in nodes}
        for edge in edges:
            if edge.from_node_id in adj and edge.to_node_id in nodes:
                adj[edge.from_node_id].append(edge)
        self.outgoing: dict[int, tuple[GraphEdge, ...]] = {
            nid: tuple(items) for nid, items in adj.items()
        }

        self._floor_lookup: dict[tuple[int, int], FloorSpec] = {
            (b.id, fl.floor): fl for b in buildings.values() for fl in b.floors
        }

    @classmethod
    def from_data_dir(cls, data_dir: Path) -> CampusGraph:
        def load_json(filename: str) -> Any:
            return json.loads((data_dir / filename).read_text(encoding="utf-8"))

        raw_map = load_json("map.json")
        map_spec = MapSpec(
            image_url=str(raw_map["imageUrl"]),
            width=int(raw_map["width"]),
            height=int(raw_map["height"]),
            default_center_x=float(raw_map["defaultCenter"]["x"]),
            default_center_y=float(raw_map["defaultCenter"]["y"]),
            min_zoom=int(raw_map["minZoom"]),
            max_zoom=int(raw_map["maxZoom"]),
        )

        buildings: dict[int, BuildingRecord] = {}
        for item in load_json("buildings.json"):
            floors = tuple(
                FloorSpec(
                    floor=int(fl["floor"]),
                    label=str(fl["label"]),
                    floor_image_url=fl.get("floorImageUrl"),
                    image_bounds=_parse_bounds(fl.get("imageBounds")),
                )
                for fl in sorted(item.get("floors", []), key=lambda f: int(f["floor"]))
            )
            facilities = tuple(
                FacilitySpec(
                    type=str(fac["type"]),
                    name=str(fac["name"]),
                    floor_description=fac.get("floorDescription"),
                )
                for fac in item.get("facilities", [])
            )
            bid = int(item["id"])
            buildings[bid] = BuildingRecord(
                id=bid,
                name=str(item["name"]),
                slug=str(item.get("slug", "")),
                aliases=tuple(str(a) for a in item.get("aliases", [])),
                x=float(item["position"]["x"]),
                y=float(item["position"]["y"]),
                image_bounds=_parse_bounds(item.get("imageBounds")),
                thumbnail_url=item.get("thumbnailUrl"),
                photo_url=item.get("photoUrl"),
                phone=item.get("phone"),
                operating_hours=item.get("operatingHours"),
                floors=floors,
                facilities=facilities,
            )

        nodes: dict[int, GraphNode] = {}
        for item in load_json("nodes.json"):
            nid = int(item["id"])
            nodes[nid] = GraphNode(
                id=nid,
                name=str(item["sourceName"]),
                x=float(item["x"]),
                y=float(item["y"]),
                floor=int(item["floor"]),
                building_id=int(item["buildingId"]) if item.get("buildingId") is not None else None,
                show_detail=bool(item.get("showDetail", False)),
                is_hub=bool(item.get("isHub", False)),
            )

        edges = tuple(
            GraphEdge(
                id=int(item["id"]),
                from_node_id=int(item["fromNodeId"]),
                to_node_id=int(item["toNodeId"]),
                seconds=float(item["seconds"]),
                kcal=float(item["kcal"]),
                edge_type=str(item["type"]),
                is_road=bool(item.get("isRoad", False)),
                is_shortcut=bool(item.get("isShortcut", False)),
                shortcut_name=item.get("name"),
            )
            for item in load_json("edges.json")
            if item.get("enabled", True)
        )

        places: dict[int, PlaceRecord] = {}
        for item in load_json("places.json"):
            pid = int(item["id"])
            aliases = tuple(str(a) for a in item.get("aliases", []))
            name = str(item["name"])
            room_no = item.get("roomNumber") or _extract_room_number(name, aliases)
            places[pid] = PlaceRecord(
                id=pid,
                name=name,
                category=str(item["category"]),
                aliases=aliases,
                building_id=int(item["buildingId"]) if item.get("buildingId") is not None else None,
                building_name=item.get("buildingName"),
                floor=int(item["floor"]),
                x=float(item["position"]["x"]),
                y=float(item["position"]["y"]),
                node_id=int(item["nodeId"]),
                hint=item.get("hint"),
                room_number=str(room_no).upper() if room_no else None,
            )

        return cls(
            map_spec=map_spec,
            buildings=buildings,
            nodes=nodes,
            edges=edges,
            places=places,
        )

    def floor_spec(self, building_id: int | None, floor: int) -> FloorSpec | None:
        if building_id is None or floor == 0:
            return None
        return self._floor_lookup.get((building_id, floor))

    def snap_location(
        self,
        x: float,
        y: float,
        floor: int = 0,
        building_id: int | None = None,
    ) -> SnappedLocation:
        """임의의 (x, y, floor) 좌표를 같은 층의 보행 그래프 노드·선분 위로 스냅한다."""
        candidates = [
            n
            for n in self.nodes.values()
            if not n.is_hub
            and n.floor == floor
            and (building_id is None or n.building_id == building_id)
        ]
        if not candidates and building_id is not None:
            candidates = [n for n in self.nodes.values() if not n.is_hub and n.floor == floor]
        if not candidates:
            raise NavigationError(
                404, "PLACE_NOT_FOUND", f"floor={floor}에 매칭 가능한 보행 노드가 없습니다."
            )

        nearest_node = min(candidates, key=lambda n: math.hypot(x - n.x, y - n.y))
        best_x, best_y = nearest_node.x, nearest_node.y
        best_dist = math.hypot(x - nearest_node.x, y - nearest_node.y)
        best_b = nearest_node.building_id
        best_nid = nearest_node.id

        valid_ids = {n.id for n in candidates}
        for u_id in valid_ids:
            u = self.nodes[u_id]
            for edge in self.outgoing.get(u_id, ()):
                if edge.to_node_id not in valid_ids:
                    continue
                v = self.nodes[edge.to_node_id]
                dx, dy = v.x - u.x, v.y - u.y
                seg_len_sq = dx * dx + dy * dy
                if seg_len_sq <= 1e-6:
                    continue
                t = max(0.0, min(1.0, ((x - u.x) * dx + (y - u.y) * dy) / seg_len_sq))
                px, py = u.x + t * dx, u.y + t * dy
                dist = math.hypot(x - px, y - py)
                if dist < best_dist:
                    best_dist = dist
                    best_x, best_y = round(px, 1), round(py, 1)
                    anchor = u if t <= 0.5 else v
                    best_nid = anchor.id
                    best_b = anchor.building_id

        return SnappedLocation(
            x=best_x,
            y=best_y,
            floor=floor,
            building_id=best_b,
            nearest_node_id=best_nid,
            distance_px=round(best_dist, 1),
        )

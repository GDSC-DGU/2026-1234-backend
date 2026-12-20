"""경로 탐색 결과를 프론트 API 명세(summary, segments, steps)로 변환하는 포매터.

개선 사항:
- 공유 간선 데이터를 전혀 건드리지 않고 순수 지역 구조체로만 segments·steps를 조립한다.
- 같은 층·같은 노드 내 근접 강의실 이동(_single_point_segment)에서도 층 단면도(floorImageUrl)와
  bounds를 빠짐없이 채워 프론트 지도에서 실내 도면이 정상 표시되게 한다.
- 지름길 구간(구름다리·연결통로) 진입 시 지름길 이름을 안내 문구에 자연스럽게 반영하고,
  복도·보행 굴절 지점에서 좌회전·우회전 방향 힌트와 도착 장소의 상세 위치(hint)를 함께 안내한다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from app.programs.navigation.graph import CampusGraph, GraphEdge, PlaceRecord
from app.programs.navigation.pathfinder import STAIR_TYPES

# 평지(FLAT) 간선 데이터의 칼로리/시간 비율 (edges.json 기준 1초당 약 0.0667kcal)
FLAT_WALK_KCAL_PER_SECOND = 1 / 15


@dataclass(frozen=True, slots=True)
class AnnotatedEdge:
    edge: GraphEdge
    segment_index: int
    action: str


def _node_point_dict(graph: CampusGraph, node_id: int) -> dict[str, int | float]:
    node = graph.nodes[node_id]
    return {"nodeId": node_id, "x": node.x, "y": node.y}


def _floor_text(floor: int) -> str:
    if floor > 0:
        return f"{floor}층"
    if floor < 0:
        return f"B{-floor}층"
    return "실외"


def _with_obj_particle(word: str) -> str:
    """받침 유무에 따라 목적격 조사 '을'/'를'을 자연스럽게 붙인다."""
    if not word:
        return word
    ch = word[-1]
    if "가" <= ch <= "힣":
        has_batchim = (ord(ch) - ord("가")) % 28 != 0
        return f"{word}{'을' if has_batchim else '를'}"
    return f"{word}을(를)"


def _node_label(graph: CampusGraph, node_id: int) -> str:
    node = graph.nodes[node_id]
    if node.building_id is not None and node.building_id in graph.buildings:
        bname = graph.buildings[node.building_id].name
        return f"{bname} {_floor_text(node.floor)}" if node.floor != 0 else bname
    return node.name


def _segment_key(
    graph: CampusGraph, edge: GraphEdge
) -> tuple[bool, int | None, int, bool, str | None]:
    to_node = graph.nodes[edge.to_node_id]
    indoor = to_node.floor != 0
    building_id = to_node.building_id if indoor else None
    shortcut_name = edge.shortcut_name if edge.is_shortcut else None
    return (indoor, building_id, to_node.floor, edge.is_shortcut, shortcut_name)


def _classify_action(graph: CampusGraph, edge: GraphEdge) -> str:
    from_node = graph.nodes[edge.from_node_id]
    to_node = graph.nodes[edge.to_node_id]
    if from_node.floor == 0 and to_node.floor != 0:
        return "ENTER_BUILDING"
    if from_node.floor != 0 and to_node.floor == 0:
        return "EXIT_BUILDING"
    if edge.edge_type == "FLAT":
        return "WALK"
    return edge.edge_type


def _turn_hint(graph: CampusGraph, group: list[AnnotatedEdge]) -> str | None:
    """연속 보행 구간에서 처음 나오는 뚜렷한 방향 전환(좌/우회전)을 돌려준다.

    안내 문구가 "우회전 후 X까지 이동"이므로, 구간 중간의 더 급한 회전이 아니라
    걷기 시작한 뒤 처음 만나는 회전을 알려 줘야 실제 동선과 맞는다.
    """
    if len(group) < 2:
        return None
    for prev_item, next_item in zip(group, group[1:], strict=False):
        a = graph.nodes[prev_item.edge.from_node_id]
        b = graph.nodes[prev_item.edge.to_node_id]
        c = graph.nodes[next_item.edge.to_node_id]
        v1x, v1y = b.x - a.x, b.y - a.y
        v2x, v2y = c.x - b.x, c.y - b.y
        len1 = math.hypot(v1x, v1y)
        len2 = math.hypot(v2x, v2y)
        if len1 < 8.0 or len2 < 8.0:
            continue
        dot = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / (len1 * len2)))
        angle_deg = math.degrees(math.acos(dot))
        if 45.0 <= angle_deg <= 145.0:
            # 지도 좌표계는 y가 아래로 증가하므로 cross > 0이면 우회전, cross < 0이면 좌회전
            cross = v1x * v2y - v1y * v2x
            return "우회전" if cross > 0 else "좌회전"
    return None


def _build_single_point_segment(graph: CampusGraph, place: PlaceRecord) -> list[dict[str, Any]]:
    node = graph.nodes[place.node_id]
    indoor = place.floor != 0 or node.floor != 0
    floor = place.floor if place.floor != 0 else node.floor
    building_id = place.building_id if place.building_id is not None else node.building_id
    fspec = graph.floor_spec(building_id, floor) if indoor else None
    px, py = (place.x, place.y) if place.category == "CLASSROOM" else (node.x, node.y)
    return [
        {
            "index": 0,
            "indoor": indoor,
            "buildingId": building_id if indoor else None,
            "floor": floor,
            "floorImageUrl": fspec.floor_image_url if fspec else None,
            "floorImageBounds": (
                fspec.image_bounds.to_dict() if (fspec and fspec.image_bounds) else None
            ),
            "isShortcut": False,
            "name": None,
            "points": [{"nodeId": node.id, "x": px, "y": py}],
        }
    ]


def _build_segments(
    graph: CampusGraph,
    drawn_edges: list[GraphEdge],
    src: PlaceRecord,
    dst: PlaceRecord,
) -> tuple[list[dict[str, Any]], list[AnnotatedEdge]]:
    if not drawn_edges:
        return _build_single_point_segment(graph, dst), []

    segments: list[dict[str, Any]] = []
    seg_keys: list[tuple[bool, int | None, int, bool, str | None]] = []
    annotated: list[AnnotatedEdge] = []

    for edge in drawn_edges:
        key = _segment_key(graph, edge)
        if not segments or seg_keys[-1] != key:
            indoor, bid, floor, is_shortcut, shortcut_name = key
            fspec = graph.floor_spec(bid, floor)
            seg_keys.append(key)
            segments.append(
                {
                    "index": len(segments),
                    "indoor": indoor,
                    "buildingId": bid,
                    "floor": floor,
                    "floorImageUrl": fspec.floor_image_url if fspec else None,
                    "floorImageBounds": (
                        fspec.image_bounds.to_dict() if (fspec and fspec.image_bounds) else None
                    ),
                    "isShortcut": is_shortcut,
                    "name": shortcut_name,
                    "points": [_node_point_dict(graph, edge.from_node_id)],
                }
            )
        segments[-1]["points"].append(_node_point_dict(graph, edge.to_node_id))
        annotated.append(
            AnnotatedEdge(
                edge=edge,
                segment_index=segments[-1]["index"],
                action=_classify_action(graph, edge),
            )
        )

    # 강의실 좌표가 복도 노드에서 떨어져 있으면 시작·끝 점을 호실 위치까지 연결한다.
    first_seg = segments[0]
    if (
        src.category == "CLASSROOM"
        and first_seg["indoor"]
        and first_seg["floor"] == src.floor
        and math.hypot(src.x - first_seg["points"][0]["x"], src.y - first_seg["points"][0]["y"])
        > 3.0
    ):
        first_seg["points"].insert(0, {"nodeId": src.node_id, "x": src.x, "y": src.y})

    last_seg = segments[-1]
    if (
        dst.category == "CLASSROOM"
        and last_seg["indoor"]
        and last_seg["floor"] == dst.floor
        and math.hypot(dst.x - last_seg["points"][-1]["x"], dst.y - last_seg["points"][-1]["y"])
        > 3.0
    ):
        last_seg["points"].append({"nodeId": dst.node_id, "x": dst.x, "y": dst.y})

    return segments, annotated


def _arrive_text(dst: PlaceRecord) -> str:
    if dst.hint:
        return f"도착: {dst.name} ({dst.hint})"
    return f"도착: {dst.name}"


def _build_steps(
    graph: CampusGraph,
    annotated: list[AnnotatedEdge],
    src: PlaceRecord,
    dst: PlaceRecord,
) -> list[dict[str, Any]]:
    def make_step(
        action: str,
        text: str,
        x: float,
        y: float,
        floor: int,
        seg_index: int,
        seconds: int | None,
    ) -> dict[str, Any]:
        return {
            "index": 0,
            "action": action,
            "text": text,
            "position": {"x": x, "y": y},
            "segmentIndex": seg_index,
            "floor": floor,
            "seconds": seconds,
        }

    if not annotated:
        node = graph.nodes[dst.node_id]
        floor = dst.floor if dst.floor != 0 else node.floor
        sx, sy = (src.x, src.y) if src.category == "CLASSROOM" else (node.x, node.y)
        dx, dy = (dst.x, dst.y) if dst.category == "CLASSROOM" else (node.x, node.y)
        raw_steps = [
            make_step("START", f"{src.name}에서 출발합니다", sx, sy, floor, 0, None),
            make_step("ARRIVE", _arrive_text(dst), dx, dy, floor, 0, None),
        ]
    else:
        first_node = graph.nodes[annotated[0].edge.from_node_id]
        sx, sy = (
            (src.x, src.y)
            if (src.category == "CLASSROOM" and src.floor == first_node.floor)
            else (first_node.x, first_node.y)
        )
        raw_steps = [
            make_step("START", f"{src.name}에서 출발합니다", sx, sy, first_node.floor, 0, None)
        ]

        groups: list[list[AnnotatedEdge]] = []
        for item in annotated:
            if (
                groups
                and groups[-1][0].action == item.action
                and item.action not in ("ENTER_BUILDING", "EXIT_BUILDING")
                and groups[-1][0].edge.shortcut_name == item.edge.shortcut_name
            ):
                groups[-1].append(item)
            else:
                groups.append([item])

        for group in groups:
            action = group[0].action
            start_node = graph.nodes[group[0].edge.from_node_id]
            end_node = graph.nodes[group[-1].edge.to_node_id]
            seconds = round(sum(it.edge.seconds for it in group))
            shortcut_name = group[0].edge.shortcut_name if group[0].edge.is_shortcut else None

            detail_target = next(
                (
                    graph.nodes[it.edge.to_node_id].name
                    for it in reversed(group)
                    if graph.nodes[it.edge.to_node_id].show_detail
                ),
                _node_label(graph, end_node.id),
            )

            if action == "ENTER_BUILDING":
                text = f"{_node_label(graph, end_node.id)}으로 들어가세요"
            elif action == "EXIT_BUILDING":
                if shortcut_name:
                    text = (
                        f"{_node_label(graph, start_node.id)}에서 {shortcut_name} 방향으로 나가세요"
                    )
                else:
                    text = f"{_node_label(graph, start_node.id)}에서 밖으로 나가세요"
            elif action == "ELEVATOR":
                text = f"엘리베이터를 타고 {_node_label(graph, end_node.id)}으로 이동"
            elif action in STAIR_TYPES:
                verb = "올라가세요" if action == "STAIRS_UP" else "내려가세요"
                if shortcut_name:
                    text = f"{shortcut_name} 계단을 따라 {verb}"
                elif end_node.floor != 0:
                    text = f"계단으로 {_node_label(graph, end_node.id)}까지 {verb}"
                else:
                    text = f"계단을 {verb}"
            elif action == "UPHILL":
                text = f"오르막길을 따라 {detail_target}까지 이동"
            elif action == "DOWNHILL":
                text = f"내리막길을 따라 {detail_target}까지 이동"
            else:
                turn = _turn_hint(graph, group)
                if shortcut_name:
                    sc_label = _with_obj_particle(shortcut_name)
                    text = f"★ {sc_label} 따라 {detail_target}까지 이동 (약 {seconds}초)"
                elif turn and seconds >= 10:
                    text = f"{turn} 후 {detail_target}까지 이동 (약 {seconds}초)"
                else:
                    text = f"{detail_target}까지 이동 (약 {seconds}초)"

            raw_steps.append(
                make_step(
                    action=action,
                    text=text,
                    x=start_node.x,
                    y=start_node.y,
                    floor=start_node.floor,
                    seg_index=group[0].segment_index,
                    seconds=seconds,
                )
            )

        last_node = graph.nodes[annotated[-1].edge.to_node_id]
        dx, dy = (
            (dst.x, dst.y)
            if (dst.category == "CLASSROOM" and dst.floor == last_node.floor)
            else (last_node.x, last_node.y)
        )
        raw_steps.append(
            make_step(
                "ARRIVE",
                _arrive_text(dst),
                dx,
                dy,
                last_node.floor,
                annotated[-1].segment_index,
                None,
            )
        )

    for idx, item in enumerate(raw_steps):
        item["index"] = idx
    return raw_steps


def format_route_response(
    graph: CampusGraph,
    src: PlaceRecord,
    dst: PlaceRecord,
    path_edges: list[GraphEdge],
    baseline_edges: list[GraphEdge] | None = None,
) -> dict[str, Any]:
    total_seconds = round(sum(e.seconds for e in path_edges))
    total_kcal = round(sum(e.kcal for e in path_edges), 1)
    if not path_edges and src.id != dst.id and src.floor == dst.floor:
        # 같은 복도 노드를 공유하는 인접 강의실 사이 도보 시간 보정 (약 0.25m/px, 보행 1.2m/s)
        walk_px = math.hypot(dst.x - src.x, dst.y - src.y)
        total_seconds = max(5, round(walk_px * 0.21))
        # 시간만 있고 칼로리가 0이면 요약이 어긋나므로 평지 보행 기준으로 함께 보정한다
        total_kcal = round(total_seconds * FLAT_WALK_KCAL_PER_SECOND, 1)

    saved_seconds: int | None = None
    if baseline_edges is not None:
        base_seconds = round(sum(e.seconds for e in baseline_edges))
        saved_seconds = max(0, base_seconds - total_seconds)

    drawn_edges = [
        e
        for e in path_edges
        if not (graph.nodes[e.from_node_id].is_hub or graph.nodes[e.to_node_id].is_hub)
    ]
    segments, annotated = _build_segments(graph, drawn_edges, src, dst)
    steps = _build_steps(graph, annotated, src, dst)

    indoor_floors = (
        [
            fl
            for fl in [
                graph.nodes[drawn_edges[0].from_node_id].floor,
                *(graph.nodes[e.to_node_id].floor for e in drawn_edges),
            ]
            if fl != 0
        ]
        if drawn_edges
        else []
    )
    floor_changes = sum(1 for a, b in zip(indoor_floors, indoor_floors[1:], strict=False) if a != b)

    return {
        "summary": {
            "from": {"id": src.id, "name": src.name},
            "to": {"id": dst.id, "name": dst.name},
            "totalSeconds": total_seconds,
            "totalKcal": total_kcal,
            "floorChanges": floor_changes,
            "usesRoad": any(e.is_road for e in path_edges),
            "usesShortcut": any(e.is_shortcut for e in path_edges),
            "savedSeconds": saved_seconds,
        },
        "segments": segments,
        "steps": steps,
    }

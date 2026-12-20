"""비용 정책(CostPolicy) 기반 다익스트라 경로 탐색 모듈.

- FASTEST: 이동 시간(seconds) 최소화 + 불필요한 건물 들락날락 억제용 미세 전이 비용 반영
- EASIEST: 칼로리(kcal) 최소화 + 계단·급경사 회피 가중치 반영
- avoid_road: 차도 구간 벌점 부과 (차도로만 갈 수 있는 곳은 경로 단절 없이 우회 유도)
- avoid_stairs: 계단 간선 완전 배제 (엘리베이터·경사로만 이용)
- allow_shortcuts=False: 지름길 제외 기준 경로 계산 (단축 시간 비교용)
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass

from app.programs.navigation.graph import CampusGraph, GraphEdge

ROAD_PENALTY = 3.0
EASIEST_STAIR_UP_FACTOR = 1.35
EASIEST_UPHILL_FACTOR = 1.25
BUILDING_ENTRY_TRANSITION_PENALTY = 1.5
STAIR_TYPES = frozenset({"STAIRS_UP", "STAIRS_DOWN"})


@dataclass(frozen=True, slots=True)
class CostPolicy:
    mode: str = "FASTEST"
    avoid_road: bool = False
    avoid_stairs: bool = False
    allow_shortcuts: bool = True

    def edge_cost(
        self, graph: CampusGraph, edge: GraphEdge, prev_floor: int | None
    ) -> float | None:
        if self.avoid_stairs and edge.edge_type in STAIR_TYPES:
            return None
        if not self.allow_shortcuts and edge.is_shortcut:
            return None

        if self.mode == "FASTEST":
            cost = edge.seconds
        else:
            cost = edge.kcal
            if edge.edge_type == "STAIRS_UP":
                cost *= EASIEST_STAIR_UP_FACTOR
            elif edge.edge_type == "UPHILL":
                cost *= EASIEST_UPHILL_FACTOR

        if self.avoid_road and edge.is_road:
            cost *= ROAD_PENALTY

        # 실외에서 건물로 잠깐 들어갔다 바로 나오는 비현실적 경로를 줄이기 위한 미세 전이 비용
        if prev_floor == 0:
            to_node = graph.nodes[edge.to_node_id]
            if to_node.floor != 0 and not to_node.is_hub and self.mode == "FASTEST":
                cost += BUILDING_ENTRY_TRANSITION_PENALTY

        return cost


def find_shortest_edges(
    graph: CampusGraph,
    start_node_id: int,
    goal_node_id: int,
    policy: CostPolicy,
) -> list[GraphEdge] | None:
    """시작 노드에서 도착 노드까지 최적 간선 리스트를 반환한다. 경로가 없으면 None."""
    if start_node_id not in graph.nodes or goal_node_id not in graph.nodes:
        return None
    if start_node_id == goal_node_id:
        return []

    best_cost: dict[int, float] = {start_node_id: 0.0}
    came_via: dict[int, GraphEdge] = {}
    pq: list[tuple[float, int]] = [(0.0, start_node_id)]

    while pq:
        cost_so_far, u_id = heapq.heappop(pq)
        if u_id == goal_node_id:
            break
        if cost_so_far > best_cost.get(u_id, math.inf):
            continue

        u_node = graph.nodes[u_id]
        prev_floor = None if u_node.is_hub else u_node.floor

        for edge in graph.outgoing.get(u_id, ()):
            v_id = edge.to_node_id
            v_node = graph.nodes[v_id]
            # 건물/층 대표 허브 노드는 출발점 또는 최종 도착점일 때만 통과 가능
            if v_node.is_hub and v_id != goal_node_id:
                continue

            step_cost = policy.edge_cost(graph, edge, prev_floor)
            if step_cost is None:
                continue

            next_cost = cost_so_far + step_cost
            if next_cost < best_cost.get(v_id, math.inf):
                best_cost[v_id] = next_cost
                came_via[v_id] = edge
                heapq.heappush(pq, (next_cost, v_id))

    if goal_node_id not in best_cost:
        return None

    path: list[GraphEdge] = []
    cursor = goal_node_id
    while cursor != start_node_id:
        edge = came_via[cursor]
        path.append(edge)
        cursor = edge.from_node_id
    path.reverse()
    return path

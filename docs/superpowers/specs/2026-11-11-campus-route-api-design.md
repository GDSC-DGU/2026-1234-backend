# 캠퍼스 지름길 길안내 백엔드 설계

- 작성일: 2026-11-11 (최종 수정 2026-11-12)
- 범위: 백엔드(FastAPI) 구현 설계: 데이터 모델, 데이터 변환, 경로 계산, 에러 처리, 테스트
- 상태: 초안 (팀 검토 전)
- **기준 문서: 「동국대 웹 길안내 API 명세서」 v1 초안 0.2** (이하 "API 명세서")
- 참고 문서: 「동국대 웹 길안내 서비스 기획」(이하 "기획 문서"), 「3D 캠퍼스 지도 준비 자료」(이하 "3D 자료")

---

## 0. 이 문서와 API 명세서의 관계

- **API 명세서가 프론트와 백엔드의 약속이다.** 엔드포인트, 요청·응답 필드, 에러 코드는 API 명세서를 따른다.
- 이 문서는 API 명세서를 **FastAPI로 어떻게 구현할지**를 정한다.
- 서비스의 핵심인 **지름길 안내**를 위해 API 명세서에 필드 몇 개를 추가하자고 제안한다(9장). API 명세서 규칙상 필드 추가는 하위 호환이라 공지만 하면 된다. 반영 전까지는 API 명세서의 기존 필드만 구현해도 프론트는 정상 동작한다.
- API 명세서는 지금 저장소 밖에 있다. 저장소 `docs/`로 옮겨서 함께 관리하는 것을 제안한다.

---

## 1. 배경과 목표

기존 지도 앱은 GPS 기준의 바깥 길만 안내한다. 그래서 학교 안에서 건물과 건물을 잇는 지름길(구름다리, 건물 관통, 건물 사이 외부 계단 등)을 알려 주지 못한다.
이 서비스는 바깥 길과 **학교 사람만 아는 지름길**을 함께 써서 **강의실에서 강의실까지** 가장 빠른 길을 안내한다. 신입생이 학교 길을 빨리 익히는 것이 목적이다.

- 1차(v1): 웹에서 2D 지도 이미지(`du.png`) 위에 경로를 그린다. 프론트 후보는 React + Leaflet(`CRS.Simple`)이다.
- 2차(v2): 같은 경로 응답에 높이 `z`만 더해서 3D 지도(Three.js 후보)에 그린다. 경로 API를 따로 만들지 않는다.

### 성공 기준

- API 명세서 v1의 엔드포인트가 명세대로 동작한다. 프론트는 명세서 예시 JSON으로 만든 목 데이터를 실제 API로 바꾸기만 하면 된다.
- 경로 응답에서 **어느 구간이 지름길인지**, 일반 길보다 **얼마나 빠른지**를 알 수 있다 (9장 제안 반영 시).
- 백엔드 2명이 도메인 단위로 나눠 충돌 없이 구현할 수 있다.

---

## 2. 결정 사항

| 항목 | 결정 |
|---|---|
| 프레임워크 | **FastAPI** + Pydantic v2 + SQLAlchemy 2.0(async) + Alembic + PostgreSQL (CLAUDE.md 스택) |
| 원본 데이터 | Dubeogi 레포(`ReturnRudi/Dubeogi`)의 그래프·건물 정보를 변환해서 쓴다 (5장) |
| 라이선스 | 원본 레포에 LICENSE가 없다. **팀 결정: 개발은 진행하고, 외부 배포(학생 대상 공개)는 원작자 허락을 받은 뒤에 한다.** 그 전까지는 로컬과 팀 내부에서만 테스트한다 |
| 좌표 | 캠퍼스 지도 이미지 `du.png`(3000×5333)의 **픽셀 좌표** `x`, `y`. 원점은 왼쪽 위 |
| 층 | 정수. `0` = 실외, `1, 2, 3…` = 지상층, `-1` = 지하 1층 |
| 출발지·도착지 | 장소(`placeId`). 현재 위치는 사용자가 장소를 검색하거나 지도에서 찍어서 고른다(`/places/nearest`). GPS는 쓰지 않는다 |
| 경로 요청 | `POST /api/v1/routes` (옵션을 body로 받는다) |
| 필드 이름 | API는 **camelCase**, 파이썬 코드는 snake_case. Pydantic `alias_generator`로 변환한다 |
| 목록 응답 | `{ "items": [...] }` |
| 인증 | 없음 |
| 시간대(건물 개방 시간) | 경로 계산에 반영하지 않는다 |
| 경로 계산 | 메모리 그래프에서 다익스트라. `FASTEST`는 시간, `EASIEST`는 칼로리를 최소화 |

### 단계별 범위

| 단계 | 내용 | 이번 범위 |
|---|---|---|
| v1 | API 명세서 1~7장 (`/map`, `/places`, `/places/nearest`, `/routes`, `/buildings`) | **구현** |
| v1 | `segments` (지도에 그릴 선), `steps` (텍스트 안내, 템플릿 문장) | **구현** |
| v1 | `mode` (`FASTEST`/`EASIEST`), `avoidRoad` | **구현**. 데이터에 시간·칼로리·차도 여부가 이미 있다 |
| v1 | `avoidStairs` | 선택 구현 (API 명세서 11장 미정 사항). 간선 종류로 거르기만 하면 되므로 구조는 준비한다 |
| 제안 | 지름길 표시(`isShortcut`), 일반 경로 비교(`compare`, `savedSeconds`) | 9장. 팀 합의 후 구현 |
| v2 | 3D (`/map3d`, `/buildings3d`, 좌표 `z`) | 이번 범위 아님. API 명세서 8장 |

---

## 3. 도메인 구성

CLAUDE.md의 도메인 단위 구조(`router → service → repository`)를 따른다.

| 도메인 (`app/domains/`) | 엔드포인트 | 테이블 |
|---|---|---|
| `maps` | `GET /map` | 없음 (설정값) |
| `buildings` | `GET /buildings`, `GET /buildings/{buildingId}` | `building`, `building_floor`, `facility` |
| `places` | `GET /places`, `GET /places/nearest` | `place` |
| `routes` | `POST /routes` | `node`, `edge` |

- 백엔드 2명은 `maps` + `buildings` + `places`와 `routes`로 나눠 작업한다.
- `/map`은 CLAUDE.md의 "복수형 리소스" 규칙의 예외다. 지도는 하나뿐인 리소스이고, API 명세서가 이 경로로 정했다.

---

## 4. 데이터 모델

### 4.1 building (건물)

| 컬럼 | 타입 | 설명 |
|---|---|---|
| `id` | int PK | |
| `name` | str, unique | 예: 신공학관, 정보문화관p |
| `aliases` | str 배열 | 예: `["신공"]` |
| `position_x`, `position_y` | float | 지도 라벨 위치 |
| `thumbnail_url`, `photo_url` | str, nullable | 정적 이미지 주소 |
| `phone`, `operating_hours` | str, nullable | |
| `hub_node_id` | FK → node, nullable | 건물을 출발지·도착지로 고를 때 쓰는 대표 노드 (5.3) |

### 4.2 building_floor (층)

| 컬럼 | 타입 | 설명 |
|---|---|---|
| `building_id` | FK → building | |
| `floor` | int | `-1`, `1`, `2` … |
| `label` | str | `B1`, `1F` … |
| `floor_image_url` | str, nullable | 층 단면도. 없으면 `null` |

`(building_id, floor)`가 PK다.

### 4.3 facility (편의시설)

| 컬럼 | 타입 | 설명 |
|---|---|---|
| `id` | int PK | |
| `building_id` | FK → building | |
| `type` | enum `VENDING` / `PRINTER` / `ATM` / `STORE` / `CAFE` / `LOUNGE` / `SHOWER` / `ETC` | |
| `name` | str | 예: 프린터 |
| `floor_description` | str | 예: `2층, 3층` |
| `map_x`, `map_y` | float, nullable | 지도 위 아이콘 위치. 원본 `facility_offsets.dart` |

### 4.4 place (장소)

| 컬럼 | 타입 | 설명 |
|---|---|---|
| `id` | int PK | |
| `name` | str | 예: 신공학관 4142호, 팔정도 |
| `category` | enum `BUILDING` / `ENTRANCE` / `CLASSROOM` / `LIBRARY` / `CAFETERIA` / `FACILITY` / `LANDMARK` | API 명세서 `PlaceCategory` |
| `aliases` | str 배열 | |
| `building_id` | FK, nullable | 실외 장소면 `null` |
| `floor` | int | `0` = 실외 |
| `x`, `y` | float | 지도 픽셀 좌표 |
| `node_id` | FK → node | 경로가 출발·도착하는 노드. 강의실은 가장 가까운 그래프 노드 |
| `hint` | str, nullable | 노드에서 강의실 문까지의 마지막 구간 설명. 예: `엘리베이터에서 내려 오른쪽 복도 끝`. `ARRIVE` 안내 문장에 쓴다 |

### 4.5 node (길 그래프의 지점)

| 컬럼 | 타입 | 설명 |
|---|---|---|
| `id` | int PK | |
| `source_name` | str, unique | 원본 데이터의 노드 이름. 예: `신공 9층 입구`. 변환과 디버깅에 쓴다 |
| `x`, `y` | float | 지도 픽셀 좌표 |
| `floor` | int | `0` = 실외 |
| `building_id` | FK, nullable | 실외 노드는 `null` |
| `show_detail` | bool | 원본의 `showDetail`. 안내 단계(`steps`)에 이름을 보여 줄 만한 지점인지 |
| `is_hub` | bool | 건물 대표 노드인지 (5.3) |

### 4.6 edge (길)

원본 데이터처럼 **방향이 있는 간선**이다. 양방향 길은 간선 두 개로 저장한다.

| 컬럼 | 타입 | 설명 |
|---|---|---|
| `id` | int PK | |
| `from_node_id`, `to_node_id` | FK → node | |
| `seconds` | float | 소요 시간. 원본 `sec_weight` |
| `kcal` | float | 소모 칼로리. 원본 `kcal_weight` |
| `type` | enum `FLAT` / `STAIRS_UP` / `STAIRS_DOWN` / `UPHILL` / `DOWNHILL` / `ELEVATOR` | API 명세서 `EdgeType` |
| `is_road` | bool | 차도 구간. 원본 `isRoad` |
| `is_shortcut` | bool, 기본 `false` | **일반 지도 앱이 안내하지 않는 길.** 원본에는 없고 팀이 직접 표시한다 (5.4) |
| `name` | str, nullable | 이름 있는 길. 예: 경영관-문화관 구름다리 |
| `enabled` | bool, 기본 `true` | `false`이면 경로 계산에서 뺀다. 공사·폐쇄 구간 차단용 |

---

## 5. 원본 데이터 변환

### 5.1 원본 구조 (Dubeogi)

- 2023 동국대 캡스톤 Flutter 앱이다. 그래프는 `lib/save/save.dart`(약 7,400줄) 안에 `addEdge(...)` 호출 약 2,180개로 **Dart 코드에 직접** 적혀 있다. 노드는 약 750개다.
- 간선 종류 분포: 평지 1,805 / 계단위 112 / 계단아래 112 / 엘베 64 / 오르막 45 / 내리막 45
- `addEdge(name1, name2, sec, kcal, type, isRoad, {node1X, node1Y, isInside1, building1, showRoute1, node2X, ...})`. 노드 좌표·층·건물은 그 노드가 **처음 나올 때만** 적혀 있다.
- 방향 그래프다. 오르막과 내리막의 가중치가 달라서 A→B와 B→A를 따로 적는다.
- 건물 정보(전화번호, 운영 시간, 편의시설)는 `lib/save/building_info.dart`, 편의시설 아이콘 좌표는 `lib/components/facility_offsets.dart`, 층 단면도 34장은 `assets/images/floor/`, 건물 사진은 `assets/images/infophoto/`에 있다.
- 2023년 기준 데이터다. 그 뒤 신축·리모델링·출입구 변경은 현장에서 확인해야 한다.
- 건물 라벨 위치는 이미지 파일 이름에 있다. 예: `신공학관(482,2525).png`

### 5.2 변환 흐름

```
Dubeogi 원본 (save.dart, building_info.dart, 이미지 파일명)
   │  scripts/import_dubeogi.py   ← 한 번 실행하는 변환 스크립트
   ▼
seeds/dubeogi/*.json             ← 변환된 시드 (nodes, edges, buildings, floors, facilities)
seeds/manual/*.json              ← 팀이 직접 만드는 데이터 (강의실, 지름길 표시, 별칭)
   │  시드 적재 명령 (검사 후 DB에 넣음, 5.5)
   ▼
PostgreSQL
```

- 변환 스크립트는 `addEdge(...)` 호출을 파싱한다. 위치 인자 6개와 이름 인자를 읽고, 노드 이름별로 처음 나온 좌표·층·건물을 기록한다.
- 변환 결과를 검증한다: 노드·간선 수(약 750 / 약 2,180), 좌표가 빠진 노드, 다른 노드와 이어지지 않은 노드, 반대 방향 간선이 빠진 길
- `building_info.dart`와 `facility_offsets.dart`는 건물·편의시설 시드로 바꾼다.
- 원본 타입 매핑: `평지`→`FLAT`, `계단위`→`STAIRS_UP`, `계단아래`→`STAIRS_DOWN`, `오르막`→`UPHILL`, `내리막`→`DOWNHILL`, `엘베`→`ELEVATOR`
- 원본 층 값(`isInside`)은 그대로 `floor`로 쓴다. 원본 건물 이름 `실외`는 `building_id = null`로 바꾼다.
- 원본의 `initRoadGraph()`에 있는 차도 간선 시간 `÷ 6` 처리는 **가져오지 않는다.** 이유가 적혀 있지 않고, `avoidRoad`는 간선을 거르는 것으로 충분하다.
- 정적 이미지는 **영문 파일 이름**으로 바꿔서 제공한다. 예: `신공학관4.png` → `floor/shingong_4.png`. 한글 URL의 인코딩 문제를 피하려는 것이다. 건물 이름과 영문 이름의 대응표는 `seeds/manual/building_slugs.json`에 둔다.
- 이 저장소가 공개(public) 저장소라면, 원작자 허락 전까지 `seeds/dubeogi/`와 원본 이미지를 커밋하지 않는다(`.gitignore`에 추가). 저장소에 올리는 것도 배포에 해당하기 때문이다. 이 경우 각자 변환 스크립트를 실행해서 시드를 만든다. 비공개 저장소라면 팀 결정(외부 배포만 허락 후)에 따라 커밋해도 된다.

### 5.3 건물 대표 노드 (hub)

- 원본에는 `신공학관`처럼 건물 이름을 가진 대표 노드가 있다. 이 노드와 입구 사이 간선의 가중치는 **100000**으로, 경로가 대표 노드를 지나가지 못하게 막는 장치로 보인다.
- 변환할 때 이런 노드를 `is_hub = true`로 표시하고, 연결 간선의 `seconds`, `kcal`을 **0**으로 바꾼다.
- 경로 계산에서 **hub 노드는 출발점이나 도착점일 때만** 지날 수 있다. 그 밖의 경우에는 hub 노드로 들어가지 않는다. 이렇게 하면 "건물까지 안내"가 가장 가까운 입구로 자연스럽게 이어지고, 100000이 소요 시간에 더해지지도 않는다.
- `BUILDING` 장소의 `node_id`는 그 건물의 hub 노드다.

### 5.4 팀이 직접 만드는 데이터 (`seeds/manual/`)

| 파일 | 내용 |
|---|---|
| `classrooms.json` | 강의실 장소. 원본 노드는 입구·계단·엘리베이터·층 단위까지만 있고 강의실은 없다. 강의실마다 이름, 건물, 층, 좌표, **연결할 노드(`source_name`)**, `hint`를 적는다. 우선순위 건물부터 채우고, 그 전에는 "건물 + 층" 단위로 안내한다 |
| `shortcuts.json` | 지름길로 표시할 간선 목록. `[from_source_name, to_source_name, name?]`. 적재할 때 해당하는 양방향 간선 둘 다 `is_shortcut = true`로 바꾼다. 예: 경영관↔문화관 구름다리, 문화관↔학술관 구름다리, 건물 사이 외부 계단 |
| `aliases.json` | 건물·장소 별칭. 예: 신공학관 → `["신공"]` |
| `landmarks.json` | 원본의 정문, 후문, 각 방향 입구 등을 `LANDMARK`, `ENTRANCE` 장소로 등록 |
| `building_slugs.json` | 건물 이름 → 영문 이미지 파일 이름 |

### 5.5 시드 적재 시 검사

다음 중 하나라도 실패하면 적재를 중단하고 원인을 출력한다.

- 모든 간선의 양 끝 노드가 존재하는지
- 모든 장소의 `node_id`가 존재하는지
- `shortcuts.json`의 모든 항목이 실제 간선과 맞는지
- **모든 장소끼리 경로가 있는지** (그래프 연결성). 경로가 없는 장소 목록을 출력한다

---

## 6. API 구현

API 명세서의 요청·응답 형식을 그대로 따른다. 이 장은 백엔드 쪽 구현 방법만 적는다.

### 6.1 공통

- Base URL은 `/api/v1`이다. 로컬 개발 서버는 FastAPI 기본값인 `http://127.0.0.1:8000`이다. API 명세서의 `8080`은 `8000`으로 바꾸자고 제안한다(9장).
- 모든 요청·응답 스키마는 공용 베이스 모델을 상속한다.
  ```python
  class CamelModel(BaseModel):
      model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)
  ```
  FastAPI는 `response_model`을 alias 기준으로 내보내므로 응답은 camelCase가 된다.
- 목록 응답은 제네릭 모델 `ItemsResponse[T]`(`items: list[T]`)로 감싼다.
- 모든 엔드포인트에 `response_model`, `status_code`, `tags`를 지정한다.
- 정적 이미지(`floorImageUrl`, `thumbnailUrl`, `photoUrl`, 지도 이미지)를 어디서 제공할지는 미정이다(API 명세서 11장). 결정 전까지는 FastAPI `StaticFiles`로 `/static`에 마운트하고, URL 접두어는 설정값으로 둔다.

### 6.2 `GET /map` (maps)

- DB를 쓰지 않는다. `imageUrl`, `width`, `height`, `defaultCenter`, `minZoom`, `maxZoom`을 `app/core/config.py` 설정값에서 읽는다.

### 6.3 `GET /places` (places)

- `q`를 장소 이름, 별칭, 건물 이름에서 찾는다 (PostgreSQL `ILIKE`).
- 공백으로 나눈 단어가 모두 들어 있어야 한다. 예: `신공 41` → 건물 별칭 `신공`과 이름의 `41`이 모두 맞는 장소
- 정렬: 이름 완전 일치 → 접두어 일치 → 부분 일치 → 이름순
- `limit` 기본 10, 최대 30. 결과가 없으면 `{"items": []}`
- 초성 검색은 하지 않는다 (API 명세서 11장 미정 사항).

### 6.4 `GET /places/nearest` (places)

- 같은 `floor`(기본 `0`)의 장소 중 `(x, y)`와 픽셀 거리가 가장 가까운 장소를 돌려준다. 장소가 수천 개 이하라서 메모리에서 전부 비교한다.
- 그 층에 장소가 하나도 없으면 `404 PLACE_NOT_FOUND`.

### 6.5 `GET /buildings`, `GET /buildings/{buildingId}` (buildings)

- 4.1~4.3 테이블을 API 명세서 7장 형식으로 돌려준다. 없는 건물이면 `404 BUILDING_NOT_FOUND`.

### 6.6 `POST /routes` (routes)

#### 그래프

- 서버가 시작할 때 node와 edge 전체를 메모리에 올린다. `enabled = false`인 간선은 올리지 않는다. 실패하면 서버를 띄우지 않는다 (fail fast).
- **인접 리스트 + 우선순위 큐(`heapq`)**로 저장한다. 원본 Dijkstra는 노드마다 전체 간선을 훑어서 O(V·E)였다.
- pgRouting(SQL 안에서 계산)은 쓰지 않는다. 노드 750개, 간선 2,200개 규모라 메모리 계산이 수 ms 안에 끝난다.
- 시드를 다시 적재하면 서버를 재시작해서 반영한다.

#### 경로 계산

1. `from.placeId`, `to.placeId`로 장소를 찾고 각 장소의 `node_id`를 시작·끝 노드로 쓴다.
2. 옵션에 따라 간선을 거른다.
   - `avoidRoad = true` → `is_road` 간선 제외
   - `avoidStairs = true` → `STAIRS_UP`, `STAIRS_DOWN` 간선 제외
3. 가중치를 고른다. `FASTEST` → `seconds`, `EASIEST` → `kcal`
4. 다익스트라로 가장 작은 경로를 찾는다. hub 노드는 시작·끝일 때만 지난다 (5.3).
5. 찾은 경로로 `summary`, `segments`, `steps`를 만든다.

#### summary

| 필드 | 계산 |
|---|---|
| `totalSeconds` | 경로 간선 `seconds` 합 (반올림한 정수) |
| `totalKcal` | 경로 간선 `kcal` 합 (소수 첫째 자리) |
| `floorChanges` | 경로를 따라가며 실내 층(`floor ≠ 0`)이 바뀐 횟수. 실내↔실외 이동은 세지 않는다 |
| `usesRoad` | `is_road` 간선이 하나라도 있으면 `true` |

#### segments (지도에 그릴 선)

- 경로의 연속된 노드를 묶는다. 다음 중 하나라도 바뀌면 새 segment를 시작한다.
  - 실내/실외 (`floor == 0` 여부)
  - 건물
  - 층
  - 지름길 여부 (9장 제안이 반영되면)
- 이웃한 segment는 경계 노드를 함께 가진다. 앞 segment의 마지막 점과 다음 segment의 첫 점이 같다.
- `floorImageUrl`은 `building_floor`에서 가져온다. 실외이거나 단면도가 없으면 `null`.

#### steps (텍스트 안내)

경로를 따라가며 아래 규칙으로 단계를 만든다. 문장은 템플릿으로 만든다.

| action | 언제 | 문장 예시 |
|---|---|---|
| `START` | 처음 | `팔정도에서 출발합니다` |
| `WALK` | `FLAT` 간선이 이어지는 구간 | `신공학관 방향으로 약 70초 이동` |
| `UPHILL`, `DOWNHILL` | 오르막·내리막 간선이 이어지는 구간 | `오르막길을 따라 이동` |
| `STAIRS_UP`, `STAIRS_DOWN` | 계단 간선이 이어지는 구간 | `계단으로 3층까지 올라가세요` |
| `ELEVATOR` | 엘리베이터 간선 | `엘리베이터를 타고 4층으로 이동` |
| `ENTER_BUILDING` | 실외 → 실내 | `신공학관 1층으로 들어가세요` |
| `EXIT_BUILDING` | 실내 → 실외 | `신공학관 9층 입구로 나가세요` |
| `ARRIVE` | 마지막 | `도착: 엘리베이터에서 내려 오른쪽 복도 끝` (도착 장소의 `hint`. 없으면 `도착: 신공학관 4142호`) |

- 같은 종류의 간선이 이어지면 단계 하나로 합친다.
- 문장에 넣을 지점 이름은 `show_detail = true`인 노드의 `source_name`을 쓴다. 해당 노드가 없으면 건물 이름과 층을 쓴다.
- 원본의 경로 상세 안내 로직(`detail_list.dart`, `algo_value.dart`)을 참고한다.
- `seconds`는 그 단계에 속한 간선의 `seconds` 합이다. `START`, `ARRIVE`는 `null`이다 (9장 제안).
- `position`은 단계가 시작하는 지점, `segmentIndex`는 그 지점이 속한 segment다.

---

## 7. 에러 처리

API 명세서 1.5의 형식과 코드를 따른다.

```json
{ "error": { "code": "PLACE_NOT_FOUND", "message": "존재하지 않는 장소입니다. (placeId=999)" } }
```

| HTTP | code | 백엔드에서 내는 경우 |
|---|---|---|
| 400 | `VALIDATION_ERROR` | 요청 형식 오류. FastAPI 기본 응답(422)을 **400과 이 형식으로 바꾸는** 핸들러를 등록한다 |
| 400 | `SAME_PLACE` | `from.placeId == to.placeId` |
| 404 | `PLACE_NOT_FOUND` | 없는 장소 ID. `/places/nearest`에서 그 층에 장소가 없을 때 |
| 404 | `BUILDING_NOT_FOUND` | 없는 건물 ID |
| 422 | `NO_ROUTE` | 옵션 때문에 경로가 없을 때. 옵션 없이도 경로가 없으면(데이터 누락) 같은 코드를 쓰고 서버 로그에 경고를 남긴다 |
| 500 | `INTERNAL_ERROR` | 예상하지 못한 오류. 스택 트레이스는 로그에만 남긴다 |

- `message`는 디버깅용이다. 사용자에게 보여 줄 문구는 프론트가 `code`로 정한다.
- 구현: `app/common/exceptions.py`에 `AppException(status_code, code, message)`와 하위 예외를 두고, 핸들러는 `app/main.py`에 등록한다. 두 파일은 팀 공용 파일이므로 구현 전에 팀원에게 알린다.

---

## 8. 테스트

### 8.1 미니 캠퍼스 (테스트용 자체 데이터)

원본 데이터와 별개로, 테스트용 작은 그래프를 직접 만든다. 원본 데이터 라이선스와 무관하게 커밋할 수 있다.

- 건물 2~3개, 층 이동(계단·엘리베이터), 실외 오르막, 차도 구간, hub 노드
- 지름길(구름다리 1개, 외부 계단 1개)과, 같은 목적지로 가는 더 오래 걸리는 일반 길

### 8.2 변환 스크립트 테스트

- 샘플 `addEdge(...)` 문자열 몇 줄로 노드·간선이 맞게 나오는지 (처음 나온 좌표 기록, 타입 매핑, `실외` → `null`)
- hub 노드 표시와 가중치 0 변환

### 8.3 경로 계산 단위 테스트 (DB 없이)

- `FASTEST`와 `EASIEST`가 각각 시간·칼로리 기준으로 다른 경로를 고르는 경우
- `avoidRoad`, `avoidStairs`로 간선이 빠지는지, 빠져서 경로가 없으면 `NO_ROUTE`
- hub 노드를 중간에 지나가지 않는지, 건물을 목적지로 하면 가장 가까운 입구로 가는지
- 지름길이 더 빠르면 지름길을 고르는지
- `summary` 계산 (`floorChanges`, `usesRoad`)
- segment 나누기 규칙과 경계 노드 공유
- steps 생성 규칙 (연속 간선 합치기, 건물 출입, 엘리베이터)

### 8.4 시드 검증 테스트

- 없는 노드를 가리키는 간선, 없는 노드를 가리키는 장소, 맞지 않는 `shortcuts.json` 항목, 경로가 없는 장소가 있을 때 각각 적재가 실패하는지

### 8.5 API 테스트 (`httpx.AsyncClient` + 테스트용 PostgreSQL)

- 엔드포인트별 정상 응답이 **API 명세서 예시와 같은 모양**인지 (camelCase, `items` 감싸기)
- 에러 코드별 상태 코드와 형식. 특히 FastAPI 기본 422가 `400 VALIDATION_ERROR`로 바뀌는지
- 장소 검색 정렬 순서, 여러 단어 검색, 결과 없음
- docker compose의 PostgreSQL에 테스트 DB를 따로 두고 테스트마다 롤백한다.

### 8.6 원본 앱과 결과 비교

- 실제 데이터를 적재한 뒤, 같은 출발지·도착지·옵션으로 원본 앱(Dubeogi)과 경로를 비교한다. 포팅한 다익스트라와 데이터 변환이 맞는지 확인하는 용도다.

### 8.7 수동 확인

- 알려진 지름길 루트 몇 개가 지름길로 안내되는지 직접 확인한다.

---

## 9. API 명세서에 반영 요청할 변경 (제안)

API 명세서 9장 규칙에 따라 **필드 추가**는 공지 후 반영하고, **변경**은 팀원과 협의한다.

### 9.1 지름길 (필드 추가, 하위 호환)

| 위치 | 필드 | 타입 | 설명 |
|---|---|---|---|
| 요청 `options` | `compare` | boolean, 기본 `false` | `true`이면 지름길을 쓰지 않는 일반 경로도 계산한다 |
| 응답 `summary` | `usesShortcut` | boolean | 경로에 지름길이 있는지 |
| 응답 `summary` | `savedSeconds` | number \| null | 일반 경로보다 줄어든 시간. `compare = false`이거나 일반 경로가 없으면 `null` |
| 응답 `segments[]` | `isShortcut` | boolean | 지름길 구간인지. 프론트가 다른 색으로 강조한다 |
| 응답 `segments[]` | `name` | string \| null | 이름 있는 지름길. 예: `경영관-문화관 구름다리` |

- 일반 경로는 `is_shortcut` 간선을 모두 빼고 같은 옵션으로 계산한 경로다. 일반 경로가 없어도(지름길로만 갈 수 있음) 에러가 아니다.
- segment는 지름길 여부가 바뀔 때도 끊는다. 기존 프론트는 segment가 더 잘게 나뉠 뿐 정상 동작한다.

### 9.2 정리 (변경, 협의 필요)

- `steps[].seconds`: 모든 단계에 두고, `START`·`ARRIVE`는 `null`로 통일한다. 지금 명세서 예시는 일부 단계에만 있다.
- Base URL 포트: `8080` → `8000` (FastAPI 기본값)
- 정적 이미지 URL은 영문 파일 이름을 쓴다. 예: `/static/floor/shingong_4.png`

---

## 10. 확인이 필요한 것

- **Dubeogi 원작자 허락.** 외부 배포 전에 받아야 한다(팀 결정). 연락 담당을 정해야 하고, 허락을 요청할 때 3D 변환 활용(외곽선 추출 등 2차 저작물)도 함께 언급한다. 이 저장소가 공개 저장소인지도 확인한다(5.2).
- **MVP 목적지 범위.** 건물·층 단위만 할지, 일부 건물은 강의실까지 할지. 강의실 데이터(목록, 가장 가까운 노드, `hint`)를 누가 어떻게 조사할지도 정해야 한다.
- **데이터 노후화.** 2023년 데이터라서 신축·리모델링·출입구 변경을 현장에서 확인해야 한다.
- **지름길 목록.** `shortcuts.json`에 넣을 간선을 팀이 정해야 한다.
- `avoidStairs`를 v1에 넣을지 (API 명세서 11장)
- 정적 이미지 제공 위치 (API 명세서 11장)
- 9장 제안을 프론트·백엔드 팀원과 합의
- v2(3D): 축척 약 0.249 m/px는 원본 `gpsToPixel`의 위경도 범위로 계산한 근사값이다. 안내도 그림이라 구역마다 축척이 다를 수 있으니, 3D 자료 대로 실측 2곳 이상으로 검증한다. 노드 높이 `z`는 v2에서 `node`에 nullable 컬럼으로 추가한다.

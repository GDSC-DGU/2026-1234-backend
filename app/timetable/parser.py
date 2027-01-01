"""엑셀 시간표를 복사해 붙여넣은 글자를 수업 목록으로 바꾼다.

엑셀 받는 곳: nDRIMS → 수업/강의평가 → 개인강의 시간표조회 → 톱니바퀴(설정) → 엑셀 다운로드.
이 시간표 엑셀(격자형)을 드래그·복사하면 이런 글자가 된다.
- 칸은 탭으로 나뉘고, 줄바꿈이 있는 칸은 따옴표로 감싸진다 (엑셀 기본 복사 형식).
- 첫 열은 30분 단위 시간(`10:30-11:00`), 나머지 열은 요일이다.
- 수업 칸은 `1주차~15주차` / `과목명` / `강의실` 3줄이고, 수업 시간 동안 칸마다 반복된다.
- 한 칸에 수업이 둘 있으면 3줄 묶음이 이어진다.

요일 머리글(월, 화, ...)이 있으면 그것을 따르고, 없으면 월요일부터 차례로 본다.
같은 요일에 이어지는 같은 수업 칸은 하나로 합친다.

같은 화면의 '수강신청목록' 엑셀(목록형)도 읽는다. 한 줄이 수업 하나다.
- 번호 / 학수번호 / 교과목명 / 분반 / 이수구분 / 영역 / 학점 / 강의시간 / 강의실 / 교수 / 캠퍼스
- 강의시간 칸: `월 9교시(17:00) ~ 10교시(18:25), 수 9.5교시(17:30) ~ 10.5교시(18:50)`,
  `화, 목 5교시(13:00) ~ 6교시(14:30)`. 괄호 안 시각을 시작·끝 시각으로 쓴다.
- 강의실은 머리글의 '강의실' 열, 머리글이 없으면 강의시간 바로 다음 칸이다.
글자 안에 이런 강의시간 칸이나 강의시간 열이 있는 머리글이 있으면 목록형, 없으면 격자형으로 본다.
"""

import csv
import io
import re
from dataclasses import dataclass, field

from app.common.time import DAY_KO, DAYS

DAY_BY_KOREAN = {korean: day for day, korean in DAY_KO.items()}

TIME_RANGE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*[-~]\s*(\d{1,2}):(\d{2})\s*$")
WEEKS = re.compile(r"^\d+\s*주차\s*[~-]\s*\d+\s*주차$")
# 5145(신공학관(기숙사) 401-5145 강의실) → 호실 5145, 안쪽 "신공학관(기숙사) 401-5145 강의실"
ROOM = re.compile(r"^(?P<number>[^()\s]+)\s*\((?P<inner>.*)\)$")
# building은 공백이 아닌 글자로 끝낸다 (`.+?\s+`는 긴 공백에서 시간이 길이의 제곱으로 늘어난다)
ROOM_INNER = re.compile(r"^(?P<building>.*?\S)\s+\d+-\S+(?:\s+(?P<description>.+))?$")
# 수강신청목록의 강의시간: 화, 목 5교시(13:00) ~ 6교시(14:30)
# 요일은 많아야 7개라 반복을 묶어 둔다 (`월,월,월…`이 길게 이어져도 느려지지 않게)
PERIOD_TIME = re.compile(
    r"(?P<days>[월화수목금토일](?:\s*,\s*[월화수목금토일]){0,6})\s*"
    r"\d+(?:\.\d+)?\s*교시\s*\(\s*(?P<sh>\d{1,2}):(?P<sm>\d{2})\s*\)\s*[~-]\s*"
    r"\d+(?:\.\d+)?\s*교시\s*\(\s*(?P<eh>\d{1,2}):(?P<em>\d{2})\s*\)"
)
SECTION = re.compile(r"^\d{2,3}$")  # 분반: 01
NUMBER = re.compile(r"^[\d.]+$")
HANGUL = re.compile(r"[가-힣]")
# 학수번호처럼 보이는 칸: 영문·숫자만, 공백 없음 (예: CSC4004, csc, RGC1001-01)
CODE_LIKE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{1,14}$")
NAME_HEADERS = frozenset({"교과목명", "과목명", "교과목"})
TIME_HEADERS = frozenset({"강의시간", "수업시간"})
ROOM_HEADERS = frozenset({"강의실"})
# 수강신청목록 머리글에 나오는 단어. 한 줄에 두 개 이상 있어야 머리글로 본다.
HEADER_WORDS = (
    NAME_HEADERS
    | TIME_HEADERS
    | ROOM_HEADERS
    | frozenset(
        {"번호", "학수번호", "분반", "이수구분", "영역", "학점", "교수", "교수명", "캠퍼스"}
    )
)
SUMMARY_WORDS = frozenset({"합계", "총계", "소계"})


@dataclass(frozen=True)
class ParsedCourse:
    name: str
    day: str  # MON ~ SUN
    start_time: str  # HH:MM
    end_time: str  # HH:MM
    weeks: str | None  # 예: 1주차~15주차
    room: str | None  # 강의실 칸 원문
    room_number: str | None  # 예: 5145
    building_name: str | None  # 예: 신공학관 (괄호 설명은 뺀다)
    room_description: str | None  # 예: 컴퓨터AI학부 실습실4


@dataclass
class ParseResult:
    courses: list[ParsedCourse] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class _Entry:
    weeks: str | None = None
    name: str | None = None
    room: str | None = None


def _minutes(hour: str, minute: str) -> int:
    return int(hour) * 60 + int(minute)


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _header_days(row: list[str]) -> list[str] | None:
    """첫 줄이 요일 머리글이면 열 순서대로 요일을 돌려준다."""
    if not row or TIME_RANGE.match(row[0]):
        return None
    days = []
    for cell in row[1:]:
        text = cell.strip()
        day = next((code for ko, code in DAY_BY_KOREAN.items() if text.startswith(ko)), None)
        if day is None and text.upper()[:3] in DAYS:
            day = text.upper()[:3]
        days.append(day or "")
    return days if any(days) else None


def _cell_entries(text: str) -> list[_Entry]:
    """칸 하나를 수업 묶음(주차, 과목명, 강의실)으로 나눈다."""
    entries: list[_Entry] = []
    for line in (raw.strip() for raw in text.splitlines()):
        if not line:
            continue
        if WEEKS.match(line):
            entries.append(_Entry(weeks=line))
            continue
        if not entries or (entries[-1].name and entries[-1].room):
            entries.append(_Entry())
        current = entries[-1]
        if current.name is None:
            current.name = line
        else:
            current.room = line
    return [e for e in entries if e.name]


def parse_room(room: str | None) -> tuple[str | None, str | None, str | None]:
    """강의실 칸에서 (호실, 건물 이름, 설명)을 뽑는다. 형식이 다르면 (None, None, None)."""
    if not room:
        return None, None, None
    match = ROOM.match(room.strip())
    if not match:
        return None, None, None
    inner = ROOM_INNER.match(match["inner"].strip())
    if not inner:
        return match["number"], None, None
    building = re.sub(r"\([^()]*\)", "", inner["building"]).strip() or None
    return match["number"], building, inner["description"]


def parse_pasted_timetable(text: str) -> ParseResult:
    result = ParseResult()
    # (원래 줄 번호, 칸들). 경고의 줄 번호가 엑셀 행 번호와 맞도록 빈 줄을 빼기 전에 센다.
    rows = [
        (line_no, row)
        for line_no, row in enumerate(csv.reader(io.StringIO(text), delimiter="\t"), start=1)
        if any(c.strip() for c in row)
    ]
    if not rows:
        result.warnings.append("붙여넣은 내용이 비어 있습니다.")
        return result

    if _looks_like_course_list(rows):
        _parse_course_list(rows, result)
        if not result.courses and not result.warnings:
            result.warnings.append(
                "수강신청목록에서 수업 시간이 있는 과목을 찾지 못했습니다. "
                "원격수업처럼 시간이 없는 과목은 시간표에 넣지 않습니다."
            )
    else:
        _parse_grid(rows, result)

    result.courses.sort(key=lambda c: (DAYS.index(c.day), c.start_time, c.name))
    if not result.courses and not result.warnings:
        result.warnings.append(
            "수업을 찾지 못했습니다. 시간표 엑셀의 표 부분을 복사했는지 확인해 주세요."
        )
    return result


def _normalize_header(cell: str) -> str:
    return cell.replace(" ", "")


def _header_columns(cells: list[str]) -> dict[str, int] | None:
    """수강신청목록 머리글이면 열 위치({"name", "time", "room"} 중 있는 것)를 돌려준다.

    알려진 머리글 단어가 두 개 이상이고 과목명 머리글이 있어야 머리글로 본다
    (데이터 줄의 `교과목` 같은 값 하나만으로 머리글로 오인하지 않게).
    """
    words = [_normalize_header(c) for c in cells]
    if sum(w in HEADER_WORDS for w in words) < 2:
        return None
    columns: dict[str, int] = {}
    for i, word in enumerate(words):
        for key, names in (("name", NAME_HEADERS), ("time", TIME_HEADERS), ("room", ROOM_HEADERS)):
            if word in names and key not in columns:
                columns[key] = i
    return columns if "name" in columns else None


def _looks_like_course_list(rows: list[tuple[int, list[str]]]) -> bool:
    """강의시간 칸(`월 1교시(09:00) ~ …`)이나 수강신청목록 머리글이 있으면 목록형이다."""
    for _, row in rows:
        if any(PERIOD_TIME.search(cell) for cell in row):
            return True
        columns = _header_columns([c.strip() for c in row])
        if columns is not None and "time" in columns:
            return True
    return False


def _course_name(cells: list[str], time_col: int, name_col: int | None) -> str | None:
    """목록형 한 줄에서 과목명을 찾는다.

    머리글이 있으면 그 열을 쓴다. 없으면 분반(01) 바로 앞 칸, 그다음 한글이 든 칸,
    그다음 학수번호 모양이 아닌 칸 순서로 찾는다 (학수번호를 과목명으로 쓰지 않게).
    """
    if name_col is not None and name_col < len(cells) and cells[name_col]:
        return cells[name_col]
    before = cells[:time_col]
    for i in range(1, len(before)):
        if SECTION.match(before[i]) and before[i - 1] and not NUMBER.match(before[i - 1]):
            if not CODE_LIKE.match(before[i - 1]):
                return before[i - 1]
    candidates = [c for c in before[1:] if c and not NUMBER.match(c)]
    return next(
        (c for c in candidates if HANGUL.search(c)),
        next((c for c in candidates if not CODE_LIKE.match(c)), None),
    )


def _is_course_row(cells: list[str], name_col: int | None) -> bool:
    """시간이 없는 줄이 수업 줄인지 본다. 제목 줄·합계 줄은 수업 줄이 아니다."""
    filled = [c for c in cells if c]
    if len(filled) <= 1 or any(_normalize_header(c) in SUMMARY_WORDS for c in cells):
        return False
    if name_col is not None:
        return name_col < len(cells) and bool(cells[name_col])
    return cells[0].isdigit() or any(SECTION.match(c) for c in cells)


def _leftover_time(cell: str) -> str:
    """강의시간 칸에서 읽은 부분을 빼고 남은 글자. 비어 있지 않으면 일부를 못 읽은 것이다."""
    return PERIOD_TIME.sub("", cell).replace(",", " ").strip()


def _parse_course_list(rows: list[tuple[int, list[str]]], result: ParseResult) -> None:
    """수강신청목록(한 줄 = 수업 하나)을 읽는다."""
    columns: dict[str, int] = {}
    seen_course_row = False
    seen: set[ParsedCourse] = set()
    for line_no, row in rows:
        cells = [cell.strip() for cell in row]
        if not seen_course_row:
            header = _header_columns(cells)
            if header is not None:
                columns = header
                continue
        name_col = columns.get("name")

        time_col = next((i for i, c in enumerate(cells) if PERIOD_TIME.search(c)), None)
        if time_col is None:
            if not _is_course_row(cells, name_col):
                continue  # 제목·합계 줄은 조용히 넘긴다
            seen_course_row = True
            header_time = columns.get("time")
            unreadable = header_time is not None and header_time < len(cells) and cells[header_time]
            reason = "수업 시간을 읽지 못해" if unreadable else "수업 시간이 없어"
            preview = " ".join(filter(None, cells))[:30]
            result.warnings.append(f"{line_no}번째 줄은 {reason} 건너뛰었습니다: {preview!r}")
            continue
        seen_course_row = True

        name = _course_name(cells, time_col, name_col)
        if not name:
            result.warnings.append(f"{line_no}번째 줄의 과목명을 찾지 못해 건너뛰었습니다.")
            continue
        room_col = columns.get("room", time_col + 1)
        room = cells[room_col] if room_col < len(cells) and cells[room_col] else None
        number, building, description = parse_room(room)

        leftover = _leftover_time(cells[time_col])
        if leftover:
            result.warnings.append(
                f"{line_no}번째 줄 '{name[:20]}'의 수업 시간 중 읽지 못한 부분을 건너뛰었습니다: "
                f"{leftover[:30]!r}"
            )
        for segment in PERIOD_TIME.finditer(cells[time_col]):
            hours = (int(segment["sh"]), int(segment["eh"]))
            mins = (int(segment["sm"]), int(segment["em"]))
            start = _minutes(segment["sh"], segment["sm"])
            end = _minutes(segment["eh"], segment["em"])
            if max(hours) >= 24 or max(mins) >= 60 or end <= start:
                result.warnings.append(
                    f"{line_no}번째 줄의 시간이 올바르지 않아 건너뛰었습니다: {segment[0][:30]!r}"
                )
                continue
            for korean_day in re.findall(r"[월화수목금토일]", segment["days"]):
                course = ParsedCourse(
                    name=name,
                    day=DAY_BY_KOREAN[korean_day],
                    start_time=_hhmm(start),
                    end_time=_hhmm(end),
                    weeks=None,
                    room=room,
                    room_number=number,
                    building_name=building,
                    room_description=description,
                )
                if course not in seen:
                    seen.add(course)
                    result.courses.append(course)


def _parse_grid(rows: list[tuple[int, list[str]]], result: ParseResult) -> None:
    """시간표 엑셀(격자형)을 읽는다."""
    days = _header_days(rows[0][1])
    if days is not None:
        rows = rows[1:]

    # (요일, 과목명, 주차, 강의실) → 30분 칸들의 (시작, 끝) 분
    slots: dict[tuple[str, str, str | None, str | None], list[tuple[int, int]]] = {}
    for line_no, row in rows:
        time = TIME_RANGE.match(row[0]) if row else None
        if time is None:
            result.warnings.append(
                f"{line_no}번째 줄의 시간을 읽지 못해 건너뛰었습니다: {row[0][:20]!r}"
            )
            continue
        start, end = _minutes(time[1], time[2]), _minutes(time[3], time[4])
        in_day = all(int(time[i]) < 24 and int(time[i + 1]) < 60 for i in (1, 3))
        if not in_day or end <= start:
            result.warnings.append(
                f"{line_no}번째 줄의 시간이 올바르지 않아 건너뛰었습니다: {row[0].strip()[:20]!r}"
            )
            continue
        for col, cell in enumerate(row[1:]):
            if not cell.strip():
                continue
            day = days[col] if days is not None and col < len(days) else None
            if days is None:
                day = DAYS[col] if col < len(DAYS) else None
            if not day:
                result.warnings.append(
                    f"{line_no}번째 줄 {col + 2}번째 칸의 요일을 알 수 없어 건너뛰었습니다."
                )
                continue
            for entry in _cell_entries(cell):
                key = (day, entry.name or "", entry.weeks, entry.room)
                slots.setdefault(key, []).append((start, end))

    for (day, name, weeks, room), times in slots.items():
        number, building, description = parse_room(room)
        merged: list[list[int]] = []
        for start, end in sorted(set(times)):
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        for start, end in merged:
            result.courses.append(
                ParsedCourse(
                    name=name,
                    day=day,
                    start_time=_hhmm(start),
                    end_time=_hhmm(end),
                    weeks=weeks,
                    room=room,
                    room_number=number,
                    building_name=building,
                    room_description=description,
                )
            )

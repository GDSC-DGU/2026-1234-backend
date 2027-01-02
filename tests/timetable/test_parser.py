import time
from pathlib import Path

import pytest

from app.timetable.parser import parse_pasted_timetable, parse_room
from app.timetable.service import guess_floor

FIXTURES = Path(__file__).parent / "fixtures"
# 실제 학교 시간표 엑셀에서 드래그·복사한 글자 (머리글 없음, 시간 열 + 6요일)
EXCEL_GRID = (FIXTURES / "excel_grid_paste.txt").read_text(encoding="utf-8")


def summary(text: str) -> list[tuple[str, str, str, str]]:
    return [(c.day, c.start_time, c.end_time, c.name) for c in parse_pasted_timetable(text).courses]


def test_excel_grid_courses() -> None:
    assert summary(EXCEL_GRID) == [
        ("MON", "10:30", "12:00", "소프트웨어공학"),
        ("MON", "13:00", "15:30", "시스템소프트웨어"),
        ("MON", "15:00", "17:00", "인공지능"),
        ("TUE", "13:00", "14:30", "암호학과네트워크보안"),
        ("TUE", "15:00", "17:00", "데이터베이스설계"),
        ("WED", "10:30", "12:00", "소프트웨어공학"),
        ("WED", "13:00", "15:30", "시스템소프트웨어"),
        ("WED", "15:00", "17:00", "인공지능"),
        ("THU", "13:00", "14:30", "암호학과네트워크보안"),
        ("THU", "15:00", "17:00", "데이터베이스설계"),
    ]


def test_excel_grid_room_details() -> None:
    courses = parse_pasted_timetable(EXCEL_GRID).courses
    software = courses[0]
    system = courses[1]

    assert parse_pasted_timetable(EXCEL_GRID).warnings == []
    assert software.weeks == "1주차~15주차"
    assert software.room == "5145(신공학관(기숙사) 401-5145 강의실)"
    assert (software.room_number, software.building_name) == ("5145", "신공학관")
    assert system.room_description == "컴퓨터AI학부 실습실4"


def test_header_row_sets_days() -> None:
    text = (
        "\t화\t목\n"
        '09:00-09:30\t"1주차~15주차\n과목\n301(혜화관 402-301 강의실)"\t\n'
        '09:30-10:00\t"1주차~15주차\n과목\n301(혜화관 402-301 강의실)"\t\n'
    )

    assert summary(text) == [("TUE", "09:00", "10:00", "과목")]


def test_separate_blocks_are_not_merged() -> None:
    cell = '"1주차~15주차\n과목\n301(혜화관 402-301 강의실)"'
    text = f"09:00-09:30\t{cell}\n09:30-10:00\t\n10:00-10:30\t{cell}\n"

    assert summary(text) == [("MON", "09:00", "09:30", "과목"), ("MON", "10:00", "10:30", "과목")]


def test_cell_without_weeks_line() -> None:
    text = '09:00-09:30\t"과목\n301(혜화관 402-301 강의실)"\n'

    courses = parse_pasted_timetable(text).courses
    assert [(c.name, c.weeks, c.building_name) for c in courses] == [("과목", None, "혜화관")]


@pytest.mark.parametrize("text", ["", "   \n\t\n", "아무 글자"])
def test_no_courses_gives_warning(text: str) -> None:
    result = parse_pasted_timetable(text)

    assert result.courses == []
    assert result.warnings


def test_bad_time_row_is_skipped_with_warning() -> None:
    text = '아침\t"과목\n301(혜화관 402-301 강의실)"\n09:00-09:30\t"과목B\n강의실"\n'

    result = parse_pasted_timetable(text)
    assert [c.name for c in result.courses] == ["과목B"]
    assert any("시간" in w for w in result.warnings)


@pytest.mark.parametrize(
    ("room", "expected"),
    [
        ("5145(신공학관(기숙사) 401-5145 강의실)", ("5145", "신공학관", "강의실")),
        (
            "6119(신공학관(기숙사) 401-6119 컴퓨터AI학부 실습실4)",
            ("6119", "신공학관", "컴퓨터AI학부 실습실4"),
        ),
        ("301(혜화관 402-301)", ("301", "혜화관", None)),
        ("온라인 강의", (None, None, None)),
        (None, (None, None, None)),
    ],
)
def test_parse_room(room: str | None, expected: tuple[str | None, ...]) -> None:
    assert parse_room(room) == expected


@pytest.mark.parametrize(
    ("number", "floor"),
    [("5145", 5), ("6119", 6), ("301", 3), ("B101", -1), ("강의실", None), (None, None)],
)
def test_guess_floor(number: str | None, floor: int | None) -> None:
    assert guess_floor(number) == floor


# 수강신청목록 엑셀 복사본 (이슈 #16 스크린샷 행. 머리글 이름은 추정)
COURSE_LIST_HEADER = (
    "번호\t학수번호\t교과목명\t분반\t이수구분\t영역\t학점\t강의시간\t강의실\t교수\t캠퍼스\n"
)
COURSE_LIST_ROWS = (
    "4\tcsc\t테스트4\t01\t전공\t전문\t3.0\t"
    "월 9교시(17:00) ~ 10교시(18:25), 수 9.5교시(17:30) ~ 10.5교시(18:50)\t"
    "5145(신공학관(기숙사) 401-5145 강의실)\t교수자4\t서울\n"
    "5\tcsc\t테스트5\t01\t전공\t전문\t3.0\t화, 목 5교시(13:00) ~ 6교시(14:30)\t"
    "P401(정보문화관P 407-203 강의실_스마트)\t교수자5\t서울\n"
)
COURSE_LIST_EXPECTED = [
    ("MON", "17:00", "18:25", "테스트4"),
    ("TUE", "13:00", "14:30", "테스트5"),
    ("WED", "17:30", "18:50", "테스트4"),
    ("THU", "13:00", "14:30", "테스트5"),
]


def test_course_list_with_header() -> None:
    text = "수강신청목록\n" + COURSE_LIST_HEADER + COURSE_LIST_ROWS
    result = parse_pasted_timetable(text)

    assert summary(text) == COURSE_LIST_EXPECTED
    assert result.warnings == []


def test_course_list_without_header() -> None:
    assert summary(COURSE_LIST_ROWS) == COURSE_LIST_EXPECTED


def test_course_list_room_details() -> None:
    courses = parse_pasted_timetable(COURSE_LIST_HEADER + COURSE_LIST_ROWS).courses
    monday, tuesday = courses[0], courses[1]

    assert monday.weeks is None
    assert monday.room == "5145(신공학관(기숙사) 401-5145 강의실)"
    assert (monday.room_number, monday.building_name) == ("5145", "신공학관")
    assert (tuesday.room_number, tuesday.building_name) == ("P401", "정보문화관P")


def test_course_list_name_with_space_in_one_cell() -> None:
    text = "1\tcsc 테스트1\t01\t전공\t3.0\t금 1교시(09:00) ~ 2교시(10:15)\t301(혜화관 402-301)\n"

    assert summary(text) == [("FRI", "09:00", "10:15", "csc 테스트1")]


def test_course_list_row_without_time_is_warned() -> None:
    text = (
        COURSE_LIST_HEADER
        + "1\tcsc\t원격수업\t01\t전공\t전문\t3.0\t\t\t교수자1\t서울\n"
        + "2\tcsc\t테스트2\t01\t전공\t전문\t3.0\t월 1교시(09:00) ~ 2교시(10:15)\t\t교수자2\t서울\n"
        + "합계\t\t\t\t\t\t6.0\n"
    )
    result = parse_pasted_timetable(text)

    assert [c.name for c in result.courses] == ["테스트2"]
    assert result.courses[0].room is None
    assert len(result.warnings) == 1
    assert "시간이 없어" in result.warnings[0]


def test_course_list_invalid_time_is_warned() -> None:
    text = "1\tcsc\t과목\t01\t월 3교시(11:00) ~ 2교시(10:00), 수 1교시(09:00) ~ 2교시(10:15)\t\n"
    result = parse_pasted_timetable(text)

    assert summary(text) == [("WED", "09:00", "10:15", "과목")]
    assert any("올바르지 않아" in w for w in result.warnings)


@pytest.mark.parametrize("time", ["15:00-14:30", "10:00-10:00", "24:00-24:30", "09:60-10:30"])
def test_invalid_time_row_is_skipped(time: str) -> None:
    cell = '"과목\n301(혜화관 402-301 강의실)"'
    text = f"09:00-09:30\t{cell}\n{time}\t{cell}\n"

    result = parse_pasted_timetable(text)

    assert summary(text) == [("MON", "09:00", "09:30", "과목")]
    assert any("올바르지 않아" in w for w in result.warnings)


def test_course_list_headerless_uses_name_not_course_code() -> None:
    # 분반이 2~3자리 숫자가 아니어도 학수번호(CSC4006)를 과목명으로 쓰지 않는다
    text = (
        "1\tCSC4006\t자료구조\tA\t전공\t3.0\t월 1교시(09:00) ~ 2교시(10:15)\t301(혜화관 402-301)\n"
    )

    assert summary(text) == [("MON", "09:00", "10:15", "자료구조")]


def test_course_list_unreadable_time_part_is_warned() -> None:
    text = "1\tcsc\t과목\t01\t월 1교시(09:00) ~ 2교시(10:15), 수 1교시 ~ 2교시\t\n"
    result = parse_pasted_timetable(text)

    assert summary(text) == [("MON", "09:00", "10:15", "과목")]
    assert any("읽지 못한 부분" in w and "수 1교시" in w for w in result.warnings)


def test_course_list_header_without_any_time_is_not_grid() -> None:
    # 시간이 있는 과목이 하나도 없어도 머리글로 목록형임을 알아보고 맞는 안내를 준다
    text = COURSE_LIST_HEADER + "1\tcsc\t원격수업\t01\t전공\t전문\t3.0\t\t\t교수자1\t서울\n"
    result = parse_pasted_timetable(text)

    assert result.courses == []
    assert any("시간이 없어" in w for w in result.warnings)
    assert not any("시간표 엑셀의 표 부분" in w for w in result.warnings)


def test_course_list_untimed_row_without_number_column_is_warned() -> None:
    header = "학수번호\t교과목명\t분반\t강의시간\t강의실\n"
    text = (
        header + "csc\t원격수업\t01\t\t\n" + "csc\t테스트2\t01\t월 1교시(09:00) ~ 2교시(10:15)\t\n"
    )
    result = parse_pasted_timetable(text)

    assert [c.name for c in result.courses] == ["테스트2"]
    assert len(result.warnings) == 1
    assert "원격수업" in result.warnings[0]


def test_course_list_room_column_follows_header() -> None:
    # 강의실 열이 강의시간 바로 다음이 아니어도 머리글 위치를 따른다
    header = "교과목명\t강의시간\t교수\t강의실\n"
    text = header + "과목\t월 1교시(09:00) ~ 2교시(10:15)\t교수자1\t301(혜화관 402-301)\n"
    course = parse_pasted_timetable(text).courses[0]

    assert (course.room_number, course.building_name) == ("301", "혜화관")


def test_course_list_header_like_value_in_data_row_is_kept() -> None:
    # 머리글 뒤 데이터 줄에 '분반', '학점' 같은 글자가 있어도 머리글로 다시 읽지 않는다
    text = (
        COURSE_LIST_HEADER
        + "1\tcsc\t테스트1\t01\t분반\t학점\t3.0\t월 1교시(09:00) ~ 2교시(10:15)\t\t교수자1\t서울\n"
        + "2\tcsc\t테스트2\t01\t전공\t전문\t3.0\t화 1교시(09:00) ~ 2교시(10:15)\t\t교수자2\t서울\n"
    )

    assert [name for *_, name in summary(text)] == ["테스트1", "테스트2"]


def test_warning_line_number_counts_blank_lines() -> None:
    text = (
        COURSE_LIST_HEADER + "\n\n" + "1\tcsc\t원격수업\t01\t전공\t전문\t3.0\t\t\t교수자1\t서울\n"
    )
    result = parse_pasted_timetable(text)

    assert result.warnings[0].startswith("4번째 줄")


# ---- 긴 입력 ----


@pytest.mark.parametrize(
    "text",
    [
        "월," * 10_000,
        "월 , " * 5_000,
        f'09:00-09:30\t"과목\n301(가{" " * 20_000}x)"',
        f'09:00-09:30\t"과목\n301({"(" * 20_000}가 1-1)"',
    ],
    ids=["days", "days-spaced", "room-spaces", "room-parens"],
)
def test_long_input_is_fast(text: str) -> None:
    # 정규식이 실패하면서 같은 곳을 되풀이해 읽지 않아야 한다 (고치기 전에는 몇 초씩 걸림)
    started = time.perf_counter()

    parse_pasted_timetable(text)

    assert time.perf_counter() - started < 1

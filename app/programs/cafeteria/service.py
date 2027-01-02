import datetime as dt
import logging
from typing import Any

import httpx

from app.common.time import today_kst as today_kst  # tools.py와 테스트가 여기서 가져다 쓴다
from app.programs.cafeteria import source
from app.programs.cafeteria.schemas import Cafeteria, DayMenu, GetMenuInput, TodayMenuResponse
from app.programs.schemas import Candidate, ToolError, ToolNeedClarification, ToolOk

logger = logging.getLogger(__name__)

# 생협 매장 안내의 정식 이름(교직원식당, 상록원학생식당)과 흔히 부르는 이름
ALIASES: dict[str, tuple[str, ...]] = {
    "상록원3층식당": ("3층", "교직원"),
    "상록원2층식당": ("2층", "학생식당"),
    "상록원1층식당(솥앤누들)": ("1층", "솥앤누들", "솥밥", "누들"),
}
ALL_CLOSED_NOTE = "이 날은 모든 식당이 휴무이거나 아직 식단이 올라오지 않았습니다."
SELECTED_CLOSED_NOTE = (
    "선택한 식당({closed})은 이 날 휴무이거나 아직 식단이 올라오지 않았습니다. "
    "이 날 영업하는 식당: {open}"
)


def _normalize(text: str) -> str:
    return "".join(ch for ch in text if not ch.isspace() and ch not in "()")


def match_cafeterias(query: str, names: list[str]) -> list[str]:
    q = _normalize(query)
    if not q:  # 빈 글자는 모든 식당 이름에 들어 있다
        return []
    return [
        name
        for name in names
        if q in _normalize(name) or any(alias in q for alias in ALIASES.get(name, ()))
    ]


async def _load_day_menu(day: dt.date) -> tuple[DayMenu, bool]:
    """(그날 메뉴, 오래된 캐시인지). 못 읽으면 ToolError."""
    try:
        loaded = await source.load_day_menu(day)
    except (httpx.HTTPError, TimeoutError) as exc:
        raise ToolError("SOURCE_UNAVAILABLE", "학식 사이트에 접속하지 못했습니다.") from exc
    except source.PageFormatError as exc:
        logger.warning("학식 페이지 형식이 예상과 다릅니다: %s", exc)
        raise ToolError(
            "SOURCE_CHANGED", "학식 사이트 형식이 바뀌어 메뉴를 읽지 못했습니다."
        ) from exc
    return loaded.value, loaded.stale


async def get_today_menu(today: dt.date) -> TodayMenuResponse:
    """홈 화면의 '오늘의 학식' 카드용. 모든 식당의 오늘 메뉴를 준다."""
    menu, stale = await _load_day_menu(today)
    return TodayMenuResponse(
        date=menu.date,
        cafeterias=menu.cafeterias,
        stale=stale,
        note=ALL_CLOSED_NOTE if all(c.closed for c in menu.cafeterias) else None,
        url=source.day_url(today),
    )


async def get_menu(args: GetMenuInput, today: dt.date) -> ToolOk | ToolNeedClarification:
    day = args.date or today
    menu, stale = await _load_day_menu(day)

    cafeterias = menu.cafeterias
    if args.cafeteria:
        names = [c.name for c in cafeterias]
        matched = match_cafeterias(args.cafeteria, names)
        if len(matched) != 1:
            return ToolNeedClarification(
                field="cafeteria",
                message="어느 식당인지 골라 주세요.",
                candidates=[Candidate(value=n, label=n) for n in (matched or names)],
            )
        cafeterias = [c for c in cafeterias if c.name == matched[0]]

    llm = _llm(day, today, stale, cafeterias, menu.cafeterias)
    return ToolOk(llm=llm, ui={**llm, "url": source.day_url(day)})


def closed_note(shown: list[Cafeteria], all_cafeterias: list[Cafeteria]) -> str | None:
    """휴무 안내 문구. 식당을 골랐을 때 그 식당만 쉬면 '모두 휴무'라고 하지 않는다."""
    if all(c.closed for c in all_cafeterias):
        return ALL_CLOSED_NOTE
    closed = [c.name for c in shown if c.closed]
    if not closed:
        return None
    open_names = ", ".join(c.name for c in all_cafeterias if not c.closed)
    return SELECTED_CLOSED_NOTE.format(closed=", ".join(closed), open=open_names)


def _llm(
    day: dt.date,
    today: dt.date,
    stale: bool,
    shown: list[Cafeteria],
    all_cafeterias: list[Cafeteria],
) -> dict[str, Any]:
    return {
        "date": day.isoformat(),
        "today": today.isoformat(),
        "stale": stale,
        "note": closed_note(shown, all_cafeterias),
        "cafeterias": [c.model_dump(mode="json", by_alias=True) for c in shown],
    }

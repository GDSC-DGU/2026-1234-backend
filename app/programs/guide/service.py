"""아코봇 사용 가이드. 화면 이름과 기능은 프론트 화면·백엔드 동작에 맞춘 고정 문구다.

화면 문구(메뉴 이름, 버튼 이름)가 바뀌면 여기도 함께 고친다.
같은 내용을 두 곳에서 쓴다.
- GET /api/v1/guides/usage: 추천 질문 버튼을 누르면 AI 없이 바로 보여 준다 (비로그인도 가능)
- guide_get_usage tool: 채팅에서 사용법을 물으면 AI가 이 내용으로 답한다
"""

from app.core.config import get_settings
from app.programs.guide.schemas import GetUsageInput, GuideResponse, GuideSection, GuideTopic
from app.programs.schemas import ToolOk

TOPIC_TITLES: dict[GuideTopic, str] = {
    "ALL": "아코봇 처음 쓰는 법",
    "CHAT": "채팅으로 물어볼 수 있는 것",
    "NAVIGATION": "캠퍼스 길안내",
    "TIMETABLE": "내 시간표",
    "LOCATION": "현재 위치(GPS)",
    "ACCOUNT": "로그인·대화 저장·탈퇴",
}

EXAMPLES: dict[GuideTopic, list[str]] = {
    "ALL": ["혜화관에서 신공학관 3층 가는 길 알려줘", "오늘 학식 메뉴 알려줘", "다음 수업 어디야?"],
    "CHAT": ["오늘 학식 메뉴 알려줘", "장학 공지 찾아줘"],
    "NAVIGATION": ["혜화관에서 신공학관 3층 가는 길 알려줘", "정문에서 중도 계단 없이 가는 길"],
    "TIMETABLE": ["다음 수업 어디야?", "다음 수업 가는 길 알려줘", "연강 이동 괜찮아?"],
    "LOCATION": ["현재 위치에서 상록원 가는 길 알려줘"],
    "ACCOUNT": ["아코봇 사용법 알려줘"],
}


def _sections() -> dict[GuideTopic, list[str]]:
    limit = get_settings().daily_message_limit
    return {
        "CHAT": [
            "아래 입력창에 평소 말투로 물어보면 돼요. 입력창 위 추천 질문을 눌러도 돼요.",
            "캠퍼스 길안내(건물·층·강의실 호실), 건물 정보, 상록원 학생식당 메뉴, "
            "학교 공지 검색, 내 시간표와 다음 수업을 물어볼 수 있어요.",
            "지도·경로·메뉴 같은 자세한 내용은 답변 옆(모바일은 아래) 카드로 함께 떠요.",
            f"AI 채팅은 하루 {limit}개까지 보낼 수 있어요. 남은 개수는 입력창 근처에 보여요.",
        ],
        "NAVIGATION": [
            "채팅으로 '출발지에서 도착지 가는 길'을 묻거나, 왼쪽 메뉴 '캠퍼스 길안내'에서 "
            "출발·도착을 직접 검색해요.",
            "건물 이름, 줄임말(신공, 중도, 학식), 층(혜화관 3층), "
            "강의실 호실(혜화관 301호)로 찾을 수 있어요.",
            "경로 옵션은 빠른 길, 편한 길(오르막·계단이 적은 길), 차도 피하기, "
            "계단 피하기가 있어요.",
            "건물 안에서는 층 평면도와 함께 계단·엘리베이터 이동을 알려 줘요.",
            "강의실 데이터가 없는 호실은 그 층이나 건물까지 안내해요. "
            "일부 건물은 아직 건물 입구까지만 안내해요.",
            "자주 가는 경로는 저장해 두고 다시 볼 수 있어요 (로그인 필요).",
            "저장한 경로는 링크로 공유할 수 있어요. 받은 사람은 로그인 없이 볼 수 있고, "
            "공유를 끄면 그 링크는 더 열리지 않아요.",
        ],
        "TIMETABLE": [
            "왼쪽 메뉴 '내 시간표'에서 수업을 하나씩 넣거나, "
            "nDRIMS 시간표 엑셀을 복사해 붙여넣어 한 번에 등록해요 (로그인 필요).",
            "엑셀 받는 법: nDRIMS 로그인 → 수업/강의평가 → 개인강의 시간표조회 → "
            "톱니바퀴(설정)에서 엑셀 다운로드 → 엑셀에서 시간표를 드래그해 복사 → 붙여넣기",
            "등록하면 채팅에서 오늘 수업, 다음 수업, 다음 수업 가는 길을 물어볼 수 있어요.",
            "다음 수업 길은 지금·직전 수업 강의실에서 출발해요. "
            "'현재 위치에서'라고 말하면 현재 위치에서 출발해요.",
            "연강(쉬는 시간 30분 이하)이 있으면 다음 강의실까지 제시간에 갈 수 있는지도 "
            "물어볼 수 있어요.",
        ],
        "LOCATION": [
            "위치 권한을 허용하면 지도에 내 위치가 파란 점으로 떠요. "
            "지도 오른쪽 위 '내 위치' 버튼으로 다시 찾을 수 있어요.",
            "출발지를 말하지 않고 길을 물으면 현재 위치에서 출발해요.",
            "GPS는 실외에서 정확해요. 건물 안이거나 오차가 크면 출발지를 다시 물어봐요. "
            "GPS로는 몇 층인지 알 수 없어요.",
            "위치는 답을 만들 때만 쓰고 저장하지 않아요.",
        ],
        "ACCOUNT": [
            "Google 계정으로 로그인해요. 로그인 없이도 지도 길안내는 쓸 수 있어요.",
            "AI 채팅 답변, 대화 기록 저장, 내 시간표는 로그인해야 쓸 수 있어요.",
            "지난 대화는 왼쪽 메뉴에서 다시 열거나 지울 수 있어요.",
            "회원 탈퇴하면 대화·시간표 등 내 데이터가 모두 지워지고 되돌릴 수 없어요.",
        ],
    }


GUIDE_NOTE = (
    "이 안내에 있는 기능만 소개한다. 안내에 없는 기능은 있다고 말하지 않는다. "
    "처음 쓰는 사람에게 말하듯 짧은 번호 목록으로 쓰고, 마지막에 examples 중 하나를 "
    "바로 해 볼 질문으로 들어 준다."
)


def _to_markdown(title: str, sections: list[GuideSection], examples: list[str]) -> str:
    lines = [f"**{title}**"]
    for section in sections:
        lines += ["", f"**{section.title}**", *(f"- {item}" for item in section.items)]
    lines += ["", "**이렇게 물어보세요**", *(f"- {example}" for example in examples)]
    return "\n".join(lines)


def build_guide(topic: GuideTopic = "ALL") -> GuideResponse:
    all_sections = _sections()
    topics: list[GuideTopic] = list(all_sections) if topic == "ALL" else [topic]
    sections = [GuideSection(title=TOPIC_TITLES[t], items=all_sections[t]) for t in topics]
    title = TOPIC_TITLES[topic]
    examples = EXAMPLES[topic]
    return GuideResponse(
        topic=topic,
        title=title,
        sections=sections,
        examples=examples,
        markdown=_to_markdown(title, sections, examples),
    )


def get_usage(args: GetUsageInput) -> ToolOk:
    guide = build_guide(args.topic)
    return ToolOk(
        llm={
            "title": guide.title,
            "sections": [s.model_dump() for s in guide.sections],
            "examples": guide.examples,
            "note": GUIDE_NOTE,
        }
    )

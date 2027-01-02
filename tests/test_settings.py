from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_settings_in_tests_ignore_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 개발자의 .env에 실제 LLM 키가 있어도 테스트가 그 키로 AI를 부르면 안 된다 (크레딧 사용)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    (tmp_path / ".env").write_text("LLM_API_KEY=from-dotenv\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert Settings().llm_api_key == ""


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("TOOL_TIMEOUT_SECONDS", "0"),
        ("RESULT_TTL_SECONDS", "0"),
        ("AI_TIMEOUT_SECONDS", "-1"),
        ("CHAT_HISTORY_LIMIT", "0"),
        ("DAILY_MESSAGE_LIMIT", "-1"),
    ],
)
def test_out_of_range_setting_is_rejected(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError, match=name.lower()):
        Settings()


def test_daily_limit_can_be_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    # 0은 AI 채팅을 잠시 막아 두는 값으로 쓸 수 있다
    monkeypatch.setenv("DAILY_MESSAGE_LIMIT", "0")

    assert Settings().daily_message_limit == 0

from pathlib import Path

import pytest

from app.core.config import Settings


def test_settings_in_tests_ignore_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 개발자의 .env에 실제 LLM 키가 있어도 테스트가 그 키로 AI를 부르면 안 된다 (크레딧 사용)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    (tmp_path / ".env").write_text("LLM_API_KEY=from-dotenv\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert Settings().llm_api_key == ""

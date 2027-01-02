from functools import lru_cache
from typing import Annotated
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

CommaList = Annotated[list[str], NoDecode]
LOCAL_DATABASE_URL = "sqlite+aiosqlite:///./local.db"


class Settings(BaseSettings):
    """`.env` 또는 환경변수에서 읽는 설정. 항목 설명은 `.env.example` 참고."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = LOCAL_DATABASE_URL
    firebase_project_id: str = ""
    admin_emails: CommaList = []
    allowed_email_domains: CommaList = []
    cors_origins: CommaList = ["http://localhost:5173"]

    # skill(프로그램) 공통 틀
    service_api_key: str = ""
    tool_timeout_seconds: float = Field(default=10, gt=0)
    result_ttl_seconds: float = Field(default=1800, gt=0)

    # 채팅
    # 1인당 하루(한국 시간) 보낼 수 있는 메시지 수. 0이면 AI 채팅을 막는다
    daily_message_limit: int = Field(default=50, ge=0)
    # AI에 넘길 최근 메시지 수 (새 메시지 포함)
    chat_history_limit: int = Field(default=20, ge=1)

    # AI 서비스 (비워 두면 임시 답변을 쓴다)
    ai_service_url: str = ""  # 예: https://agent.example.com → POST {url}/agent/respond
    ai_service_key: str = ""  # 백엔드 → AI 서비스 호출에 붙이는 X-Service-Key
    ai_timeout_seconds: float = Field(default=30, gt=0)

    # 백엔드 안 에이전트가 부를 LLM (OpenAI 호환 API). 셋 다 있어야 켜진다.
    llm_base_url: str = ""  # 예: https://factchat-cloud.mindlogic.ai/v1/gateway
    llm_model: str = ""
    llm_api_key: str = ""
    llm_chat_path: str = "/chat/completions/"  # POST {llm_base_url}{llm_chat_path}

    @property
    def llm_enabled(self) -> bool:
        return all(v.strip() for v in (self.llm_base_url, self.llm_model, self.llm_api_key))

    @field_validator("admin_emails", "allowed_email_domains", "cors_origins", mode="before")
    @classmethod
    def split_comma(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("admin_emails", "allowed_email_domains")
    @classmethod
    def lowercase(cls, value: list[str]) -> list[str]:
        return [item.lower() for item in value]

    @field_validator("database_url")
    @classmethod
    def use_async_driver(cls, value: str) -> str:
        value = value.strip()  # 비밀값을 붙여 넣을 때 섞인 공백·줄바꿈 제거
        if not value:
            return LOCAL_DATABASE_URL
        # Neon, Supabase가 주는 `postgresql://...?sslmode=require` 주소를 asyncpg용으로 바꾼다.
        if value.startswith(("postgresql://", "postgres://")):
            value = "postgresql+asyncpg://" + value.split("://", 1)[1]
        if value.startswith("postgresql+asyncpg://"):
            parts = urlsplit(value)
            query = [
                ("ssl" if key == "sslmode" else key, val)
                for key, val in parse_qsl(parts.query)
                if key != "channel_binding"  # asyncpg가 모르는 옵션
            ]
            value = urlunsplit(parts._replace(query=urlencode(query)))
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()

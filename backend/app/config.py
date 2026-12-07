"""Runtime settings loaded from the environment or the project .env."""
from functools import lru_cache
from ipaddress import IPv4Address, IPv6Address
from secrets import token_urlsafe

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.domain import LlmMode


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")
    database_url: str = "postgresql+asyncpg://zhihang:local-demo-only@127.0.0.1:5433/zhihang_v2"
    llm_primary_base_url: str = "https://qianfan.baidubce.com/v2"
    llm_primary_api_key: str = ""
    llm_primary_model: str = "ernie-5.5-flash"
    llm_fallback_base_url: str = "http://127.0.0.1:18088/v1"
    llm_fallback_api_key: str = ""
    llm_fallback_model: str = "qwen4-35b-a3b"
    llm_timeout_seconds: float = 12.0
    auth_trust_local: bool = True
    auth_trusted_proxies: list[IPv4Address | IPv6Address] = [
        IPv4Address("127.0.0.1"), IPv6Address("::1"),
    ]
    auth_owner_password: str = ""
    auth_session_secret: str = Field(default_factory=lambda: token_urlsafe(32), min_length=32)
    auth_cookie_name: str = "zhihang_session"
    auth_cookie_secure: bool = False
    dispatcher_poll_interval: float = 0.08
    outbox_backoff_seconds: float = 1.0
    cors_origins: list[str] = [
        "http://localhost:5173", "http://127.0.0.1:5173",
        "http://localhost:8782", "http://127.0.0.1:8782",
    ]
    host: str = "127.0.0.1"
    port: int = 8782

    @field_validator("auth_session_secret", mode="before")
    @classmethod
    def session_secret(cls, value: str) -> str:
        return value or token_urlsafe(32)

    @property
    def psycopg_database_url(self) -> str:
        return self.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)

    @property
    def llm_mode(self) -> LlmMode:
        if self.llm_primary_api_key.strip() or self.llm_fallback_api_key.strip():
            return LlmMode.LIVE
        return LlmMode.SANDBOX


@lru_cache
def get_settings() -> Settings:
    return Settings()

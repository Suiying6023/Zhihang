"""Runtime settings loaded from the environment or the project .env."""
from functools import lru_cache
from ipaddress import IPv4Address, IPv6Address
from secrets import token_urlsafe

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.domain import LlmMode


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")
    database_url: str = "postgresql+asyncpg://zhihang:zhihang@127.0.0.1:5433/zhihang_v2"
    jobharbor_db_path: str = ""
    llm_primary_base_url: str = ""
    llm_primary_api_key: str = ""
    llm_primary_model: str = ""
    llm_reasoning_effort: str = ""
    llm_fallback_base_url: str = "http://127.0.0.1:18088/v1"
    llm_fallback_api_key: str = ""
    llm_fallback_model: str = "qwen4-35b-a3b"
    decision_base_url: str = ""
    decision_api_key: str = ""
    decision_model: str = ""
    proactive_min_interval_seconds: float = Field(default=120.0, ge=0)
    proactive_max_interval_seconds: float = Field(default=180.0, ge=0)
    llm_timeout_seconds: float = 12.0
    auth_trust_local: bool = True
    auth_trusted_proxies: list[IPv4Address | IPv6Address] = [
        IPv4Address("127.0.0.1"), IPv6Address("::1"),
    ]
    auth_owner_password: str = ""
    auth_session_secret: str = Field(default_factory=lambda: token_urlsafe(32), min_length=32)
    auth_cookie_name: str = "zhihang_session"
    auth_cookie_secure: bool = False
    dispatcher_poll_interval: float = 1.5
    followup_scan_interval: float = Field(default=300.0, gt=0)
    daily_proactive_limit: int = Field(default=30, ge=0)
    outbox_max_retries: int = Field(default=5, ge=1)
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

    @model_validator(mode="after")
    def validate_proactive_interval(self):
        if self.proactive_max_interval_seconds < self.proactive_min_interval_seconds:
            raise ValueError("主动发送间隔上限不能低于下限")
        return self

    @property
    def llm_mode(self) -> LlmMode:
        if ((self.llm_primary_api_key.strip() and self.llm_primary_model.strip())
                or (self.llm_fallback_api_key.strip() and self.llm_fallback_model.strip())):
            return LlmMode.LIVE
        return LlmMode.SANDBOX


@lru_cache
def get_settings() -> Settings:
    return Settings()

from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """从环境变量或 .env 读取配置，优先使用进程环境。"""

    model_config = SettingsConfigDict(
        env_file=(_ROOT / ".env", ".env"),
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,
        validate_by_name=True,
    )

    app_name: str = Field(default="Enterprise Travel Agent Platform", min_length=1)
    app_env: Literal["local", "test", "development", "production"] = "local"
    debug: bool = False
    api_v1_prefix: str = Field(default="/api/v1", pattern=r"^/(?:[\w-]+/)*[\w-]+$")
    host: str = Field(default="127.0.0.1", min_length=1)
    port: int = Field(default=8000, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO",
        validation_alias=AliasChoices("LOG_LEVEL", "APP_LOG_LEVEL"),
    )
    log_format: Literal["text", "json"] | None = None
    docs_enabled: bool | None = None
    cors_allowed_origins: list[str] = Field(default_factory=list)
    cors_allow_credentials: bool = False
    database_url: SecretStr | None = None
    database_migration_url: SecretStr | None = None
    database_pool_size: int = Field(default=5, ge=1)
    database_max_overflow: int = Field(default=5, ge=0)
    database_pool_timeout: float = Field(default=5, gt=0, allow_inf_nan=False)
    database_connect_timeout: float = Field(default=3, gt=0, allow_inf_nan=False)
    database_readiness_timeout: float = Field(default=2, gt=0, allow_inf_nan=False)
    redis_url: SecretStr | None = None
    redis_connect_timeout: float = Field(default=1, gt=0, le=5)
    redis_socket_timeout: float = Field(default=1, gt=0, le=5)
    redis_max_connections: int = Field(default=20, ge=1)
    celery_broker_url: SecretStr | None = None
    celery_result_backend: SecretStr | None = None
    celery_result_expires: int = Field(default=3600, ge=60, le=86400)
    celery_health_interval: int = Field(default=60, ge=1)
    celery_visibility_timeout: int = Field(default=120, ge=20)
    celery_deployment_probe: bool = False
    secret_key: SecretStr | None = None

    @field_validator("redis_url", "celery_broker_url", "celery_result_backend")
    @classmethod
    def validate_redis_url(cls, value: SecretStr | None) -> SecretStr | None:
        """限定 Redis 连接格式，保留应用配置的连接超时和 TLS 策略。"""
        if value is None:
            return None
        url = value.get_secret_value()
        try:
            parsed = urlsplit(url)
            _ = parsed.port
            if (
                parsed.scheme in {"redis", "rediss"}
                and parsed.hostname
                and not any(char.isspace() for char in url)
                and (
                    not parsed.path
                    or parsed.path == "/"
                    or parsed.path[1:].isascii()
                    and parsed.path[1:].isdigit()
                )
                and not parsed.query
                and not parsed.fragment
            ):
                return value
        except ValueError:
            pass
        raise ValueError("Redis URL must use redis:// or rediss:// with a host and optional DB")

    @field_validator("database_url", "database_migration_url")
    @classmethod
    def validate_database_url(cls, value: SecretStr | None) -> SecretStr | None:
        """检查数据库 URL 并避免将原始连接串放入异常。"""
        if value is not None:
            cls._parse_postgres_url(value)
        return value

    @staticmethod
    def _parse_postgres_url(value: SecretStr) -> URL:
        try:
            url = make_url(value.get_secret_value())
        except (ArgumentError, ValueError):
            raise ValueError("Expected a PostgreSQL connection URL") from None
        if url.drivername not in {"postgresql", "postgresql+asyncpg"}:
            raise ValueError("PostgreSQL URL must use postgresql or postgresql+asyncpg")
        if not url.username or not url.database:
            raise ValueError("PostgreSQL URL must specify the database and role")
        return url.set(drivername="postgresql+asyncpg")

    def postgres_url(self, *, migration: bool = False) -> URL | None:
        """构造 SQLAlchemy 异步 URL，迁移连接始终使用独立配置。"""
        value = self.database_migration_url if migration else self.database_url
        return self._parse_postgres_url(value) if value is not None else None

    @field_validator("cors_allowed_origins")
    @classmethod
    def validate_origins(cls, origins: list[str]) -> list[str]:
        """仅接受明确的 HTTP(S) Origin，避免把路径或凭据配置为来源。"""
        for origin in origins:
            if origin == "*":
                continue
            parsed = urlsplit(origin)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.path
                or parsed.query
                or parsed.fragment
                or origin != f"{parsed.scheme}://{parsed.netloc}"
            ):
                raise ValueError("CORS_ALLOWED_ORIGINS 必须为 HTTP(S) Origin 或 *")
            # 读取端口会同时验证端口格式和范围。
            _ = parsed.port
        return origins

    @model_validator(mode="after")
    def validate_security(self) -> Self:
        """强制执行生产密钥约束，避免带凭证的通配 CORS。"""
        if self.cors_allow_credentials and "*" in self.cors_allowed_origins:
            raise ValueError("CORS_ALLOWED_ORIGINS 使用 * 时必须关闭 CORS_ALLOW_CREDENTIALS")
        if self.app_env == "production":
            value = self.secret_key.get_secret_value().strip() if self.secret_key else ""
            if len(value) < 32 or len(set(value)) < 8:
                raise ValueError("生产环境必须设置独立生成、至少 32 字符的 SECRET_KEY")
            if self.debug:
                raise ValueError("生产环境必须关闭 DEBUG")
        return self

    @property
    def show_docs(self) -> bool:
        """按环境决定 Swagger UI 和 ReDoc 的默认可见性。"""
        return self.docs_enabled if self.docs_enabled is not None else self.app_env != "production"

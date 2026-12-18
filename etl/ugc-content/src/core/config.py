"""Конфиг приложения: все поля обязательны, дефолтов нет."""

from functools import cached_property
from typing import Literal
from urllib.parse import quote_plus

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Алиас с префиксом — чтобы не пересечься в общем .env с PROJECT_NAME других сервисов
    PROJECT_NAME: str = Field(validation_alias='UGC_CONTENT_PROJECT_NAME')

    # --- PostgreSQL: приложение под app-ролью, без DDL-прав ---
    UGC_CONTENT_HOST: str
    UGC_CONTENT_PORT: int
    UGC_CONTENT_DB: str
    UGC_CONTENT_SCHEMA: str
    UGC_CONTENT_APP_USER: str
    UGC_CONTENT_APP_PASSWORD: str
    POSTGRES_ECHO: bool
    PG_POOL_SIZE: int
    PG_MAX_OVERFLOW: int
    PG_POOL_TIMEOUT: int
    PG_POOL_RECYCLE: int

    # --- JWT ---
    JWT_SECRET_KEY: str
    JWT_ALGORITHM: str

    # --- auth-service: источник истины для token_version ---
    AUTH_SERVICE_URL: str
    INTERNAL_API_KEY: str

    # --- auth-redis: blacklist / user_ver. КРИТИЧЕН ---
    REDIS_AUTH_HOST: str
    REDIS_AUTH_PORT: int
    REDIS_AUTH_PASSW: str
    REDIS_AUTH_DB: int
    REDIS_CONNECT_TIMEOUT: int
    REDIS_SOCKET_TIMEOUT: int

    # --- rate-limit redis: НЕ критичен в рантайме (fail-open) ---
    RATELIMIT_REDIS_HOST: str
    RATELIMIT_REDIS_PORT: int
    RATELIMIT_REDIS_PASSW: str
    RATELIMIT_REDIS_DB: int
    RATE_LIMIT_REQUESTS: int
    RATE_LIMIT_PERIOD: int

    # --- трассировка: 'none' для тестов, 'otlp' для боевого стенда ---
    OTEL_TRACES_EXPORTER: Literal['otlp', 'none']
    OTEL_EXPORTER_OTLP_ENDPOINT: str

    @cached_property
    def database_url(self) -> str:
        # SQLAlchemy-формат. Сырой asyncpg такой DSN не примет.
        return (
            f'postgresql+asyncpg://{quote_plus(self.UGC_CONTENT_APP_USER)}'
            f':{quote_plus(self.UGC_CONTENT_APP_PASSWORD)}'
            f'@{self.UGC_CONTENT_HOST}:{self.UGC_CONTENT_PORT}/{self.UGC_CONTENT_DB}'
        )

    model_config = SettingsConfigDict(
        env_file='.env',
        env_file_encoding='utf-8',
        env_ignore_empty=True,
        extra='ignore',
    )


# Значения полей приходят из окружения через pydantic-settings. mypy видит
# dataclass_transform и требует передать все поля аргументами — ложное
# срабатывание, подавляем точечно. Рантайм-валидация остаётся строгой.
config = Settings()  # type: ignore[call-arg]

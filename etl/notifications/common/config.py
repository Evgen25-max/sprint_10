"""Конфиг по ролям: каждый процесс требует только свои секреты.


Секреты обязательны и без дефолтов; env_ignore_empty=True превращает пустую
строку в «не задано» → ValidationError при импорте → процесс не стартует.
Имена PROJECT_* берутся через alias: в общем .env PROJECT_NAME занят Django.
"""

from __future__ import annotations

from functools import cached_property
from typing import Literal
from urllib.parse import quote_plus

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class _Base(BaseSettings):
    model_config = SettingsConfigDict(
        env_file='.env',
        env_file_encoding='utf-8',
        env_ignore_empty=True,
        extra='ignore',
    )

    LOG_LEVEL: str = 'INFO'
    OTEL_TRACES_EXPORTER: Literal['otlp', 'none'] = 'otlp'
    OTEL_EXPORTER_OTLP_ENDPOINT: str = 'http://jaeger:4317'

    # --- PostgreSQL: только app-роль, без DDL-прав ---
    NOTIFICATIONS_HOST: str
    NOTIFICATIONS_PORT: int = 5432
    NOTIFICATIONS_DB: str
    NOTIFICATIONS_SCHEMA: str = 'notifications'
    NOTIFICATIONS_APP_USER: str
    NOTIFICATIONS_APP_PASSWORD: str
    PG_POOL_SIZE: int = 5
    PG_MAX_OVERFLOW: int = 5
    PG_POOL_TIMEOUT: int = 5
    PG_POOL_RECYCLE: int = 1800
    POSTGRES_ECHO: bool = False

    # --- RabbitMQ ---
    RABBITMQ_HOST: str
    RABBITMQ_PORT: int = 5672
    RABBITMQ_USER: str
    RABBITMQ_PASSWORD: str
    RABBITMQ_VHOST: str = 'notifications'

    # --- auth-service: источник контактов и аудитории ---
    AUTH_SERVICE_URL: str
    INTERNAL_API_KEY: str
    AUTH_TIMEOUT_SECONDS: float = 5.0
    AUTH_CONTACTS_BATCH: int = Field(200, ge=1, le=1000)

    @cached_property
    def database_url(self) -> str:
        return (
            f'postgresql+asyncpg://{quote_plus(self.NOTIFICATIONS_APP_USER)}'
            f':{quote_plus(self.NOTIFICATIONS_APP_PASSWORD)}'
            f'@{self.NOTIFICATIONS_HOST}:{self.NOTIFICATIONS_PORT}/{self.NOTIFICATIONS_DB}'
        )

    @cached_property
    def amqp_url(self) -> str:
        return (
            f'amqp://{quote_plus(self.RABBITMQ_USER)}:{quote_plus(self.RABBITMQ_PASSWORD)}'
            f'@{self.RABBITMQ_HOST}:{self.RABBITMQ_PORT}/{quote_plus(self.RABBITMQ_VHOST)}'
        )


class ApiSettings(_Base):
    PROJECT_NAME: str = Field('notifications-api', validation_alias='NOTIFICATIONS_API_NAME')
    API_PORT: int = 8005
    METRICS_PORT: int = 9105

    JWT_SECRET_KEY: str
    JWT_ALGORITHM: str = 'HS256'

    REDIS_AUTH_HOST: str
    REDIS_AUTH_PORT: int = 6380
    REDIS_AUTH_PASSW: str
    REDIS_AUTH_DB: int = 1
    REDIS_CONNECT_TIMEOUT: int = 5
    REDIS_SOCKET_TIMEOUT: int = 5

    RATELIMIT_REDIS_HOST: str
    RATELIMIT_REDIS_PORT: int = 6379
    RATELIMIT_REDIS_PASSW: str
    RATELIMIT_REDIS_DB: int = 2
    RATE_LIMIT_REQUESTS: int = 300
    RATE_LIMIT_PERIOD: int = 60


class WorkerSettings(_Base):
    PROJECT_NAME: str = Field('notifications-worker', validation_alias='NOTIFICATIONS_WORKER_NAME')
    METRICS_PORT: int = 9106
    WORKER_PREFETCH: int = Field(32, ge=1, le=500)
    FANOUT_PREFETCH: int = 1

    # stub пишет результат в БД/лог; smtp отправляет по-настоящему.
    # Переключение — одна переменная, код адаптера не меняется.
    EMAIL_BACKEND: Literal['stub', 'smtp'] = 'stub'
    EMAIL_FROM: str = 'no-reply@theatre.local'
    SMTP_HOST: str | None = None
    SMTP_PORT: int = 1025
    SMTP_USER: str | None = None
    SMTP_PASSWORD: str | None = None
    SMTP_STARTTLS: bool = False
    SMTP_TIMEOUT_SECONDS: float = 10.0

    @model_validator(mode='after')
    def _check_smtp(self) -> WorkerSettings:
        if self.EMAIL_BACKEND == 'smtp' and not self.SMTP_HOST:
            raise ValueError('EMAIL_BACKEND=smtp требует SMTP_HOST')
        return self


class BridgeSettings(_Base):
    PROJECT_NAME: str = Field('notifications-bridge', validation_alias='NOTIFICATIONS_BRIDGE_NAME')
    METRICS_PORT: int = 9107
    KAFKA_BOOTSTRAP_SERVERS: str
    AUTH_USERS_TOPIC: str = 'auth.users'
    CATALOG_FILMS_TOPIC: str
    KAFKA_GROUP_ID: str = 'notifications-bridge-v1'
    KAFKA_MAX_POLL_RECORDS: int = 200
    BATCH_TIMEOUT_MS: int = 1000


class RelaySettings(_Base):
    PROJECT_NAME: str = Field('notifications-relay', validation_alias='NOTIFICATIONS_RELAY_NAME')
    METRICS_PORT: int = 9108
    RELAY_BATCH_SIZE: int = Field(200, ge=1, le=2000)
    RELAY_POLL_INTERVAL: float = 1.0

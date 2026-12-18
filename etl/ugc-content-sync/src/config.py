"""Подключения и секреты — обязательны. Параметры настройки — с дефолтами."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    PROJECT_NAME: str = 'ugc-content-sync'
    LOG_LEVEL: str = 'INFO'

    KAFKA_BOOTSTRAP_SERVERS: str
    CATALOG_FILMS_TOPIC: str
    KAFKA_GROUP_ID: str = 'ugc-content-sync-v1'
    KAFKA_MAX_POLL_RECORDS: int = 500
    BATCH_TIMEOUT_MS: int = 1000

    UGC_CONTENT_HOST: str
    UGC_CONTENT_PORT: int
    UGC_CONTENT_DB: str
    UGC_CONTENT_SCHEMA: str
    UGC_CONTENT_APP_USER: str
    UGC_CONTENT_APP_PASSWORD: str
    PG_POOL_MIN: int = 2
    PG_POOL_MAX: int = 5

    CATALOG_SERVICE_URL: str
    INTERNAL_API_KEY: str

    RECONCILE_INTERVAL_SECONDS: int = 300
    RECONCILE_PAGE_SIZE: int = 1000
    METRICS_PORT: int = 9102

    model_config = SettingsConfigDict(
        env_file='.env', env_file_encoding='utf-8', env_ignore_empty=True, extra='ignore'
    )

    @property
    def dsn(self) -> str:
        return (
            f'postgresql://{self.UGC_CONTENT_APP_USER}:{self.UGC_CONTENT_APP_PASSWORD}'
            f'@{self.UGC_CONTENT_HOST}:{self.UGC_CONTENT_PORT}/{self.UGC_CONTENT_DB}'
        )


config = Settings()  # type: ignore[call-arg]

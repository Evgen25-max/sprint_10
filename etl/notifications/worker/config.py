"""Конфиг воркера."""

from common.config import WorkerSettings


class Settings(WorkerSettings):
    # Каталог: публичная ручка фильма. Тот же адрес, что у ugc-content-sync.
    CATALOG_SERVICE_URL: str = 'http://service:8001'
    CATALOG_TIMEOUT_SECONDS: float = 5.0

    # Кэш контактов в памяти процесса: несколько уведомлений одному юзеру
    # подряд (welcome + рассылка) не должны давать N+1 запросов в auth.
    # TTL короткий, PII не покидает процесс и не пишется в логи.
    CONTACT_CACHE_TTL_SECONDS: int = 60
    CONTACT_CACHE_MAX: int = 10000

    DEFAULT_LOCALE: str = 'ru'
    SHUTDOWN_GRACE_SECONDS: float = 30.0


settings = Settings()

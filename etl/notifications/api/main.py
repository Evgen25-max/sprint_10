"""Точка входа API. Старт fail-fast по критичным зависимостям.

Критичны: PostgreSQL (без него заявку не сохранить) и RabbitMQ (без него
заявка не уедет), auth-redis (без него нельзя проверить токен).
Rate-limit Redis не критичен.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from api import metrics
from api.middleware import RateLimitMiddleware, RequestIDMiddleware
from api.v1 import campaigns, events, notifications, templates
from common import broker
from common.config import ApiSettings
from common.errors import ApiError, TemplateRenderError
from common.logger import configure_logging
from common.tracing import configure_tracer
from db.postgres import check_postgres, close_db, get_engine, init_db

settings = ApiSettings()  # невалидный/пустой секрет -> процесс не стартует
configure_logging(settings.LOG_LEVEL, settings.PROJECT_NAME)
logger = logging.getLogger(__name__)

PREFIX = '/api/v1/notifications'


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info('Запуск %s...', settings.PROJECT_NAME)
    app.state.settings = settings

    init_db(settings)
    try:
        await check_postgres()
        logger.info('PostgreSQL доступен')
    except Exception as exc:
        logger.exception('PostgreSQL недоступен при старте')
        raise RuntimeError('PostgreSQL unavailable at startup') from exc

    try:
        await broker.connect(settings.amqp_url)
        logger.info('RabbitMQ доступен, топология применена')
    except Exception as exc:
        logger.exception('RabbitMQ недоступен при старте')
        raise RuntimeError('RabbitMQ unavailable at startup') from exc

    auth_redis = Redis(
        host=settings.REDIS_AUTH_HOST,
        port=settings.REDIS_AUTH_PORT,
        db=settings.REDIS_AUTH_DB,
        password=settings.REDIS_AUTH_PASSW,
        socket_connect_timeout=settings.REDIS_CONNECT_TIMEOUT,
        socket_timeout=settings.REDIS_SOCKET_TIMEOUT,
        decode_responses=True,
    )
    try:
        await auth_redis.ping()
        logger.info('Auth Redis доступен')
    except Exception as exc:
        await auth_redis.aclose()
        logger.exception('Auth Redis недоступен при старте')
        raise RuntimeError('Auth Redis unavailable at startup') from exc
    app.state.auth_redis = auth_redis

    ratelimit_redis = Redis(
        host=settings.RATELIMIT_REDIS_HOST,
        port=settings.RATELIMIT_REDIS_PORT,
        db=settings.RATELIMIT_REDIS_DB,
        password=settings.RATELIMIT_REDIS_PASSW,
        socket_connect_timeout=settings.REDIS_CONNECT_TIMEOUT,
        socket_timeout=settings.REDIS_SOCKET_TIMEOUT,
        decode_responses=True,
    )
    app.state.ratelimit_redis = ratelimit_redis
    try:
        await ratelimit_redis.ping()
        logger.info('Rate-limit Redis доступен')
    except Exception as exc:  # noqa: BLE001
        logger.warning('Rate-limit Redis недоступен: %s. Лимиты fail-open.', exc)

    app.state.auth_http = httpx.AsyncClient(
        base_url=settings.AUTH_SERVICE_URL,
        timeout=settings.AUTH_TIMEOUT_SECONDS,
        headers={'X-Internal-Key': settings.INTERNAL_API_KEY},
    )

    metrics.serve(settings.METRICS_PORT)
    # Трассировка настраивается здесь, а не при импорте: engine появляется
    # только после init_db(), а инструментировать нужно именно его.
    configure_tracer(
        settings.PROJECT_NAME,
        exporter=settings.OTEL_TRACES_EXPORTER,
        endpoint=settings.OTEL_EXPORTER_OTLP_ENDPOINT,
        engine=get_engine().sync_engine,
    )

    logger.info('%s запущен', settings.PROJECT_NAME)
    try:
        yield
    finally:
        logger.info('Остановка %s...', settings.PROJECT_NAME)
        await app.state.auth_http.aclose()
        await auth_redis.aclose()
        await ratelimit_redis.aclose()
        await broker.close()
        await close_db()


app = FastAPI(
    title=settings.PROJECT_NAME,
    version='1.0.0',
    docs_url=f'{PREFIX}/docs',
    redoc_url=f'{PREFIX}/redoc',
    openapi_url=f'{PREFIX}/openapi.json',
    lifespan=lifespan,
)

app.add_middleware(
    RateLimitMiddleware,
    max_requests=settings.RATE_LIMIT_REQUESTS,
    window_seconds=settings.RATE_LIMIT_PERIOD,
)
app.add_middleware(RequestIDMiddleware)
FastAPIInstrumentor.instrument_app(app)


def _error(request: Request, status_code: int, detail: str) -> JSONResponse:
    response = JSONResponse(status_code=status_code, content={'detail': detail})
    request_id = getattr(request.state, 'request_id', None)
    if request_id:
        response.headers['X-Request-Id'] = request_id
    return response


@app.exception_handler(ApiError)
async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    return _error(request, exc.status_code, str(exc))


@app.exception_handler(TemplateRenderError)
async def template_error_handler(request: Request, exc: TemplateRenderError) -> JSONResponse:
    # Ошибка автору шаблона, а не сбой сервиса: 422.
    return _error(request, 422, f'Шаблон невалиден: {exc}')


@app.exception_handler(SQLAlchemyError)
@app.exception_handler(RedisError)
async def storage_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception('Хранилище недоступно: %s', exc)
    return _error(request, 503, 'Сервис временно недоступен. Попробуйте позднее.')


@app.exception_handler(Exception)
async def global_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception('Необработанная ошибка: %s', exc)
    return _error(request, 500, 'Внутренняя ошибка сервера')


app.include_router(events.router, prefix=PREFIX)
app.include_router(campaigns.router, prefix=PREFIX)
app.include_router(templates.router, prefix=PREFIX)
app.include_router(notifications.router, prefix=PREFIX)


@app.get('/health', tags=['system'])
async def health() -> dict:
    """Всегда 200: деградация видна в теле, а не в HTTP-коде."""
    deps: dict[str, str] = {}
    ok = True

    for name, coro in (
        ('postgres', check_postgres()),
        ('rabbitmq', broker.check()),
        ('auth_redis', app.state.auth_redis.ping()),
    ):
        try:
            await asyncio.wait_for(coro, timeout=3.0)
            deps[name] = 'ok'
        except Exception as exc:  # noqa: BLE001
            deps[name] = f'degraded: {type(exc).__name__}'
            ok = False

    try:
        await asyncio.wait_for(app.state.ratelimit_redis.ping(), timeout=3.0)
        deps['ratelimit_redis'] = 'ok'
    except Exception as exc:  # noqa: BLE001
        deps['ratelimit_redis'] = f'degraded: {type(exc).__name__}'

    return {
        'status': 'ok' if ok else 'degraded',
        'service': settings.PROJECT_NAME,
        'dependencies': deps,
    }

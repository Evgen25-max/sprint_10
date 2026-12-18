import asyncio
import logging
import logging.config
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from api.v1 import bookmarks, likes, reviews
from core.config import config
from core.logger import LOGGING
from db.postgres import check_postgres, close_postgres
from middleware.rate_limit import RateLimitMiddleware
from middleware.request_id import RequestIDMiddleware
from services.exceptions import (
    BookmarkNotFoundError,
    FilmNotFoundError,
    ForbiddenError,
    InvalidVoteError,
    LikeNotFoundError,
    ReviewAlreadyExistsError,
    ReviewNotFoundError,
    ReviewVoteNotFoundError,
)
from tracing import configure_tracer

logging.config.dictConfig(LOGGING)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info('Запуск %s...', config.PROJECT_NAME)

    # 1. PostgreSQL. Недоступен -> не стартуем.
    try:
        await check_postgres()
        logger.info('PostgreSQL доступен')
    except Exception as exc:
        logger.exception('PostgreSQL недоступен при старте')
        raise RuntimeError('PostgreSQL unavailable at startup') from exc

    # 2. auth-redis — КРИТИЧЕН (blacklist / user_ver).
    auth_redis = Redis(
        host=config.REDIS_AUTH_HOST,
        port=config.REDIS_AUTH_PORT,
        db=config.REDIS_AUTH_DB,
        password=config.REDIS_AUTH_PASSW,
        socket_connect_timeout=config.REDIS_CONNECT_TIMEOUT,
        socket_timeout=config.REDIS_SOCKET_TIMEOUT,
        decode_responses=True,
    )
    try:
        await auth_redis.ping()
        logger.info('Auth Redis доступен')
    except Exception as exc:
        logger.exception('Auth Redis недоступен при старте')
        await auth_redis.aclose()
        raise RuntimeError('Auth Redis unavailable at startup') from exc
    app.state.auth_redis = auth_redis

    ratelimit_redis = Redis(
        host=config.RATELIMIT_REDIS_HOST,
        port=config.RATELIMIT_REDIS_PORT,
        db=config.RATELIMIT_REDIS_DB,
        password=config.RATELIMIT_REDIS_PASSW,
        socket_connect_timeout=config.REDIS_CONNECT_TIMEOUT,
        socket_timeout=config.REDIS_SOCKET_TIMEOUT,
        decode_responses=True,
    )
    app.state.ratelimit_redis = ratelimit_redis
    try:
        await ratelimit_redis.ping()
        logger.info('Rate-limit Redis доступен')
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            'Rate-limit Redis недоступен при старте: %s. '
            'Лимиты временно fail-open, клиент переподключится сам.',
            exc,
        )

    logger.info('%s запущен', config.PROJECT_NAME)
    try:
        yield
    finally:
        logger.info('Остановка %s...', config.PROJECT_NAME)
        await auth_redis.aclose()
        await ratelimit_redis.aclose()
        await close_postgres()


app = FastAPI(
    title=config.PROJECT_NAME,
    version='1.0.0',
    docs_url='/api/v1/ugc-content/docs',
    redoc_url='/api/v1/ugc-content/redoc',
    openapi_url='/api/v1/ugc-content/openapi.json',
    lifespan=lifespan,
)

try:
    configure_tracer(service_name=config.PROJECT_NAME)
except Exception as exc:  # noqa: BLE001
    logger.warning('Не удалось настроить трассировку: %s', exc)

app.add_middleware(
    RateLimitMiddleware,
    max_requests=config.RATE_LIMIT_REQUESTS,
    window_seconds=config.RATE_LIMIT_PERIOD,
)
app.add_middleware(RequestIDMiddleware)
FastAPIInstrumentor.instrument_app(app)


def _error_response(request: Request, status_code: int, detail: str) -> JSONResponse:
    response = JSONResponse(status_code=status_code, content={'detail': detail})
    request_id = getattr(request.state, 'request_id', None)
    if request_id:
        response.headers['X-Request-Id'] = request_id
    return response


@app.exception_handler(FilmNotFoundError)
@app.exception_handler(LikeNotFoundError)
@app.exception_handler(BookmarkNotFoundError)
@app.exception_handler(ReviewNotFoundError)
@app.exception_handler(ReviewVoteNotFoundError)
async def not_found_handler(request: Request, exc: Exception) -> JSONResponse:
    return _error_response(request, 404, str(exc))


@app.exception_handler(ReviewAlreadyExistsError)
async def conflict_handler(request: Request, exc: Exception) -> JSONResponse:
    return _error_response(request, 409, str(exc))


@app.exception_handler(ForbiddenError)
async def forbidden_handler(request: Request, exc: Exception) -> JSONResponse:
    return _error_response(request, 403, str(exc))


@app.exception_handler(InvalidVoteError)
async def invalid_vote_handler(request: Request, exc: Exception) -> JSONResponse:
    return _error_response(request, 422, str(exc))


@app.exception_handler(SQLAlchemyError)
@app.exception_handler(RedisError)
async def storage_unavailable_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception('Хранилище недоступно: %s', exc)
    return _error_response(request, 503, 'Сервис временно недоступен. Попробуйте позднее.')


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception('Необработанная ошибка: %s', exc)
    return _error_response(request, 500, 'Внутренняя ошибка сервера')


app.include_router(likes.router, prefix='/api/v1/ugc-content')
app.include_router(reviews.router, prefix='/api/v1/ugc-content')
app.include_router(bookmarks.router, prefix='/api/v1/ugc-content')


@app.get('/health', tags=['system'])
async def health_check() -> dict:
    """Всегда 200: деградация зависимостей отражается в теле."""
    deps: dict[str, str] = {}
    ok = True

    try:
        await asyncio.wait_for(check_postgres(), timeout=3.0)
        deps['postgres'] = 'ok'
    except Exception as exc:  # noqa: BLE001
        deps['postgres'] = f'degraded: {type(exc).__name__}'
        ok = False

    try:
        await asyncio.wait_for(app.state.auth_redis.ping(), timeout=3.0)
        deps['auth_redis'] = 'ok'
    except Exception as exc:  # noqa: BLE001
        deps['auth_redis'] = f'degraded: {type(exc).__name__}'
        ok = False

    # rate-limit не критичен: на общий статус не влияет, но состояние видно.
    # Клиент теперь есть всегда, поэтому 'disabled' больше не встречается —
    # недоступность честно показывается как degraded.
    try:
        await asyncio.wait_for(app.state.ratelimit_redis.ping(), timeout=3.0)
        deps['ratelimit_redis'] = 'ok'
    except Exception as exc:  # noqa: BLE001
        deps['ratelimit_redis'] = f'degraded: {type(exc).__name__}'

    return {
        'status': 'ok' if ok else 'degraded',
        'service': config.PROJECT_NAME,
        'dependencies': deps,
    }

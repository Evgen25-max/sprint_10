"""Проверка JWT: подпись, blacklist, версия сессии. Fail-closed.

Источник истины для версии сессии — auth-service (auth.users.token_version).
Redis auth:user_ver — кэш и канал публикации. Если записи нет (потеря данных,
eviction, рестарт без persistence) или она повреждена, версию запрашиваем
у auth-service по internal API и пропускаем запрос только после сверки.

Два разных исхода проверки:
- «проверил и невалидно» -> 401 + WWW-Authenticate: клиенту нужен новый токен;
- «не смог проверить»    -> 503 + Retry-After: новый токен столкнётся с тем же
  сбоем, перелогин не поможет и только запутает пользователя.
Запрос при этом всё равно отклоняется — доступ без проверки не выдаём.
"""

import logging
from dataclasses import dataclass
from uuid import UUID

import httpx
import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from redis.exceptions import RedisError

from core.config import config

logger = logging.getLogger(__name__)

bearer_scheme = HTTPBearer(auto_error=False)

BLACKLIST_PREFIX = 'auth:blacklist'
USER_VER_PREFIX = 'auth:user_ver'


USER_VER_CACHE_TTL_SECONDS = 60
AUTH_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True)
class AuthUser:
    user_id: UUID
    is_superuser: bool = False


def _unauthorized(detail: str) -> HTTPException:
    """Проверка состоялась, токен недействителен."""
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={'WWW-Authenticate': 'Bearer'},
    )


def _verification_unavailable(detail: str) -> HTTPException:
    """Проверка невозможна: это сбой сервиса, а не окончание сессии.

    Без WWW-Authenticate — иначе клиент пойдёт перелогиниваться по кругу.
    """
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=detail,
        headers={'Retry-After': '1'},
    )


async def _fetch_version_from_auth(user_id: str, request_id: str | None) -> int:
    """Запрашивает token_version у auth-service.

    404 -> пользователя нет (в т.ч. удалён при объединении аккаунтов): 401.
    Недоступность/5xx/битый ответ -> проверить не удалось: 503.
    """
    url = f'{config.AUTH_SERVICE_URL}/api/v1/internal/users/{user_id}/token-version'
    headers = {'X-Internal-Key': config.INTERNAL_API_KEY}
    if request_id:
        headers['X-Request-Id'] = request_id

    try:
        async with httpx.AsyncClient(timeout=AUTH_TIMEOUT_SECONDS) as client:
            response = await client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        logger.warning('auth-service недоступен для сверки версии %s: %s', user_id, exc)
        raise _verification_unavailable('Не удалось подтвердить версию сессии') from exc

    if response.status_code == status.HTTP_404_NOT_FOUND:
        raise _unauthorized('Сессия недействительна: пользователь не найден')

    if response.status_code != status.HTTP_200_OK:
        logger.warning('auth-service вернул %s при сверке версии %s', response.status_code, user_id)
        raise _verification_unavailable('Не удалось подтвердить версию сессии')

    try:
        return int(response.json()['token_version'])
    except (ValueError, TypeError, KeyError) as exc:
        logger.error('Некорректный ответ auth-service для %s: %s', user_id, exc)
        raise _verification_unavailable('Не удалось подтвердить версию сессии') from exc


async def _resolve_version(
    redis: Redis,
    sub: str,
    raw_ver: str | None,
    request_id: str | None,
) -> int:
    """Версия из кэша; при промахе или повреждении — из auth-service."""
    if raw_ver is not None:
        try:
            return int(raw_ver)
        except (TypeError, ValueError):
            # Битый кэш не должен запирать валидного пользователя снаружи:
            # считаем промахом и идём к источнику истины.
            logger.warning(
                'Повреждённое значение auth:user_ver:%s (%r), сверяемся с auth-service',
                sub,
                raw_ver,
            )
    else:
        logger.info('auth:user_ver:%s отсутствует, сверяемся с auth-service', sub)

    version = await _fetch_version_from_auth(sub, request_id)
    try:
        await redis.setex(f'{USER_VER_PREFIX}:{sub}', USER_VER_CACHE_TTL_SECONDS, str(version))
    except RedisError as exc:
        # Сверка уже прошла успешно — закэшировать не удалось, это не отказ.
        logger.warning('Не удалось закэшировать user_ver:%s: %s', sub, exc)
    return version


async def optional_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AuthUser | None:
    """Анонимный режим для публичных чтений. Предъявленный битый токен -> 401."""
    if credentials is None:
        return None

    try:
        payload = jwt.decode(
            credentials.credentials,
            config.JWT_SECRET_KEY,
            algorithms=[config.JWT_ALGORITHM],
        )
    except jwt.PyJWTError as exc:
        raise _unauthorized('Невалидный токен') from exc

    if payload.get('type') != 'access':
        raise _unauthorized('Требуется access-токен')

    jti, sub = payload.get('jti'), payload.get('sub')
    if not jti or not sub:
        raise _unauthorized('Некорректная структура токена')

    redis = request.app.state.auth_redis
    try:
        blacklisted = bool(await redis.exists(f'{BLACKLIST_PREFIX}:{jti}'))
        raw_ver = await redis.get(f'{USER_VER_PREFIX}:{sub}')
    except RedisError as exc:
        # fail-closed по доступу, но 503 по semantics: сессия не закончилась,
        # её просто нечем проверить.
        logger.warning('Auth-redis недоступен, fail-closed: %s', exc)
        raise _verification_unavailable('Сервис аутентификации временно недоступен') from exc

    if blacklisted:
        raise _unauthorized('Токен отозван')

    current_ver = await _resolve_version(
        redis, sub, raw_ver, getattr(request.state, 'request_id', None)
    )

    try:
        token_ver = int(payload.get('ver', 1))
    except (TypeError, ValueError) as exc:
        raise _unauthorized('Некорректная версия токена') from exc

    if token_ver < current_ver:
        raise _unauthorized('Сессия недействительна: пароль был изменён')

    try:
        user_id = UUID(sub)
    except ValueError as exc:
        raise _unauthorized('Некорректный user_id в токене') from exc

    return AuthUser(user_id=user_id, is_superuser=bool(payload.get('is_superuser', False)))


async def require_user(user: AuthUser | None = Depends(optional_user)) -> AuthUser:
    if user is None:
        raise _unauthorized('Требуется аутентификация')
    return user

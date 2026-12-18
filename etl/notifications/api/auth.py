"""Проверка JWT: подпись, blacklist, версия сессии, права. Fail-closed.

Два разных исхода:
- «проверил и невалидно»   -> 401 + WWW-Authenticate (нужен новый токен);
- «не смог проверить»      -> 503 + Retry-After (перелогин не поможет).
Доступ без проверки не выдаётся ни в одном случае.

Источник истины для версии сессии — auth-service; auth-redis — кэш.
Промах/повреждение кэша не запирает пользователя снаружи: идём к источнику.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from uuid import UUID

import httpx
import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from redis.exceptions import RedisError

from common.context import get_request_id

logger = logging.getLogger(__name__)

bearer_scheme = HTTPBearer(auto_error=False)

BLACKLIST_PREFIX = 'auth:blacklist'
USER_VER_PREFIX = 'auth:user_ver'
PERMS_PREFIX = 'auth:perms'
USER_VER_TTL_SECONDS = 60
PERMS_TTL_SECONDS = 900

PERM_NOTIFICATION_MANAGE = 'notification.manage'


@dataclass(frozen=True)
class AuthUser:
    user_id: UUID
    is_superuser: bool = False


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={'WWW-Authenticate': 'Bearer'},
    )


def _unavailable(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=detail,
        headers={'Retry-After': '1'},
    )


def _forbidden(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


async def _auth_get(request: Request, path: str) -> dict | None:
    """None означает 404 (пользователя нет). Прочие сбои — 503."""
    client: httpx.AsyncClient = request.app.state.auth_http
    headers = {}
    request_id = get_request_id()
    if request_id:
        headers['X-Request-Id'] = request_id
    try:
        response = await client.get(path, headers=headers)
    except httpx.HTTPError as exc:
        logger.warning('auth-service недоступен (%s): %s', path, exc)
        raise _unavailable('Сервис аутентификации временно недоступен') from exc

    if response.status_code == status.HTTP_404_NOT_FOUND:
        return None
    if response.status_code != status.HTTP_200_OK:
        logger.warning('auth-service вернул %s на %s', response.status_code, path)
        raise _unavailable('Сервис аутентификации временно недоступен')
    try:
        return response.json()
    except ValueError as exc:
        raise _unavailable('Некорректный ответ сервиса аутентификации') from exc


async def _resolve_version(request: Request, sub: str, raw: str | None) -> int:
    redis: Redis = request.app.state.auth_redis
    if raw is not None:
        try:
            return int(raw)
        except (TypeError, ValueError):
            logger.warning('Повреждённый auth:user_ver:%s, сверяемся с auth-service', sub)

    data = await _auth_get(request, f'/api/v1/internal/users/{sub}/token-version')
    if data is None:
        raise _unauthorized('Сессия недействительна: пользователь не найден')
    try:
        version = int(data['token_version'])
    except (KeyError, TypeError, ValueError) as exc:
        raise _unavailable('Некорректный ответ сервиса аутентификации') from exc
    try:
        await redis.setex(f'{USER_VER_PREFIX}:{sub}', USER_VER_TTL_SECONDS, str(version))
    except RedisError as exc:
        # Сверка уже прошла: не удалось закэшировать — это не отказ в доступе.
        logger.warning('Не удалось закэшировать user_ver:%s: %s', sub, exc)
    return version


async def optional_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AuthUser | None:
    if credentials is None:
        return None
    settings = request.app.state.settings
    try:
        payload = jwt.decode(
            credentials.credentials,
            settings.JWT_SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
        )
    except jwt.PyJWTError as exc:
        raise _unauthorized('Невалидный токен') from exc

    if payload.get('type') != 'access':
        raise _unauthorized('Требуется access-токен')
    jti, sub = payload.get('jti'), payload.get('sub')
    if not jti or not sub:
        raise _unauthorized('Некорректная структура токена')

    redis: Redis = request.app.state.auth_redis
    try:
        blacklisted = bool(await redis.exists(f'{BLACKLIST_PREFIX}:{jti}'))
        raw_version = await redis.get(f'{USER_VER_PREFIX}:{sub}')
    except RedisError as exc:
        logger.warning('Auth-redis недоступен, fail-closed: %s', exc)
        raise _unavailable('Сервис аутентификации временно недоступен') from exc

    if blacklisted:
        raise _unauthorized('Токен отозван')

    current_version = await _resolve_version(request, sub, raw_version)
    try:
        token_version = int(payload.get('ver', 1))
    except (TypeError, ValueError) as exc:
        raise _unauthorized('Некорректная версия токена') from exc
    if token_version < current_version:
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


async def _permissions(request: Request, user_id: UUID) -> set[str]:
    """Кэш → internal API. Не смогли определить — 503, а не «пустые права»."""
    redis: Redis = request.app.state.auth_redis
    key = f'{PERMS_PREFIX}:{user_id}'
    try:
        cached = await redis.get(key)
    except RedisError as exc:
        logger.warning('Auth-redis недоступен для прав: %s', exc)
        cached = None
    if cached is not None:
        try:
            return set(json.loads(cached))
        except (TypeError, ValueError):
            logger.warning('Повреждённый кэш прав %s, идём в auth-service', user_id)

    data = await _auth_get(request, f'/api/v1/internal/users/{user_id}/permissions')
    if data is None:
        raise _unauthorized('Пользователь не найден')
    perms = {str(item) for item in data.get('permissions', [])}
    try:
        await redis.setex(key, PERMS_TTL_SECONDS, json.dumps(sorted(perms)))
    except RedisError as exc:
        logger.warning('Не удалось закэшировать права %s: %s', user_id, exc)
    return perms


async def check_permission(request: Request, user: AuthUser, codename: str) -> None:
    if user.is_superuser:
        return
    if codename not in await _permissions(request, user.user_id):
        raise _forbidden(f'Недостаточно прав: требуется {codename}')


def require_permission(codename: str):
    async def checker(request: Request, user: AuthUser = Depends(require_user)) -> AuthUser:
        await check_permission(request, user, codename)
        return user

    return checker


async def service_or_admin(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AuthUser | None:
    """Заявку принимает либо сервис по X-Internal-Key, либо админ по JWT.

    None в ответе означает «вызов от сервиса»: user_id берётся из тела,
    а не из токена, поэтому подмена субъекта здесь невозможна по контракту.
    """
    from api.deps import internal_key_from_request, verify_internal_key_value

    if internal_key_from_request(request) is not None:
        verify_internal_key_value(request)
        return None
    user = await optional_user(request, credentials)
    if user is None:
        raise _unauthorized('Требуется аутентификация или X-Internal-Key')
    await check_permission(request, user, PERM_NOTIFICATION_MANAGE)
    return user

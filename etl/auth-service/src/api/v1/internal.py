
"""Внутренние эндпоинты для service-to-service.
Защищены служебным ключом X-Internal-Key.
"""
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import config
from db.postgres import get_session
from db_work.postgres_users import PostgresUserRepository
from models.auth_models import User
from services.custom_exception import UserNotFoundError
from services.rbac import RBACService, get_rbac_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix='/internal', tags=['Internal API'])

MAX_AUDIENCE_PAGE = 5000


async def verify_internal_key(
    x_internal_key: str = Header(None, alias='X-Internal-Key'),
) -> None:
    """Проверяет служебный ключ для внутренних запросов."""
    if not x_internal_key or x_internal_key != config.INTERNAL_API_KEY:
        logger.warning('Попытка доступа к internal API без валидного ключа')
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail='Invalid or missing internal API key',
        )


@router.get(
    '/users/{user_id}/permissions',
    summary='Служебный эндпоинт: получить права пользователя',
    dependencies=[Depends(verify_internal_key)],
)
async def get_user_permissions_internal(
    user_id: UUID,
    rbac_service: RBACService = Depends(get_rbac_service),
) -> dict:
    """Возвращает права пользователя для внутренних сервисов."""
    permissions = await rbac_service.get_user_permissions(user_id)
    return {'permissions': list(permissions)}


@router.get(
    '/users/{user_id}/token-version',
    summary='Служебный эндпоинт: актуальная версия токенов пользователя',
    dependencies=[Depends(verify_internal_key)],
)
async def get_user_token_version_internal(
    user_id: UUID,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Возвращает token_version из БД — источник истины для инвалидации сессий."""
    user = await PostgresUserRepository(session).get_by_id(user_id)
    if user is None:
        raise UserNotFoundError(str(user_id))
    return {'user_id': str(user.id), 'token_version': int(user.token_version)}


@router.post(
    '/users/contacts',
    summary='Батч контактов пользователей для сервиса уведомлений',
    dependencies=[Depends(verify_internal_key)],
)
async def get_users_contacts(
    body: dict,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Возвращает email, first_name, last_name для списка user_ids.

    Контракт:
      запрос:  {"user_ids": ["uuid1", "uuid2", ...]}
      ответ:   {"users": [{"id": "uuid1", "email": "...", "first_name": "...", "last_name": "..."}, ...]}

    Отсутствующие пользователи НЕ попадают в ответ (не 404):
    воркер уведомлений интерпретирует это как «пользователь удалён».
    """
    raw_ids = body.get('user_ids', [])
    if not isinstance(raw_ids, list) or not raw_ids:
        return {'users': []}

    try:
        user_ids = [UUID(str(uid)) for uid in raw_ids]
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail='Некорректный формат user_ids')

    stmt = select(User.id, User.email, User.first_name, User.last_name).where(
        User.id.in_(user_ids)
    )
    result = await session.execute(stmt)
    users = []
    for row in result.all():
        users.append({
            'id': str(row.id),
            'email': row.email,
            'first_name': row.first_name or '',
            'last_name': row.last_name or '',
        })
    return {'users': users}


@router.get(
    '/users',
    summary='Keyset-пагинация всех пользователей (для массовых рассылок)',
    dependencies=[Depends(verify_internal_key)],
)
async def list_users_keyset(
    after: UUID | None = Query(None, description='Курсор: id последнего элемента предыдущей страницы'),
    limit: int = Query(500, ge=1, le=MAX_AUDIENCE_PAGE, description='Размер страницы'),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Возвращает список id пользователей с keyset-пагинацией.

    Контракт:
      ответ: {"ids": ["uuid1", "uuid2", ...], "next_after": "uuid_last" | null}

    next_after = None означает, что это последняя страница.
    """
    stmt = select(User.id).order_by(User.id)
    if after is not None:
        stmt = stmt.where(User.id > after)
    stmt = stmt.limit(limit)

    result = await session.execute(stmt)
    ids = [str(row.id) for row in result.all()]

    return {
        'ids': ids,
        'next_after': ids[-1] if len(ids) == limit else None,
    }
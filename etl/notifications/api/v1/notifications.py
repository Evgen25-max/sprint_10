from uuid import UUID

from fastapi import APIRouter, Depends, Query

from api.auth import AuthUser, require_user
from api.deps import Pagination, get_service
from api.schemas import NotificationOut, NotificationPageOut
from api.services import NotificationService

router = APIRouter(tags=['Notifications'])


@router.get('/me', response_model=NotificationPageOut, summary='Мои уведомления')
async def my_notifications(
    unread_only: bool = Query(False, description='Только доставленные и непрочитанные'),
    pagination: Pagination = Depends(),
    user: AuthUser = Depends(require_user),
    service: NotificationService = Depends(get_service),
) -> NotificationPageOut:
    return await service.list_my(user.user_id, pagination.page, pagination.page_size, unread_only)


@router.post(
    '/me/{notification_id}/read',
    response_model=NotificationOut,
    summary='Отметить прочитанным (идемпотентно)',
)
async def mark_read(
    notification_id: UUID,
    user: AuthUser = Depends(require_user),
    service: NotificationService = Depends(get_service),
) -> NotificationOut:
    return await service.mark_read(user.user_id, notification_id)

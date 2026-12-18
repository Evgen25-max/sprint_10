from fastapi import APIRouter, Depends, Query, status

from api.auth import PERM_NOTIFICATION_MANAGE, AuthUser, require_permission
from api.deps import get_service
from api.schemas import TemplateIn, TemplateOut
from api.services import NotificationService
from common.contracts import Channel

router = APIRouter(tags=['Templates'])


@router.get('/templates', response_model=list[TemplateOut], summary='Активные шаблоны')
async def list_templates(
    channel: Channel | None = Query(None),
    _: AuthUser = Depends(require_permission(PERM_NOTIFICATION_MANAGE)),
    service: NotificationService = Depends(get_service),
) -> list[TemplateOut]:
    return await service.list_templates(channel)


@router.post(
    '/templates',
    response_model=TemplateOut,
    status_code=status.HTTP_201_CREATED,
    summary='Новая версия шаблона (старая деактивируется)',
)
async def create_template(
    body: TemplateIn,
    _: AuthUser = Depends(require_permission(PERM_NOTIFICATION_MANAGE)),
    service: NotificationService = Depends(get_service),
) -> TemplateOut:
    return await service.create_template(body)

from uuid import UUID

from fastapi import APIRouter, Depends, status

from api.auth import PERM_NOTIFICATION_MANAGE, AuthUser, require_permission
from api.deps import get_service
from api.schemas import CampaignCreatedOut, CampaignIn, CampaignOut
from api.services import NotificationService

router = APIRouter(tags=['Campaigns'])


@router.post(
    '/campaigns',
    response_model=CampaignCreatedOut,
    status_code=status.HTTP_201_CREATED,
    summary='Массовая рассылка по всем пользователям',
)
async def create_campaign(
    body: CampaignIn,
    user: AuthUser = Depends(require_permission(PERM_NOTIFICATION_MANAGE)),
    service: NotificationService = Depends(get_service),
) -> CampaignCreatedOut:
    return await service.create_campaign(body, created_by=user.user_id)


@router.get(
    '/campaigns/{campaign_id}',
    response_model=CampaignOut,
    summary='Прогресс рассылки',
)
async def get_campaign(
    campaign_id: UUID,
    _: AuthUser = Depends(require_permission(PERM_NOTIFICATION_MANAGE)),
    service: NotificationService = Depends(get_service),
) -> CampaignOut:
    return await service.get_campaign(campaign_id)

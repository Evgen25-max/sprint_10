"""Бизнес-логика API. Владеет транзакциями: запись + outbox коммитятся вместе."""

from __future__ import annotations

import logging
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from api import metrics
from api.schemas import (
    AcceptedOut,
    CampaignCreatedOut,
    CampaignIn,
    CampaignOut,
    EventAcceptedOut,
    FreeFormEventIn,
    NotificationOut,
    NotificationPageOut,
    TemplateIn,
    TemplateOut,
)
from common import intake
from common.contracts import DomainEvent
from common.errors import NotFoundError
from common.render import validate_template

logger = logging.getLogger(__name__)


class NotificationService:
    def __init__(self, session: AsyncSession) -> None:
        from api.repo import CampaignsRepo, NotificationsRepo, TemplatesRepo

        self._session = session
        self.notifications = NotificationsRepo(session)
        self.templates = TemplatesRepo(session)
        self.campaigns = CampaignsRepo(session)

    async def _commit(self) -> None:
        try:
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise

    # ---------------- Заявки ----------------

    async def send_free_form(self, body: FreeFormEventIn) -> AcceptedOut:
        if body.template_code:
            template = await self.templates.get_active(
                body.template_code, body.channel, body.locale
            )
            if template is None:
                raise NotFoundError(
                    f'Шаблон {body.template_code}/{body.channel}/{body.locale} не найден'
                )
        # Синтаксис проверяем сейчас: ошибка автора — это 422, а не DLQ потом.
        if body.subject:
            validate_template(body.subject, field='subject')
        if body.text:
            validate_template(body.text, field='text')
        key = f'custom:{body.event_id}' if body.event_id else f'custom:{uuid4()}'
        notification_id, duplicated = await intake.create_notification(
            self._session,
            user_id=body.user_id,
            channel=body.channel,
            category='custom',
            locale=body.locale,
            template_code=body.template_code,
            idempotency_key=key,
            context=body.context,
            subject_override=body.subject,
            body_override=body.text,
        )
        await self._commit()
        if duplicated:
            metrics.DEDUP.labels('notification').inc()
        else:
            metrics.NOTIFICATIONS.labels(body.channel, 'custom').inc()
        return AcceptedOut(
            notification_id=notification_id, idempotency_key=key, deduplicated=duplicated
        )

    async def accept_event(self, event: DomainEvent) -> EventAcceptedOut:
        result = await intake.accept_domain_event(self._session, event)
        await self._commit()
        metrics.EVENTS.labels(event.source, result.status).inc()
        if result.status == 'duplicate':
            metrics.DEDUP.labels('event').inc()
        return EventAcceptedOut(
            result=result.status,
            notification_id=result.notification_id,
            campaign_id=result.campaign_id,
            cancelled=result.cancelled,
            reason=result.reason,
        )

    # ---------------- Кампании ----------------

    async def create_campaign(
        self, body: CampaignIn, created_by: UUID | None
    ) -> CampaignCreatedOut:
        template = await self.templates.get_active(body.template_code, body.channel, body.locale)
        if template is None:
            raise NotFoundError(
                f'Шаблон {body.template_code}/{body.channel}/{body.locale} не найден'
            )
        validate_template(template['subject'], field='template.subject')
        validate_template(template['body'], field='template.body')
        campaign_id = await intake.create_campaign(
            self._session,
            name=body.name,
            template_code=body.template_code,
            channel=body.channel,
            locale=body.locale,
            context=body.context,
            batch_size=body.batch_size,
            created_by=created_by,
        )
        await self._commit()
        metrics.CAMPAIGNS.inc()
        return CampaignCreatedOut(id=campaign_id, status='pending')

    async def get_campaign(self, campaign_id: UUID) -> CampaignOut:
        row = await self.campaigns.get(campaign_id)
        if row is None:
            raise NotFoundError(f'Кампания {campaign_id} не найдена')
        row['delivery_stats'] = await self.campaigns.delivery_stats(campaign_id)
        return CampaignOut.model_validate(row)

    # ---------------- Шаблоны ----------------

    async def list_templates(self, channel: str | None) -> list[TemplateOut]:
        rows = await self.templates.list_active(channel)
        return [TemplateOut.model_validate(row) for row in rows]

    async def create_template(self, body: TemplateIn) -> TemplateOut:
        validate_template(body.subject, field='subject')
        validate_template(body.body, field='body')
        version = await self.templates.next_version(body.code, body.channel, body.locale)
        await self.templates.deactivate(body.code, body.channel, body.locale)
        row = await self.templates.create(
            code=body.code,
            channel=body.channel,
            locale=body.locale,
            version=version,
            subject=body.subject,
            body=body.body,
        )
        await self._commit()
        metrics.TEMPLATES.labels(body.channel).inc()
        return TemplateOut.model_validate(row)

    # ---------------- Личный кабинет ----------------

    async def list_my(
        self, user_id: UUID, page: int, page_size: int, unread_only: bool
    ) -> NotificationPageOut:
        """items, total и unread — из одного снапшота (REPEATABLE READ).

        Иначе конкурентная доставка/прочтение дают ответ вида
        «items есть, total=0» — тот же дефект, что закрывали в ugc-content.
        """
        await self._session.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
        try:
            rows = await self.notifications.list_by_user(
                user_id, page_size, (page - 1) * page_size, unread_only
            )
            total = await self.notifications.count_by_user(user_id, unread_only)
            unread = await self.notifications.count_unread(user_id)
        except Exception:
            await self._session.rollback()
            raise
        await self._session.commit()
        return NotificationPageOut(
            items=[NotificationOut.model_validate(row) for row in rows],
            total=total,
            page=page,
            page_size=page_size,
            unread=unread,
        )

    async def mark_read(self, user_id: UUID, notification_id: UUID) -> NotificationOut:
        row = await self.notifications.get_owned(notification_id, user_id)
        if row is None:
            # Чужое уведомление неотличимо от несуществующего: не раскрываем факт.
            raise NotFoundError(f'Уведомление {notification_id} не найдено')
        if row['read_at'] is None:
            await self.notifications.mark_read(notification_id, user_id)
            row = await self.notifications.get_owned(notification_id, user_id)
        await self._commit()
        return NotificationOut.model_validate(row)

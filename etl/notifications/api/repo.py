"""Запросы к БД. Репозитории не коммитят — транзакцией владеет сервис."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import Campaign, Notification, Template

_NOTIFICATION_COLUMNS = (
    Notification.id,
    Notification.channel,
    Notification.category,
    Notification.template_code,
    Notification.subject,
    Notification.body,
    Notification.status,
    Notification.created_at,
    Notification.sent_at,
    Notification.read_at,
)
_TEMPLATE_COLUMNS = (
    Template.id,
    Template.code,
    Template.channel,
    Template.locale,
    Template.version,
    Template.subject,
    Template.body,
    Template.is_active,
    Template.created_at,
)


class NotificationsRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def _filters(self, user_id: UUID, unread_only: bool):
        conditions = [Notification.user_id == user_id]
        if unread_only:
            conditions.extend([Notification.read_at.is_(None), Notification.status == 'sent'])
        return conditions

    async def list_by_user(
        self, user_id: UUID, limit: int, offset: int, unread_only: bool = False
    ) -> list[dict[str, Any]]:
        stmt = (
            select(*_NOTIFICATION_COLUMNS)
            .where(*self._filters(user_id, unread_only))
            .order_by(Notification.created_at.desc(), Notification.id)
            .limit(limit)
            .offset(offset)
        )
        return [dict(row) for row in (await self._session.execute(stmt)).mappings().all()]

    async def count_by_user(self, user_id: UUID, unread_only: bool = False) -> int:
        stmt = (
            select(func.count())
            .select_from(Notification)
            .where(*self._filters(user_id, unread_only))
        )
        return int((await self._session.execute(stmt)).scalar_one())

    async def count_unread(self, user_id: UUID) -> int:
        return await self.count_by_user(user_id, unread_only=True)

    async def get_owned(self, notification_id: UUID, user_id: UUID) -> dict[str, Any] | None:
        stmt = select(*_NOTIFICATION_COLUMNS).where(
            Notification.id == notification_id, Notification.user_id == user_id
        )
        row = (await self._session.execute(stmt)).mappings().one_or_none()
        return dict(row) if row is not None else None

    async def mark_read(self, notification_id: UUID, user_id: UUID) -> bool:
        stmt = (
            update(Notification)
            .where(
                Notification.id == notification_id,
                Notification.user_id == user_id,
                Notification.read_at.is_(None),
            )
            .values(read_at=func.now(), updated_at=func.now())
            .returning(Notification.id)
        )
        return (await self._session.execute(stmt)).first() is not None


class TemplatesRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_active(self, channel: str | None = None) -> list[dict[str, Any]]:
        stmt = select(*_TEMPLATE_COLUMNS).where(Template.is_active.is_(True))
        if channel:
            stmt = stmt.where(Template.channel == channel)
        stmt = stmt.order_by(Template.code, Template.channel, Template.locale)
        return [dict(row) for row in (await self._session.execute(stmt)).mappings().all()]

    async def get_active(self, code: str, channel: str, locale: str) -> dict[str, Any] | None:
        stmt = select(*_TEMPLATE_COLUMNS).where(
            Template.code == code,
            Template.channel == channel,
            Template.locale == locale,
            Template.is_active.is_(True),
        )
        row = (await self._session.execute(stmt)).mappings().one_or_none()
        return dict(row) if row is not None else None

    async def next_version(self, code: str, channel: str, locale: str) -> int:
        stmt = select(func.coalesce(func.max(Template.version), 0)).where(
            Template.code == code, Template.channel == channel, Template.locale == locale
        )
        return int((await self._session.execute(stmt)).scalar_one()) + 1

    async def deactivate(self, code: str, channel: str, locale: str) -> None:
        """Снимаем активность ДО вставки: частичный UNIQUE допускает одну активную."""
        await self._session.execute(
            update(Template)
            .where(
                Template.code == code,
                Template.channel == channel,
                Template.locale == locale,
                Template.is_active.is_(True),
            )
            .values(is_active=False, updated_at=func.now())
        )

    async def create(
        self, *, code: str, channel: str, locale: str, version: int, subject: str, body: str
    ) -> dict[str, Any]:
        stmt = (
            insert(Template)
            .values(
                code=code,
                channel=channel,
                locale=locale,
                version=version,
                subject=subject,
                body=body,
                is_active=True,
            )
            .returning(*_TEMPLATE_COLUMNS)
        )
        return dict((await self._session.execute(stmt)).mappings().one())


class CampaignsRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, campaign_id: UUID) -> dict[str, Any] | None:
        stmt = select(
            Campaign.id,
            Campaign.name,
            Campaign.template_code,
            Campaign.channel,
            Campaign.locale,
            Campaign.status,
            Campaign.batch_size,
            Campaign.cursor_after,
            Campaign.recipients_created,
            Campaign.pages_done,
            Campaign.created_at,
            Campaign.started_at,
            Campaign.finished_at,
            Campaign.last_error,
        ).where(Campaign.id == campaign_id)
        row = (await self._session.execute(stmt)).mappings().one_or_none()
        return dict(row) if row is not None else None

    async def delivery_stats(self, campaign_id: UUID) -> dict[str, int]:
        stmt = (
            select(Notification.status, func.count())
            .where(Notification.campaign_id == campaign_id)
            .group_by(Notification.status)
        )
        return {
            str(status): int(count) for status, count in (await self._session.execute(stmt)).all()
        }

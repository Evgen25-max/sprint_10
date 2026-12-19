"""Доступ к БД воркера. Репозиторий не коммитит — владеет вызывающий."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import Campaign, Delivery, Notification, Template

TERMINAL_STATUSES = ('sent', 'skipped_no_contact', 'cancelled')
CAMPAIGN_ACTIVE_STATUSES = ('pending', 'running')


class WorkerRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ---------------- Уведомления ----------------

    async def get_notification(self, notification_id: UUID) -> Notification | None:
        return (
            await self._session.execute(
                select(Notification).where(Notification.id == notification_id)
            )
        ).scalar_one_or_none()

    async def claim_attempt(
        self,
        notification_id: UUID,
        attempt: int,
        *,
        stale_after_seconds: int = 30,
    ) -> bool:
        """Атомарный захват попытки с арендой (ревью №1).

        Захват разрешён, если:
        - уведомление не в терминальном статусе;
        - attempts <= attempt (более новая попытка уже идёт — отказ);
        - нет СВЕЖЕГО захвата: status='sending' с недавним updated_at значит,
          что другой воркер прямо сейчас отправляет это письмо;
        - по этой попытке нет записи об успешной доставке.

        Просроченный захват (воркер умер сразу после записи 'sending',
        до отправки) автоматически переоткрывается через stale_after_seconds.
        Без этого повтор задачи навсегда упирался в attempts == attempt,
        обработчик ack'ал сообщение — и письмо терялось без отправки.
        """
        lease = text(f"interval '{int(stale_after_seconds)} seconds'")
        stmt = (
            update(Notification)
            .where(
                Notification.id == notification_id,
                Notification.status.notin_(TERMINAL_STATUSES),
                Notification.attempts <= attempt,
                or_(
                    Notification.status != 'sending',
                    Notification.updated_at < func.now() - lease,
                ),
                ~select(Delivery.id)
                .where(
                    Delivery.notification_id == notification_id,
                    Delivery.attempt == attempt,
                    Delivery.status == 'sent',
                )
                .exists(),
            )
            .values(status='sending', attempts=attempt, updated_at=func.now())
            .returning(Notification.id)
        )
        return (await self._session.execute(stmt)).first() is not None

    async def delivery_sent(self, notification_id: UUID, attempt: int) -> bool:
        stmt = select(Delivery.id).where(
            Delivery.notification_id == notification_id,
            Delivery.attempt == attempt,
            Delivery.status == 'sent',
        )
        return (await self._session.execute(stmt)).first() is not None

    async def _write_delivery(
        self,
        notification_id: UUID,
        attempt: int,
        channel: str,
        provider: str,
        status: str,
        error: str | None,
        provider_message_id: str | None,
        duration_ms: int | None,
    ) -> None:
        stmt = (
            pg_insert(Delivery)
            .values(
                notification_id=notification_id,
                attempt=attempt,
                channel=channel,
                provider=provider,
                status=status,
                error=error,
                provider_message_id=provider_message_id,
                duration_ms=duration_ms,
            )
            .on_conflict_do_update(
                constraint='uq_deliveries_notification_attempt',
                set_={
                    'status': status,
                    'error': error,
                    'provider': provider,
                    'provider_message_id': provider_message_id,
                    'duration_ms': duration_ms,
                },
            )
        )
        await self._session.execute(stmt)

    async def finish_sent(
        self,
        notification: Notification,
        *,
        attempt: int,
        subject: str,
        body: str,
        provider: str,
        provider_message_id: str | None,
        duration_ms: int,
    ) -> None:
        await self._write_delivery(
            notification.id,
            attempt,
            notification.channel,
            provider,
            'sent',
            None,
            provider_message_id,
            duration_ms,
        )
        await self._session.execute(
            update(Notification)
            .where(Notification.id == notification.id)
            .values(
                status='sent',
                subject=subject,
                body=body,
                sent_at=func.now(),
                last_error=None,
                updated_at=func.now(),
            )
        )

    async def finish_skipped(
        self,
        notification: Notification,
        *,
        attempt: int,
        status: str,
        reason: str,
    ) -> None:
        await self._write_delivery(
            notification.id,
            attempt,
            notification.channel,
            'none',
            'skipped',
            reason,
            None,
            None,
        )
        await self._session.execute(
            update(Notification)
            .where(Notification.id == notification.id)
            .values(status=status, last_error=reason, updated_at=func.now())
        )

    async def finish_failed(
        self,
        notification: Notification,
        *,
        attempt: int,
        reason: str,
        provider: str = 'none',
    ) -> None:
        await self._write_delivery(
            notification.id,
            attempt,
            notification.channel,
            provider,
            'failed',
            reason,
            None,
            None,
        )
        await self._session.execute(
            update(Notification)
            .where(Notification.id == notification.id)
            .values(status='failed', last_error=reason, updated_at=func.now())
        )

    async def finalize_dead_delivery(
        self,
        notification_id: UUID,
        attempt: int,
        reason: str,
    ) -> str | None:
        """Финализация при уводе задачи в DLQ. Возвращает итоговый статус.

        None — строки нет или она уже терминальна: перезаписывать нельзя,
        иначе успешная доставка могла бы стать 'failed'.
        Отдельная ветка recovery: если попытка успела отправить письмо, но
        коммит сорвался, в журнале есть deliveries(sent) — восстанавливаем
        'sent', а не пишем отказ поверх факта отправки.
        """
        notification = await self.get_notification(notification_id)
        if notification is None or notification.status in TERMINAL_STATUSES:
            return None
        if await self.delivery_sent(notification_id, attempt):
            await self.finish_sent(
                notification,
                attempt=attempt,
                subject=notification.subject,
                body=notification.body,
                provider='recovered',
                provider_message_id=None,
                duration_ms=0,
            )
            return 'sent'
        await self.finish_failed(notification, attempt=attempt, reason=reason)
        return 'failed'

    # ---------------- Шаблоны и кампании ----------------

    async def get_template(self, code: str, channel: str, locale: str) -> Template | None:
        return (
            await self._session.execute(
                select(Template).where(
                    Template.code == code,
                    Template.channel == channel,
                    Template.locale == locale,
                    Template.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()

    async def get_campaign(self, campaign_id: UUID) -> Campaign | None:
        return (
            await self._session.execute(select(Campaign).where(Campaign.id == campaign_id))
        ).scalar_one_or_none()

    async def lock_campaign(self, campaign_id: UUID) -> Campaign | None:
        return (
            await self._session.execute(
                select(Campaign).where(Campaign.id == campaign_id).with_for_update()
            )
        ).scalar_one_or_none()

    async def start_campaign(self, campaign_id: UUID) -> None:
        await self._session.execute(
            update(Campaign)
            .where(Campaign.id == campaign_id, Campaign.status == 'pending')
            .values(status='running', started_at=func.now(), updated_at=func.now())
        )

    async def advance_campaign(
        self,
        campaign_id: UUID,
        *,
        last_id: UUID | None,
        created: int,
        completed: bool,
    ) -> None:
        """Курсор монотонен: GREATEST не даёт откатить его при гонке двух воркеров."""
        values: dict = {
            'recipients_created': Campaign.recipients_created + created,
            'pages_done': Campaign.pages_done + 1,
            'updated_at': func.now(),
        }
        if last_id is not None:
            values['cursor_after'] = func.greatest(Campaign.cursor_after, last_id)
        if completed:
            values.update(status='completed', finished_at=func.now())
        await self._session.execute(
            update(Campaign).where(Campaign.id == campaign_id).values(**values)
        )

    async def fail_campaign(self, campaign_id: UUID, error: str) -> None:
        await self._session.execute(
            update(Campaign)
            .where(Campaign.id == campaign_id)
            .values(
                status='failed',
                last_error=error[:500],
                finished_at=func.now(),
                updated_at=func.now(),
            )
        )

    async def finalize_dead_campaign(self, campaign_id: UUID, reason: str) -> bool:
        """Отказ только для активной кампании: completed/cancelled не перезаписываем."""
        stmt = (
            update(Campaign)
            .where(
                Campaign.id == campaign_id,
                Campaign.status.in_(CAMPAIGN_ACTIVE_STATUSES),
            )
            .values(
                status='failed',
                last_error=reason[:500],
                finished_at=func.now(),
                updated_at=func.now(),
            )
            .returning(Campaign.id)
        )
        return (await self._session.execute(stmt)).first() is not None

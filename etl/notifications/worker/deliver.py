"""Доставка одного уведомления.

Порядок шагов и почему именно так:
TX1  атомарный захват попытки с арендой (ревью №1) — повтор не отправит
     дважды, а просроченный захват умершего воркера переоткрывается;
HTTP контакт получателя и данные фильма — вне транзакции;
рендер Jinja2 в песочнице (локаль — из записи уведомления, ревью №3);
отправка адаптером;
TX2  deliveries + notifications.status, затем ack.

Честно о гарантиях: между отправкой и TX2 возможен сбой — тогда письмо
уйдёт повторно при переотправке задачи (at-least-once). Детерминированный
Message-ID сужает окно дублей. Если захват принадлежит другому воркеру
(аренда свежая), молча ack'ать НЕЛЬЗЯ: при смерти владельца письмо
потеряется. Бросаем TransientError — задача вернётся после истечения аренды.
"""

from __future__ import annotations

import logging
from uuid import UUID

from common.contracts import DeliverTask
from common.errors import (
    InvalidTaskError,
    RecipientNotFoundError,
    TemplateNotFoundError,
    TransientError,
)
from common.logger import mask_pii
from common.render import render
from db.postgres import session_scope
from worker import metrics
from worker.clients import AuthClient, CatalogClient
from worker.repo import TERMINAL_STATUSES, WorkerRepo
from worker.senders import Sender

logger = logging.getLogger(__name__)


class DeliverHandler:
    def __init__(
        self,
        auth: AuthClient,
        catalog: CatalogClient,
        senders: dict[str, Sender],
        default_locale: str = 'ru',
        claim_stale_seconds: int = 30,
    ) -> None:
        self._auth = auth
        self._catalog = catalog
        self._senders = senders
        self._default_locale = default_locale
        self._claim_stale_seconds = claim_stale_seconds

    async def __call__(
        self,
        task: DeliverTask,
        attempt: int,
        *,
        claim_stale_seconds: int | None = None,
    ) -> None:
        stale = self._claim_stale_seconds if claim_stale_seconds is None else claim_stale_seconds
        async with session_scope() as session:
            repo = WorkerRepo(session)
            notification = await repo.get_notification(task.notification_id)
            if notification is None:
                raise InvalidTaskError(f'Уведомление {task.notification_id} не найдено')
            if notification.status in TERMINAL_STATUSES:
                metrics.DUPLICATES.labels('notification').inc()
                return
            if not await repo.claim_attempt(notification.id, attempt, stale_after_seconds=stale):
                if await repo.delivery_sent(notification.id, attempt):
                    await repo.finish_sent(
                        notification,
                        attempt=attempt,
                        subject=notification.subject,
                        body=notification.body,
                        provider='recovered',
                        provider_message_id=None,
                        duration_ms=0,
                    )
                    metrics.DUPLICATES.labels('attempt').inc()
                    return
                # Захват принадлежит другому воркеру или аренда ещё не истекла.
                # Молча ack'ать нельзя: если владелец умер, письмо потеряется.
                # TransientError уводит задачу в retry — после истечения аренды
                # попытка будет захвачена повторно и письмо уйдёт.
                raise TransientError(
                    f'Попытка {attempt} уведомления {notification.id} уже захвачена, '
                    'ждём истечения аренды'
                )
            channel = notification.channel
            template_code = notification.template_code
            context = dict(notification.context)
            campaign_id = notification.campaign_id
            # Локаль из записи уведомления (ревью №3). Кампанийный override
            # сохранён для строк, созданных до миграции 0003.
            locale = notification.locale or self._default_locale
            if campaign_id is not None:
                campaign = await repo.get_campaign(campaign_id)
                if campaign is not None:
                    locale = campaign.locale
        try:
            contact = await self._auth.contact(task.user_id)
        except RecipientNotFoundError as exc:
            await self._finish_failed(task, attempt, str(exc), 'recipient_not_found')
            return
        recipient = contact.recipient(channel)
        if not recipient:
            await self._finish_skipped(
                task,
                attempt,
                'skipped_no_contact',
                f'Нет контакта для канала {channel}',
                'no_contact',
            )
            return
        film_id = context.get('film_id')
        if film_id and 'film_title' not in context:
            film = await self._catalog.film(UUID(str(film_id)))
            if film is None:
                await self._finish_skipped(
                    task,
                    attempt,
                    'cancelled',
                    'Фильм удалён из каталога',
                    'film_deleted',
                )
                return
            context['film_title'] = film.get('title') or 'без названия'
            context['film_rating'] = film.get('rating') if film.get('rating') is not None else '—'
        render_context = {
            **context,
            'first_name': contact.first_name,
            'last_name': contact.last_name,
        }
        subject, body = await self._render(task, template_code, channel, locale, render_context)
        sender = self._senders[channel]
        with metrics.DELIVER_LATENCY.labels(channel).time():
            result = await sender.send(
                recipient=recipient,
                subject=subject,
                body=body,
                message_id=f'<{task.notification_id}@notifications>',
            )
        async with session_scope() as session:
            repo = WorkerRepo(session)
            notification = await repo.get_notification(task.notification_id)
            if notification is None:
                raise InvalidTaskError(f'Уведомление {task.notification_id} исчезло')
            await repo.finish_sent(
                notification,
                attempt=attempt,
                subject=subject,
                body=body,
                provider=result.provider,
                provider_message_id=result.provider_message_id,
                duration_ms=result.duration_ms,
            )
        metrics.SENT.labels(channel, result.provider).inc()
        logger.info(
            'Уведомление %s отправлено [%s/%s] to=%s',
            task.notification_id,
            channel,
            result.provider,
            mask_pii(recipient),
        )

    async def _render(
        self,
        task: DeliverTask,
        template_code: str | None,
        channel: str,
        locale: str,
        context: dict,
    ) -> tuple[str, str]:
        """Свободный формат перекрывает шаблон: subject/text пришли от сервиса."""
        if task.subject_override and task.body_override:
            return render(task.subject_override, context), render(task.body_override, context)
        if not template_code:
            raise InvalidTaskError('Задача без шаблона и без subject/text')
        async with session_scope() as session:
            template = await WorkerRepo(session).get_template(template_code, channel, locale)
        if template is None:
            raise TemplateNotFoundError(f'{template_code}/{channel}/{locale}')
        return render(template.subject, context), render(template.body, context)

    async def _finish_skipped(
        self,
        task: DeliverTask,
        attempt: int,
        status: str,
        reason: str,
        label: str,
    ) -> None:
        """Не ошибка доставки: контакта нет или объект анонса исчез."""
        async with session_scope() as session:
            repo = WorkerRepo(session)
            notification = await repo.get_notification(task.notification_id)
            if notification is not None:
                await repo.finish_skipped(
                    notification, attempt=attempt, status=status, reason=reason
                )
        metrics.SKIPPED.labels(task.channel, label).inc()
        logger.info('Уведомление %s: %s (%s)', task.notification_id, status, reason)

    async def _finish_failed(
        self,
        task: DeliverTask,
        attempt: int,
        reason: str,
        label: str,
    ) -> None:
        """Безнадёжный исход по данным: ретраить нечего, в DLQ не отправляем."""
        async with session_scope() as session:
            repo = WorkerRepo(session)
            notification = await repo.get_notification(task.notification_id)
            if notification is not None:
                await repo.finish_failed(notification, attempt=attempt, reason=reason)
        metrics.FAILED.labels(task.channel, label).inc()
        logger.warning('Уведомление %s: failed (%s)', task.notification_id, reason)

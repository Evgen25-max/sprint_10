"""Приём заявок: единственная точка записи «бизнес-данные + задача в outbox».

Используется и HTTP-API, и Kafka-мостом — чтобы событие из топика и событие
из HTTP обрабатывались одним кодом (иначе дедуп и маппинг разъедутся).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID, uuid4

from opentelemetry import propagate
from sqlalchemy import func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from common.context import get_request_id
from common.contracts import (
    AnyTask,
    Channel,
    DeliverTask,
    DomainEvent,
    FanoutTask,
    routing_key_for,
)
from common.contracts import (
    event_key as notification_key,
)
from common.messaging import HEADER_REQUEST_ID
from db.models import Campaign, InboxEvent, Notification, Outbox

logger = logging.getLogger(__name__)

# Источник-маркер: «анонс этого фильма уже поставлен в очередь».
# Отдельная строка inbox вместо LIKE-поиска по idempotency_key: PK даёт
# точечную проверку за O(log n) и не требует text_pattern_ops.
ANNOUNCE_SOURCE = 'catalog.film.announce'
DEFAULT_BATCH_SIZE = 500


@dataclass(frozen=True)
class IntakeResult:
    status: Literal['accepted', 'duplicate', 'ignored']
    notification_id: UUID | None = None
    campaign_id: UUID | None = None
    cancelled: int = 0
    reason: str | None = None


def trace_headers() -> dict[str, str]:
    """Контекст запроса для переноса через брокер: request_id + traceparent."""
    carrier: dict[str, str] = {}
    propagate.get_global_textmap().inject(carrier)
    request_id = get_request_id()
    if request_id:
        carrier[HEADER_REQUEST_ID] = request_id
    return carrier


async def enqueue_task(
    session: AsyncSession,
    task: AnyTask,
    *,
    headers: dict[str, str] | None = None,
) -> int:
    """Строка outbox. payload — сериализованный контракт задачи (UUID → str)."""
    stmt = (
        insert(Outbox)
        .values(
            task_type=task.task_type,
            routing_key=routing_key_for(task),
            payload=task.model_dump(mode='json'),
            headers=headers if headers is not None else trace_headers(),
        )
        .returning(Outbox.id)
    )
    return int((await session.execute(stmt)).scalar_one())


async def create_notification(
    session: AsyncSession,
    *,
    user_id: UUID,
    channel: Channel,
    category: str,
    idempotency_key: str,
    locale: str = 'ru',
    template_code: str | None = None,
    context: dict[str, Any] | None = None,
    subject_override: str | None = None,
    body_override: str | None = None,
    campaign_id: UUID | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[UUID, bool]:
    """Возвращает (notification_id, был_ли_дубль).

    ON CONFLICT DO NOTHING + RETURNING: один запрос вместо «SELECT, потом INSERT»
    subject/body заполнит воркер: ФИО и контакты приходят из auth-service
    только на этапе доставки. locale сохраняем сразу (ревью №3): иначе
    одиночное письмо отрендерится на дефолтном языке воркера.
    """
    ctx = context or {}
    stmt = (
        pg_insert(Notification)
        .values(
            user_id=user_id,
            channel=channel,
            category=category,
            locale=locale,
            template_code=template_code,
            status='pending',
            idempotency_key=idempotency_key,
            context=ctx,
            campaign_id=campaign_id,
        )
        .on_conflict_do_nothing(index_elements=['idempotency_key'])
        .returning(Notification.id)
    )
    new_id = (await session.execute(stmt)).scalar_one_or_none()
    if new_id is None:
        existing = (
            await session.execute(
                select(Notification.id).where(Notification.idempotency_key == idempotency_key)
            )
        ).scalar_one()
        return UUID(str(existing)), True
    task = DeliverTask(
        notification_id=UUID(str(new_id)),
        user_id=user_id,
        channel=channel,
        template_code=template_code,
        subject_override=subject_override,
        body_override=body_override,
        context=ctx,
        idempotency_key=idempotency_key,
    )
    await enqueue_task(session, task, headers=headers)
    return UUID(str(new_id)), False


async def create_campaign(
    session: AsyncSession,
    *,
    name: str,
    template_code: str,
    channel: Channel,
    locale: str = 'ru',
    context: dict[str, Any] | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    created_by: UUID | None = None,
    headers: dict[str, str] | None = None,
) -> UUID:
    """Кампания + первая задача нарезки аудитории. Воркер продолжит курсор сам."""
    campaign_id = uuid4()
    await session.execute(
        insert(Campaign).values(
            id=campaign_id,
            name=name,
            template_code=template_code,
            channel=channel,
            locale=locale,
            context=context or {},
            batch_size=batch_size,
            status='pending',
            created_by=created_by,
        )
    )
    await enqueue_task(
        session,
        FanoutTask(campaign_id=campaign_id, batch_size=batch_size),
        headers=headers,
    )
    return campaign_id


async def _finish_inbox(
    session: AsyncSession,
    event: DomainEvent,
    status: str,
    reason: str | None = None,
) -> None:
    await session.execute(
        update(InboxEvent)
        .where(InboxEvent.source == event.source, InboxEvent.event_key == event.event_key)
        .values(status=status, processed_at=func.now(), error=reason)
    )


async def accept_domain_event(
    session: AsyncSession,
    event: DomainEvent,
    *,
    headers: dict[str, str] | None = None,
) -> IntakeResult:
    """Факт из внешнего сервиса → заявка. Идемпотентно по (source, event_key)."""
    claimed = (
        await session.execute(
            pg_insert(InboxEvent)
            .values(
                source=event.source,
                event_key=event.event_key,
                event_type=event.event_type,
                payload=event.payload,
                occurred_at=event.occurred_at,
                status='received',
            )
            .on_conflict_do_nothing(index_elements=['source', 'event_key'])
            .returning(InboxEvent.event_key)
        )
    ).scalar_one_or_none()
    if claimed is None:
        return IntakeResult('duplicate')
    if event.source == 'auth.users':
        result = await _handle_user_event(session, event, headers)
    elif event.source == 'catalog.films':
        result = await _handle_film_event(session, event, headers)
    else:
        result = IntakeResult('ignored', reason=f'неизвестный источник {event.source}')
    await _finish_inbox(
        session,
        event,
        'ignored' if result.status == 'ignored' else 'processed',
        result.reason,
    )
    return result


async def _handle_user_event(
    session: AsyncSession, event: DomainEvent, headers: dict[str, str] | None
) -> IntakeResult:
    try:
        user_id = UUID(str(event.payload['user_id']))
    except (KeyError, TypeError, ValueError):
        return IntakeResult('ignored', reason='payload.user_id отсутствует или невалиден')
    if event.event_type == 'user.registered':
        notification_id, duplicated = await create_notification(
            session,
            user_id=user_id,
            channel='email',
            category='welcome',
            template_code='welcome',
            idempotency_key=notification_key(event, user_id, 'email'),
            headers=headers,
        )
        return IntakeResult(
            'duplicate' if duplicated else 'accepted', notification_id=notification_id
        )
    # user.deleted: не отправляем то, что ещё в очереди.
    cancelled = await session.execute(
        update(Notification)
        .where(
            Notification.user_id == user_id,
            Notification.status.in_(('pending', 'sending')),
        )
        .values(status='cancelled', updated_at=func.now())
    )
    return IntakeResult('accepted', cancelled=cancelled.rowcount or 0)


async def _handle_film_event(
    session: AsyncSession, event: DomainEvent, headers: dict[str, str] | None
) -> IntakeResult:
    if event.event_type != 'upsert':
        return IntakeResult('ignored', reason='удаление фильма не анонсируется')
    try:
        film_id = UUID(str(event.payload['film_id']))
    except (KeyError, TypeError, ValueError):
        return IntakeResult('ignored', reason='payload.film_id отсутствует или невалиден')
    # Каталог шлёт upsert на любое изменение. Маркер гарантирует один анонс.
    marker = (
        await session.execute(
            pg_insert(InboxEvent)
            .values(
                source=ANNOUNCE_SOURCE,
                event_key=str(film_id),
                event_type='film.announce',
                payload={'film_id': str(film_id)},
                occurred_at=event.occurred_at,
                status='processed',
                processed_at=func.now(),
            )
            .on_conflict_do_nothing(index_elements=['source', 'event_key'])
            .returning(InboxEvent.event_key)
        )
    ).scalar_one_or_none()
    if marker is None:
        return IntakeResult('ignored', reason='анонс фильма уже поставлен в очередь')
    campaign_id = await create_campaign(
        session,
        name=f'Новый фильм {film_id}',
        template_code='new_film',
        channel='email',
        context={'film_id': str(film_id)},
        headers=headers,
    )
    return IntakeResult('accepted', campaign_id=campaign_id)

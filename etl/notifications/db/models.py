"""Схема сервиса уведомлений.

inbox_events PK(source, event_key)          — повтор доменного события;
notifications.idempotency_key UNIQUE        — повтор заявки на то же письмо;
deliveries UNIQUE(notification_id, attempt) — повтор записи попытки.

Персональные данные: subject/body хранятся здесь (это контент уведомления),
но в логи и трейсы не попадают — за это отвечает common.logger.mask_pii.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import text as sa_text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base

SCHEMA = os.environ['NOTIFICATIONS_SCHEMA']

CHANNELS = ('email', 'sms', 'push')
CAMPAIGN_STATUSES = ('pending', 'running', 'completed', 'failed', 'cancelled')
NOTIFICATION_STATUSES = (
    'pending',
    'sending',
    'sent',
    'failed',
    'skipped_no_contact',
    'cancelled',
)
DELIVERY_STATUSES = ('sent', 'failed', 'skipped')
INBOX_STATUSES = ('received', 'processed', 'ignored', 'failed')
TASK_TYPES = ('fanout', 'deliver')


def _in(column: str, values: tuple[str, ...]) -> str:
    """Текст для CheckConstraint: список допустимых значений в одном месте."""
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class _Timestamps:
    """created_at/updated_at. updated_at обновляется ORM; в сыром SQL — явно."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa_text('now()')
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa_text('now()'),
        onupdate=func.now(),
    )


class Template(_Timestamps, Base):
    """Шаблон сообщения. Новая версия = новая строка, старая деактивируется.

    Частичный уникальный индекс гарантирует ровно одну активную версию на
    (code, channel, locale): воркер не может получить два разных письма по
    одному коду. История версий при этом сохраняется.
    """

    __tablename__ = 'templates'
    __table_args__ = (
        UniqueConstraint(
            'code',
            'channel',
            'locale',
            'version',
            name='uq_templates_code_channel_locale_version',
        ),
        CheckConstraint(_in('channel', CHANNELS), name='ck_templates_channel'),
        CheckConstraint('version >= 1', name='ck_templates_version'),
        Index(
            'uq_templates_active',
            'code',
            'channel',
            'locale',
            unique=True,
            postgresql_where=sa_text('is_active'),
        ),
        {'schema': SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=sa_text('gen_random_uuid()'),
    )
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    channel: Mapped[str] = mapped_column(String(8), nullable=False)
    locale: Mapped[str] = mapped_column(String(8), nullable=False, server_default=sa_text("'ru'"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sa_text('1'))
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=sa_text('true'))


class Campaign(_Timestamps, Base):
    """Массовая рассылка. cursor_after — позиция keyset-пагинации аудитории.

    Курсор в БД, а не только в сообщении: при повторной доставке fan-out задачи
    воркер сравнивает её audience_after с cursor_after и не нарезает страницу
    дважды. Падение воркера продолжает с курсора, а не с начала списка.
    """

    __tablename__ = 'campaigns'
    __table_args__ = (
        CheckConstraint(_in('channel', CHANNELS), name='ck_campaigns_channel'),
        CheckConstraint(_in('status', CAMPAIGN_STATUSES), name='ck_campaigns_status'),
        CheckConstraint('batch_size BETWEEN 1 AND 5000', name='ck_campaigns_batch_size'),
        Index('ix_campaigns_status_created', 'status', 'created_at'),
        {'schema': SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=sa_text('gen_random_uuid()'),
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    template_code: Mapped[str] = mapped_column(String(64), nullable=False)
    channel: Mapped[str] = mapped_column(String(8), nullable=False)
    locale: Mapped[str] = mapped_column(String(8), nullable=False, server_default=sa_text("'ru'"))
    context: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=sa_text("'{}'::jsonb")
    )
    audience_filter: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=sa_text("'{}'::jsonb")
    )
    batch_size: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sa_text('500'))
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=sa_text("'pending'")
    )
    cursor_after: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    recipients_created: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa_text('0')
    )
    pages_done: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sa_text('0'))
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class Notification(_Timestamps, Base):
    """Одно уведомление одному пользователю. Это же — история в личном кабинете.

    subject/body заполняет воркер при рендере (до этого пустые строки):
    ФИО и контакты приходят из auth-service только на этапе доставки.
    locale фиксируется на приёме: одиночное письмо рендерится на языке
    запроса, а не на дефолте воркера (ревью №3).
    """

    __tablename__ = 'notifications'
    __table_args__ = (
        UniqueConstraint('idempotency_key', name='uq_notifications_idempotency_key'),
        CheckConstraint(_in('channel', CHANNELS), name='ck_notifications_channel'),
        CheckConstraint(_in('status', NOTIFICATION_STATUSES), name='ck_notifications_status'),
        CheckConstraint('attempts >= 0', name='ck_notifications_attempts'),
        Index('ix_notifications_user_created', 'user_id', sa_text('created_at DESC')),
        Index('ix_notifications_campaign', 'campaign_id'),
        # Счётчик непрочитанных: только доставленные и не прочитанные.
        Index(
            'ix_notifications_unread',
            'user_id',
            postgresql_where=sa_text("read_at IS NULL AND status = 'sent'"),
        ),
        # Для восстановления/переотправки зависших задач.
        Index(
            'ix_notifications_pending',
            'created_at',
            postgresql_where=sa_text("status IN ('pending', 'sending')"),
        ),
        {'schema': SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=sa_text('gen_random_uuid()'),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    channel: Mapped[str] = mapped_column(String(8), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    locale: Mapped[str] = mapped_column(String(8), nullable=False, server_default=sa_text("'ru'"))
    template_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    subject: Mapped[str] = mapped_column(String(255), nullable=False, server_default=sa_text("''"))
    body: Mapped[str] = mapped_column(Text, nullable=False, server_default=sa_text("''"))
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=sa_text("'pending'")
    )
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    campaign_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f'{SCHEMA}.campaigns.id', ondelete='SET NULL', name='fk_notifications_campaign'),
        nullable=True,
    )
    context: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=sa_text("'{}'::jsonb")
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sa_text('0'))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class Delivery(Base):
    """Журнал попыток. Пишется и при успехе, и при отказе провайдера.

    UNIQUE(notification_id, attempt) делает запись идемпотентной: повторная
    доставка того же сообщения Rabbit не создаёт вторую строку попытки.
    """

    __tablename__ = 'deliveries'
    __table_args__ = (
        UniqueConstraint('notification_id', 'attempt', name='uq_deliveries_notification_attempt'),
        CheckConstraint(_in('channel', CHANNELS), name='ck_deliveries_channel'),
        CheckConstraint(_in('status', DELIVERY_STATUSES), name='ck_deliveries_status'),
        CheckConstraint('attempt >= 1', name='ck_deliveries_attempt'),
        Index('ix_deliveries_notification', 'notification_id'),
        {'schema': SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=sa_text('gen_random_uuid()'),
    )
    notification_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            f'{SCHEMA}.notifications.id', ondelete='CASCADE', name='fk_deliveries_notification'
        ),
        nullable=False,
    )
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    channel: Mapped[str] = mapped_column(String(8), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider_message_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa_text('now()')
    )


class InboxEvent(Base):
    """Входящий факт из Kafka/HTTP. PK — естественный ключ идемпотентности.

    event_key строковый: у auth.users это UUID события, у catalog.films —
    целочисленный id строки outbox. Смешивать типы в одной колонке нельзя.
    """

    __tablename__ = 'inbox_events'
    __table_args__ = (
        CheckConstraint(_in('status', INBOX_STATUSES), name='ck_inbox_status'),
        Index(
            'ix_inbox_unprocessed',
            'received_at',
            postgresql_where=sa_text("status <> 'processed'"),
        ),
        {'schema': SCHEMA},
    )

    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=sa_text("'received'")
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa_text('now()')
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Outbox(Base):
    """Transactional outbox: задачи в RabbitMQ.

    Строка пишется в ТОЙ ЖЕ транзакции, что и бизнес-запись (notification,
    campaign, inbox). Релей публикует с publisher confirms и только после
    подтверждения ставит published_at. Сбой на любом шаге откатывает
    транзакцию — задача остаётся в очереди и переживает рестарт процесса.
    Строки не удаляются: published_at — журнал и защита от повторной
    публикации. Частичный индекс не растёт вместе с журналом.
    """

    __tablename__ = 'outbox'
    __table_args__ = (
        CheckConstraint(_in('task_type', TASK_TYPES), name='ck_outbox_task_type'),
        CheckConstraint('attempts >= 0', name='ck_outbox_attempts'),
        Index(
            'ix_outbox_pending',
            'id',
            postgresql_where=sa_text('published_at IS NULL'),
        ),
        {'schema': SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=False), primary_key=True)
    task_type: Mapped[str] = mapped_column(String(16), nullable=False)
    routing_key: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    # request_id и traceparent: сквозная наблюдаемость через брокер.
    headers: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=sa_text("'{}'::jsonb")
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sa_text('0'))
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa_text('now()')
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

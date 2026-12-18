"""Контракты: доменные события (Kafka) и задачи доставки (Rabbit).

Почему два разных контракта:
- событие — это ФАКТ («пользователь зарегистрирован»), его нельзя менять;
- задача — это ПРИКАЗ («отправь уведомление X пользователю Y по каналу Z»).
Мост переводит первое во второе, и только задача попадает к воркеру.

extra='forbid' на задачах: незнакомое поле — это ошибка продюсера, а не
«проигнорируем и отправим что-нибудь».
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Annotated, Any, Literal, cast
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from common.errors import InvalidTaskError, PermanentError

logger = logging.getLogger(__name__)

Channel = Literal['email', 'sms', 'push']
CHANNELS: tuple[Channel, ...] = ('email', 'sms', 'push')

SCHEMA_VERSION = 1


# ---------------------------------------------------------------------------
# 1. Доменные события из Kafka
# ---------------------------------------------------------------------------


class DomainEvent(BaseModel):
    """Нормализованный факт из внешнего топика.

    event_key — ключ идемпотентности в рамках source. У auth.users это UUID
    события, у catalog.films — целочисленный id строки outbox (BigAutoField),
    поэтому тип строковый: смешивать UUID и int в одной колонке нельзя.
    """

    model_config = ConfigDict(extra='ignore', frozen=True)

    source: str
    event_key: str
    event_type: str
    occurred_at: datetime
    payload: dict[str, Any] = Field(default_factory=dict)


_AUTH_TYPES = {'user.registered', 'user.deleted'}
_CATALOG_TYPES = {'upsert', 'deleted'}


def parse_domain_event(source: str, raw: bytes) -> DomainEvent | None:
    """None = событие нам не интересно (не ошибка, коммитим оффсет).

    Битый JSON тоже None, но с WARNING: это чужой продюсер, ронять из-за
    него весь поток справочника нельзя (тот же принцип, что в ugc-content-sync).
    """
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        logger.warning('Событие из %s: не JSON, пропущено', source)
        return None
    if not isinstance(data, dict):
        logger.warning('Событие из %s: не объект, пропущено', source)
        return None

    event_type = str(data.get('event_type', ''))
    allowed = _AUTH_TYPES if source == 'auth.users' else _CATALOG_TYPES
    if source not in ('auth.users', 'catalog.films') or event_type not in allowed:
        return None

    event_id = data.get('event_id')
    if event_id is None:
        logger.warning('Событие из %s без event_id: дедуп невозможен, пропущено', source)
        return None

    try:
        occurred_at = datetime.fromisoformat(str(data['occurred_at']))
    except (KeyError, ValueError):
        occurred_at = datetime.now(timezone.utc)
    if occurred_at.tzinfo is None:
        occurred_at = occurred_at.replace(tzinfo=timezone.utc)

    return DomainEvent(
        source=source,
        event_key=str(event_id),
        event_type=event_type,
        occurred_at=occurred_at,
        payload=data,
    )


# ---------------------------------------------------------------------------
# 2. Задачи в RabbitMQ
# ---------------------------------------------------------------------------


class _Task(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, str_strip_whitespace=True)

    schema_version: int = Field(SCHEMA_VERSION, ge=1, le=SCHEMA_VERSION)
    task_id: UUID = Field(default_factory=uuid4)


class FanoutTask(_Task):
    """Нарезка массовой рассылки на порции получателей.

    audience_after — курсор keyset-пагинации по auth.users.id. Задача
    обрабатывает одну страницу и порождает следующую: 500k адресатов
    не помещаются в одно сообщение и не должны обрабатываться одной
    транзакцией. Падение воркера посередине продолжает с курсора, а не с нуля.
    """

    task_type: Literal['fanout'] = 'fanout'
    campaign_id: UUID
    audience_after: UUID | None = None
    batch_size: int = Field(500, ge=1, le=5000)


class DeliverTask(_Task):
    """Отправка одного уведомления одному пользователю.

    Контактов и ФИО здесь НЕТ по ТЗ: воркер берёт их у auth-service.
    context — только предметные данные (название фильма и т.п.).
    *_override поддерживают «свободный формат» из ТЗ: subject/text приходят
    от вызывающего сервиса вместо шаблона.
    """

    task_type: Literal['deliver'] = 'deliver'
    notification_id: UUID
    user_id: UUID
    channel: Channel
    template_code: str | None = Field(None, max_length=64)
    subject_override: str | None = Field(None, max_length=255)
    body_override: str | None = Field(None, max_length=20000)
    context: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str = Field(..., min_length=1, max_length=255)


AnyTask = Annotated[FanoutTask | DeliverTask, Field(discriminator='task_type')]
_TASK_ADAPTER: TypeAdapter[Any] = TypeAdapter(AnyTask)


def parse_task(body: bytes) -> AnyTask:
    """Ошибка контракта — PermanentError: воркер отправит задачу в DLQ сразу."""
    try:
        return _TASK_ADAPTER.validate_json(body)
    except ValidationError as exc:
        raise InvalidTaskError(f'Задача не прошла контракт: {exc.error_count()} ошибок') from exc


def routing_key_for(task: AnyTask) -> str:
    if isinstance(task, FanoutTask):
        return 'fanout'
    return f'deliver.{task.channel}'


# ---------------------------------------------------------------------------
# 3. Ключи идемпотентности
# ---------------------------------------------------------------------------


def event_key(event: DomainEvent, user_id: UUID, channel: str) -> str:
    return f'{event.source}:{event.event_key}:{user_id}:{channel}'


def campaign_key(campaign_id: UUID, user_id: UUID, channel: str) -> str:
    return f'campaign:{campaign_id}:{user_id}:{channel}'


def new_film_key(film_id: str, user_id: UUID, channel: str) -> str:
    """Каталог шлёт 'upsert' и на создание, и на любую правку фильма.

    Ключ без event_id — намеренно: анонс фильма должен уйти один раз,
    последующие правки его не переотправляют.
    """
    return f'new_film:{film_id}:{user_id}:{channel}'


def as_channel(value: str) -> Channel:
    """Сужение str -> Channel на границе ORM и контракта.

    ORM хранит канал как строку, контракт требует Literal. cast скрыл бы
    мусор из БД, а здесь неизвестный канал падает сразу и явно.
    """
    if value not in CHANNELS:
        raise PermanentError(f'Неизвестный канал: {value}')
    return cast(Channel, value)

"""Контракты HTTP. extra='forbid': лишнее поле — ошибка клиента, а не игнор."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from common.contracts import Channel

TEMPLATE_CODE_PATTERN = r'^[a-z][a-z0-9_]{1,63}$'
LOCALE_PATTERN = r'^[a-z]{2}(-[A-Z]{2})?$'

_AUTH_TYPES = {'user.registered', 'user.deleted'}
_CATALOG_TYPES = {'upsert', 'deleted'}


class _Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class FreeFormEventIn(_Strict):
    """Свободный формат из ТЗ: user_id, template, subject, text, type.

    event_id — ключ идемпотентности от вызывающего сервиса: повтор после 503
    с тем же event_id не создаст второе письмо. Без него ключ генерируется,
    и повтор приведёт к дублю (об этом честно сказано в описании поля).
    """

    user_id: UUID
    channel: Channel = 'email'
    locale: str = Field('ru', pattern=LOCALE_PATTERN)
    template_code: str | None = Field(None, pattern=TEMPLATE_CODE_PATTERN, max_length=64)
    subject: str | None = Field(None, min_length=1, max_length=255)
    text: str | None = Field(None, min_length=1, max_length=20000)
    context: dict[str, Any] = Field(default_factory=dict)
    event_id: UUID | None = Field(
        None, description='Ключ идемпотентности; передавайте для безопасных повторов'
    )

    @model_validator(mode='after')
    def _check_content(self) -> FreeFormEventIn:
        if not self.template_code and not (self.subject and self.text):
            raise ValueError('нужен template_code либо пара subject+text')
        return self


class DomainEventIn(_Strict):
    """Фиксированное событие от другого сервиса (входной fallback без Kafka)."""

    source: Literal['auth.users', 'catalog.films']
    event_key: str = Field(..., min_length=1, max_length=64)
    event_type: str = Field(..., min_length=1, max_length=32)
    occurred_at: datetime | None = None
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator('occurred_at')
    @classmethod
    def _utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    @model_validator(mode='after')
    def _known_type(self) -> DomainEventIn:
        allowed = _AUTH_TYPES if self.source == 'auth.users' else _CATALOG_TYPES
        if self.event_type not in allowed:
            raise ValueError(f'для {self.source} допустимы: {sorted(allowed)}')
        return self


class CampaignIn(_Strict):
    name: str = Field(..., min_length=1, max_length=128)
    template_code: str = Field(..., pattern=TEMPLATE_CODE_PATTERN, max_length=64)
    channel: Channel = 'email'
    locale: str = Field('ru', pattern=LOCALE_PATTERN)
    context: dict[str, Any] = Field(default_factory=dict)
    batch_size: int = Field(500, ge=1, le=5000)


class TemplateIn(_Strict):
    code: str = Field(..., pattern=TEMPLATE_CODE_PATTERN, max_length=64)
    channel: Channel = 'email'
    locale: str = Field('ru', pattern=LOCALE_PATTERN)
    subject: str = Field(..., min_length=1, max_length=255)
    body: str = Field(..., min_length=1, max_length=20000)


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    channel: str
    category: str
    template_code: str | None
    subject: str
    body: str
    status: str
    created_at: datetime
    sent_at: datetime | None
    read_at: datetime | None


class NotificationPageOut(BaseModel):
    items: list[NotificationOut]
    total: int
    page: int
    page_size: int
    unread: int


class AcceptedOut(BaseModel):
    notification_id: UUID
    idempotency_key: str
    deduplicated: bool
    status: str = 'accepted'


class EventAcceptedOut(BaseModel):
    result: Literal['accepted', 'duplicate', 'ignored']
    notification_id: UUID | None = None
    campaign_id: UUID | None = None
    cancelled: int = 0
    reason: str | None = None


class CampaignCreatedOut(BaseModel):
    id: UUID
    status: str


class CampaignOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    template_code: str
    channel: str
    locale: str
    status: str
    batch_size: int
    cursor_after: UUID | None
    recipients_created: int
    pages_done: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    last_error: str | None
    delivery_stats: dict[str, int] = Field(default_factory=dict)


class TemplateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    code: str
    channel: str
    locale: str
    version: int
    subject: str
    body: str
    is_active: bool
    created_at: datetime

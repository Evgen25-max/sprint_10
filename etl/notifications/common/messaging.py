"""Публикация задач и политика повторных попыток."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import aio_pika
from aio_pika import DeliveryMode, Message
from opentelemetry import propagate

from common.context import get_request_id, new_request_id
from common.contracts import AnyTask, routing_key_for

HEADER_REQUEST_ID = 'x-request-id'
HEADER_ATTEMPT = 'x-attempt'
HEADER_SCHEMA = 'x-schema-version'
HEADER_LAST_ERROR = 'x-last-error'

# Обязаны совпадать с очередями notifications.retry.* из common/topology.py.
# Сверено tools/verify_topology.py: сообщение с RK '5s.deliver.email'
# вернулось именно в notifications.deliver.email.
RETRY_DELAYS_SECONDS: tuple[int, ...] = (5, 30, 300)
MAX_ATTEMPTS = 1 + len(RETRY_DELAYS_SECONDS)  # 1 основная + 3 повтора


def build_message(
    task: AnyTask,
    *,
    attempt: int = 1,
    last_error: str | None = None,
    request_id: str | None = None,
) -> Message:
    rid = request_id or get_request_id() or new_request_id()

    headers: dict[str, Any] = {
        HEADER_REQUEST_ID: rid,
        HEADER_ATTEMPT: attempt,
        HEADER_SCHEMA: task.schema_version,
    }
    if last_error:
        # Обрезаем: заголовок не должен раздувать сообщение на килобайты.
        headers[HEADER_LAST_ERROR] = last_error[:200]

    # traceparent кладём рядом с прикладными заголовками: контекст трейса
    # пересекает брокер так же, как HTTP-заголовки пересекают nginx.
    carrier: dict[str, str] = {}
    propagate.get_global_textmap().inject(carrier)
    headers.update(carrier)

    return Message(
        body=task.model_dump_json().encode('utf-8'),
        content_type='application/json',
        content_encoding='utf-8',
        delivery_mode=DeliveryMode.PERSISTENT,
        message_id=str(task.task_id),
        correlation_id=rid,
        timestamp=datetime.now(timezone.utc),
        headers=headers,
        type=task.task_type,
    )


def publish_routing_key(task: AnyTask) -> str:
    return routing_key_for(task)


def parse_attempt(message: aio_pika.abc.AbstractIncomingMessage) -> int:
    """Заголовок мог прийти строкой (другой продюсер) — приводим безопасно."""
    raw = (message.headers or {}).get(HEADER_ATTEMPT, 1)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 1
    return value if value >= 1 else 1


def parse_request_id(message: aio_pika.abc.AbstractIncomingMessage) -> str | None:
    raw = (message.headers or {}).get(HEADER_REQUEST_ID) or message.correlation_id
    if isinstance(raw, bytes):
        return raw.decode('utf-8', errors='replace')
    return str(raw) if raw else None


def next_retry_routing_key(target: str, attempt: int) -> str | None:
    """target = 'deliver.email' | 'fanout'; attempt — номер УЖЕ сделанной попытки.

    None означает «попытки исчерпаны» — вызывающий делает nack(requeue=False),
    и рабочая очередь сама отправляет задачу в DLX (проверено в батче 1).
    """
    index = attempt - 1
    if index < 0 or index >= len(RETRY_DELAYS_SECONDS):
        return None
    return f'{RETRY_DELAYS_SECONDS[index]}s.{target}'


def headers_str(headers: dict[str, Any] | None) -> dict[str, str]:
    """AMQP-заголовки бывают bytes/longstr — для пропагатора нужен str."""
    result: dict[str, str] = {}
    for key, value in (headers or {}).items():
        if isinstance(value, bytes):
            result[str(key)] = value.decode('utf-8', errors='replace')
        elif isinstance(value, str | int | float | bool):
            result[str(key)] = str(value)
    return result

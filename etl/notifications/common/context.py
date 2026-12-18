"""Сквозной идентификатор запроса.

HTTP-запрос получает X-Request-Id (или генерирует его), кладёт в contextvar.
Публикация задачи копирует его в AMQP-заголовок, воркер восстанавливает.
Так один id связывает nginx, API, очередь и отправку — без него разбор
инцидента «письмо не пришло» превращается в поиск по времени.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token

_request_id: ContextVar[str | None] = ContextVar('notifications_request_id', default=None)


def new_request_id() -> str:
    """32 hex — тот же формат, что генерирует nginx ($request_id)."""
    return uuid.uuid4().hex


def get_request_id() -> str | None:
    return _request_id.get()


def bind_request_id(value: str | None) -> Token:
    """Отсутствующий id — генерируем, а не отклоняем запрос."""
    return _request_id.set(value or new_request_id())


def reset_request_id(token: Token) -> None:
    _request_id.reset(token)


@contextmanager
def request_context(value: str | None) -> Iterator[str]:
    """Контекст на время обработки одного сообщения/запроса."""
    token = bind_request_id(value)
    try:
        yield _request_id.get() or ''
    finally:
        reset_request_id(token)

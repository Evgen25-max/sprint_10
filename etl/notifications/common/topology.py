"""Единое описание топологии RabbitMQ + CLI для её применения.

ГАРАНТИИ ДОСТАВКИ:
  * quorum-очереди + durable + persistent сообщения — переживают рестарт узла;
  * x-dead-letter-exchange — исчерпанные/безнадёжные задачи уходят в DLQ;
  * x-delivery-limit — poison-message, роняющий воркер, уводится брокером;
  * alternate-exchange — сообщение с неизвестным routing key не теряется;
  * x-dead-letter-strategy=at-least-once (+ overflow=reject-publish) —
    dead-lettering не теряет сообщение при падении узла. Дубли возможны,
    их гасят идемпотентные ключи в БД (dedup_key, inbox_events).

РЕТРАИ БЕЗ ПЛАГИНОВ:
  retry-очередь = classic + x-message-ttl + DLX обратно в tasks.
  x-dead-letter-routing-key НЕ задаём — Rabbit сохраняет исходный routing key.
  Публикуем в retry с RK "<delay>s.<target>", рабочая очередь привязана и к
  "<target>", и к "*.<target>" — адресат восстанавливается сам.
  Итого 3 retry-очереди вместо 12 (по одной на каждую пару задержка×канал).
  TTL задан НА ОЧЕРЕДЬ, а не на сообщение: у classic-очередей per-message TTL
  даёт head-of-line blocking (сообщение с большим TTL блокирует голову).

Модуль НЕ импортирует прикладной конфиг: читает окружение напрямую, чтобы
инициализация брокера работала без JWT/SMTP/БД-переменных.
"""

from __future__ import annotations

import asyncio
import os
import sys
from urllib.parse import quote_plus

import aio_pika
from aio_pika import ExchangeType
from aio_pika.abc import AbstractChannel

# --- Обменники ---------------------------------------------------------------
TASKS_EXCHANGE = 'notifications.tasks'  # рабочие задачи
RETRY_EXCHANGE = 'notifications.retry'  # вход лестницы ретраев
DLX_EXCHANGE = 'notifications.dlx'  # dead letters
UNROUTABLE_EXCHANGE = 'notifications.unroutable'  # alternate-exchange (fanout)

# --- Лестница задержек -------------------------------------------------------
# Меняется только вместе с топологией: количество очередей = количество задержек.
RETRY_DELAYS_SECONDS: tuple[int, ...] = (5, 30, 300)
# 1 исходная попытка + по одной на каждую ступень. Исчерпаны -> DLQ.
MAX_ATTEMPTS = len(RETRY_DELAYS_SECONDS) + 1

# --- Адресаты (routing keys) -------------------------------------------------
TARGET_FANOUT = 'fanout'
CHANNELS: tuple[str, ...] = ('email', 'sms', 'push')
TARGETS: tuple[str, ...] = (TARGET_FANOUT,) + tuple(f'deliver.{c}' for c in CHANNELS)

UNROUTABLE_QUEUE = 'notifications.unroutable'
# Сколько раз брокер может переотдать ОДНО сообщение (падение воркера, обрыв
# соединения) прежде чем сам отправит его в DLX. Наши ретраи публикуют НОВЫЕ
# сообщения, поэтому в этот лимит не упираются.
DELIVERY_LIMIT = 10


def queue_name(target: str) -> str:
    """Рабочая очередь адресата: notifications.fanout / notifications.deliver.email."""
    return f'notifications.{target}'


def retry_queue_name(delay_seconds: int) -> str:
    return f'notifications.retry.{delay_seconds}s'


def dead_queue_name(target: str) -> str:
    return f'notifications.dead.{target}'


def retry_routing_key(target: str, attempt: int) -> str:
    """RK для отправки на очередную ступень ретрая.

    attempt — номер УЖЕ сделанной попытки (1-based). После исчерпания
    MAX_ATTEMPTS вызывающая сторона обязана nack'нуть сообщение в DLQ.
    """
    if attempt >= MAX_ATTEMPTS:
        raise ValueError(f'Попытки исчерпаны: {attempt} >= {MAX_ATTEMPTS}')
    delay = RETRY_DELAYS_SECONDS[attempt - 1]
    return f'{delay}s.{target}'


def amqp_url_from_env() -> str:
    """Собирает DSN из частей: пароль может содержать спецсимволы."""
    user = quote_plus(os.environ['RABBITMQ_USER'])
    password = quote_plus(os.environ['RABBITMQ_PASSWORD'])
    host = os.environ.get('RABBITMQ_HOST', 'rabbitmq')
    port = os.environ.get('RABBITMQ_PORT', '5672')
    vhost = quote_plus(os.environ.get('RABBITMQ_VHOST', 'notifications'))
    return f'amqp://{user}:{password}@{host}:{port}/{vhost}'


async def declare_topology(channel: AbstractChannel) -> None:
    """Приводит vhost к описанной топологии. Безопасно вызывать из каждого процесса."""
    tasks = await channel.declare_exchange(
        TASKS_EXCHANGE,
        ExchangeType.TOPIC,
        durable=True,
        arguments={'alternate-exchange': UNROUTABLE_EXCHANGE},
    )
    retry = await channel.declare_exchange(
        RETRY_EXCHANGE,
        ExchangeType.TOPIC,
        durable=True,
        arguments={'alternate-exchange': UNROUTABLE_EXCHANGE},
    )
    dlx = await channel.declare_exchange(DLX_EXCHANGE, ExchangeType.TOPIC, durable=True)
    unroutable = await channel.declare_exchange(
        UNROUTABLE_EXCHANGE,
        ExchangeType.FANOUT,
        durable=True,
    )

    unroutable_queue = await channel.declare_queue(
        UNROUTABLE_QUEUE,
        durable=True,
        arguments={'x-queue-type': 'quorum'},
    )
    await unroutable_queue.bind(unroutable)

    # --- Рабочие очереди + их DLQ ---
    for target in TARGETS:
        work = await channel.declare_queue(
            queue_name(target),
            durable=True,
            arguments={
                'x-queue-type': 'quorum',
                'x-dead-letter-exchange': DLX_EXCHANGE,
                'x-dead-letter-routing-key': f'dead.{target}',
                'x-dead-letter-strategy': 'at-least-once',
                'x-overflow': 'reject-publish',
                'x-delivery-limit': DELIVERY_LIMIT,
            },
        )
        # Прямой RK + RK с префиксом задержки (возврат из retry).
        await work.bind(tasks, routing_key=target)
        for delay in RETRY_DELAYS_SECONDS:
            await work.bind(tasks, routing_key=f'{delay}s.{target}')

        dead = await channel.declare_queue(
            dead_queue_name(target),
            durable=True,
            arguments={'x-queue-type': 'quorum'},
        )
        await dead.bind(dlx, routing_key=f'dead.{target}')

    # --- Ступени ретраев ---
    for delay in RETRY_DELAYS_SECONDS:
        retry_queue = await channel.declare_queue(
            retry_queue_name(delay),
            durable=True,
            arguments={
                'x-message-ttl': delay * 1000,
                'x-dead-letter-exchange': TASKS_EXCHANGE,
            },
        )
        for target in TARGETS:
            await retry_queue.bind(retry, routing_key=f'{delay}s.{target}')


async def _apply(attempts: int = 10, pause: float = 3.0) -> None:
    url = amqp_url_from_env()
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            connection = await aio_pika.connect_robust(url, timeout=10)
            async with connection:
                channel = await connection.channel()
                await declare_topology(channel)
            print(
                f'RabbitMQ topology ready: '
                f'{len(TARGETS)} work queues, {len(RETRY_DELAYS_SECONDS)} retry, '
                f'{len(TARGETS)} DLQ, 1 unroutable; '
                f'delays={RETRY_DELAYS_SECONDS}s, max_attempts={MAX_ATTEMPTS}'
            )
            return
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            print(f'  attempt {attempt}/{attempts}: {type(exc).__name__}: {exc}')
            if attempt < attempts:
                await asyncio.sleep(pause)
    print('Failed to apply RabbitMQ topology', file=sys.stderr)
    raise SystemExit(1) from last_error


if __name__ == '__main__':
    asyncio.run(_apply())

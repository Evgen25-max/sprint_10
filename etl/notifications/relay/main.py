"""Публикация задач из outbox в RabbitMQ.

Гарантии:
- at-least-once: published_at ставится ТОЛЬКО после подтверждения брокера
  (канал aio-pika по умолчанию с publisher confirms); сбой на любом шаге
  откатывает транзакцию и задача остаётся в очереди;
- дубли возможны (подтверждение получено, коммит не успел) — их гасит
  воркер по idempotency_key и UNIQUE(notification_id, attempt);
- строки не удаляются: published_at — журнал и защита от повторной отправки.

Точка входа: python -m relay.main
"""

from __future__ import annotations

import asyncio
import json
import logging
import signal
from contextlib import suppress

from aio_pika import ExchangeType
from aio_pika.abc import AbstractChannel, AbstractExchange

from common import broker
from common.config import RelaySettings
from common.context import request_context
from common.contracts import parse_task, routing_key_for
from common.errors import InvalidTaskError
from common.logger import configure_logging
from common.messaging import HEADER_REQUEST_ID, build_message
from common.topology import TASKS_EXCHANGE
from common.tracing import configure_tracer, consumer_span
from db.postgres import check_postgres, close_db, get_engine, init_db, session_scope
from relay import metrics
from relay.outbox import OutboxRepo

settings = RelaySettings()
configure_logging(settings.LOG_LEVEL, settings.PROJECT_NAME)
logger = logging.getLogger(__name__)


async def publish_batch(exchange: AbstractExchange, batch_size: int) -> int:
    """Одна пачка: захват строк -> публикация -> отметка. Всё в одной транзакции."""
    async with session_scope() as session:
        repo = OutboxRepo(session)
        rows = await repo.claim_batch(batch_size)
        if not rows:
            return 0

        published_ids: list[int] = []
        for row in rows:
            headers = row.headers or {}
            request_id = headers.get(HEADER_REQUEST_ID)
            # request_id из HTTP-запроса связывает лог релея с логом API.
            with request_context(request_id):
                # Спан — дочерний к спану API: traceparent лежит в outbox.headers,
                # поэтому цепочка HTTP -> outbox -> Rabbit не рвётся.
                with consumer_span(
                    'outbox.publish',
                    headers,
                    {'messaging.outbox_id': row.id, 'messaging.routing_key': row.routing_key},
                ):
                    try:
                        task = parse_task(json.dumps(row.payload).encode('utf-8'))
                    except InvalidTaskError as exc:
                        # Безнадёжная строка: паркуем и идём дальше, иначе она
                        # навсегда заблокирует голову очереди.
                        await repo.park(row.id, str(exc))
                        metrics.PARKED.labels('contract').inc()
                        logger.error(
                            'Строка outbox %s не прошла контракт, запаркована: %s', row.id, exc
                        )
                        continue

                    if routing_key_for(task) != row.routing_key:
                        await repo.park(row.id, 'routing_key не соответствует задаче')
                        metrics.PARKED.labels('routing').inc()
                        logger.error(
                            'Строка outbox %s: routing_key %s не соответствует задаче',
                            row.id,
                            row.routing_key,
                        )
                        continue

                    message = build_message(task, attempt=1, request_id=request_id)
                    # mandatory=True — страховка. При настроенном alternate-exchange
                    # опечатка в routing key уводит сообщение в notifications.unroutable,
                    # а не возвращает продюсеру: сообщение не теряется в любом случае.
                    await exchange.publish(message, routing_key=row.routing_key, mandatory=True)
                    published_ids.append(row.id)
                    metrics.PUBLISHED.labels(task.task_type).inc()

        await repo.mark_published(published_ids)
        return len(published_ids)


async def report_backlog() -> None:
    async with session_scope() as session:
        pending, oldest = await OutboxRepo(session).backlog()
    metrics.PENDING.set(pending)
    metrics.OLDEST.set(oldest)


async def _idle(stop: asyncio.Event, seconds: float) -> None:
    """Сон, прерываемый сигналом остановки."""
    with suppress(asyncio.TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)


async def run() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    # Fail-fast: без БД нечего публиковать, без брокера некуда.
    init_db(settings)
    await check_postgres()
    logger.info('PostgreSQL доступен')
    connection = await broker.connect(settings.amqp_url)
    logger.info('RabbitMQ доступен, топология применена')

    configure_tracer(
        settings.PROJECT_NAME,
        exporter=settings.OTEL_TRACES_EXPORTER,
        endpoint=settings.OTEL_EXPORTER_OTLP_ENDPOINT,
        engine=get_engine().sync_engine,
    )
    metrics.serve(settings.METRICS_PORT)
    logger.info('%s запущен', settings.PROJECT_NAME)

    channel: AbstractChannel | None = None
    exchange: AbstractExchange | None = None
    try:
        while not stop.is_set():
            sent = 0
            try:
                if exchange is None:
                    channel = await connection.channel()
                    exchange = await channel.declare_exchange(
                        TASKS_EXCHANGE, ExchangeType.TOPIC, passive=True
                    )
                with metrics.BATCH_LATENCY.time():
                    sent = await publish_batch(exchange, settings.RELAY_BATCH_SIZE)
                await report_backlog()
                if sent:
                    logger.info('Опубликовано %d задач', sent)
            except Exception as exc:  # noqa: BLE001
                metrics.ERRORS.labels('publish').inc()
                logger.exception('Пачка не опубликована, строки остались в очереди: %s', exc)
                # Канал мог быть закрыт брокером — пересоздаём перед повтором.
                exchange = None
                if channel is not None:
                    with suppress(Exception):
                        await channel.close()
                    channel = None
                await _idle(stop, 2.0)
                continue

            if sent == 0:
                await _idle(stop, settings.RELAY_POLL_INTERVAL)
    finally:
        if channel is not None:
            with suppress(Exception):
                await channel.close()
        await broker.close()
        await close_db()
        logger.info('%s остановлен', settings.PROJECT_NAME)


if __name__ == '__main__':
    asyncio.run(run())

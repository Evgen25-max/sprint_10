"""Точка входа воркера: два консьюмера с разным prefetch и общая политика ack.

fanout  prefetch=1  — нарезка тяжёлая, параллелить её внутри процесса вредно;
deliver prefetch=32 — отправка I/O-bound, параллелизм даёт пропускную способность.

Финализация перед DLQ обязательна: иначе уведомление навсегда остаётся
в 'sending', а кампания в 'running' — задача ушла, а сущность об этом не знает.

Точка входа: python -m worker.main
"""

from __future__ import annotations

import asyncio
import logging
import signal
from contextlib import suppress
from typing import Any

import httpx
from aio_pika import ExchangeType
from aio_pika.abc import AbstractIncomingMessage

from common import broker
from common.context import request_context
from common.contracts import AnyTask, DeliverTask, FanoutTask, parse_task, routing_key_for
from common.errors import InvalidTaskError, PermanentError
from common.logger import configure_logging, mask_pii
from common.messaging import (
    MAX_ATTEMPTS,
    build_message,
    next_retry_routing_key,
    parse_attempt,
    parse_request_id,
)
from common.topology import RETRY_EXCHANGE, queue_name
from common.tracing import configure_tracer, consumer_span
from db.postgres import check_postgres, close_db, get_engine, init_db, session_scope
from worker import metrics
from worker.clients import AuthClient, CatalogClient
from worker.config import settings
from worker.deliver import DeliverHandler
from worker.fanout import FanoutHandler
from worker.repo import WorkerRepo
from worker.senders import build_senders

configure_logging(settings.LOG_LEVEL, settings.PROJECT_NAME)
logger = logging.getLogger(__name__)

TARGETS = ('fanout', 'deliver.email', 'deliver.sms', 'deliver.push')


class Worker:
    def __init__(self, handlers: dict[str, Any], retry_exchange) -> None:
        self._handlers = handlers
        self._retry = retry_exchange
        self._inflight = 0

    async def handle(self, target: str, message: AbstractIncomingMessage) -> None:
        self._inflight += 1
        metrics.INFLIGHT.set(self._inflight)
        metrics.CONSUMED.labels(target).inc()
        attempt = parse_attempt(message)
        try:
            with request_context(parse_request_id(message)):
                with consumer_span(
                    f'worker.{target}',
                    message.headers,
                    {'messaging.target': target, 'messaging.attempt': attempt},
                ):
                    await self._dispatch(target, message, attempt)
        finally:
            self._inflight -= 1
            metrics.INFLIGHT.set(self._inflight)

    async def _dispatch(self, target: str, message: AbstractIncomingMessage, attempt: int) -> None:
        try:
            task = parse_task(message.body)
        except InvalidTaskError as exc:
            # Тело не разобрать — notification_id неизвестен, финализировать
            # нечего. Такое сообщение остаётся в DLQ для ручного разбора.
            logger.error('Задача %s не прошла контракт: %s', target, mask_pii(str(exc)))
            await self._dead(message, target, 'invalid_task')
            return
        if routing_key_for(task) != target:
            logger.error('Задача %s попала в очередь %s', routing_key_for(task), target)
            await self._dead(message, target, 'wrong_queue', task=task, attempt=attempt)
            return
        try:
            await self._handlers[target](task, attempt)
        except PermanentError as exc:
            # Ревью №5: текст провайдера может содержать адрес получателя.
            # Маскируем ДО записи в лог (объект exc фильтром не маскируется).
            logger.error(
                'Задача %s безнадёжна (attempt=%s): %s',
                target,
                attempt,
                mask_pii(str(exc)),
            )
            await self._dead(message, target, 'permanent', task=task, attempt=attempt)
            return
        except Exception as exc:  # noqa: BLE001
            await self._retry_or_dead(message, task, target, attempt, exc)
            return
        await message.ack()

    async def _retry_or_dead(
        self,
        message: AbstractIncomingMessage,
        task: AnyTask,
        target: str,
        attempt: int,
        exc: Exception,
    ) -> None:
        routing_key = next_retry_routing_key(target, attempt)
        if routing_key is None:
            logger.error(
                'Задача %s исчерпала %s попыток: %s',
                target,
                MAX_ATTEMPTS,
                mask_pii(str(exc)),
            )
            await self._dead(message, target, 'exhausted', task=task, attempt=attempt)
            return
        delay = routing_key.split('s.', 1)[0]
        logger.warning(
            'Задача %s: попытка %s не удалась (%s), повтор через %ss',
            target,
            attempt,
            mask_pii(str(exc)),
            delay,
        )
        try:
            # Тело неизменно, attempt в заголовке — message_id тот же,
            # поэтому дедуп на стороне воркера продолжает работать.
            await self._retry.publish(
                build_message(task, attempt=attempt + 1, last_error=str(exc)),
                routing_key=routing_key,
                mandatory=True,
            )
        except Exception as publish_exc:  # noqa: BLE001
            logger.error('Не удалось отправить повтор: %s', mask_pii(str(publish_exc)))
            metrics.DEAD_LETTER.labels(target, 'retry_publish_failed').inc()
            await message.nack(requeue=True)
            await asyncio.sleep(1)
            return
        metrics.RETRIES.labels(target, delay).inc()
        await message.ack()

    async def _finalize(self, task: AnyTask, attempt: int, reason: str) -> None:
        """Сущность узнаёт, что задача ушла в DLQ.

        Ошибка финализации НЕ должна блокировать nack: иначе сообщение
        останется unacked навсегда и заблокирует prefetch.
        """
        text = f'DLQ ({reason}): доставка не состоялась'
        try:
            async with session_scope() as session:
                repo = WorkerRepo(session)
                if isinstance(task, DeliverTask):
                    status = await repo.finalize_dead_delivery(
                        task.notification_id,
                        attempt,
                        text,
                    )
                    if status:
                        logger.info(
                            'Уведомление %s финализировано: %s', task.notification_id, status
                        )
                elif isinstance(task, FanoutTask):
                    if await repo.finalize_dead_campaign(task.campaign_id, text):
                        logger.info('Кампания %s финализирована: failed', task.campaign_id)
        except Exception:  # noqa: BLE001
            logger.exception('Не удалось финализировать статус перед DLQ')

    async def _dead(
        self,
        message: AbstractIncomingMessage,
        target: str,
        reason: str,
        task: AnyTask | None = None,
        attempt: int = 1,
    ) -> None:
        metrics.DEAD_LETTER.labels(target, reason).inc()
        if task is not None:
            await self._finalize(task, attempt, reason)
        # requeue=False: рабочая очередь сама отправит сообщение в DLX
        # (x-dead-letter-exchange настроен в топологии, проверено в батче 1).
        await message.nack(requeue=False)

    async def drain(self, timeout: float) -> None:
        deadline = asyncio.get_running_loop().time() + timeout
        while self._inflight and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.2)
        if self._inflight:
            logger.warning('Остановка: %s задач не успели завершиться', self._inflight)


async def run() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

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
    http = httpx.AsyncClient(
        timeout=httpx.Timeout(settings.AUTH_TIMEOUT_SECONDS),
        limits=httpx.Limits(max_connections=64, max_keepalive_connections=32),
    )
    auth = AuthClient(http, settings)
    catalog = CatalogClient(http, settings)
    senders = build_senders(settings)
    handlers = {
        'fanout': FanoutHandler(auth),
        'deliver.email': DeliverHandler(
            auth,
            catalog,
            senders,
            settings.DEFAULT_LOCALE,
            claim_stale_seconds=settings.DELIVER_CLAIM_STALE_SECONDS,
        ),
        'deliver.sms': DeliverHandler(
            auth,
            catalog,
            senders,
            settings.DEFAULT_LOCALE,
            claim_stale_seconds=settings.DELIVER_CLAIM_STALE_SECONDS,
        ),
        'deliver.push': DeliverHandler(
            auth,
            catalog,
            senders,
            settings.DEFAULT_LOCALE,
            claim_stale_seconds=settings.DELIVER_CLAIM_STALE_SECONDS,
        ),
    }
    publish_channel = await connection.channel()
    retry_exchange = await publish_channel.declare_exchange(
        RETRY_EXCHANGE, ExchangeType.TOPIC, passive=True
    )
    worker = Worker(handlers, retry_exchange)
    fanout_channel = await connection.channel()
    await fanout_channel.set_qos(prefetch_count=settings.FANOUT_PREFETCH)
    deliver_channel = await connection.channel()
    await deliver_channel.set_qos(prefetch_count=settings.WORKER_PREFETCH)
    tags: list[tuple] = []
    try:
        for target in TARGETS:
            channel = fanout_channel if target == 'fanout' else deliver_channel
            queue = await channel.declare_queue(queue_name(target), passive=True)
            tag = await queue.consume(lambda msg, t=target: worker.handle(t, msg), no_ack=False)
            tags.append((queue, tag))
        metrics.serve(settings.METRICS_PORT)
        logger.info(
            '%s запущен: targets=%s email_backend=%s',
            settings.PROJECT_NAME,
            TARGETS,
            settings.EMAIL_BACKEND,
        )
        await stop.wait()
    finally:
        logger.info('Остановка %s...', settings.PROJECT_NAME)
        for queue, tag in tags:
            with suppress(Exception):
                await queue.cancel(tag)
        await worker.drain(settings.SHUTDOWN_GRACE_SECONDS)
        with suppress(Exception):
            await publish_channel.close()
        with suppress(Exception):
            await fanout_channel.close()
        with suppress(Exception):
            await deliver_channel.close()
        await http.aclose()
        await broker.close()
        await close_db()
        logger.info('%s остановлен', settings.PROJECT_NAME)


if __name__ == '__main__':
    asyncio.run(run())

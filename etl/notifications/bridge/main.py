"""Kafka auth.users / catalog.films -> inbox_events + outbox.
Точка входа: python -m bridge.main
"""

from __future__ import annotations

import asyncio
import logging
import signal
from contextlib import suppress
from typing import Any

from aiokafka import AIOKafkaConsumer
from aiokafka.errors import KafkaError

from bridge import metrics
from common import intake
from common.config import BridgeSettings
from common.context import request_context
from common.contracts import parse_domain_event
from common.errors import is_retryable
from common.logger import configure_logging
from common.messaging import HEADER_REQUEST_ID
from common.tracing import configure_tracer, consumer_span
from db.postgres import check_postgres, close_db, get_engine, init_db, session_scope

settings = BridgeSettings()
configure_logging(settings.LOG_LEVEL, settings.PROJECT_NAME)
logger = logging.getLogger(__name__)

TOPICS = (settings.AUTH_USERS_TOPIC, settings.CATALOG_FILMS_TOPIC)


def _kafka_headers(raw: Any) -> dict[str, str]:
    """aiokafka отдаёт кортеж (str, bytes); пропагатору нужен str."""
    result: dict[str, str] = {}
    for key, value in raw or ():
        result[str(key)] = (
            value.decode('utf-8', errors='replace') if isinstance(value, bytes) else str(value)
        )
    return result


async def _handle_message(session, topic: str, message) -> None:
    headers = _kafka_headers(message.headers)
    # Наш продюсер кладёт x-request-id, ugc-api — request_id: поддерживаем оба.
    request_id = headers.get(HEADER_REQUEST_ID) or headers.get('request_id')
    with request_context(request_id):
        with consumer_span(
            'kafka.consume',
            headers,
            {
                'messaging.kafka.topic': topic,
                'messaging.kafka.partition': message.partition,
                'messaging.kafka.offset': message.offset,
            },
        ):
            event = parse_domain_event(topic, message.value)
            if event is None:
                # Не наш тип/битый JSON: чужой продюсер не должен ронять поток.
                metrics.IGNORED.labels(topic).inc()
                return
            result = await intake.accept_domain_event(session, event, headers=headers)
            metrics.APPLIED.labels(topic, result.status).inc()
            if result.status == 'ignored':
                logger.info('Событие %s/%s пропущено: %s', topic, event.event_key, result.reason)


def _rewind(consumer: AIOKafkaConsumer, tp, offset: int) -> None:
    if tp not in consumer.assignment():
        # После ребаланса партиция нам не принадлежит: новый владелец начнёт
        # с последнего закоммиченного оффсета, потери нет.
        logger.warning('Партиция %s не назначена — откат не нужен', tp)
        return
    consumer.seek(tp, offset)
    metrics.REWINDS.labels(tp.topic).inc()
    logger.info('Позиция чтения %s откатана на оффсет %s', tp, offset)


async def _update_lag(consumer: AIOKafkaConsumer, tp) -> None:
    highwater = consumer.highwater(tp)
    committed = await consumer.committed(tp)
    if highwater is None or committed is None:
        return
    metrics.LAG.labels(tp.topic, str(tp.partition)).set(max(0, highwater - committed))


async def _process_partition(consumer: AIOKafkaConsumer, tp, messages) -> None:
    metrics.CONSUMED.labels(tp.topic).inc(len(messages))
    for message in messages:
        try:
            async with session_scope() as session:
                await _handle_message(session, tp.topic, message)
        except Exception as exc:  # noqa: BLE001
            if is_retryable(exc):
                # Временный сбой (БД моргнула): не коммитим, откатываем позицию
                # именно на это сообщение — предыдущие уже в БД.
                metrics.ERRORS.labels('apply').inc()
                logger.exception(
                    'Событие %s@%s не применено, перечитываем: %s', tp, message.offset, exc
                )
                _rewind(consumer, tp, message.offset)
                await asyncio.sleep(2)
                return
            # Безнадёжные данные: пропускаем, иначе поток встанет навсегда.
            metrics.ERRORS.labels('poison').inc()
            logger.error('Событие %s@%s безнадёжно, пропущено: %s', tp, message.offset, exc)

    await consumer.commit({tp: messages[-1].offset + 1})
    await _update_lag(consumer, tp)


async def run() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    init_db(settings)
    await check_postgres()
    logger.info('PostgreSQL доступен')

    consumer = AIOKafkaConsumer(
        *TOPICS,
        bootstrap_servers=settings.KAFKA_BOOTSTRAP_SERVERS,
        group_id=settings.KAFKA_GROUP_ID,
        enable_auto_commit=False,
        auto_offset_reset='earliest',
        max_poll_records=settings.KAFKA_MAX_POLL_RECORDS,
    )
    configure_tracer(
        settings.PROJECT_NAME,
        exporter=settings.OTEL_TRACES_EXPORTER,
        endpoint=settings.OTEL_EXPORTER_OTLP_ENDPOINT,
        engine=get_engine().sync_engine,
    )

    try:
        await consumer.start()

        available = await consumer.topics()
        missing = [topic for topic in TOPICS if topic not in available]
        if missing:
            raise RuntimeError(f'Топики Kafka отсутствуют: {missing}. Запустите kafka-init.')

        metrics.serve(settings.METRICS_PORT)
        logger.info(
            '%s запущен: topics=%s group=%s', settings.PROJECT_NAME, TOPICS, settings.KAFKA_GROUP_ID
        )

        while not stop.is_set():
            try:
                batch = await consumer.getmany(
                    timeout_ms=settings.BATCH_TIMEOUT_MS,
                    max_records=settings.KAFKA_MAX_POLL_RECORDS,
                )
            except KafkaError as exc:
                metrics.ERRORS.labels('consume').inc()
                logger.error('Kafka недоступна: %s, пауза 2с', exc)
                await asyncio.sleep(2)
                continue

            for tp, messages in batch.items():
                if stop.is_set():
                    break
                await _process_partition(consumer, tp, messages)
    finally:
        with suppress(Exception):
            await consumer.stop()
        await close_db()
        logger.info('%s остановлен', settings.PROJECT_NAME)


if __name__ == '__main__':
    asyncio.run(run())

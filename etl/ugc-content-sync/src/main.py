"""Kafka catalog.films -> локальная реплика ugc_content.films.

At-least-once: оффсет коммитится только после применения пачки в БД.
Идемпотентность: upsert по id, delete по id — повтор события безвреден.
Порядок: key=film_id, одна партиция на фильм, обработка внутри партиции
последовательная — upsert и delete не могут переставиться.
"""

import asyncio
import json
import logging
import signal
import uuid
from contextlib import suppress

import metrics
from aiokafka import AIOKafkaConsumer
from aiokafka.errors import KafkaError
from config import config
from reconcile import reconcile_once
from store import FilmStore

logging.basicConfig(
    level=config.LOG_LEVEL,
    format='%(asctime)s %(name)s %(levelname)s %(message)s',
)
logger = logging.getLogger(__name__)


async def _apply(store: FilmStore, raw: bytes) -> None:
    payload = json.loads(raw)
    event_type = payload['event_type']
    film_id = uuid.UUID(payload['film_id'])
    metrics.CONSUMED.labels(event_type).inc()

    if event_type == 'upsert':
        await store.upsert(film_id)
    elif event_type == 'deleted':
        await store.delete(film_id)
    else:
        raise ValueError(f'Неизвестный event_type: {event_type}')
    metrics.APPLIED.labels(event_type).inc()


async def _reconcile_loop(store: FilmStore, stop: asyncio.Event) -> None:
    while not stop.is_set():
        await reconcile_once(store)
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=config.RECONCILE_INTERVAL_SECONDS)


async def run() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    store = FilmStore()
    consumer: AIOKafkaConsumer | None = None
    reconciler: asyncio.Task | None = None

    try:
        await store.start()
        metrics.serve(config.METRICS_PORT)

        consumer = AIOKafkaConsumer(
            config.CATALOG_FILMS_TOPIC,
            bootstrap_servers=config.KAFKA_BOOTSTRAP_SERVERS,
            group_id=config.KAFKA_GROUP_ID,
            enable_auto_commit=False,
            auto_offset_reset='earliest',
            max_poll_records=config.KAFKA_MAX_POLL_RECORDS,
        )
        await consumer.start()
        logger.info('Sync запущен: topic=%s', config.CATALOG_FILMS_TOPIC)

        reconciler = asyncio.create_task(_reconcile_loop(store, stop))

        while not stop.is_set():
            try:
                batch = await consumer.getmany(
                    timeout_ms=config.BATCH_TIMEOUT_MS,
                    max_records=config.KAFKA_MAX_POLL_RECORDS,
                )
            except KafkaError as exc:
                logger.error('Kafka недоступна: %s, пауза 2с', exc)
                metrics.ERRORS.labels('consume').inc()
                await asyncio.sleep(2)
                continue

            for tp, messages in batch.items():
                for msg in messages:
                    try:
                        await _apply(store, msg.value)
                    except Exception:
                        # Poison message не должен останавливать поток справочника.
                        # Расхождение поймает сверка.
                        metrics.ERRORS.labels('apply').inc()
                        logger.exception(
                            'Событие %s/%s@%s не применено', tp.topic, tp.partition, msg.offset
                        )
                await consumer.commit({tp: messages[-1].offset + 1})
                hw = consumer.highwater(tp)
                if hw is not None:
                    metrics.LAG.labels(str(tp.partition)).set(max(0, hw - messages[-1].offset - 1))
    finally:
        if reconciler is not None:
            reconciler.cancel()
            with suppress(asyncio.CancelledError):
                await reconciler
        if consumer is not None:
            await consumer.stop()
        await store.close()
        logger.info('Sync остановлен')


if __name__ == '__main__':
    asyncio.run(run())

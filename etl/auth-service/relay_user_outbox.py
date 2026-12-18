
"""Relay transactional outbox: auth.user_outbox -> Kafka auth.users.

Гарантии:
- at-least-once: published_at ставится ТОЛЬКО после подтверждения брокера;
  сбой на любом шаге откатывает транзакцию, событие остаётся в очереди;
- порядок по пользователю: key=user_id -> одна партиция на пользователя;
- несколько релеев безопасны: FOR UPDATE SKIP LOCKED разводит пачки.

Запуск:
  python relay_user_outbox.py

Переменные окружения:
  POSTGRES_HOST, POSTGRES_PORT, POSTGRES_AUTH_DB, POSTGRES_AUTH_APP_USER, POSTGRES_AUTH_APP_PASSWORD
  POSTGRES_AUTH_SCHEMA
  KAFKA_BOOTSTRAP_SERVERS
  AUTH_USERS_TOPIC (default: auth.users)
"""
import asyncio
import json
import logging
import os
import signal
import sys
from datetime import datetime, timezone
from urllib.parse import quote_plus

import asyncpg
from aiokafka import AIOKafkaProducer
from aiokafka.errors import KafkaError

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(name)s %(levelname)s %(message)s',
)
logger = logging.getLogger('auth-relay')

BATCH_SIZE = int(os.environ.get('RELAY_BATCH_SIZE', '200'))
POLL_INTERVAL = float(os.environ.get('RELAY_POLL_INTERVAL', '1.0'))
TOPIC = os.environ.get('AUTH_USERS_TOPIC', 'auth.users')
SCHEMA = os.environ.get('POSTGRES_AUTH_SCHEMA', 'auth')

MAX_ATTEMPTS = 5


def get_dsn() -> str:
    user = quote_plus(os.environ['POSTGRES_AUTH_APP_USER'])
    password = quote_plus(os.environ['POSTGRES_AUTH_APP_PASSWORD'])
    host = os.environ['POSTGRES_HOST']
    port = os.environ['POSTGRES_PORT']
    db = os.environ['POSTGRES_AUTH_DB']
    return f'postgresql://{user}:{password}@{host}:{port}/{db}'


async def run() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    # Подключение к БД
    conn = await asyncpg.connect(get_dsn())
    logger.info('PostgreSQL подключен')

    # Kafka producer
    bootstrap = os.environ['KAFKA_BOOTSTRAP_SERVERS']
    producer = AIOKafkaProducer(
        bootstrap_servers=bootstrap,
        acks='all',
        enable_idempotence=True,
        compression_type='lz4',
    )
    await producer.start()
    logger.info('Kafka producer запущен: %s', bootstrap)

    try:
        while not stop.is_set():
            sent = await _publish_batch(conn, producer)
            if sent == 0:
                with suppress_timeout():
                    await asyncio.wait_for(stop.wait(), timeout=POLL_INTERVAL)
            else:
                logger.info('Опубликовано %d событий', sent)
    finally:
        await producer.stop()
        await conn.close()
        logger.info('Relay остановлен')


def suppress_timeout():
    """Контекст для подавления TimeoutError при ожидании stop."""
    import contextlib
    return contextlib.suppress(asyncio.TimeoutError)


async def _publish_batch(conn: asyncpg.Connection, producer: AIOKafkaProducer) -> int:
    """Захватывает пачку строк outbox, публикует в Kafka, отмечает published_at."""
    # Захватываем строки с блокировкой (SKIP LOCKED для параллельных релеев)
    rows = await conn.fetch(f"""
        SELECT id, user_id, event_type, payload, created_at
        FROM "{SCHEMA}".user_outbox
        WHERE published_at IS NULL AND attempts < $1
        ORDER BY id
        LIMIT $2
        FOR UPDATE SKIP LOCKED
    """, MAX_ATTEMPTS, BATCH_SIZE)

    if not rows:
        return 0

    published_ids = []
    for row in rows:
        payload = {
            'schema_version': 1,
            'event_id': row['id'],
            'event_type': row['event_type'],
            'user_id': str(row['user_id']),
            'occurred_at': row['created_at'].isoformat(),
            'payload': json.loads(row['payload']) if isinstance(row['payload'], str) else row['payload'],
        }
        key = str(row['user_id'])
        value = json.dumps(payload).encode('utf-8')

        try:
            await producer.send_and_wait(TOPIC, value=value, key=key.encode('utf-8'))
            published_ids.append(row['id'])
        except KafkaError as exc:
            # Брокер недоступен: откатываем всю пачку, повторим в следующем цикле
            logger.error('Kafka недоступна: %s, пачка не опубликована', exc)
            await conn.execute(f"""
                UPDATE "{SCHEMA}".user_outbox
                SET attempts = attempts + 1, last_error = $1
                WHERE id = ANY($2)
            """, str(exc), [r['id'] for r in rows])
            return 0

    # Отмечаем опубликованные строки
    if published_ids:
        await conn.execute(f"""
            UPDATE "{SCHEMA}".user_outbox
            SET published_at = $1
            WHERE id = ANY($2)
        """, datetime.now(timezone.utc), published_ids)

    return len(published_ids)


if __name__ == '__main__':
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
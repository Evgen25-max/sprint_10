
"""Сквозная проверка: HTTP -> БД -> outbox -> Rabbit и Kafka -> БД -> outbox -> Rabbit.

Запуск внутри контейнера моста (там есть все нужные переменные и библиотеки):
  docker compose -f docker-compose.yml -f docker-compose.notifications.yml \
      exec notifications-bridge python tools/verify_pipeline.py

Сообщения из очередей НЕ вычитываем: воркер появится в батче 6, до него
задачи копятся в notifications.deliver.email и notifications.fanout — это
ожидаемое состояние, а не дефект.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone

import aio_pika
import asyncpg
import httpx
from aiokafka import AIOKafkaProducer

from common.topology import amqp_url_from_env, queue_name

API = os.getenv('NOTIFICATIONS_API_URL', 'http://notifications-api:8005')
PREFIX = f'{API}/api/v1/notifications'
SCHEMA = os.environ['NOTIFICATIONS_SCHEMA']
AUTH_TOPIC = os.getenv('AUTH_USERS_TOPIC', 'auth.users')
FILMS_TOPIC = os.environ['CATALOG_FILMS_TOPIC']
PROBLEMS: list[str] = []


def check(title: str, ok: bool, detail: str = '') -> None:
    print(f'{"OK  " if ok else "FAIL"} {title}{": " + detail if detail else ""}')
    if not ok:
        PROBLEMS.append(title)


async def wait_for(coro_fn, timeout: float = 30.0, interval: float = 0.5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = await coro_fn()
        if value:
            return value
        await asyncio.sleep(interval)
    return None


async def main() -> int:
    conn = await asyncpg.connect(
        host=os.environ['NOTIFICATIONS_HOST'], port=int(os.environ['NOTIFICATIONS_PORT']),
        user=os.environ['NOTIFICATIONS_APP_USER'],
        password=os.environ['NOTIFICATIONS_APP_PASSWORD'],
        database=os.environ['NOTIFICATIONS_DB'],
    )
    connection = await aio_pika.connect_robust(amqp_url_from_env(), timeout=10)
    channel = await connection.channel()

    async def depth(queue: str) -> int:
        declared = await channel.declare_queue(queue, passive=True)
        return declared.declaration_result.message_count

    producer = AIOKafkaProducer(
        bootstrap_servers=os.environ['KAFKA_BOOTSTRAP_SERVERS'],
        acks='all', enable_idempotence=True,
    )
    await producer.start()
    internal = {'X-Internal-Key': os.environ['INTERNAL_API_KEY']}

    async def send(topic: str, key: str, payload: dict) -> None:
        await producer.send_and_wait(
            topic, key=key.encode(), value=json.dumps(payload).encode('utf-8'),
            headers=[('x-request-id', uuid.uuid4().hex.encode())],
        )

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            health = await client.get(f'{API}/health')
            check('API доступен', health.status_code == 200, health.text[:120])

            # --- 1. HTTP -> outbox -> Rabbit ---------------------------------
            email_queue = queue_name('deliver.email')
            before = await depth(email_queue)
            user_id = str(uuid.uuid4())
            response = await client.post(
                f'{PREFIX}/events', headers=internal,
                json={'user_id': user_id, 'channel': 'email',
                      'template_code': 'welcome', 'event_id': str(uuid.uuid4())},
            )
            check('заявка принята', response.status_code == 202, response.text)
            notification_id = response.json()['notification_id']

            published = await wait_for(lambda: conn.fetchval(
                f"SELECT published_at FROM {SCHEMA}.outbox "
                "WHERE payload->>'notification_id' = $1", notification_id,
            ))
            check('релей опубликовал задачу (published_at проставлен)', published is not None)

            after = await depth(email_queue)
            check('сообщение в очереди доставки', after > before, f'{before} -> {after}')

            # --- 2. Kafka auth.users -> приветственное письмо ----------------
            kafka_user = str(uuid.uuid4())
            event_id = str(uuid.uuid4())
            registered = {
                'schema_version': 1, 'event_id': event_id,
                'event_type': 'user.registered', 'user_id': kafka_user,
                'occurred_at': datetime.now(timezone.utc).isoformat(),
            }
            await send(AUTH_TOPIC, kafka_user, registered)

            processed = await wait_for(lambda: conn.fetchval(
                f"SELECT status FROM {SCHEMA}.inbox_events "
                "WHERE source = $1 AND event_key = $2", AUTH_TOPIC, event_id,
            ))
            check('мост обработал событие регистрации', processed == 'processed', str(processed))

            welcome_id = await wait_for(lambda: conn.fetchval(
                f'SELECT id FROM {SCHEMA}.notifications '
                "WHERE user_id = $1 AND category = 'welcome'", uuid.UUID(kafka_user),
            ))
            check('создано приветственное уведомление', welcome_id is not None)

            welcome_published = await wait_for(lambda: conn.fetchval(
                f"SELECT published_at FROM {SCHEMA}.outbox "
                "WHERE payload->>'notification_id' = $1", str(welcome_id),
            ))
            check('приветственная задача опубликована', welcome_published is not None)

            await send(AUTH_TOPIC, kafka_user, registered)
            await asyncio.sleep(3)
            inbox_count = await conn.fetchval(
                f'SELECT count(*) FROM {SCHEMA}.inbox_events '
                'WHERE source = $1 AND event_key = $2', AUTH_TOPIC, event_id,
            )
            check('повтор события из Kafka не задвоил обработку', inbox_count == 1,
                  f'rows={inbox_count}')

            # --- 3. Kafka catalog.films -> кампания -> нарезка ---------------
            fanout_queue = queue_name('fanout')
            fanout_before = await depth(fanout_queue)
            film_id = str(uuid.uuid4())
            film_event = {
                'schema_version': 1, 'event_id': str(uuid.uuid4()),
                'event_type': 'upsert', 'film_id': film_id,
                'occurred_at': datetime.now(timezone.utc).isoformat(),
            }
            await send(FILMS_TOPIC, film_id, film_event)

            campaign_id = await wait_for(lambda: conn.fetchval(
                f'SELECT id FROM {SCHEMA}.campaigns '
                "WHERE context->>'film_id' = $1", film_id,
            ))
            check('по новому фильму создана кампания', campaign_id is not None)

            fanout_published = await wait_for(lambda: conn.fetchval(
                f"SELECT published_at FROM {SCHEMA}.outbox "
                "WHERE task_type = 'fanout' AND payload->>'campaign_id' = $1",
                str(campaign_id),
            ))
            check('задача нарезки опубликована', fanout_published is not None)
            fanout_after = await depth(fanout_queue)
            check('задача нарезки в очереди', fanout_after > fanout_before,
                  f'{fanout_before} -> {fanout_after}')

            film_event['event_id'] = str(uuid.uuid4())
            await send(FILMS_TOPIC, film_id, film_event)
            await asyncio.sleep(3)
            campaigns = await conn.fetchval(
                f'SELECT count(*) FROM {SCHEMA}.campaigns '
                "WHERE context->>'film_id' = $1", film_id,
            )
            check('правка фильма не создаёт второй анонс', campaigns == 1,
                  f'campaigns={campaigns}')

            # --- 4. Очередь outbox опустела ----------------------------------
            pending = await wait_for(lambda: conn.fetchval(
                f'SELECT count(*) = 0 FROM {SCHEMA}.outbox '
                'WHERE published_at IS NULL AND attempts < 5',
            ))
            check('неопубликованных задач не осталось', bool(pending))
    finally:
        await producer.stop()
        await channel.close()
        await connection.close()
        await conn.close()

    if PROBLEMS:
        print(f'\nПРОВАЛЕНО: {", ".join(PROBLEMS)}', file=sys.stderr)
        return 1
    print('\nОба пути замкнуты: HTTP и Kafka -> БД -> outbox -> RabbitMQ.')
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
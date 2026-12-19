
"""Проверка воркера: логика обработчиков + живая лестница ретраев и DLQ.

Запуск внутри контейнера воркера:
    docker compose -f docker-compose.yml -f docker-compose.notifications.yml \
        exec notifications-worker python tools/verify_worker.py

Часть A вызывает обработчики напрямую с подменённым HTTP-транспортом
(httpx.MockTransport): рендер, статусы, дедуп и нарезка проверяются без
готовности auth-service. Счётчики этой части живут в процессе скрипта и
в /metrics долгоживущего воркера не появляются — это нормально.

Часть B проверяет транспорт на живом воркере. Два принципиальных момента:
1) probe создаётся с СУЩЕСТВУЮЩЕЙ строкой уведомления. Иначе воркер падает
   на «уведомление не найдено» (PermanentError) и уходит в DLQ сразу —
   ветка «попытки исчерпаны» и лестница ретраев не проверяются вовсе.
2) Утверждения строятся на монотонных счётчиках воркера (delta >= 1), а не
   на глубине очередей: посторонний backlog делает проверку глубины
   ложноположительной. Счётчик только растёт, поэтому «вырос» — доказательство.

Проверка повтора захваченной попытки (ревью №1): свежий захват больше
НЕ ack'ается молча — он уходит в повтор (TransientError), поэтому ждём
рост retries, а не duplicates{scope=attempt}. Сценарий детерминирован:
захват создаётся скриптом напрямую в БД (имитация падения воркера сразу
после записи 'sending'), поэтому результат не зависит от готовности
auth-service.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
import uuid
from uuid import UUID, uuid4

import aio_pika
import httpx
from sqlalchemy import insert

from common import intake
from common.contracts import DeliverTask, FanoutTask
from common.messaging import MAX_ATTEMPTS, build_message
from common.topology import TASKS_EXCHANGE, amqp_url_from_env, dead_queue_name, queue_name
from db.models import Notification
from db.postgres import check_postgres, close_db, init_db, session_scope
from worker.clients import AuthClient, CatalogClient
from worker.config import settings
from worker.deliver import DeliverHandler
from worker.fanout import FanoutHandler
from worker.repo import WorkerRepo
from worker.senders import build_senders

PROBLEMS: list[str] = []
AUDIENCE: list[UUID] = [uuid4() for _ in range(3)]
FILM_ID = uuid4()
METRICS_URL = 'http://localhost:9106/metrics'


def check(title: str, ok: bool, detail: str = '') -> None:
    print(f'{"OK  " if ok else "FAIL"} {title}{": " + detail if detail else ""}')
    if not ok:
        PROBLEMS.append(title)


def stub_transport(request: httpx.Request) -> httpx.Response:
    """Мини-контракт auth-service и каталога — ровно то, что реализует батч 7."""
    if request.url.path == '/api/v1/internal/users/contacts':
        asked = json.loads(request.content)['user_ids']
        users = [
            {'id': str(u), 'email': f'user{i}@example.com',
             'first_name': 'Иван', 'last_name': 'Петров'}
            for i, u in enumerate(AUDIENCE) if str(u) in asked
        ]
        return httpx.Response(200, json={'users': users})
    if request.url.path == '/api/v1/internal/users':
        after = request.url.params.get('after')
        limit = int(request.url.params.get('limit', '500'))
        rest = sorted((u for u in AUDIENCE if after is None or str(u) > after), key=str)
        page = rest[:limit]
        return httpx.Response(200, json={
            'ids': [str(u) for u in page],
            'next_after': str(page[-1]) if len(page) == limit and len(rest) > limit else None,
        })
    if request.url.path.startswith('/api/v1/movies/'):
        return httpx.Response(200, json={'title': 'Тестовый фильм', 'rating': 8.1})
    return httpx.Response(404, json={'detail': 'Not Found'})


async def part_a() -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(stub_transport)) as http:
        auth = AuthClient(http, settings)
        catalog = CatalogClient(http, settings)
        senders = build_senders(settings)
        deliver = DeliverHandler(auth, catalog, senders, settings.DEFAULT_LOCALE)
        fanout = FanoutHandler(auth)
        user_id = AUDIENCE[0]

        async with session_scope() as session:
            notification_id, _ = await intake.create_notification(
                session, user_id=user_id, channel='email', category='welcome',
                template_code='welcome', idempotency_key=f'verify:{uuid4()}',
            )
        task = DeliverTask(
            notification_id=notification_id, user_id=user_id, channel='email',
            template_code='welcome', idempotency_key=f'verify:{notification_id}',
        )
        await deliver(task, attempt=1)
        async with session_scope() as session:
            row = await WorkerRepo(session).get_notification(notification_id)
        check('доставка: статус sent', row.status == 'sent', row.status)
        check('доставка: ФИО подставлено', 'Иван' in row.subject or 'Иван' in row.body, row.subject)
        check('доставка: sent_at проставлен', row.sent_at is not None)

        await deliver(task, attempt=1)
        async with session_scope() as session:
            again = await WorkerRepo(session).get_notification(notification_id)
        check('доставка: повтор идемпотентен', again.status == 'sent' and again.attempts == 1,
              f'attempts={again.attempts}')

        async with session_scope() as session:
            stranger_id, _ = await intake.create_notification(
                session, user_id=uuid4(), channel='email', category='welcome',
                template_code='welcome', idempotency_key=f'verify:{uuid4()}',
            )
        await deliver(DeliverTask(
            notification_id=stranger_id, user_id=uuid4(), channel='email',
            template_code='welcome', idempotency_key=f'verify:{stranger_id}',
        ), attempt=1)
        async with session_scope() as session:
            stranger = await WorkerRepo(session).get_notification(stranger_id)
        check('доставка: удалённый юзер -> failed', stranger.status == 'failed', stranger.status)

        async with session_scope() as session:
            sms_id, _ = await intake.create_notification(
                session, user_id=user_id, channel='sms', category='custom',
                idempotency_key=f'verify:{uuid4()}',
                subject_override='Привет, {{ first_name }}', body_override='Текст',
            )
        await deliver(DeliverTask(
            notification_id=sms_id, user_id=user_id, channel='sms',
            subject_override='Привет, {{ first_name }}', body_override='Текст',
            idempotency_key=f'verify:{sms_id}',
        ), attempt=1)
        async with session_scope() as session:
            sms = await WorkerRepo(session).get_notification(sms_id)
        check('доставка: sms без телефона -> skipped_no_contact',
              sms.status == 'skipped_no_contact', sms.status)

        async with session_scope() as session:
            campaign_id = await intake.create_campaign(
                session, name='verify', template_code='new_film', channel='email',
                context={'film_id': str(FILM_ID)}, batch_size=2,
            )
        await fanout(FanoutTask(campaign_id=campaign_id, batch_size=2), attempt=1)
        async with session_scope() as session:
            campaign = await WorkerRepo(session).get_campaign(campaign_id)
        check('кампания: первая страница нарезана',
              campaign.pages_done == 1 and campaign.recipients_created == 2,
              f'pages={campaign.pages_done} recipients={campaign.recipients_created}')
        check('кампания: курсор продвинут', campaign.cursor_after is not None)

        await fanout(FanoutTask(campaign_id=campaign_id,
                                audience_after=campaign.cursor_after, batch_size=2), attempt=1)
        async with session_scope() as session:
            campaign = await WorkerRepo(session).get_campaign(campaign_id)
        check('кампания: добита до completed',
              campaign.status == 'completed' and campaign.recipients_created == 3,
              f'status={campaign.status} recipients={campaign.recipients_created}')

        async with session_scope() as session:
            film_notification_id, _ = await intake.create_notification(
                session, user_id=user_id, channel='email', category='campaign',
                template_code='new_film', idempotency_key=f'verify:{uuid4()}',
                context={'film_id': str(FILM_ID)}, campaign_id=campaign_id,
            )
        await deliver(DeliverTask(
            notification_id=film_notification_id, user_id=user_id, channel='email',
            template_code='new_film', context={'film_id': str(FILM_ID)},
            idempotency_key=f'verify:{film_notification_id}',
        ), attempt=1)
        async with session_scope() as session:
            film_row = await WorkerRepo(session).get_notification(film_notification_id)
        check('анонс: название фильма подставлено', 'Тестовый фильм' in film_row.subject,
              film_row.subject)


def _metric(text: str, name: str, **labels: str) -> float:
    """Сумма значений счётчика по заданным меткам.

    Строки *_created не совпадают с префиксом name + '{' и не попадают в сумму.
    """
    total = 0.0
    for line in text.splitlines():
        if line.startswith('#') or not line.startswith(f'{name}{{'):
            continue
        if all(f'{key}="{value}"' in line for key, value in labels.items()):
            total += float(line.rsplit(' ', 1)[1])
    return total


async def _seed_notification(notification_id: UUID) -> None:
    """Строка уведомления БЕЗ записи в outbox.

    Без outbox релей не опубликует эту задачу сам, и весь прирост счётчиков
    будет принадлежать нашим probe — атрибуция однозначная.
    """
    async with session_scope() as session:
        await session.execute(
            insert(Notification).values(
                id=notification_id, user_id=uuid4(), channel='email', category='custom',
                template_code='welcome', status='pending',
                idempotency_key=f'verify-transport:{notification_id}',
            )
        )


async def part_b() -> None:
    exhausted_id, retry_id, crash_id = uuid4(), uuid4(), uuid4()
    await _seed_notification(exhausted_id)
    await _seed_notification(retry_id)
    await _seed_notification(crash_id)
    connection = await aio_pika.connect_robust(amqp_url_from_env(), timeout=10)
    async with connection:
        channel = await channel_factory(connection)
        tasks = await channel.declare_exchange(
            TASKS_EXCHANGE, aio_pika.ExchangeType.TOPIC, passive=True
        )
        dead = dead_queue_name('deliver.email')
        declared = await channel.declare_queue(dead, passive=True)
        dead_before = declared.declaration_result.message_count

        async with httpx.AsyncClient(timeout=10.0) as client:
            async def scrape() -> str:
                return (await client.get(METRICS_URL)).text

            async def wait_metric(name: str, before: float, timeout: float, **labels) -> float:
                deadline = time.monotonic() + timeout
                value = before
                while time.monotonic() < deadline:
                    value = _metric(await scrape(), name, **labels)
                    if value > before:
                        break
                    await asyncio.sleep(0.5)
                return value

            # --- Ветка «попытки исчерпаны» -> DLQ --------------------------
            before = _metric(await scrape(), 'notifications_worker_dead_letter_total',
                             reason='exhausted', target='deliver.email')
            probe = DeliverTask(
                notification_id=exhausted_id, user_id=uuid4(), channel='email',
                template_code='welcome', idempotency_key=f'verify-exhausted:{exhausted_id}',
            )
            await tasks.publish(build_message(probe, attempt=MAX_ATTEMPTS),
                                routing_key='deliver.email', mandatory=True)
            after = await wait_metric('notifications_worker_dead_letter_total', before, 30.0,
                                      reason='exhausted', target='deliver.email')
            check('DLQ: исчерпанные попытки -> dead_letter{reason=exhausted}',
                  after > before, f'{before} -> {after}')
            declared = await channel.declare_queue(dead, passive=True)
            check('DLQ: сообщение легло в очередь и осталось там',
                  declared.declaration_result.message_count >= dead_before + 1,
                  f'{dead_before} -> {declared.declaration_result.message_count}')

            # --- Ветка «временный сбой» -> лестница ретраев ----------------
            before = _metric(await scrape(), 'notifications_worker_retries_total',
                             delay='5', target='deliver.email')
            probe = DeliverTask(
                notification_id=retry_id, user_id=uuid4(), channel='email',
                template_code='welcome', idempotency_key=f'verify-retry:{retry_id}',
            )
            await tasks.publish(build_message(probe, attempt=1),
                                routing_key='deliver.email', mandatory=True)
            after = await wait_metric('notifications_worker_retries_total', before, 30.0,
                                      delay='5', target='deliver.email')
            check('retry: временный сбой -> retries{delay=5}', after > before,
                  f'{before} -> {after}')

            # --- Ревью №1: свежий захват не теряется -----------------------
            # Имитируем падение воркера сразу после записи 'sending':
            # захват закоммичен, доставки нет. Повтор той же задачи обязан
            # уйти в повтор (TransientError), а не ack'нуться молча.
            # duplicates{scope=attempt} теперь срабатывает только на
            # восстановлении после УСПЕШНОЙ отправки — здесь его не ждём.
            async with session_scope() as session:
                claimed = await WorkerRepo(session).claim_attempt(crash_id, 1)
            check('retry: захват для сценария падения создан', claimed)
            retries_before = _metric(await scrape(), 'notifications_worker_retries_total',
                                     delay='5', target='deliver.email')
            crash_probe = DeliverTask(
                notification_id=crash_id, user_id=uuid4(), channel='email',
                template_code='welcome', idempotency_key=f'verify-crash:{crash_id}',
            )
            await tasks.publish(build_message(crash_probe, attempt=1),
                                routing_key='deliver.email', mandatory=True)
            retries_after = await wait_metric(
                'notifications_worker_retries_total', retries_before, 30.0,
                delay='5', target='deliver.email',
            )
            check('retry: свежий захват не теряется (уходит в повтор)',
                  retries_after > retries_before,
                  f'{retries_before} -> {retries_after}')

        await channel.close()


async def channel_factory(connection):
    return await connection.channel()


async def main() -> int:
    init_db(settings)
    await check_postgres()
    try:
        await part_a()
        await part_b()
    finally:
        await close_db()
    if PROBLEMS:
        print(f'\nПРОВАЛЕНО: {", ".join(PROBLEMS)}', file=sys.stderr)
        return 1
    print('\nВоркер: рендер, статусы, дедуп, нарезка, ретраи и DLQ подтверждены.')
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
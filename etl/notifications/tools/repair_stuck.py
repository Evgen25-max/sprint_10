
"""Починка зависших сущностей + доказательство, что новые не зависают.

Запуск внутри контейнера воркера:
  docker compose -f docker-compose.yml -f docker-compose.notifications.yml \
      exec notifications-worker python tools/repair_stuck.py --apply

Критерии «зависла» — точные, без угадывания по времени там, где это возможно:

* notifications: status='sending' AND attempts >= MAX_ATTEMPTS.
  У последней попытки нет продолжения (next_retry_routing_key вернёт None),
  поэтому строка с attempts=4 гарантированно брошена: её задача в DLQ.
  Проверено на стенде: все 21 зависших имели attempts=4.

* campaigns: в строке нет счётчика попыток (attempt живёт в AMQP-заголовке),
  поэтому здесь остаётся временной порог — двойная длина всей лестницы
  ретраев. Это путь только для ИСТОРИЧЕСКИХ строк: новые кампании воркер
  финализирует сам в _finalize() перед nack.

Часть 2 — проверка фикса: публикуем задачу с исчерпанными попытками для
СУЩЕСТВУЮЩЕЙ строки. Воркер обязан финализировать её статус, а не оставить
в 'sending'. Утверждение «статус терминальный» верно и после батча 7,
когда доставка начнёт проходить успешно.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import aio_pika
from sqlalchemy import func, insert, select, update

from common.contracts import DeliverTask
from common.messaging import MAX_ATTEMPTS, RETRY_DELAYS_SECONDS, build_message
from common.topology import TASKS_EXCHANGE, amqp_url_from_env
from db.models import Campaign, Notification
from db.postgres import check_postgres, close_db, init_db, session_scope
from worker.config import settings

# Двойная длина лестницы (5+30+300=335с → 670с): заведомо больше, чем любой
# полный цикл повторов. Порог выводится из конфигурации, а не хардкодится.
CAMPAIGN_STALE_AFTER = timedelta(seconds=sum(RETRY_DELAYS_SECONDS) * 2)
TERMINAL = ('sent', 'skipped_no_contact', 'cancelled', 'failed')
REPAIR_REASON = 'Попытки исчерпаны, задача в DLQ (починка до фикса)'


async def report(cutoff: datetime) -> None:
    async with session_scope() as session:
        for title, model in (('notifications', Notification), ('campaigns', Campaign)):
            rows = (
                await session.execute(select(model.status, func.count()).group_by(model.status))
            ).all()
            print(f'{title}: ' + ', '.join(f'{s}={c}' for s, c in rows))

        exhausted = (
            await session.execute(
                select(func.count()).where(
                    Notification.status == 'sending',
                    Notification.attempts >= MAX_ATTEMPTS,
                )
            )
        ).scalar_one()
        print(f'  notifications с исчерпанными попытками (attempts>={MAX_ATTEMPTS}): {exhausted}')

        stale_campaigns = (
            await session.execute(
                select(func.count()).where(
                    Campaign.status.in_(('pending', 'running')),
                    Campaign.updated_at < cutoff,
                )
            )
        ).scalar_one()
        print(f'  campaigns без движения дольше {CAMPAIGN_STALE_AFTER}: {stale_campaigns}')


async def repair(cutoff: datetime) -> None:
    async with session_scope() as session:
        fixed_notifications = (
            await session.execute(
                update(Notification)
                .where(
                    Notification.status == 'sending',
                    Notification.attempts >= MAX_ATTEMPTS,
                )
                .values(status='failed', last_error=REPAIR_REASON, updated_at=func.now())
                .returning(Notification.id)
            )
        ).all()
        fixed_campaigns = (
            await session.execute(
                update(Campaign)
                .where(
                    Campaign.status.in_(('pending', 'running')),
                    Campaign.updated_at < cutoff,
                )
                .values(status='failed', last_error=REPAIR_REASON,
                        finished_at=func.now(), updated_at=func.now())
                .returning(Campaign.id)
            )
        ).all()
    print(f'починено: notifications={len(fixed_notifications)}, '
          f'campaigns={len(fixed_campaigns)}')


async def probe() -> bool:
    notification_id = uuid4()
    async with session_scope() as session:
        await session.execute(
            insert(Notification).values(
                id=notification_id, user_id=uuid4(), channel='email', category='custom',
                template_code='welcome', status='pending',
                idempotency_key=f'finalize-probe:{notification_id}',
            )
        )

    connection = await aio_pika.connect_robust(amqp_url_from_env(), timeout=10)
    async with connection:
        channel = await connection.channel()
        tasks = await channel.declare_exchange(
            TASKS_EXCHANGE, aio_pika.ExchangeType.TOPIC, passive=True
        )
        task = DeliverTask(
            notification_id=notification_id, user_id=uuid4(), channel='email',
            template_code='welcome', idempotency_key=f'finalize-probe:{notification_id}',
        )
        await tasks.publish(
            build_message(task, attempt=MAX_ATTEMPTS),
            routing_key='deliver.email', mandatory=True,
        )
        await channel.close()

    status, last_error = 'pending', None
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        async with session_scope() as session:
            status, last_error = (
                await session.execute(
                    select(Notification.status, Notification.last_error)
                    .where(Notification.id == notification_id)
                )
            ).one()
        if status in TERMINAL:
            break
        await asyncio.sleep(0.5)

    ok = status in TERMINAL
    print(f'{"OK  " if ok else "FAIL"} финализация при DLQ: '
          f'статус={status}, last_error={str(last_error)[:60]}')
    return ok


async def main(apply: bool) -> int:
    init_db(settings)
    await check_postgres()
    cutoff = datetime.now(timezone.utc) - CAMPAIGN_STALE_AFTER
    try:
        await report(cutoff)
        if apply:
            await repair(cutoff)
            await report(cutoff)
        ok = await probe()
    finally:
        await close_db()
    return 0 if ok else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Починка зависших сущностей и проверка фикса')
    parser.add_argument('--apply', action='store_true', help='выполнить починку (иначе только отчёт)')
    sys.exit(asyncio.run(main(parser.parse_args().apply)))
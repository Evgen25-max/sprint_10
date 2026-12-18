"""Живая проверка гарантий топологии RabbitMQ.

ЗАЧЕМ: rabbitmqctl list_* показывает только КОНФИГУРАЦИЮ. Гарантии
«сообщение не теряется» проверяются поведением, поэтому скрипт публикует
probe-сообщения и смотрит, куда они landed:

  1. Опечатка в routing key   -> alternate-exchange -> notifications.unroutable
     (без AE брокер молча выбросил бы сообщение: publish подтверждён, задачи нет)
  2. Отложенный повтор        -> retry.5s (TTL) -> DLX обратно в tasks
     с СОХРАНЁННЫМ routing key -> рабочая очередь адресата
  3. Безнадёжная задача       -> nack(requeue=False) -> notifications.dead.<target>

Запуск (образ уже содержит aio-pika и общий пакет common):
  docker compose -f docker-compose.yml -f docker-compose.notifications.yml \
      run --rm -T notifications-rabbit-init python tools/verify_topology.py

Скрипт ничего не отправляет пользователям: probe-сообщения не имеют валидного
контракта задачи и до воркера не доходят (воркер ещё не написан, а когда будет —
отправит их в DLQ как poison message).
"""

from __future__ import annotations

import argparse
import asyncio
import sys

import aio_pika
from aio_pika import DeliveryMode, ExchangeType, Message

from common.topology import (
    RETRY_EXCHANGE,
    TASKS_EXCHANGE,
    UNROUTABLE_QUEUE,
    amqp_url_from_env,
    dead_queue_name,
    declare_topology,
    queue_name,
)

# Адресат для пробы: любой из CHANNELS, email — самый показательный.
PROBE_TARGET = 'deliver.email'
RETRY_DELAY_SECONDS = 5


async def verify(purge: bool) -> int:
    problems: list[str] = []

    def report(ok: bool, title: str, detail: str) -> None:
        print(f'{"OK  " if ok else "FAIL"} {title}: {detail}')
        if not ok:
            problems.append(title)

    connection = await aio_pika.connect_robust(amqp_url_from_env(), timeout=10)
    async with connection:
        # publisher_confirms=True по умолчанию: publish вернётся только после
        # подтверждения брокером — иначе тест мерил бы не доставку, а буфер.
        channel = await connection.channel()
        await declare_topology(channel)

        # passive=True: получаем ссылку на УЖЕ объявленный объект, не переопределяя
        # его аргументы (иначе риск PRECONDITION_FAILED при расхождении с topology).
        tasks = await channel.declare_exchange(TASKS_EXCHANGE, ExchangeType.TOPIC, passive=True)
        retry = await channel.declare_exchange(RETRY_EXCHANGE, ExchangeType.TOPIC, passive=True)

        async def depth(queue: str) -> int:
            declared = await channel.declare_queue(queue, passive=True)
            return declared.declaration_result.message_count

        # --- 1. Неизвестный routing key не должен теряться -------------------
        before = await depth(UNROUTABLE_QUEUE)
        await tasks.publish(
            Message(b'probe-unroutable', delivery_mode=DeliveryMode.PERSISTENT),
            routing_key='no.such.routing.key',
        )
        await asyncio.sleep(0.5)
        after = await depth(UNROUTABLE_QUEUE)
        report(
            after == before + 1,
            'alternate-exchange',
            f'{UNROUTABLE_QUEUE}: {before} -> {after} (ожидали +1)',
        )

        # --- 2. Лестница ретраев возвращает задачу ТОМУ ЖЕ адресату ----------
        work_queue = queue_name(PROBE_TARGET)
        work_before = await depth(work_queue)
        await retry.publish(
            Message(b'probe-retry', delivery_mode=DeliveryMode.PERSISTENT),
            routing_key=f'{RETRY_DELAY_SECONDS}s.{PROBE_TARGET}',
        )
        # Ждём TTL + запас. Классическая очередь с TTL на всю очередь не имеет
        # head-of-line blocking, но истечение проверяется брокером не мгновенно.
        work_after = work_before
        for _ in range(24):
            await asyncio.sleep(0.5)
            work_after = await depth(work_queue)
            if work_after > work_before:
                break
        report(
            work_after > work_before,
            'retry ladder',
            f'{work_queue}: {work_before} -> {work_after} '
            f'(TTL {RETRY_DELAY_SECONDS}s, routing key сохранён)',
        )

        # --- 3. nack без requeue уводит задачу в DLQ, а не в循环 -------------
        dead_queue = dead_queue_name(PROBE_TARGET)
        dead_before = await depth(dead_queue)
        queue = await channel.declare_queue(work_queue, passive=True)
        message = await queue.get(no_ack=False, fail=False)
        if message is None:
            report(False, 'dead letter exchange', 'не удалось прочитать probe из рабочей очереди')
        else:
            await message.nack(requeue=False)
            dead_after = dead_before
            for _ in range(10):
                await asyncio.sleep(0.5)
                dead_after = await depth(dead_queue)
                if dead_after > dead_before:
                    break
            report(
                dead_after > dead_before,
                'dead letter exchange',
                f'{dead_queue}: {dead_before} -> {dead_after} (ожидали +1)',
            )

        if purge:
            # Чистим только probe-очереди, рабочие не трогаем.
            for name in (UNROUTABLE_QUEUE, dead_queue):
                await (await channel.declare_queue(name, passive=True)).purge()
            print('probe-сообщения удалены (--purge)')
        else:
            print(
                'probe-сообщения оставлены для осмотра в UI '
                f'(http://localhost:15672, vhost notifications): '
                f'{UNROUTABLE_QUEUE}, {dead_queue}'
            )

    if problems:
        print(f'\nПРОВАЛЕНО: {", ".join(problems)}', file=sys.stderr)
        return 1
    print('\nВсе гарантии доставки подтверждены: AE + retry + DLX работают.')
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Проверка топологии RabbitMQ')
    parser.add_argument('--purge', action='store_true', help='удалить probe-сообщения после проверки')
    sys.exit(asyncio.run(verify(parser.parse_args().purge)))
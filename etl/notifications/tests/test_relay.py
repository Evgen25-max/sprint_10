"""Функциональные тесты релея: outbox -> RabbitMQ с publisher confirms.

Наблюдение — через СОБСТВЕННУЮ очередь теста, привязанную к боевому
обменнику, и отбор СВОЕГО сообщения: обменник рассылает задачи всех
активностей стенда, первое попавшееся сообщение может быть чужим.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import insert

from common import intake
from common.contracts import DeliverTask
from common.messaging import parse_attempt
from db.models import Outbox
from db.postgres import session_scope
from tests.conftest import take_matching, wait_for

pytestmark = pytest.mark.usefixtures('database')


async def test_task_published_with_confirms(notif_conn, schema, probe_queue):
    queue = await probe_queue('deliver.email')

    async with session_scope() as session:
        notification_id, _ = await intake.create_notification(
            session,
            user_id=uuid4(),
            channel='email',
            category='custom',
            idempotency_key=f'test:{uuid4()}',
            subject_override='Тема',
            body_override='Тело',
        )

    message, task, skipped = await take_matching(
        queue,
        lambda t: isinstance(t, DeliverTask) and t.notification_id == notification_id,
        timeout=30,
    )
    assert message is not None, f'релей не опубликовал нашу задачу; пропущено чужих: {len(skipped)}'
    assert parse_attempt(message) == 1
    assert int(message.delivery_mode) == 2, 'сообщение должно быть persistent'
    await message.ack()

    published = await wait_for(
        lambda: notif_conn.fetchval(
            f"SELECT published_at FROM {schema}.outbox WHERE payload->>'notification_id' = $1",
            str(notification_id),
        )
    )
    assert published is not None, 'published_at ставится только после подтверждения брокера'


async def test_broken_row_is_parked_and_stops_blocking(notif_conn, schema):
    """Битая строка не должна вечно занимать голову выборки."""
    async with session_scope() as session:
        row_id = (
            await session.execute(
                insert(Outbox)
                .values(
                    task_type='deliver',
                    routing_key='deliver.email',
                    payload={'broken': True},
                    headers={},
                )
                .returning(Outbox.id)
            )
        ).scalar_one()

    parked = await wait_for(
        lambda: notif_conn.fetchval(
            f'SELECT attempts >= 5 FROM {schema}.outbox WHERE id = $1',
            row_id,
        ),
        timeout=40,
    )
    assert parked, 'битая строка не припаркована — она заблокирует очередь'

    row = await notif_conn.fetchrow(
        f'SELECT published_at, last_error FROM {schema}.outbox WHERE id = $1',
        row_id,
    )
    assert row['published_at'] is None
    assert row['last_error'], 'причина парковки должна быть записана'

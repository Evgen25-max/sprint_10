"""Функциональные тесты общего приёма событий (common.intake)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from common import intake
from common.contracts import parse_domain_event
from db.postgres import session_scope
from tests.conftest import unique_event_id

pytestmark = pytest.mark.usefixtures('database')


def _registered(user_id) -> bytes:
    return json.dumps(
        {
            'schema_version': 1,
            'event_id': str(uuid4()),
            'event_type': 'user.registered',
            'user_id': str(user_id),
            'occurred_at': datetime.now(timezone.utc).isoformat(),
        }
    ).encode()


def _film(film_id, event_id: int) -> bytes:
    return json.dumps(
        {
            'schema_version': 1,
            'event_id': event_id,
            'event_type': 'upsert',
            'film_id': str(film_id),
            'occurred_at': datetime.now(timezone.utc).isoformat(),
        }
    ).encode()


async def test_notification_dedup_by_idempotency_key(notif_conn, schema):
    key = f'test:{uuid4()}'
    async with session_scope() as session:
        first_id, first_dup = await intake.create_notification(
            session,
            user_id=uuid4(),
            channel='email',
            category='welcome',
            template_code='welcome',
            idempotency_key=key,
        )
    async with session_scope() as session:
        second_id, second_dup = await intake.create_notification(
            session,
            user_id=uuid4(),
            channel='email',
            category='welcome',
            template_code='welcome',
            idempotency_key=key,
        )
    assert first_dup is False and second_dup is True
    assert first_id == second_id

    rows = await notif_conn.fetchval(
        f'SELECT count(*) FROM {schema}.notifications WHERE idempotency_key = $1',
        key,
    )
    assert rows == 1


async def test_notification_and_outbox_written_together(notif_conn, schema):
    """Атомарность: не бывает уведомления без задачи и задачи без уведомления."""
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
    task = await notif_conn.fetchrow(
        f"SELECT routing_key FROM {schema}.outbox WHERE payload->>'notification_id' = $1",
        str(notification_id),
    )
    assert task is not None and task['routing_key'] == 'deliver.email'


async def test_registration_replay_is_duplicate(notif_conn, schema):
    event = parse_domain_event('auth.users', _registered(uuid4()))
    async with session_scope() as session:
        first = await intake.accept_domain_event(session, event)
    async with session_scope() as session:
        second = await intake.accept_domain_event(session, event)
    assert first.status == 'accepted'
    assert second.status == 'duplicate'

    stored = await notif_conn.fetchval(
        f'SELECT status FROM {schema}.inbox_events WHERE source = $1 AND event_key = $2',
        event.source,
        event.event_key,
    )
    assert stored == 'processed', 'в журнале событий статус именно processed'


async def test_film_announce_once_per_film(notif_conn, schema):
    """Первый upsert анонсируется, последующие правки — нет.

    Разные event_id обязательны: иначе второй вызов опознается как повтор
    ТОГО ЖЕ события ('duplicate'), и мы не проверим именно маркер анонса.
    """
    film_id = uuid4()
    first_id = unique_event_id()
    first = parse_domain_event('catalog.films', _film(film_id, first_id))
    second = parse_domain_event('catalog.films', _film(film_id, first_id + 1))

    async with session_scope() as session:
        created = await intake.accept_domain_event(session, first)
    async with session_scope() as session:
        repeated = await intake.accept_domain_event(session, second)

    assert created.status == 'accepted'
    assert repeated.status == 'ignored', 'новый event_id не даёт второй анонс'

    campaigns = await notif_conn.fetchval(
        f"SELECT count(*) FROM {schema}.campaigns WHERE context->>'film_id' = $1",
        str(film_id),
    )
    assert campaigns == 1

    marker = await notif_conn.fetchval(
        f'SELECT count(*) FROM {schema}.inbox_events WHERE source = $1 AND event_key = $2',
        intake.ANNOUNCE_SOURCE,
        str(film_id),
    )
    assert marker == 1, 'маркер анонса — причина, по которой повтор игнорируется'

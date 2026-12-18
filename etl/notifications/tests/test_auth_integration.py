"""Сквозной тест регистрация в auth-service -> письмо в истории.

Единственный тест, который проходит весь путь целиком через живые сервисы:
auth signup -> user_outbox -> auth-relay -> Kafka -> bridge -> notifications
-> outbox -> relay -> Rabbit -> worker -> отправка.
"""

from __future__ import annotations

import time
from uuid import UUID

import pytest

from tests.conftest import wait_for

pytestmark = pytest.mark.usefixtures('database')

TERMINAL = ('sent', 'failed', 'skipped_no_contact', 'cancelled')


async def test_signup_delivers_welcome_letter(auth_client, auth_conn, notif_conn, schema):
    login = f'test_e2e_{int(time.time() * 1000)}'
    response = await auth_client.post(
        '/api/v1/auth/signup',
        json={
            'login': login,
            'password': 'TestPass123!',
            'first_name': 'Иван',
            'last_name': 'Петров',
            'email': f'{login}@example.com',
        },
    )
    assert response.status_code == 201, response.text
    user_id = UUID(response.json()['id'])

    event = await wait_for(
        lambda: auth_conn.fetchrow(
            'SELECT id, published_at FROM auth.user_outbox '
            "WHERE user_id = $1 AND event_type = 'user.registered'",
            user_id,
        ),
        timeout=15,
    )
    assert event is not None, 'signup не записал событие в outbox'

    published = await wait_for(
        lambda: auth_conn.fetchval(
            'SELECT published_at FROM auth.user_outbox WHERE id = $1',
            event['id'],
        ),
        timeout=30,
    )
    assert published is not None, 'auth-relay не опубликовал событие в Kafka'

    notification = await wait_for(
        lambda: notif_conn.fetchrow(
            f'SELECT id, status FROM {schema}.notifications '
            "WHERE user_id = $1 AND category = 'welcome'",
            user_id,
        ),
        timeout=30,
    )
    assert notification is not None, 'bridge не создал приветственное уведомление'

    final = await wait_for(
        lambda: notif_conn.fetchval(
            f'SELECT status FROM {schema}.notifications '
            'WHERE id = $1 AND status = ANY($2::text[])',
            notification['id'],
            list(TERMINAL),
        ),
        timeout=40,
    )
    assert final == 'sent', f'ожидали sent, получили {final}'

    delivery = await notif_conn.fetchrow(
        f'SELECT status, provider FROM {schema}.deliveries WHERE notification_id = $1',
        notification['id'],
    )
    assert delivery is not None and delivery['status'] == 'sent'


async def test_duplicate_login_rejected(auth_client):
    login = f'test_dup_{int(time.time() * 1000)}'
    payload = {
        'login': login,
        'password': 'TestPass123!',
        'first_name': 'Иван',
        'last_name': 'Петров',
    }
    first = await auth_client.post('/api/v1/auth/signup', json=payload)
    assert first.status_code == 201
    second = await auth_client.post('/api/v1/auth/signup', json=payload)
    assert second.status_code == 409

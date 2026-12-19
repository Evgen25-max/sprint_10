"""Функциональные тесты HTTP-контракта против живого API.

Проверяем то, что видит клиент: коды ответов, дедуп, владение ресурсом,
версионирование шаблонов и наличие задачи в outbox.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from tests.conftest import API, PREFIX

pytestmark = pytest.mark.usefixtures('database')


async def test_health_reports_dependencies(client):
    response = await client.get(f'{API}/health')
    assert response.status_code == 200
    deps = response.json()['dependencies']
    assert deps['postgres'] == 'ok' and deps['rabbitmq'] == 'ok'


async def test_anonymous_rejected(client):
    response = await client.post(f'{PREFIX}/events', json={'user_id': str(uuid4()), 'text': 'x'})
    assert response.status_code == 401


async def test_wrong_internal_key_forbidden(client):
    response = await client.post(
        f'{PREFIX}/events',
        json={'user_id': str(uuid4()), 'template_code': 'welcome'},
        headers={'X-Internal-Key': 'wrong'},
    )
    assert response.status_code == 403


async def test_free_form_accepted_and_deduplicated(client, internal_headers, notif_conn, schema):
    event_id = str(uuid4())
    payload = {
        'user_id': str(uuid4()),
        'channel': 'email',
        'template_code': 'welcome',
        'event_id': event_id,
    }
    first = await client.post(f'{PREFIX}/events', json=payload, headers=internal_headers)
    assert first.status_code == 202, first.text
    notification_id = first.json()['notification_id']
    second = await client.post(f'{PREFIX}/events', json=payload, headers=internal_headers)
    assert second.status_code == 202
    assert second.json()['deduplicated'] is True
    assert second.json()['notification_id'] == notification_id
    task = await notif_conn.fetchrow(
        f'SELECT task_type, routing_key FROM {schema}.outbox '
        "WHERE payload->>'notification_id' = $1",
        notification_id,
    )
    assert task is not None and task['routing_key'] == 'deliver.email'


async def test_free_form_locale_persisted(client, internal_headers, mint_token, notif_conn, schema):
    """Ревью №3: локаль одиночного письма доживает до записи уведомления."""
    admin_token, _ = await mint_token(superuser=True)
    created = await client.post(
        f'{PREFIX}/templates',
        headers={'Authorization': f'Bearer {admin_token}'},
        json={
            'code': 'welcome',
            'locale': 'en',
            'subject': 'Welcome, {{ first_name }}!',
            'body': 'Hello, {{ first_name }} {{ last_name }}!',
        },
    )
    assert created.status_code == 201, created.text
    response = await client.post(
        f'{PREFIX}/events',
        headers=internal_headers,
        json={
            'user_id': str(uuid4()),
            'channel': 'email',
            'template_code': 'welcome',
            'locale': 'en',
            'event_id': str(uuid4()),
        },
    )
    assert response.status_code == 202, response.text
    locale = await notif_conn.fetchval(
        f'SELECT locale FROM {schema}.notifications WHERE id = $1',
        UUID(response.json()['notification_id']),
    )
    assert locale == 'en'


async def test_history_and_read_marking(client, internal_headers, mint_token):
    token, user_id = await mint_token()
    stranger_token, _ = await mint_token()
    bearer = {'Authorization': f'Bearer {token}'}
    created = await client.post(
        f'{PREFIX}/events',
        headers=internal_headers,
        json={
            'user_id': user_id,
            'channel': 'email',
            'template_code': 'welcome',
            'event_id': str(uuid4()),
        },
    )
    notification_id = created.json()['notification_id']
    history = await client.get(f'{PREFIX}/me', headers=bearer)
    assert history.status_code == 200
    assert any(item['id'] == notification_id for item in history.json()['items'])
    read = await client.post(f'{PREFIX}/me/{notification_id}/read', headers=bearer)
    assert read.status_code == 200 and read.json()['read_at'] is not None
    again = await client.post(f'{PREFIX}/me/{notification_id}/read', headers=bearer)
    assert again.json()['read_at'] == read.json()['read_at'], 'отметка идемпотентна'
    stranger = await client.post(
        f'{PREFIX}/me/{notification_id}/read',
        headers={'Authorization': f'Bearer {stranger_token}'},
    )
    assert stranger.status_code == 404, 'чужое уведомление не должно раскрываться'


async def test_unverifiable_session_denied(client, internal_headers, mint_token):
    """Сессии нет ни в Redis, ни в auth-service -> доступ не выдаём (fail-closed)."""
    token, user_id = await mint_token()
    created = await client.post(
        f'{PREFIX}/events',
        headers=internal_headers,
        json={
            'user_id': user_id,
            'channel': 'email',
            'template_code': 'welcome',
            'event_id': str(uuid4()),
        },
    )
    notification_id = created.json()['notification_id']
    import os
    import time

    import jwt as pyjwt

    now = int(time.time())
    forged = pyjwt.encode(
        {
            'sub': str(uuid4()),
            'jti': str(uuid4()),
            'type': 'access',
            'is_superuser': False,
            'ver': 1,
            'iat': now,
            'exp': now + 3600,
        },
        os.environ['JWT_SECRET_KEY'],
        algorithm='HS256',
    )
    response = await client.post(
        f'{PREFIX}/me/{notification_id}/read',
        headers={'Authorization': f'Bearer {forged}'},
    )
    assert response.status_code in (401, 503)


async def test_template_versioning(client, mint_token, notif_conn, schema):
    admin_token, _ = await mint_token(superuser=True)
    bearer = {'Authorization': f'Bearer {admin_token}'}
    broken = await client.post(
        f'{PREFIX}/templates',
        headers=bearer,
        json={'code': 'broken_tpl', 'subject': 'x', 'body': '{% if %}'},
    )
    assert broken.status_code == 422, 'битый Jinja не должен попадать в БД'
    before = await notif_conn.fetchval(
        f'SELECT coalesce(max(version), 0) FROM {schema}.templates '
        "WHERE code='welcome' AND channel='email' AND locale='ru'"
    )
    created = await client.post(
        f'{PREFIX}/templates',
        headers=bearer,
        json={
            'code': 'welcome',
            'subject': 'Привет, {{ first_name }}!',
            'body': 'Здравствуйте, {{ first_name }} {{ last_name }}!',
        },
    )
    assert created.status_code == 201
    assert created.json()['version'] == before + 1
    active = await notif_conn.fetchval(
        f'SELECT count(*) FROM {schema}.templates '
        "WHERE code='welcome' AND channel='email' AND locale='ru' AND is_active"
    )
    assert active == 1, 'активная версия ровно одна'


async def test_campaign_creates_fanout_task(client, mint_token, notif_conn, schema):
    admin_token, _ = await mint_token(superuser=True)
    bearer = {'Authorization': f'Bearer {admin_token}'}
    created = await client.post(
        f'{PREFIX}/campaigns',
        headers=bearer,
        json={'name': 'Тестовая рассылка', 'template_code': 'welcome', 'batch_size': 100},
    )
    assert created.status_code == 201, created.text
    campaign_id = created.json()['id']
    fanout = await notif_conn.fetchval(
        f'SELECT count(*) FROM {schema}.outbox '
        "WHERE task_type='fanout' AND payload->>'campaign_id' = $1",
        campaign_id,
    )
    assert fanout == 1
    progress = await client.get(f'{PREFIX}/campaigns/{campaign_id}', headers=bearer)
    assert progress.status_code == 200


async def test_internal_events_idempotent(client, internal_headers):
    film_id = str(uuid4())
    film_event = {
        'source': 'catalog.films',
        'event_key': str(uuid4()),
        'event_type': 'upsert',
        'payload': {'film_id': film_id},
    }
    announce = await client.post(
        f'{PREFIX}/internal/events', json=film_event, headers=internal_headers
    )
    assert announce.status_code == 202 and announce.json()['campaign_id'] is not None
    film_event['event_key'] = str(uuid4())
    repeat = await client.post(
        f'{PREFIX}/internal/events', json=film_event, headers=internal_headers
    )
    assert repeat.json()['result'] == 'ignored', 'правка фильма не анонсируется снова'
    registered = {
        'source': 'auth.users',
        'event_key': str(uuid4()),
        'event_type': 'user.registered',
        'payload': {'user_id': str(uuid4())},
    }
    welcome = await client.post(
        f'{PREFIX}/internal/events', json=registered, headers=internal_headers
    )
    assert welcome.status_code == 202 and welcome.json()['notification_id'] is not None
    again = await client.post(
        f'{PREFIX}/internal/events', json=registered, headers=internal_headers
    )
    assert again.json()['result'] == 'duplicate'

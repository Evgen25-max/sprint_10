"""Фикстуры."""

from __future__ import annotations

import asyncio
import json
import os
import time
from uuid import uuid4

import aio_pika
import asyncpg
import httpx
import jwt
import pytest
import pytest_asyncio
import redis.asyncio as aioredis

from common.contracts import parse_task
from common.topology import TASKS_EXCHANGE, amqp_url_from_env
from db.postgres import check_postgres, close_db, init_db
from worker.config import settings as worker_settings

API = os.getenv('NOTIFICATIONS_API_URL', 'http://notifications-api:8005')
PREFIX = f'{API}/api/v1/notifications'
AUTH = os.getenv('AUTH_SERVICE_URL', 'http://auth-service:8001')
NOTIFICATIONS_SCHEMA = os.environ['NOTIFICATIONS_SCHEMA']
AUTH_SCHEMA = os.environ.get('POSTGRES_AUTH_SCHEMA', 'auth')


def env(*names: str, default: str | None = None) -> str:
    """Первое непустое значение из списка имён. Иначе — понятная ошибка."""
    for name in names:
        value = os.environ.get(name)
        if value:
            return value
    if default is not None:
        return default
    raise KeyError(f'Не задана ни одна переменная: {", ".join(names)}')


def unique_event_id() -> int:
    """Уникальный целочисленный event_id, как его даёт последовательность каталога.

    Мелкие константы (1, 2) не годятся: inbox_events уникален по
    (source, event_key), и строки от прежних прогонов превратят первое
    событие в 'duplicate'. 63 бита помещаются в BIGINT.
    """
    return uuid4().int >> 65


@pytest.fixture(scope='session')
def settings():
    return worker_settings


@pytest.fixture(scope='session')
def schema() -> str:
    return NOTIFICATIONS_SCHEMA


@pytest.fixture(scope='session')
def internal_headers() -> dict[str, str]:
    return {'X-Internal-Key': os.environ['INTERNAL_API_KEY']}


@pytest_asyncio.fixture
async def database(settings):
    """Свой engine на тест: создаём и закрываем в одном event loop."""
    init_db(settings)
    await check_postgres()
    yield
    await close_db()


@pytest_asyncio.fixture
async def notif_conn():
    conn = await asyncpg.connect(
        host=env('NOTIFICATIONS_HOST'),
        port=int(env('NOTIFICATIONS_PORT')),
        user=env('NOTIFICATIONS_APP_USER'),
        password=env('NOTIFICATIONS_APP_PASSWORD'),
        database=env('NOTIFICATIONS_DB'),
    )
    try:
        yield conn
    finally:
        await conn.close()


@pytest_asyncio.fixture
async def auth_conn():
    conn = await asyncpg.connect(
        host=env('POSTGRES_HOST', 'NOTIFICATIONS_HOST'),
        port=int(env('POSTGRES_PORT', 'NOTIFICATIONS_PORT')),
        user=env('POSTGRES_AUTH_ADMIN_USER', 'POSTGRES_AUTH_USER'),
        password=env('POSTGRES_AUTH_ADMIN_PASSWORD', 'POSTGRES_AUTH_PASSWORD'),
        database=env('POSTGRES_AUTH_DB', default='auth_service_db'),
    )
    try:
        yield conn
    finally:
        await conn.close()


@pytest_asyncio.fixture
async def client():
    async with httpx.AsyncClient(timeout=20.0) as http:
        yield http


@pytest_asyncio.fixture
async def auth_client():
    async with httpx.AsyncClient(base_url=AUTH, timeout=20.0) as http:
        yield http


@pytest_asyncio.fixture
async def redis_client():
    redis = aioredis.Redis(
        host=env('REDIS_AUTH_HOST'),
        port=int(env('REDIS_AUTH_PORT')),
        password=env('REDIS_AUTH_PASSW'),
        db=int(os.environ.get('REDIS_AUTH_DB', '1')),
        decode_responses=True,
    )
    try:
        yield redis
    finally:
        await redis.aclose()


@pytest_asyncio.fixture
async def mint_token(redis_client):
    """Токен + запись версии сессии — как это делает auth-service при логине.

    Без записи auth:user_ver API не может подтвердить сессию и отвечает 401
    (fail-closed). Тест обязан завести сессию тем же способом, что и прод.
    """
    created: list[str] = []

    async def factory(*, superuser: bool = False) -> tuple[str, str]:
        sub = str(uuid4())
        await redis_client.set(f'auth:user_ver:{sub}', '1')
        created.append(sub)
        now = int(time.time())
        token = jwt.encode(
            {
                'sub': sub,
                'jti': str(uuid4()),
                'type': 'access',
                'is_superuser': superuser,
                'ver': 1,
                'iat': now,
                'exp': now + 3600,
            },
            os.environ['JWT_SECRET_KEY'],
            algorithm='HS256',
        )
        return token, sub

    yield factory
    for sub in created:
        await redis_client.delete(f'auth:user_ver:{sub}')


@pytest_asyncio.fixture
async def rabbit():
    connection = await aio_pika.connect_robust(amqp_url_from_env(), timeout=10)
    try:
        yield connection
    finally:
        await connection.close()


@pytest_asyncio.fixture
async def probe_queue(rabbit):
    """Своя очередь, привязанная к боевому обменнику тем же routing key.

    Воркер вычитывает рабочую очередь мгновенно, поэтому замер её глубины
    даёт ложные провалы. Тест получает собственную копию каждого сообщения.
    """
    channel = await rabbit.channel()
    exchange = await channel.declare_exchange(
        TASKS_EXCHANGE, aio_pika.ExchangeType.TOPIC, passive=True
    )

    async def factory(routing_key: str):
        queue = await channel.declare_queue(exclusive=True, auto_delete=True)
        await queue.bind(exchange, routing_key=routing_key)
        return queue

    yield factory
    await channel.close()


@pytest.fixture
def stub_transport_factory():
    """Транспорт, повторяющий контракт auth-service и каталога (батч 7)."""
    audience = [uuid4() for _ in range(3)]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == '/api/v1/internal/users/contacts':
            asked = json.loads(request.content)['user_ids']
            return httpx.Response(
                200,
                json={
                    'users': [
                        {
                            'id': str(u),
                            'email': f'user{i}@example.com',
                            'first_name': 'Иван',
                            'last_name': 'Петров',
                        }
                        for i, u in enumerate(audience)
                        if str(u) in asked
                    ]
                },
            )
        if request.url.path == '/api/v1/internal/users':
            after = request.url.params.get('after')
            limit = int(request.url.params.get('limit', '500'))
            rest = sorted((u for u in audience if after is None or str(u) > after), key=str)
            page = rest[:limit]
            return httpx.Response(
                200,
                json={
                    'ids': [str(u) for u in page],
                    'next_after': str(page[-1])
                    if len(page) == limit and len(rest) > limit
                    else None,
                },
            )
        if request.url.path.startswith('/api/v1/movies/'):
            return httpx.Response(200, json={'title': 'Тестовый фильм', 'rating': 8.1})
        return httpx.Response(404, json={'detail': 'Not Found'})

    return audience, httpx.MockTransport(handler)


async def wait_for(predicate, timeout: float = 30.0, interval: float = 0.3):
    """Ждём условие. Возвращаем последнее значение, чтобы assert показал факт."""
    deadline = time.monotonic() + timeout
    value = None
    while time.monotonic() < deadline:
        value = await predicate()
        if value:
            return value
        await asyncio.sleep(interval)
    return value


async def take_matching(queue, matches, timeout: float = 30.0, interval: float = 0.2):
    """Ждём СВОЁ сообщение, чужие подтверждаем и пропускаем.

    Очередь привязана к боевому обменнику и получает задачи всех активностей
    стенда (регистрации из соседних тестов, доезжающий backlog). Брать первое
    попавшееся нельзя — это чужая задача.

    Возвращает (message, task, skipped): skipped нужен, чтобы провал показал,
    что именно приезжало вместо ожидаемого.
    """
    deadline = time.monotonic() + timeout
    skipped: list[str] = []
    while time.monotonic() < deadline:
        message = await queue.get(fail=False)
        if message is None:
            await asyncio.sleep(interval)
            continue
        try:
            task = parse_task(message.body)
        except Exception:  # noqa: BLE001 — чужой битый мусор не должен ронять тест
            await message.ack()
            continue
        if matches(task):
            return message, task, skipped
        skipped.append(getattr(task, 'idempotency_key', type(task).__name__))
        await message.ack()
    return None, None, skipped

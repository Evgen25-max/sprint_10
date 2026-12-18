"""Сквозная проверка API без воркера: заявки должны лечь в БД и outbox.

Запуск внутри контейнера API (там есть httpx/jwt/asyncpg и переменные окружения):
  docker compose -f docker-compose.yml -f docker-compose.notifications.yml \
      exec notifications-api python tools/smoke_api.py

Скрипт идемпотентен: повторный прогон на «грязной» БД даёт тот же результат.
Для этого:
- каждый субъект получает запись auth:user_ver в Redis (как при реальном логине);
- версия шаблона проверяется как «текущая + 1», а не как абсолютное число;
- все сущности создаются с новыми UUID, старые строки не мешают.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
import uuid

import asyncpg
import httpx
import jwt
import redis.asyncio as aioredis

BASE = os.getenv('SMOKE_BASE_URL', 'http://localhost:8005')
API = f'{BASE}/api/v1/notifications'
SCHEMA = os.environ['NOTIFICATIONS_SCHEMA']
PROBLEMS: list[str] = []


def check(title: str, ok: bool, detail: str = '') -> None:
    print(f'{"OK  " if ok else "FAIL"} {title}{": " + detail if detail else ""}')
    if not ok:
        PROBLEMS.append(title)


def _token(sub: str, *, superuser: bool = False) -> str:
    now = int(time.time())
    return jwt.encode(
        {
            'sub': sub, 'jti': str(uuid.uuid4()), 'type': 'access',
            'is_superuser': superuser, 'ver': 1, 'iat': now, 'exp': now + 3600,
        },
        os.environ['JWT_SECRET_KEY'], algorithm='HS256',
    )


def bearer(token: str) -> dict[str, str]:
    return {'Authorization': f'Bearer {token}'}


async def main() -> int:
    internal = {'X-Internal-Key': os.environ['INTERNAL_API_KEY']}

    redis = aioredis.Redis(
        host=os.environ['REDIS_AUTH_HOST'], port=int(os.environ['REDIS_AUTH_PORT']),
        password=os.environ['REDIS_AUTH_PASSW'], db=int(os.environ.get('REDIS_AUTH_DB', '1')),
        decode_responses=True,
    )
    conn = await asyncpg.connect(
        host=os.environ['NOTIFICATIONS_HOST'], port=int(os.environ['NOTIFICATIONS_PORT']),
        user=os.environ['NOTIFICATIONS_APP_USER'],
        password=os.environ['NOTIFICATIONS_APP_PASSWORD'],
        database=os.environ['NOTIFICATIONS_DB'],
    )

    async def mint(*, superuser: bool = False) -> tuple[str, str]:
        """Токен + запись версии сессии.

        Без записи в Redis API сверяется с auth-service, получает 404 и
        отвечает 401 — это корректный fail-closed, а не дефект. Тест обязан
        завести сессию так же, как это делает auth-service при логине.
        """
        sub = str(uuid.uuid4())
        await redis.set(f'auth:user_ver:{sub}', '1')
        return _token(sub, superuser=superuser), sub

    try:
        user_token, user_id = await mint()
        admin_token, _ = await mint(superuser=True)
        stranger_token, _ = await mint()

        async with httpx.AsyncClient(timeout=15.0) as client:
            health = await client.get(f'{BASE}/health')
            deps = health.json()['dependencies']
            check('health', health.status_code == 200
                  and deps['postgres'] == 'ok' and deps['rabbitmq'] == 'ok', str(deps))

            anonymous = await client.post(f'{API}/events', json={'user_id': user_id, 'text': 'x'})
            check('без токена и ключа -> 401', anonymous.status_code == 401)

            wrong_key = await client.post(
                f'{API}/events', json={'user_id': user_id, 'template_code': 'welcome'},
                headers={'X-Internal-Key': 'wrong'},
            )
            check('неверный internal key -> 403', wrong_key.status_code == 403)

            event_id = str(uuid.uuid4())
            payload = {
                'user_id': user_id, 'channel': 'email', 'template_code': 'welcome',
                'event_id': event_id, 'context': {'first_name': 'Иван'},
            }
            first = await client.post(f'{API}/events', json=payload, headers=internal)
            check('свободный формат -> 202', first.status_code == 202, first.text)
            notification_id = first.json()['notification_id']

            second = await client.post(f'{API}/events', json=payload, headers=internal)
            check('повтор с тем же event_id -> дедуп',
                  second.status_code == 202
                  and second.json()['deduplicated'] is True
                  and second.json()['notification_id'] == notification_id)

            task = await conn.fetchrow(
                f'SELECT task_type, routing_key FROM {SCHEMA}.outbox '
                "WHERE payload->>'notification_id' = $1", notification_id,
            )
            check('задача в outbox', task is not None and task['routing_key'] == 'deliver.email',
                  str(dict(task) if task else None))
            published = await conn.fetchval(
                f'SELECT count(*) FROM {SCHEMA}.outbox WHERE published_at IS NOT NULL'
            )
            check('API не публикует сам (published_at пуст)', published == 0,
                  f'published={published}')

            mine = await client.get(f'{API}/me', headers=bearer(user_token))
            body = mine.json()
            check('история ЛК', mine.status_code == 200 and body['total'] >= 1
                  and any(item['id'] == notification_id for item in body['items']), mine.text)

            read = await client.post(f'{API}/me/{notification_id}/read', headers=bearer(user_token))
            check('отметка о прочтении', read.status_code == 200 and read.json()['read_at'] is not None)
            read_again = await client.post(f'{API}/me/{notification_id}/read', headers=bearer(user_token))
            check('отметка идемпотентна',
                  read_again.status_code == 200
                  and read_again.json()['read_at'] == read.json()['read_at'])

            # Сессия подтверждена -> доходит до проверки владения: чужое = 404.
            stranger = await client.post(
                f'{API}/me/{notification_id}/read', headers=bearer(stranger_token)
            )
            check('чужое уведомление -> 404', stranger.status_code == 404, stranger.text)

            # Сессию подтвердить нечем (нет ни в Redis, ни в auth-service) ->
            # доступ не выдаём: 401 если auth-service ответил 404, 503 если он лёг.
            unverified = await client.post(
                f'{API}/me/{notification_id}/read', headers=bearer(_token(str(uuid.uuid4())))
            )
            check('непроверяемая сессия -> отказ (fail-closed)',
                  unverified.status_code in (401, 503), f'status={unverified.status_code}')

            bad_template = await client.post(
                f'{API}/templates', headers=bearer(admin_token),
                json={'code': 'broken_tpl', 'subject': 'x', 'body': '{% if %}'},
            )
            check('битый Jinja -> 422', bad_template.status_code == 422, bad_template.text)

            version_before = await conn.fetchval(
                f'SELECT coalesce(max(version), 0) FROM {SCHEMA}.templates '
                "WHERE code='welcome' AND channel='email' AND locale='ru'"
            )
            tpl = await client.post(
                f'{API}/templates', headers=bearer(admin_token),
                json={'code': 'welcome', 'subject': 'Привет, {{ first_name }}!',
                      'body': 'Здравствуйте, {{ first_name }} {{ last_name }}!'},
            )
            check('новая версия шаблона -> 201 и версия +1',
                  tpl.status_code == 201 and tpl.json()['version'] == version_before + 1,
                  f'{version_before} -> {tpl.json().get("version")}')
            active = await conn.fetchval(
                f'SELECT count(*) FROM {SCHEMA}.templates '
                "WHERE code='welcome' AND channel='email' AND locale='ru' AND is_active"
            )
            check('активная версия ровно одна', active == 1, f'active={active}')

            campaign = await client.post(
                f'{API}/campaigns', headers=bearer(admin_token),
                json={'name': 'Дайджест', 'template_code': 'welcome', 'batch_size': 100},
            )
            check('кампания -> 201', campaign.status_code == 201, campaign.text)
            campaign_id = campaign.json()['id']
            fanout = await conn.fetchval(
                f'SELECT count(*) FROM {SCHEMA}.outbox '
                "WHERE task_type='fanout' AND payload->>'campaign_id' = $1", campaign_id,
            )
            check('задача нарезки в outbox', fanout == 1, f'fanout={fanout}')

            progress = await client.get(f'{API}/campaigns/{campaign_id}', headers=bearer(admin_token))
            check('прогресс кампании', progress.status_code == 200
                  and progress.json()['status'] == 'pending')

            film_id = str(uuid.uuid4())
            film_event = {
                'source': 'catalog.films', 'event_key': str(uuid.uuid4()),
                'event_type': 'upsert', 'payload': {'film_id': film_id},
            }
            announce = await client.post(f'{API}/internal/events', json=film_event, headers=internal)
            check('новый фильм -> кампания', announce.status_code == 202
                  and announce.json()['campaign_id'] is not None, announce.text)
            film_event['event_key'] = str(uuid.uuid4())
            repeat = await client.post(f'{API}/internal/events', json=film_event, headers=internal)
            check('правка фильма не анонсируется снова',
                  repeat.json()['result'] == 'ignored', repeat.text)

            registered = {
                'source': 'auth.users', 'event_key': str(uuid.uuid4()),
                'event_type': 'user.registered', 'payload': {'user_id': user_id},
            }
            welcome = await client.post(f'{API}/internal/events', json=registered, headers=internal)
            check('регистрация -> приветственное письмо', welcome.status_code == 202
                  and welcome.json()['notification_id'] is not None, welcome.text)
            again = await client.post(f'{API}/internal/events', json=registered, headers=internal)
            check('повтор события -> duplicate', again.json()['result'] == 'duplicate')
    finally:
        await conn.close()
        await redis.aclose()

    if PROBLEMS:
        print(f'\nПРОВАЛЕНО: {", ".join(PROBLEMS)}', file=sys.stderr)
        return 1
    print('\nAPI принимает заявки, дедуплицирует и складывает задачи в outbox.')
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
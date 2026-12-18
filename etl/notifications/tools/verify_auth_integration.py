
"""Сквозная проверка интеграции auth-service с сервисом уведомлений (батч 7).

Проверяет:
1. Структуру таблицы auth.user_outbox
2. Наличие права notification.manage у роли admin
3. Работу auth-relay (публикация событий в Kafka)
4. Internal endpoints auth-service
5. Signup создаёт событие в outbox
6. End-to-end: signup → Kafka → bridge → notifications → worker → delivery

Запуск внутри контейнера notifications-bridge:
  docker compose -f docker-compose.yml -f docker-compose.notifications.yml \
      exec notifications-bridge python tools/verify_auth_integration.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone

import asyncpg
import httpx

PROBLEMS: list[str] = []
AUTH_SCHEMA = os.environ.get('POSTGRES_AUTH_SCHEMA', 'auth')
NOTIFICATIONS_SCHEMA = os.environ.get('NOTIFICATIONS_SCHEMA', 'notifications')
AUTH_SERVICE_URL = os.environ.get('AUTH_SERVICE_URL', 'http://auth-service:8001')
INTERNAL_API_KEY = os.environ.get('INTERNAL_API_KEY', 'test-internal-key')


def check(title: str, ok: bool, detail: str = '') -> None:
    print(f'{"OK  " if ok else "FAIL"} {title}{": " + detail if detail else ""}')
    if not ok:
        PROBLEMS.append(title)


async def verify_auth_outbox_structure() -> bool:
    """Проверяет структуру таблицы auth.user_outbox."""
    conn = await asyncpg.connect(
        host=os.environ['POSTGRES_HOST'],
        port=int(os.environ['POSTGRES_PORT']),
        user=os.environ['POSTGRES_AUTH_ADMIN_USER'],
        password=os.environ['POSTGRES_AUTH_ADMIN_PASSWORD'],
        database=os.environ['POSTGRES_AUTH_DB'],
    )
    try:
        # Проверяем существование таблицы
        table_exists = await conn.fetchval(f"""
            SELECT EXISTS (
                SELECT FROM information_schema.tables
                WHERE table_schema = $1 AND table_name = 'user_outbox'
            )
        """, AUTH_SCHEMA)

        check('таблица auth.user_outbox существует', table_exists)

        if not table_exists:
            return False

        # Проверяем колонки
        columns = await conn.fetch(f"""
            SELECT column_name, data_type
            FROM information_schema.columns
            WHERE table_schema = $1 AND table_name = 'user_outbox'
            ORDER BY ordinal_position
        """, AUTH_SCHEMA)

        required_columns = {
            'id', 'user_id', 'event_type', 'payload',
            'created_at', 'published_at', 'attempts', 'last_error'
        }

        actual_columns = {row['column_name'] for row in columns}
        missing = required_columns - actual_columns

        check('user_outbox имеет все необходимые колонки',
              len(missing) == 0,
              f'отсутствуют: {missing}' if missing else '')

        # Проверяем индекс для неотправленных событий
        index_exists = await conn.fetchval(f"""
            SELECT EXISTS (
                SELECT FROM pg_indexes
                WHERE schemaname = $1
                AND tablename = 'user_outbox'
                AND indexname = 'ix_user_outbox_pending'
            )
        """, AUTH_SCHEMA)

        check('индекс ix_user_outbox_pending существует', index_exists)

        return len(missing) == 0 and index_exists
    finally:
        await conn.close()


async def verify_permission_exists() -> bool:
    """Проверяет наличие права notification.manage у роли admin."""
    conn = await asyncpg.connect(
        host=os.environ['POSTGRES_HOST'],
        port=int(os.environ['POSTGRES_PORT']),
        user=os.environ['POSTGRES_AUTH_ADMIN_USER'],
        password=os.environ['POSTGRES_AUTH_ADMIN_PASSWORD'],
        database=os.environ['POSTGRES_AUTH_DB'],
    )
    try:
        has_perm = await conn.fetchval(f"""
            SELECT EXISTS (
                SELECT 1
                FROM {AUTH_SCHEMA}.permissions p
                JOIN {AUTH_SCHEMA}.role_permissions rp ON rp.permission_id = p.id
                JOIN {AUTH_SCHEMA}.roles r ON r.id = rp.role_id
                WHERE p.codename = 'notification.manage'
                AND r.name = 'admin'
            )
        """)

        check('право notification.manage назначено роли admin', has_perm)
        return has_perm
    finally:
        await conn.close()


async def verify_internal_endpoints() -> bool:
    """Проверяет работу internal endpoints auth-service."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        # Проверяем POST /internal/users/contacts
        try:
            response = await client.post(
                f'{AUTH_SERVICE_URL}/api/v1/internal/users/contacts',
                headers={'X-Internal-Key': INTERNAL_API_KEY},
                json={'user_ids': [str(uuid.uuid4())]}
            )
            contacts_ok = response.status_code == 200
            check('POST /internal/users/contacts доступен',
                  contacts_ok,
                  f'status={response.status_code}')
        except Exception as e:
            contacts_ok = False
            check('POST /internal/users/contacts доступен', False, str(e))

        # Проверяем GET /internal/users
        try:
            response = await client.get(
                f'{AUTH_SERVICE_URL}/api/v1/internal/users',
                headers={'X-Internal-Key': INTERNAL_API_KEY},
                params={'limit': 10}
            )
            list_ok = response.status_code == 200
            check('GET /internal/users доступен',
                  list_ok,
                  f'status={response.status_code}')
        except Exception as e:
            list_ok = False
            check('GET /internal/users доступен', False, str(e))

        return contacts_ok and list_ok


async def verify_signup_creates_outbox_event() -> bool:
    """Проверяет что signup создаёт событие user.registered в outbox."""
    test_login = f'test_verify_{int(time.time())}'
    test_email = f'{test_login}@example.com'

    async with httpx.AsyncClient(timeout=10.0) as client:
        # Регистрируем пользователя
        try:
            response = await client.post(
                f'{AUTH_SERVICE_URL}/api/v1/auth/signup',
                json={
                    'login': test_login,
                    'password': 'TestPass123!',
                    'first_name': 'Test',
                    'last_name': 'User',
                    'email': test_email
                }
            )

            signup_ok = response.status_code in (200, 201)
            check('signup возвращает 200/201',
                  signup_ok,
                  f'status={response.status_code}')

            if not signup_ok:
                return False

            user_data = response.json()
            user_id = user_data.get('id')

            if not user_id:
                check('signup возвращает id пользователя', False)
                return False

            check('signup возвращает id пользователя', True)

        except Exception as e:
            check('signup работает', False, str(e))
            return False

    # Проверяем outbox через БД
    conn = await asyncpg.connect(
        host=os.environ['POSTGRES_HOST'],
        port=int(os.environ['POSTGRES_PORT']),
        user=os.environ['POSTGRES_AUTH_ADMIN_USER'],
        password=os.environ['POSTGRES_AUTH_ADMIN_PASSWORD'],
        database=os.environ['POSTGRES_AUTH_DB'],
    )
    try:
        # Ждём появления события в outbox
        event_found = False
        for _ in range(10):
            event = await conn.fetchrow(f"""
                SELECT id, user_id, event_type, published_at IS NOT NULL AS published
                FROM {AUTH_SCHEMA}.user_outbox
                WHERE user_id = $1 AND event_type = 'user.registered'
                ORDER BY created_at DESC
                LIMIT 1
            """, uuid.UUID(user_id))

            if event:
                event_found = True
                break

            await asyncio.sleep(0.5)

        check('signup пишет событие user.registered в outbox',
              event_found,
              str(dict(event)) if event else 'событие не найдено')

        if not event_found:
            return False

        # Ждём публикации в Kafka
        published = False
        event_id = event['id']
        for _ in range(20):
            row = await conn.fetchrow(f"""
                SELECT published_at
                FROM {AUTH_SCHEMA}.user_outbox
                WHERE id = $1
            """, event_id)

            if row and row['published_at'] is not None:
                published = True
                break

            await asyncio.sleep(0.5)

        check('auth-relay публикует событие в Kafka',
              published,
              'published_at установлен' if published else 'timeout 10s')

        return published
    finally:
        await conn.close()


async def verify_e2e_notification_delivery(user_id: str) -> bool:
    """Проверяет end-to-end доставку уведомления."""
    conn = await asyncpg.connect(
        host=os.environ['POSTGRES_HOST'],
        port=int(os.environ['POSTGRES_PORT']),
        user=os.environ['POSTGRES_NOTIFICATIONS_APP_USER'],
        password=os.environ['POSTGRES_NOTIFICATIONS_APP_PASSWORD'],
        database=os.environ['POSTGRES_NOTIFICATIONS_DB'],
    )
    try:
        # Ждём создания welcome уведомления
        notification_found = False
        notification_id = None

        for _ in range(20):
            notification = await conn.fetchrow(f"""
                SELECT id, status, category
                FROM {NOTIFICATIONS_SCHEMA}.notifications
                WHERE user_id = $1 AND category = 'welcome'
                ORDER BY created_at DESC
                LIMIT 1
            """, uuid.UUID(user_id))

            if notification:
                notification_found = True
                notification_id = notification['id']
                break

            await asyncio.sleep(0.5)

        check('bridge создаёт welcome-уведомление',
              notification_found,
              str(dict(notification)) if notification else 'не найдено')

        if not notification_found:
            return False

        # Ждём обработки воркером
        processed = False
        final_status = None

        for _ in range(30):
            notification = await conn.fetchrow(f"""
                SELECT status, last_error
                FROM {NOTIFICATIONS_SCHEMA}.notifications
                WHERE id = $1
            """, notification_id)

            if notification and notification['status'] in ('sent', 'failed', 'skipped_no_contact'):
                processed = True
                final_status = notification['status']
                break

            await asyncio.sleep(0.5)

        check('воркер обрабатывает welcome-уведомление',
              processed,
              f'статус: {final_status}' if final_status else 'timeout 15s')

        return processed
    finally:
        await conn.close()


async def main() -> int:
    print('=' * 80)
    print('ПРОВЕРКА БАТЧА 7: ИНТЕГРАЦИЯ AUTH-SERVICE С УВЕДОМЛЕНИЯМИ')
    print('=' * 80)

    # 1. Структура БД
    print('\n--- 1. Проверка структуры БД ---')
    if not await verify_auth_outbox_structure():
        print('\nПРОВАЛЕНО: структура таблицы user_outbox некорректна')
        return 1

    # 2. Права доступа
    print('\n--- 2. Проверка прав доступа ---')
    if not await verify_permission_exists():
        print('\nПРОВАЛЕНО: право notification.manage отсутствует')
        return 1

    # 3. Internal endpoints
    print('\n--- 3. Проверка internal endpoints ---')
    if not await verify_internal_endpoints():
        print('\nПРОВАЛЕНО: internal endpoints недоступны')
        return 1

    # 4. Signup создаёт событие в outbox
    print('\n--- 4. Проверка signup → outbox → Kafka ---')
    if not await verify_signup_creates_outbox_event():
        print('\nПРОВАЛЕНО: signup не создаёт событие в outbox или relay не публикует')
        return 1

    # 5. End-to-end доставка
    print('\n--- 5. Проверка end-to-end доставки ---')
    # Используем последнего зарегистрированного пользователя
    test_login = f'test_e2e_{int(time.time())}'

    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.post(
            f'{AUTH_SERVICE_URL}/api/v1/auth/signup',
            json={
                'login': test_login,
                'password': 'TestPass123!',
                'first_name': 'E2E',
                'last_name': 'Test',
                'email': f'{test_login}@example.com'
            }
        )

        if response.status_code in (200, 201):
            user_id = response.json().get('id')
            if user_id and not await verify_e2e_notification_delivery(user_id):
                print('\nПРОВАЛЕНО: end-to-end доставка не работает')
                return 1
        else:
            check('e2e тест: регистрация пользователя', False,
                  f'status={response.status_code}')
            return 1

    if PROBLEMS:
        print(f'\nПРОВАЛЕНО: {", ".join(PROBLEMS)}')
        return 1

    print('\n' + '=' * 80)
    print('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: батч 7 работает корректно')
    print('=' * 80)
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
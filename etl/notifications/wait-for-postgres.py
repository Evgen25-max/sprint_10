"""Ожидание PostgreSQL перед миграциями.

Проверяем именно целевую БД под admin-ролью: успех означает и доступность
сервера, и наличие базы, и валидность DDL-кредов. Проверка системной 'postgres'
(как в auth-service) пропустила бы отсутствующую notifications_db.
"""

import asyncio
import os
import sys

import asyncpg


async def wait_for_postgres(max_attempts: int = 30, sleep_time: float = 2.0) -> None:
    host = os.environ['NOTIFICATIONS_HOST']
    port = int(os.environ['NOTIFICATIONS_PORT'])
    user = os.environ['NOTIFICATIONS_ADMIN_USER']
    password = os.environ['NOTIFICATIONS_ADMIN_PASSWORD']
    database = os.environ['NOTIFICATIONS_DB']
    print(f'Waiting for PostgreSQL at {host}:{port}/{database} as {user}...')

    for attempt in range(1, max_attempts + 1):
        try:
            conn = await asyncpg.connect(
                host=host,
                port=port,
                user=user,
                password=password,
                database=database,
                timeout=5.0,
            )
            await conn.close()
            print(f'PostgreSQL is ready! (attempt {attempt})')
            return
        except Exception as exc:  # noqa: BLE001
            print(f'  Attempt {attempt}/{max_attempts} failed: {type(exc).__name__}: {exc}')
            if attempt < max_attempts:
                await asyncio.sleep(sleep_time)

    print('Failed to connect to PostgreSQL')
    sys.exit(1)


if __name__ == '__main__':
    asyncio.run(wait_for_postgres())

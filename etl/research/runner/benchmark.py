import asyncio
import os
import random
import statistics
import time

import asyncpg  # [PG]
from motor.motor_asyncio import AsyncIOMotorClient  # [MONGO]


CONCURRENCY = 16
ITERATIONS = 2000
WARMUP = 10


async def get_real_ids_from_db():
    """Получает реальные ID пользователей и фильмов из обеих БД."""

    # === POSTGRES ===
    pg_dsn = os.getenv('POSTGRES_DSN', 'postgresql://research:research@postgres:5432/ugc_research')
    pg_conn = await asyncpg.connect(pg_dsn)

    try:
        pg_user_rows = await pg_conn.fetch('SELECT id FROM users LIMIT 1000')
        pg_film_rows = await pg_conn.fetch('SELECT id FROM films LIMIT 1000')
        pg_user_ids = [row['id'] for row in pg_user_rows]
        pg_film_ids = [row['id'] for row in pg_film_rows]
        print(f"[PG] Получено {len(pg_user_ids)} пользователей и {len(pg_film_ids)} фильмов")
    finally:
        await pg_conn.close()

    # === MONGODB ===
    mongo_uri = os.getenv('MONGO_URI', 'mongodb://research:research@mongo:27017/?uuidRepresentation=standard')
    mongo_client = AsyncIOMotorClient(mongo_uri)
    mongo_db = mongo_client['ugc_research']

    try:
        mongo_user_cursor = mongo_db.users.find({}, {'_id': 1}).limit(1000)
        mongo_user_ids = [doc['_id'] async for doc in mongo_user_cursor]

        mongo_film_cursor = mongo_db.films.find({}, {'_id': 1}).limit(1000)
        mongo_film_ids = [doc['_id'] async for doc in mongo_film_cursor]

        print(f"[MONGO] Получено {len(mongo_user_ids)} пользователей и {len(mongo_film_ids)} фильмов")
    finally:
        mongo_client.close()

    return {
        'pg': {'users': pg_user_ids, 'films': pg_film_ids},
        'mongo': {'users': mongo_user_ids, 'films': mongo_film_ids}
    }


async def measure(name, fn, subjects, *, concurrency=CONCURRENCY, iterations=ITERATIONS):
    """Прогоняет fn по subjects в concurrency воркеров, считает перцентили."""


    warmup_count = min(WARMUP, len(subjects))
    for subj in subjects[:warmup_count]:
        await fn(subj)

    latencies = []
    per_worker = iterations // concurrency

    async def worker(offset):
        local_latencies = []
        for i in range(per_worker):
            subj = subjects[(offset + i) % len(subjects)]
            t0 = time.perf_counter()
            await fn(subj)
            local_latencies.append((time.perf_counter() - t0) * 1000)
        return local_latencies

    tasks = [worker(i * per_worker) for i in range(concurrency)]
    chunks = await asyncio.gather(*tasks)

    for chunk in chunks:
        latencies.extend(chunk)

    latencies.sort()
    n = len(latencies)

    # RPS = операций / реальное elapsed-время.
    # При concurrency параллельных воркеров elapsed ≈ sum(latencies) / concurrency.
    elapsed_sec = sum(latencies) / 1000 / concurrency
    rps = n / elapsed_sec if elapsed_sec > 0 else 0.0

    return {
        'scenario': name,
        'ops': n,
        'p50_ms': round(latencies[n // 2], 2),
        'p95_ms': round(latencies[int(n * 0.95)], 2),
        'p99_ms': round(latencies[int(n * 0.99)], 2),
        'mean_ms': round(statistics.mean(latencies), 2),
        'rps': round(rps, 2),
    }


# === POSTGRES ===
async def run_postgres(test_users, test_films):
    print('\n=== POSTGRESQL BENCHMARK ===')

    pg_dsn = os.getenv(
        'POSTGRES_DSN',
        'postgresql://research:research@postgres:5432/ugc_research',
    )
    pool = await asyncpg.create_pool(pg_dsn, min_size=CONCURRENCY, max_size=CONCURRENCY)
    results = []

    async def pg_user_likes(uid):
        async with pool.acquire() as conn:
            return await conn.fetch(
                'SELECT film_id, score FROM likes WHERE user_id = $1', uid,
            )

    results.append(await measure('pg:user_likes', pg_user_likes, test_users))

    async def pg_film_likes_count(fid):
        async with pool.acquire() as conn:
            return await conn.fetchval(
                'SELECT COUNT(*) FROM likes WHERE film_id = $1', fid,
            )

    results.append(await measure('pg:film_likes_count', pg_film_likes_count, test_films))

    async def pg_film_avg_score(fid):
        async with pool.acquire() as conn:
            return await conn.fetchval(
                'SELECT AVG(score) FROM likes WHERE film_id = $1', fid,
            )

    results.append(await measure('pg:film_avg_score', pg_film_avg_score, test_films))

    async def pg_user_bookmarks(uid):
        async with pool.acquire() as conn:
            return await conn.fetch(
                'SELECT film_id FROM bookmarks WHERE user_id = $1', uid,
            )

    results.append(await measure('pg:user_bookmarks', pg_user_bookmarks, test_users))

    # Realtime: разные user_id для разных итераций
    async def pg_realtime_write_read(fid):
        async with pool.acquire() as conn:
            uid = random.choice(test_users)
            score = random.randint(1, 10)
            await conn.execute(
                '''
                INSERT INTO likes (user_id, film_id, score, created_at)
                VALUES ($1, $2, $3, NOW())
                ON CONFLICT (user_id, film_id)
                DO UPDATE SET score = $3, created_at = NOW()
                ''',
                uid, fid, score,
            )
            return await conn.fetchval(
                'SELECT score FROM likes WHERE user_id = $1 AND film_id = $2',
                uid, fid,
            )

    results.append(await measure('pg:realtime_write_read', pg_realtime_write_read, test_films))

    await pool.close()
    return results


# === MONGODB ===
async def run_mongo(test_users, test_films):
    print('\n=== MONGODB BENCHMARK ===')

    mongo_uri = os.getenv(
        'MONGO_URI',
        'mongodb://research:research@mongo:27017/ugc_research?uuidRepresentation=standard',
    )
    client = AsyncIOMotorClient(mongo_uri)
    db = client['ugc_research']
    results = []

    async def mongo_user_likes(uid):
        cursor = db.likes.find({'user_id': uid}, {'_id': 0})
        return await cursor.to_list(length=None)

    results.append(await measure('mongo:user_likes', mongo_user_likes, test_users))

    async def mongo_film_likes_count(fid):
        return await db.likes.count_documents({'film_id': fid})

    results.append(await measure('mongo:film_likes_count', mongo_film_likes_count, test_films))

    async def mongo_film_avg_score(fid):
        pipeline = [
            {'$match': {'film_id': fid}},
            {'$group': {'_id': None, 'avg_score': {'$avg': '$score'}}},
        ]
        cursor = db.likes.aggregate(pipeline)
        result = await cursor.to_list(length=1)
        return result[0]['avg_score'] if result else None

    results.append(await measure('mongo:film_avg_score', mongo_film_avg_score, test_films))

    async def mongo_user_bookmarks(uid):
        cursor = db.bookmarks.find({'user_id': uid}, {'_id': 0})
        return await cursor.to_list(length=None)

    results.append(await measure('mongo:user_bookmarks', mongo_user_bookmarks, test_users))

    async def mongo_realtime_write_read(fid):
        uid = random.choice(test_users)
        score = random.randint(1, 10)
        await db.likes.update_one(
            {'user_id': uid, 'film_id': fid},
            {'$set': {'score': score, 'created_at': time.time()}},
            upsert=True,
        )
        doc = await db.likes.find_one({'user_id': uid, 'film_id': fid}, {'_id': 0})
        return doc['score'] if doc else None

    results.append(await measure('mongo:realtime_write_read', mongo_realtime_write_read, test_films))

    client.close()
    return results


def format_results_table(pg_results, mongo_results):
    table = "| сценарий | p50_ms | p95_ms | p99_ms | mean_ms | rps |\n"
    table += "|---|---|---|---|---|---|\n"
    for r in pg_results + mongo_results:
        table += (
            f"| {r['scenario']} | {r['p50_ms']} | {r['p95_ms']} | "
            f"{r['p99_ms']} | {r['mean_ms']} | {r['rps']} |\n"
        )
    return table


async def main():
    print('Запуск бенчмарка...')

    # Получаем ID один раз для обеих БД
    real_ids = await get_real_ids_from_db()

    pg_results = await run_postgres(real_ids['pg']['users'], real_ids['pg']['films'])
    mongo_results = await run_mongo(real_ids['mongo']['users'], real_ids['mongo']['films'])

    table = format_results_table(pg_results, mongo_results)
    print('\n=== РЕЗУЛЬТАТЫ ===')
    print(table)

    os.makedirs('results', exist_ok=True)
    with open('results/benchmark.md', 'w', encoding='utf-8') as f:
        f.write('# Результаты бенчмарка\n\n' + table)
    print('\nРезультаты сохранены в results/benchmark.md')


if __name__ == '__main__':
    asyncio.run(main())

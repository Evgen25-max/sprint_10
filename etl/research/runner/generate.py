#!/usr/bin/env python3
"""Генератор данных исследования: одинаковые данные в Postgres и MongoDB."""
import asyncio
import bisect
import os                                    # ← ДОБАВЛЕНО
import random
import time
import uuid
from datetime import datetime, timezone

import asyncpg                                        # [PG] драйвер
from motor.motor_asyncio import AsyncIOMotorClient    # [MONGO] драйвер
from tqdm import tqdm

# ----------------------------- параметры ----------------------------------
SEED = 42
USERS = 500_000
FILMS = 100_000
LIKES = 12_000_000          # >10 млни
REVIEWS = 2_000_000
BOOKMARKS = 3_000_000
CHUNK = 2_000               # пользователей за одну пачку вставки
ZIPF_ALPHA = 0.8            # перекос популярности фильмов (hot keys)

POSTGRES_DSN = os.getenv(
    'POSTGRES_DSN',
    'postgresql://research:research@postgres:5432/ugc_research',
)
MONGO_URI = os.getenv(
    'MONGO_URI',
    'mongodb://research:research@mongo:27017/?uuidRepresentation=standard',
)
MONGO_DB = os.getenv('MONGO_DB', 'ugc_research')

WORDS = ('plot', 'acting', 'score', 'pacing', 'dialogue',
         'finale', 'casting', 'setting', 'twist', 'atmosphere')
_tpl_rnd = random.Random(SEED)
TEMPLATES = [' '.join(_tpl_rnd.choices(WORDS, k=_tpl_rnd.randint(20, 60)))
             for _ in range(1000)]


# ----------------------------- хелперы ------------------------------------
def make_uuids(count: int, seed: int) -> list[uuid.UUID]:
    """Детерминированный список UUID: обе БД получают одинаковые id."""
    rnd = random.Random(seed)
    return [uuid.UUID(int=rnd.getrandbits(128), version=4)
            for _ in range(count)]


def zipf_cum(count: int, alpha: float) -> list[float]:
    """Кумулятивные веса Ципфа: фильм №0 самый популярный (hot key)."""
    raw = [1.0 / (i + 1) ** alpha for i in range(count)]
    total = sum(raw)
    cum: list[float] = []
    acc = 0.0
    for w in raw:
        acc += w / total
        cum.append(acc)
    cum[-1] = 1.0
    return cum


def unique_picks(count: int, cum: list[float], rnd: random.Random) -> set[int]:
    """count уникальных индексов фильмов с Zipf-распределением."""
    picks: set[int] = set()
    while len(picks) < count:
        picks.add(bisect.bisect_left(cum, rnd.random()))
    return picks


def chunk_rows(start: int, stop: int, user_ids, film_ids, cum):
    """Строки лайков/рецензий/закладок для пользователей [start, stop)."""
    rnd = random.Random(SEED + start)   # свой сид на чанк => одинаково в обеих БД
    now = datetime.now(timezone.utc)
    likes, reviews, bookmarks = [], [], []
    per_likes = LIKES // USERS
    per_reviews = REVIEWS // USERS
    per_bookmarks = BOOKMARKS // USERS
    for u in range(start, stop):
        uid = user_ids[u]
        for p in unique_picks(per_likes, cum, rnd):
            likes.append((uid, film_ids[p], rnd.randint(0, 10), now))
        for p in unique_picks(per_reviews, cum, rnd):
            reviews.append((uuid.UUID(int=rnd.getrandbits(128), version=4),
                            uid, film_ids[p], rnd.choice(TEMPLATES), 0, 0, now))
        for p in unique_picks(per_bookmarks, cum, rnd):
            bookmarks.append((uid, film_ids[p], now))
    return likes, reviews, bookmarks


# ----------------------------- Postgres -----------------------------------
async def fill_postgres(user_ids, film_ids, cum) -> None:
    conn = await asyncpg.connect(POSTGRES_DSN)             # [PG] подключение
    rnd = random.Random(SEED)

    t0 = time.perf_counter()
    await conn.copy_records_to_table(                      # [PG] ЗАПИСЬ: users
        'users', columns=['id', 'login'],
        records=[(u, f'user_{i}') for i, u in enumerate(user_ids)],
    )
    await conn.copy_records_to_table(                      # [PG] ЗАПИСЬ: films
        'films', columns=['id', 'title', 'rating'],
        records=[(f, f'Film {i}', round(rnd.uniform(1, 10), 1))
                 for i, f in enumerate(film_ids)],
    )
    print(f'[PG] seeds: {time.perf_counter() - t0:.1f}s')

    t_total = time.perf_counter()
    for start in tqdm(range(0, USERS, CHUNK), desc='[PG] events'):
        likes, reviews, bookmarks = chunk_rows(
            start, min(start + CHUNK, USERS), user_ids, film_ids, cum)
        await conn.copy_records_to_table(                  # [PG] ЗАПИСЬ: likes
            'likes', columns=['user_id', 'film_id', 'score', 'created_at'],
            records=likes)
        await conn.copy_records_to_table(                  # [PG] ЗАПИСЬ: reviews
            'reviews',
            columns=['id', 'user_id', 'film_id', 'text',
                     'likes_count', 'dislikes_count', 'created_at'],
            records=reviews)
        await conn.copy_records_to_table(                  # [PG] ЗАПИСЬ: bookmarks
            'bookmarks', columns=['user_id', 'film_id', 'added_at'],
            records=bookmarks)
    print(f'[PG] total: {time.perf_counter() - t_total:.1f}s')
    await conn.close()                                     # [PG] закрыть


# ----------------------------- MongoDB ------------------------------------
async def fill_mongo(user_ids, film_ids, cum) -> None:
    client = AsyncIOMotorClient(MONGO_URI, uuidRepresentation='standard')  # [MONGO] подключение
    db = client[MONGO_DB]
    rnd = random.Random(SEED)

    t0 = time.perf_counter()
    await db.users.insert_many([                           # [MONGO] ЗАПИСЬ: users
        {'_id': u, 'login': f'user_{i}'} for i, u in enumerate(user_ids)])
    await db.films.insert_many([                           # [MONGO] ЗАПИСЬ: films
        {'_id': f, 'title': f'Film {i}',
         'rating': round(rnd.uniform(1, 10), 1)}
        for i, f in enumerate(film_ids)])
    print(f'[MONGO] seeds: {time.perf_counter() - t0:.1f}s')

    t_total = time.perf_counter()
    for start in tqdm(range(0, USERS, CHUNK), desc='[MONGO] events'):
        likes, reviews, bookmarks = chunk_rows(
            start, min(start + CHUNK, USERS), user_ids, film_ids, cum)
        await db.likes.insert_many(                        # [MONGO] ЗАПИСЬ: likes
            [{'user_id': l[0], 'film_id': l[1], 'score': l[2],
              'created_at': l[3]} for l in likes],
            ordered=False)
        await db.reviews.insert_many(                      # [MONGO] ЗАПИСЬ: reviews
            [{'_id': r[0], 'user_id': r[1], 'film_id': r[2], 'text': r[3],
              'likes_count': r[4], 'dislikes_count': r[5],
              'created_at': r[6]} for r in reviews],
            ordered=False)
        await db.bookmarks.insert_many(                    # [MONGO] ЗАПИСЬ: bookmarks
            [{'user_id': b[0], 'film_id': b[1], 'added_at': b[2]}
             for b in bookmarks],
            ordered=False)
    print(f'[MONGO] total: {time.perf_counter() - t_total:.1f}s')
    client.close()                                         # [MONGO] закрыть


async def main() -> None:
    user_ids =  make_uuids(USERS, SEED)
    film_ids = make_uuids(FILMS, SEED + 1)
    cum = zipf_cum(FILMS, ZIPF_ALPHA)
    await fill_mongo(user_ids, film_ids, cum)
    await fill_postgres(user_ids, film_ids, cum)

if __name__ == '__main__':
    asyncio.run(main())

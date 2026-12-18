"""Замечание 5: ссылка на несуществующий фильм невозможна."""

import uuid

import pytest
from conftest import bearer, make_token
from settings import API


@pytest.mark.asyncio
async def test_like_unknown_film_404(client):
    token, _ = make_token()
    async with client.put(
        f'{API}/likes/{uuid.uuid4()}', json={'score': 7}, headers=bearer(token)
    ) as r:
        assert r.status == 404, await r.text()


@pytest.mark.asyncio
async def test_bookmark_unknown_film_404(client):
    token, _ = make_token()
    async with client.put(f'{API}/bookmarks/{uuid.uuid4()}', headers=bearer(token)) as r:
        assert r.status == 404, await r.text()


@pytest.mark.asyncio
async def test_review_unknown_film_404(client):
    token, _ = make_token()
    async with client.post(
        f'{API}/films/{uuid.uuid4()}/reviews', json={'text': 'x'}, headers=bearer(token)
    ) as r:
        assert r.status == 404, await r.text()


@pytest.mark.asyncio
async def test_duplicate_review_still_409_not_404(client, make_film):
    """Разбор констрейнта: uq_reviews_user_film -> 409, fk_*_film_id -> 404."""
    token, _ = make_token()
    film_id = await make_film()
    async with client.post(
        f'{API}/films/{film_id}/reviews', json={'text': 'первая'}, headers=bearer(token)
    ) as r:
        assert r.status == 201
    async with client.post(
        f'{API}/films/{film_id}/reviews', json={'text': 'вторая'}, headers=bearer(token)
    ) as r:
        assert r.status == 409


@pytest.mark.asyncio
async def test_delete_works_after_film_removed(client, make_film, db_conn):
    """Фильм исчез из реплики — CASCADE убрал закладку, DELETE даёт 404, не 500."""
    from settings import PG_SCHEMA

    token, _ = make_token()
    film_id = await make_film()
    async with client.put(f'{API}/bookmarks/{film_id}', headers=bearer(token)) as r:
        assert r.status == 200

    await db_conn.execute(f'DELETE FROM {PG_SCHEMA}.films WHERE id = $1', uuid.UUID(film_id))

    async with client.get(f'{API}/bookmarks/me', headers=bearer(token)) as r:
        assert await r.json() == []
    async with client.delete(f'{API}/bookmarks/{film_id}', headers=bearer(token)) as r:
        assert r.status == 404

import uuid

import pytest
from conftest import bearer, make_token
from settings import API


@pytest.mark.asyncio
async def test_like_upsert_and_list(client, make_film):
    token, sub = make_token()
    film_id = await make_film()

    async with client.put(f'{API}/likes/{film_id}', json={'score': 8}, headers=bearer(token)) as r:
        assert r.status == 200, await r.text()
        data = await r.json()
        assert data['user_id'] == sub
        assert data['score'] == 8

    async with client.put(f'{API}/likes/{film_id}', json={'score': 10}, headers=bearer(token)) as r:
        assert r.status == 200

    async with client.get(f'{API}/likes/me', headers=bearer(token)) as r:
        items = await r.json()
        assert len(items) == 1
        assert items[0]['score'] == 10


@pytest.mark.asyncio
async def test_like_score_out_of_range(client, make_film):
    token, _ = make_token()
    film_id = await make_film()
    async with client.put(f'{API}/likes/{film_id}', json={'score': 11}, headers=bearer(token)) as r:
        assert r.status == 422


@pytest.mark.asyncio
async def test_like_requires_auth(client, make_film):
    film_id = await make_film()
    async with client.put(f'{API}/likes/{film_id}', json={'score': 5}) as r:
        assert r.status == 401


@pytest.mark.asyncio
async def test_like_delete_then_404(client, make_film):
    token, _ = make_token()
    film_id = await make_film()
    async with client.put(f'{API}/likes/{film_id}', json={'score': 5}, headers=bearer(token)) as r:
        assert r.status == 200
    async with client.delete(f'{API}/likes/{film_id}', headers=bearer(token)) as r:
        assert r.status == 204
    async with client.delete(f'{API}/likes/{film_id}', headers=bearer(token)) as r:
        assert r.status == 404


@pytest.mark.asyncio
async def test_film_rating_public(client, make_film):
    film_id = await make_film()
    for score in (10, 0, 5):
        token, _ = make_token()
        async with client.put(
            f'{API}/likes/{film_id}', json={'score': score}, headers=bearer(token)
        ) as r:
            assert r.status == 200

    async with client.get(f'{API}/films/{film_id}/rating') as r:
        data = await r.json()
        assert data['votes_count'] == 3
        assert data['likes_count'] == 1
        assert data['dislikes_count'] == 1
        assert data['avg_score'] == 5.0


@pytest.mark.asyncio
async def test_rating_of_unknown_film_is_empty(client):
    """Чтение не валидируется: несуществующий фильм даёт нулевой рейтинг, не 404."""
    async with client.get(f'{API}/films/{uuid.uuid4()}/rating') as r:
        assert r.status == 200
        assert (await r.json())['votes_count'] == 0

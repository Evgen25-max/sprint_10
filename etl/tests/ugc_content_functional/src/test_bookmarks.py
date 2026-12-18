import pytest
from conftest import bearer, make_token
from settings import API


@pytest.mark.asyncio
async def test_bookmark_idempotent(client, make_film):
    token, _ = make_token()
    film_id = await make_film()

    async with client.put(f'{API}/bookmarks/{film_id}', headers=bearer(token)) as r:
        assert r.status == 200
        first = await r.json()
    async with client.put(f'{API}/bookmarks/{film_id}', headers=bearer(token)) as r:
        assert r.status == 200
        second = await r.json()
    assert first['added_at'] == second['added_at']

    async with client.get(f'{API}/bookmarks/me', headers=bearer(token)) as r:
        assert len(await r.json()) == 1


@pytest.mark.asyncio
async def test_bookmark_delete(client, make_film):
    token, _ = make_token()
    film_id = await make_film()
    async with client.put(f'{API}/bookmarks/{film_id}', headers=bearer(token)) as r:
        assert r.status == 200
    async with client.delete(f'{API}/bookmarks/{film_id}', headers=bearer(token)) as r:
        assert r.status == 204
    async with client.delete(f'{API}/bookmarks/{film_id}', headers=bearer(token)) as r:
        assert r.status == 404


@pytest.mark.asyncio
async def test_bookmarks_are_private(client, make_film):
    token_a, _ = make_token()
    token_b, _ = make_token()
    film_id = await make_film()
    async with client.put(f'{API}/bookmarks/{film_id}', headers=bearer(token_a)) as r:
        assert r.status == 200
    async with client.get(f'{API}/bookmarks/me', headers=bearer(token_b)) as r:
        assert await r.json() == []

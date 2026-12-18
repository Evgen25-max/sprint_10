"""Соседние разделы API обязаны отдавать одинаковые правила пагинации."""

import pytest
from settings import SERVICE_URL

LIST_ENDPOINTS = (
    '/api/v1/ugc-content/likes/me',
    '/api/v1/ugc-content/bookmarks/me',
    '/api/v1/ugc-content/films/{film_id}/reviews',
)


@pytest.mark.asyncio
async def test_pagination_schema_is_uniform(client):
    async with client.get(f'{SERVICE_URL}/api/v1/ugc-content/openapi.json') as r:
        assert r.status == 200, await r.text()
        spec = await r.json()

    schemas = []
    for path in LIST_ENDPOINTS:
        params = spec['paths'][path]['get']['parameters']
        picked = {p['name']: p['schema'] for p in params if p['name'] in ('page', 'page_size')}
        assert set(picked) == {'page', 'page_size'}, path
        schemas.append(picked)

    assert schemas[0] == schemas[1] == schemas[2], schemas


@pytest.mark.asyncio
async def test_page_size_upper_bound_enforced(client, make_film):
    from conftest import bearer, make_token
    from settings import API

    token, _ = make_token()
    film_id = await make_film()
    async with client.get(
        f'{API}/films/{film_id}/reviews', params={'page_size': 101}, headers=bearer(token)
    ) as r:
        assert r.status == 422

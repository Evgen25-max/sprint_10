import uuid

import pytest
from settings import API, SERVICE_URL


@pytest.mark.asyncio
async def test_health(client):
    async with client.get(f'{SERVICE_URL}/health') as r:
        assert r.status == 200
        data = await r.json()
        assert data['dependencies']['postgres'] == 'ok'
        assert data['dependencies']['auth_redis'] == 'ok'


@pytest.mark.asyncio
async def test_request_id_echo(client):
    request_id = str(uuid.uuid4())
    async with client.get(
        f'{API}/films/{uuid.uuid4()}/rating', headers={'X-Request-Id': request_id}
    ) as r:
        assert r.status == 200
        assert r.headers['X-Request-Id'] == request_id


@pytest.mark.asyncio
async def test_request_id_generated(client):
    async with client.get(f'{API}/films/{uuid.uuid4()}/rating') as r:
        assert r.status == 200
        assert len(r.headers.get('X-Request-Id', '')) in (32, 36)

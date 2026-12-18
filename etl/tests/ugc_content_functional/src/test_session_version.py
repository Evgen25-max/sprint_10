"""Сверка версии сессии при потере записи auth:user_ver в Redis."""

import pytest
from conftest import bearer, drop_version, make_token, redis_client
from settings import API, AUTH_STUB_URL


async def _stub_set_version(client, user_id: str, version: int) -> None:
    async with client.put(
        f'{AUTH_STUB_URL}/stub/users/{user_id}', json={'token_version': version}
    ) as response:
        assert response.status == 204, await response.text()


@pytest.mark.asyncio
async def test_version_restored_from_auth_service(client):
    """Кэш потерян, версия совпадает -> доступ разрешён, значение закэшировано."""
    token, sub = make_token(ver=1)
    await _stub_set_version(client, sub, 1)
    drop_version(sub)

    async with client.get(f'{API}/likes/me', headers=bearer(token)) as response:
        assert response.status == 200, await response.text()

    assert redis_client().get(f'auth:user_ver:{sub}') == '1'


@pytest.mark.asyncio
async def test_stale_token_rejected_after_cache_loss(client):
    """Пароль сменили, кэш потерян -> старый токен обязан получить 401."""
    token, sub = make_token(ver=1)
    await _stub_set_version(client, sub, 5)
    drop_version(sub)

    async with client.get(f'{API}/likes/me', headers=bearer(token)) as response:
        assert response.status == 401, await response.text()


@pytest.mark.asyncio
async def test_deleted_user_rejected_after_cache_loss(client):
    """auth-service не знает пользователя (404) -> токен недействителен."""
    token, sub = make_token(ver=1)
    drop_version(sub)

    async with client.get(f'{API}/likes/me', headers=bearer(token)) as response:
        assert response.status == 401, await response.text()


@pytest.mark.asyncio
async def test_cached_version_used_without_auth_service(client):
    """Кэш есть, auth-service не знает пользователя -> всё равно 200 (кэш валиден)."""
    token, sub = make_token(ver=3)
    await _stub_set_version(client, sub, 99)
    redis_client().set(f'auth:user_ver:{sub}', '3')

    async with client.get(f'{API}/likes/me', headers=bearer(token)) as response:
        assert response.status == 200, await response.text()

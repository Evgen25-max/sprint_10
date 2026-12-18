"""HTTP-клиенты воркера: auth-service (контакты, аудитория) и каталог (фильм)."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from uuid import UUID

import httpx

from common.context import get_request_id
from common.contracts import as_channel
from common.errors import AuthUnavailableError, RecipientNotFoundError, TransientError

logger = logging.getLogger(__name__)

CONTACTS_PATH = '/api/v1/internal/users/contacts'
AUDIENCE_PATH = '/api/v1/internal/users'

# Куда смотреть контакт для канала. auth-service сегодня хранит только email,
# поэтому sms/push честно завершаются skipped_no_contact до появления полей.
CONTACT_FIELD: dict[str, str] = {'email': 'email', 'sms': 'phone', 'push': 'push_token'}


@dataclass(frozen=True)
class Contact:
    user_id: UUID
    email: str | None
    phone: str | None
    push_token: str | None
    first_name: str
    last_name: str

    def recipient(self, channel: str) -> str | None:
        """Адрес получателя для канала; None, если контакта нет."""
        return getattr(self, CONTACT_FIELD[as_channel(channel)], None)


def _headers() -> dict[str, str]:
    headers = {'X-Internal-Key': ''}  # значение подставляет клиент
    request_id = get_request_id()
    if request_id:
        headers['X-Request-Id'] = request_id
    return headers


class AuthClient:
    def __init__(self, http: httpx.AsyncClient, settings) -> None:
        self._http = http
        self._base = settings.AUTH_SERVICE_URL.rstrip('/')
        self._key = settings.INTERNAL_API_KEY
        self._ttl = settings.CONTACT_CACHE_TTL_SECONDS
        self._max = settings.CONTACT_CACHE_MAX
        self._cache: dict[UUID, tuple[float, Contact]] = {}

    def _headers(self) -> dict[str, str]:
        headers = {'X-Internal-Key': self._key}
        request_id = get_request_id()
        if request_id:
            headers['X-Request-Id'] = request_id
        return headers

    async def contacts(self, user_ids: list[UUID]) -> dict[UUID, Contact]:
        """Батч-запрос. Кэш снимает повторы, но не подменяет источник истины надолго."""
        now = time.monotonic()
        result: dict[UUID, Contact] = {}
        missing: list[UUID] = []
        for user_id in user_ids:
            cached = self._cache.get(user_id)
            if cached and cached[0] > now:
                result[user_id] = cached[1]
            else:
                missing.append(user_id)
        if not missing:
            return result

        try:
            response = await self._http.post(
                f'{self._base}{CONTACTS_PATH}',
                json={'user_ids': [str(u) for u in missing]},
                headers=self._headers(),
            )
        except httpx.HTTPError as exc:
            raise AuthUnavailableError(f'auth-service недоступен: {exc}') from exc
        if response.status_code != 200:
            raise AuthUnavailableError(f'auth-service вернул {response.status_code} на contacts')
        try:
            payload = response.json()['users']
        except (ValueError, KeyError, TypeError) as exc:
            raise AuthUnavailableError('Некорректный ответ auth-service') from exc

        for item in payload:
            try:
                contact = Contact(
                    user_id=UUID(str(item['id'])),
                    email=item.get('email') or None,
                    phone=item.get('phone') or None,
                    push_token=item.get('push_token') or None,
                    # ФИО гарантируем всегда: шаблон с StrictUndefined не должен
                    # падать из-за незаполненного профиля.
                    first_name=item.get('first_name') or 'зритель',
                    last_name=item.get('last_name') or '',
                )
            except (KeyError, TypeError, ValueError):
                logger.warning('auth-service вернул некорректную запись контакта, пропущена')
                continue
            result[contact.user_id] = contact
            self._cache[contact.user_id] = (now + self._ttl, contact)

        if len(self._cache) > self._max:
            for key in [k for k, (exp, _) in self._cache.items() if exp <= now]:
                self._cache.pop(key, None)
        return result

    async def contact(self, user_id: UUID) -> Contact:
        contacts = await self.contacts([user_id])
        contact = contacts.get(user_id)
        if contact is None:
            # Пользователя нет в ответе при 200 — он удалён/объединён.
            raise RecipientNotFoundError(f'Пользователь {user_id} не найден')
        return contact

    async def audience(self, after: UUID | None, limit: int) -> tuple[list[UUID], UUID | None]:
        params: dict[str, str | int] = {'limit': limit}
        if after is not None:
            params['after'] = str(after)
        try:
            response = await self._http.get(
                f'{self._base}{AUDIENCE_PATH}', params=params, headers=self._headers()
            )
        except httpx.HTTPError as exc:
            raise AuthUnavailableError(f'auth-service недоступен: {exc}') from exc
        if response.status_code != 200:
            raise AuthUnavailableError(f'auth-service вернул {response.status_code} на audience')
        try:
            data = response.json()
            ids = [UUID(str(value)) for value in data['ids']]
            next_after = UUID(str(data['next_after'])) if data.get('next_after') else None
        except (ValueError, KeyError, TypeError) as exc:
            raise AuthUnavailableError('Некорректный ответ auth-service') from exc
        return ids, next_after


class CatalogClient:
    def __init__(self, http: httpx.AsyncClient, settings) -> None:
        self._http = http
        self._base = settings.CATALOG_SERVICE_URL.rstrip('/')

    async def film(self, film_id: UUID) -> dict | None:
        """None = фильма нет (удалён): анонс теряет смысл, это не сбой."""
        try:
            response = await self._http.get(
                f'{self._base}/api/v1/movies/{film_id}/',
                headers={'X-Request-Id': get_request_id() or ''},
                follow_redirects=True,
            )
        except httpx.HTTPError as exc:
            raise TransientError(f'Каталог недоступен: {exc}') from exc
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise TransientError(f'Каталог вернул {response.status_code}')
        try:
            return response.json()
        except ValueError as exc:
            raise TransientError('Некорректный ответ каталога') from exc

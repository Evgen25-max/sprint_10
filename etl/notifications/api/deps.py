"""DI: сессия, сервис, пагинация, служебный ключ."""

from __future__ import annotations

import hmac

from fastapi import Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.services import NotificationService
from db.postgres import get_session


def internal_key_from_request(request: Request) -> str | None:
    return request.headers.get('X-Internal-Key')


def verify_internal_key_value(request: Request) -> None:
    """compare_digest: сравнение за постоянное время, без утечки по таймингу."""
    expected = request.app.state.settings.INTERNAL_API_KEY
    provided = internal_key_from_request(request) or ''
    if not hmac.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail='Invalid or missing internal API key',
        )


async def verify_internal_key(request: Request) -> None:
    verify_internal_key_value(request)


def get_service(session: AsyncSession = Depends(get_session)) -> NotificationService:
    return NotificationService(session)


class Pagination:
    """Единые правила пагинации для всех списков (как в ugc-content)."""

    def __init__(
        self,
        page: int = Query(1, ge=1, description='Номер страницы, начиная с 1'),
        page_size: int = Query(20, ge=1, le=100, description='Элементов на странице (1..100)'),
    ) -> None:
        self.page = page
        self.page_size = page_size

    @property
    def limit(self) -> int:
        return self.page_size

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size

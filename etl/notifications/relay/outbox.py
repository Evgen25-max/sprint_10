"""Доступ к outbox. Репозиторий не коммитит — транзакцией владеет вызывающий.

Парковка вместо удаления: строка с невалидным контрактом остаётся в таблице
для разбора, но исключается из выборки. Удалять нельзя — журнал публикации
служит защитой от повторной отправки при рестарте.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from common.logger import mask_pii
from db.models import Outbox

# Сколько неудач фиксируем до парковки. Для безнадёжной ошибки ставим сразу
# максимум: повторять её бессмысленно, а шум в логах плодить не нужно.
PUBLISH_MAX_ATTEMPTS = 5


class OutboxRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def claim_batch(self, limit: int) -> list[Outbox]:
        """SKIP LOCKED: параллельные релеи берут непересекающиеся пачки.

        Порядок по id сохраняет очерёдность заявок внутри одной пачки.
        """
        stmt = (
            select(Outbox)
            .where(Outbox.published_at.is_(None), Outbox.attempts < PUBLISH_MAX_ATTEMPTS)
            .order_by(Outbox.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def mark_published(self, ids: list[int]) -> None:
        if not ids:
            return
        await self._session.execute(
            update(Outbox).where(Outbox.id.in_(ids)).values(published_at=func.now())
        )

    async def park(self, row_id: int, error: str) -> None:
        await self._session.execute(
            update(Outbox)
            .where(Outbox.id == row_id)
            .values(attempts=PUBLISH_MAX_ATTEMPTS, last_error=mask_pii(error)[:500])
        )

    async def backlog(self) -> tuple[int, float]:
        """(сколько ждёт, возраст самой старой в секундах)."""
        stmt = select(func.count(), func.min(Outbox.created_at)).where(
            Outbox.published_at.is_(None), Outbox.attempts < PUBLISH_MAX_ATTEMPTS
        )
        count, oldest = (await self._session.execute(stmt)).one()
        if oldest is None:
            return int(count), 0.0
        return int(count), (datetime.now(timezone.utc) - oldest).total_seconds()

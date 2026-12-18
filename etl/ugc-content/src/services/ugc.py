"""Бизнес-логика UGC. Владеет транзакциями."""

import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from core.auth import AuthUser
from db_work.postgres_ugc import BookmarksRepository, LikesRepository, ReviewsRepository
from models.schemas import (
    BookmarkOut,
    FilmRatingOut,
    LikeOut,
    ReviewOut,
    ReviewPageOut,
)
from services.exceptions import (
    BookmarkNotFoundError,
    ForbiddenError,
    InvalidVoteError,
    LikeNotFoundError,
    ReviewNotFoundError,
    ReviewVoteNotFoundError,
)
from services.votes import validate_vote_value, vote_delta

logger = logging.getLogger(__name__)


class UGCService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self.likes = LikesRepository(session)
        self.reviews = ReviewsRepository(session)
        self.bookmarks = BookmarksRepository(session)

    async def _commit(self) -> None:
        try:
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise

    # ---------------- Лайки ----------------

    async def set_like(self, user_id: UUID, film_id: UUID, score: int) -> LikeOut:
        row = await self.likes.upsert(user_id, film_id, score)
        await self._commit()
        return LikeOut.model_validate(row)

    async def delete_like(self, user_id: UUID, film_id: UUID) -> None:
        deleted = await self.likes.delete(user_id, film_id)
        if not deleted:
            raise LikeNotFoundError(film_id)
        await self._commit()

    async def list_likes(self, user_id: UUID, page: int, page_size: int) -> list[LikeOut]:
        rows = await self.likes.list_by_user(user_id, page_size, (page - 1) * page_size)
        return [LikeOut.model_validate(row) for row in rows]

    async def film_rating(self, film_id: UUID) -> FilmRatingOut:
        row = await self.likes.film_rating(film_id)
        avg = row['avg_score']
        return FilmRatingOut(
            film_id=film_id,
            avg_score=round(float(avg), 2) if avg is not None else None,
            votes_count=int(row['votes_count']),
            likes_count=int(row['likes_count']),
            dislikes_count=int(row['dislikes_count']),
        )

    # ---------------- Закладки ----------------

    async def add_bookmark(self, user_id: UUID, film_id: UUID) -> BookmarkOut:
        row = await self.bookmarks.add(user_id, film_id)
        await self._commit()
        return BookmarkOut.model_validate(row)

    async def delete_bookmark(self, user_id: UUID, film_id: UUID) -> None:
        if not await self.bookmarks.delete(user_id, film_id):
            raise BookmarkNotFoundError(film_id)
        await self._commit()

    async def list_bookmarks(self, user_id: UUID, page: int, page_size: int) -> list[BookmarkOut]:
        rows = await self.bookmarks.list_by_user(user_id, page_size, (page - 1) * page_size)
        return [BookmarkOut.model_validate(row) for row in rows]

    # ---------------- Рецензии ----------------

    async def create_review(self, user_id: UUID, film_id: UUID, text: str) -> ReviewOut:
        # reviews.create читает строку внутри своей транзакции — до commit.
        row = await self.reviews.create(user_id, film_id, text)
        await self._commit()
        return ReviewOut.model_validate(row)

    async def list_reviews(
        self, film_id: UUID, sort: str, order: str, page: int, page_size: int
    ) -> ReviewPageOut:
        """items и total — из одного снапшота."""
        await self._session.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
        try:
            rows = await self.reviews.list_by_film(
                film_id, sort, order, page_size, (page - 1) * page_size
            )
            total = await self.reviews.count_by_film(film_id)
        except Exception:
            await self._session.rollback()
            raise
        await self._session.commit()

        return ReviewPageOut(
            items=[ReviewOut.model_validate(row) for row in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def _get_owned_review(self, user: AuthUser, review_id: UUID) -> dict:
        row = await self.reviews.get(review_id)
        if row is None:
            raise ReviewNotFoundError(review_id)
        if row['user_id'] != user.user_id and not user.is_superuser:
            raise ForbiddenError()
        return row

    async def update_review(self, user: AuthUser, review_id: UUID, text: str) -> ReviewOut:
        await self._get_owned_review(user, review_id)
        await self.reviews.update_text(review_id, text)
        # Читаем ДО commit:
        # конкурентная правка ждёт и не может подменить текст в нашем ответе.
        row = await self.reviews.get(review_id)
        if row is None:
            raise ReviewNotFoundError(review_id)
        await self._commit()
        return ReviewOut.model_validate(row)

    async def delete_review(self, user: AuthUser, review_id: UUID) -> None:
        await self._get_owned_review(user, review_id)
        await self.reviews.delete(review_id)
        await self._commit()

    # ---------------- Голоса за рецензии ----------------

    async def vote_review(self, user_id: UUID, review_id: UUID, value: int) -> ReviewOut:
        try:
            validate_vote_value(value)
        except ValueError as exc:
            raise InvalidVoteError() from exc

        # Одна транзакция: блокировка рецензии -> чтение голоса -> запись -> счётчики.
        if await self.reviews.lock_review(review_id) is None:
            raise ReviewNotFoundError(review_id)

        old = await self.reviews.get_vote_for_update(review_id, user_id)
        await self.reviews.upsert_vote(review_id, user_id, value)
        delta_likes, delta_dislikes = vote_delta(old, value)
        if delta_likes or delta_dislikes:
            await self.reviews.apply_counters(review_id, delta_likes, delta_dislikes)

        # Счётчики в ответе — наши, а не чужого голоса, успевшего после commit.
        row = await self.reviews.get(review_id)
        if row is None:  # pragma: no cover
            raise ReviewNotFoundError(review_id)
        await self._commit()
        return ReviewOut.model_validate(row)

    async def unvote_review(self, user_id: UUID, review_id: UUID) -> ReviewOut:
        if await self.reviews.lock_review(review_id) is None:
            raise ReviewNotFoundError(review_id)

        old = await self.reviews.get_vote_for_update(review_id, user_id)
        if old is None:
            raise ReviewVoteNotFoundError(review_id)

        await self.reviews.delete_vote(review_id, user_id)
        delta_likes, delta_dislikes = vote_delta(old, None)
        await self.reviews.apply_counters(review_id, delta_likes, delta_dislikes)

        row = await self.reviews.get(review_id)
        if row is None:  # pragma: no cover
            raise ReviewNotFoundError(review_id)
        await self._commit()
        return ReviewOut.model_validate(row)

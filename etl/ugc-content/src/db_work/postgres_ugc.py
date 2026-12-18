"""Доступ к данным UGC. Репозитории НЕ коммитят — транзакцией владеет сервис.

Нарушение FK на films.id означает, что фильма нет в каталоге: это 404,
а не 503. Имя констрейнта разбирается явно, чтобы не спутать его с
uq_reviews_user_film (409).
"""

import uuid
from typing import Any

from sqlalchemy import and_, delete, func, nullslast, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from models.ugc import Bookmark, Like, Review, ReviewVote
from services.exceptions import FilmNotFoundError, ReviewAlreadyExistsError

# Имена FK-констрейнтов, нарушение которых = фильм не найден
FILM_FK_CONSTRAINTS = (
    'fk_likes_film_id',
    'fk_reviews_film_id',
    'fk_bookmarks_film_id',
)
REVIEW_UNIQUE_CONSTRAINT = 'uq_reviews_user_film'


def _violation(exc: IntegrityError) -> str:
    """Имя нарушенного констрейнта: asyncpg отдаёт атрибутом, иначе — из текста."""
    name = getattr(exc.orig, 'constraint_name', None)
    return str(name) if name else str(exc.orig)


def _is_film_violation(exc: IntegrityError) -> bool:
    detail = _violation(exc)
    return any(name in detail for name in FILM_FK_CONSTRAINTS)


class LikesRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def upsert(self, user_id: uuid.UUID, film_id: uuid.UUID, score: int) -> dict[str, Any]:
        stmt = (
            pg_insert(Like)
            .values(user_id=user_id, film_id=film_id, score=score)
            .on_conflict_do_update(
                index_elements=['user_id', 'film_id'],
                set_={'score': score, 'updated_at': func.now()},
            )
            .returning(Like.user_id, Like.film_id, Like.score, Like.created_at, Like.updated_at)
        )
        try:
            result = await self._session.execute(stmt)
            return dict(result.mappings().one())
        except IntegrityError as exc:
            await self._session.rollback()
            if _is_film_violation(exc):
                raise FilmNotFoundError(film_id) from exc
            raise

    async def delete(self, user_id: uuid.UUID, film_id: uuid.UUID) -> bool:
        stmt = (
            delete(Like)
            .where(Like.user_id == user_id, Like.film_id == film_id)
            .returning(Like.film_id)
        )
        result = await self._session.execute(stmt)
        return result.first() is not None

    async def list_by_user(
        self, user_id: uuid.UUID, limit: int, offset: int
    ) -> list[dict[str, Any]]:
        stmt = (
            select(Like.user_id, Like.film_id, Like.score, Like.created_at, Like.updated_at)
            .where(Like.user_id == user_id)
            .order_by(Like.created_at.desc(), Like.film_id)
            .limit(limit)
            .offset(offset)
        )
        result = await self._session.execute(stmt)
        return [dict(row) for row in result.mappings().all()]

    async def film_rating(self, film_id: uuid.UUID) -> dict[str, Any]:
        stmt = select(
            func.count().label('votes_count'),
            func.avg(Like.score).label('avg_score'),
            func.count().filter(Like.score == 10).label('likes_count'),
            func.count().filter(Like.score == 0).label('dislikes_count'),
        ).where(Like.film_id == film_id)
        result = await self._session.execute(stmt)
        return dict(result.mappings().one())


class ReviewsRepository:
    SORT_COLUMNS = {
        'created_at': Review.created_at,
        'likes_count': Review.likes_count,
        'author_score': Like.score,
    }

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def _base_select(self):
        """Рецензия + оценка автора (данные из смежной таблицы likes)."""
        return select(
            Review.id,
            Review.film_id,
            Review.user_id,
            Review.text,
            Review.likes_count,
            Review.dislikes_count,
            Review.created_at,
            Review.updated_at,
            Like.score.label('author_score'),
        ).outerjoin(Like, and_(Like.user_id == Review.user_id, Like.film_id == Review.film_id))

    async def create(self, user_id: uuid.UUID, film_id: uuid.UUID, text: str) -> dict[str, Any]:
        stmt = (
            pg_insert(Review)
            .values(user_id=user_id, film_id=film_id, text=text)
            .returning(Review.id)
        )
        try:
            result = await self._session.execute(stmt)
            review_id = result.scalar_one()
        except IntegrityError as exc:
            await self._session.rollback()
            if _is_film_violation(exc):
                raise FilmNotFoundError(film_id) from exc
            if REVIEW_UNIQUE_CONSTRAINT in _violation(exc):
                raise ReviewAlreadyExistsError(film_id) from exc
            raise
        row = await self.get(review_id)
        if row is None:  # pragma: no cover
            raise RuntimeError('Рецензия не найдена сразу после вставки')
        return row

    async def get(self, review_id: uuid.UUID) -> dict[str, Any] | None:
        result = await self._session.execute(self._base_select().where(Review.id == review_id))
        row = result.mappings().one_or_none()
        return dict(row) if row is not None else None

    async def list_by_film(
        self,
        film_id: uuid.UUID,
        sort: str,
        order: str,
        limit: int,
        offset: int,
    ) -> list[dict[str, Any]]:
        column = self.SORT_COLUMNS[sort]
        direction = column.desc() if order == 'desc' else column.asc()
        stmt = (
            self._base_select()
            .where(Review.film_id == film_id)
            .order_by(nullslast(direction), Review.id)
            .limit(limit)
            .offset(offset)
        )
        result = await self._session.execute(stmt)
        return [dict(row) for row in result.mappings().all()]

    async def count_by_film(self, film_id: uuid.UUID) -> int:
        stmt = select(func.count()).select_from(Review).where(Review.film_id == film_id)
        return int((await self._session.execute(stmt)).scalar_one())

    async def update_text(self, review_id: uuid.UUID, text: str) -> None:
        stmt = update(Review).where(Review.id == review_id).values(text=text, updated_at=func.now())
        await self._session.execute(stmt)

    async def delete(self, review_id: uuid.UUID) -> bool:
        stmt = delete(Review).where(Review.id == review_id).returning(Review.id)
        return (await self._session.execute(stmt)).first() is not None

    async def lock_review(self, review_id: uuid.UUID) -> uuid.UUID | None:
        """Блокировка строки рецензии: сериализует голоса и защищает счётчики."""
        stmt = select(Review.id).where(Review.id == review_id).with_for_update()
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_vote_for_update(self, review_id: uuid.UUID, user_id: uuid.UUID) -> int | None:
        stmt = (
            select(ReviewVote.value)
            .where(ReviewVote.review_id == review_id, ReviewVote.user_id == user_id)
            .with_for_update()
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def upsert_vote(self, review_id: uuid.UUID, user_id: uuid.UUID, value: int) -> None:
        stmt = (
            pg_insert(ReviewVote)
            .values(review_id=review_id, user_id=user_id, value=value)
            .on_conflict_do_update(index_elements=['review_id', 'user_id'], set_={'value': value})
        )
        await self._session.execute(stmt)

    async def delete_vote(self, review_id: uuid.UUID, user_id: uuid.UUID) -> None:
        stmt = delete(ReviewVote).where(
            ReviewVote.review_id == review_id, ReviewVote.user_id == user_id
        )
        await self._session.execute(stmt)

    async def apply_counters(
        self, review_id: uuid.UUID, delta_likes: int, delta_dislikes: int
    ) -> None:
        stmt = (
            update(Review)
            .where(Review.id == review_id)
            .values(
                likes_count=Review.likes_count + delta_likes,
                dislikes_count=Review.dislikes_count + delta_dislikes,
            )
        )
        await self._session.execute(stmt)


class BookmarksRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, user_id: uuid.UUID, film_id: uuid.UUID) -> dict[str, Any]:
        """Идемпотентно: DO UPDATE сохраняет прежний added_at и всегда возвращает строку.

        Вариант DO NOTHING + отдельный SELECT давал гонку: между командами
        конкурентный DELETE — и .one() бросал NoResultFound -> 503.
        """
        stmt = (
            pg_insert(Bookmark)
            .values(user_id=user_id, film_id=film_id)
            .on_conflict_do_update(
                index_elements=['user_id', 'film_id'],
                set_={'added_at': Bookmark.added_at},
            )
            .returning(Bookmark.user_id, Bookmark.film_id, Bookmark.added_at)
        )
        try:
            row = (await self._session.execute(stmt)).mappings().one()
            return dict(row)
        except IntegrityError as exc:
            await self._session.rollback()
            if _is_film_violation(exc):
                raise FilmNotFoundError(film_id) from exc
            raise

    async def delete(self, user_id: uuid.UUID, film_id: uuid.UUID) -> bool:
        stmt = (
            delete(Bookmark)
            .where(Bookmark.user_id == user_id, Bookmark.film_id == film_id)
            .returning(Bookmark.film_id)
        )
        return (await self._session.execute(stmt)).first() is not None

    async def list_by_user(
        self, user_id: uuid.UUID, limit: int, offset: int
    ) -> list[dict[str, Any]]:
        stmt = (
            select(Bookmark.user_id, Bookmark.film_id, Bookmark.added_at)
            .where(Bookmark.user_id == user_id)
            .order_by(Bookmark.added_at.desc(), Bookmark.film_id)
            .limit(limit)
            .offset(offset)
        )
        result = await self._session.execute(stmt)
        return [dict(row) for row in result.mappings().all()]

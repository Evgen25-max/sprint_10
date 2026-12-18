"""Схема UGC-контента.

user_id — ссылка на auth-service, целостность субъекта обеспечивает JWT.

film_id ссылается на ЛОКАЛЬНУЮ реплику справочника films. Это не источник
истины: таблицу наполняет ugc-content-sync из событий каталога (Kafka
catalog.films). При расхождении прав каталог. Благодаря FK внутри своей БД
ссылка на несуществующий фильм невозможна физически.

ЗАПРЕЩЕНО: TRUNCATE films и любые массовые удаления из неё — CASCADE
унесёт пользовательские лайки, рецензии и закладки. Консьюмер и сверка
делают только upsert и точечный delete по id.

Модуль НЕ импортирует core.config: имя схемы берётся из окружения напрямую,
чтобы миграции работали без прикладных переменных.

ВАЖНО: sqlalchemy.text импортируется как sa_text — в Review есть колонка
`text`, которая внутри тела класса перекрывает модульное имя.
"""

import os
import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    Text,
    UniqueConstraint,
)
from sqlalchemy import text as sa_text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base

SCHEMA = os.environ['UGC_CONTENT_SCHEMA']


class Film(Base):
    """Локальная проекция справочника фильмов: только идентификаторы.

    Названия, жанры и прочее принадлежат каталогу и здесь не дублируются.
    """

    __tablename__ = 'films'
    __table_args__ = ({'schema': SCHEMA},)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa_text('now()')
    )


class Like(Base):
    __tablename__ = 'likes'
    __table_args__ = (
        CheckConstraint('score BETWEEN 0 AND 10', name='ck_likes_score_range'),
        Index('ix_likes_film_score', 'film_id', 'score'),
        Index('ix_likes_user_created', 'user_id', sa_text('created_at DESC')),
        {'schema': SCHEMA},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    film_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f'{SCHEMA}.films.id', ondelete='CASCADE', name='fk_likes_film_id'),
        primary_key=True,
    )
    score: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa_text('now()')
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa_text('now()')
    )


class Review(Base):
    __tablename__ = 'reviews'
    __table_args__ = (
        UniqueConstraint('user_id', 'film_id', name='uq_reviews_user_film'),
        CheckConstraint(
            'likes_count >= 0 AND dislikes_count >= 0',
            name='ck_reviews_counters_non_negative',
        ),
        Index('ix_reviews_film_created', 'film_id', sa_text('created_at DESC')),
        Index('ix_reviews_film_likes', 'film_id', sa_text('likes_count DESC')),
        {'schema': SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sa_text('gen_random_uuid()')
    )
    film_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f'{SCHEMA}.films.id', ondelete='CASCADE', name='fk_reviews_film_id'),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    likes_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=sa_text('0')
    )
    dislikes_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=sa_text('0')
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa_text('now()')
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa_text('now()')
    )


class ReviewVote(Base):
    __tablename__ = 'review_votes'
    __table_args__ = (
        CheckConstraint('value IN (-1, 1)', name='ck_review_votes_value'),
        Index('ix_review_votes_user', 'user_id'),
        {'schema': SCHEMA},
    )

    review_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f'{SCHEMA}.reviews.id', ondelete='CASCADE', name='fk_votes_review_id'),
        primary_key=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    value: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa_text('now()')
    )


class Bookmark(Base):
    __tablename__ = 'bookmarks'
    __table_args__ = (
        Index('ix_bookmarks_user_added', 'user_id', sa_text('added_at DESC')),
        {'schema': SCHEMA},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    film_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f'{SCHEMA}.films.id', ondelete='CASCADE', name='fk_bookmarks_film_id'),
        primary_key=True,
    )
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa_text('now()')
    )

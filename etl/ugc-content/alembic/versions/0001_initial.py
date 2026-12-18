"""Базовая схема UGC-контента: likes, reviews, review_votes, bookmarks."""

import os
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = '0001'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = os.environ['UGC_CONTENT_SCHEMA']


def upgrade() -> None:
    op.create_table(
        'likes',
        sa.Column('user_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('film_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('score', sa.SmallInteger(), nullable=False),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.Column(
            'updated_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('user_id', 'film_id', name='likes_pkey'),
        sa.CheckConstraint('score BETWEEN 0 AND 10', name='ck_likes_score_range'),
        schema=SCHEMA,
    )
    op.create_index('ix_likes_film_score', 'likes', ['film_id', 'score'], schema=SCHEMA)
    op.create_index(
        'ix_likes_user_created',
        'likes',
        ['user_id', sa.text('created_at DESC')],
        schema=SCHEMA,
    )

    op.create_table(
        'reviews',
        sa.Column(
            'id',
            postgresql.UUID(as_uuid=True),
            server_default=sa.text('gen_random_uuid()'),
            nullable=False,
        ),
        sa.Column('film_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('user_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('likes_count', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('dislikes_count', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.Column(
            'updated_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('id', name='reviews_pkey'),
        sa.UniqueConstraint('user_id', 'film_id', name='uq_reviews_user_film'),
        sa.CheckConstraint(
            'likes_count >= 0 AND dislikes_count >= 0',
            name='ck_reviews_counters_non_negative',
        ),
        schema=SCHEMA,
    )
    op.create_index(
        'ix_reviews_film_created',
        'reviews',
        ['film_id', sa.text('created_at DESC')],
        schema=SCHEMA,
    )
    op.create_index(
        'ix_reviews_film_likes',
        'reviews',
        ['film_id', sa.text('likes_count DESC')],
        schema=SCHEMA,
    )

    op.create_table(
        'review_votes',
        sa.Column('review_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('user_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('value', sa.SmallInteger(), nullable=False),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('review_id', 'user_id', name='review_votes_pkey'),
        sa.ForeignKeyConstraint(
            ['review_id'],
            [f'{SCHEMA}.reviews.id'],
            name='fk_votes_review_id',
            ondelete='CASCADE',
        ),
        sa.CheckConstraint('value IN (-1, 1)', name='ck_review_votes_value'),
        schema=SCHEMA,
    )
    op.create_index('ix_review_votes_user', 'review_votes', ['user_id'], schema=SCHEMA)

    op.create_table(
        'bookmarks',
        sa.Column('user_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('film_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            'added_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False
        ),
        sa.PrimaryKeyConstraint('user_id', 'film_id', name='bookmarks_pkey'),
        schema=SCHEMA,
    )
    op.create_index(
        'ix_bookmarks_user_added',
        'bookmarks',
        ['user_id', sa.text('added_at DESC')],
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table('review_votes', schema=SCHEMA)
    op.drop_table('bookmarks', schema=SCHEMA)
    op.drop_table('reviews', schema=SCHEMA)
    op.drop_table('likes', schema=SCHEMA)

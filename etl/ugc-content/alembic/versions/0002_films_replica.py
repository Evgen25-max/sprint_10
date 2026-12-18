"""Локальная реплика справочника фильмов + FK из UGC-таблиц.

FK добавляются как NOT VALID: новые записи проверяются сразу, существующие
строки не блокируют миграцию.

ON DELETE CASCADE: удаление фильма из реплики убирает его лайки/рецензии/
закладки. Поэтому TRUNCATE films и массовые DELETE запрещены — только
точечное удаление через функцию delete_film().
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = '0002'
down_revision: str | None = '0001'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = os.environ['UGC_CONTENT_SCHEMA']

FKS = (
    ('likes', 'fk_likes_film_id'),
    ('reviews', 'fk_reviews_film_id'),
    ('bookmarks', 'fk_bookmarks_film_id'),
)


def upgrade() -> None:
    # 1. Создаём таблицу films
    op.create_table(
        'films',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            'synced_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('id', name='films_pkey'),
        schema=SCHEMA,
    )

    # 2. Добавляем FK (NOT VALID)
    for table, name in FKS:
        op.execute(
            f'ALTER TABLE "{SCHEMA}".{table} '
            f'ADD CONSTRAINT {name} FOREIGN KEY (film_id) '
            f'REFERENCES "{SCHEMA}".films (id) ON DELETE CASCADE NOT VALID'
        )

    # 3. Запрет TRUNCATE (опционально — FK уже защищает)
    op.execute(f"""
        CREATE OR REPLACE FUNCTION {SCHEMA}.films_forbid_truncate()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'TRUNCATE {SCHEMA}.films запрещён:
            CASCADE унесёт пользовательские UGC-данные. '
            'Используйте точечный DELETE через функцию delete_film()';
        END;
        $$ LANGUAGE plpgsql;
    """)
    op.execute(f"""
        CREATE TRIGGER trg_films_no_truncate
        BEFORE TRUNCATE ON {SCHEMA}.films
        FOR EACH STATEMENT EXECUTE FUNCTION {SCHEMA}.films_forbid_truncate();
    """)

    # 4. Функция для точечного удаления фильма
    op.execute(f"""
        CREATE OR REPLACE FUNCTION {SCHEMA}.delete_film(p_film_id uuid)
        RETURNS void AS $$
        BEGIN
            DELETE FROM {SCHEMA}.films WHERE id = p_film_id;
        END;
        $$ LANGUAGE plpgsql SECURITY DEFINER;
    """)


def downgrade() -> None:
    # 1. Удаляем FK
    for table, name in FKS:
        op.execute(f'ALTER TABLE "{SCHEMA}".{table} DROP CONSTRAINT IF EXISTS {name}')

    # 2. Удаляем таблицу
    op.drop_table('films', schema=SCHEMA)

    # 3. Удаляем триггер и функции
    op.execute(f'DROP TRIGGER IF EXISTS trg_films_no_truncate ON {SCHEMA}.films;')
    op.execute(f'DROP FUNCTION IF EXISTS {SCHEMA}.films_forbid_truncate();')
    op.execute(f'DROP FUNCTION IF EXISTS {SCHEMA}.delete_film(uuid);')

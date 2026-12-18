
"""Интеграция с сервисом уведомлений.

1. Таблица auth.user_outbox — transactional outbox для событий пользователей.
   Строку пишет signup в ТОЙ ЖЕ транзакции, что и создание пользователя.
   Relay публикует в Kafka auth.users с publisher confirms.

2. Право notification.manage — для админских ручек сервиса уведомлений
   (создание кампаний, шаблонов). Привязывается к роли admin.

3. Частичный индекс ix_user_outbox_pending — только неотправленные строки,
   размер индекса не растёт вместе с журналом.
"""
import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0004'
down_revision: str | None = '0003'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AUTH_SCHEMA = os.environ.get('POSTGRES_AUTH_SCHEMA', 'auth')


def upgrade() -> None:
    # --- 1. Outbox событий пользователей ---
    op.create_table(
        'user_outbox',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('user_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('event_type', sa.String(32), nullable=False),
        sa.Column('payload', postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('attempts', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('id', name='user_outbox_pkey'),
        sa.CheckConstraint(
            "event_type IN ('user.registered', 'user.deleted', 'user.updated')",
            name='ck_user_outbox_event_type',
        ),
        schema=AUTH_SCHEMA,
    )
    op.create_index(
        'ix_user_outbox_pending', 'user_outbox', ['id'],
        postgresql_where=sa.text('published_at IS NULL'),
        schema=AUTH_SCHEMA,
    )

    # --- 2. Право notification.manage ---
    op.execute(f"""
        INSERT INTO "{AUTH_SCHEMA}".permissions (codename, name)
        VALUES ('notification.manage', 'Управление уведомлениями')
        ON CONFLICT (codename) DO NOTHING
    """)

    # Привязываем к роли admin
    op.execute(f"""
        INSERT INTO "{AUTH_SCHEMA}".role_permissions (role_id, permission_id)
        SELECT r.id, p.id
        FROM "{AUTH_SCHEMA}".roles r
        JOIN "{AUTH_SCHEMA}".permissions p ON p.codename = 'notification.manage'
        WHERE r.name = 'admin'
        ON CONFLICT DO NOTHING
    """)


def downgrade() -> None:
    # Убираем привязку права к роли admin
    op.execute(f"""
        DELETE FROM "{AUTH_SCHEMA}".role_permissions
        WHERE role_id IN (SELECT id FROM "{AUTH_SCHEMA}".roles WHERE name = 'admin')
        AND permission_id IN (SELECT id FROM "{AUTH_SCHEMA}".permissions WHERE codename = 'notification.manage')
    """)

    # Удаляем право
    op.execute(f"""
        DELETE FROM "{AUTH_SCHEMA}".permissions WHERE codename = 'notification.manage'
    """)

    op.drop_index('ix_user_outbox_pending', table_name='user_outbox', schema=AUTH_SCHEMA)
    op.drop_table('user_outbox', schema=AUTH_SCHEMA)
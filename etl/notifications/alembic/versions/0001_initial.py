"""Базовая схема уведомлений: inbox, templates, campaigns, notifications,
deliveries, outbox.

Порядок создания соблюдает FK: campaigns -> notifications -> deliveries.
Частичные индексы создают «рабочие» подмножества (неотправленное, непрочитанное),
их размер не растёт вместе с журналом.
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = '0001'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = os.environ['NOTIFICATIONS_SCHEMA']

CHANNELS = "'email', 'sms', 'push'"


def upgrade() -> None:
    # --- 1. Шаблоны -------------------------------------------------------
    op.create_table(
        'templates',
        sa.Column(
            'id',
            postgresql.UUID(as_uuid=True),
            server_default=sa.text('gen_random_uuid()'),
            nullable=False,
        ),
        sa.Column('code', sa.String(64), nullable=False),
        sa.Column('channel', sa.String(8), nullable=False),
        sa.Column('locale', sa.String(8), server_default=sa.text("'ru'"), nullable=False),
        sa.Column('version', sa.Integer(), server_default=sa.text('1'), nullable=False),
        sa.Column('subject', sa.String(255), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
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
        sa.PrimaryKeyConstraint('id', name='templates_pkey'),
        sa.UniqueConstraint(
            'code', 'channel', 'locale', 'version', name='uq_templates_code_channel_locale_version'
        ),
        sa.CheckConstraint(f'channel IN ({CHANNELS})', name='ck_templates_channel'),
        sa.CheckConstraint('version >= 1', name='ck_templates_version'),
        schema=SCHEMA,
    )
    # Ровно одна активная версия шаблона на (code, channel, locale).
    op.create_index(
        'uq_templates_active',
        'templates',
        ['code', 'channel', 'locale'],
        unique=True,
        postgresql_where=sa.text('is_active'),
        schema=SCHEMA,
    )

    # --- 2. Кампании массовой рассылки ------------------------------------
    op.create_table(
        'campaigns',
        sa.Column(
            'id',
            postgresql.UUID(as_uuid=True),
            server_default=sa.text('gen_random_uuid()'),
            nullable=False,
        ),
        sa.Column('name', sa.String(128), nullable=False),
        sa.Column('template_code', sa.String(64), nullable=False),
        sa.Column('channel', sa.String(8), nullable=False),
        sa.Column('locale', sa.String(8), server_default=sa.text("'ru'"), nullable=False),
        sa.Column(
            'context', postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        sa.Column(
            'audience_filter',
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column('batch_size', sa.Integer(), server_default=sa.text('500'), nullable=False),
        sa.Column('status', sa.String(16), server_default=sa.text("'pending'"), nullable=False),
        sa.Column('cursor_after', postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column('recipients_created', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('pages_done', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('created_by', postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_error', sa.Text(), nullable=True),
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
        sa.PrimaryKeyConstraint('id', name='campaigns_pkey'),
        sa.CheckConstraint(f'channel IN ({CHANNELS})', name='ck_campaigns_channel'),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed', 'cancelled')",
            name='ck_campaigns_status',
        ),
        sa.CheckConstraint('batch_size BETWEEN 1 AND 5000', name='ck_campaigns_batch_size'),
        schema=SCHEMA,
    )
    op.create_index(
        'ix_campaigns_status_created', 'campaigns', ['status', 'created_at'], schema=SCHEMA
    )

    # --- 3. Уведомления (они же история в ЛК) -----------------------------
    op.create_table(
        'notifications',
        sa.Column(
            'id',
            postgresql.UUID(as_uuid=True),
            server_default=sa.text('gen_random_uuid()'),
            nullable=False,
        ),
        sa.Column('user_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('channel', sa.String(8), nullable=False),
        sa.Column('category', sa.String(32), nullable=False),
        sa.Column('template_code', sa.String(64), nullable=True),
        sa.Column('subject', sa.String(255), server_default=sa.text("''"), nullable=False),
        sa.Column('body', sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column('status', sa.String(20), server_default=sa.text("'pending'"), nullable=False),
        sa.Column('idempotency_key', sa.String(255), nullable=False),
        sa.Column('campaign_id', postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            'context', postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        sa.Column('attempts', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('read_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('sent_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_error', sa.Text(), nullable=True),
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
        sa.PrimaryKeyConstraint('id', name='notifications_pkey'),
        sa.UniqueConstraint('idempotency_key', name='uq_notifications_idempotency_key'),
        sa.ForeignKeyConstraint(
            ['campaign_id'],
            [f'{SCHEMA}.campaigns.id'],
            name='fk_notifications_campaign',
            ondelete='SET NULL',
        ),
        sa.CheckConstraint(f'channel IN ({CHANNELS})', name='ck_notifications_channel'),
        sa.CheckConstraint(
            "status IN ('pending', 'sending', 'sent', 'failed', "
            "'skipped_no_contact', 'cancelled')",
            name='ck_notifications_status',
        ),
        sa.CheckConstraint('attempts >= 0', name='ck_notifications_attempts'),
        schema=SCHEMA,
    )
    op.create_index(
        'ix_notifications_user_created',
        'notifications',
        ['user_id', sa.text('created_at DESC')],
        schema=SCHEMA,
    )
    op.create_index('ix_notifications_campaign', 'notifications', ['campaign_id'], schema=SCHEMA)
    op.create_index(
        'ix_notifications_unread',
        'notifications',
        ['user_id'],
        postgresql_where=sa.text("read_at IS NULL AND status = 'sent'"),
        schema=SCHEMA,
    )
    op.create_index(
        'ix_notifications_pending',
        'notifications',
        ['created_at'],
        postgresql_where=sa.text("status IN ('pending', 'sending')"),
        schema=SCHEMA,
    )

    # --- 4. Журнал попыток доставки ---------------------------------------
    op.create_table(
        'deliveries',
        sa.Column(
            'id',
            postgresql.UUID(as_uuid=True),
            server_default=sa.text('gen_random_uuid()'),
            nullable=False,
        ),
        sa.Column('notification_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('attempt', sa.Integer(), nullable=False),
        sa.Column('channel', sa.String(8), nullable=False),
        sa.Column('provider', sa.String(32), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('provider_message_id', sa.String(255), nullable=True),
        sa.Column('duration_ms', sa.Integer(), nullable=True),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('id', name='deliveries_pkey'),
        sa.UniqueConstraint(
            'notification_id', 'attempt', name='uq_deliveries_notification_attempt'
        ),
        sa.ForeignKeyConstraint(
            ['notification_id'],
            [f'{SCHEMA}.notifications.id'],
            name='fk_deliveries_notification',
            ondelete='CASCADE',
        ),
        sa.CheckConstraint(f'channel IN ({CHANNELS})', name='ck_deliveries_channel'),
        sa.CheckConstraint("status IN ('sent', 'failed', 'skipped')", name='ck_deliveries_status'),
        sa.CheckConstraint('attempt >= 1', name='ck_deliveries_attempt'),
        schema=SCHEMA,
    )
    op.create_index('ix_deliveries_notification', 'deliveries', ['notification_id'], schema=SCHEMA)

    # --- 5. Входящие события (дедуп) --------------------------------------
    op.create_table(
        'inbox_events',
        sa.Column('source', sa.String(32), nullable=False),
        sa.Column('event_key', sa.String(64), nullable=False),
        sa.Column('event_type', sa.String(32), nullable=False),
        sa.Column('payload', postgresql.JSONB(), nullable=False),
        sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('status', sa.String(16), server_default=sa.text("'received'"), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column(
            'received_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.Column('processed_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('source', 'event_key', name='inbox_events_pkey'),
        sa.CheckConstraint(
            "status IN ('received', 'processed', 'ignored', 'failed')", name='ck_inbox_status'
        ),
        schema=SCHEMA,
    )
    op.create_index(
        'ix_inbox_unprocessed',
        'inbox_events',
        ['received_at'],
        postgresql_where=sa.text("status <> 'processed'"),
        schema=SCHEMA,
    )

    # --- 6. Outbox задач в RabbitMQ ---------------------------------------
    op.create_table(
        'outbox',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('task_type', sa.String(16), nullable=False),
        sa.Column('routing_key', sa.String(64), nullable=False),
        sa.Column('payload', postgresql.JSONB(), nullable=False),
        sa.Column(
            'headers', postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        sa.Column('attempts', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id', name='outbox_pkey'),
        sa.CheckConstraint("task_type IN ('fanout', 'deliver')", name='ck_outbox_task_type'),
        sa.CheckConstraint('attempts >= 0', name='ck_outbox_attempts'),
        schema=SCHEMA,
    )
    op.create_index(
        'ix_outbox_pending',
        'outbox',
        ['id'],
        postgresql_where=sa.text('published_at IS NULL'),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table('outbox', schema=SCHEMA)
    op.drop_table('inbox_events', schema=SCHEMA)
    op.drop_table('deliveries', schema=SCHEMA)
    op.drop_table('notifications', schema=SCHEMA)
    op.drop_table('campaigns', schema=SCHEMA)
    op.drop_table('templates', schema=SCHEMA)

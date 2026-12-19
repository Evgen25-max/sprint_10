"""Локаль уведомления: одиночные письма больше не теряют язык запроса.

Ревью №3: Колонка заполняется на приёме (API/мост/нарезка), воркер читает её.
Существующие строки получают 'ru' через server_default.
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = '0003'
down_revision: str | None = '0002'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = os.environ['NOTIFICATIONS_SCHEMA']


def upgrade() -> None:
    op.add_column(
        'notifications',
        sa.Column(
            'locale',
            sa.String(8),
            nullable=False,
            server_default=sa.text("'ru'"),
        ),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column('notifications', 'locale', schema=SCHEMA)

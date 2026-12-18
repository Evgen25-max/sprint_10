"""Системные шаблоны.

Идемпотентно (ON CONFLICT DO NOTHING): повторный прогон не плодит версии.
Переменные first_name/last_name воркер гарантирует всегда (подставляет
'зритель', если auth-service их не вернул), film_* — только для new_film.
Текст передаём bindparam'ами: в шаблонах есть кавычки и фигурные скобки.
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = '0002'
down_revision: str | None = '0001'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = os.environ['NOTIFICATIONS_SCHEMA']

WELCOME_BODY = """Здравствуйте, {{ first_name }} {{ last_name }}!

Ваш аккаунт в онлайн-кинотеатре создан. Теперь доступны фильмы, оценки,
рецензии и закладки.

Приятного просмотра!
"""

NEW_FILM_BODY = """Здравствуйте, {{ first_name }}!

В каталоге новинка: «{{ film_title }}».
Рейтинг: {{ film_rating }}.

Откройте каталог, чтобы посмотреть описание и трейлер.
"""

NEW_FILM_PUSH_BODY = 'Новинка в каталоге: «{{ film_title }}» ({{ film_rating }})'

TEMPLATES = (
    ('welcome', 'email', 'Добро пожаловать, {{ first_name }}!', WELCOME_BODY),
    ('new_film', 'email', 'Новинка: {{ film_title }}', NEW_FILM_BODY),
    ('new_film', 'push', 'Новый фильм', NEW_FILM_PUSH_BODY),
)


def upgrade() -> None:
    stmt = sa.text(
        f'INSERT INTO "{SCHEMA}".templates (code, channel, locale, version, subject, body) '
        'VALUES (:code, :channel, :locale, 1, :subject, :body) '
        'ON CONFLICT (code, channel, locale, version) DO NOTHING'
    )
    for code, channel, subject, body in TEMPLATES:
        op.execute(
            stmt.bindparams(
                sa.bindparam('code', code),
                sa.bindparam('channel', channel),
                sa.bindparam('locale', 'ru'),
                sa.bindparam('subject', subject),
                sa.bindparam('body', body),
            )
        )


def downgrade() -> None:
    for code, channel, _, _ in TEMPLATES:
        op.execute(
            sa.text(
                f'DELETE FROM "{SCHEMA}".templates '
                'WHERE code = :code AND channel = :channel AND locale = :locale AND version = 1'
            ).bindparams(
                sa.bindparam('code', code),
                sa.bindparam('channel', channel),
                sa.bindparam('locale', 'ru'),
            )
        )

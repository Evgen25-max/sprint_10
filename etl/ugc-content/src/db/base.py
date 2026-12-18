"""Декларативная база ORM. Без зависимостей от конфига и engine.

Нужна, чтобы Alembic импортировал метаданные моделей, не поднимая
прикладной Settings (JWT, Redis, app-креды) и не создавая пул соединений.
"""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Базовый класс моделей."""

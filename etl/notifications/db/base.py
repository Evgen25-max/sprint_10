"""Декларативная база ORM без зависимостей от конфига и engine."""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Базовый класс моделей сервиса уведомлений."""

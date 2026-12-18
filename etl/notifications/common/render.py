"""Рендер шаблонов в изолированной среде Jinja2.

SandboxedEnvironment: шаблон задаёт администратор через API, но исполнение
произвольного кода (доступ к __class__, os и т.п.) недопустимо даже для админа.
StrictUndefined: опечатка в переменной — ошибка, а не пустая строка в письме
(«Здравствуйте, !» хуже, чем явный отказ и DLQ).

autoescape=False: письма plain-text. Для HTML-шаблонов включать автоэкранирование
нужно будет отдельным окружением, иначе получим двойное экранирование в тексте.
"""

from __future__ import annotations

from typing import Any

from jinja2 import StrictUndefined, TemplateError, meta
from jinja2.sandbox import SandboxedEnvironment

from common.errors import TemplateRenderError

_env = SandboxedEnvironment(
    undefined=StrictUndefined,
    autoescape=False,
    keep_trailing_newline=True,
)


def validate_template(text: str, *, field: str = 'body') -> None:
    """Синтаксическая проверка на этапе создания шаблона (API → 422)."""
    try:
        _env.parse(text)
    except TemplateError as exc:
        raise TemplateRenderError(f'{field}: {exc}') from exc


def template_variables(text: str) -> set[str]:
    """Какие переменные нужны шаблону — для подсказок автору и тестов."""
    return meta.find_undeclared_variables(_env.parse(text))


def render(text: str, context: dict[str, Any]) -> str:
    """Ошибка рендера — PermanentError: повтор не изменит результат."""
    try:
        return _env.from_string(text).render(**context)
    except TemplateError as exc:
        raise TemplateRenderError(str(exc)) from exc

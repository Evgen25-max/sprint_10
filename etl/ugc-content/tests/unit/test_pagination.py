"""Правила пагинации описаны один раз — проверяем их прямо в зависимости."""

import inspect

from api.pagination import PaginationParams


def _default(name: str):
    return inspect.signature(PaginationParams.__init__).parameters[name].default


def test_offset_and_limit():
    p = PaginationParams(page=3, page_size=20)
    assert p.offset == 40
    assert p.limit == 20


def test_first_page_offset_is_zero():
    assert PaginationParams(page=1, page_size=100).offset == 0


def test_defaults():
    assert _default('page').default == 1
    assert _default('page_size').default == 20


def test_bounds():
    page = _default('page')
    page_size = _default('page_size')
    constraints = {type(item).__name__: item for item in page_size.metadata}
    assert page.metadata[0].ge == 1
    assert constraints['Ge'].ge == 1
    assert constraints['Le'].le == 100


def test_descriptions_present():
    assert _default('page').description
    assert _default('page_size').description

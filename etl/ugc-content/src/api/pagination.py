"""Единые правила пагинации для всех списков UGC."""

from fastapi import Query


class PaginationParams:
    def __init__(
        self,
        page: int = Query(1, ge=1, description='Номер страницы, начиная с 1'),
        page_size: int = Query(20, ge=1, le=100, description='Элементов на странице (1..100)'),
    ) -> None:
        self.page = page
        self.page_size = page_size

    @property
    def limit(self) -> int:
        return self.page_size

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size

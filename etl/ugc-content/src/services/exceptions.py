from uuid import UUID


class UGCError(Exception):
    """Базовая ошибка домена."""


class FilmNotFoundError(UGCError):
    """Фильма нет в локальной реплике справочника (FK films.id)."""

    def __init__(self, film_id: UUID) -> None:
        self.film_id = film_id
        super().__init__(f'Фильм {film_id} не найден в каталоге')


class LikeNotFoundError(UGCError):
    def __init__(self, film_id: UUID) -> None:
        super().__init__(f'Лайк фильма {film_id} не найден')


class BookmarkNotFoundError(UGCError):
    def __init__(self, film_id: UUID) -> None:
        super().__init__(f'Закладка фильма {film_id} не найдена')


class ReviewNotFoundError(UGCError):
    def __init__(self, review_id: UUID) -> None:
        super().__init__(f'Рецензия {review_id} не найдена')


class ReviewAlreadyExistsError(UGCError):
    def __init__(self, film_id: UUID) -> None:
        super().__init__(f'Рецензия на фильм {film_id} уже существует')


class ReviewVoteNotFoundError(UGCError):
    def __init__(self, review_id: UUID) -> None:
        super().__init__(f'Голос за рецензию {review_id} не найден')


class ForbiddenError(UGCError):
    def __init__(self) -> None:
        super().__init__('Можно изменять только свои объекты')


class InvalidVoteError(UGCError):
    def __init__(self) -> None:
        super().__init__('value должен быть -1 или 1')

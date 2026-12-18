"""Чистая логика переходов голоса. Не зависит от БД — покрывается unit-тестами."""

ALLOWED_VOTE_VALUES = (-1, 1)


def validate_vote_value(value: int) -> None:
    if value not in ALLOWED_VOTE_VALUES:
        raise ValueError('value должен быть -1 или 1')


def vote_delta(old: int | None, new: int | None) -> tuple[int, int]:
    """Дельта счётчиков (likes_count, dislikes_count) при переходе old -> new."""
    if old == new:
        return (0, 0)
    delta_likes = (1 if new == 1 else 0) - (1 if old == 1 else 0)
    delta_dislikes = (1 if new == -1 else 0) - (1 if old == -1 else 0)
    return (delta_likes, delta_dislikes)

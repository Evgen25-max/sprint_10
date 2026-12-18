import pytest

from services.votes import validate_vote_value, vote_delta


@pytest.mark.parametrize(
    ('old', 'new', 'expected'),
    [
        (None, 1, (1, 0)),
        (None, -1, (0, 1)),
        (1, 1, (0, 0)),
        (-1, -1, (0, 0)),
        (1, -1, (-1, 1)),
        (-1, 1, (1, -1)),
        (1, None, (-1, 0)),
        (-1, None, (0, -1)),
        (None, None, (0, 0)),
    ],
)
def test_vote_delta(old, new, expected):
    assert vote_delta(old, new) == expected


@pytest.mark.parametrize('value', [-1, 1])
def test_validate_vote_value_ok(value):
    validate_vote_value(value)


@pytest.mark.parametrize('value', [0, 2, -2, 10])
def test_validate_vote_value_bad(value):
    with pytest.raises(ValueError):
        validate_vote_value(value)

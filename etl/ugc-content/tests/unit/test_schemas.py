import pytest
from pydantic import ValidationError

from models.schemas import LikeUpsert, ReviewCreate, ReviewSort, VoteIn


@pytest.mark.parametrize('score', [0, 5, 10])
def test_like_score_ok(score):
    assert LikeUpsert(score=score).score == score


@pytest.mark.parametrize('score', [-1, 11])
def test_like_score_bad(score):
    with pytest.raises(ValidationError):
        LikeUpsert(score=score)


def test_like_extra_field_forbidden():
    with pytest.raises(ValidationError):
        LikeUpsert(score=5, user_id='someone')


def test_review_text_stripped():
    assert ReviewCreate(text='  текст  ').text == 'текст'


def test_review_empty_text_rejected():
    with pytest.raises(ValidationError):
        ReviewCreate(text='   ')


def test_vote_extra_field_forbidden():
    with pytest.raises(ValidationError):
        VoteIn(value=1, review_id='x')


def test_sort_whitelist():
    assert {s.value for s in ReviewSort} == {'created_at', 'likes_count', 'author_score'}

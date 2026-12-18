from datetime import datetime
from enum import Enum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class LikeUpsert(BaseModel):
    model_config = ConfigDict(extra='forbid')
    score: int = Field(..., ge=0, le=10, description='0 — дизлайк, 10 — лайк')


class LikeOut(BaseModel):
    user_id: UUID
    film_id: UUID
    score: int
    created_at: datetime
    updated_at: datetime


class FilmRatingOut(BaseModel):
    film_id: UUID
    avg_score: float | None = None
    votes_count: int = 0
    likes_count: int = 0
    dislikes_count: int = 0


class BookmarkOut(BaseModel):
    user_id: UUID
    film_id: UUID
    added_at: datetime


class ReviewCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    text: str = Field(..., min_length=1, max_length=10000)


class ReviewUpdate(ReviewCreate):
    pass


class ReviewOut(BaseModel):
    id: UUID
    film_id: UUID
    user_id: UUID
    text: str
    likes_count: int
    dislikes_count: int
    created_at: datetime
    updated_at: datetime
    author_score: int | None = None


class ReviewPageOut(BaseModel):
    items: list[ReviewOut]
    total: int
    page: int
    page_size: int


class VoteIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    value: int = Field(..., description='-1 — дизлайк, 1 — лайк')


class ReviewSort(str, Enum):
    created_at = 'created_at'
    likes_count = 'likes_count'
    author_score = 'author_score'


class SortOrder(str, Enum):
    asc = 'asc'
    desc = 'desc'

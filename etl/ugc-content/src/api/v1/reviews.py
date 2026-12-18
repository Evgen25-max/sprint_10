from uuid import UUID

from fastapi import APIRouter, Depends, Query, status

from api.deps import get_ugc_service
from api.pagination import PaginationParams
from core.auth import AuthUser, require_user
from models.schemas import (
    ReviewCreate,
    ReviewOut,
    ReviewPageOut,
    ReviewSort,
    ReviewUpdate,
    SortOrder,
    VoteIn,
)
from services.ugc import UGCService

router = APIRouter(tags=['Reviews'])


@router.post(
    '/films/{film_id}/reviews',
    response_model=ReviewOut,
    status_code=status.HTTP_201_CREATED,
    summary='Добавить рецензию',
)
async def create_review(
    film_id: UUID,
    body: ReviewCreate,
    user: AuthUser = Depends(require_user),
    service: UGCService = Depends(get_ugc_service),
) -> ReviewOut:
    return await service.create_review(user.user_id, film_id, body.text)


@router.get(
    '/films/{film_id}/reviews',
    response_model=ReviewPageOut,
    summary='Список рецензий с сортировкой (публично)',
)
async def list_reviews(
    film_id: UUID,
    sort: ReviewSort = Query(ReviewSort.created_at),
    order: SortOrder = Query(SortOrder.desc),
    pagination: PaginationParams = Depends(),
    service: UGCService = Depends(get_ugc_service),
) -> ReviewPageOut:
    return await service.list_reviews(
        film_id, sort.value, order.value, pagination.page, pagination.page_size
    )


@router.patch('/reviews/{review_id}', response_model=ReviewOut, summary='Изменить рецензию')
async def update_review(
    review_id: UUID,
    body: ReviewUpdate,
    user: AuthUser = Depends(require_user),
    service: UGCService = Depends(get_ugc_service),
) -> ReviewOut:
    return await service.update_review(user, review_id, body.text)


@router.delete(
    '/reviews/{review_id}', status_code=status.HTTP_204_NO_CONTENT, summary='Удалить рецензию'
)
async def delete_review(
    review_id: UUID,
    user: AuthUser = Depends(require_user),
    service: UGCService = Depends(get_ugc_service),
) -> None:
    await service.delete_review(user, review_id)


@router.post('/reviews/{review_id}/vote', response_model=ReviewOut, summary='Лайк/дизлайк рецензии')
async def vote_review(
    review_id: UUID,
    body: VoteIn,
    user: AuthUser = Depends(require_user),
    service: UGCService = Depends(get_ugc_service),
) -> ReviewOut:
    return await service.vote_review(user.user_id, review_id, body.value)


@router.delete('/reviews/{review_id}/vote', response_model=ReviewOut, summary='Снять голос')
async def unvote_review(
    review_id: UUID,
    user: AuthUser = Depends(require_user),
    service: UGCService = Depends(get_ugc_service),
) -> ReviewOut:
    return await service.unvote_review(user.user_id, review_id)

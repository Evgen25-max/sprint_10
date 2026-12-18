from uuid import UUID

from fastapi import APIRouter, Depends, status

from api.deps import get_ugc_service
from api.pagination import PaginationParams
from core.auth import AuthUser, require_user
from models.schemas import BookmarkOut
from services.ugc import UGCService

router = APIRouter(tags=['Bookmarks'])


@router.put('/bookmarks/{film_id}', response_model=BookmarkOut, summary='Добавить в закладки')
async def add_bookmark(
    film_id: UUID,
    user: AuthUser = Depends(require_user),
    service: UGCService = Depends(get_ugc_service),
) -> BookmarkOut:
    return await service.add_bookmark(user.user_id, film_id)


@router.delete(
    '/bookmarks/{film_id}',
    status_code=status.HTTP_204_NO_CONTENT,
    summary='Удалить из закладок',
)
async def delete_bookmark(
    film_id: UUID,
    user: AuthUser = Depends(require_user),
    service: UGCService = Depends(get_ugc_service),
) -> None:
    await service.delete_bookmark(user.user_id, film_id)


@router.get('/bookmarks/me', response_model=list[BookmarkOut], summary='Мои закладки')
async def my_bookmarks(
    pagination: PaginationParams = Depends(),
    user: AuthUser = Depends(require_user),
    service: UGCService = Depends(get_ugc_service),
) -> list[BookmarkOut]:
    return await service.list_bookmarks(user.user_id, pagination.page, pagination.page_size)

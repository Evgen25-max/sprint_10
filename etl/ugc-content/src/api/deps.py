from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from db.postgres import get_session
from services.ugc import UGCService


def get_ugc_service(session: AsyncSession = Depends(get_session)) -> UGCService:
    return UGCService(session)

from fastapi import APIRouter, Depends, status

from api.auth import AuthUser, service_or_admin
from api.deps import get_service, verify_internal_key
from api.schemas import AcceptedOut, DomainEventIn, EventAcceptedOut, FreeFormEventIn
from api.services import NotificationService
from common.contracts import DomainEvent

router = APIRouter(tags=['Events'])


@router.post(
    '/events',
    response_model=AcceptedOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary='Свободный формат: уведомление одному пользователю',
)
async def send_event(
    body: FreeFormEventIn,
    actor: AuthUser | None = Depends(service_or_admin),
    service: NotificationService = Depends(get_service),
) -> AcceptedOut:
    """202: заявка сохранена и поставлена в outbox. Отправка асинхронна."""
    return await service.send_free_form(body)


@router.post(
    '/internal/events',
    response_model=EventAcceptedOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_internal_key)],
    summary='Фиксированное доменное событие от другого сервиса',
)
async def accept_domain_event(
    body: DomainEventIn,
    service: NotificationService = Depends(get_service),
) -> EventAcceptedOut:
    """Тот же обработчик, что у Kafka-моста: HTTP — резервный путь доставки факта."""
    from datetime import datetime, timezone

    event = DomainEvent(
        source=body.source,
        event_key=body.event_key,
        event_type=body.event_type,
        occurred_at=body.occurred_at or datetime.now(timezone.utc),
        payload=body.payload,
    )
    return await service.accept_event(event)

"""Доменные ошибки и главное правило воркера: ретраить или сразу в DLQ."""

from __future__ import annotations


class NotificationsError(Exception):
    """Базовая ошибка домена."""


class TransientError(NotificationsError):
    """Временный сбой: задачу нужно повторить с задержкой."""


class PermanentError(NotificationsError):
    """Безнадёжная задача: сразу в DLQ, без ретраев."""


# --- Ошибки данных: повтор бессмысленен -------------------------------------


class InvalidTaskError(PermanentError):
    """Тело задачи не прошло контракт (poison message)."""


class TemplateNotFoundError(PermanentError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f'Шаблон {code} не найден')


class TemplateRenderError(PermanentError):
    """Шаблон не рендерится: синтаксис или нехватка переменных контекста."""


class RecipientNotFoundError(PermanentError):
    """auth-service ответил 404: пользователь удалён/объединён."""


class ContactMissingError(PermanentError):
    """У пользователя нет контакта для канала (email/телефон).

    Это НЕ сбой доставки: статус notification = skipped_no_contact.
    Отдельный класс нужен, чтобы воркер не считал такое письмо ошибкой.
    """

    def __init__(self, channel: str) -> None:
        self.channel = channel
        super().__init__(f'Нет контакта для канала {channel}')


class ProviderRejectedError(PermanentError):
    """Провайдер отверг письмо безвозвратно: 5xx нет, адрес невалиден."""


class CampaignNotFoundError(PermanentError):
    def __init__(self, campaign_id: str) -> None:
        super().__init__(f'Кампания {campaign_id} не найдена')


# --- Ошибки среды: повтор оправдан ------------------------------------------


class AuthUnavailableError(TransientError):
    """auth-service недоступен/5xx — контакты получим позже."""


class ProviderUnavailableError(TransientError):
    """SMTP/шлюз недоступен, таймаут, 4xx временный."""


class StorageUnavailableError(TransientError):
    """PostgreSQL недоступен."""


class BrokerUnavailableError(TransientError):
    """RabbitMQ не подтвердил публикацию."""


# --- Ошибки API: маппятся в HTTP-коды ---------------------------------------


class ApiError(NotificationsError):
    status_code = 400


class NotFoundError(ApiError):
    status_code = 404


class ConflictError(ApiError):
    status_code = 409


class ForbiddenError(ApiError):
    status_code = 403


def is_retryable(exc: BaseException) -> bool:
    """Единая точка решения для воркера.

    Неизвестное исключение считаем временным: лучше лишний повтор и DLQ
    по исчерпании попыток, чем молча потерять письмо из-за новой ошибки.
    """
    if isinstance(exc, PermanentError):
        return False
    return True

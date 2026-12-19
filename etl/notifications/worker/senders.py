"""Адаптеры отправки.

stub — пишет факт отправки в лог (получатель маскируется) и возвращает успех.
smtp — реальная отправка через stdlib smtplib в asyncio.to_thread: блокирующий
вызов не занимает event loop, новых зависимостей не появляется.
Переключение — одна переменная EMAIL_BACKEND. Интерфейс адаптера не меняется,
поэтому воркер и тесты не знают, какой backend активен.

Классификация отказов SMTP (ревью №2): решение по КОДУ ответа, а не по классу
исключения. 4xx — временный отказ (повтор), 5xx — окончательный (DLQ).
В текст ошибки пишем только коды: ответ сервера может содержать полный
адрес получателя (ревью №5).
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from email.message import EmailMessage

from common.errors import ProviderRejectedError, ProviderUnavailableError
from common.logger import mask_pii

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SendResult:
    provider: str
    provider_message_id: str | None
    duration_ms: int


class Sender(ABC):
    channel: str
    name: str

    @abstractmethod
    async def send(
        self, *, recipient: str, subject: str, body: str, message_id: str
    ) -> SendResult: ...


class StubSender(Sender):
    def __init__(self, channel: str, name: str = 'stub') -> None:
        self.channel = channel
        self.name = name

    async def send(self, *, recipient: str, subject: str, body: str, message_id: str) -> SendResult:
        started = time.perf_counter()
        # Тело и адрес в лог не пишем: только маскированный адрес и размер.
        logger.info(
            'Отправка [%s/%s] to=%s subject_len=%d body_len=%d',
            self.channel,
            self.name,
            mask_pii(recipient),
            len(subject),
            len(body),
        )
        await asyncio.sleep(0)  # уступаем loop, как это делает реальная сеть
        return SendResult(
            provider=self.name,
            provider_message_id=uuid.uuid4().hex,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )


class SmtpSender(Sender):
    channel = 'email'
    name = 'smtp'

    def __init__(self, settings) -> None:
        self._host = settings.SMTP_HOST
        self._port = settings.SMTP_PORT
        self._user = settings.SMTP_USER
        self._password = settings.SMTP_PASSWORD
        self._starttls = settings.SMTP_STARTTLS
        self._timeout = settings.SMTP_TIMEOUT_SECONDS
        self._from = settings.EMAIL_FROM

    def _send_sync(self, message: EmailMessage) -> None:
        with smtplib.SMTP(self._host, self._port, timeout=self._timeout) as client:
            client.ehlo()
            if self._starttls:
                client.starttls()
                client.ehlo()
            if self._user:
                client.login(self._user, self._password or '')
            client.send_message(message)

    async def send(self, *, recipient: str, subject: str, body: str, message_id: str) -> SendResult:
        message = EmailMessage()
        message['From'] = self._from
        message['To'] = recipient
        message['Subject'] = subject
        # Детерминированный Message-ID: при дубле доставки принимающая сторона
        # сможет распознать то же письмо. Гарантия at-least-once от этого не
        # меняется, но окно дублей сужается.
        message['Message-ID'] = message_id
        message.set_content(body)
        started = time.perf_counter()
        try:
            await asyncio.to_thread(self._send_sync, message)
        except smtplib.SMTPRecipientsRefused as exc:
            # Коды per-recipient. Адреса в текст ошибки не пишем — только коды.
            codes = sorted({int(code) for code, _ in exc.recipients.values()})
            if codes and all(400 <= code < 500 for code in codes):
                # Все отказы временные (mailbox busy / greylisting) — повтор.
                raise ProviderUnavailableError(
                    f'SMTP временно отклонил получателей: {codes}'
                ) from exc
            # Есть хотя бы один 5xx — адрес невалиден, повтор не поможет.
            raise ProviderRejectedError(f'SMTP отверг получателей: {codes}') from exc
        except smtplib.SMTPResponseException as exc:
            # SMTPSenderRefused / SMTPDataError / SMTPAuthenticationError —
            # все наследники SMTPResponseException. Решение по коду, а не
            # по классу: 451 4.3.0 "Try again later" — временный отказ.
            if exc.smtp_code >= 500:
                raise ProviderRejectedError(f'SMTP {exc.smtp_code}') from exc
            raise ProviderUnavailableError(f'SMTP {exc.smtp_code}') from exc
        except (OSError, smtplib.SMTPException) as exc:
            # Сеть/таймаут/прочее: временная недоступность. Текст сервера
            # не пишем — он может содержать адрес получателя.
            raise ProviderUnavailableError(f'SMTP недоступен: {type(exc).__name__}') from exc
        return SendResult(
            provider=self.name,
            provider_message_id=message_id,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )


def build_senders(settings) -> dict[str, Sender]:
    email: Sender = (
        SmtpSender(settings) if settings.EMAIL_BACKEND == 'smtp' else StubSender('email')
    )
    return {
        'email': email,
        'sms': StubSender('sms', 'sms-stub'),
        'push': StubSender('push', 'push-stub'),
    }

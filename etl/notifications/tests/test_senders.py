"""Классификация отказов SMTP (ревью №2): 4xx -> повтор, 5xx -> DLQ.

Сеть не нужна: _send_sync подменяется monkeypatch. Заодно проверяем,
что текст ошибки не содержит адрес получателя (ревью №5).
"""

from __future__ import annotations

import smtplib
from types import SimpleNamespace

import pytest

from common.errors import (
    ProviderRejectedError,
    ProviderUnavailableError,
    is_retryable,
)
from worker.senders import SmtpSender

pytestmark = pytest.mark.asyncio


def _settings() -> SimpleNamespace:
    return SimpleNamespace(
        SMTP_HOST='smtp.test',
        SMTP_PORT=1025,
        SMTP_USER=None,
        SMTP_PASSWORD=None,
        SMTP_STARTTLS=False,
        SMTP_TIMEOUT_SECONDS=1.0,
        EMAIL_FROM='no-reply@test',
    )


async def _send(sender: SmtpSender) -> None:
    await sender.send(
        recipient='user@example.com',
        subject='s',
        body='b',
        message_id='<m@notifications>',
    )


@pytest.mark.parametrize(
    ('code', 'expected'),
    [
        (450, ProviderUnavailableError),
        (451, ProviderUnavailableError),
        (550, ProviderRejectedError),
        (554, ProviderRejectedError),
    ],
)
async def test_smtp_data_error_classified_by_code(monkeypatch, code, expected):
    sender = SmtpSender(_settings())

    def _raise(message):
        raise smtplib.SMTPDataError(code, b'server response for user@example.com')

    monkeypatch.setattr(sender, '_send_sync', _raise)
    with pytest.raises(expected) as ei:
        await _send(sender)
    assert is_retryable(ei.value) is (expected is ProviderUnavailableError)
    assert 'user@example.com' not in str(ei.value)


@pytest.mark.parametrize(
    ('code', 'expected'),
    [
        (454, ProviderUnavailableError),  # временный отказ аутентификации
        (535, ProviderRejectedError),  # неверные креды — повтор не поможет
    ],
)
async def test_smtp_auth_error_classified_by_code(monkeypatch, code, expected):
    sender = SmtpSender(_settings())

    def _raise(message):
        raise smtplib.SMTPAuthenticationError(code, b'auth failed')

    monkeypatch.setattr(sender, '_send_sync', _raise)
    with pytest.raises(expected):
        await _send(sender)


@pytest.mark.parametrize(
    ('codes', 'expected'),
    [
        ([450, 451], ProviderUnavailableError),  # все временные -> повтор
        ([550], ProviderRejectedError),  # невалидный адрес -> DLQ
        ([450, 550], ProviderRejectedError),  # смешанный: есть безнадёжный
    ],
)
async def test_recipients_refused_classified(monkeypatch, codes, expected):
    sender = SmtpSender(_settings())

    def _raise(message):
        raise smtplib.SMTPRecipientsRefused(
            {f'u{i}@example.com': (c, b'x') for i, c in enumerate(codes)}
        )

    monkeypatch.setattr(sender, '_send_sync', _raise)
    with pytest.raises(expected) as ei:
        await _send(sender)
    assert '@example.com' not in str(ei.value)


async def test_network_error_is_transient(monkeypatch):
    sender = SmtpSender(_settings())

    def _raise(message):
        raise OSError('connection refused')

    monkeypatch.setattr(sender, '_send_sync', _raise)
    with pytest.raises(ProviderUnavailableError) as ei:
        await _send(sender)
    assert is_retryable(ei.value)

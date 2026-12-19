"""Юнит-тесты: контракты, ретраи, ошибки, PII, песочница шаблонов.

Внешних зависимостей нет — этот модуль обязан проходить даже на пустом
стенде, потому что проверяет инварианты кода, а не окружения.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from common.context import new_request_id, request_context
from common.contracts import (
    DeliverTask,
    FanoutTask,
    campaign_key,
    new_film_key,
    parse_domain_event,
    parse_task,
    routing_key_for,
)
from common.errors import (
    InvalidTaskError,
    PermanentError,
    ProviderRejectedError,
    TemplateRenderError,
    TransientError,
    is_retryable,
)
from common.logger import mask_pii
from common.messaging import (
    HEADER_ATTEMPT,
    HEADER_REQUEST_ID,
    MAX_ATTEMPTS,
    build_message,
    next_retry_routing_key,
    parse_attempt,
)
from common.render import render, validate_template


def test_task_round_trip():
    task = DeliverTask(
        notification_id=uuid4(),
        user_id=uuid4(),
        channel='email',
        template_code='welcome',
        idempotency_key=f'welcome:{uuid4()}',
    )
    assert parse_task(task.model_dump_json().encode()) == task
    assert routing_key_for(task) == 'deliver.email'
    assert routing_key_for(FanoutTask(campaign_id=uuid4())) == 'fanout'


def test_unknown_field_rejected():
    """extra=forbid: чужой продюсер не протащит поле, которое мы не понимаем."""
    with pytest.raises(InvalidTaskError):
        parse_task(b'{"task_type":"deliver","unknown_field":1}')


def test_retry_ladder_ends_with_dlq():
    ladder = [next_retry_routing_key('deliver.email', a) for a in range(1, MAX_ATTEMPTS + 1)]
    assert ladder == ['5s.deliver.email', '30s.deliver.email', '300s.deliver.email', None]


def test_message_is_persistent_and_attempt_in_header():
    task = DeliverTask(
        notification_id=uuid4(),
        user_id=uuid4(),
        channel='email',
        template_code='welcome',
        idempotency_key='k',
    )
    with request_context('a' * 32) as rid:
        first = build_message(task, attempt=1)
        second = build_message(task, attempt=2, last_error='smtp timeout')
    assert int(first.delivery_mode) == 2, 'сообщение должно переживать рестарт брокера'
    assert first.headers[HEADER_REQUEST_ID] == rid
    assert second.headers[HEADER_ATTEMPT] == 2
    assert b'"attempt"' not in first.body, 'attempt живёт в заголовке, тело неизменно'
    assert first.message_id == second.message_id, 'ретрай — то же сообщение, дедуп работает'


def test_parse_attempt_tolerates_garbage():
    assert parse_attempt(SimpleNamespace(headers={'x-attempt': '3'})) == 3
    assert parse_attempt(SimpleNamespace(headers={'x-attempt': 'x'})) == 1
    assert parse_attempt(SimpleNamespace(headers={})) == 1


def test_domain_events_parsed_and_junk_ignored():
    film_id = str(uuid4())
    catalog = parse_domain_event(
        'catalog.films',
        (
            '{"schema_version":1,"event_id":42,"event_type":"upsert",'
            f'"film_id":"{film_id}","occurred_at":"2026-12-18T10:00:00+00:00"}}'
        ).encode(),
    )
    assert catalog is not None and catalog.event_key == '42'
    auth = parse_domain_event(
        'auth.users',
        (
            '{"event_id":"' + str(uuid4()) + '","event_type":"user.registered",'
            '"user_id":"' + str(uuid4()) + '","occurred_at":"2026-12-18T10:00:00+00:00"}'
        ).encode(),
    )
    assert auth is not None and auth.event_type == 'user.registered'
    assert parse_domain_event('auth.users', b'{"event_type":"x"}') is None
    assert parse_domain_event('auth.users', b'{oops') is None


def test_idempotency_keys_stable_and_channel_specific():
    user_id = uuid4()
    assert new_film_key('f1', user_id, 'email') == new_film_key('f1', user_id, 'email')
    assert new_film_key('f1', user_id, 'email') != new_film_key('f1', user_id, 'sms')
    assert campaign_key(uuid4(), user_id, 'email') != campaign_key(uuid4(), user_id, 'email')


def test_error_classification():
    assert is_retryable(TransientError('x'))
    assert not is_retryable(PermanentError('x'))
    assert is_retryable(RuntimeError('x')), 'неизвестная ошибка считается временной'


def test_pii_masked_but_timestamp_intact():
    masked = mask_pii('to ivan.petrov@example.com +7 916 123-45-67 password=secret123')
    assert 'ivan.petrov@example.com' not in masked
    assert 'secret123' not in masked
    assert '2026-12-18 10:20:30' in mask_pii('at 2026-12-18 10:20:30')


def test_exception_in_log_args_is_masked():
    """Ревью №5: объект исключения в %s форматируется ПОСЛЕ фильтра.

    Фильтр обязан маскировать и BaseException-аргументы, иначе текст
    провайдера с адресом получателя утечёт в лог мимо маскирования.
    """
    import logging

    from common.logger import PiiMaskingFilter

    record = logging.LogRecord(
        'test',
        logging.ERROR,
        __file__,
        1,
        'Задача безнадёжна: %s',
        (ProviderRejectedError('SMTP отверг получателя ivan.petrov@example.com'),),
        None,
    )
    PiiMaskingFilter().filter(record)
    assert 'ivan.petrov@example.com' not in record.getMessage()


def test_request_id_generated_when_absent():
    with request_context(None) as rid:
        assert len(rid) == 32
    assert new_request_id() != new_request_id()


def test_template_sandbox_blocks_introspection():
    """Песочница: шаблон от админа не должен добраться до внутренностей Python."""
    with pytest.raises(TemplateRenderError):
        render('{{ value.__class__.__mro__ }}', {'value': 1})


def test_strict_undefined_rejects_missing_variable():
    with pytest.raises(TemplateRenderError):
        render('Привет, {{ first_name }}!', {})


def test_render_substitutes_context():
    assert render('Привет, {{ first_name }}!', {'first_name': 'Иван'}) == 'Привет, Иван!'


def test_validate_template_rejects_broken_syntax():
    with pytest.raises(TemplateRenderError):
        validate_template('{% if %}')

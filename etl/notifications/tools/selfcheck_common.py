
"""Проверка чистой логики common/ без БД, брокера и сети.

Запуск:
  docker compose -f docker-compose.yml -f docker-compose.notifications.yml \
      run --rm -T notifications-rabbit-init python tools/selfcheck_common.py

Конфиг здесь намеренно не проверяется: контейнер инициализации знает только
Rabbit-переменные. Валидация конфигов произойдёт при старте процессов.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from uuid import uuid4

from common.context import new_request_id, request_context
from common.contracts import (
    DeliverTask,
    FanoutTask,
    new_film_key,
    parse_domain_event,
    parse_task,
    routing_key_for,
)
from common.errors import InvalidTaskError, PermanentError, TransientError, is_retryable
from common.logger import mask_pii
from common.messaging import (
    HEADER_ATTEMPT,
    HEADER_REQUEST_ID,
    MAX_ATTEMPTS,
    build_message,
    next_retry_routing_key,
    parse_attempt,
)

CHECKS: list[str] = []


def check(title: str, condition: bool, detail: str = '') -> None:
    print(f'{"OK  " if condition else "FAIL"} {title}{": " + detail if detail else ""}')
    if not condition:
        CHECKS.append(title)


def main() -> int:
    user_id, notif_id, campaign_id = uuid4(), uuid4(), uuid4()

    # 1. Контракт задачи: round-trip и запрет лишних полей.
    task = DeliverTask(
        notification_id=notif_id, user_id=user_id, channel='email',
        template_code='welcome', idempotency_key=f'welcome:{user_id}',
    )
    restored = parse_task(task.model_dump_json().encode())
    check('contracts: round-trip', restored == task)
    check('contracts: routing key', routing_key_for(task) == 'deliver.email')
    check('contracts: fanout routing', routing_key_for(FanoutTask(campaign_id=campaign_id)) == 'fanout')

    try:
        parse_task(b'{"task_type":"deliver","unknown_field":1}')
        check('contracts: extra forbidden', False)
    except InvalidTaskError:
        check('contracts: extra forbidden', True)

    # 2. Лестница ретраев: 3 задержки, затем DLQ.
    ladder = [next_retry_routing_key('deliver.email', a) for a in range(1, MAX_ATTEMPTS + 1)]
    check('messaging: retry ladder',
          ladder == ['5s.deliver.email', '30s.deliver.email', '300s.deliver.email', None],
          str(ladder))

    # 3. Сообщение: persistent + attempt в заголовке, а не в теле.
    with request_context('a' * 32) as rid:
        message = build_message(task, attempt=2, last_error='smtp timeout')
    check('messaging: persistent', int(message.delivery_mode) == 2)
    check('messaging: attempt header', message.headers[HEADER_ATTEMPT] == 2)
    check('messaging: request id header', message.headers[HEADER_REQUEST_ID] == rid)
    check('messaging: body unchanged', b'"attempt"' not in message.body)
    check('messaging: parse attempt', parse_attempt(SimpleNamespace(headers={'x-attempt': '3'})) == 3)
    check('messaging: bad attempt -> 1', parse_attempt(SimpleNamespace(headers={'x-attempt': 'x'})) == 1)

    # 4. Доменные события: int event_id каталога и мусорные события.
    catalog = parse_domain_event('catalog.films', (
        '{"schema_version":1,"event_id":42,"event_type":"upsert",'
        '"film_id":"' + str(uuid4()) + '","occurred_at":"2026-12-16T10:00:00+00:00"}'
    ).encode())
    check('events: catalog parsed', catalog is not None and catalog.event_key == '42')
    auth = parse_domain_event('auth.users', (
        '{"event_id":"' + str(uuid4()) + '","event_type":"user.registered",'
        '"user_id":"' + str(user_id) + '","occurred_at":"2026-12-16T10:00:00+00:00"}'
    ).encode())
    check('events: auth parsed', auth is not None and auth.event_type == 'user.registered')
    check('events: unknown type ignored', parse_domain_event('auth.users', b'{"event_type":"x"}') is None)
    check('events: broken json ignored', parse_domain_event('auth.users', b'{oops') is None)
    check('events: new film key stable',
          new_film_key('f1', user_id, 'email') == new_film_key('f1', user_id, 'email'))

    # 5. Классификация ошибок: временные ретраим, безнадёжные — нет.
    check('errors: transient retryable', is_retryable(TransientError('x')))
    check('errors: permanent not retryable', not is_retryable(PermanentError('x')))
    check('errors: unknown retryable', is_retryable(RuntimeError('x')))

    # 6. Маскирование PII и request_id.
    masked = mask_pii('to ivan.petrov@example.com +7 916 123-45-67 password=secret123')
    check('pii: email masked', 'ivan.petrov@example.com' not in masked)
    check('pii: phone masked', '916' not in masked)
    check('pii: password masked', 'secret123' not in masked)
    check('pii: timestamp untouched', '2026-12-16 10:20:30' in mask_pii('at 2026-12-16 10:20:30'))
    with request_context(None) as generated:
        check('context: id generated', len(generated) == 32 and generated == new_request_id()[:0] + generated)

    if CHECKS:
        print(f'\nПРОВАЛЕНО: {", ".join(CHECKS)}', file=sys.stderr)
        return 1
    print('\ncommon/: контракты, ретраи, ошибки, PII и request_id работают.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
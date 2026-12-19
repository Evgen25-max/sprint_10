# Сервис уведомлений

Асинхронная доставка уведомлений: приветствие при регистрации, анонс нового
фильма, массовые рассылки и произвольные события от других сервисов.

## Архитектура

    auth-service ──(auth.user_outbox)──> auth-relay ──┐
                                                      ├──> Kafka ──> bridge ──┐
    Django (film_outbox) ──> catalog-relay ───────────┘                       │
                                                                              ▼
    nginx ──> notifications-api ─────────────────────────> PostgreSQL (notifications)
                                                          notifications + outbox
                                                                              │
                                                                  notifications-relay
                                                                              │
                                                                              ▼
                                                                          RabbitMQ
                                                notifications.tasks (topic, quorum)
                                                         │            │
                                                      fanout     deliver.<channel>
                                                         │            │
                                                         └──> worker ─┘
                                                                │
                                            auth-service (контакты), каталог (фильм)
                                                                │
                                                         SMTP / stub-адаптер

| Сервис | Роль |
|---|---|
| `notifications-api` | приём заявок по HTTP, дедупликация, запись в БД + outbox |
| `notifications-relay` | outbox → RabbitMQ с publisher confirms |
| `notifications-bridge` | Kafka (`auth.users`, `catalog.films`) → тот же приём событий |
| `notifications-worker` | нарезка кампаний, рендер Jinja2, отправка, ретраи, DLQ |
| `auth-relay` | `auth.user_outbox` → Kafka `auth.users` |
| `nginx` | существующий edge проекта; маршруты уведомлений в `configs/site.conf` |

## Быстрый старт

    cd etl
    DC="docker compose -f docker-compose.yml -f docker-compose.notifications.yml"
    $DC up -d --build
    $DC ps

Инициализации выполняются автоматически: `notifications-db-init` (роль и БД),
`notifications-migrations` (Alembic + сиды шаблонов), `notifications-rabbit-init`
(топология и DLX), `notifications-kafka-init` (топики), `auth-migrations`.

Точка входа — существующий edge: `http://localhost` (порты 80 и 8000).

**Важно:** `nginx` зависит от `fastapi`, а тот — от `elasticsearch`. Если ES
не поднялся, edge не стартует, и маршруты уведомлений недоступны снаружи.
Сам сервис при этом работает: API, релей, мост и воркер не зависят от ES.

## HTTP API

Префикс `/api/v1/notifications`.

| Метод | Путь | Доступ | Назначение |
|---|---|---|---|
| GET | `/api/v1/notifications/health` | без auth | статус зависимостей |
| POST | `/events` | `X-Internal-Key` | приём события (шаблон или свободный текст) |
| GET | `/me` | Bearer JWT | история уведомлений пользователя |
| POST | `/me/{id}/read` | Bearer JWT | отметка о прочтении (идемпотентна) |
| POST | `/templates` | JWT + `notification.manage` | новая версия шаблона |
| POST | `/campaigns` | JWT + `notification.manage` | запуск рассылки |
| GET | `/campaigns/{id}` | JWT + `notification.manage` | прогресс рассылки |
| POST | `/internal/events` | `X-Internal-Key` | доменные события; **закрыт на edge** |

Коды: `202` — принято (в т.ч. дедуп), `401` — нет/невалиден токен,
`403` — нет права или ключа, `404` — чужой ресурс, `409` — конфликт,
`422` — невалидный шаблон или тело.

Пример приёма события:

    curl -X POST http://localhost/api/v1/notifications/events \
      -H "X-Internal-Key: $INTERNAL_API_KEY" \
      -H 'Content-Type: application/json' \
      -d '{"user_id":"<uuid>","channel":"email","template_code":"welcome","event_id":"<uuid>"}'

`X-Request-Id` сохраняется, а при отсутствии генерируется nginx
(`configs/00-maps.conf` → `$client_request_id`) и возвращается в ответе.

## Шаблоны

Jinja2 в песочнице (`SandboxedEnvironment`) со `StrictUndefined`: обращение к
внутренностям Python запрещено, необъявленная переменная — ошибка, а не пустая
строка. Версионирование: активна ровно одна версия `(code, channel, locale)`.

Контекст: `first_name`, `last_name` (из auth-service), поля `context` события,
для анонса — `film_title`, `film_rating` (из каталога).

## Тесты
    DC="docker compose -f docker-compose.yml -f docker-compose.notifications.yml"
    $DC build notifications-tests
    $DC run --rm notifications-tests                                        # весь набор
    $DC run --rm notifications-tests pytest -q tests/test_contracts.py       # юнит
    $DC run --rm notifications-tests pytest -q tests/test_auth_integration.py # сквозной

Юнит-уровень не требует внешних зависимостей. Функциональный бьёт по живым
сервисам; наблюдение публикации идёт через собственную очередь теста,
привязанную к боевому обменнику, — воркер не «съедает» проверяемое сообщение.
Тесты самодостаточны: уникальные ключи и `event_id`, повторный прогон на
«грязной» БД даёт тот же результат.

## Эксплуатация

    # Очереди и DLQ
    $DC exec rabbitmq rabbitmqctl list_queues -p notifications name messages

    # Метрики воркера
    curl -s http://localhost:9106/metrics | grep notifications_worker

    # Трассировки: http://localhost:16686 (Jaeger)

    # Статусы доставки
    $DC exec theatre-db psql -U postgres -d notifications_db -c \
      "SELECT channel, status, count(*) FROM notifications.notifications GROUP BY 1,2;"

    # Починка исторических «висяков» + проверка финализации при DLQ
    $DC exec notifications-worker python tools/repair_stuck.py --apply

Ключевые метрики: `notifications_worker_sent_total`, `skipped_total`,
`failed_total`, `retries_total{delay}`, `dead_letter_total{reason}`,
`duplicates_total{scope}`, `campaign_pages_total`, `deliver_seconds`.

`dead_letter_total{reason="permanent"}` — дефект данных или шаблонов;
`{reason="exhausted"}` — деградация внешней зависимости. Алертить по-разному.

## Переменные окружения

| Переменная | Назначение |
|---|---|
| `NOTIFICATIONS_HOST/PORT/DB/SCHEMA` | подключение к PostgreSQL |
| `NOTIFICATIONS_APP_USER/APP_PASSWORD` | прикладная роль (не суперпользователь) |
| `NOTIFICATIONS_ADMIN_USER/ADMIN_PASSWORD` | роль для миграций |
| `RABBITMQ_HOST/PORT/USER/PASSWORD/VHOST` | брокер задач |
| `KAFKA_BOOTSTRAP_SERVERS` | Kafka для доменных событий |
| `AUTH_USERS_TOPIC`, `CATALOG_FILMS_TOPIC` | топики источников |
| `AUTH_SERVICE_URL`, `INTERNAL_API_KEY` | внутренние ручки auth-service |
| `CATALOG_SERVICE_URL` | данные фильма для анонса |
| `JWT_SECRET_KEY` | проверка пользовательских токенов (обязателен) |
| `REDIS_AUTH_HOST/PORT/PASSW/DB` | версии сессий (fail-closed) |
| `REDIS_HOST/PORT/DB` | rate-limit (fail-open) |
| `EMAIL_BACKEND` | `stub` (по умолчанию) или `smtp` |
| `EMAIL_FROM`, `SMTP_HOST/PORT/USER/PASSWORD/STARTTLS` | реальная отправка |
| `WORKER_PREFETCH`, `FANOUT_PREFETCH` | параллелизм доставки и нарезки |
| `OTEL_TRACES_EXPORTER`, `OTEL_EXPORTER_OTLP_ENDPOINT` | трассировка (`none` — выключить) |
| `LOG_LEVEL` | уровень логирования |

Переключение на реальную почту: `EMAIL_BACKEND=smtp` и `SMTP_HOST`. Адаптер
отправки не меняется, воркер и тесты не знают, какой backend активен.

## Ограничения

* Каналы `sms` и `push` — заглушки: auth-service хранит только `email`,
  поэтому такие уведомления честно завершаются `skipped_no_contact`.
* Локаль берётся из кампании, для одиночных заявок — `ru`.
* Гарантия at-least-once: между отправкой и фиксацией в БД возможен сбой,
  тогда письмо уйдёт повторно при переотправке задачи. Детерминированный
  `Message-ID` сужает окно дублей; повтор той же попытки не выполняется.
* Критичное состояние (версии сессий) изолировано в отдельном Redis от
  rate-limit: политика вытеснения кэша не должна выбрасывать сессии.

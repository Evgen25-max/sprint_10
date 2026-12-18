# Sprint 9 — UGC: контент, исследование хранилища, CI

Репозиторий содержит сервисы нескольких спринтов, инфраструктуру, миграции,
функциональные и unit-тесты, а также исследовательский стенд.

| Сервис | Порт | Назначение | Хранилище |

| `auth-service` | 8001 | JWT, RBAC, соцсети | PostgreSQL `auth_service_db` + auth-Redis |
| `fastapi` | 8002 | поиск и детали фильмов | Elasticsearch + Redis |
| `service` (Django) | 8000 | админка и каталог | PostgreSQL `content` |
| `ugc-api` | 8003 | приём событий просмотров | Kafka |
| `ugc-etl` | — | перекладка событий | Kafka → ClickHouse |
| **`ugc-content`** | **8004** | **лайки, рецензии, закладки** | **PostgreSQL `ugc_content_db`** |
| `nginx` | 80 / 8000 | единая точка входа | — |

Важно:

- В репозитории должен быть только `.env.example` с безопасными примерами.
---

## Требования

- Docker Engine;
- Docker Compose v2;
- Доступ к команде `openssl` или любому генератору случайных строк;
- Текстовый редактор
- Python 3.10+ — только для локальных проверок линтеров и unit-тестов.

Если Docker требует прав `sudo`, можно использовать `sudo docker compose ...`

---

## Быстрый старт

### 1. Подготовить файл окружения

Секреты в `.env.example` **намеренно оставлены пустыми**. Обязательные
из них (`JWT_SECRET_KEY`, `PASSWORD_PEPPER`, `INTERNAL_API_KEY`,
`CLICKHOUSE_PASSWORD`, `UGC_CONTENT_ADMIN_PASSWORD`, `UGC_CONTENT_APP_PASSWORD`)
не имеют значений по умолчанию, поэтому сервис с незаполненным секретом не стартует.
Готового ключа «из репозитория» не существует — его нужно сгенерировать.

```bash
cd etl
./gen_env.sh        # создаст .env и заполнит секреты
nano .env           # дозаполнить YANDEX_CLIENT_ID / YANDEX_CLIENT_SECRET
```

Скрипт:
- копирует `.env.example` → `.env`, права `600`;
- для каждого пустого секрета подставляет `openssl rand -hex 32`;
- `RATELIMIT_REDIS_PASSW` копирует из `REDIS_PASSW` — это один инстанс Redis;
- существующий `.env` не перезаписывает.

### 2. Настройка Яндекс OAuth

Auth-сервис использует Яндекс OAuth для входа и привязки социальных аккаунтов.

```
YANDEX_CLIENT_ID=replace-with-yandex-client-id
YANDEX_CLIENT_SECRET=replace-with-yandex-client-secret
YANDEX_REDIRECT_URI=http://127.0.0.1/auth/callback

YANDEX_AUTH_URL=https://oauth.yandex.ru/authorize
YANDEX_TOKEN_URL=https://oauth.yandex.ru/token
YANDEX_INFO_URL=https://login.yandex.ru/info
```

Порядок настройки:

1. Создайте OAuth-приложение в Яндексе.
2. Разрешите scopes:
   - Доступ к портрету пользователя
   - Доступ к дате рождения
   - Доступ к адресу электронной почты
   - Доступ к логину, имени и фамилии, полу
   - Доступ к номеру телефона
3. Укажите Redirect URI точно так же, как в `YANDEX_REDIRECT_URI`.
4. Скопируйте Client ID и Client Secret в `etl/.env`.
5. Не коммитьте `YANDEX_CLIENT_SECRET`.

Важно: `YANDEX_REDIRECT_URI` должен совпадать с зарегистрированным в Яндексе URL.

### 3. Инициализация БД ugc-content

Скрипты из `db-init/` выполняются **только при пустом volume**. Если PostgreSQL
уже поднимался раньше, новую БД и роли нужно создать вручную:

```bash
docker compose up -d theatre-db
docker compose exec -T theatre-db sh -c \
  'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres \
   -f /docker-entrypoint-initdb.d/03-ugc-content-db.sql'

# проверка
docker compose exec -T theatre-db sh -c \
  'psql -U "$POSTGRES_USER" -d "$UGC_CONTENT_DB" -c "\dn+"'
```

Скрипт идемпотентен: создаёт роли `ugc_content_admin` / `ugc_content_app`,
БД `ugc_content_db`, схему `ugc_content` и гранты. Повторный запуск безопасен.

### 4. Запуск

```bash
cd etl
docker compose up -d
docker compose ps
```

Миграции применяются контейнерами: `auth-migrations`, `ugc-migrations`,
`ugc-content-migrations`. Приложения стартуют только после их успешного завершения
(`condition: service_completed_successfully`).

```bash
docker compose logs ugc-content-migrations   # ожидаем "Migrations completed successfully!"
```

### 5. Проверка готовности

```bash
curl -s http://localhost/api/v1/auth/health | jq
curl -s http://localhost/api/v1/ugc/health | jq
curl -s http://localhost/api/v1/ugc-content/health | jq
```

Swagger:
- auth: `http://localhost/api/v1/auth/docs`
- ugc collector: `http://localhost/api/v1/ugc/docs`
- ugc content: `http://localhost/api/v1/ugc-content/docs`

---

## API ugc-content

Префикс: `/api/v1/ugc-content`. Личность берётся **только из JWT**; поле `user_id`
в теле запроса запрещено (`extra='forbid'` → 422).

| Метод | Путь | Доступ | Назначение |
| `PUT` | `/likes/{film_id}` | JWT | поставить/изменить оценку 0…10 |
| `DELETE` | `/likes/{film_id}` | JWT | удалить оценку |
| `GET` | `/likes/me` | JWT | мои оценки |
| `GET` | `/films/{film_id}/rating` | публично | avg, число оценок, лайки/дизлайки |
| `POST` | `/films/{film_id}/reviews` | JWT | добавить рецензию |
| `GET` | `/films/{film_id}/reviews` | публично | список с сортировкой и пагинацией |
| `PATCH` | `/reviews/{id}` | автор / superuser | изменить текст |
| `DELETE` | `/reviews/{id}` | автор / superuser | удалить рецензию |
| `POST` | `/reviews/{id}/vote` | JWT | голос `-1` / `+1` |
| `DELETE` | `/reviews/{id}/vote` | JWT | снять голос |
| `PUT` | `/bookmarks/{film_id}` | JWT | добавить закладку (идемпотентно) |
| `DELETE` | `/bookmarks/{film_id}` | JWT | удалить закладку |
| `GET` | `/bookmarks/me` | JWT | мои закладки |


## Исследование хранилища (задание 1)

Стенд в `research/` поднимает PostgreSQL и MongoDB с одинаковыми данными
и прогоняет одинаковую нагрузку.

```bash
cd research
docker compose up -d
docker compose exec runner bash

python generate.py     # ~25 мин: 500k users, 100k films, 12M likes, 2M reviews, 3M bookmarks
python benchmark.py    # ~3 мин, отчёт в results/benchmark.md
```
Нагрузка: 16 параллельных воркеров, 2000 операций на сценарий,
прогрев кэшей перед замером.

После генерации обязательно обновить статистику и убедиться, что составной индекс
создан (он даёт index-only scan для агрегаций):

```bash
PGPASSWORD=research psql -h postgres -U research -d ugc_research \
  -c "CREATE INDEX IF NOT EXISTS ix_likes_film_score ON likes (film_id, score); ANALYZE likes;"
```
### Вывод

Выбран **PostgreSQL** и **отдельный сервис** `ugc-content`.

---

## Тесты

### Функциональные fastapi-movies

```bash
cd tests/functional
docker compose --env-file ../../.env up --build --abort-on-container-exit tests
```

### Функциональные auth-service

```bash
cd tests/auth_functional
docker compose --env-file ../../.env -f docker-compose.auth.yml up --build --abort-on-container-exit tests
```

### Функциональные ugc

```bash
cd tests/ugc_functional
docker compose up --build --abort-on-container-exit tests
```

### Функциональные ugc-content

```bash
# Рекомендуется погасить основной стек: тесты поднимают свой postgres/redis
cd tests/ugc_content_functional
docker compose up --build --abort-on-container-exit --exit-code-from tests tests
docker compose down -v
```

## CI/CD

Workflow: `.github/workflows/ci.yml`, запуск на `pull_request` в `master` / `main`.

| Job | Что делает |
|---|---|
| `lint` | `ruff check .` и `ruff format --check .` |
| `types` | `mypy` |
| `tests` | `pytest`, Python **3.10 / 3.11 / 3.12**, отчёты JUnit в артефакты |
| `notify` | уведомление в Telegram,  — приходит и при падении |

### Секреты репозитория

`Settings → Secrets and variables → Actions`:

| Name | Значение |
| `TELEGRAM_BOT_TOKEN` | токен бота от `@BotFather` |
| `TELEGRAM_CHAT_ID` | id чата (личный — положительный, групповой — отрицательный) |

Как получить:

1. `@BotFather` → `/newbot` → имя и username → токен вида `1234567890:ABC...`.
2. Написать своему боту любое сообщение.
3. Запросить обновления и достать `chat_id`:

```bash
TOKEN="<токен бота>"
curl -s "https://api.telegram.org/bot$TOKEN/getUpdates" | jq '.result[0].message.chat.id'
```

## Остановка

```bash
docker compose down          # остановить, данные сохраняются
docker compose down -v       # удалить и volumes — все данные будут потеряны
```


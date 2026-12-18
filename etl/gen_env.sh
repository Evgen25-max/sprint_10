
# Создаёт .env из .env.example и заполняет пустые секреты случайными значениями.
# Существующий .env НЕ перезаписывает.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

# Проверка зависимостей
command -v openssl >/dev/null || { echo '❌ Нужен openssl' >&2; exit 1; }

# Проверка наличия шаблона
if [[ ! -f .env.example ]]; then
  echo '❌ .env.example не найден' >&2
  exit 1
fi

# Проверка существующего .env
if [[ -e .env ]]; then
  echo '⚠️  .env уже существует — не перезаписываю.' >&2
  echo '   Заполни пустые секреты вручную или удали файл и запусти снова.' >&2
  exit 1
fi

# Копирование шаблона
cp .env.example .env
chmod 600 .env
echo '✓ .env создан из .env.example, права 600'

# Подставляем значение ТОЛЬКО в строку вида ^KEY=$ (пустое значение),
# поэтому уже заполненные поля и несекретные настройки не затрагиваются.
set_secret() {
  local key="$1" value="$2"
  if grep -q "^${key}=\$" .env; then
    sed -i "s|^${key}=\$|${key}=${value}|" .env
    echo "  ✓ ${key}"
  fi
}

echo
echo 'Генерация секретов...'

# Redis для кэша и rate-limit — пароль общий (это один инстанс).
redis_pass="$(openssl rand -hex 32)"
set_secret REDIS_PASSW            "$redis_pass"
set_secret RATELIMIT_REDIS_PASSW  "$redis_pass"

# Остальные секреты — каждый уникальный.
# RABBITMQ_PASSWORD, NOTIFICATIONS_ADMIN_PASSWORD и NOTIFICATIONS_APP_PASSWORD
# добавлены в спринте 10. compose/init-скрипты ждут их через ${VAR:?...}
# или ALTER ROLE ... PASSWORD, поэтому они обязаны быть заполнены.
for key in \
  SECRET_KEY \
  JWT_SECRET_KEY \
  PASSWORD_PEPPER \
  INTERNAL_API_KEY \
  POSTGRES_PASSWORD \
  POSTGRES_AUTH_PASSWORD \
  POSTGRES_AUTH_APP_PASSWORD \
  UGC_CONTENT_ADMIN_PASSWORD \
  UGC_CONTENT_APP_PASSWORD \
  NOTIFICATIONS_ADMIN_PASSWORD \
  NOTIFICATIONS_APP_PASSWORD \
  RABBITMQ_PASSWORD \
  REDIS_AUTH_PASSW \
  STATS_REDIS_PASSW \
  CLICKHOUSE_PASSWORD \
  GRAFANA_PASS
do
  set_secret "$key" "$(openssl rand -hex 32)"
done

echo
echo '✓ Все секреты сгенерированы'
echo

# Сверка полноты конфигурации ugc-content
echo 'Проверка обязательных переменных ugc-content:'
missing=0
for key in \
  UGC_CONTENT_PROJECT_NAME UGC_CONTENT_HOST UGC_CONTENT_PORT UGC_CONTENT_DB \
  UGC_CONTENT_SCHEMA UGC_CONTENT_ADMIN_USER UGC_CONTENT_ADMIN_PASSWORD \
  UGC_CONTENT_APP_USER UGC_CONTENT_APP_PASSWORD \
  POSTGRES_ECHO PG_POOL_SIZE PG_MAX_OVERFLOW PG_POOL_TIMEOUT PG_POOL_RECYCLE \
  JWT_SECRET_KEY JWT_ALGORITHM \
  REDIS_AUTH_HOST REDIS_AUTH_PORT REDIS_AUTH_PASSW REDIS_AUTH_DB \
  REDIS_CONNECT_TIMEOUT REDIS_SOCKET_TIMEOUT \
  RATELIMIT_REDIS_HOST RATELIMIT_REDIS_PORT RATELIMIT_REDIS_PASSW RATELIMIT_REDIS_DB \
  RATE_LIMIT_REQUESTS RATE_LIMIT_PERIOD \
  OTEL_TRACES_EXPORTER OTEL_EXPORTER_OTLP_ENDPOINT
do
  if ! grep -qE "^${key}=..*" .env; then
    echo "  ❌ пусто: ${key}" >&2
    missing=1
  fi
done
if [[ "$missing" -eq 0 ]]; then
  echo '  ✓ все обязательные переменные заданы'
else
  echo '  ⚠️  ВНИМАНИЕ: заполни перечисленные переменные, иначе ugc-content не стартует.' >&2
fi
echo

# Сверка полноты конфигурации notifications (sprint 10)
echo 'Проверка обязательных переменных notifications:'
missing=0
for key in \
  NOTIFICATIONS_PROJECT_NAME NOTIFICATIONS_HOST NOTIFICATIONS_PORT \
  NOTIFICATIONS_DB NOTIFICATIONS_SCHEMA \
  NOTIFICATIONS_ADMIN_USER NOTIFICATIONS_ADMIN_PASSWORD \
  NOTIFICATIONS_APP_USER NOTIFICATIONS_APP_PASSWORD \
  RABBITMQ_HOST RABBITMQ_PORT RABBITMQ_USER RABBITMQ_PASSWORD RABBITMQ_VHOST \
  KAFKA_BOOTSTRAP_SERVERS AUTH_USERS_TOPIC CATALOG_FILMS_TOPIC \
  AUTH_SERVICE_URL INTERNAL_API_KEY JWT_SECRET_KEY \
  REDIS_AUTH_HOST REDIS_AUTH_PORT REDIS_AUTH_PASSW REDIS_AUTH_DB \
  RATELIMIT_REDIS_HOST RATELIMIT_REDIS_PORT RATELIMIT_REDIS_PASSW \
  EMAIL_BACKEND
do
  if ! grep -qE "^${key}=..*" .env; then
    echo "  ❌ пусто: ${key}" >&2
    missing=1
  fi
done
if [[ "$missing" -eq 0 ]]; then
  echo '  ✓ все обязательные переменные заданы'
else
  echo '  ⚠️  ВНИМАНИЕ: заполни перечисленные переменные, иначе notifications не стартует.' >&2
fi
echo

echo 'Осталось заполнить вручную (Yandex OAuth):'
grep -nE '^YANDEX_CLIENT_(ID|SECRET)=$' .env || echo '  ✓ уже заполнено'
echo

echo 'Если PostgreSQL/RabbitMQ уже поднимались раньше, создай БД/роли вручную:'
echo '  docker compose up -d theatre-db rabbitmq'
echo '  docker compose exec -T theatre-db sh -c '"'"'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -f /docker-entrypoint-initdb.d/03-ugc-content-db.sql'"'"'
echo '  docker compose exec -T theatre-db sh -c '"'"'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -f /docker-entrypoint-initdb.d/04-notifications-db.sql'"'"'
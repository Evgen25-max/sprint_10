
\set ON_ERROR_STOP on

\getenv notif_db          NOTIFICATIONS_DB
\getenv notif_schema      NOTIFICATIONS_SCHEMA
\getenv notif_admin       NOTIFICATIONS_ADMIN_USER
\getenv notif_admin_pw    NOTIFICATIONS_ADMIN_PASSWORD
\getenv notif_app         NOTIFICATIONS_APP_USER
\getenv notif_app_pw      NOTIFICATIONS_APP_PASSWORD

-- ---------------------------------------------------------------------------
-- 1. Роли. Создаём, если нет; пароль проставляем ВСЕГДА (синхронизация с .env).
-- ---------------------------------------------------------------------------
SELECT format('CREATE ROLE %I WITH LOGIN', :'notif_admin')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'notif_admin')
\gexec
ALTER ROLE :"notif_admin" WITH LOGIN PASSWORD :'notif_admin_pw';

SELECT format('CREATE ROLE %I WITH LOGIN', :'notif_app')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'notif_app')
\gexec
ALTER ROLE :"notif_app" WITH LOGIN PASSWORD :'notif_app_pw';

-- ---------------------------------------------------------------------------
-- 2. База данных. Владелец — admin, PUBLIC лишён доступа по умолчанию.
-- ---------------------------------------------------------------------------
SELECT format('CREATE DATABASE %I OWNER %I', :'notif_db', :'notif_admin')
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'notif_db')
\gexec

REVOKE ALL ON DATABASE :"notif_db" FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE :"notif_db" TO :"notif_admin";
GRANT CONNECT ON DATABASE :"notif_db" TO :"notif_app";

-- ---------------------------------------------------------------------------
-- 3. Схема и права внутри новой БД.
-- ---------------------------------------------------------------------------
\connect :notif_db

CREATE SCHEMA IF NOT EXISTS :"notif_schema" AUTHORIZATION :"notif_admin";
REVOKE ALL ON SCHEMA :"notif_schema" FROM PUBLIC;
GRANT USAGE ON SCHEMA :"notif_schema" TO :"notif_app";

-- Права на уже существующие объекты (при повторном прогоне).
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA :"notif_schema" TO :"notif_app";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA :"notif_schema" TO :"notif_app";

-- Права на БУДУЩИЕ объекты: Alembic создаёт таблицы от имени admin,
ALTER DEFAULT PRIVILEGES FOR ROLE :"notif_admin" IN SCHEMA :"notif_schema"
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO :"notif_app";
ALTER DEFAULT PRIVILEGES FOR ROLE :"notif_admin" IN SCHEMA :"notif_schema"
    GRANT USAGE, SELECT ON SEQUENCES TO :"notif_app";

-- Удобство отладки: psql под admin сразу видит нужную схему.
ALTER ROLE :"notif_admin" IN DATABASE :"notif_db" SET search_path = :"notif_schema", public;

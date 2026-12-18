-- каталог: etl/db-init/03-ugc-content-db.sql
-- Роли, БД и схема для ugc-content. Идемпотентно.
\set ON_ERROR_STOP on

\set ENV_ADMIN_USER ''
\set ENV_ADMIN_PASS ''
\set ENV_APP_USER ''
\set ENV_APP_PASS ''
\set ENV_DB ''
\set ENV_SCHEMA ''

\getenv ENV_ADMIN_USER UGC_CONTENT_ADMIN_USER
\getenv ENV_ADMIN_PASS UGC_CONTENT_ADMIN_PASSWORD
\getenv ENV_APP_USER   UGC_CONTENT_APP_USER
\getenv ENV_APP_PASS   UGC_CONTENT_APP_PASSWORD
\getenv ENV_DB         UGC_CONTENT_DB
\getenv ENV_SCHEMA     UGC_CONTENT_SCHEMA

-- Падаем, если что-то не задано: никаких дефолтных паролей
SELECT format(
  'DO $x$ BEGIN RAISE EXCEPTION ''Не заданы переменные окружения: %s''; END $x$',
  missing.names)
FROM (
  SELECT string_agg(v.name, ', ' ORDER BY v.name) AS names
  FROM (VALUES
    ('UGC_CONTENT_ADMIN_USER',     :'ENV_ADMIN_USER'),
    ('UGC_CONTENT_ADMIN_PASSWORD', :'ENV_ADMIN_PASS'),
    ('UGC_CONTENT_APP_USER',       :'ENV_APP_USER'),
    ('UGC_CONTENT_APP_PASSWORD',   :'ENV_APP_PASS'),
    ('UGC_CONTENT_DB',             :'ENV_DB'),
    ('UGC_CONTENT_SCHEMA',         :'ENV_SCHEMA')
  ) AS v(name, val)
  WHERE v.val = ''
) AS missing
WHERE missing.names IS NOT NULL
\gexec

SELECT :'ENV_ADMIN_USER' AS admin_user, :'ENV_ADMIN_PASS' AS admin_pass,
       :'ENV_APP_USER'   AS app_user,   :'ENV_APP_PASS'   AS app_pass,
       :'ENV_DB'         AS db_name,    :'ENV_SCHEMA'     AS schema_name
\gset

SELECT format('CREATE ROLE %I WITH LOGIN PASSWORD %L', :'admin_user', :'admin_pass')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'admin_user')
\gexec

SELECT format('CREATE ROLE %I WITH LOGIN PASSWORD %L', :'app_user', :'app_pass')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user')
\gexec

SELECT format('CREATE DATABASE %I OWNER %I', :'db_name', :'admin_user')
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'db_name')
\gexec

\connect :db_name

SELECT format('CREATE SCHEMA IF NOT EXISTS %I AUTHORIZATION %I',
              :'schema_name', :'admin_user')
\gexec

SELECT format('ALTER ROLE %I IN DATABASE %I SET search_path = %I, public',
              :'admin_user', :'db_name', :'schema_name')
\gexec
SELECT format('ALTER ROLE %I IN DATABASE %I SET search_path = %I, public',
              :'app_user', :'db_name', :'schema_name')
\gexec

SELECT format('GRANT USAGE ON SCHEMA %I TO %I', :'schema_name', :'app_user')
\gexec

-- Права на будущие таблицы, которые создаст Alembic под admin
SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA %I '
              'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I',
              :'admin_user', :'schema_name', :'app_user')
\gexec
SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA %I '
              'GRANT USAGE, SELECT ON SEQUENCES TO %I',
              :'admin_user', :'schema_name', :'app_user')
\gexec

"""Outbox справочника фильмов: таблица, триггер перехвата, backfill.

Перехват изменений вынесен в БД сознательно: сигналы Django не видят
QuerySet.update(), bulk_create(), bulk_update() и сырой SQL, а также
не обновляют film_work.modified (auto_now работает только в Model.save()).
Триггер покрывает все пути записи и выполняется в той же транзакции.
"""

from django.db import migrations, models

# --- Перехват INSERT / UPDATE / DELETE -------------------------------------
SQL_CREATE_CAPTURE_FN = """
CREATE OR REPLACE FUNCTION content.film_outbox_capture() RETURNS trigger AS $func$
BEGIN
    IF TG_OP = 'DELETE' THEN
        INSERT INTO content.film_outbox (film_id, event_type, created_at)
        VALUES (OLD.id, 'deleted', now());
        RETURN OLD;
    END IF;

    INSERT INTO content.film_outbox (film_id, event_type, created_at)
    VALUES (NEW.id, 'upsert', now());
    RETURN NEW;
END;
$func$ LANGUAGE plpgsql
"""

SQL_CREATE_CAPTURE_TRIGGER = """
CREATE TRIGGER trg_film_outbox
AFTER INSERT OR UPDATE OR DELETE ON content.film_work
FOR EACH ROW EXECUTE FUNCTION content.film_outbox_capture()
"""

# --- Защита от TRUNCATE ----------------------------------------------------
# Построчные триггеры на TRUNCATE не срабатывают: каталог опустел бы,
# а потребители справочника об этом не узнали бы. Запрещаем операцию.
SQL_CREATE_FORBID_TRUNCATE_FN = """
CREATE OR REPLACE FUNCTION content.film_work_forbid_truncate() RETURNS trigger AS $func$
BEGIN
    RAISE EXCEPTION
        'TRUNCATE content.film_work запрещён: события удаления не попадут в outbox';
END;
$func$ LANGUAGE plpgsql
"""

SQL_CREATE_FORBID_TRUNCATE_TRIGGER = """
CREATE TRIGGER trg_film_work_no_truncate
BEFORE TRUNCATE ON content.film_work
FOR EACH STATEMENT EXECUTE FUNCTION content.film_work_forbid_truncate()
"""

# --- Backfill существующих фильмов -----------------------------------------
# CREATE TRIGGER берёт ShareRowExclusiveLock и блокирует записи в film_work,
# поэтому между этим INSERT и появлением триггера нет окна потери событий.
# На чистом volume фильмов нет — вставится ноль строк.
SQL_BACKFILL = """
INSERT INTO content.film_outbox (film_id, event_type, created_at)
SELECT id, 'upsert', now() FROM content.film_work
"""

SQL_DROP_CAPTURE_TRIGGER = (
    'DROP TRIGGER IF EXISTS trg_film_outbox ON content.film_work'
)
SQL_DROP_CAPTURE_FN = 'DROP FUNCTION IF EXISTS content.film_outbox_capture()'
SQL_DROP_FORBID_TRUNCATE_TRIGGER = (
    'DROP TRIGGER IF EXISTS trg_film_work_no_truncate ON content.film_work'
)
SQL_DROP_FORBID_TRUNCATE_FN = (
    'DROP FUNCTION IF EXISTS content.film_work_forbid_truncate()'
)


class Migration(migrations.Migration):

    dependencies = [
        ('movies', '0004_add_trigers'),
    ]

    operations = [
        migrations.CreateModel(
            name='FilmOutbox',
            fields=[
                ('id', models.BigAutoField(primary_key=True, serialize=False)),
                ('film_id', models.UUIDField(verbose_name='film id')),
                (
                    'event_type',
                    models.CharField(
                        choices=[
                            ('upsert', 'film created or updated'),
                            ('deleted', 'film deleted'),
                        ],
                        max_length=16,
                        verbose_name='event type',
                    ),
                ),
                (
                    'created_at',
                    models.DateTimeField(auto_now_add=True, verbose_name='created at'),
                ),
                (
                    'published_at',
                    models.DateTimeField(
                        blank=True, null=True, verbose_name='published at'
                    ),
                ),
            ],
            options={
                'verbose_name': 'film outbox event',
                'verbose_name_plural': 'film outbox events',
                'db_table': 'content"."film_outbox',
                'indexes': [
                    models.Index(
                        condition=models.Q(('published_at__isnull', True)),
                        fields=['id'],
                        name='idx_film_outbox_pending',
                    ),
                ],
            },
        ),
        migrations.RunSQL(
            sql=[
                SQL_CREATE_CAPTURE_FN,
                SQL_CREATE_CAPTURE_TRIGGER,
                SQL_CREATE_FORBID_TRUNCATE_FN,
                SQL_CREATE_FORBID_TRUNCATE_TRIGGER,
                SQL_BACKFILL,
            ],
            reverse_sql=[
                SQL_DROP_FORBID_TRUNCATE_TRIGGER,
                SQL_DROP_FORBID_TRUNCATE_FN,
                SQL_DROP_CAPTURE_TRIGGER,
                SQL_DROP_CAPTURE_FN,
            ],
        ),
    ]
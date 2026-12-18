from prometheus_client import Counter, Gauge, start_http_server

CONSUMED = Counter('ugc_sync_consumed_total', 'Прочитано событий', ['event_type'])
APPLIED = Counter('ugc_sync_applied_total', 'Применено событий', ['event_type'])
ERRORS = Counter('ugc_sync_errors_total', 'Ошибок обработки', ['stage'])
CASCADE_DELETED = Counter('ugc_sync_cascade_deleted_total', 'Удалено UGC по каскаду', ['table'])

LAG = Gauge('ugc_sync_consumer_lag', 'Лаг консьюмера', ['partition'])
REPLICA_TOTAL = Gauge('ugc_sync_films_replica_total', 'Фильмов в локальной реплике')
MISSING = Gauge('ugc_sync_films_missing', 'Есть в каталоге, нет в реплике (ложные 404)')
EXTRA = Gauge('ugc_sync_films_extra', 'Есть в реплике, нет в каталоге (пропущенные удаления)')
REPAIRED = Counter('ugc_sync_films_repaired_total', 'Добавлено сверкой')
RECONCILE_OK = Gauge('ugc_sync_reconcile_success', '1 если последняя сверка успешна')


def serve(port: int) -> None:
    start_http_server(port)

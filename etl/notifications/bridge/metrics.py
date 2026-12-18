"""Метрики моста.

lag считаем от ЗАКОММИЧЕННОГО оффсета: локальная позиция чтения врёт при
сбое коммита и показала бы «всё обработано», когда это не так.
"""

from prometheus_client import Counter, Gauge, start_http_server

CONSUMED = Counter('notifications_bridge_consumed_total', 'Прочитано сообщений', ['topic'])
APPLIED = Counter('notifications_bridge_applied_total', 'Результат обработки', ['topic', 'result'])
IGNORED = Counter('notifications_bridge_ignored_total', 'Пропущено (не наш формат/тип)', ['topic'])
ERRORS = Counter('notifications_bridge_errors_total', 'Ошибок', ['stage'])
REWINDS = Counter('notifications_bridge_rewinds_total', 'Откатов позиции чтения', ['topic'])
LAG = Gauge('notifications_bridge_consumer_lag', 'Лаг консьюмера', ['topic', 'partition'])


def serve(port: int) -> None:
    start_http_server(port)

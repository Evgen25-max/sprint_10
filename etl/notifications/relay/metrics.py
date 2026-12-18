"""Метрики релея.

pending и oldest — главные сигналы алертинга: растущий возраст старейшей
задачи означает, что заявки принимаются, но не уезжают (брокер лёг, релей
застрял на строке). Счётчик опубликованных сам по себе этого не показывает.
"""

from prometheus_client import Counter, Gauge, Histogram, start_http_server

PENDING = Gauge('notifications_relay_pending', 'Неопубликованных задач в outbox')
OLDEST = Gauge(
    'notifications_relay_oldest_pending_seconds',
    'Возраст самой старой неопубликованной задачи',
)
PUBLISHED = Counter('notifications_relay_published_total', 'Опубликовано задач', ['task_type'])
PARKED = Counter('notifications_relay_parked_total', 'Запарковано безнадёжных строк', ['reason'])
ERRORS = Counter('notifications_relay_errors_total', 'Ошибок публикации', ['stage'])
BATCH_LATENCY = Histogram('notifications_relay_batch_seconds', 'Время обработки пачки')


def serve(port: int) -> None:
    start_http_server(port)

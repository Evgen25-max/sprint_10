"""Метрики воркера.

retry и dead_letter разведены по причинам: рост dead_letter{reason=permanent}
— это дефект данных/шаблонов, а dead_letter{reason=exhausted} — деградация
внешней зависимости. Алертить нужно по-разному.
"""

from prometheus_client import Counter, Gauge, Histogram, start_http_server

CONSUMED = Counter('notifications_worker_consumed_total', 'Прочитано задач', ['target'])
SENT = Counter('notifications_worker_sent_total', 'Отправлено', ['channel', 'provider'])
SKIPPED = Counter('notifications_worker_skipped_total', 'Пропущено', ['channel', 'reason'])
FAILED = Counter('notifications_worker_failed_total', 'Завершено отказом', ['channel', 'reason'])
RETRIES = Counter('notifications_worker_retries_total', 'Отправлено на повтор', ['target', 'delay'])
DEAD_LETTER = Counter(
    'notifications_worker_dead_letter_total', 'Уведено в DLQ', ['target', 'reason']
)
DUPLICATES = Counter('notifications_worker_duplicates_total', 'Отсечено повторов', ['scope'])
CAMPAIGN_PAGES = Counter('notifications_worker_campaign_pages_total', 'Нарезано страниц')
CAMPAIGN_RECIPIENTS = Counter(
    'notifications_worker_campaign_recipients_total', 'Создано получателей'
)
DELIVER_LATENCY = Histogram('notifications_worker_deliver_seconds', 'Время доставки', ['channel'])
INFLIGHT = Gauge('notifications_worker_inflight', 'Задач в обработке')


def serve(port: int) -> None:
    start_http_server(port)

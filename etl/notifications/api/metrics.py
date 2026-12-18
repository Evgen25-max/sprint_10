"""Метрики приёма заявок. Метрики доставки — у воркера, outbox — у релея."""

from prometheus_client import Counter, start_http_server

EVENTS = Counter('notifications_api_events_total', 'Доменные события', ['source', 'result'])
NOTIFICATIONS = Counter(
    'notifications_api_notifications_created_total',
    'Создано уведомлений',
    ['channel', 'category'],
)
DEDUP = Counter('notifications_api_dedup_total', 'Отсечено дублей', ['scope'])
CAMPAIGNS = Counter('notifications_api_campaigns_created_total', 'Создано кампаний')
TEMPLATES = Counter(
    'notifications_api_templates_created_total', 'Создано версий шаблонов', ['channel']
)


def serve(port: int) -> None:
    start_http_server(port)

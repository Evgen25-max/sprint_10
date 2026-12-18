
"""Релей transactional outbox: content.film_outbox -> Kafka catalog.films.

Гарантии:
- at-least-once: published_at проставляется ТОЛЬКО после подтверждения брокера;
  сбой на любом шаге откатывает транзакцию, событие остаётся в очереди;
- порядок по фильму: key=film_id => одна партиция, внутри пачки порядок по id;
- несколько релеев безопасны: FOR UPDATE SKIP LOCKED разводит пачки.

Событие НЕ удаляется после отправки: published_at — журнал и защита
 от повторной публикации при рестарте.

Прогресс пишется через self.stdout.write, а не logger: management-команды
не зависят от LOGGING и вывод виден в docker compose logs всегда.
"""

import json
import logging
import os
import signal
import time

from confluent_kafka import Producer
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone as dj_timezone
from prometheus_client import Gauge, start_http_server

from movies.models import FilmOutbox

logger = logging.getLogger(__name__)

PENDING = Gauge('catalog_film_outbox_pending', 'Неотправленных событий в outbox')
OLDEST = Gauge(
    'catalog_film_outbox_oldest_pending_seconds',
    'Возраст самого старого неотправленного события',
)
PUBLISHED = Gauge('catalog_film_outbox_published_total', 'Опубликовано событий релеем')


class Command(BaseCommand):
    help = 'Публикует события справочника фильмов из outbox в Kafka'

    def add_arguments(self, parser):
        parser.add_argument('--batch-size', type=int, default=200)
        parser.add_argument('--poll-interval', type=float, default=1.0)
        parser.add_argument('--metrics-port', type=int, default=9103)
        parser.add_argument('--once', action='store_true', help='Одна пачка и выход')

    def handle(self, *args, **options):
        topic = os.environ['CATALOG_FILMS_TOPIC']
        bootstrap = os.environ['KAFKA_BOOTSTRAP_SERVERS']
        batch_size = options['batch_size']
        poll_interval = options['poll_interval']

        producer = Producer(
            {
                'bootstrap.servers': bootstrap,
                'acks': 'all',
                'enable.idempotence': True,
                'compression.type': 'lz4',
                'linger.ms': 20,
                'message.timeout.ms': 10000,
            }
        )

        start_http_server(options['metrics_port'])
        self.stdout.write(
            self.style.SUCCESS(f'Relay запущен: topic={topic} bootstrap={bootstrap}')
        )

        stopping = {'flag': False}

        def _stop(signum, frame):
            stopping['flag'] = True
            self.stdout.write(f'Получен сигнал {signum}, останавливаюсь')

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

        sent_total = 0
        try:
            while not stopping['flag']:
                try:
                    sent = self._publish_batch(producer, topic, batch_size)
                except Exception:
                    logger.exception('Пачка не опубликована, события остались в очереди')
                    self.stdout.write(self.style.ERROR('Пачка не опубликована, повтор'))
                    sent = 0
                sent_total += sent
                PUBLISHED.set(sent_total)
                pending, oldest = self._report_backlog()

                if sent:
                    self.stdout.write(
                        f'пачка: +{sent}, всего {sent_total}, '
                        f'в очереди {pending}, '
                        f'возраст oldest {oldest:.1f}s'
                    )

                if options['once']:
                    break
                if sent == 0:
                    time.sleep(poll_interval)
        finally:
            producer.flush(10)
            self.stdout.write(f'Relay остановлен, опубликовано {sent_total} событий')

    def _publish_batch(self, producer: Producer, topic: str, batch_size: int) -> int:
        with transaction.atomic():
            rows = list(
                FilmOutbox.objects.select_for_update(skip_locked=True)
                .filter(published_at__isnull=True)
                .order_by('id')[:batch_size]
            )
            if not rows:
                return 0

            for row in rows:
                payload = {
                    'schema_version': 1,
                    'event_id': row.id,
                    'event_type': row.event_type,
                    'film_id': str(row.film_id),
                    'occurred_at': row.created_at.isoformat(),
                }
                producer.produce(
                    topic,
                    key=str(row.film_id),
                    value=json.dumps(payload).encode('utf-8'),
                )

            remaining = producer.flush(30)
            if remaining:
                # Брокер не подтвердил часть сообщений — откатываем всю пачку.
                raise RuntimeError(f'Kafka не подтвердила {remaining} сообщений')

            FilmOutbox.objects.filter(id__in=[r.id for r in rows]).update(
                published_at=dj_timezone.now()
            )
        return len(rows)

    def _report_backlog(self) -> tuple[int, float]:
        pending = FilmOutbox.objects.filter(published_at__isnull=True)
        count = pending.count()
        PENDING.set(count)
        oldest = pending.order_by('id').values_list('created_at', flat=True).first()
        if oldest is None:
            OLDEST.set(0)
            return count, 0.0
        age = (dj_timezone.now() - oldest).total_seconds()
        OLDEST.set(age)
        return count, age
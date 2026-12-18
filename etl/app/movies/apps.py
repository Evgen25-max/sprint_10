
import logging
import os
import sys

from django.apps import AppConfig

logger = logging.getLogger(__name__)


def should_instrument() -> bool:
    """
    Определяет, нужно ли включать OpenTelemetry-инструментацию.

    Отключаем для management-команд (migrate, shell, test и т.д.),
    потому что у них нет HTTP-контекста, а Jaeger может быть недоступен
    (тесты, локальный dev). Ретраи экспорта засоряют вывод.

    Исключение: runserver — это dev-сервер, для него инструментация нужна.
    """
    # sys.argv[0] обычно содержит путь к manage.py для management-команд
    if os.path.basename(sys.argv[0]) == 'manage.py':
        if len(sys.argv) < 2:
            return False
        command = sys.argv[1]
        # runserver и runserver_plus (django-extensions) — HTTP-серверы
        return command in ('runserver', 'runserver_plus')
    # WSGI/ASGI-серверы (gunicorn, uvicorn) — инструментация нужна
    return True


class MoviesConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'movies'

    def ready(self):
        if not should_instrument():
            logger.debug('OpenTelemetry instrumentation skipped for management command')
            return

        # Всё внутри try: и импорт, и патчинг.
        try:
            import psycopg2  # noqa: F401  — гарантируем импорт ДО патчинга
            from opentelemetry.instrumentation.psycopg2 import Psycopg2Instrumentor

            Psycopg2Instrumentor().instrument()
            logger.info('psycopg2 instrumented for OpenTelemetry')
        except Exception as exc:
            logger.warning('psycopg2 instrument skipped: %s', exc)
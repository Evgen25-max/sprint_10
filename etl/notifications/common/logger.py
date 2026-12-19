"""Логи с request_id и маскированием персональной информации.

Фильтр вешается на handlers, а не на logger: так он ловит и записи
сторонних библиотек (httpx, aio_pika), которые пишут URL с токенами.
"""

from __future__ import annotations

import logging
import logging.config
import os
import re
from pathlib import Path

from common.context import get_request_id

LOG_FORMAT = '%(asctime)s - %(name)s - %(levelname)s - [%(request_id)s] - %(message)s'

# Порядок важен: сначала пары key=value и токены, иначе email/телефон
# внутри них замаскируются частично и оставят хвост секрета в логе.
_SECRET_KV = re.compile(
    r'(?i)\b(password|passwd|secret|pepper|token|api[_-]?key|authorization)\s*[=:]\s*\S+'
)
_JWT = re.compile(r'\beyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-\.]+')
_BEARER = re.compile(r'(?i)\bbearer\s+[A-Za-z0-9._\-]+')
_EMAIL = re.compile(r'[\w.+-]+@[\w-]+\.[\w.-]+')
# Телефон — только с '+' или российской '8': иначе регулярка съедала бы
# даты и timestamp'ы прямо в тексте логов.
_PHONE = re.compile(r'(\+\d[\d\s().-]{7,}\d|\b8\d{10}\b)')


def mask_pii(text: str) -> str:
    """Используется и фильтром, и перед записью ошибки в DLQ/БД."""
    text = _SECRET_KV.sub(lambda m: f'{m.group(1)}=***', text)
    text = _JWT.sub('***', text)
    text = _BEARER.sub('Bearer ***', text)
    text = _EMAIL.sub('***@***', text)
    text = _PHONE.sub('***', text)
    return text


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = get_request_id() or '-'
        return True


def _mask_arg(value):
    """Исключения форматируются в %s уже ПОСЛЕ фильтра (ревью №5).

    logger.error('...: %s', exc) передаёт объект Exception, а не строку:
    без этой ветки текст провайдера с адресом получателя утекал бы в лог
    мимо маскирования. Приводим к строке и маскируем здесь.
    """
    if isinstance(value, BaseException):
        return mask_pii(str(value))
    if isinstance(value, str):
        return mask_pii(value)
    return value


class PiiMaskingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = mask_pii(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {k: _mask_arg(v) for k, v in record.args.items()}
            else:
                record.args = tuple(_mask_arg(a) for a in record.args)
        return True


def configure_logging(level: str = 'INFO', service: str = 'notifications') -> None:
    """Вызывается точкой входа, а не при импорте.

    Иначе alembic/management-команды поднимали бы файловый handler и падали
    на read-only ФС — та же причина, по которой в movies/apps.py инструментация
    отключается для manage.py.
    """
    handlers: dict = {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
            'filters': ['request_id', 'pii'],
        },
    }
    active = ['console']
    log_dir = Path(os.getenv('NOTIFICATIONS_LOG_DIR', 'logs'))
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        handlers['file'] = {
            'class': 'logging.handlers.RotatingFileHandler',
            'formatter': 'verbose',
            'filters': ['request_id', 'pii'],
            'filename': str(log_dir / f'{service}.log'),
            'maxBytes': 10 * 1024 * 1024,
            'backupCount': 5,
            'encoding': 'utf-8',
        }
        active.append('file')
    except OSError:
        # Логи в stdout важнее файлового журнала: процесс должен стартовать.
        pass
    logging.config.dictConfig(
        {
            'version': 1,
            'disable_existing_loggers': False,
            'filters': {
                'request_id': {'()': 'common.logger.RequestIdFilter'},
                'pii': {'()': 'common.logger.PiiMaskingFilter'},
            },
            'formatters': {
                'verbose': {'format': LOG_FORMAT},
                'access': {
                    '()': 'uvicorn.logging.AccessFormatter',
                    'fmt': "%(levelprefix)s %(client_addr)s - '%(request_line)s' %(status_code)s",
                },
            },
            'handlers': handlers,
            'loggers': {
                'sqlalchemy.engine': {'level': 'WARNING', 'propagate': False},
                'aio_pika': {'level': 'WARNING'},
                'aiormq': {'level': 'WARNING'},
                'aiokafka': {'level': 'WARNING'},
                'httpx': {'level': 'WARNING'},
                'uvicorn.error': {'level': 'INFO'},
                'uvicorn.access': {'level': 'INFO', 'handlers': ['console'], 'propagate': False},
            },
            'root': {'level': level, 'handlers': active},
        }
    )

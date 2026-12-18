"""Трассировка процессов без HTTP-сервера.

У воркера нет FastAPI-инструментации, поэтому спан создаётся вручную с
родителем из AMQP-заголовков: иначе цепочка рвётся на очереди и в Jaeger
видны два несвязанных трейса вместо одного.

Экспортёр 'none' отключает только отправку, но НЕ пропагацию: заголовки
должны ходить и на тестовом стенде без Jaeger.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from opentelemetry import propagate, trace
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace import SpanKind, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from common.messaging import headers_str

logger = logging.getLogger(__name__)
_configured = False


def configure_tracer(
    service_name: str,
    *,
    exporter: str = 'otlp',
    endpoint: str = 'http://jaeger:4317',
    engine: Any = None,
) -> None:
    global _configured
    if _configured:
        return

    propagate.set_global_textmap(TraceContextTextMapPropagator())

    if exporter != 'none':
        try:
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

            provider = TracerProvider(
                resource=Resource(attributes={SERVICE_NAME: service_name}),
                sampler=ALWAYS_ON,
            )
            provider.add_span_processor(
                BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, insecure=True))
            )
            trace.set_tracer_provider(provider)
        except Exception as exc:  # noqa: BLE001
            logger.warning('Трассировка не настроена: %s', exc)

    _instrument(engine)
    _configured = True


def _instrument(engine: Any) -> None:
    """Инструментация опциональна: отсутствие пакета не должно ронять процесс."""
    try:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

        HTTPXClientInstrumentor().instrument()
    except Exception as exc:  # noqa: BLE001
        logger.debug('httpx не инструментирован: %s', exc)
    if engine is not None:
        try:
            from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

            SQLAlchemyInstrumentor().instrument(
                engine=engine, tracer_provider=trace.get_tracer_provider()
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug('sqlalchemy не инструментирован: %s', exc)


@contextmanager
def consumer_span(
    name: str,
    headers: Mapping[str, Any] | None,
    attributes: Mapping[str, Any] | None = None,
) -> Iterator[trace.Span]:
    """Спан обработки сообщения, дочерний к спану публикатора."""
    context = propagate.extract(headers_str(dict(headers or {})))
    tracer = trace.get_tracer(__name__)
    with tracer.start_as_current_span(name, context=context, kind=SpanKind.CONSUMER) as span:
        for key, value in (attributes or {}).items():
            # Только скаляры и без PII: контакты в спаны не пишем.
            if isinstance(value, str | int | float | bool):
                span.set_attribute(key, value)
        try:
            yield span
        except Exception as exc:
            span.set_status(StatusCode.ERROR, type(exc).__name__)
            span.record_exception(exc)
            raise

import logging
import uuid

from opentelemetry import trace
from opentelemetry.trace import StatusCode
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

logger = logging.getLogger(__name__)


class RequestIDMiddleware(BaseHTTPMiddleware):
    """X-Request-Id: берём из заголовка, иначе генерируем. Возвращаем всегда."""

    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get('X-Request-Id') or str(uuid.uuid4())
        request.state.request_id = request_id

        span = trace.get_current_span()
        if span.is_recording():
            span.set_attribute('http.request_id', request_id)

        try:
            response = await call_next(request)
            response.headers['X-Request-Id'] = request_id
            if response.status_code >= 400:
                span.set_status(StatusCode.ERROR)
            return response
        except Exception as exc:
            span.set_status(StatusCode.ERROR)
            span.record_exception(exc)
            raise

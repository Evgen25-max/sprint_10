"""X-Request-Id и rate limiting."""

from __future__ import annotations

import logging
import math
import time
import uuid
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import StatusCode
from redis.asyncio import Redis
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from common.context import bind_request_id, new_request_id, reset_request_id
from common.http_ip import trusted_client_ip

logger = logging.getLogger(__name__)


class RequestIDMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get('X-Request-Id') or new_request_id()
        request.state.request_id = request_id
        token = bind_request_id(request_id)
        span = trace.get_current_span()
        if span.is_recording():
            span.set_attribute('http.request_id', request_id)
        try:
            response = await call_next(request)
            response.headers['X-Request-Id'] = request_id
            if response.status_code >= 400 and span.is_recording():
                span.set_status(StatusCode.ERROR)
            return response
        except Exception as exc:
            if span.is_recording():
                span.set_status(StatusCode.ERROR)
                span.record_exception(exc)
            raise
        finally:
            reset_request_id(token)


_RATE_LIMIT_LUA = """
local key       = KEYS[1]
local now_ms    = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit     = tonumber(ARGV[3])
local member    = ARGV[4]
redis.call('ZREMRANGEBYSCORE', key, '-inf', now_ms - window_ms)
local count = redis.call('ZCARD', key)
local allowed = 0
if count < limit then
  redis.call('ZADD', key, now_ms, member)
  count = count + 1
  allowed = 1
end
redis.call('PEXPIRE', key, window_ms + 1000)
local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
local reset_ms
if oldest[2] then
  reset_ms = tonumber(oldest[2]) + window_ms
else
  reset_ms = now_ms + window_ms
end
return {allowed, limit - count, reset_ms}
"""


class RateLimitMiddleware(BaseHTTPMiddleware):
    EXEMPT_PREFIXES = (
        '/health',
        '/api/v1/notifications/docs',
        '/api/v1/notifications/redoc',
        '/api/v1/notifications/openapi.json',
    )

    def __init__(
        self,
        app,
        max_requests: int = 300,
        window_seconds: int = 60,
        degraded_cooldown_seconds: float = 5.0,
    ) -> None:
        super().__init__(app)
        self.max_requests = max_requests
        self.window = window_seconds
        self._cooldown = degraded_cooldown_seconds
        self._degraded_until = 0.0
        self._script: Any = None
        self._script_client: Redis | None = None

    def _get_script(self, client: Redis) -> Any:
        if self._script is None or self._script_client is not client:
            self._script = client.register_script(_RATE_LIMIT_LUA)
            self._script_client = client
        return self._script

    async def dispatch(self, request: Request, call_next):
        if any(request.url.path.startswith(p) for p in self.EXEMPT_PREFIXES):
            return await call_next(request)
        client: Redis | None = getattr(request.app.state, 'ratelimit_redis', None)
        if client is None or time.monotonic() < self._degraded_until:
            return await call_next(request)

        key = f'ratelimit:notifications:{trusted_client_ip(request)}'
        try:
            now_ms = int(time.time() * 1000)
            member = f'{now_ms}:{uuid.uuid4().hex[:8]}'
            result = await self._get_script(client)(
                keys=[key],
                args=[now_ms, self.window * 1000, self.max_requests, member],
            )
            allowed, remaining, reset_ms = (int(value) for value in result)
        except Exception as exc:  # noqa: BLE001
            self._degraded_until = time.monotonic() + self._cooldown
            logger.warning(
                'Rate-limit Redis недоступен, fail-open на %.1fs: %s', self._cooldown, exc
            )
            return await call_next(request)

        self._degraded_until = 0.0
        if not allowed:
            retry_after = max(1, math.ceil(reset_ms / 1000 - time.time()))
            return JSONResponse(
                status_code=429,
                content={'detail': 'Too Many Requests', 'retry_after': retry_after},
                headers={
                    'Retry-After': str(retry_after),
                    'X-RateLimit-Limit': str(self.max_requests),
                    'X-RateLimit-Remaining': '0',
                },
            )
        response = await call_next(request)
        response.headers['X-RateLimit-Limit'] = str(self.max_requests)
        response.headers['X-RateLimit-Remaining'] = str(remaining)
        return response

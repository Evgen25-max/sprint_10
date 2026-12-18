"""Минимальный stub для internal API auth-service."""

import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

INTERNAL_KEY = os.environ['INTERNAL_API_KEY']
PORT = int(os.getenv('STUB_PORT', '8000'))

VERSIONS: dict[str, int] = {}
UUID_PART = r'([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})'
VERSION_PATH = re.compile(rf'/api/v1/internal/users/{UUID_PART}/token-version')
STUB_PATH = re.compile(rf'/stub/users/{UUID_PART}')


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def _reply(self, code: int, payload: dict | None = None) -> None:
        body = b'' if payload is None else json.dumps(payload).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == '/health':
            self._reply(200, {'status': 'ok'})
            return
        match = VERSION_PATH.fullmatch(self.path)
        if match is None:
            self._reply(404, {'detail': 'Not found'})
            return
        if self.headers.get('X-Internal-Key') != INTERNAL_KEY:
            self._reply(403, {'detail': 'Invalid or missing internal API key'})
            return
        user_id = match.group(1)
        if user_id not in VERSIONS:
            self._reply(404, {'detail': 'Пользователь не найден'})
            return
        self._reply(200, {'user_id': user_id, 'token_version': VERSIONS[user_id]})

    def do_PUT(self) -> None:
        """Тестовый хук: задать версию пользователя."""
        match = STUB_PATH.fullmatch(self.path)
        if match is None:
            self._reply(404, {'detail': 'Not found'})
            return
        length = int(self.headers.get('Content-Length', '0'))
        data = json.loads(self.rfile.read(length) or b'{}')
        VERSIONS[match.group(1)] = int(data['token_version'])
        self._reply(204)

    def log_message(self, *args) -> None:
        """Гасим access-лог, чтобы не шуметь в выводе тестов."""


if __name__ == '__main__':
    ThreadingHTTPServer(('0.0.0.0', PORT), Handler).serve_forever()

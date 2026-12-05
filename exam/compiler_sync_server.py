import hmac
import json
import logging
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import BoundedSemaphore

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'atomm_lms.settings')

import django

django.setup()

from django.conf import settings

from .compiler_sync_auth import compiler_sync_token
from .sandbox import SandboxUnavailable, run_sandboxed

logger = logging.getLogger(__name__)
execution_slots = BoundedSemaphore(settings.COMPILER_MAX_CONCURRENT)
MAX_REQUEST_SIZE = 1024 * 1024


class CompilerSyncHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/health':
            self._send_json(200, {'status': 'ok'})
        else:
            self._send_json(404, {'error': 'Not found'})

    def do_POST(self):
        if self.path != '/execute':
            self._send_json(404, {'error': 'Not found'})
            return

        expected_token = f'Bearer {compiler_sync_token(settings.SECRET_KEY)}'
        provided_token = self.headers.get('Authorization', '')
        if not hmac.compare_digest(provided_token, expected_token):
            self._send_json(403, {'error': 'Forbidden'})
            return

        try:
            request_size = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            self._send_json(400, {'error': 'Invalid content length'})
            return
        if request_size <= 0 or request_size > MAX_REQUEST_SIZE:
            self._send_json(413, {'error': 'Request body is too large or empty'})
            return

        try:
            payload = json.loads(self.rfile.read(request_size).decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {'error': 'Invalid JSON request'})
            return
        language = payload.get('language') if isinstance(payload, dict) else None
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get('code'), str)
            or not isinstance(language, str)
            or language.lower().strip() != 'java'
        ):
            self._send_json(400, {'error': 'Invalid Java compiler request'})
            return

        if not execution_slots.acquire(blocking=False):
            self._send_json(503, {'error': 'The compiler is busy. Please try again shortly.'})
            return
        try:
            result = run_sandboxed(payload)
        except SandboxUnavailable:
            logger.exception('Synchronous Java sandbox is unavailable')
            self._send_json(503, {'error': 'The compiler is temporarily unavailable.'})
        except RuntimeError:
            logger.exception('Synchronous Java sandbox execution failed')
            self._send_json(500, {'error': 'The compiler could not complete this request.'})
        else:
            self._send_json(200, result)
        finally:
            execution_slots.release()

    def _send_json(self, status_code, data):
        body = json.dumps(data).encode('utf-8')
        self.send_response(status_code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format_string, *args):
        logger.info('compiler-sync %s - %s', self.address_string(), format_string % args)


def main():
    host = os.environ.get('COMPILER_SYNC_HOST', '0.0.0.0')
    port = int(os.environ.get('COMPILER_SYNC_PORT', '8081'))
    server = ThreadingHTTPServer((host, port), CompilerSyncHandler)
    logger.info('Synchronous compiler service listening on %s:%s', host, port)
    server.serve_forever()


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    main()

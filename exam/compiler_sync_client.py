import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings

from .compiler_sync_auth import compiler_sync_token


class CompilerSyncError(RuntimeError):
    def __init__(self, message, status_code=503):
        super().__init__(message)
        self.status_code = status_code


def execute_java_synchronously(payload):
    request = Request(
        settings.COMPILER_SYNC_URL,
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'Content-Type': 'application/json',
            'Authorization': f'Bearer {compiler_sync_token(settings.SECRET_KEY)}',
        },
        method='POST',
    )
    try:
        with urlopen(
            request,
            timeout=settings.COMPILER_SANDBOX_WALL_TIMEOUT + 5,
        ) as response:
            result = json.loads(response.read().decode('utf-8'))
    except HTTPError as exc:
        if exc.code in (429, 503):
            raise CompilerSyncError(
                'The compiler is busy or temporarily unavailable. Please try again shortly.',
                status_code=503,
            ) from exc
        raise CompilerSyncError(
            'The compiler could not process this request.',
            status_code=502,
        ) from exc
    except (TimeoutError, URLError) as exc:
        raise CompilerSyncError(
            'The compiler is temporarily unavailable. Please try again shortly.',
            status_code=503,
        ) from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CompilerSyncError(
            'The compiler returned an invalid response.',
            status_code=502,
        ) from exc

    if not isinstance(result, dict):
        raise CompilerSyncError(
            'The compiler returned an invalid response.',
            status_code=502,
        )
    return result

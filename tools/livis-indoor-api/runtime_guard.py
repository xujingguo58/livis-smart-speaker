"""Bound shared-credential lock waits and default Xiaomi HTTP timeouts."""
import fcntl
import time
from contextlib import contextmanager
from pathlib import Path

LOCK_WAIT_SECONDS = 5.0
HTTP_TIMEOUT = (5, 8)  # connect and per-read limits, not a total-operation deadline


@contextmanager
def credential_lock(auth_path, timeout=LOCK_WAIT_SECONDS):
    path = Path(auth_path).parent / '.mijia.lock'
    deadline = time.monotonic() + timeout
    with path.open('a') as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('米家授权锁等待超时')
                time.sleep(min(0.05, remaining))
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def configure_http_timeouts():
    """Set defaults for requests made by mijiaAPI without changing explicit timeouts."""
    import requests
    original = requests.sessions.Session.request
    if getattr(original, '_livis_timeout_guard', False):
        return

    def guarded(session, method, url, **kwargs):
        if kwargs.get('timeout') is None:
            kwargs['timeout'] = HTTP_TIMEOUT
        return original(session, method, url, **kwargs)

    guarded._livis_timeout_guard = True
    requests.sessions.Session.request = guarded

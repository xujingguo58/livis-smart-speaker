#!/usr/local/bin/python
"""Hold the shared credential lock for the lifetime of a mijiaAPI invocation."""
import os
import runpy
import sys
from pathlib import Path
from runtime_guard import configure_http_timeouts, credential_lock

def main():
    path = Path(os.environ.get('MIJIA_AUTH', '/data/mijia-test-auth.json'))
    try:
        with credential_lock(path):
            configure_http_timeouts()
            sys.argv[0] = 'mijiaAPI'
            runpy.run_module('mijiaAPI', run_name='__main__')
    except TimeoutError:
        print('LIVIS_MCP lock_timeout', file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

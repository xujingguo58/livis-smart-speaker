#!/usr/local/bin/python
"""Hold the shared credential lock for the lifetime of a mijiaAPI invocation."""
import fcntl
import os
import sys
from pathlib import Path

path = Path(os.environ.get('MIJIA_AUTH', '/data/mijia-test-auth.json'))
lock = (path.parent / '.mijia.lock').open('a')
fcntl.flock(lock, fcntl.LOCK_EX)
os.set_inheritable(lock.fileno(), True)
os.execv('/usr/local/bin/mijiaAPI', ['/usr/local/bin/mijiaAPI', *sys.argv[1:]])

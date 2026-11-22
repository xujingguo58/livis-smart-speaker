#!/usr/bin/env python3
"""Run the local API and its Tunnel as a single restartable service."""
import signal
import subprocess
import sys
import time


def main():
    processes = []
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        processes.append(subprocess.Popen([
            sys.executable, '/app/server.py', '--bind', '0.0.0.0',
            '--token-file', '/data/indoor-api-token', '--sources', '/data/indoor-sources.json',
            '--mijia-auth', '/data/mijia-test-auth.json',
        ]))
        processes.append(subprocess.Popen([
            '/usr/local/bin/cloudflared', 'tunnel', '--no-autoupdate', 'run',
            '--token-file', '/run/secrets/tunnel_token',
        ]))
        processes.append(subprocess.Popen([sys.executable, '/app/xiaozhi_pipe.py']))
        while not stopping:
            for process in processes:
                if process.poll() is not None:
                    print('A service exited; stopping container for restart', flush=True)
                    return 1
            time.sleep(0.5)
        return 0
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        deadline = time.monotonic() + 8
        for process in processes:
            try:
                process.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == '__main__':
    sys.exit(main())

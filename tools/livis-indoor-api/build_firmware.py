#!/usr/bin/env python3
"""Build the Livis board with private indoor API Kconfig options."""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True, help='Indoor API HTTPS URL, without credentials or query')
    parser.add_argument('--token-file', type=Path, default=Path(__file__).parent / 'data/indoor-api-token')
    parser.add_argument('--interval', type=int, default=120, help='Polling interval in seconds (60–3600)')
    args = parser.parse_args()
    try:
        url = urlsplit(args.url)
        valid_url = (url.scheme == 'https' and url.hostname and not url.username and not url.password
                     and not url.query and not url.fragment and not any(c.isspace() for c in args.url))
        _ = url.port  # Validate an explicitly supplied port.
    except ValueError:
        valid_url = False
    if not valid_url or len(args.url) > 512:
        parser.error('URL must be HTTPS without credentials, query or fragment')
    if not 60 <= args.interval <= 3600:
        parser.error('interval must be between 60 and 3600 seconds')
    token = args.token_file.read_text(encoding='utf-8').strip()
    if len(token) < 32 or len(token) > 256 or not re.fullmatch(r'[A-Za-z0-9._~-]+', token):
        parser.error('token file must contain a valid ASCII bearer token of 32–256 characters')

    root = Path(__file__).resolve().parents[2]
    firmware = root / 'firmware/xiaozhi-esp32'
    board = firmware / 'main/boards/lckfb/szpi-esp32s3'
    config = json.loads((board / 'livis.json').read_text(encoding='utf-8'))
    options = config['builds'][0]['sdkconfig_append']
    options.extend([f'CONFIG_LIVIS_INDOOR_URL={json.dumps(args.url)}',
                    f'CONFIG_LIVIS_INDOOR_TOKEN={json.dumps(token)}',
                    f'CONFIG_LIVIS_INDOOR_INTERVAL_SECONDS={args.interval}'])
    private = board / 'livis-private.json'
    try:
        fd = os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise SystemExit('Private build config already exists; inspect it before removing it')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(config, stream, ensure_ascii=False, indent=2)
        process = subprocess.Popen(
            [sys.executable, '-u', 'scripts/build.py', 'lckfb/szpi-esp32s3',
             '--config', private.name, '--name', 'lichuang-dev'],
            cwd=firmware, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors='replace', bufsize=1)
        for line in process.stdout:
            print(line.replace(token, '[REDACTED]'), end='', flush=True)
        return process.wait()
    finally:
        private.unlink(missing_ok=True)


if __name__ == '__main__':
    sys.exit(main())

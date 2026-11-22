#!/usr/bin/env python3
"""Download the pinned cloudflared release binaries into vendor/ for image builds."""
import argparse
import hashlib
import sys
import urllib.request
from pathlib import Path

VERSION = '2026.11.1'
# Keep these in sync with the ARG defaults in Dockerfile.
PINS = {
    'cloudflared-linux-amd64': '97bb3b02d23a5980fc9c15a1a270e692da1923f103f920d5b16d4931d5ab55e7',
    'cloudflared-linux-arm64': 'b155cec3e48e489cfb8e5c602769fb8c771083018d8881d68b4d18a791567c5a',
    'cloudflared-linux-armhf': '32a51ca738fe577a488fe312e5ad01773c601dcc4e0c5133d76a3c4881be29a4',
}
BASE_URL = 'https://github.com/cloudflare/cloudflared/releases/download'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--arch', choices=[*PINS, 'all'], default='all',
                        help='Only fetch one architecture (default: all)')
    args = parser.parse_args()
    names = list(PINS) if args.arch == 'all' else [args.arch]
    # urllib honours http_proxy/https_proxy environment variables automatically.
    out_dir = Path(__file__).parent / 'vendor'
    out_dir.mkdir(exist_ok=True)
    for name in names:
        target = out_dir / name
        if target.exists():
            print(f'{name}: already present, skip')
            continue
        print(f'{name}: downloading {VERSION} ...')
        with urllib.request.urlopen(f'{BASE_URL}/{VERSION}/{name}', timeout=300) as response:
            data = response.read()
        digest = hashlib.sha256(data).hexdigest()
        if digest != PINS[name]:
            sys.exit(f'{name}: checksum mismatch: {digest}')
        target.write_bytes(data)
        print(f'{name}: verified ({len(data)} bytes)')
    print('vendor/ ready')


if __name__ == '__main__':
    main()

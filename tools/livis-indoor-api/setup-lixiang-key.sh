#!/bin/bash
set -euo pipefail
# Run as root on the deployment host. Never replace an existing key.
test "$(id -u)" = 0 || { echo '请以 root 运行' >&2; exit 1; }
install -d -m 0700 /etc/livis-indoor-api
if [ ! -e /etc/livis-indoor-api/lixiang-key.cred ]; then
    umask 077
    temp_credential=$(mktemp /etc/livis-indoor-api/.lixiang-key.XXXXXX)
    trap 'rm -f "$temp_credential"' EXIT
    # Generate and encrypt in memory: no plaintext key is written to disk.
    systemd-creds setup
    openssl rand 32 | systemd-creds encrypt --with-key=host --name=livis-key - "$temp_credential"
    mv "$temp_credential" /etc/livis-indoor-api/lixiang-key.cred
    trap - EXIT
fi
install -m 0644 "$(dirname "$0")/livis-key.service" /etc/systemd/system/livis-key.service
systemctl daemon-reload
systemctl enable livis-key.service
systemctl start livis-key.service
test -s /run/livis-indoor-api/key

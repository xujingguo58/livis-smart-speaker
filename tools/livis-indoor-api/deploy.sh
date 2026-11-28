#!/bin/sh
# Test -> build -> smoke test the image -> deploy with hard failure gating at every step.
set -e
cd "$(dirname "$0")"

python3 -m unittest discover -p 'test_*.py' > /tmp/livis_tests.log 2>&1 || {
  tail -20 /tmp/livis_tests.log
  echo "== TESTS FAILED, aborting =="
  exit 1
}
grep -vE "NotOpenSSL|warnings.warn|ResourceWarning" /tmp/livis_tests.log | tail -3
echo "== tests ok, building =="

docker buildx build --platform linux/arm64 -t livis-indoor-api:arm64-resident --load . > /tmp/livis_build.log 2>&1
echo "== build ok, smoke testing the image =="
python3 smoke_image.py livis-indoor-api:arm64-resident
echo "== smoke ok, transferring =="

docker save livis-indoor-api:arm64-resident | gzip | \
  ssh -o BatchMode=yes -i "$HOME/.ssh/livis_opipc2" root@192.168.2.15 \
    'gunzip | docker load && docker tag livis-indoor-api:arm64-resident livis-indoor-api:local && \
     cd /opt/livis-indoor-api && LIVIS_UID=1000 LIVIS_GID=1000 docker compose up -d 2>&1 | tail -1'
echo "== deploy ok =="

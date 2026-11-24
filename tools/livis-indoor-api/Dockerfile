ARG CLOUDFLARED_VERSION=2026.11.1
ARG CLOUDFLARED_AMD64_SHA256=97bb3b02d23a5980fc9c15a1a270e692da1923f103f920d5b16d4931d5ab55e7
ARG CLOUDFLARED_ARM64_SHA256=b155cec3e48e489cfb8e5c602769fb8c771083018d8881d68b4d18a791567c5a
ARG CLOUDFLARED_ARMHF_SHA256=32a51ca738fe577a488fe312e5ad01773c601dcc4e0c5133d76a3c4881be29a4

FROM python:3.12-slim AS build
ARG TARGETARCH
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ARG APT_MIRROR=
# armv7 has no manylinux wheels for pillow/pycryptodome; compile them here.
RUN if [ -n "$APT_MIRROR" ]; then \
        sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources; \
    fi && \
    if [ "$TARGETARCH" = "arm" ]; then \
        apt-get update && apt-get install -y --no-install-recommends \
            build-essential libjpeg-dev zlib1g-dev && rm -rf /var/lib/apt/lists/*; \
    fi
RUN pip wheel --wheel-dir /wheels --no-cache-dir --index-url "$PIP_INDEX_URL" \
        'mijiaAPI[mcp]==5.0.0' 'fastmcp==4.2.4' 'mcp==2.3.0' 'websockets==15.0.1' \
        'requests==2.32.5' 'bcrypt==4.3.0' 'cryptography==50.0.2'

FROM python:3.12-slim
ARG TARGETARCH
ARG CLOUDFLARED_AMD64_SHA256
ARG CLOUDFLARED_ARM64_SHA256
ARG CLOUDFLARED_ARMHF_SHA256
COPY vendor/ /vendor/
RUN set -eux; \
    case "$TARGETARCH" in \
        amd64) bin=cloudflared-linux-amd64; sum="$CLOUDFLARED_AMD64_SHA256" ;; \
        arm64) bin=cloudflared-linux-arm64; sum="$CLOUDFLARED_ARM64_SHA256" ;; \
        arm)   bin=cloudflared-linux-armhf;  sum="$CLOUDFLARED_ARMHF_SHA256" ;; \
        *) echo "unsupported architecture: $TARGETARCH"; exit 1 ;; \
    esac; \
    echo "$sum  /vendor/$bin" | sha256sum -c -; \
    install -m 0755 "/vendor/$bin" /usr/local/bin/cloudflared; \
    rm -rf /vendor
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir --no-index --find-links=/wheels \
        'mijiaAPI[mcp]==5.0.0' 'fastmcp==4.2.4' 'mcp==2.3.0' 'websockets==15.0.1' \
        'requests==2.32.5' 'bcrypt==4.3.0' 'cryptography==50.0.2' \
    && rm -rf /wheels
WORKDIR /app
COPY server.py /app/server.py
COPY supervisor.py /app/supervisor.py
COPY mijia_bridge.py xiaozhi_pipe.py runtime_guard.py /app/
COPY lixiang_login.py lixiang_mcp.py lixiang_service.py lixiang_store.py /app/
COPY lixiang_protocol/ /app/lixiang_protocol/
COPY --chmod=0755 mijia_locked.py /app/mijia_locked.py
ENV PYTHONUNBUFFERED=1 HOME=/data MIJIA_COMMAND=/app/mijia_locked.py MIJIA_AUTH=/data/mijia-test-auth.json \
    XDG_CACHE_HOME=/tmp/cache XDG_DATA_HOME=/tmp/share XDG_CONFIG_HOME=/tmp/config
USER 1000:1000
ENTRYPOINT ["python", "/app/supervisor.py"]

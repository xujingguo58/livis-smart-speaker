FROM cloudflare/cloudflared@sha256:e613aadbc2d9511785d2e67a86b0c8ac18dd63a3f9af0d06faf04cbfdcb35f2d AS cloudflared
FROM python:3.12-slim
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
RUN pip install --no-cache-dir --index-url "$PIP_INDEX_URL" 'mijiaAPI[mcp]==5.0.0' 'fastmcp==4.2.4' 'mcp==2.3.0' 'websockets==15.0.1'
WORKDIR /app
COPY server.py /app/server.py
COPY supervisor.py /app/supervisor.py
COPY mijia_bridge.py xiaozhi_pipe.py runtime_guard.py /app/
COPY --chmod=0755 mijia_locked.py /app/mijia_locked.py
COPY --from=cloudflared /usr/local/bin/cloudflared /usr/local/bin/cloudflared
ENV PYTHONUNBUFFERED=1 HOME=/data MIJIA_COMMAND=/app/mijia_locked.py MIJIA_AUTH=/data/mijia-test-auth.json \
    XDG_CACHE_HOME=/tmp/cache XDG_DATA_HOME=/tmp/share XDG_CONFIG_HOME=/tmp/config
USER 1000:1000
ENTRYPOINT ["python", "/app/supervisor.py"]

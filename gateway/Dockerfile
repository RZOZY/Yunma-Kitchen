FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    procps \
    && rm -rf /var/lib/apt/lists/*

# Optional cloudflared binary for one-click *.trycloudflare.com quick tunnel
# (non-fatal if offline/restricted network during build)
RUN arch="$(uname -m)" && \
    case "$arch" in \
      x86_64|amd64) cf_arch="amd64" ;; \
      aarch64|arm64) cf_arch="arm64" ;; \
      *) cf_arch="" ;; \
    esac && \
    if [ -n "$cf_arch" ]; then \
      curl -fsSL --connect-timeout 10 --max-time 60 \
        -o /usr/local/bin/cloudflared \
        "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${cf_arch}" \
        && chmod +x /usr/local/bin/cloudflared \
        || { rm -f /usr/local/bin/cloudflared; echo "[warn] cloudflared install skipped"; }; \
    fi

COPY gateway/requirements.txt /app/gateway/requirements.txt
RUN pip install --no-cache-dir -r /app/gateway/requirements.txt

COPY gateway/ /app/gateway/
WORKDIR /app/gateway

EXPOSE 3001

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD curl -sf "http://127.0.0.1:${GATEWAY_PORT:-3001}/healthz" || exit 1

CMD ["python", "gateway.py"]

# Saudagar — always-on Telegram polling worker.
# Python for the app + Node 20 for the Claude Agent SDK's bundled CLI.
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates gnupg \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && apt-get purge -y curl gnupg && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/saudagar
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY scripts ./scripts
COPY pytest.ini .

# SQLite + generated documents live on this path — mount a volume here so the
# books survive redeploys (Railway: volume at /srv/saudagar/var).
ENV SAUDAGAR_DB=/srv/saudagar/var/saudagar.db
# The container runs as root (Railway volumes are root-owned); Claude Code
# refuses --dangerously-skip-permissions as root unless it knows it's in a
# sandboxed container. This flag is that signal.
ENV IS_SANDBOX=1
RUN mkdir -p /srv/saudagar/var

CMD ["python", "-m", "app.main"]

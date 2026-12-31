# The public demo only (app/demo). The local application is started with start.ps1, without Docker.
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DEMO_HOST=0.0.0.0 PORT=10000 MALLOC_ARENA_MAX=2
WORKDIR /srv
COPY requirements-demo.txt .
RUN pip install --no-cache-dir -r requirements-demo.txt
# The voices the visitor's browser speaks with: fetched here, checked by their SHA-256 sums, never kept in git.
COPY scripts/demo_voices.py scripts/
RUN python scripts/demo_voices.py /srv/data/demo-voices
COPY app app
COPY config config
COPY deploy/seed deploy/seed
RUN useradd --system demo
USER demo
EXPOSE 10000
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s CMD python -c "import os,urllib.request as u;u.urlopen('http://127.0.0.1:%s/healthz'%os.environ['PORT'],timeout=4)"
# DEMO_STORE_URL and DEMO_STORE_KEY are set on the host, never in the image.
CMD ["python", "-m", "app.demo.server"]

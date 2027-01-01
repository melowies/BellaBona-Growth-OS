# The public demo only (app/demo). The local application is started with start.ps1, without Docker.
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DEMO_HOST=0.0.0.0 PORT=10000 MALLOC_ARENA_MAX=2
# Quick search: the visitor's browser asks the map services, Wikidata is the server's fallback (named in the privacy notice).
ENV DEMO_BROWSER_MAP=1 DEMO_WIKIDATA=1
# Research of chosen companies (docs/CLOUD_AI.md). AI_GATEWAY_KEY is set on the host, never here; without it the rules read alone.
ENV DEMO_CITY_RESEARCH=1 AI_GATEWAY_URL=https://lunchbenefit-ai.pages.dev
WORKDIR /srv
COPY requirements-demo.txt .
RUN pip install --no-cache-dir -r requirements-demo.txt
# The voices the visitor's browser speaks with: fetched here, checked by their SHA-256 sums, never kept in git.
COPY scripts/demo_voices.py scripts/
RUN python scripts/demo_voices.py /srv/data/demo-voices
COPY app app
COPY config config
COPY deploy/seed deploy/seed
# A cold start on the free plan has a tenth of a processor, so everything that can be done once is done here:
# the databases are unpacked, and Python is compiled (the slim image ships without bytecode for its standard library).
RUN python -c "import gzip,pathlib;[p.with_suffix('').write_bytes(gzip.decompress(p.read_bytes())) for p in pathlib.Path('deploy/seed').glob('*.db.gz')]"
RUN python -m compileall -q -j 0 --invalidation-mode unchecked-hash /usr/local/lib/python3.11 app > /dev/null || true
# The main pages are rendered now and served from memory, so a first view does not wait for the small host.
RUN python -m app.demo.warm
RUN useradd --system demo
USER demo
EXPOSE 10000
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s CMD python -c "import os,urllib.request as u;u.urlopen('http://127.0.0.1:%s/healthz'%os.environ['PORT'],timeout=4)"
# DEMO_STORE_URL and DEMO_STORE_KEY are set on the host, never in the image.
CMD ["python", "-m", "app.demo.server"]

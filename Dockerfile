FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir pillow==10.2.0 \
 && useradd --uid 1000 app && install -d -o app /data

WORKDIR /app
COPY alerter/alerter.py alerter/summary.py alerter/history.py alerter/cards.py alerter/demo_data.py ./
COPY alerter/assets ./assets

ENV ALERTER_CONFIG=/config.json ALERTER_STATE=/data/state.json PYTHONDONTWRITEBYTECODE=1
USER app
VOLUME /data

# the state file is rewritten every cycle
HEALTHCHECK --interval=1m --start-period=5m --retries=2 \
  CMD ["python", "-c", "import os,sys,time; sys.exit(time.time() - os.path.getmtime('/data/state.json') > 900)"]

CMD ["python", "alerter.py"]

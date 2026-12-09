FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 TRADY_DB_PATH=/data/trady.sqlite
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
COPY config ./config
RUN pip install --no-cache-dir '.[agents]' && useradd --create-home trady && mkdir /data && chown trady /data
USER trady
VOLUME /data
# Standard: Paper Trading (virtuelles Geld). Echte Orders sind im Code doppelt gesperrt.
CMD ["trady", "paper"]

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 TRADY_CONFIG_DIR=/app/config
WORKDIR /app
# Erst die fest gepinnten Abhaengigkeiten aus dem Lockfile, dann das Paket selbst ohne weitere Aufloesung.
COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock
COPY pyproject.toml README.md ./
COPY src ./src
COPY config ./config
RUN pip install --no-cache-dir --no-deps . && useradd --create-home trady
USER trady
# TRADY_ENV und TRADY_DATABASE_URL kommen als Secrets vom Server, nie aus dem Image.
# Standard: Schema pruefen bzw. aktualisieren, dann Paper Trading (virtuelles Geld).
CMD ["sh", "-c", "trady db upgrade && trady paper"]

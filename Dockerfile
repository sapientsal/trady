FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 TRADY_CONFIG_DIR=/app/config
WORKDIR /app
# Erst die fest gepinnten Abhaengigkeiten aus dem Lockfile (nur Laufzeit, jede Datei mit Pruefsumme),
# dann das Paket selbst ohne weitere Aufloesung. Test- und Pruefwerkzeuge kommen nicht ins Image.
COPY requirements-runtime.lock ./
RUN pip install --no-cache-dir --require-hashes -r requirements-runtime.lock
COPY pyproject.toml README.md ./
COPY src ./src
COPY config ./config
RUN pip install --no-cache-dir --no-deps . && useradd --create-home trady
USER trady
# TRADY_ENV und TRADY_DATABASE_URL kommen als Secrets vom Server, nie aus dem Image.
# Standard: nur das Schema pruefen bzw. aktualisieren. Jeder Dienst setzt seinen Befehl selbst (docs/DEPLOY.md).
# Paper Trading startet nie von allein: `trady paper` verlangt die Freigabe durch einen Menschen.
CMD ["trady", "db", "upgrade"]

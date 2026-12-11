FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 TRADY_CONFIG_DIR=/app/config
WORKDIR /app
# pg_dump/pg_restore 16 fuer die taegliche Sicherung (trady backup), passend zum Datenbank-Server 16.
# Aus dem offiziellen PostgreSQL-Paketarchiv; der Schluessel wird gegen seinen bekannten Fingerabdruck geprueft.
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
 && install -d /usr/share/postgresql-common/pgdg \
 && curl -fsSL -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc https://www.postgresql.org/media/keys/ACCC4CF8.asc \
 && gpg --show-keys --with-colons /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
    | grep -q '^fpr:::::::::B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8:$' \
 && . /etc/os-release \
 && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt ${VERSION_CODENAME}-pgdg main" \
    > /etc/apt/sources.list.d/pgdg.list \
 && apt-get update && apt-get install -y --no-install-recommends postgresql-client-16 \
 && apt-get purge -y curl gnupg && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*
ENV PATH="/usr/lib/postgresql/16/bin:${PATH}"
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

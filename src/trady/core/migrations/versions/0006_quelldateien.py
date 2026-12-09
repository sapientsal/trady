"""Quelldateien: unveraendert abgelegte Dateien fremder Datenquellen (z. B. Krakens Kerzen-Archiv).

Jede Datei steht mit Pruefsumme, Groesse und Herkunft (Archiv und dessen Pruefsumme) in ``source_files``.
Die Tabelle ist nur anfuegbar: eine Datei mit anderem Inhalt ist eine neue Datenversion, keine Aenderung.

Revision ID: 0006
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

SCHEMA = """
CREATE TABLE source_files (
    id BIGSERIAL PRIMARY KEY,
    account_id BIGINT NOT NULL DEFAULT 0 REFERENCES accounts(id),   -- Marktdaten gehoeren dem Systemkonto
    source TEXT NOT NULL,              -- z. B. kraken
    archive TEXT NOT NULL,             -- Name des Archivs, aus dem die Datei stammt
    archive_sha256 TEXT NOT NULL,
    name TEXT NOT NULL,                -- Dateiname im Archiv
    sha256 TEXT NOT NULL,
    bytes BIGINT NOT NULL,
    market TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    n_rows BIGINT NOT NULL,
    first_ts BIGINT,
    last_ts BIGINT,
    usable BOOLEAN NOT NULL,           -- Datenpruefung bestanden und Kerzen uebernommen
    note TEXT NOT NULL DEFAULT '',
    stored_path TEXT NOT NULL,
    imported_ts BIGINT NOT NULL,
    UNIQUE (source, name, sha256)
);
"""


def upgrade() -> None:
    op.execute(SCHEMA)
    op.execute("CREATE TRIGGER source_files_immutable BEFORE UPDATE OR DELETE ON source_files"
               " FOR EACH ROW EXECUTE FUNCTION trady_immutable()")
    op.execute("CREATE TRIGGER source_files_no_truncate BEFORE TRUNCATE ON source_files"
               " FOR EACH STATEMENT EXECUTE FUNCTION trady_immutable()")


def downgrade() -> None:
    op.execute("DROP TABLE source_files")

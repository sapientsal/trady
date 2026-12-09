"""Zustand der simulierten Boerse im Paper-Betrieb (Bauplan V1.1 final, A: ``paper`` = echte Daten, simulierte
Ausfuehrung). Die Paper-Boerse speichert ihr Orderbuch, ihre Ausfuehrungen und ihren Kontostand hier, damit sie
einen Neustart des Handelsprozesses uebersteht wie eine echte Boerse. Dazu Spalten fuer den neuen Order-Weg.

Revision ID: 0009
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

SCHEMA = """
CREATE TABLE sim_venue_state (
    account_id BIGINT NOT NULL REFERENCES accounts(id),
    mode TEXT NOT NULL CHECK (mode IN ('dev', 'paper')),
    state_json TEXT NOT NULL,
    updated_ts BIGINT NOT NULL,
    PRIMARY KEY (account_id, mode)
);

-- Neuer Order-Weg: erwarteter Kurs (Drift) und geplanter Stop eines Einstiegs stehen an der Order
ALTER TABLE osm_orders ADD COLUMN expected_price NUMERIC;
ALTER TABLE osm_orders ADD COLUMN stop_price NUMERIC;
-- Buchungen der Engine verweisen auf die Ausfuehrung der Boerse, aus der sie stammen
ALTER TABLE trades ADD COLUMN osm_order_id BIGINT REFERENCES osm_orders(id);
ALTER TABLE trades ADD COLUMN fill_id TEXT;
CREATE UNIQUE INDEX idx_trades_fill ON trades (account_id, mode, fill_id) WHERE fill_id IS NOT NULL;
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    op.execute("DROP INDEX idx_trades_fill")
    op.execute("ALTER TABLE trades DROP COLUMN fill_id")
    op.execute("ALTER TABLE trades DROP COLUMN osm_order_id")
    op.execute("ALTER TABLE osm_orders DROP COLUMN stop_price")
    op.execute("ALTER TABLE osm_orders DROP COLUMN expected_price")
    op.execute("DROP TABLE sim_venue_state")

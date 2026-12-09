"""Zwischenspeicher (kv) je Konto: der Schluessel ist nur noch zusammen mit der Konto-ID eindeutig.

Anlass: Pruefbericht Phase 0, Fund F8. Bisher war ``key`` allein der Primaerschluessel, die
Konto-ID stand nur im Schluesseltext.

Revision ID: 0003
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE kv DROP CONSTRAINT kv_pkey")
    # Bestehende Eintraege tragen das Konto im Schluesseltext. Sie werden dem Konto zugeordnet; der
    # Schluesseltext bleibt, wie er ist (der Code liest ihn unveraendert weiter).
    for pattern, part in (("^(paper|live|paper_funded):[0-9]+(:|$)", 2), ("^learning:last:[0-9]+:", 3)):
        op.execute(f"""
            UPDATE kv SET account_id = split_part(key, ':', {part})::bigint
            WHERE key ~ '{pattern}'
              AND CASE WHEN key ~ '{pattern}' THEN split_part(key, ':', {part})::bigint END IN (SELECT id FROM accounts)
        """)
    op.execute("ALTER TABLE kv ADD PRIMARY KEY (account_id, key)")


def downgrade() -> None:
    op.execute("ALTER TABLE kv DROP CONSTRAINT kv_pkey")
    op.execute("ALTER TABLE kv ADD PRIMARY KEY (key)")

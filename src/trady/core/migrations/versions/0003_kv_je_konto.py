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
    # Bestehende Eintraege der Handels-Engine tragen das Konto im Schluessel (paper:1:... / paper_funded:1)
    op.execute("""
        UPDATE kv SET account_id = split_part(key, ':', 2)::bigint
        WHERE key ~ '^(paper|live|paper_funded):[0-9]+(:|$)'
          AND split_part(key, ':', 2)::bigint IN (SELECT id FROM accounts)
    """)
    op.execute("ALTER TABLE kv ADD PRIMARY KEY (account_id, key)")


def downgrade() -> None:
    op.execute("ALTER TABLE kv DROP CONSTRAINT kv_pkey")
    op.execute("ALTER TABLE kv ADD PRIMARY KEY (key)")

"""Jeder Aufruf eines Sprachmodells vollstaendig protokolliert (Bauplan V1.1 K): Quelle (Eingabe), Prompt-Version,
feste Modellversion, Antwort, Antwortzeit, Kosten. Auch Aufrufe ohne Urteil (Fehler, Zeitueberschreitung).

Revision ID: 0010
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

SCHEMA = """
ALTER TABLE agent_costs ADD COLUMN prompt_version TEXT NOT NULL DEFAULT '';   -- Pruefsumme der Anweisung (System-Prompt)
ALTER TABLE agent_costs ADD COLUMN input_text TEXT NOT NULL DEFAULT '';       -- was das Modell bekam (fremde Daten, gekuerzt)
ALTER TABLE agent_costs ADD COLUMN response_json TEXT;                       -- Antwort, NULL ohne Antwort
ALTER TABLE agent_costs ADD COLUMN latency_ms INTEGER;                       -- Antwortzeit
ALTER TABLE agent_costs ADD COLUMN error TEXT;                               -- warum es kein Urteil gab, sonst NULL
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    for column in ("error", "latency_ms", "response_json", "input_text", "prompt_version"):
        op.execute(f"ALTER TABLE agent_costs DROP COLUMN {column}")

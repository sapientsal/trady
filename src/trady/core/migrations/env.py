"""Alembic-Umgebung. Die Verbindung kommt aus ``trady.core.db.upgrade``, nie aus einer Datei mit Zugangsdaten."""

from alembic import context

connection = context.config.attributes["connection"]
context.configure(connection=connection, target_metadata=None, transaction_per_migration=True)
with context.begin_transaction():
    context.run_migrations()

"""DepScout's Postgres store for assessment runs (Phase 3, ADR-0006).

Postgres is the source of truth for runs: every state change is a row update. This package holds
the tables (``depscout_store.tables``) and their Alembic migrations (``depscout-migrate``). The
App API and the agent workers both use it; neither imports the other.
"""

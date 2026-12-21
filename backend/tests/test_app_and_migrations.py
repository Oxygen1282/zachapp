"""
App-level checks (health route, CORS) and the database migrations
(models match the migrated schema; full downgrade/upgrade round trip).
"""

import os

import pytest
from sqlalchemy import create_engine, text

from conftest import APP_DIR, MAINTENANCE_URL_SYNC, TEST_DATABASE_URL
from db.database import Base


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

async def test_health_route(client):
    r = await client.get("/")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


async def test_cors_allows_configured_frontend(client):
    r = await client.options("/jobs/", headers={
        "Origin": "http://localhost:5173",
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization",
    })
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert r.headers["access-control-allow-credentials"] == "true"


async def test_cors_trims_spaces_in_origin_list(client):
    # CORS_ORIGINS is "http://localhost:5173, http://frontend.test" (note the space).
    r = await client.options("/jobs/", headers={
        "Origin": "http://frontend.test", "Access-Control-Request-Method": "GET"})
    assert r.headers.get("access-control-allow-origin") == "http://frontend.test"


async def test_cors_rejects_unknown_origin(client):
    r = await client.options("/jobs/", headers={
        "Origin": "http://evil.example", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in r.headers


# ---------------------------------------------------------------------------
# Migrations
# ---------------------------------------------------------------------------

def _alembic_config():
    from alembic.config import Config
    cfg = Config(os.path.join(APP_DIR, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(APP_DIR, "alembic"))
    return cfg


def test_models_match_migrated_schema(test_database):
    """After `alembic upgrade head`, the database must look exactly like the
    SQLAlchemy models — i.e. nobody changed a model without a migration.
    EXPECTED TO FAIL until fixed: invoices.public_token was migrated as a unique
    constraint + plain index, but the model declares one unique index."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    import main  # noqa: F401  (imports every model onto Base.metadata)

    engine = create_engine(TEST_DATABASE_URL.replace("+asyncpg", "+psycopg2"))
    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn, opts={"compare_type": True})
        diff = compare_metadata(ctx, Base.metadata)
    engine.dispose()
    assert diff == [], f"Models and migrations disagree: {diff}"


def test_migrations_downgrade_and_upgrade_cleanly(test_database, monkeypatch):
    """Every migration's downgrade works, and the chain can be rebuilt from zero.
    EXPECTED TO FAIL until fixed: 0a79b5e7a5f4 and b2571d601275 call
    op.drop_constraint(None, ...) in downgrade, which Postgres can't run."""
    from alembic import command

    scratch = "zachapp_migration_check"
    maint = create_engine(MAINTENANCE_URL_SYNC, isolation_level="AUTOCOMMIT")
    with maint.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{scratch}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{scratch}"'))

    url = TEST_DATABASE_URL.rsplit("/", 1)[0] + f"/{scratch}"
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.chdir(APP_DIR)
    cfg = _alembic_config()
    try:
        command.upgrade(cfg, "head")
        command.downgrade(cfg, "base")
        command.upgrade(cfg, "head")
    finally:
        with maint.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{scratch}" WITH (FORCE)'))
        maint.dispose()


def test_single_migration_head():
    """Two branches with separate heads means two people made migrations in parallel."""
    from alembic.script import ScriptDirectory
    heads = ScriptDirectory.from_config(_alembic_config()).get_heads()
    assert len(heads) == 1, f"Multiple alembic heads: {heads}"

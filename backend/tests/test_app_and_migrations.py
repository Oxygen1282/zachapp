"""
App-level checks (health route, CORS) and the database migrations
(models match the migrated schema; full downgrade/upgrade round trip).
"""

import os
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import CompileError

from conftest import APP_DIR, MAINTENANCE_URL_SYNC, TEST_DATABASE_URL
from db.database import Base
from conftest import assert_not_found, business_year, known_bug, racy_known_bug  # noqa: F401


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


@known_bug("invoices.public_token: migration made constraint + plain index, model declares one unique index")
def test_models_match_migrated_schema(test_database):
    """After `alembic upgrade head`, the database must look exactly like the
    SQLAlchemy models — i.e. nobody changed a model without a migration.
    Known bug (see the known_bug mark): invoices.public_token was migrated as a unique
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


def _scratch_database(name):
    maint = create_engine(MAINTENANCE_URL_SYNC, isolation_level="AUTOCOMMIT")
    with maint.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    return maint, TEST_DATABASE_URL.rsplit("/", 1)[0] + f"/{name}"


def _seed_every_table(sync_url):
    """One realistic row (or more) in every table, all linked together."""
    from sqlalchemy.orm import Session

    from models.client import Client
    from models.client_address import ClientAddress
    from models.estimate import Estimate
    from models.estimate_item import EstimateItem
    from models.invoice import Invoice
    from models.invoice_item import InvoiceItem
    from models.item import Item
    from models.job import Job
    from models.job_finances import JobFinances
    from models.material import Material
    from models.notification import Notification
    from models.notification_read import NotificationRead
    from models.scheduled_job import ScheduledJob
    from models.tax_location import TaxLocation
    from models.timesheet import Timesheet
    from models.user import User

    now = datetime.now(timezone.utc)
    eng = create_engine(sync_url)
    with Session(eng) as s:
        u = User(name="U", permissions="Employee", email="u@x.com", password_hash="x",
                 pay_type="Hourly", pay_rate=20.0, is_active=True)
        c = Client(name="C", email="c@x.com", last_modified=now)
        c.addresses.append(ClientAddress(street="1 Main St", city="Akron", state="OH",
                                         zip="44321"))
        t = TaxLocation(name="Akron", percentage=6.75)
        s.add_all([u, c, t, Item(name="House Wash"), Material(name="Soap")])
        s.flush()
        j = Job(client_id=c.id, address="1 Main St", job_type="Rad Power Washing",
                status="Scheduled", last_modified=now)
        s.add(j)
        s.flush()
        e = Estimate(client_id=c.id, job_id=j.id, address="1 Main St",
                     job_type="Rad Power Washing", public_token="est-token",
                     tax_location_id=t.id, last_modified=now)
        e.items.append(EstimateItem(name="House Wash", unit_price=100.0, quantity=1))
        i = Invoice(job_id=j.id, public_token="inv-token", invoice_number="2026001",
                    status="Sent", tax_location_id=t.id, last_modified=now)
        i.items.append(InvoiceItem(name="House Wash", unit_price=100.0, quantity=1))
        n = Notification(type="Invoices", notification_message="m", audience="owner")
        s.add_all([e, i, n])
        s.flush()
        s.add_all([
            NotificationRead(notification_id=n.id, user_id=u.id),
            Timesheet(user_id=u.id, date=now.date(), clock_in=now, break_time=0),
            ScheduledJob(job_name="S", job_start_date=now, job_end_date=now, employees=[u.id]),
            JobFinances(job_id=j.id, money_in=100.0, materials_out={"Soap": 5.0},
                        employees_out=[]),
        ])
        s.commit()
    eng.dispose()


# The revision the data check steps back to. Everything after it is re-run on
# a full database. It is fixed (not "-1") so that adding two migrations at
# once still tests both. Move it forward now and then, never past the newest
# migration that has already been deployed.
DATA_CHECK_BASE_REVISION = "bd3d7d9f39dc"


def _row_counts(sync_url):
    """Row count of every table that exists right now (alembic's own excluded)."""
    eng = create_engine(sync_url)
    with eng.connect() as conn:
        tables = conn.execute(text(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_name <> 'alembic_version'")).scalars().all()
        counts = {t: conn.execute(text(f'SELECT count(*) FROM "{t}"')).scalar_one() for t in tables}
    eng.dispose()
    return counts


def test_latest_migration_runs_on_a_populated_database(test_database, monkeypatch):
    """Migrations normally only run on the empty test database. A new required
    column with no default would pass there and fail on the real, full one.
    So: fill every table, step back to DATA_CHECK_BASE_REVISION, note how many
    rows each table holds, apply the newer migrations again with the data in
    place, and check no table lost rows. Tables created by the newer
    migrations don't exist at the base, so they are allowed to come back empty."""
    import main  # noqa: F401  (registers every model)
    from alembic import command

    scratch = "zachapp_migration_data_check"
    maint, url = _scratch_database(scratch)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.chdir(APP_DIR)
    cfg = _alembic_config()
    sync_url = url.replace("+asyncpg", "+psycopg2")
    try:
        command.upgrade(cfg, "head")
        _seed_every_table(sync_url)
        command.downgrade(cfg, DATA_CHECK_BASE_REVISION)
        before = _row_counts(sync_url)
        assert before and all(n >= 1 for n in before.values()), \
            f"the seed should fill every table that exists at the base: {before}"
        command.upgrade(cfg, "head")
        after = _row_counts(sync_url)
        for table, n in before.items():
            assert after.get(table) == n, f"{table} had {n} rows, now {after.get(table)}"
    finally:
        with maint.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{scratch}" WITH (FORCE)'))
        maint.dispose()


@known_bug("migrations 0a79b5e7a5f4 and b2571d601275 drop an unnamed constraint in downgrade",
           raises=CompileError)
def test_migrations_downgrade_and_upgrade_cleanly(test_database, monkeypatch):
    """Every migration's downgrade works, and the chain can be rebuilt from zero.
    Known bug (see the known_bug mark): 0a79b5e7a5f4 and b2571d601275 call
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

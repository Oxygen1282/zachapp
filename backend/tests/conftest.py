"""
Shared test setup for the ZachApp backend suite.

What lives here:
  * Environment overrides (test database URL, fake secrets) — set BEFORE any app
    module is imported, because the app reads its config at import time.
  * Creation of the `zachapp_test` database + `alembic upgrade head` once per run.
  * A clean database for every test (all tables truncated, ids reset).
  * An HTTP client that talks to the real FastAPI app in-process.
  * Owner / Manager / Employee users and their auth headers.
  * Fakes for email (Resend) and Stripe, and a temp folder for real PDFs.
  * Small factory helpers for seeding rows directly.

Run (from the host):
    docker compose exec backend conda run -n myapp pytest tests                # quick
    docker compose exec backend conda run -n myapp pytest tests \
        --cov=/app/app --cov-config=/app/tests/.coveragerc --cov-report=term-missing
"""

import os
import sys

# ---------------------------------------------------------------------------
# 1. Environment — must happen before importing anything from the app.
# ---------------------------------------------------------------------------

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.abspath(os.path.join(TESTS_DIR, "..", "app"))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

TEST_DB_NAME = "zachapp_test"

_real_url = os.environ.get(
    "DATABASE_URL", "postgresql+asyncpg://user:password@db:5432/zachapp"
)
# Swap only the database name; keep host/user/password from the real config.
_server_part, _real_db_name = _real_url.rsplit("/", 1)
if _real_db_name.split("?")[0] == TEST_DB_NAME:
    raise RuntimeError("DATABASE_URL already points at the test database")
TEST_DATABASE_URL = f"{_server_part}/{TEST_DB_NAME}"
MAINTENANCE_URL_SYNC = f"{_server_part}/postgres".replace("+asyncpg", "+psycopg2")

os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["SECRET_KEY"] = "test-secret-key"
# Empty keys = email/Stripe "not configured". Tests that need them configured
# flip the module flags explicitly, so nothing real can ever be called by accident.
os.environ["RESEND_API_KEY"] = ""
os.environ["STRIPE_SECRET_KEY"] = ""
os.environ["STRIPE_WEBHOOK_SECRET"] = "whsec_test_secret"
os.environ["FRONTEND_BASE_URL"] = "http://frontend.test"
os.environ["MAIL_FROM"] = "actionrequired@radpw.com"
os.environ["MAIL_FROM_NAME"] = "Rad Power Washing"
os.environ["MAIL_REPLY_TO"] = "zachr@radpw.com"
os.environ["CORS_ORIGINS"] = "http://localhost:5173, http://frontend.test"

# ---------------------------------------------------------------------------
# 2. Imports (app modules now see the test environment).
# ---------------------------------------------------------------------------

import hashlib
import hmac
import io
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
import time_machine
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

import main as app_main
from db.database import Base, get_db
from core.security import create_access_token, hash_password
from services.email_service import EmailResult

from models.user import User
from models.client import Client
from models.client_address import ClientAddress
from models.job import Job
from models.tax_location import TaxLocation
from models.timesheet import Timesheet
from models.notification import Notification

app = app_main.app

DEFAULT_PASSWORD = "password123"

# The business is in Akron, Ohio (Eastern time). Agreed rule: "which day it is"
# (timesheet dates, dates printed on PDFs, the year in estimate/invoice
# numbers) follows business local time, while storage stays UTC.
BUSINESS_TZ = ZoneInfo("America/New_York")


def business_year() -> str:
    """The year estimate/invoice numbers should use right now."""
    return str(datetime.now(BUSINESS_TZ).year)


# ---------------------------------------------------------------------------
# Shared assertion helpers.
# ---------------------------------------------------------------------------

def known_bug(reason: str, raises=AssertionError):
    """Mark a test that fails today because of a known bug.

    strict=True: while the bug exists the test shows as 'xfailed' (suite stays
    green). Once the bug is fixed the test 'XPASS'es and the run goes RED, as a
    reminder to delete this mark so the test protects the fix from then on.

    raises: only this kind of failure counts as "the known bug". Anything else
    (a typo in the test, a crash in a fixture) fails the run instead of hiding
    behind the mark. Known bugs show up as failed asserts, so AssertionError is
    the default; pass another exception only when the bug itself raises it.
    """
    return pytest.mark.xfail(strict=True, raises=raises, reason=reason)


def racy_known_bug(reason: str):
    """Like known_bug, for tests that fire requests at the same moment.

    Those depend on the requests really colliding, and on a busy machine they
    sometimes don't, so the test passes by luck. strict=False lets that lucky
    pass through instead of turning the run red. Once the bug is fixed, the
    test passes every time; then swap this mark for nothing at all.
    """
    return pytest.mark.xfail(strict=False, raises=AssertionError, reason=reason)


def assert_not_found(r, detail: str | None = None):
    """A 404 produced by the app ("Job not found"), not FastAPI's own 404 for a
    route that doesn't exist (detail "Not Found"). Without this, renaming or
    deleting a route would still make every 'not found' test pass."""
    assert r.status_code == 404, r.text
    body = r.json()
    assert body.get("detail") != "Not Found", "route missing: got FastAPI's default 404"
    if detail is not None:
        assert body["detail"] == detail


def pdf_text(source) -> str:
    """Text a customer would see in a PDF (bytes or a file path)."""
    import pypdf

    if isinstance(source, (str, os.PathLike)):
        with open(source, "rb") as f:
            source = f.read()
    reader = pypdf.PdfReader(io.BytesIO(source))
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    return text.replace("\xa0", " ")      # non-breaking spaces -> plain spaces


def pdf_image_count(source) -> int:
    import pypdf

    if isinstance(source, (str, os.PathLike)):
        with open(source, "rb") as f:
            source = f.read()
    reader = pypdf.PdfReader(io.BytesIO(source))
    return sum(len(page.images) for page in reader.pages)


# ---------------------------------------------------------------------------
# The clock. time-machine moves the clock for the whole process (datetime,
# date.today, time.time), so it works however the app reads the time: in each
# service, or through one shared helper such as business_now().
# ---------------------------------------------------------------------------

# Every test runs at an ordinary moment: Monday June 15, 2026, 2 p.m. in Akron.
# The clock still ticks from there. Without this, tests that expect this
# year's number would go red on New Year's Eve evening (when the UTC year and
# the Akron year differ) and in any run near midnight.
STEADY_NOW = datetime(2026, 6, 15, 18, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def steady_clock():
    with time_machine.travel(STEADY_NOW, tick=True):
        yield


def clock_at(at: datetime):
    """Stop the clock at `at` for a `with` block (nested inside steady_clock).

    Make login headers INSIDE the block (auth_header(user)): a token made at
    STEADY_NOW can count as expired at a later frozen moment."""
    return time_machine.travel(at, tick=False)


# ---------------------------------------------------------------------------
# 3. Database: create once per run, truncate after every test.
# ---------------------------------------------------------------------------

def _create_test_database() -> None:
    """Drop + recreate zachapp_test, then build the schema with Alembic."""
    maint = create_engine(MAINTENANCE_URL_SYNC, isolation_level="AUTOCOMMIT")
    with maint.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{TEST_DB_NAME}"'))
        # Throwaway database: don't wait for each commit to hit the disk.
        # (Big speed-up on Docker Desktop volumes; never use outside tests.)
        conn.execute(text(f'ALTER DATABASE "{TEST_DB_NAME}" SET synchronous_commit = off'))
    maint.dispose()

    from alembic import command
    from alembic.config import Config

    cfg = Config(os.path.join(APP_DIR, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(APP_DIR, "alembic"))
    cwd = os.getcwd()
    os.chdir(APP_DIR)           # alembic.ini uses prepend_sys_path = .
    try:
        command.upgrade(cfg, "head")
    finally:
        os.chdir(cwd)


@pytest.fixture(scope="session", autouse=True)
def test_database():
    _create_test_database()
    yield


@pytest_asyncio.fixture
async def engine(test_database):
    eng = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    yield eng
    # Clean slate for the next test. DELETE (children first) + resetting the id
    # sequences is much faster than TRUNCATE for a handful of rows, because
    # TRUNCATE creates new table files every time.
    async with eng.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            await conn.execute(text(f'DELETE FROM "{table.name}"'))
        await conn.execute(text(
            "SELECT setval(c.oid, 1, false) FROM pg_class c WHERE c.relkind = 'S'"))
    await eng.dispose()


@pytest_asyncio.fixture
async def session_factory(engine):
    return sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


@pytest_asyncio.fixture
async def db(session_factory):
    """A session for seeding rows and checking the database directly."""
    async with session_factory() as session:
        yield session


@pytest_asyncio.fixture
async def client(session_factory):
    """HTTP client wired to the real app, using the test database."""

    async def _override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    # raise_app_exceptions=False: an unhandled crash becomes a 500 response,
    # exactly like the real server, instead of blowing up inside the test.
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


async def reload(db: AsyncSession, model, pk, *options):
    """Fetch a row fresh from the database (ignores anything cached in `db`)."""
    from sqlalchemy import select

    stmt = select(model).where(model.id == pk).execution_options(populate_existing=True)
    if options:
        stmt = stmt.options(*options)
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


# ---------------------------------------------------------------------------
# 4. Users + auth headers.
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def password_hash():
    # bcrypt is deliberately slow; hash the shared test password only once.
    return hash_password(DEFAULT_PASSWORD)


@pytest_asyncio.fixture
async def make_user(db, password_hash):
    counter = {"n": 0}

    async def _make(
        permissions="Employee",
        name=None,
        email=None,
        pay_type=None,
        pay_rate=None,
        is_active=True,
    ) -> User:
        counter["n"] += 1
        n = counter["n"]
        user = User(
            name=name or f"{permissions} {n}",
            permissions=permissions,
            email=email or f"{permissions.lower()}{n}@test.com",
            password_hash=password_hash,
            pay_type=pay_type,
            pay_rate=pay_rate,
            is_active=is_active,
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
        return user

    return _make


def auth_header(user: User) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user.id, user.permissions)}"}


@pytest_asyncio.fixture
async def owner(make_user):
    return await make_user("Owner", name="Zach Owner", email="owner@test.com")


@pytest_asyncio.fixture
async def manager(make_user):
    return await make_user("Manager", name="Mia Manager", email="manager@test.com",
                           pay_type="Hourly", pay_rate=30.0)


@pytest_asyncio.fixture
async def employee(make_user):
    return await make_user("Employee", name="Eli Employee", email="employee@test.com",
                           pay_type="Hourly", pay_rate=20.0)


@pytest.fixture
def owner_h(owner):
    return auth_header(owner)


@pytest.fixture
def manager_h(manager):
    return auth_header(manager)


@pytest.fixture
def employee_h(employee):
    return auth_header(employee)


# ---------------------------------------------------------------------------
# 5. Fakes: email, Stripe, PDFs.
# ---------------------------------------------------------------------------

@dataclass
class EmailRecorder:
    sent: list = field(default_factory=list)
    succeed: bool = True

    async def send(self, to_email, subject, html_body,
                   attachment_bytes=None, attachment_filename=None):
        self.sent.append({
            "to": to_email,
            "subject": subject,
            "html": html_body,
            "attachment_bytes": attachment_bytes,
            "attachment_filename": attachment_filename,
        })
        if self.succeed:
            return EmailResult(success=True)
        return EmailResult(success=False, error="fake failure")


@pytest.fixture(autouse=True)
def fake_email(monkeypatch):
    """Every test: outgoing email is recorded, never sent."""
    recorder = EmailRecorder()
    monkeypatch.setattr("services.estimate_service.send_email", recorder.send)
    monkeypatch.setattr("services.invoice_service.send_email", recorder.send)
    return recorder


@pytest.fixture(autouse=True)
def pdf_dir(monkeypatch, tmp_path):
    """Every test: PDFs are written into a temp folder."""
    out = tmp_path / "pdfs"
    monkeypatch.setattr("services.pdf_service.OUTPUT_DIR", str(out))
    return out


class _FastFakeHTML:
    """Stand-in for weasyprint.HTML: the Jinja template is still rendered (so
    template errors still fail tests), but no real PDF layout is done. The file
    starts with %PDF and contains the rendered HTML."""

    def __init__(self, string=None, base_url=None, **kwargs):
        self.string = string or ""

    def write_pdf(self, target=None, **kwargs):
        data = b"%PDF-1.7\n% fast fake render (tests)\n" + self.string.encode("utf-8")
        if target is None:
            return data
        with open(target, "wb") as f:
            f.write(data)


@pytest.fixture(autouse=True)
def fast_pdfs(request, monkeypatch):
    """Real WeasyPrint rendering is slow (about half the suite's runtime), so it
    is faked everywhere except tests marked @pytest.mark.real_pdf, which read
    the text of genuine PDFs."""
    if request.node.get_closest_marker("real_pdf"):
        return
    monkeypatch.setattr("services.pdf_service.HTML", _FastFakeHTML)


@dataclass
class StripeRecorder:
    sessions: list = field(default_factory=list)
    fail: bool = False
    url: str = "https://checkout.stripe.test/session/cs_test_123"

    def create(self, **kwargs):
        if self.fail:
            raise RuntimeError("stripe is down")
        self.sessions.append(kwargs)

        class _Session:
            pass

        s = _Session()
        s.url = self.url
        return s


@pytest.fixture
def fake_stripe(monkeypatch):
    """Stripe 'configured', with checkout session creation recorded."""
    import stripe

    recorder = StripeRecorder()
    monkeypatch.setattr("services.stripe_service.STRIPE_ENABLED", True)
    monkeypatch.setattr(stripe.checkout.Session, "create", recorder.create)
    return recorder


WEBHOOK_SECRET = os.environ["STRIPE_WEBHOOK_SECRET"]


def sign_webhook(payload: dict, secret: str = WEBHOOK_SECRET, timestamp: int | None = None):
    """Build a body + Stripe-Signature header exactly like Stripe does."""
    body = json.dumps(payload)
    ts = timestamp if timestamp is not None else int(time.time())
    signed = f"{ts}.{body}".encode()
    sig = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return body, {"stripe-signature": f"t={ts},v1={sig}", "content-type": "application/json"}


def checkout_completed_event(invoice_id, payment_status="paid", metadata=None):
    md = {"invoice_id": str(invoice_id)} if metadata is None else metadata
    return {
        "id": "evt_test_1",
        "object": "event",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_test_1",
                "object": "checkout.session",
                "payment_status": payment_status,
                "metadata": md,
            }
        },
    }


# ---------------------------------------------------------------------------
# 6. Factories for seeding data directly.
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def make_client(db):
    async def _make(name="Acme Homes", email="acme@client.com", phone="555-0100",
                    addresses=None) -> Client:
        if addresses is None:
            addresses = [dict(street="1 Main St", city="Boise", state="ID", zip="83702")]
        c = Client(name=name, email=email, phone=phone,
                   last_modified=datetime.now(timezone.utc))
        for a in addresses:
            c.addresses.append(ClientAddress(**a))
        db.add(c)
        await db.commit()
        await db.refresh(c, attribute_names=["addresses"])
        return c

    return _make


@pytest_asyncio.fixture
async def make_job(db, make_client):
    async def _make(client=None, status="New (No Estimates)",
                    job_type="Rad Power Washing", description="Wash house",
                    address=None) -> Job:
        if client is None:
            client = await make_client()
        j = Job(
            client_id=client.id,
            address=address or "1 Main St, Boise, ID 83702",
            description=description,
            job_type=job_type,
            status=status,
            last_modified=datetime.now(timezone.utc),
        )
        db.add(j)
        await db.commit()
        await db.refresh(j)
        return j

    return _make


@pytest_asyncio.fixture
async def make_tax(db):
    async def _make(name="Boise City", percentage=6.0) -> TaxLocation:
        t = TaxLocation(name=name, percentage=percentage)
        db.add(t)
        await db.commit()
        await db.refresh(t)
        return t

    return _make


@pytest_asyncio.fixture
async def make_notification(db):
    async def _make(type="Estimates", message="hello", audience="owner", when=None):
        n = Notification(type=type, notification_message=message, audience=audience,
                         time=when or datetime.now(timezone.utc))
        db.add(n)
        await db.commit()
        await db.refresh(n)
        return n

    return _make


@pytest_asyncio.fixture
async def make_shift(db):
    async def _make(user, clock_in, clock_out=None, break_time=0, payable_time=None,
                    break_start=None, break_end=None) -> Timesheet:
        s = Timesheet(user_id=user.id, date=clock_in.date(), clock_in=clock_in,
                      clock_out=clock_out, break_time=break_time,
                      payable_time=payable_time, break_start=break_start,
                      break_end=break_end)
        db.add(s)
        await db.commit()
        await db.refresh(s)
        return s

    return _make


# Line items used by estimate/invoice tests: subtotal = 2*100 + 1*50 = 250.
SAMPLE_ITEMS = [
    {"name": "House Wash", "description": "Full exterior", "unit_price": 100.0, "quantity": 2},
    {"name": "Gutter Clean", "description": None, "unit_price": 50.0, "quantity": 1},
]

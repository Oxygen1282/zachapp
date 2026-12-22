"""
Auth & permissions: password hashing, JWT tokens, the get_current_user /
require_content_manager / require_owner guards, and a full route-by-route
permission matrix (who may call what).
"""

import re
from datetime import datetime, timedelta, timezone

import pytest
from jose import jwt

from core import security
from core.security import (
    ALGORITHM,
    SECRET_KEY,
    TOKEN_EXPIRE_MINUTES,
    can_manage_content,
    create_access_token,
    decode_access_token,
    hash_password,
    is_owner,
    verify_password,
)
from conftest import app, auth_header
from conftest import assert_not_found, business_year, known_bug, racy_known_bug  # noqa: F401


# ---------------------------------------------------------------------------
# Password hashing
# ---------------------------------------------------------------------------

def test_hash_password_never_stores_plaintext():
    hashed = hash_password("s3cret!")
    assert hashed != "s3cret!"
    assert hashed.startswith("$2")          # bcrypt marker


def test_hash_password_is_salted():
    assert hash_password("same") != hash_password("same")


def test_verify_password_accepts_correct_and_rejects_wrong():
    hashed = hash_password("right")
    assert verify_password("right", hashed) is True
    assert verify_password("wrong", hashed) is False


# ---------------------------------------------------------------------------
# JWT tokens
# ---------------------------------------------------------------------------

def test_token_round_trip_carries_user_id_and_permissions():
    token = create_access_token(42, "Manager")
    payload = decode_access_token(token)
    assert payload["sub"] == "42"
    assert payload["permissions"] == "Manager"


def test_token_expires_after_12_hours():
    before = datetime.now(timezone.utc)
    payload = decode_access_token(create_access_token(1, "Owner"))
    exp = datetime.fromtimestamp(payload["exp"], tz=timezone.utc)
    expected = before + timedelta(minutes=TOKEN_EXPIRE_MINUTES)
    assert TOKEN_EXPIRE_MINUTES == 720
    assert abs((exp - expected).total_seconds()) < 5


def test_expired_token_is_rejected():
    token = jwt.encode(
        {"sub": "1", "permissions": "Owner",
         "exp": datetime.now(timezone.utc) - timedelta(seconds=1)},
        SECRET_KEY, algorithm=ALGORITHM,
    )
    with pytest.raises(ValueError):
        decode_access_token(token)


def test_token_signed_with_another_key_is_rejected():
    token = jwt.encode(
        {"sub": "1", "permissions": "Owner",
         "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
        "not-the-real-key", algorithm=ALGORITHM,
    )
    with pytest.raises(ValueError):
        decode_access_token(token)


def test_tampered_token_is_rejected():
    token = create_access_token(1, "Employee")
    header, payload, sig = token.split(".")
    forged = jwt.encode({"sub": "1", "permissions": "Owner"}, "x", algorithm=ALGORITHM)
    forged_payload = forged.split(".")[1]
    with pytest.raises(ValueError):
        decode_access_token(f"{header}.{forged_payload}.{sig}")


def test_garbage_token_is_rejected():
    with pytest.raises(ValueError):
        decode_access_token("not-a-jwt")


# ---------------------------------------------------------------------------
# Capability helpers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("perm, manage, owner", [
    ("Owner", True, True),
    ("Manager", True, False),
    ("Employee", False, False),
    ("owner", False, False),        # case-sensitive on purpose
    ("", False, False),
])
def test_capability_helpers(perm, manage, owner):
    assert can_manage_content(perm) is manage
    assert is_owner(perm) is owner


# ---------------------------------------------------------------------------
# get_current_user via a real protected endpoint (GET /jobs/, any logged-in user)
# ---------------------------------------------------------------------------

async def test_missing_authorization_header_returns_401(client):
    r = await client.get("/jobs/")
    assert r.status_code == 401
    assert r.json()["detail"] == "Not authenticated"


@pytest.mark.parametrize("value", ["Token abc", "bearer abc", "Bearer", "abc"])
async def test_malformed_authorization_header_returns_401(client, value):
    r = await client.get("/jobs/", headers={"Authorization": value})
    assert r.status_code == 401


async def test_invalid_token_returns_401(client):
    r = await client.get("/jobs/", headers={"Authorization": "Bearer not.a.token"})
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid or expired token"


async def test_expired_token_returns_401(client, employee):
    token = jwt.encode(
        {"sub": str(employee.id), "permissions": "Employee",
         "exp": datetime.now(timezone.utc) - timedelta(minutes=1)},
        SECRET_KEY, algorithm=ALGORITHM,
    )
    r = await client.get("/jobs/", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


async def test_token_without_subject_returns_401(client):
    token = jwt.encode(
        {"permissions": "Owner", "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
        SECRET_KEY, algorithm=ALGORITHM,
    )
    r = await client.get("/jobs/", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid token"


async def test_token_for_deleted_user_returns_401(client, db, employee):
    headers = auth_header(employee)
    await db.delete(employee)
    await db.commit()
    r = await client.get("/jobs/", headers=headers)
    assert r.status_code == 401
    assert r.json()["detail"] == "User no longer exists"


async def test_valid_token_is_accepted(client, employee_h):
    r = await client.get("/jobs/", headers=employee_h)
    assert r.status_code == 200


async def test_guards_use_current_database_role_not_token_role(client, db, employee):
    """Guards read the role from the database on every request, so a role
    change takes effect immediately, even for a token minted under the old role."""
    headers = auth_header(employee)
    assert (await client.get("/finances/", headers=headers)).status_code == 403
    employee.permissions = "Owner"
    await db.commit()
    assert (await client.get("/finances/", headers=headers)).status_code == 200


@known_bug("get_current_user never checks is_active")
async def test_deactivated_user_with_live_token_is_rejected(client, db, employee):
    """Known bug (see the known_bug mark): deactivation must take effect immediately."""
    headers = auth_header(employee)
    employee.is_active = False
    await db.commit()
    r = await client.get("/jobs/", headers=headers)
    assert r.status_code in (401, 403)


# ---------------------------------------------------------------------------
# Permission matrix: every protected route, every role.
# Level: "user" = any logged-in user, "manager" = Owner or Manager, "owner" = Owner only.
# ---------------------------------------------------------------------------

ROUTES = [
    # users / employees
    ("POST", "/users/", "owner"),
    ("GET", "/users/", "manager"),
    ("GET", "/users/assignable", "user"),
    ("GET", "/users/999", "manager"),
    ("PUT", "/users/999", "owner"),
    ("POST", "/users/999/deactivate", "owner"),
    ("POST", "/users/999/reactivate", "owner"),
    ("POST", "/users/999/delete", "owner"),
    ("GET", "/users/999/timesheets", "manager"),
    # clients
    ("POST", "/clients/", "manager"),
    ("GET", "/clients/", "user"),
    ("GET", "/clients/999", "user"),
    ("PUT", "/clients/999", "manager"),
    ("DELETE", "/clients/999", "manager"),
    # jobs
    ("POST", "/jobs/", "manager"),
    ("GET", "/jobs/", "user"),
    ("GET", "/jobs/999", "user"),
    ("PUT", "/jobs/999", "manager"),
    ("DELETE", "/jobs/999", "manager"),
    # calendar
    ("POST", "/scheduled_jobs/", "manager"),
    ("GET", "/scheduled_jobs/", "user"),
    ("GET", "/scheduled_jobs/999", "user"),
    ("PUT", "/scheduled_jobs/999", "manager"),
    ("DELETE", "/scheduled_jobs/999", "manager"),
    # accounting
    ("POST", "/finances/", "owner"),
    ("GET", "/finances/", "owner"),
    ("GET", "/finances/999", "owner"),
    ("PUT", "/finances/999", "owner"),
    ("DELETE", "/finances/999", "owner"),
    # catalog
    ("POST", "/items/", "owner"),
    ("GET", "/items/", "owner"),
    ("GET", "/items/999", "owner"),
    ("PUT", "/items/999", "owner"),
    ("DELETE", "/items/999", "owner"),
    ("POST", "/materials/", "owner"),
    ("GET", "/materials/", "owner"),
    ("GET", "/materials/999", "owner"),
    ("PUT", "/materials/999", "owner"),
    ("DELETE", "/materials/999", "owner"),
    ("POST", "/tax_locations/", "owner"),
    ("GET", "/tax_locations/", "owner"),
    ("GET", "/tax_locations/999", "owner"),
    ("PUT", "/tax_locations/999", "owner"),
    ("DELETE", "/tax_locations/999", "owner"),
    # invoices
    ("POST", "/invoices/", "owner"),
    ("POST", "/invoices/999/send", "owner"),
    ("POST", "/invoices/999/resend-email", "owner"),
    ("POST", "/invoices/999/paid", "owner"),
    ("POST", "/invoices/999/void", "owner"),
    ("GET", "/invoices/", "owner"),
    ("GET", "/invoices/999", "owner"),
    ("GET", "/invoices/999/pdf", "owner"),
    ("PUT", "/invoices/999", "owner"),
    ("DELETE", "/invoices/999", "owner"),
    # estimates
    ("POST", "/estimates/", "owner"),
    ("POST", "/estimates/999/send", "owner"),
    ("POST", "/estimates/999/resend-email", "owner"),
    ("POST", "/estimates/999/toggle-archive", "owner"),
    ("POST", "/estimates/999/link-job", "owner"),
    ("GET", "/estimates/", "owner"),
    ("GET", "/estimates/999", "owner"),
    ("GET", "/estimates/999/pdf", "owner"),
    ("PUT", "/estimates/999", "owner"),
    ("POST", "/estimates/999/delete", "owner"),
    # timesheets
    ("POST", "/timesheets/clock-in", "user"),
    ("POST", "/timesheets/clock-out", "user"),
    ("POST", "/timesheets/break-start", "user"),
    ("POST", "/timesheets/break-end", "user"),
    ("GET", "/timesheets/me", "user"),
    ("GET", "/timesheets/current", "user"),
    ("PUT", "/timesheets/999", "manager"),
    ("POST", "/timesheets/999/delete", "owner"),
    # notifications
    ("GET", "/notifications/", "user"),
    ("POST", "/notifications/999/read", "user"),
    ("POST", "/notifications/read-all", "user"),
    ("POST", "/notifications/owner-message", "owner"),
]

_ids = [f"{m} {p}" for m, p, _ in ROUTES]


# The 8 routes that are meant to work without logging in.
PUBLIC_ROUTES = {
    ("GET", "/"),
    ("POST", "/users/login"),
    ("GET", "/public/estimates/{token}"),
    ("POST", "/public/estimates/{token}/approve"),
    ("POST", "/public/estimates/{token}/request-changes"),
    ("GET", "/public/estimates/{token}/pdf"),
    ("GET", "/public/invoices/{token}/pay"),
    ("POST", "/public/invoices/stripe-webhook"),
}

_HTTP = {"get", "post", "put", "delete", "patch"}


def _app_routes():
    """Every (METHOD, path-template) the running app actually serves."""
    return sorted((m.upper(), path) for path, ops in app.openapi()["paths"].items()
                  for m in ops if m in _HTTP)


def _shape(path):
    """/jobs/{job_id} and /jobs/999 both become /jobs/{}."""
    return re.sub(r"/(\{\w+\}|999)(?=/|$)", "/{}", path)


APP_ROUTES = _app_routes()
APP_PROTECTED = [r for r in APP_ROUTES if r not in PUBLIC_ROUTES]


def test_route_matrix_lists_every_app_route():
    """The role matrix below is typed by hand. If someone adds a route and
    forgets to list it here, its role rules would go untested. This compares
    the hand list (plus the public routes) with the app's real route table."""
    listed = {(m, _shape(p)) for m, p, _ in ROUTES} | {(m, _shape(p)) for m, p in PUBLIC_ROUTES}
    served = {(m, _shape(p)) for m, p in APP_ROUTES}
    assert served - listed == set(), "routes missing from ROUTES/PUBLIC_ROUTES"
    assert listed - served == set(), "listed routes the app doesn't serve"


@pytest.mark.parametrize("method, path", APP_PROTECTED, ids=[f"{m} {p}" for m, p in APP_PROTECTED])
async def test_every_protected_route_requires_login(client, method, path):
    """Built from the app itself, so a brand-new route without a guard fails here."""
    r = await client.request(method, re.sub(r"\{\w+\}", "999", path))
    assert r.status_code == 401


@pytest.mark.parametrize("method, path, level",
                         [r for r in ROUTES if r[2] in ("manager", "owner")],
                         ids=[i for i, r in zip(_ids, ROUTES) if r[2] in ("manager", "owner")])
async def test_employee_is_forbidden_from_manager_and_owner_routes(
        client, employee_h, method, path, level):
    r = await client.request(method, path, headers=employee_h)
    assert r.status_code == 403


@pytest.mark.parametrize("method, path, level",
                         [r for r in ROUTES if r[2] == "owner"],
                         ids=[i for i, r in zip(_ids, ROUTES) if r[2] == "owner"])
async def test_manager_is_forbidden_from_owner_routes(client, manager_h, method, path, level):
    r = await client.request(method, path, headers=manager_h)
    assert r.status_code == 403


@pytest.mark.parametrize("method, path, level",
                         [r for r in ROUTES if r[2] in ("user", "manager")],
                         ids=[i for i, r in zip(_ids, ROUTES) if r[2] in ("user", "manager")])
async def test_manager_passes_the_guard_on_manager_and_user_routes(
        client, manager_h, method, path, level):
    r = await client.request(method, path, headers=manager_h)
    assert r.status_code not in (401, 403)
    assert r.status_code < 500, r.text


@pytest.mark.parametrize("method, path, level",
                         [r for r in ROUTES if r[2] == "user" and "clock-in" not in r[1]],
                         ids=[i for i, r in zip(_ids, ROUTES)
                              if r[2] == "user" and "clock-in" not in r[1]])
async def test_employee_passes_the_guard_on_user_routes(
        client, employee_h, method, path, level):
    r = await client.request(method, path, headers=employee_h)
    assert r.status_code not in (401, 403)
    assert r.status_code < 500, r.text


_OWNER_CASES = [
    pytest.param(m, p, lvl, id=f"{m} {p}",
                 marks=[known_bug("resend_invoice_email calls get_invoice_by_id without db (500)")]
                 if p == "/invoices/999/resend-email" else [])
    for m, p, lvl in ROUTES if "clock-in" not in p
]


@pytest.mark.parametrize("method, path, level", _OWNER_CASES)
async def test_owner_passes_every_guard(client, owner_h, method, path, level):
    r = await client.request(method, path, headers=owner_h)
    assert r.status_code not in (401, 403)
    assert r.status_code < 500, r.text


# Each public route is called anonymously and must give the exact answer its
# handler gives. A renamed/removed route would give FastAPI's own 404 or 405.
PUBLIC_CASES = [
    ("GET", "/", None, 200, None),
    ("POST", "/users/login", {"email": "nobody@test.com", "password": "x"}, 401,
     "Invalid email or password"),
    ("GET", "/public/estimates/no-such-token", None, 404, "Estimate not found"),
    ("POST", "/public/estimates/no-such-token/approve", {"signature": "Jane"}, 404,
     "Estimate not found"),
    ("POST", "/public/estimates/no-such-token/request-changes", {"change_request": "x"}, 404,
     "Estimate not found"),
    ("GET", "/public/estimates/no-such-token/pdf", None, 404, "Estimate not found"),
    ("GET", "/public/invoices/no-such-token/pay", None, 404, "Invoice not found"),
    ("POST", "/public/invoices/stripe-webhook", {}, 400, None),
]


def test_public_cases_cover_every_public_route():
    assert {(m, _shape(p)) for m, p, *_ in PUBLIC_CASES} == \
        {(m, _shape(p.replace("{token}", "no-such-token"))) for m, p in PUBLIC_ROUTES}


@pytest.mark.parametrize("method, path, body, status, detail", PUBLIC_CASES,
                         ids=[f"{c[0]} {c[1]}" for c in PUBLIC_CASES])
async def test_public_routes_do_not_require_login(client, method, path, body, status, detail):
    r = await client.request(method, path, json=body)
    assert r.status_code == status, r.text
    if detail is not None:
        assert r.json()["detail"] == detail

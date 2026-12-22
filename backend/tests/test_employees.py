"""
Employees page: /users routes — create, login, list, assignable list, get,
edit, deactivate/reactivate, password-gated delete, and a user's timesheets.
"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from conftest import DEFAULT_PASSWORD, auth_header, reload
from core.security import decode_access_token, verify_password
from models.notification_read import NotificationRead
from models.timesheet import Timesheet
from models.user import User
from conftest import assert_not_found, business_year, known_bug, racy_known_bug  # noqa: F401


def new_user_payload(**overrides):
    data = {
        "name": "New Hire",
        "permissions": "Employee",
        "email": "newhire@test.com",
        "password": "hunter22",
        "pay_type": "Hourly",
        "pay_rate": 18.5,
    }
    data.update(overrides)
    return data


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------

async def test_owner_creates_user(client, db, owner_h):
    r = await client.post("/users/", json=new_user_payload(), headers=owner_h)
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "New Hire"
    assert body["permissions"] == "Employee"
    assert body["email"] == "newhire@test.com"
    assert body["pay_type"] == "Hourly"
    assert body["pay_rate"] == 18.5
    assert body["is_active"] is True
    assert "password" not in body and "password_hash" not in body

    row = await reload(db, User, body["id"])
    assert row is not None
    assert row.password_hash != "hunter22"
    assert verify_password("hunter22", row.password_hash)


async def test_create_user_without_pay_fields(client, owner_h):
    r = await client.post("/users/", json=new_user_payload(pay_type=None, pay_rate=None),
                          headers=owner_h)
    assert r.status_code == 200
    assert r.json()["pay_type"] is None
    assert r.json()["pay_rate"] is None


async def test_create_user_duplicate_email_rejected(client, db, owner_h, employee):
    r = await client.post("/users/", json=new_user_payload(email=employee.email),
                          headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "A user with that email already exists"
    count = (await db.execute(select(func.count()).select_from(User)
                              .where(User.email == employee.email))).scalar_one()
    assert count == 1


@pytest.mark.parametrize("field, value", [
    ("permissions", "Admin"),
    ("permissions", "owner"),
    ("pay_type", "Weekly"),
    ("pay_rate", "lots"),
])
async def test_create_user_invalid_values_rejected(client, owner_h, field, value):
    r = await client.post("/users/", json=new_user_payload(**{field: value}), headers=owner_h)
    assert r.status_code == 422


@pytest.mark.parametrize("missing", ["name", "permissions", "email", "password"])
async def test_create_user_missing_required_field_rejected(client, owner_h, missing):
    data = new_user_payload()
    del data[missing]
    r = await client.post("/users/", json=data, headers=owner_h)
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------

async def test_login_success_returns_working_token(client, employee):
    r = await client.post("/users/login",
                          json={"email": employee.email, "password": DEFAULT_PASSWORD})
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer"
    assert body["permissions"] == "Employee"
    assert body["name"] == employee.name
    payload = decode_access_token(body["access_token"])
    assert payload["sub"] == str(employee.id)

    me = await client.get("/timesheets/me",
                          headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200


async def test_login_wrong_password(client, employee):
    r = await client.post("/users/login", json={"email": employee.email, "password": "nope"})
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid email or password"


async def test_login_unknown_email_gives_same_message(client):
    r = await client.post("/users/login",
                          json={"email": "ghost@test.com", "password": DEFAULT_PASSWORD})
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid email or password"


async def test_login_deactivated_user_blocked(client, make_user):
    u = await make_user("Employee", is_active=False)
    r = await client.post("/users/login", json={"email": u.email, "password": DEFAULT_PASSWORD})
    assert r.status_code == 403
    assert r.json()["detail"] == "This account has been deactivated"


async def test_login_deactivated_user_with_wrong_password_reveals_nothing(client, make_user):
    u = await make_user("Employee", is_active=False)
    r = await client.post("/users/login", json={"email": u.email, "password": "wrong"})
    assert r.status_code == 401


async def test_login_missing_fields(client):
    r = await client.post("/users/login", json={"email": "a@b.com"})
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# List / assignable / get
# ---------------------------------------------------------------------------

async def test_list_users_includes_everyone(client, manager_h, owner, manager, employee,
                                            make_user):
    inactive = await make_user("Employee", is_active=False)
    r = await client.get("/users/", headers=manager_h)
    assert r.status_code == 200
    ids = {u["id"] for u in r.json()}
    assert ids == {owner.id, manager.id, employee.id, inactive.id}


async def test_assignable_users_only_active_employees_and_managers(
        client, employee_h, owner, manager, employee, make_user):
    inactive = await make_user("Employee", is_active=False)
    r = await client.get("/users/assignable", headers=employee_h)
    assert r.status_code == 200
    body = r.json()
    ids = {u["id"] for u in body}
    assert ids == {manager.id, employee.id}
    assert owner.id not in ids and inactive.id not in ids
    # Only id/name/permissions are exposed to regular employees — no pay or email.
    assert set(body[0].keys()) == {"id", "name", "permissions"}


async def test_get_user(client, manager_h, employee):
    r = await client.get(f"/users/{employee.id}", headers=manager_h)
    assert r.status_code == 200
    assert r.json()["email"] == employee.email


async def test_get_user_not_found(client, manager_h):
    r = await client.get("/users/9999", headers=manager_h)
    assert_not_found(r)
    assert r.json()["detail"] == "User Not Found"


# ---------------------------------------------------------------------------
# Edit
# ---------------------------------------------------------------------------

def update_payload(user, **overrides):
    data = {
        "name": user.name,
        "permissions": user.permissions,
        "email": user.email,
        "password": None,
        "pay_type": user.pay_type,
        "pay_rate": user.pay_rate,
    }
    data.update(overrides)
    return data


async def test_update_user_fields(client, db, owner_h, employee):
    r = await client.put(f"/users/{employee.id}",
                         json=update_payload(employee, name="Eli Renamed", permissions="Manager",
                                             email="eli2@test.com", pay_type="Salary",
                                             pay_rate=50000.0),
                         headers=owner_h)
    assert r.status_code == 200
    row = await reload(db, User, employee.id)
    assert (row.name, row.permissions, row.email, row.pay_type, row.pay_rate) == \
           ("Eli Renamed", "Manager", "eli2@test.com", "Salary", 50000.0)


@pytest.mark.parametrize("blank", [None, ""])
async def test_update_user_blank_password_keeps_old_one(client, owner_h, employee, blank):
    r = await client.put(f"/users/{employee.id}",
                         json=update_payload(employee, password=blank), headers=owner_h)
    assert r.status_code == 200
    login = await client.post("/users/login",
                              json={"email": employee.email, "password": DEFAULT_PASSWORD})
    assert login.status_code == 200


async def test_update_user_new_password(client, owner_h, employee):
    r = await client.put(f"/users/{employee.id}",
                         json=update_payload(employee, password="brandnew1"), headers=owner_h)
    assert r.status_code == 200
    old = await client.post("/users/login",
                            json={"email": employee.email, "password": DEFAULT_PASSWORD})
    new = await client.post("/users/login",
                            json={"email": employee.email, "password": "brandnew1"})
    assert old.status_code == 401
    assert new.status_code == 200


async def test_update_user_email_taken_by_someone_else(client, owner_h, employee, manager):
    r = await client.put(f"/users/{employee.id}",
                         json=update_payload(employee, email=manager.email), headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "A user with that email already exists"


async def test_update_user_keeping_own_email_is_fine(client, owner_h, employee):
    r = await client.put(f"/users/{employee.id}",
                         json=update_payload(employee, name="Same Email"), headers=owner_h)
    assert r.status_code == 200


async def test_update_user_not_found(client, owner_h, employee):
    r = await client.put("/users/9999", json=update_payload(employee), headers=owner_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# Deactivate / reactivate
# ---------------------------------------------------------------------------

async def test_deactivate_employee(client, db, owner_h, employee):
    r = await client.post(f"/users/{employee.id}/deactivate", headers=owner_h)
    assert r.status_code == 200
    assert r.json()["is_active"] is False
    assert (await reload(db, User, employee.id)).is_active is False
    login = await client.post("/users/login",
                              json={"email": employee.email, "password": DEFAULT_PASSWORD})
    assert login.status_code == 403


async def test_deactivate_keeps_timesheet_history(client, db, owner_h, employee, make_shift):
    start = datetime(2026, 3, 2, 8, tzinfo=timezone.utc)
    await make_shift(employee, start, start + timedelta(hours=8), payable_time=480)
    r = await client.post(f"/users/{employee.id}/deactivate", headers=owner_h)
    assert r.status_code == 200
    assert (await reload(db, User, employee.id)).is_active is False
    count = (await db.execute(select(func.count()).select_from(Timesheet)
                              .where(Timesheet.user_id == employee.id))).scalar_one()
    assert count == 1


async def test_owner_cannot_be_deactivated(client, db, owner_h, owner):
    r = await client.post(f"/users/{owner.id}/deactivate", headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "Owner accounts cannot be deactivated"
    assert (await reload(db, User, owner.id)).is_active is True


async def test_reactivate_user(client, db, owner_h, make_user):
    u = await make_user("Employee", is_active=False)
    r = await client.post(f"/users/{u.id}/reactivate", headers=owner_h)
    assert r.status_code == 200
    assert r.json()["is_active"] is True
    login = await client.post("/users/login", json={"email": u.email, "password": DEFAULT_PASSWORD})
    assert login.status_code == 200


async def test_reactivating_an_owner_is_allowed(client, owner_h, owner):
    r = await client.post(f"/users/{owner.id}/reactivate", headers=owner_h)
    assert r.status_code == 200


@pytest.mark.parametrize("action", ["deactivate", "reactivate"])
async def test_activation_user_not_found(client, owner_h, action):
    r = await client.post(f"/users/9999/{action}", headers=owner_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# Hard delete (password-gated)
# ---------------------------------------------------------------------------

async def test_delete_user_with_correct_password(client, db, owner_h, employee, make_shift,
                                                 make_notification):
    start = datetime(2026, 3, 2, 8, tzinfo=timezone.utc)
    await make_shift(employee, start, start + timedelta(hours=1), payable_time=60)
    n = await make_notification(audience="all")
    db.add(NotificationRead(notification_id=n.id, user_id=employee.id))
    await db.commit()

    r = await client.post(f"/users/{employee.id}/delete",
                          json={"password": DEFAULT_PASSWORD}, headers=owner_h)
    assert r.status_code == 200
    assert r.json() == {"message": "User Deleted"}
    assert await reload(db, User, employee.id) is None
    shifts = (await db.execute(select(func.count()).select_from(Timesheet)
                               .where(Timesheet.user_id == employee.id))).scalar_one()
    reads = (await db.execute(select(func.count()).select_from(NotificationRead)
                              .where(NotificationRead.user_id == employee.id))).scalar_one()
    assert shifts == 0
    assert reads == 0


async def test_delete_user_wrong_password(client, db, owner_h, employee):
    r = await client.post(f"/users/{employee.id}/delete",
                          json={"password": "wrong"}, headers=owner_h)
    assert r.status_code == 403
    assert r.json()["detail"] == "Incorrect Password"
    assert await reload(db, User, employee.id) is not None


async def test_owner_cannot_delete_self(client, db, owner_h, owner):
    r = await client.post(f"/users/{owner.id}/delete",
                          json={"password": DEFAULT_PASSWORD}, headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "You cannot delete your own account"
    assert await reload(db, User, owner.id) is not None


async def test_delete_user_not_found(client, owner_h):
    r = await client.post("/users/9999/delete",
                          json={"password": DEFAULT_PASSWORD}, headers=owner_h)
    assert_not_found(r)


async def test_delete_user_requires_password_field(client, owner_h, employee):
    r = await client.post(f"/users/{employee.id}/delete", json={}, headers=owner_h)
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# A user's timesheets (manager view)
# ---------------------------------------------------------------------------

async def test_user_timesheets_newest_first_and_only_theirs(client, manager_h, employee,
                                                            manager, make_shift):
    d1 = datetime(2026, 3, 2, 8, tzinfo=timezone.utc)
    d2 = datetime(2026, 3, 4, 8, tzinfo=timezone.utc)
    old = await make_shift(employee, d1, d1 + timedelta(hours=8), payable_time=480)
    new = await make_shift(employee, d2, d2 + timedelta(hours=4), payable_time=240)
    await make_shift(manager, d2, d2 + timedelta(hours=1), payable_time=60)

    r = await client.get(f"/users/{employee.id}/timesheets", headers=manager_h)
    assert r.status_code == 200
    assert [s["id"] for s in r.json()] == [new.id, old.id]


async def test_user_timesheets_empty(client, manager_h, employee):
    r = await client.get(f"/users/{employee.id}/timesheets", headers=manager_h)
    assert r.status_code == 200
    assert r.json() == []


# ---------------------------------------------------------------------------
# Rules added after review
# ---------------------------------------------------------------------------

@known_bug("an Owner can edit their own role and leave the business with no Owner")
async def test_only_owner_cannot_demote_themselves(client, db, owner_h, owner):
    """Delete and deactivate already protect the Owner; editing the role must too."""
    r = await client.put(f"/users/{owner.id}",
                         json=update_payload(owner, permissions="Employee"), headers=owner_h)
    assert r.status_code == 400
    assert (await reload(db, User, owner.id)).permissions == "Owner"


@known_bug("a blank password is accepted on create")
async def test_create_user_blank_password_rejected(client, db, owner_h):
    r = await client.post("/users/", json=new_user_payload(password=""), headers=owner_h)
    assert r.status_code in (400, 422)
    count = (await db.execute(select(func.count()).select_from(User)
                              .where(User.email == "newhire@test.com"))).scalar_one()
    assert count == 0
    login = await client.post("/users/login", json={"email": "newhire@test.com", "password": ""})
    assert login.status_code != 200


@known_bug("blank names are accepted")
@pytest.mark.parametrize("name", ["", "   "])
async def test_create_user_blank_name_rejected(client, owner_h, name):
    r = await client.post("/users/", json=new_user_payload(name=name), headers=owner_h)
    assert r.status_code in (400, 422)


@known_bug("blank names are accepted")
@pytest.mark.parametrize("name", ["", "   "])
async def test_update_user_blank_name_rejected(client, db, owner_h, employee, name):
    r = await client.put(f"/users/{employee.id}", json=update_payload(employee, name=name),
                         headers=owner_h)
    assert r.status_code in (400, 422)
    assert (await reload(db, User, employee.id)).name == "Eli Employee"


async def test_one_of_two_owners_can_change_role(client, db, owner_h, make_user):
    """The last-Owner rule must not freeze every Owner: with two, one can step down."""
    second = await make_user("Owner", name="Second Owner", email="owner2@test.com")
    r = await client.put(f"/users/{second.id}",
                         json=update_payload(second, permissions="Employee",
                                             pay_type="Hourly", pay_rate=20.0),
                         headers=owner_h)
    assert r.status_code == 200, r.text
    assert (await reload(db, User, second.id)).permissions == "Employee"


@known_bug("employee emails aren't validated")
@pytest.mark.parametrize("email", ["", "   ", "not-an-email", "jane@"])
async def test_create_user_bad_email_rejected(client, db, owner_h, email):
    r = await client.post("/users/", json=new_user_payload(email=email), headers=owner_h)
    assert r.status_code in (400, 422)
    count = (await db.execute(select(func.count()).select_from(User)
                              .where(User.name == "New Hire"))).scalar_one()
    assert count == 0


@known_bug("employee emails aren't validated")
@pytest.mark.parametrize("email", ["", "not-an-email"])
async def test_update_user_bad_email_rejected(client, db, owner_h, employee, email):
    old = employee.email
    r = await client.put(f"/users/{employee.id}", json=update_payload(employee, email=email),
                         headers=owner_h)
    assert r.status_code in (400, 422)
    assert (await reload(db, User, employee.id)).email == old


@known_bug("a password made only of spaces is accepted on create")
async def test_create_user_spaces_only_password_rejected(client, db, owner_h):
    r = await client.post("/users/", json=new_user_payload(password="    "), headers=owner_h)
    assert r.status_code in (400, 422)
    login = await client.post("/users/login",
                              json={"email": "newhire@test.com", "password": "    "})
    assert login.status_code != 200


@known_bug("an edit with a spaces-only password sets the password to spaces")
async def test_update_with_spaces_only_password_keeps_old_one(client, owner_h, employee):
    """On edit a blank password means "keep the current one"; spaces count as
    blank, so they must never become the password."""
    r = await client.put(f"/users/{employee.id}", json=update_payload(employee, password="   "),
                         headers=owner_h)
    assert r.status_code in (200, 400, 422)
    spaces = await client.post("/users/login", json={"email": employee.email, "password": "   "})
    assert spaces.status_code != 200
    old = await client.post("/users/login",
                            json={"email": employee.email, "password": DEFAULT_PASSWORD})
    assert old.status_code == 200


@known_bug("a negative pay rate is accepted")
async def test_create_user_negative_pay_rate_rejected(client, owner_h):
    r = await client.post("/users/", json=new_user_payload(pay_rate=-5.0), headers=owner_h)
    assert r.status_code in (400, 422)


@known_bug("a negative pay rate is accepted")
async def test_update_user_negative_pay_rate_rejected(client, db, owner_h, employee):
    old = employee.pay_rate
    r = await client.put(f"/users/{employee.id}", json=update_payload(employee, pay_rate=-5.0),
                         headers=owner_h)
    assert r.status_code in (400, 422)
    assert (await reload(db, User, employee.id)).pay_rate == old


async def test_zero_pay_rate_allowed(client, owner_h):
    r = await client.post("/users/", json=new_user_payload(pay_rate=0.0), headers=owner_h)
    assert r.status_code == 200, r.text

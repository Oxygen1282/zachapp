"""
Notifications page: who sees what (owner vs everyone), per-user read state,
mark one / mark all read, and owner broadcast messages.
"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from models.notification import Notification
from models.notification_read import NotificationRead
from conftest import assert_not_found, business_year, known_bug, racy_known_bug  # noqa: F401


async def read_count(db, user_id=None):
    stmt = select(func.count()).select_from(NotificationRead)
    if user_id is not None:
        stmt = stmt.where(NotificationRead.user_id == user_id)
    return (await db.execute(stmt)).scalar_one()


async def test_owner_sees_everything_newest_first(client, owner_h, make_notification):
    now = datetime.now(timezone.utc)
    old = await make_notification(audience="owner", when=now - timedelta(hours=2))
    mid = await make_notification(audience="all", when=now - timedelta(hours=1))
    new = await make_notification(audience="owner", when=now)
    r = await client.get("/notifications/", headers=owner_h)
    assert r.status_code == 200
    assert [n["id"] for n in r.json()] == [new.id, mid.id, old.id]
    assert all(n["is_read"] is False for n in r.json())


@pytest.mark.parametrize("who", ["employee", "manager"])
async def test_staff_only_see_broadcasts(client, employee_h, manager_h, make_notification, who):
    await make_notification(audience="owner", message="secret")
    pub = await make_notification(audience="all", message="hello team")
    headers = employee_h if who == "employee" else manager_h
    r = await client.get("/notifications/", headers=headers)
    assert [n["id"] for n in r.json()] == [pub.id]


async def test_mark_read_is_per_user(client, db, owner, employee, owner_h, employee_h,
                                     make_notification):
    n = await make_notification(audience="all")
    r = await client.post(f"/notifications/{n.id}/read", headers=employee_h)
    assert r.status_code == 200
    assert r.json() == {"message": "Notification marked read"}

    mine = (await client.get("/notifications/", headers=employee_h)).json()
    theirs = (await client.get("/notifications/", headers=owner_h)).json()
    assert mine[0]["is_read"] is True
    assert theirs[0]["is_read"] is False


async def test_mark_read_twice_creates_one_receipt(client, db, employee, employee_h,
                                                   make_notification):
    n = await make_notification(audience="all")
    await client.post(f"/notifications/{n.id}/read", headers=employee_h)
    r = await client.post(f"/notifications/{n.id}/read", headers=employee_h)
    assert r.status_code == 200
    assert await read_count(db, employee.id) == 1


async def test_staff_cannot_mark_owner_only_notification(client, db, employee, employee_h,
                                                         make_notification):
    n = await make_notification(audience="owner")
    r = await client.post(f"/notifications/{n.id}/read", headers=employee_h)
    assert_not_found(r)
    assert await read_count(db) == 0


async def test_mark_unknown_notification(client, owner_h):
    r = await client.post("/notifications/9999/read", headers=owner_h)
    assert_not_found(r)
    assert r.json()["detail"] == "Notification not found"


async def test_owner_mark_all_read(client, db, owner, owner_h, make_notification):
    await make_notification(audience="owner")
    await make_notification(audience="all")
    r = await client.post("/notifications/read-all", headers=owner_h)
    assert r.status_code == 200
    assert r.json() == {"message": "All notifications marked read"}
    assert await read_count(db, owner.id) == 2
    assert all(n["is_read"] for n in (await client.get("/notifications/", headers=owner_h)).json())


async def test_staff_mark_all_read_only_touches_visible(client, db, employee, employee_h,
                                                        make_notification):
    await make_notification(audience="owner")
    broadcast = await make_notification(audience="all")
    await client.post("/notifications/read-all", headers=employee_h)
    receipts = (await db.execute(select(NotificationRead.notification_id)
                                 .where(NotificationRead.user_id == employee.id))).scalars().all()
    assert receipts == [broadcast.id]          # the visible one, not the hidden one


async def test_mark_all_read_ignores_what_others_have_read(client, db, employee, manager,
                                                           employee_h, manager_h,
                                                           make_notification):
    """Someone else having read a notification must not stop me marking it."""
    a = await make_notification(audience="all")
    await make_notification(audience="all")
    await client.post(f"/notifications/{a.id}/read", headers=employee_h)
    await client.post("/notifications/read-all", headers=manager_h)
    assert await read_count(db, manager.id) == 2
    assert await read_count(db, employee.id) == 1


async def test_mark_all_read_is_idempotent_and_skips_already_read(client, db, owner, owner_h,
                                                                  make_notification):
    a = await make_notification()
    await make_notification()
    await client.post(f"/notifications/{a.id}/read", headers=owner_h)
    await client.post("/notifications/read-all", headers=owner_h)
    await client.post("/notifications/read-all", headers=owner_h)
    assert await read_count(db, owner.id) == 2


async def test_mark_all_read_with_nothing_to_do(client, owner_h):
    r = await client.post("/notifications/read-all", headers=owner_h)
    assert r.status_code == 200


async def test_owner_message_broadcasts_to_everyone(client, db, owner_h, employee_h):
    r = await client.post("/notifications/owner-message",
                          json={"message": "  Team meeting at 7  "}, headers=owner_h)
    assert r.status_code == 200
    body = r.json()
    assert body["type"] == "Owner Message"
    assert body["audience"] == "all"
    assert body["notification_message"] == "Team meeting at 7"
    assert body["is_read"] is False
    seen = (await client.get("/notifications/", headers=employee_h)).json()
    assert [n["notification_message"] for n in seen] == ["Team meeting at 7"]


@pytest.mark.parametrize("message", ["", "    "])
async def test_owner_message_cannot_be_blank(client, db, owner_h, message):
    r = await client.post("/notifications/owner-message", json={"message": message},
                          headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "Message cannot be empty"
    assert (await db.execute(select(func.count()).select_from(Notification))).scalar_one() == 0


async def test_owner_message_requires_field(client, owner_h):
    r = await client.post("/notifications/owner-message", json={}, headers=owner_h)
    assert r.status_code == 422

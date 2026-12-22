"""
Timesheets page: clock in / break start / break end / clock out state machine,
my shifts, current shift, manager edits, owner password-gated delete.
Time passing is simulated by moving stored timestamps back.
"""

from datetime import date, datetime, timedelta, timezone

import asyncio

import pytest
from sqlalchemy import func, select

from conftest import DEFAULT_PASSWORD, frozen_datetime, reload
from models.notification import Notification
from models.timesheet import Timesheet
from conftest import assert_not_found, business_year, known_bug  # noqa: F401


async def open_shift(db, user_id):
    return (await db.execute(
        select(Timesheet).where(Timesheet.user_id == user_id, Timesheet.clock_out.is_(None))
        .execution_options(populate_existing=True))).scalar_one_or_none()


async def shift_back(db, shift_id, **minutes_ago):
    """Move stored timestamps into the past, e.g. clock_in=480 → 8 hours ago."""
    s = await reload(db, Timesheet, shift_id)
    now = datetime.now(timezone.utc)
    for field, mins in minutes_ago.items():
        setattr(s, field, now - timedelta(minutes=mins))
    await db.commit()


# ---------------------------------------------------------------------------
# Clock in
# ---------------------------------------------------------------------------

async def test_clock_in(client, db, employee, employee_h):
    before = datetime.now(timezone.utc)
    r = await client.post("/timesheets/clock-in", headers=employee_h)
    assert r.status_code == 200
    body = r.json()
    assert body["user_id"] == employee.id
    assert body["clock_out"] is None
    assert body["break_time"] == 0
    assert body["payable_time"] is None
    clock_in = datetime.fromisoformat(body["clock_in"])
    assert clock_in >= before - timedelta(seconds=1)
    # Which calendar day the shift is filed under is covered by the
    # frozen-clock tests at the bottom of this file.


async def test_clock_in_notifies_owner(client, db, employee_h):
    await client.post("/timesheets/clock-in", headers=employee_h)
    notes = (await db.execute(select(Notification))).scalars().all()
    assert len(notes) == 1
    assert notes[0].type == "Timesheets"
    assert notes[0].audience == "owner"
    assert notes[0].notification_message == "Eli Employee clocked in."


async def test_manager_can_clock_in(client, manager_h):
    r = await client.post("/timesheets/clock-in", headers=manager_h)
    assert r.status_code == 200


async def test_owner_cannot_clock_in(client, db, owner_h):
    r = await client.post("/timesheets/clock-in", headers=owner_h)
    assert r.status_code == 403
    assert r.json()["detail"] == "Owners do not clock in"
    assert (await db.execute(select(func.count()).select_from(Timesheet))).scalar_one() == 0


async def test_cannot_clock_in_twice(client, db, employee, employee_h):
    await client.post("/timesheets/clock-in", headers=employee_h)
    r = await client.post("/timesheets/clock-in", headers=employee_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "You are already clocked in"
    count = (await db.execute(select(func.count()).select_from(Timesheet))).scalar_one()
    assert count == 1


async def test_two_employees_can_be_clocked_in_at_once(client, employee_h, manager_h):
    assert (await client.post("/timesheets/clock-in", headers=employee_h)).status_code == 200
    assert (await client.post("/timesheets/clock-in", headers=manager_h)).status_code == 200


# ---------------------------------------------------------------------------
# Breaks
# ---------------------------------------------------------------------------

async def test_break_start_and_end_adds_minutes(client, db, employee, employee_h):
    await client.post("/timesheets/clock-in", headers=employee_h)
    r = await client.post("/timesheets/break-start", headers=employee_h)
    assert r.status_code == 200
    assert r.json()["break_start"] is not None
    assert r.json()["break_end"] is None

    shift = await open_shift(db, employee.id)
    await shift_back(db, shift.id, break_start=15)
    r = await client.post("/timesheets/break-end", headers=employee_h)
    assert r.status_code == 200
    assert r.json()["break_time"] == 15
    assert r.json()["break_end"] is not None


async def test_multiple_breaks_accumulate(client, db, employee, employee_h):
    await client.post("/timesheets/clock-in", headers=employee_h)
    shift = await open_shift(db, employee.id)
    for mins in (10, 20):
        await client.post("/timesheets/break-start", headers=employee_h)
        await shift_back(db, shift.id, break_start=mins)
        await client.post("/timesheets/break-end", headers=employee_h)
    assert (await reload(db, Timesheet, shift.id)).break_time == 30


async def test_new_break_clears_previous_break_end(client, db, employee, employee_h):
    await client.post("/timesheets/clock-in", headers=employee_h)
    await client.post("/timesheets/break-start", headers=employee_h)
    await client.post("/timesheets/break-end", headers=employee_h)
    r = await client.post("/timesheets/break-start", headers=employee_h)
    assert r.status_code == 200
    assert r.json()["break_end"] is None


async def test_break_start_when_not_clocked_in(client, employee_h):
    r = await client.post("/timesheets/break-start", headers=employee_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "You are not clocked in"


async def test_break_start_twice(client, employee_h):
    await client.post("/timesheets/clock-in", headers=employee_h)
    await client.post("/timesheets/break-start", headers=employee_h)
    r = await client.post("/timesheets/break-start", headers=employee_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "You are already on a break"


async def test_break_end_when_not_clocked_in(client, employee_h):
    r = await client.post("/timesheets/break-end", headers=employee_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "You are not clocked in"


async def test_break_end_without_break(client, employee_h):
    await client.post("/timesheets/clock-in", headers=employee_h)
    r = await client.post("/timesheets/break-end", headers=employee_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "You are not on a break"


async def test_break_end_twice(client, employee_h):
    await client.post("/timesheets/clock-in", headers=employee_h)
    await client.post("/timesheets/break-start", headers=employee_h)
    await client.post("/timesheets/break-end", headers=employee_h)
    r = await client.post("/timesheets/break-end", headers=employee_h)
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# Clock out
# ---------------------------------------------------------------------------

async def test_clock_out_computes_payable_minutes(client, db, employee, employee_h):
    await client.post("/timesheets/clock-in", headers=employee_h)
    shift = await open_shift(db, employee.id)
    await shift_back(db, shift.id, clock_in=480)       # 8 hours ago
    s = await reload(db, Timesheet, shift.id)
    s.break_time = 30
    await db.commit()

    r = await client.post("/timesheets/clock-out", headers=employee_h)
    assert r.status_code == 200
    body = r.json()
    assert body["clock_out"] is not None
    assert body["payable_time"] == 450
    assert await open_shift(db, employee.id) is None


async def test_clock_out_while_on_break_rejected(client, db, employee, employee_h):
    await client.post("/timesheets/clock-in", headers=employee_h)
    await client.post("/timesheets/break-start", headers=employee_h)
    r = await client.post("/timesheets/clock-out", headers=employee_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "End your break before clocking out"
    assert await open_shift(db, employee.id) is not None


async def test_clock_out_when_not_clocked_in(client, employee_h):
    r = await client.post("/timesheets/clock-out", headers=employee_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "You are not clocked in"


async def test_can_clock_in_again_after_clock_out(client, db, employee, employee_h):
    await client.post("/timesheets/clock-in", headers=employee_h)
    await client.post("/timesheets/clock-out", headers=employee_h)
    r = await client.post("/timesheets/clock-in", headers=employee_h)
    assert r.status_code == 200
    count = (await db.execute(select(func.count()).select_from(Timesheet)
                              .where(Timesheet.user_id == employee.id))).scalar_one()
    assert count == 2


async def test_one_employees_actions_do_not_touch_anothers_shift(client, db, employee,
                                                                 manager, employee_h, manager_h):
    await client.post("/timesheets/clock-in", headers=employee_h)
    await client.post("/timesheets/clock-in", headers=manager_h)
    await client.post("/timesheets/clock-out", headers=employee_h)
    assert await open_shift(db, employee.id) is None
    assert await open_shift(db, manager.id) is not None


# ---------------------------------------------------------------------------
# My shifts / current shift
# ---------------------------------------------------------------------------

async def test_my_timesheets_only_mine_newest_first(client, employee, manager, employee_h,
                                                    make_shift):
    d1 = datetime(2026, 3, 2, 8, tzinfo=timezone.utc)
    d2 = datetime(2026, 3, 3, 8, tzinfo=timezone.utc)
    old = await make_shift(employee, d1, d1 + timedelta(hours=8), payable_time=480)
    new = await make_shift(employee, d2, d2 + timedelta(hours=8), payable_time=480)
    await make_shift(manager, d2, d2 + timedelta(hours=1), payable_time=60)
    r = await client.get("/timesheets/me", headers=employee_h)
    assert [s["id"] for s in r.json()] == [new.id, old.id]


async def test_current_shift(client, employee_h):
    r = await client.get("/timesheets/current", headers=employee_h)
    assert r.status_code == 200
    assert r.json() is None
    await client.post("/timesheets/clock-in", headers=employee_h)
    r = await client.get("/timesheets/current", headers=employee_h)
    assert r.json()["clock_out"] is None
    await client.post("/timesheets/clock-out", headers=employee_h)
    r = await client.get("/timesheets/current", headers=employee_h)
    assert r.json() is None


# ---------------------------------------------------------------------------
# Manager edits
# ---------------------------------------------------------------------------

def edit_payload(clock_in, clock_out, break_time=0):
    return {"clock_in": clock_in.isoformat(), "clock_out": clock_out.isoformat(),
            "break_time": break_time}


async def test_edit_completed_shift(client, db, employee, manager_h, make_shift):
    d = datetime(2026, 3, 2, 8, tzinfo=timezone.utc)
    s = await make_shift(employee, d, d + timedelta(hours=8), payable_time=480)
    new_in = datetime(2026, 3, 3, 9, tzinfo=timezone.utc)
    new_out = datetime(2026, 3, 3, 17, 30, tzinfo=timezone.utc)
    r = await client.put(f"/timesheets/{s.id}", json=edit_payload(new_in, new_out, 30),
                         headers=manager_h)
    assert r.status_code == 200
    row = await reload(db, Timesheet, s.id)
    assert row.clock_in == new_in and row.clock_out == new_out
    assert row.break_time == 30
    assert row.payable_time == 480                      # 510 - 30
    assert row.date == date(2026, 3, 3)                 # follows clock-in


async def test_edit_open_shift_rejected(client, db, employee, manager_h, make_shift):
    d = datetime.now(timezone.utc) - timedelta(hours=1)
    s = await make_shift(employee, d)
    r = await client.put(f"/timesheets/{s.id}",
                         json=edit_payload(d, d + timedelta(hours=2)), headers=manager_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "Cannot edit an open shift"


@pytest.mark.parametrize("delta_minutes, break_time, detail", [
    (0, 0, "Clock-Out must be after Clock-In"),
    (-60, 0, "Clock-Out must be after Clock-In"),
    (60, -1, "Break time cannot be negative"),
    (60, 61, "Break time exceeds shift length"),
])
async def test_edit_validation_leaves_shift_unchanged(client, db, employee, manager_h,
                                                      make_shift, delta_minutes, break_time,
                                                      detail):
    d = datetime(2026, 3, 2, 8, tzinfo=timezone.utc)
    s = await make_shift(employee, d, d + timedelta(hours=8), payable_time=480)
    new_in = datetime(2026, 3, 4, 8, tzinfo=timezone.utc)
    r = await client.put(f"/timesheets/{s.id}",
                         json=edit_payload(new_in, new_in + timedelta(minutes=delta_minutes),
                                           break_time),
                         headers=manager_h)
    assert r.status_code == 400
    assert r.json()["detail"] == detail
    row = await reload(db, Timesheet, s.id)
    assert row.clock_in == d and row.payable_time == 480


async def test_edit_break_equal_to_shift_gives_zero_payable(client, db, employee, manager_h,
                                                            make_shift):
    d = datetime(2026, 3, 2, 8, tzinfo=timezone.utc)
    s = await make_shift(employee, d, d + timedelta(hours=1), payable_time=60)
    r = await client.put(f"/timesheets/{s.id}", json=edit_payload(d, d + timedelta(hours=1), 60),
                         headers=manager_h)
    assert r.status_code == 200
    assert r.json()["payable_time"] == 0


async def test_edit_shift_not_found(client, manager_h):
    d = datetime(2026, 3, 2, 8, tzinfo=timezone.utc)
    r = await client.put("/timesheets/9999", json=edit_payload(d, d + timedelta(hours=1)),
                         headers=manager_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# Owner delete (password-gated)
# ---------------------------------------------------------------------------

async def test_delete_shift_with_password(client, db, employee, owner_h, make_shift):
    d = datetime(2026, 3, 2, 8, tzinfo=timezone.utc)
    s = await make_shift(employee, d, d + timedelta(hours=1), payable_time=60)
    r = await client.post(f"/timesheets/{s.id}/delete", json={"password": DEFAULT_PASSWORD},
                          headers=owner_h)
    assert r.status_code == 200
    assert r.json() == {"message": "Timesheet Deleted"}
    assert await reload(db, Timesheet, s.id) is None


async def test_delete_shift_wrong_password(client, db, employee, owner_h, make_shift):
    d = datetime(2026, 3, 2, 8, tzinfo=timezone.utc)
    s = await make_shift(employee, d, d + timedelta(hours=1), payable_time=60)
    r = await client.post(f"/timesheets/{s.id}/delete", json={"password": "nope"},
                          headers=owner_h)
    assert r.status_code == 403
    assert await reload(db, Timesheet, s.id) is not None


async def test_delete_open_shift_allowed(client, db, employee, owner_h, make_shift):
    """Deleting a bogus clock-in that is still open is the main use case."""
    s = await make_shift(employee, datetime.now(timezone.utc))
    r = await client.post(f"/timesheets/{s.id}/delete", json={"password": DEFAULT_PASSWORD},
                          headers=owner_h)
    assert r.status_code == 200


async def test_delete_shift_not_found(client, owner_h):
    r = await client.post("/timesheets/9999/delete", json={"password": DEFAULT_PASSWORD},
                          headers=owner_h)
    assert_not_found(r)


async def test_delete_shift_requires_password(client, owner_h, employee, make_shift):
    s = await make_shift(employee, datetime.now(timezone.utc))
    r = await client.post(f"/timesheets/{s.id}/delete", json={}, headers=owner_h)
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# Rounding (through the real clock-out, not the private helper)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("worked_seconds, minutes", [(30, 0), (90, 1), (8 * 3600 + 50, 480)])
async def test_clock_out_drops_partial_minutes(client, db, employee, employee_h,
                                               worked_seconds, minutes):
    await client.post("/timesheets/clock-in", headers=employee_h)
    shift = await open_shift(db, employee.id)
    row = await reload(db, Timesheet, shift.id)
    row.clock_in = datetime.now(timezone.utc) - timedelta(seconds=worked_seconds)
    await db.commit()
    r = await client.post("/timesheets/clock-out", headers=employee_h)
    assert r.json()["payable_time"] == minutes


# ---------------------------------------------------------------------------
# Rules added after review
# ---------------------------------------------------------------------------

async def test_edit_with_no_break(client, db, employee, manager_h, make_shift):
    d = datetime(2026, 3, 2, 13, tzinfo=timezone.utc)
    s = await make_shift(employee, d, d + timedelta(hours=8), break_time=30, payable_time=450)
    r = await client.put(f"/timesheets/{s.id}",
                         json=edit_payload(d, d + timedelta(hours=8), 0), headers=manager_h)
    assert r.status_code == 200
    assert r.json()["break_time"] == 0
    assert r.json()["payable_time"] == 480


@known_bug("two simultaneous clock-ins both create a shift")
async def test_simultaneous_clock_ins_make_one_shift(client, db, employee, employee_h):
    results = await asyncio.gather(*[client.post("/timesheets/clock-in", headers=employee_h)
                                     for _ in range(2)])
    assert sorted(r.status_code for r in results) == [200, 400]
    count = (await db.execute(select(func.count()).select_from(Timesheet)
                              .where(Timesheet.user_id == employee.id))).scalar_one()
    assert count == 1
    # And the follow-up actions keep working.
    assert (await client.get("/timesheets/current", headers=employee_h)).status_code == 200
    assert (await client.post("/timesheets/clock-out", headers=employee_h)).status_code == 200


async def test_midday_clock_in_is_filed_under_today(client, employee_h, monkeypatch):
    """Noon in Akron: UTC and Eastern agree on the date."""
    monkeypatch.setattr("services.timesheet_service.datetime",
                        frozen_datetime(datetime(2026, 3, 2, 17, 0, tzinfo=timezone.utc)))
    r = await client.post("/timesheets/clock-in", headers=employee_h)
    assert r.json()["date"] == "2026-03-02"


@known_bug("shift dates use the UTC day, not business local (Eastern) time")
async def test_evening_clock_in_is_filed_under_local_day(client, employee_h, monkeypatch):
    """9 p.m. Mar 2 in Akron is already Mar 3 in UTC; the shift belongs to Mar 2."""
    monkeypatch.setattr("services.timesheet_service.datetime",
                        frozen_datetime(datetime(2026, 3, 3, 2, 0, tzinfo=timezone.utc)))
    r = await client.post("/timesheets/clock-in", headers=employee_h)
    assert r.json()["date"] == "2026-03-02"


@known_bug("shift dates use the UTC day, not business local (Eastern) time")
async def test_edited_evening_shift_is_filed_under_local_day(client, db, employee, manager_h,
                                                             make_shift):
    d = datetime(2026, 3, 1, 13, tzinfo=timezone.utc)
    s = await make_shift(employee, d, d + timedelta(hours=1), payable_time=60)
    evening = datetime(2026, 3, 3, 0, 30, tzinfo=timezone.utc)     # 7:30 p.m. Mar 2, Eastern
    r = await client.put(f"/timesheets/{s.id}",
                         json=edit_payload(evening, evening + timedelta(hours=2)),
                         headers=manager_h)
    assert r.status_code == 200
    assert (await reload(db, Timesheet, s.id)).date == date(2026, 3, 2)

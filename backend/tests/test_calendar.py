"""
Calendar page: /scheduled_jobs routes — create, list, get, edit (incl. dates),
delete.
"""

import pytest

from conftest import reload
from models.scheduled_job import ScheduledJob
from conftest import assert_not_found, business_year, known_bug, racy_known_bug  # noqa: F401


def event_payload(**overrides):
    data = {
        "job_name": "Smith house wash",
        "job_comments": "Bring the long ladder",
        "job_start_date": "2026-05-04T08:00:00+00:00",
        "job_end_date": "2026-05-04T16:00:00+00:00",
        "employees": [],
    }
    data.update(overrides)
    return data


async def test_create_event(client, db, manager_h, employee, manager):
    r = await client.post("/scheduled_jobs/",
                          json=event_payload(employees=[employee.id, manager.id]),
                          headers=manager_h)
    assert r.status_code == 200
    body = r.json()
    assert body["job_name"] == "Smith house wash"
    assert body["job_comments"] == "Bring the long ladder"
    assert body["employees"] == [employee.id, manager.id]
    assert body["job_start_date"].startswith("2026-05-04T08:00:00")
    assert body["job_end_date"].startswith("2026-05-04T16:00:00")
    row = await reload(db, ScheduledJob, body["id"])
    assert row.employees == [employee.id, manager.id]


async def test_create_event_defaults(client, manager_h):
    data = event_payload()
    del data["employees"]
    del data["job_comments"]
    r = await client.post("/scheduled_jobs/", json=data, headers=manager_h)
    assert r.status_code == 200
    assert r.json()["employees"] == []
    assert r.json()["job_comments"] is None


@pytest.mark.parametrize("bad", [
    {"job_name": None},
    {"job_start_date": "next tuesday"},
    {"job_end_date": None},
    {"employees": ["eli"]},
])
async def test_create_event_validation(client, manager_h, bad):
    r = await client.post("/scheduled_jobs/", json=event_payload(**bad), headers=manager_h)
    assert r.status_code == 422


async def test_list_events_visible_to_employees(client, manager_h, employee_h):
    await client.post("/scheduled_jobs/", json=event_payload(job_name="A"), headers=manager_h)
    await client.post("/scheduled_jobs/", json=event_payload(job_name="B"), headers=manager_h)
    r = await client.get("/scheduled_jobs/", headers=employee_h)
    assert r.status_code == 200
    assert sorted(e["job_name"] for e in r.json()) == ["A", "B"]


async def test_get_event(client, manager_h, employee_h):
    await client.post("/scheduled_jobs/", json=event_payload(job_name="Other"), headers=manager_h)
    e = (await client.post("/scheduled_jobs/", json=event_payload(), headers=manager_h)).json()
    r = await client.get(f"/scheduled_jobs/{e['id']}", headers=employee_h)
    assert r.status_code == 200
    assert r.json()["job_name"] == "Smith house wash"


async def test_get_event_not_found(client, employee_h):
    r = await client.get("/scheduled_jobs/9999", headers=employee_h)
    assert_not_found(r)


async def test_update_event_name_comments_employees(client, db, manager_h, employee):
    e = (await client.post("/scheduled_jobs/", json=event_payload(), headers=manager_h)).json()
    r = await client.put(f"/scheduled_jobs/{e['id']}",
                         json=event_payload(job_name="Renamed", job_comments=None,
                                            employees=[employee.id]),
                         headers=manager_h)
    assert r.status_code == 200
    row = await reload(db, ScheduledJob, e["id"])
    assert row.job_name == "Renamed"
    assert row.job_comments is None
    assert row.employees == [employee.id]


async def test_update_event_can_clear_employees(client, db, manager_h, employee):
    e = (await client.post("/scheduled_jobs/", json=event_payload(employees=[employee.id]),
                           headers=manager_h)).json()
    await client.put(f"/scheduled_jobs/{e['id']}", json=event_payload(employees=[]),
                     headers=manager_h)
    assert (await reload(db, ScheduledJob, e["id"])).employees == []


@known_bug("update_scheduled_job ignores the new dates")
async def test_update_event_moves_dates(client, db, manager_h):
    """Known bug (see the known_bug mark): edits currently ignore new dates."""
    e = (await client.post("/scheduled_jobs/", json=event_payload(), headers=manager_h)).json()
    r = await client.put(f"/scheduled_jobs/{e['id']}", json=event_payload(
        job_start_date="2026-05-06T09:00:00+00:00",
        job_end_date="2026-05-07T12:00:00+00:00"), headers=manager_h)
    assert r.status_code == 200
    assert r.json()["job_start_date"].startswith("2026-05-06T09:00:00")
    assert r.json()["job_end_date"].startswith("2026-05-07T12:00:00")


async def test_update_event_not_found(client, manager_h):
    r = await client.put("/scheduled_jobs/9999", json=event_payload(), headers=manager_h)
    assert_not_found(r)


@known_bug("no end-after-start check")
async def test_event_ending_before_start_rejected_on_create(client, db, manager_h):
    """Known bug (see the known_bug mark): end must not be before start."""
    r = await client.post("/scheduled_jobs/", json=event_payload(
        job_start_date="2026-05-04T08:00:00+00:00",
        job_end_date="2026-05-03T08:00:00+00:00"), headers=manager_h)
    assert r.status_code in (400, 422)
    assert (await client.get("/scheduled_jobs/", headers=manager_h)).json() == []


@known_bug("no end-after-start check")
async def test_event_ending_before_start_rejected_on_edit(client, db, manager_h):
    """Known bug (see the known_bug mark)."""
    e = (await client.post("/scheduled_jobs/", json=event_payload(), headers=manager_h)).json()
    r = await client.put(f"/scheduled_jobs/{e['id']}", json=event_payload(
        job_start_date="2026-05-04T08:00:00+00:00",
        job_end_date="2026-05-04T07:59:00+00:00"), headers=manager_h)
    assert r.status_code in (400, 422)


async def test_event_with_same_start_and_end_allowed(client, manager_h):
    r = await client.post("/scheduled_jobs/", json=event_payload(
        job_start_date="2026-05-04T08:00:00+00:00",
        job_end_date="2026-05-04T08:00:00+00:00"), headers=manager_h)
    assert r.status_code == 200


@known_bug("assigned employee IDs are not checked")
@pytest.mark.parametrize("who", ["unknown", "inactive", "owner"])
async def test_event_rejects_non_assignable_employees(client, manager_h, make_user, owner,
                                                      who):
    """Known bug (see the known_bug mark): only active Employees/Managers can be assigned."""
    if who == "unknown":
        bad_id = 9999
    elif who == "inactive":
        bad_id = (await make_user("Employee", is_active=False)).id
    else:
        bad_id = owner.id
    r = await client.post("/scheduled_jobs/", json=event_payload(employees=[bad_id]),
                          headers=manager_h)
    assert r.status_code in (400, 422)


@known_bug("assigned employee IDs are not checked")
async def test_event_edit_rejects_unknown_employee(client, db, manager_h, employee):
    """Known bug (see the known_bug mark)."""
    e = (await client.post("/scheduled_jobs/", json=event_payload(employees=[employee.id]),
                           headers=manager_h)).json()
    r = await client.put(f"/scheduled_jobs/{e['id']}", json=event_payload(employees=[9999]),
                         headers=manager_h)
    assert r.status_code in (400, 422)
    assert (await reload(db, ScheduledJob, e["id"])).employees == [employee.id]


@known_bug("assigned employee IDs are not checked")
async def test_event_edit_rejects_newly_added_inactive_worker(client, db, manager_h, employee,
                                                              make_user):
    gone = await make_user("Employee", is_active=False)
    e = (await client.post("/scheduled_jobs/", json=event_payload(employees=[employee.id]),
                           headers=manager_h)).json()
    r = await client.put(f"/scheduled_jobs/{e['id']}",
                         json=event_payload(employees=[employee.id, gone.id]), headers=manager_h)
    assert r.status_code in (400, 422)
    assert (await reload(db, ScheduledJob, e["id"])).employees == [employee.id]


async def test_event_edit_keeps_worker_deactivated_since(client, db, manager_h, owner_h,
                                                         employee):
    """Agreed rule: workers already on an event may stay after being deactivated;
    only newly added workers must be active. Renaming such an event must work."""
    e = (await client.post("/scheduled_jobs/", json=event_payload(employees=[employee.id]),
                           headers=manager_h)).json()
    await client.post(f"/users/{employee.id}/deactivate", headers=owner_h)
    r = await client.put(f"/scheduled_jobs/{e['id']}",
                         json=event_payload(job_name="Renamed", employees=[employee.id]),
                         headers=manager_h)
    assert r.status_code == 200
    row = await reload(db, ScheduledJob, e["id"])
    assert (row.job_name, row.employees) == ("Renamed", [employee.id])


@known_bug("blank event names are accepted")
@pytest.mark.parametrize("name", ["", "   "])
async def test_event_blank_name_rejected(client, manager_h, name):
    r = await client.post("/scheduled_jobs/", json=event_payload(job_name=name),
                          headers=manager_h)
    assert r.status_code in (400, 422)


async def test_delete_event(client, db, manager_h):
    e = (await client.post("/scheduled_jobs/", json=event_payload(), headers=manager_h)).json()
    r = await client.delete(f"/scheduled_jobs/{e['id']}", headers=manager_h)
    assert r.status_code == 200
    assert r.json() == {"message": "Job deleted"}
    assert await reload(db, ScheduledJob, e["id"]) is None


async def test_delete_event_not_found(client, manager_h):
    r = await client.delete("/scheduled_jobs/9999", headers=manager_h)
    assert_not_found(r)

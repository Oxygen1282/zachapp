"""
Jobs page: /jobs routes — create (frozen address, default status), list order,
get, edit (job type cascade to estimates, address re-freeze), guarded delete.
"""

import secrets
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from conftest import reload
from models.estimate import Estimate
from models.invoice import Invoice
from models.job import Job
from models.job_finances import JobFinances
from conftest import assert_not_found, business_year, known_bug, racy_known_bug  # noqa: F401

DEFAULT_STATUS = "New (No Estimates)"


def job_payload(client, **overrides):
    data = {
        "client_id": client.id,
        "client_address_id": client.addresses[0].id,
        "description": "Wash the house",
        "job_type": "Rad Power Washing",
    }
    data.update(overrides)
    return data


async def add_estimate(db, client, job=None, job_type="Rad Power Washing"):
    e = Estimate(client_id=client.id, job_id=job.id if job else None, address="x",
                 job_type=job_type, public_token=secrets.token_urlsafe(16))
    db.add(e)
    await db.commit()
    await db.refresh(e)
    return e


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------

async def test_create_job_freezes_composed_address(client, db, manager_h, make_client):
    c = await make_client(addresses=[dict(street="1 Main St", street_line2="Apt 2",
                                          city="Boise", state="ID", zip="83702")])
    before = datetime.now(timezone.utc)
    r = await client.post("/jobs/", json=job_payload(c), headers=manager_h)
    assert r.status_code == 200
    body = r.json()
    assert body["address"] == "1 Main St, Apt 2, Boise, ID 83702"
    assert body["client_id"] == c.id
    assert body["description"] == "Wash the house"
    assert body["job_type"] == "Rad Power Washing"
    row = await reload(db, Job, body["id"])
    assert row.last_modified >= before - timedelta(seconds=1)


async def test_create_job_address_without_line2(client, manager_h, make_client):
    c = await make_client(addresses=[dict(street="9 Oak Ave", city="Meridian",
                                          state="ID", zip="83642")])
    r = await client.post("/jobs/", json=job_payload(c), headers=manager_h)
    assert r.json()["address"] == "9 Oak Ave, Meridian, ID 83642"


@known_bug("default status is still 'New'")
async def test_create_job_default_status_is_new_no_estimates(client, manager_h, make_client):
    """Known bug (see the known_bug mark): agreed default is 'New (No Estimates)'."""
    c = await make_client()
    r = await client.post("/jobs/", json=job_payload(c), headers=manager_h)
    assert r.status_code == 200
    assert r.json()["status"] == DEFAULT_STATUS


async def test_create_job_with_explicit_status(client, manager_h, make_client):
    c = await make_client()
    r = await client.post("/jobs/", json=job_payload(c, status="Scheduled"), headers=manager_h)
    assert r.json()["status"] == "Scheduled"


async def test_create_job_rad_renovations(client, manager_h, make_client):
    c = await make_client()
    r = await client.post("/jobs/", json=job_payload(c, job_type="Rad Renovations"),
                          headers=manager_h)
    assert r.json()["job_type"] == "Rad Renovations"


@pytest.mark.parametrize("job_type", ["Rad Plumbing", "", None])
async def test_create_job_invalid_job_type(client, manager_h, make_client, job_type):
    c = await make_client()
    r = await client.post("/jobs/", json=job_payload(c, job_type=job_type), headers=manager_h)
    assert r.status_code == 422


async def test_create_job_client_not_found(client, manager_h, make_client):
    c = await make_client()
    r = await client.post("/jobs/", json=job_payload(c, client_id=9999), headers=manager_h)
    assert_not_found(r)
    assert r.json()["detail"] == "Client does not exist"


async def test_create_job_with_another_clients_address(client, db, manager_h, make_client):
    mine = await make_client(name="Mine")
    theirs = await make_client(name="Theirs")
    r = await client.post("/jobs/",
                          json=job_payload(mine, client_address_id=theirs.addresses[0].id),
                          headers=manager_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "Chosen address does not exist for this client"
    assert (await db.execute(select(func.count()).select_from(Job))).scalar_one() == 0


async def test_create_job_with_missing_address(client, manager_h, make_client):
    c = await make_client()
    r = await client.post("/jobs/", json=job_payload(c, client_address_id=9999),
                          headers=manager_h)
    assert r.status_code == 400


@pytest.mark.parametrize("missing", ["client_id", "client_address_id", "job_type"])
async def test_create_job_missing_required_field(client, manager_h, make_client, missing):
    c = await make_client()
    data = job_payload(c)
    del data[missing]
    r = await client.post("/jobs/", json=data, headers=manager_h)
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# List / get
# ---------------------------------------------------------------------------

async def test_list_jobs_most_recently_modified_first(client, manager_h, employee_h, make_client):
    c = await make_client()
    a = (await client.post("/jobs/", json=job_payload(c, description="A"), headers=manager_h)).json()
    b = (await client.post("/jobs/", json=job_payload(c, description="B"), headers=manager_h)).json()
    r = await client.get("/jobs/", headers=employee_h)
    assert [j["id"] for j in r.json()] == [b["id"], a["id"]]

    await client.put(f"/jobs/{a['id']}",
                     json={"description": "A2", "status": "Scheduled",
                           "job_type": "Rad Power Washing"},
                     headers=manager_h)
    r = await client.get("/jobs/", headers=employee_h)
    assert [j["id"] for j in r.json()] == [a["id"], b["id"]]


async def test_get_job(client, employee_h, make_job):
    await make_job(description="Not me")
    j = await make_job(description="Fetch me")
    r = await client.get(f"/jobs/{j.id}", headers=employee_h)
    assert r.status_code == 200
    assert r.json()["description"] == "Fetch me"


async def test_get_job_not_found(client, employee_h):
    r = await client.get("/jobs/9999", headers=employee_h)
    assert_not_found(r)
    assert r.json()["detail"] == "Job not found"


# ---------------------------------------------------------------------------
# Edit
# ---------------------------------------------------------------------------

async def test_update_job_description_and_status(client, db, manager_h, make_job):
    j = await make_job()
    old_modified = j.last_modified
    r = await client.put(f"/jobs/{j.id}",
                         json={"description": "Updated", "status": "In Progress",
                               "job_type": "Rad Power Washing"},
                         headers=manager_h)
    assert r.status_code == 200
    row = await reload(db, Job, j.id)
    assert row.description == "Updated"
    assert row.status == "In Progress"
    assert row.last_modified > old_modified


async def test_update_job_type_cascades_to_linked_estimates(client, db, manager_h,
                                                            make_client, make_job):
    c = await make_client()
    j = await make_job(client=c, job_type="Rad Power Washing")
    linked = await add_estimate(db, c, job=j)
    unlinked = await add_estimate(db, c, job=None)

    r = await client.put(f"/jobs/{j.id}",
                         json={"description": "x", "status": "Scheduled",
                               "job_type": "Rad Renovations"},
                         headers=manager_h)
    assert r.status_code == 200
    assert r.json()["job_type"] == "Rad Renovations"
    assert (await reload(db, Estimate, linked.id)).job_type == "Rad Renovations"
    assert (await reload(db, Estimate, unlinked.id)).job_type == "Rad Power Washing"


async def test_update_job_changes_address_when_given(client, db, manager_h, make_client, make_job):
    c = await make_client(addresses=[
        dict(street="1 Main St", city="Boise", state="ID", zip="83702"),
        dict(street="9 Oak Ave", city="Meridian", state="ID", zip="83642"),
    ])
    j = await make_job(client=c, address="1 Main St, Boise, ID 83702")
    r = await client.put(f"/jobs/{j.id}",
                         json={"description": "x", "status": "Scheduled",
                               "job_type": "Rad Power Washing",
                               "client_address_id": c.addresses[1].id},
                         headers=manager_h)
    assert r.status_code == 200
    assert r.json()["address"] == "9 Oak Ave, Meridian, ID 83642"


async def test_update_job_keeps_address_when_not_given(client, manager_h, make_job):
    j = await make_job(address="Frozen Address")
    r = await client.put(f"/jobs/{j.id}",
                         json={"description": "x", "status": "Scheduled",
                               "job_type": "Rad Power Washing"},
                         headers=manager_h)
    assert r.json()["address"] == "Frozen Address"


async def test_update_job_with_another_clients_address(client, db, manager_h, make_client,
                                                       make_job):
    mine = await make_client(name="Mine")
    theirs = await make_client(name="Theirs")
    j = await make_job(client=mine, address="Original")
    r = await client.put(f"/jobs/{j.id}",
                         json={"description": "x", "status": "Scheduled",
                               "job_type": "Rad Power Washing",
                               "client_address_id": theirs.addresses[0].id},
                         headers=manager_h)
    assert r.status_code == 400
    assert (await reload(db, Job, j.id)).address == "Original"


async def test_update_job_not_found(client, manager_h):
    r = await client.put("/jobs/9999",
                         json={"description": "x", "status": "Scheduled",
                               "job_type": "Rad Power Washing"},
                         headers=manager_h)
    assert_not_found(r)


@known_bug("an edit without a status resets it to 'New'")
async def test_update_job_without_status_keeps_current_status(client, db, manager_h, make_job):
    """Known bug (see the known_bug mark): a missing status means 'leave it alone'."""
    j = await make_job(status="Scheduled")
    r = await client.put(f"/jobs/{j.id}",
                         json={"description": "x", "job_type": "Rad Power Washing"},
                         headers=manager_h)
    assert r.status_code == 200
    assert (await reload(db, Job, j.id)).status == "Scheduled"


ALL_STATUSES = ["New (No Estimates)", "Estimate Drafted", "Estimate Sent", "Scheduled",
                "In Progress", "Completed", "Paid", "Canceled"]


@pytest.mark.parametrize("status", ALL_STATUSES)
async def test_every_listed_status_is_accepted(client, manager_h, make_job, status):
    j = await make_job()
    r = await client.put(f"/jobs/{j.id}",
                         json={"description": "x", "status": status,
                               "job_type": "Rad Power Washing"},
                         headers=manager_h)
    assert r.status_code == 200
    assert r.json()["status"] == status


@known_bug("job status is free text")
@pytest.mark.parametrize("status", ["banana", "Shceduled", "New", "No Estimates", "paid"])
async def test_unknown_status_rejected_on_update(client, db, manager_h, make_job, status):
    """Known bug (see the known_bug mark): only the agreed status list is allowed."""
    j = await make_job(status="Scheduled")
    r = await client.put(f"/jobs/{j.id}",
                         json={"description": "x", "status": status,
                               "job_type": "Rad Power Washing"},
                         headers=manager_h)
    assert r.status_code == 422
    assert (await reload(db, Job, j.id)).status == "Scheduled"


@known_bug("job status is free text")
@pytest.mark.parametrize("status", ["banana", "New"])
async def test_unknown_status_rejected_on_create(client, db, manager_h, make_client, status):
    """Known bug (see the known_bug mark): only the agreed status list is allowed."""
    c = await make_client()
    r = await client.post("/jobs/", json=job_payload(c, status=status), headers=manager_h)
    assert r.status_code == 422
    assert (await db.execute(select(func.count()).select_from(Job))).scalar_one() == 0


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------

async def test_delete_job(client, db, manager_h, make_job):
    j = await make_job()
    r = await client.delete(f"/jobs/{j.id}", headers=manager_h)
    assert r.status_code == 200
    assert r.json() == {"message": "Job deleted"}
    assert await reload(db, Job, j.id) is None


async def test_delete_job_with_invoices_blocked(client, db, manager_h, make_job):
    j = await make_job()
    db.add(Invoice(job_id=j.id, public_token=secrets.token_urlsafe(16)))
    await db.commit()
    r = await client.delete(f"/jobs/{j.id}", headers=manager_h)
    assert r.status_code == 400
    assert "invoices" in r.json()["detail"]
    assert await reload(db, Job, j.id) is not None


async def test_delete_job_ignores_other_jobs_invoices(client, db, manager_h, make_job):
    """The guard must count only THIS job's invoices."""
    billed = await make_job(description="billed")
    db.add(Invoice(job_id=billed.id, public_token=secrets.token_urlsafe(16)))
    await db.commit()
    free = await make_job(description="free")
    r = await client.delete(f"/jobs/{free.id}", headers=manager_h)
    assert r.status_code == 200
    assert await reload(db, Job, free.id) is None


async def test_delete_job_unlinks_but_keeps_estimates(client, db, manager_h, make_client,
                                                      make_job):
    c = await make_client()
    j = await make_job(client=c)
    other_job = await make_job(client=c, description="other")
    e = await add_estimate(db, c, job=j)
    untouched = await add_estimate(db, c, job=other_job)
    r = await client.delete(f"/jobs/{j.id}", headers=manager_h)
    assert r.status_code == 200
    est = await reload(db, Estimate, e.id)
    assert est is not None
    assert est.job_id is None
    # Only the deleted job's estimates are unlinked.
    assert (await reload(db, Estimate, untouched.id)).job_id == other_job.id


async def test_delete_job_removes_its_finances(client, db, manager_h, make_job):
    j = await make_job()
    db.add(JobFinances(job_id=j.id, money_in=100.0, materials_out={}, employees_out=[]))
    await db.commit()
    r = await client.delete(f"/jobs/{j.id}", headers=manager_h)
    assert r.status_code == 200
    count = (await db.execute(select(func.count()).select_from(JobFinances)
                              .where(JobFinances.job_id == j.id))).scalar_one()
    assert count == 0


async def test_delete_job_not_found(client, manager_h):
    r = await client.delete("/jobs/9999", headers=manager_h)
    assert_not_found(r)

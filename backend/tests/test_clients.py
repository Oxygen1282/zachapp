"""
Clients page: /clients routes — create (with addresses), list order, get,
edit (address replacement), and guarded delete.
"""

import secrets
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from conftest import reload
from models.client import Client
from models.client_address import ClientAddress
from models.estimate import Estimate
from models.job import Job
from conftest import assert_not_found, business_year, known_bug, racy_known_bug  # noqa: F401

ADDR_1 = {"street": "1 Main St", "street_line2": "Apt 2", "city": "Boise",
          "state": "ID", "zip": "83702"}
ADDR_2 = {"street": "9 Oak Ave", "street_line2": None, "city": "Meridian",
          "state": "ID", "zip": "83642"}
ADDR_3 = {"street": "4 Pine Rd", "street_line2": "Suite 100", "city": "Nampa",
          "state": "ID", "zip": "83651"}


def client_payload(**overrides):
    data = {"name": "Jane Doe", "phone": "555-1234", "email": "jane@x.com",
            "addresses": [ADDR_1, ADDR_2]}
    data.update(overrides)
    return data


ADDR_FIELDS = ("street", "street_line2", "city", "state", "zip")


def addr_set(addresses):
    """Every field of every address, so a lost line 2 or swapped city/state shows."""
    return {tuple(a[f] for f in ADDR_FIELDS) for a in addresses}


async def address_count(db, client_id):
    return (await db.execute(select(func.count()).select_from(ClientAddress)
                             .where(ClientAddress.client_id == client_id))).scalar_one()


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------

async def test_create_client_with_addresses(client, db, manager_h):
    before = datetime.now(timezone.utc)
    r = await client.post("/clients/", json=client_payload(), headers=manager_h)
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "Jane Doe"
    assert body["phone"] == "555-1234"
    assert body["email"] == "jane@x.com"
    assert len(body["addresses"]) == 2
    assert addr_set(body["addresses"]) == addr_set([ADDR_1, ADDR_2])
    assert all("id" in a for a in body["addresses"])

    rows = (await db.execute(select(ClientAddress)
                             .where(ClientAddress.client_id == body["id"]))).scalars().all()
    assert addr_set([{f: getattr(a, f) for f in ADDR_FIELDS} for a in rows]) == \
        addr_set([ADDR_1, ADDR_2])
    row = await reload(db, Client, body["id"])
    assert row.last_modified >= before - timedelta(seconds=1)
    assert await address_count(db, body["id"]) == 2


async def test_create_client_minimal(client, manager_h):
    r = await client.post("/clients/", json={"name": "Just A Name"}, headers=manager_h)
    assert r.status_code == 200
    body = r.json()
    assert body["phone"] is None and body["email"] is None
    assert body["addresses"] == []


async def test_create_client_requires_name(client, manager_h):
    r = await client.post("/clients/", json={"phone": "1"}, headers=manager_h)
    assert r.status_code == 422


@pytest.mark.parametrize("missing", ["street", "city", "state", "zip"])
async def test_create_client_address_requires_fields(client, manager_h, missing):
    addr = dict(ADDR_2)
    del addr[missing]
    r = await client.post("/clients/", json=client_payload(addresses=[addr]), headers=manager_h)
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# List / get
# ---------------------------------------------------------------------------

async def test_list_clients_most_recently_modified_first(client, manager_h, employee_h):
    a = (await client.post("/clients/", json=client_payload(name="A"), headers=manager_h)).json()
    b = (await client.post("/clients/", json=client_payload(name="B"), headers=manager_h)).json()

    r = await client.get("/clients/", headers=employee_h)
    assert [c["id"] for c in r.json()] == [b["id"], a["id"]]

    # Editing A bumps it back to the top.
    await client.put(f"/clients/{a['id']}", json=client_payload(name="A2"), headers=manager_h)
    r = await client.get("/clients/", headers=employee_h)
    assert [c["id"] for c in r.json()] == [a["id"], b["id"]]


async def test_list_clients_includes_addresses(client, manager_h, make_client):
    await make_client()
    r = await client.get("/clients/", headers=manager_h)
    assert len(r.json()[0]["addresses"]) == 1


async def test_get_client(client, employee_h, make_client):
    await make_client(name="Someone Else", email="else@x.com")
    c = await make_client(name="Fetch Me")
    r = await client.get(f"/clients/{c.id}", headers=employee_h)
    assert r.status_code == 200
    assert r.json()["name"] == "Fetch Me"
    assert r.json()["addresses"][0]["city"] == "Boise"


async def test_get_client_not_found(client, employee_h):
    r = await client.get("/clients/9999", headers=employee_h)
    assert_not_found(r)
    assert r.json()["detail"] == "Client not found"


# ---------------------------------------------------------------------------
# Edit
# ---------------------------------------------------------------------------

async def test_update_client_fields_and_replace_addresses(client, db, manager_h, make_client):
    c = await make_client()
    old_addr_id = c.addresses[0].id
    old_modified = c.last_modified

    r = await client.put(f"/clients/{c.id}",
                         json=client_payload(name="New Name", phone=None, email="new@x.com",
                                             addresses=[ADDR_2, ADDR_3]),
                         headers=manager_h)
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "New Name"
    assert body["phone"] is None
    assert body["email"] == "new@x.com"
    # ADDR_3 has a line 2, so an edit that drops line 2 shows up here.
    assert addr_set(body["addresses"]) == addr_set([ADDR_2, ADDR_3])
    saved = (await client.get(f"/clients/{c.id}", headers=manager_h)).json()
    assert addr_set(saved["addresses"]) == addr_set([ADDR_2, ADDR_3])

    # The old address row is gone from the database, not just unlinked.
    assert await reload(db, ClientAddress, old_addr_id) is None
    assert await address_count(db, c.id) == 2
    assert (await reload(db, Client, c.id)).last_modified > old_modified


async def test_update_client_can_remove_all_addresses(client, db, manager_h, make_client):
    c = await make_client()
    r = await client.put(f"/clients/{c.id}", json=client_payload(addresses=[]), headers=manager_h)
    assert r.status_code == 200
    assert r.json()["addresses"] == []
    assert await address_count(db, c.id) == 0


async def test_update_client_does_not_change_existing_job_addresses(
        client, db, manager_h, make_client, make_job):
    """Jobs freeze the address text when created; editing the client later must
    not rewrite where past jobs happened."""
    c = await make_client()
    job = await make_job(client=c, address="1 Main St, Boise, ID 83702")
    await client.put(f"/clients/{c.id}", json=client_payload(addresses=[ADDR_2]),
                     headers=manager_h)
    assert (await reload(db, Job, job.id)).address == "1 Main St, Boise, ID 83702"


async def test_update_client_not_found(client, manager_h):
    r = await client.put("/clients/9999", json=client_payload(), headers=manager_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------

async def test_delete_client_removes_client_and_addresses(client, db, manager_h, make_client):
    c = await make_client(addresses=[ADDR_1, ADDR_2])
    r = await client.delete(f"/clients/{c.id}", headers=manager_h)
    assert r.status_code == 200
    assert r.json() == {"message": "Client deleted"}
    assert await reload(db, Client, c.id) is None
    assert await address_count(db, c.id) == 0


async def test_delete_client_with_jobs_blocked(client, db, manager_h, make_job, make_client):
    c = await make_client()
    await make_job(client=c)
    r = await client.delete(f"/clients/{c.id}", headers=manager_h)
    assert r.status_code == 400
    assert "still has jobs" in r.json()["detail"]
    assert await reload(db, Client, c.id) is not None


async def test_delete_client_with_estimates_blocked(client, db, manager_h, make_client):
    c = await make_client()
    db.add(Estimate(client_id=c.id, address="x", job_type="Rad Power Washing",
                    public_token=secrets.token_urlsafe(16)))
    await db.commit()
    r = await client.delete(f"/clients/{c.id}", headers=manager_h)
    assert r.status_code == 400
    assert "estimate" in r.json()["detail"].lower()
    assert await reload(db, Client, c.id) is not None


async def test_delete_client_ignores_other_clients_jobs_and_estimates(client, db, manager_h,
                                                                       make_job, make_client):
    """The guards must count only THIS client's jobs/estimates."""
    busy = await make_client(name="Busy", email="busy@x.com")
    await make_job(client=busy)
    db.add(Estimate(client_id=busy.id, address="x", job_type="Rad Power Washing",
                    public_token=secrets.token_urlsafe(16)))
    await db.commit()
    idle = await make_client(name="Idle", email="idle@x.com")
    r = await client.delete(f"/clients/{idle.id}", headers=manager_h)
    assert r.status_code == 200
    assert await reload(db, Client, idle.id) is None
    assert await reload(db, Client, busy.id) is not None


@known_bug("blank client names are accepted")
@pytest.mark.parametrize("name", ["", "   "])
async def test_create_client_blank_name_rejected(client, db, manager_h, name):
    r = await client.post("/clients/", json=client_payload(name=name), headers=manager_h)
    assert r.status_code in (400, 422)
    assert (await db.execute(select(func.count()).select_from(Client))).scalar_one() == 0


@known_bug("blank client names are accepted")
async def test_update_client_blank_name_rejected(client, db, manager_h, make_client):
    c = await make_client(name="Keep Me")
    r = await client.put(f"/clients/{c.id}", json=client_payload(name="  "), headers=manager_h)
    assert r.status_code in (400, 422)
    assert (await reload(db, Client, c.id)).name == "Keep Me"


async def test_delete_client_not_found(client, manager_h):
    r = await client.delete("/clients/9999", headers=manager_h)
    assert_not_found(r)


BLANK_ADDR = {"street": "", "street_line2": "", "city": "", "state": "", "zip": ""}


@known_bug("a client address with every field blank is accepted")
async def test_create_client_all_blank_address_rejected(client, db, manager_h):
    r = await client.post("/clients/", json=client_payload(addresses=[BLANK_ADDR]),
                          headers=manager_h)
    assert r.status_code in (400, 422)
    assert (await db.execute(select(func.count()).select_from(ClientAddress))).scalar_one() == 0


@known_bug("a client address with every field blank is accepted")
async def test_update_client_all_blank_address_rejected(client, db, manager_h, make_client):
    c = await make_client()
    r = await client.put(f"/clients/{c.id}", json=client_payload(addresses=[BLANK_ADDR]),
                         headers=manager_h)
    assert r.status_code in (400, 422)
    assert await address_count(db, c.id) == 1

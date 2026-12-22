"""
Estimates page (owner side): /estimates routes — create (both flows), money
and tax, catalog auto-add, list/get, edit rules, password-gated delete, send
(numbering, PDF, email, tax snapshot), resend email, archive, PDF download,
link-to-job, and the job-status lifecycle driven by estimates.
"""

import asyncio
import os
import secrets
from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select

from conftest import DEFAULT_PASSWORD, SAMPLE_ITEMS, auth_header, clock_at, pdf_text, reload
from models.estimate import Estimate
from models.estimate_item import EstimateItem
from models.item import Item
from models.job import Job
from models.tax_location import TaxLocation
from conftest import assert_not_found, business_year, known_bug, racy_known_bug  # noqa: F401



# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def est_payload(client, job=None, **overrides):
    data = {
        "client_id": client.id,
        "job_id": job.id if job else None,
        "client_address_id": None if job else client.addresses[0].id,
        "estimate_title": "Spring wash",
        "job_type": "Rad Power Washing",
        "disclaimer": "Valid 30 days",
        "tax_location_id": None,
        "items": SAMPLE_ITEMS,
    }
    data.update(overrides)
    return data


async def create_est(client, owner_h, c, job=None, **overrides):
    r = await client.post("/estimates/", json=est_payload(c, job, **overrides), headers=owner_h)
    assert r.status_code == 200, r.text
    return r.json()


async def send_est(client, owner_h, est_id):
    r = await client.post(f"/estimates/{est_id}/send", headers=owner_h)
    assert r.status_code == 200, r.text
    return r.json()


async def set_status(db, est_id, status):
    e = await reload(db, Estimate, est_id)
    e.status = status
    await db.commit()


async def job_status(db, job_id):
    return (await reload(db, Job, job_id)).status


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------

async def test_create_estimate_for_job(client, db, owner_h, make_client, make_job):
    c = await make_client()
    j = await make_job(client=c, address="Job Address 1", job_type="Rad Renovations")
    body = await create_est(client, owner_h, c, j, job_type="Rad Power Washing")

    assert body["status"] == "Draft"
    assert body["job_id"] == j.id
    assert body["address"] == "Job Address 1"         # taken from the job
    assert body["job_type"] == "Rad Renovations"      # job's brand wins over payload
    assert body["estimate_number"] is None
    assert body["is_archived"] is False
    assert len(body["public_token"]) >= 32
    assert body["estimate_title"] == "Spring wash"
    assert body["disclaimer"] == "Valid 30 days"
    assert [(i["name"], i["quantity"], i["line_total"]) for i in body["items"]] == \
           [("House Wash", 2, 200.0), ("Gutter Clean", 1, 50.0)]
    saved = (await client.get(f"/estimates/{body['id']}", headers=owner_h)).json()
    assert saved["disclaimer"] == "Valid 30 days"
    assert [(i["name"], i["description"]) for i in saved["items"]] == \
           [("House Wash", "Full exterior"), ("Gutter Clean", None)]


async def test_create_estimate_from_client_address(client, owner_h, make_client):
    c = await make_client(addresses=[dict(street="5 Elm", street_line2="Unit B",
                                          city="Nampa", state="ID", zip="83651")])
    body = await create_est(client, owner_h, c, job_type="Rad Renovations")
    assert body["job_id"] is None
    assert body["address"] == "5 Elm, Unit B, Nampa, ID 83651"
    assert body["job_type"] == "Rad Renovations"


async def test_create_estimate_money_without_tax(client, owner_h, make_client):
    c = await make_client()
    body = await create_est(client, owner_h, c)
    assert body["subtotal"] == pytest.approx(250.0)
    assert body["tax_amount"] == pytest.approx(0.0)
    assert body["total"] == pytest.approx(250.0)


async def test_create_estimate_money_with_tax(client, owner_h, make_client, make_tax):
    c = await make_client()
    t = await make_tax(percentage=6.0)
    body = await create_est(client, owner_h, c, tax_location_id=t.id)
    assert body["tax_location_id"] == t.id
    assert body["subtotal"] == pytest.approx(250.0)
    assert body["tax_amount"] == pytest.approx(15.0)
    assert body["total"] == pytest.approx(265.0)
    # The tax name/percentage snapshot is only taken at send time.
    assert body["tax_name"] is None and body["tax_percentage"] is None


async def test_create_estimate_with_zero_percent_tax(client, owner_h, make_client, make_tax):
    c = await make_client()
    t = await make_tax(name="Exempt", percentage=0.0)
    body = await create_est(client, owner_h, c, tax_location_id=t.id)
    assert body["tax_amount"] == 0.0
    assert body["total"] == pytest.approx(250.0)


async def test_create_estimate_with_no_items(client, owner_h, make_client):
    c = await make_client()
    body = await create_est(client, owner_h, c, items=[])
    assert body["items"] == []
    assert body["subtotal"] == 0.0 and body["total"] == 0.0


async def test_create_estimate_adds_new_line_items_to_catalog_once(client, db, owner_h,
                                                                   make_client):
    db.add(Item(name="House Wash", description="Existing description"))
    await db.commit()
    c = await make_client()
    await create_est(client, owner_h, c)
    await create_est(client, owner_h, c)

    rows = (await db.execute(select(Item).order_by(Item.name))).scalars().all()
    assert [(i.name, i.description) for i in rows] == [
        ("Gutter Clean", None),
        ("House Wash", "Existing description"),   # existing entry untouched
    ]


async def test_each_estimate_gets_a_unique_public_token(client, owner_h, make_client):
    c = await make_client()
    a = await create_est(client, owner_h, c)
    b = await create_est(client, owner_h, c)
    assert a["public_token"] != b["public_token"]


async def test_create_estimate_needs_job_or_address(client, owner_h, make_client):
    c = await make_client()
    r = await client.post("/estimates/", json=est_payload(c, client_address_id=None),
                          headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "An estimate needs a job or a client address"


async def test_create_estimate_client_not_found(client, owner_h, make_client):
    c = await make_client()
    r = await client.post("/estimates/", json=est_payload(c, client_id=9999), headers=owner_h)
    assert_not_found(r)
    assert r.json()["detail"] == "Client does not exist"


async def test_create_estimate_job_not_found(client, owner_h, make_client):
    c = await make_client()
    r = await client.post("/estimates/", json=est_payload(c, job_id=9999), headers=owner_h)
    assert_not_found(r)


async def test_create_estimate_with_another_clients_address(client, db, owner_h, make_client):
    mine = await make_client(name="Mine")
    theirs = await make_client(name="Theirs")
    r = await client.post("/estimates/",
                          json=est_payload(mine, client_address_id=theirs.addresses[0].id),
                          headers=owner_h)
    assert r.status_code == 400
    assert (await db.execute(select(func.count()).select_from(Estimate))).scalar_one() == 0


async def test_create_estimate_tax_location_not_found(client, db, owner_h, make_client):
    c = await make_client()
    r = await client.post("/estimates/", json=est_payload(c, tax_location_id=9999),
                          headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "Selected tax location does not exist"
    assert (await db.execute(select(func.count()).select_from(Estimate))).scalar_one() == 0


@pytest.mark.parametrize("bad", [
    {"job_type": "Rad Plumbing"},
    {"items": [{"name": "X", "unit_price": 10, "quantity": 1.5}]},
    {"items": [{"name": "X", "unit_price": "ten", "quantity": 1}]},
    {"items": [{"unit_price": 10, "quantity": 1}]},
])
async def test_create_estimate_validation(client, owner_h, make_client, bad):
    c = await make_client()
    r = await client.post("/estimates/", json=est_payload(c, **bad), headers=owner_h)
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# List / get
# ---------------------------------------------------------------------------

async def test_list_estimates_most_recently_modified_first(client, owner_h, make_client):
    c = await make_client()
    a = await create_est(client, owner_h, c)
    b = await create_est(client, owner_h, c)
    r = await client.get("/estimates/", headers=owner_h)
    assert [e["id"] for e in r.json()] == [b["id"], a["id"]]
    assert len(r.json()[0]["items"]) == 2

    await client.post(f"/estimates/{a['id']}/toggle-archive", headers=owner_h)
    r = await client.get("/estimates/", headers=owner_h)
    assert [e["id"] for e in r.json()] == [a["id"], b["id"]]


async def test_get_estimate(client, owner_h, make_client):
    c = await make_client()
    await create_est(client, owner_h, c, estimate_title="Other")
    e = await create_est(client, owner_h, c)
    r = await client.get(f"/estimates/{e['id']}", headers=owner_h)
    assert r.status_code == 200
    assert r.json()["id"] == e["id"]
    assert r.json()["estimate_title"] == "Spring wash"


async def test_get_estimate_not_found(client, owner_h):
    r = await client.get("/estimates/9999", headers=owner_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# Edit
# ---------------------------------------------------------------------------

async def test_update_draft_replaces_items_and_recomputes(client, db, owner_h, make_client,
                                                          make_tax):
    c = await make_client()
    c2 = await make_client(name="Bob Buyer", email="bob@x.com",
                           addresses=[dict(street="7 Elm St", city="Nampa", state="ID",
                                           zip="83651")])
    t = await make_tax(percentage=10.0)
    e = await create_est(client, owner_h, c)
    old_item_ids = [i["id"] for i in e["items"]]
    old_modified = (await reload(db, Estimate, e["id"])).last_modified

    r = await client.put(f"/estimates/{e['id']}",
                         json=est_payload(c2, estimate_title="Revised", disclaimer=None,
                                          tax_location_id=t.id,
                                          items=[{"name": "Deck Seal", "description": "x",
                                                  "unit_price": 300.0, "quantity": 1}]),
                         headers=owner_h)
    assert r.status_code == 200
    body = r.json()
    assert body["estimate_title"] == "Revised"
    assert body["disclaimer"] is None
    assert [i["name"] for i in body["items"]] == ["Deck Seal"]
    assert body["subtotal"] == pytest.approx(300.0)
    assert body["tax_amount"] == pytest.approx(30.0)
    assert body["total"] == pytest.approx(330.0)

    for item_id in old_item_ids:
        assert await reload(db, EstimateItem, item_id) is None
    row = await reload(db, Estimate, e["id"])
    assert row.last_modified > old_modified
    assert row.client_id == c2.id
    assert row.address == "7 Elm St, Nampa, ID 83651"
    assert row.tax_location_id == t.id
    assert body["items"][0]["description"] == "x"
    assert (await db.execute(select(Item).where(Item.name == "Deck Seal"))).scalar_one()


async def test_update_awaiting_changes_estimate_allowed(client, db, owner_h, make_client):
    c = await make_client()
    e = await create_est(client, owner_h, c)
    await set_status(db, e["id"], "Awaiting Changes")
    r = await client.put(f"/estimates/{e['id']}", json=est_payload(c, estimate_title="Fixed"),
                         headers=owner_h)
    assert r.status_code == 200
    assert r.json()["estimate_title"] == "Fixed"


@pytest.mark.parametrize("status", ["Awaiting Response", "Approved"])
async def test_update_locked_estimate_rejected(client, db, owner_h, make_client, status):
    c = await make_client()
    e = await create_est(client, owner_h, c)
    await set_status(db, e["id"], status)
    r = await client.put(f"/estimates/{e['id']}", json=est_payload(c, estimate_title="Nope"),
                         headers=owner_h)
    assert r.status_code == 400
    assert (await reload(db, Estimate, e["id"])).estimate_title == "Spring wash"


async def test_update_job_type_cascades_to_job_and_sibling_estimates(
        client, db, owner_h, make_client, make_job):
    c = await make_client()
    j = await make_job(client=c, job_type="Rad Power Washing", status="Scheduled")
    e1 = await create_est(client, owner_h, c, j)
    e2 = await create_est(client, owner_h, c, j)
    other = await create_est(client, owner_h, c)       # not on this job

    r = await client.put(f"/estimates/{e1['id']}",
                         json=est_payload(c, j, job_type="Rad Renovations"), headers=owner_h)
    assert r.status_code == 200
    assert r.json()["job_type"] == "Rad Renovations"
    assert (await reload(db, Job, j.id)).job_type == "Rad Renovations"
    assert (await reload(db, Estimate, e2["id"])).job_type == "Rad Renovations"
    assert (await reload(db, Estimate, other["id"])).job_type == "Rad Power Washing"


async def test_update_estimate_not_found(client, owner_h, make_client):
    c = await make_client()
    r = await client.put("/estimates/9999", json=est_payload(c), headers=owner_h)
    assert_not_found(r)


@known_bug("autoflush hits the foreign key before the tax check (500)")
async def test_update_estimate_tax_location_not_found(client, owner_h, make_client):
    """Known bug (see the known_bug mark): the bad id is put on the estimate before it is
    checked, the next query autoflushes it, and Postgres' foreign key gives a 500."""
    c = await make_client()
    e = await create_est(client, owner_h, c)
    r = await client.put(f"/estimates/{e['id']}", json=est_payload(c, tax_location_id=9999),
                         headers=owner_h)
    assert r.status_code == 400


async def test_update_estimate_to_missing_client_gives_404(client, owner_h, make_client):
    """Address flow: the address lookup already checks the client."""
    c = await make_client()
    e = await create_est(client, owner_h, c)
    r = await client.put(f"/estimates/{e['id']}",
                         json=est_payload(c, client_id=9999), headers=owner_h)
    assert_not_found(r)


@known_bug("client not checked when a job is set (500)")
async def test_update_job_estimate_to_missing_client_gives_404(client, owner_h, make_client,
                                                               make_job):
    """Known bug (see the known_bug mark): with a job, the client id is never checked and
    the foreign key error surfaces as a 500."""
    c = await make_client()
    j = await make_job(client=c)
    e = await create_est(client, owner_h, c, j)
    r = await client.put(f"/estimates/{e['id']}",
                         json=est_payload(c, j, client_id=9999), headers=owner_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------

async def test_delete_draft_needs_no_password(client, db, owner_h, make_client):
    c = await make_client()
    e = await create_est(client, owner_h, c)
    item_ids = [i["id"] for i in e["items"]]
    r = await client.post(f"/estimates/{e['id']}/delete", json={}, headers=owner_h)
    assert r.status_code == 200
    assert r.json() == {"message": "Estimate deleted"}
    assert await reload(db, Estimate, e["id"]) is None
    for i in item_ids:
        assert await reload(db, EstimateItem, i) is None


async def test_delete_sent_estimate_with_correct_password(client, db, owner_h, make_client):
    c = await make_client()
    e = await create_est(client, owner_h, c)
    await set_status(db, e["id"], "Approved")
    r = await client.post(f"/estimates/{e['id']}/delete",
                          json={"password": DEFAULT_PASSWORD}, headers=owner_h)
    assert r.status_code == 200
    assert await reload(db, Estimate, e["id"]) is None


async def test_delete_sent_estimate_wrong_password(client, db, owner_h, make_client):
    c = await make_client()
    e = await create_est(client, owner_h, c)
    await set_status(db, e["id"], "Awaiting Response")
    r = await client.post(f"/estimates/{e['id']}/delete",
                          json={"password": "wrong"}, headers=owner_h)
    assert r.status_code == 403
    assert r.json()["detail"] == "Incorrect Password"
    assert await reload(db, Estimate, e["id"]) is not None


@known_bug("a missing password is passed to bcrypt (500)")
async def test_delete_sent_estimate_without_password_gives_403(client, db, owner_h, make_client):
    """Known bug (see the known_bug mark): currently bcrypt gets None and crashes (500)."""
    c = await make_client()
    e = await create_est(client, owner_h, c)
    await set_status(db, e["id"], "Awaiting Response")
    r = await client.post(f"/estimates/{e['id']}/delete", json={}, headers=owner_h)
    assert r.status_code == 403
    assert await reload(db, Estimate, e["id"]) is not None


async def test_delete_estimate_not_found(client, owner_h):
    r = await client.post("/estimates/9999/delete", json={}, headers=owner_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# Send
# ---------------------------------------------------------------------------

async def _sent_estimate(client, owner_h, make_client, make_tax):
    c = await make_client(name="Jane Doe", email="jane@x.com")
    t = await make_tax(name="Boise City", percentage=6.0)
    e = await create_est(client, owner_h, c, tax_location_id=t.id)
    return e, await send_est(client, owner_h, e["id"])


async def test_send_estimate_status_number_and_date(client, db, owner_h, make_client, make_tax):
    before = datetime.now(timezone.utc)
    e, body = await _sent_estimate(client, owner_h, make_client, make_tax)
    assert body["status"] == "Awaiting Response"
    assert body["estimate_number"] == f"{business_year()}001"
    assert datetime.fromisoformat(body["date_sent"]) >= before.replace(microsecond=0)
    row = await reload(db, Estimate, e["id"])
    assert (row.status, row.estimate_number) == ("Awaiting Response", f"{business_year()}001")
    assert row.first_viewed_at is None


async def test_send_estimate_freezes_tax(client, db, owner_h, make_client, make_tax):
    e, body = await _sent_estimate(client, owner_h, make_client, make_tax)
    assert body["tax_name"] == "Boise City"
    assert body["tax_percentage"] == 6.0
    assert body["tax_amount"] == pytest.approx(15.0)
    assert body["total"] == pytest.approx(265.0)
    row = await reload(db, Estimate, e["id"])
    assert (row.tax_name, row.tax_percentage) == ("Boise City", 6.0)


async def test_send_estimate_writes_pdf(client, db, owner_h, make_client, make_tax):
    e, _ = await _sent_estimate(client, owner_h, make_client, make_tax)
    row = await reload(db, Estimate, e["id"])
    assert row.pdf_path and os.path.exists(row.pdf_path)
    with open(row.pdf_path, "rb") as f:
        assert f.read(4) == b"%PDF"


async def test_send_estimate_emails_customer(client, owner_h, make_client, make_tax, fake_email):
    e, _ = await _sent_estimate(client, owner_h, make_client, make_tax)
    assert len(fake_email.sent) == 1
    mail = fake_email.sent[0]
    assert mail["to"] == "jane@x.com"
    assert mail["subject"] == "Your estimate from Rad Power Washing (Est #001)"
    assert f'href="http://frontend.test/estimate/{e["public_token"]}"' in mail["html"]


async def test_send_numbers_estimates_in_sequence(client, owner_h, make_client):
    c = await make_client()
    a = await create_est(client, owner_h, c)
    b = await create_est(client, owner_h, c)
    d = await create_est(client, owner_h, c)
    y = business_year()
    assert (await send_est(client, owner_h, a["id"]))["estimate_number"] == f"{y}001"
    assert (await send_est(client, owner_h, b["id"]))["estimate_number"] == f"{y}002"
    assert (await send_est(client, owner_h, d["id"]))["estimate_number"] == f"{y}003"


@known_bug("the next number is max+1 of the remaining rows, so a deleted number is reused")
async def test_deleted_estimate_number_is_never_reused(client, owner_h, make_client):
    c = await make_client()
    a = await create_est(client, owner_h, c)
    b = await create_est(client, owner_h, c)
    y = business_year()
    await send_est(client, owner_h, a["id"])
    second = await send_est(client, owner_h, b["id"])
    assert second["estimate_number"] == f"{y}002"
    r = await client.post(f"/estimates/{b['id']}/delete", json={"password": DEFAULT_PASSWORD},
                          headers=owner_h)
    assert r.status_code == 200
    d = await create_est(client, owner_h, c)
    assert (await send_est(client, owner_h, d["id"]))["estimate_number"] == f"{y}003"


@known_bug("the number's year is taken in UTC, not business local time")
async def test_number_year_uses_business_local_time(client, owner, make_client):
    """9 p.m. on Dec 31 in Akron (Eastern) is already Jan 1 in UTC. The
    estimate still belongs to the old year."""
    c = await make_client()
    with clock_at(datetime(2027, 1, 1, 2, 0, tzinfo=timezone.utc)):
        h = auth_header(owner)
        e = await create_est(client, h, c)
        assert (await send_est(client, h, e["id"]))["estimate_number"] == "2026001"


async def test_send_numbering_ignores_previous_years(client, db, owner_h, make_client):
    c = await make_client()
    old = Estimate(client_id=c.id, address="x", job_type="Rad Power Washing",
                   public_token=secrets.token_urlsafe(16),
                   estimate_number=f"{int(business_year()) - 1}057", status="Approved")
    db.add(old)
    await db.commit()
    e = await create_est(client, owner_h, c)
    assert (await send_est(client, owner_h, e["id"]))["estimate_number"] == f"{business_year()}001"


async def test_send_uses_live_tax_rate_at_send_time(client, db, owner_h, make_client, make_tax):
    c = await make_client()
    t = await make_tax(percentage=6.0)
    e = await create_est(client, owner_h, c, tax_location_id=t.id)
    row = await reload(db, TaxLocation, t.id)
    row.percentage = 8.0
    await db.commit()
    body = await send_est(client, owner_h, e["id"])
    assert body["tax_percentage"] == 8.0
    assert body["tax_amount"] == pytest.approx(20.0)
    assert body["total"] == pytest.approx(270.0)


async def test_send_after_tax_location_deleted_drops_tax(client, db, owner_h, make_client,
                                                         make_tax):
    c = await make_client()
    t = await make_tax(percentage=6.0)
    e = await create_est(client, owner_h, c, tax_location_id=t.id)
    await db.delete(await reload(db, TaxLocation, t.id))
    await db.commit()
    body = await send_est(client, owner_h, e["id"])
    assert body["tax_location_id"] is None
    assert body["tax_name"] is None
    assert body["tax_amount"] == 0.0
    assert body["total"] == pytest.approx(250.0)


async def test_resend_after_changes_keeps_number(client, db, owner_h, make_client, fake_email):
    c = await make_client()
    e = await create_est(client, owner_h, c)
    first = await send_est(client, owner_h, e["id"])
    await set_status(db, e["id"], "Awaiting Changes")
    row = await reload(db, Estimate, e["id"])
    row.first_viewed_at = datetime.now(timezone.utc)
    await db.commit()

    second = await send_est(client, owner_h, e["id"])
    assert second["estimate_number"] == first["estimate_number"]
    assert second["status"] == "Awaiting Response"
    assert (await reload(db, Estimate, e["id"])).first_viewed_at is None
    assert len(fake_email.sent) == 2


async def test_send_with_email_failure_still_sends(client, db, owner_h, make_client, fake_email):
    fake_email.succeed = False
    c = await make_client()
    e = await create_est(client, owner_h, c)
    body = await send_est(client, owner_h, e["id"])
    assert body["status"] == "Awaiting Response"
    assert len(fake_email.sent) == 1


@known_bug("EstimateRead drops email_status")
@pytest.mark.parametrize("succeed, expected", [(True, "sent"), (False, "failed")])
async def test_send_reports_email_status(client, owner_h, make_client, fake_email,
                                         succeed, expected):
    """Known bug (see the known_bug mark): email_status is computed but missing from
    the owner's EstimateRead response (it's only on the public schema)."""
    fake_email.succeed = succeed
    c = await make_client()
    e = await create_est(client, owner_h, c)
    body = await send_est(client, owner_h, e["id"])
    assert body.get("email_status") == expected


@known_bug("EstimateRead drops email_status")
@pytest.mark.parametrize("succeed, expected", [(True, "sent"), (False, "failed")])
async def test_resend_reports_email_status(client, owner_h, make_client, fake_email,
                                           succeed, expected):
    """Known bug (see the known_bug mark): same as above, for resend."""
    c = await make_client()
    e = await create_est(client, owner_h, c)
    await send_est(client, owner_h, e["id"])
    fake_email.succeed = succeed
    r = await client.post(f"/estimates/{e['id']}/resend-email", headers=owner_h)
    assert r.json().get("email_status") == expected


async def test_send_without_items_rejected(client, db, owner_h, make_client, fake_email):
    c = await make_client()
    e = await create_est(client, owner_h, c, items=[])
    r = await client.post(f"/estimates/{e['id']}/send", headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "Cannot send an estimate with no line items"
    assert (await reload(db, Estimate, e["id"])).status == "Draft"
    assert fake_email.sent == []


async def test_send_to_client_without_email_rejected(client, db, owner_h, make_client,
                                                     fake_email):
    c = await make_client(email=None)
    e = await create_est(client, owner_h, c)
    r = await client.post(f"/estimates/{e['id']}/send", headers=owner_h)
    assert r.status_code == 400
    assert "no email address" in r.json()["detail"]
    row = await reload(db, Estimate, e["id"])
    assert row.status == "Draft"
    assert row.estimate_number is None
    assert fake_email.sent == []


@pytest.mark.parametrize("status", ["Awaiting Response", "Approved"])
async def test_send_wrong_status_rejected(client, db, owner_h, make_client, status):
    c = await make_client()
    e = await create_est(client, owner_h, c)
    await set_status(db, e["id"], status)
    r = await client.post(f"/estimates/{e['id']}/send", headers=owner_h)
    assert r.status_code == 400


async def test_send_estimate_not_found(client, owner_h):
    r = await client.post("/estimates/9999/send", headers=owner_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# Resend email
# ---------------------------------------------------------------------------

async def test_resend_email(client, owner_h, make_client, fake_email):
    c = await make_client(email="jane@x.com")
    e = await create_est(client, owner_h, c)
    sent = await send_est(client, owner_h, e["id"])
    r = await client.post(f"/estimates/{e['id']}/resend-email", headers=owner_h)
    assert r.status_code == 200
    assert r.json()["estimate_number"] == sent["estimate_number"]
    assert r.json()["status"] == sent["status"] == "Awaiting Response"
    assert r.json()["date_sent"] == sent["date_sent"]
    assert r.json()["total"] == sent["total"]
    assert len(fake_email.sent) == 2
    assert fake_email.sent[1]["to"] == "jane@x.com"
    assert fake_email.sent[1]["subject"] == fake_email.sent[0]["subject"]
    assert f'href="http://frontend.test/estimate/{e["public_token"]}"' in fake_email.sent[1]["html"]


async def test_resend_email_goes_to_updated_client_address(client, db, owner_h, make_client,
                                                           fake_email):
    c = await make_client(email="typo@x.con")
    e = await create_est(client, owner_h, c)
    await send_est(client, owner_h, e["id"])
    c.email = "fixed@x.com"
    await db.commit()
    await client.post(f"/estimates/{e['id']}/resend-email", headers=owner_h)
    assert fake_email.sent[-1]["to"] == "fixed@x.com"


async def test_resend_draft_rejected(client, owner_h, make_client, fake_email):
    c = await make_client()
    e = await create_est(client, owner_h, c)
    r = await client.post(f"/estimates/{e['id']}/resend-email", headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "This estimate hasn't been sent yet"
    assert fake_email.sent == []


async def test_resend_client_without_email_rejected(client, db, owner_h, make_client):
    c = await make_client()
    e = await create_est(client, owner_h, c)
    await send_est(client, owner_h, e["id"])
    c.email = None
    await db.commit()
    r = await client.post(f"/estimates/{e['id']}/resend-email", headers=owner_h)
    assert r.status_code == 400


async def test_resend_estimate_not_found(client, owner_h):
    r = await client.post("/estimates/9999/resend-email", headers=owner_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# Archive
# ---------------------------------------------------------------------------

async def test_toggle_archive_both_ways(client, db, owner_h, make_client):
    c = await make_client()
    e = await create_est(client, owner_h, c)
    r1 = await client.post(f"/estimates/{e['id']}/toggle-archive", headers=owner_h)
    assert r1.json()["is_archived"] is True
    assert (await reload(db, Estimate, e["id"])).is_archived is True
    r2 = await client.post(f"/estimates/{e['id']}/toggle-archive", headers=owner_h)
    assert r2.json()["is_archived"] is False


async def test_toggle_archive_not_found(client, owner_h):
    r = await client.post("/estimates/9999/toggle-archive", headers=owner_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# PDF download (owner)
# ---------------------------------------------------------------------------

async def test_pdf_download_after_send(client, owner_h, make_client):
    c = await make_client(name="Jane Doe")
    e = await create_est(client, owner_h, c)
    await send_est(client, owner_h, e["id"])
    r = await client.get(f"/estimates/{e['id']}/pdf", headers=owner_h)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.content[:4] == b"%PDF"
    assert "jane_doe" in r.headers["content-disposition"]


async def test_pdf_for_draft_is_404(client, owner_h, make_client):
    c = await make_client()
    e = await create_est(client, owner_h, c)
    r = await client.get(f"/estimates/{e['id']}/pdf", headers=owner_h)
    assert_not_found(r)


async def test_pdf_missing_on_disk_is_404(client, db, owner_h, make_client):
    c = await make_client()
    e = await create_est(client, owner_h, c)
    await send_est(client, owner_h, e["id"])
    os.remove((await reload(db, Estimate, e["id"])).pdf_path)
    r = await client.get(f"/estimates/{e['id']}/pdf", headers=owner_h)
    assert_not_found(r)


async def test_pdf_estimate_not_found(client, owner_h):
    r = await client.get("/estimates/9999/pdf", headers=owner_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# Link to job
# ---------------------------------------------------------------------------

async def test_link_estimate_to_job(client, db, owner_h, make_client, make_job):
    c = await make_client()
    e = await create_est(client, owner_h, c)
    j = await make_job(client=c, status="Scheduled")
    r = await client.post(f"/estimates/{e['id']}/link-job",
                          json={"job_id": j.id, "address": "Corrected Address"},
                          headers=owner_h)
    assert r.status_code == 200
    assert r.json()["job_id"] == j.id
    assert r.json()["address"] == "Corrected Address"


async def test_link_already_linked_estimate_rejected(client, owner_h, make_client, make_job):
    c = await make_client()
    j1 = await make_job(client=c)
    j2 = await make_job(client=c)
    e = await create_est(client, owner_h, c, j1)
    r = await client.post(f"/estimates/{e['id']}/link-job",
                          json={"job_id": j2.id, "address": "x"}, headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "Estimate is already linked to a job"


async def test_link_estimate_not_found(client, owner_h, make_job):
    j = await make_job()
    r = await client.post("/estimates/9999/link-job",
                          json={"job_id": j.id, "address": "x"}, headers=owner_h)
    assert_not_found(r)


@known_bug("link-job never checks the job exists (500)")
async def test_link_to_missing_job_gives_404(client, db, owner_h, make_client):
    """Known bug (see the known_bug mark): currently a database error (500)."""
    c = await make_client()
    e = await create_est(client, owner_h, c)
    r = await client.post(f"/estimates/{e['id']}/link-job",
                          json={"job_id": 9999, "address": "x"}, headers=owner_h)
    assert_not_found(r)


@known_bug("link-job never checks the job's client")
async def test_link_to_other_clients_job_gives_400(client, db, owner_h, make_client, make_job):
    """Known bug (see the known_bug mark): linking across clients is currently allowed."""
    mine = await make_client(name="Mine")
    theirs = await make_client(name="Theirs")
    e = await create_est(client, owner_h, mine)
    j = await make_job(client=theirs)
    r = await client.post(f"/estimates/{e['id']}/link-job",
                          json={"job_id": j.id, "address": "x"}, headers=owner_h)
    assert r.status_code == 400
    assert (await reload(db, Estimate, e["id"])).job_id is None


# ---------------------------------------------------------------------------
# Job status lifecycle driven by estimates (agreed rules)
# ---------------------------------------------------------------------------

@known_bug("job status lifecycle not implemented")
async def test_drafting_estimate_moves_new_job_to_estimate_drafted(client, db, owner_h,
                                                                   make_client, make_job):
    """Known bug (see the known_bug mark)."""
    c = await make_client()
    j = await make_job(client=c, status="New (No Estimates)")
    await create_est(client, owner_h, c, j)
    assert await job_status(db, j.id) == "Estimate Drafted"


@known_bug("job status lifecycle not implemented")
async def test_sending_estimate_moves_job_to_estimate_sent(client, db, owner_h,
                                                           make_client, make_job):
    """Known bug (see the known_bug mark)."""
    c = await make_client()
    j = await make_job(client=c, status="New (No Estimates)")
    e = await create_est(client, owner_h, c, j)
    await send_est(client, owner_h, e["id"])
    assert await job_status(db, j.id) == "Estimate Sent"


@pytest.mark.parametrize("status", ["Scheduled", "In Progress", "Completed", "Paid", "Canceled"])
async def test_estimates_never_move_a_later_job_backwards(client, db, owner_h, make_client,
                                                          make_job, status):
    c = await make_client()
    j = await make_job(client=c, status=status)
    e = await create_est(client, owner_h, c, j)
    assert await job_status(db, j.id) == status
    await send_est(client, owner_h, e["id"])
    assert await job_status(db, j.id) == status


async def test_drafting_another_estimate_does_not_undo_estimate_sent(
        client, db, owner_h, make_client, make_job):
    c = await make_client()
    j = await make_job(client=c, status="Estimate Sent")
    await create_est(client, owner_h, c, j)
    assert await job_status(db, j.id) == "Estimate Sent"


@known_bug("job status lifecycle not implemented")
async def test_editing_estimate_onto_a_job_moves_it_to_estimate_drafted(
        client, db, owner_h, make_client, make_job):
    """Known bug (see the known_bug mark)."""
    c = await make_client()
    j = await make_job(client=c, status="New (No Estimates)")
    e = await create_est(client, owner_h, c)
    r = await client.put(f"/estimates/{e['id']}", json=est_payload(c, j), headers=owner_h)
    assert r.status_code == 200
    assert await job_status(db, j.id) == "Estimate Drafted"


@known_bug("job status lifecycle not implemented")
async def test_linking_draft_estimate_moves_job_to_estimate_drafted(
        client, db, owner_h, make_client, make_job):
    """Known bug (see the known_bug mark)."""
    c = await make_client()
    j = await make_job(client=c, status="New (No Estimates)")
    e = await create_est(client, owner_h, c)
    await client.post(f"/estimates/{e['id']}/link-job",
                      json={"job_id": j.id, "address": "x"}, headers=owner_h)
    assert await job_status(db, j.id) == "Estimate Drafted"


@known_bug("job status lifecycle not implemented")
@pytest.mark.parametrize("est_status", ["Awaiting Response", "Awaiting Changes", "Approved"])
async def test_linking_sent_estimate_moves_job_to_estimate_sent(
        client, db, owner_h, make_client, make_job, est_status):
    """Known bug (see the known_bug mark)."""
    c = await make_client()
    j = await make_job(client=c, status="New (No Estimates)")
    e = await create_est(client, owner_h, c)
    await set_status(db, e["id"], est_status)
    await client.post(f"/estimates/{e['id']}/link-job",
                      json={"job_id": j.id, "address": "x"}, headers=owner_h)
    assert await job_status(db, j.id) == "Estimate Sent"


async def test_linking_never_moves_a_later_job_backwards(client, db, owner_h, make_client,
                                                         make_job):
    c = await make_client()
    j = await make_job(client=c, status="In Progress")
    e = await create_est(client, owner_h, c)
    await client.post(f"/estimates/{e['id']}/link-job",
                      json={"job_id": j.id, "address": "x"}, headers=owner_h)
    assert await job_status(db, j.id) == "In Progress"


@known_bug("job status lifecycle not implemented")
@pytest.mark.parametrize("job_status_before", ["Estimate Drafted", "Estimate Sent"])
async def test_deleting_last_estimate_reverts_job_to_new(client, db, owner_h, make_client,
                                                         make_job, job_status_before):
    """Known bug (see the known_bug mark)."""
    c = await make_client()
    j = await make_job(client=c, status=job_status_before)
    e = await create_est(client, owner_h, c, j)
    r = await client.post(f"/estimates/{e['id']}/delete", json={}, headers=owner_h)
    assert r.status_code == 200
    assert await job_status(db, j.id) == "New (No Estimates)"


async def test_deleting_one_of_two_estimates_keeps_job_status(client, db, owner_h, make_client,
                                                              make_job):
    c = await make_client()
    j = await make_job(client=c, status="Estimate Drafted")
    e1 = await create_est(client, owner_h, c, j)
    await create_est(client, owner_h, c, j)
    await client.post(f"/estimates/{e1['id']}/delete", json={}, headers=owner_h)
    assert await job_status(db, j.id) == "Estimate Drafted"


async def test_deleting_last_estimate_of_scheduled_job_keeps_status(
        client, db, owner_h, make_client, make_job):
    c = await make_client()
    j = await make_job(client=c, status="Scheduled")
    e = await create_est(client, owner_h, c, j)
    await client.post(f"/estimates/{e['id']}/delete", json={}, headers=owner_h)
    assert await job_status(db, j.id) == "Scheduled"


@known_bug("job status lifecycle not implemented")
async def test_moving_last_estimate_off_job_reverts_job_to_new(client, db, owner_h,
                                                               make_client, make_job):
    """Known bug (see the known_bug mark)."""
    c = await make_client()
    j = await make_job(client=c, status="Estimate Drafted")
    e = await create_est(client, owner_h, c, j)
    r = await client.put(f"/estimates/{e['id']}", json=est_payload(c, None), headers=owner_h)
    assert r.status_code == 200
    assert r.json()["job_id"] is None
    assert await job_status(db, j.id) == "New (No Estimates)"


# ---------------------------------------------------------------------------
# Rules added after review
# ---------------------------------------------------------------------------

@known_bug("create skips the same-client check that link-job is meant to have")
async def test_create_estimate_on_another_clients_job_rejected(client, db, owner_h, make_client,
                                                               make_job):
    mine = await make_client(name="Mine", email="mine@x.com")
    theirs = await make_client(name="Theirs", email="theirs@x.com")
    their_job = await make_job(client=theirs)
    r = await client.post("/estimates/", json=est_payload(mine, their_job), headers=owner_h)
    assert r.status_code == 400
    assert (await db.execute(select(func.count()).select_from(Estimate))).scalar_one() == 0


@known_bug("line items accept blank names, zero/negative quantities and negative prices")
@pytest.mark.parametrize("bad_item", [
    {"name": "", "unit_price": 10.0, "quantity": 1},
    {"name": "   ", "unit_price": 10.0, "quantity": 1},
    {"name": "Wash", "unit_price": 10.0, "quantity": 0},
    {"name": "Wash", "unit_price": 10.0, "quantity": -1},
    {"name": "Wash", "unit_price": -10.0, "quantity": 1},
], ids=["blank-name", "spaces-name", "zero-qty", "negative-qty", "negative-price"])
async def test_estimate_rejects_bad_line_items(client, db, owner_h, make_client, bad_item):
    c = await make_client()
    r = await client.post("/estimates/", json=est_payload(c, items=[bad_item]), headers=owner_h)
    assert r.status_code in (400, 422)
    assert (await db.execute(select(func.count()).select_from(Estimate))).scalar_one() == 0


async def test_free_line_item_is_allowed(client, owner_h, make_client):
    """A $0 line (for example a free add-on) is fine; only negatives are rejected."""
    c = await make_client()
    body = await create_est(client, owner_h, c,
                            items=[{"name": "Free touch-up", "unit_price": 0.0, "quantity": 1}])
    assert body["total"] == 0


async def test_linking_moves_estimate_to_top_of_list(client, owner_h, make_client, make_job):
    c = await make_client()
    j = await make_job(client=c)
    a = await create_est(client, owner_h, c)
    b = await create_est(client, owner_h, c)
    r = await client.post(f"/estimates/{a['id']}/link-job",
                          json={"job_id": j.id, "address": j.address}, headers=owner_h)
    assert r.status_code == 200, r.text
    ids = [e["id"] for e in (await client.get("/estimates/", headers=owner_h)).json()]
    assert ids == [a["id"], b["id"]]


async def test_customer_approval_moves_estimate_to_top_of_list(client, owner_h, make_client):
    c = await make_client()
    a = await create_est(client, owner_h, c)
    b = await create_est(client, owner_h, c)
    await send_est(client, owner_h, a["id"])
    await send_est(client, owner_h, b["id"])
    r = await client.post(f"/public/estimates/{a['public_token']}/approve",
                          json={"signature": "Jane Doe"})
    assert r.status_code == 200, r.text
    ids = [e["id"] for e in (await client.get("/estimates/", headers=owner_h)).json()]
    assert ids == [a["id"], b["id"]]


async def test_sending_estimate_moves_it_to_top_of_list(client, owner_h, make_client):
    c = await make_client()
    a = await create_est(client, owner_h, c)
    b = await create_est(client, owner_h, c)
    await send_est(client, owner_h, a["id"])
    ids = [e["id"] for e in (await client.get("/estimates/", headers=owner_h)).json()]
    assert ids == [a["id"], b["id"]]


async def test_change_request_moves_estimate_to_top_of_list(client, owner_h, make_client):
    c = await make_client()
    a = await create_est(client, owner_h, c)
    b = await create_est(client, owner_h, c)
    await send_est(client, owner_h, a["id"])
    await send_est(client, owner_h, b["id"])
    r = await client.post(f"/public/estimates/{a['public_token']}/request-changes",
                          json={"change_request": "Add the deck"})
    assert r.status_code == 200, r.text
    ids = [e["id"] for e in (await client.get("/estimates/", headers=owner_h)).json()]
    assert ids == [a["id"], b["id"]]


@known_bug("totals aren't rounded to cents")
@pytest.mark.real_pdf
async def test_estimate_money_is_rounded_to_cents(client, db, owner_h, make_client, make_tax):
    """$54.00 at 6.75% = $3.645 tax: stored and printed as $3.65 / $57.65, like
    invoices. Fixing only invoices must not pass."""
    c = await make_client()
    t = await make_tax(name="Akron", percentage=6.75)
    e = await create_est(client, owner_h, c, tax_location_id=t.id,
                         items=[{"name": "Driveway", "unit_price": 54.0, "quantity": 1}])
    await send_est(client, owner_h, e["id"])
    row = await reload(db, Estimate, e["id"])
    assert row.tax_amount == 3.65
    assert row.total == 57.65
    assert "Total $57.65" in pdf_text(row.pdf_path)


@racy_known_bug("concurrent sends race on the next number (unique violation -> 500)")
async def test_three_estimates_sent_at_once_all_get_numbers(client, owner_h, make_client):
    c = await make_client()
    ests = [await create_est(client, owner_h, c) for _ in range(3)]
    results = await asyncio.gather(*[client.post(f"/estimates/{e['id']}/send", headers=owner_h)
                                     for e in ests])
    assert [r.status_code for r in results] == [200, 200, 200]
    y = business_year()
    assert sorted(r.json()["estimate_number"] for r in results) == \
        [f"{y}001", f"{y}002", f"{y}003"]


@racy_known_bug("sending the same estimate twice at once emails the customer twice")
async def test_same_estimate_sent_twice_at_once_emails_once(client, owner_h, make_client,
                                                            fake_email):
    c = await make_client()
    e = await create_est(client, owner_h, c)
    results = await asyncio.gather(*[client.post(f"/estimates/{e['id']}/send", headers=owner_h)
                                     for _ in range(2)])
    assert sorted(r.status_code for r in results) == [200, 400]
    assert len(fake_email.sent) == 1

"""
Customer estimate page (public, no login): /public/estimates/{token} — view
(first-view stamp + notification), approve (signature), request changes, PDF.
The token in the URL is the only credential.
"""

import asyncio
from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select

from conftest import SAMPLE_ITEMS, pdf_text, reload
from models.estimate import Estimate
from models.notification import Notification
from conftest import assert_not_found, business_year, known_bug, racy_known_bug  # noqa: F401



# Exactly what the customer page may receive (EstimatePublicRead today).
PUBLIC_ESTIMATE_FIELDS = {
    "estimate_number", "status", "client_name", "address", "estimate_title", "disclaimer",
    "date_sent", "signature", "signed_date", "tax_name", "tax_percentage",
    "subtotal", "tax_amount", "total", "items",
}
# If the customer page gets a change_request field (it is mentioned in a code
# comment but doesn't exist yet), add it to the set above.
PUBLIC_ITEM_FIELDS = {"id", "name", "description", "unit_price", "quantity", "line_total"}


async def sent_estimate(client, owner_h, make_client, name="Jane Doe", **overrides):
    """Create + send an estimate through the owner API; returns its JSON."""
    c = await make_client(name=name, email="jane@x.com")
    payload = {
        "client_id": c.id,
        "client_address_id": c.addresses[0].id,
        "estimate_title": "Spring wash",
        "disclaimer": "Valid 30 days",
        "items": SAMPLE_ITEMS,
    }
    payload.update(overrides)
    e = (await client.post("/estimates/", json=payload, headers=owner_h)).json()
    r = await client.post(f"/estimates/{e['id']}/send", headers=owner_h)
    assert r.status_code == 200, r.text
    return r.json()


async def draft_estimate(client, owner_h, make_client):
    c = await make_client()
    return (await client.post("/estimates/", json={
        "client_id": c.id, "client_address_id": c.addresses[0].id, "items": SAMPLE_ITEMS,
    }, headers=owner_h)).json()


async def notifications(db):
    return (await db.execute(select(Notification).order_by(Notification.id))).scalars().all()


async def set_status(db, est_id, status):
    e = await reload(db, Estimate, est_id)
    e.status = status
    await db.commit()


# ---------------------------------------------------------------------------
# View
# ---------------------------------------------------------------------------

async def test_public_view_shows_customer_fields_only(client, owner_h, make_client):
    e = await sent_estimate(client, owner_h, make_client)
    r = await client.get(f"/public/estimates/{e['public_token']}")
    assert r.status_code == 200
    body = r.json()
    assert body["client_name"] == "Jane Doe"
    assert body["estimate_number"] == f"{business_year()}001"
    assert body["status"] == "Awaiting Response"
    assert body["address"] == e["address"]
    assert body["estimate_title"] == "Spring wash"
    assert body["disclaimer"] == "Valid 30 days"
    assert body["total"] == pytest.approx(250.0)
    assert len(body["items"]) == 2
    # Allow-list, not a block-list: ANY field not listed here reaching the public
    # page (client email, internal IDs, pdf path, archive flag...) fails the test.
    # email_status is tolerated here only until it moves to the Owner's schema;
    # the known-bug test below covers it.
    assert set(body) - {"email_status"} == PUBLIC_ESTIMATE_FIELDS
    for item in body["items"]:
        assert set(item) == PUBLIC_ITEM_FIELDS


@known_bug("the public estimate schema includes the Owner-only email_status field")
async def test_public_view_hides_owner_email_status(client, owner_h, make_client):
    """email_status (did the Owner's email send?) is for the Owner and is always
    empty on the customer page, so the customer page shouldn't have it."""
    e = await sent_estimate(client, owner_h, make_client)
    body = (await client.get(f"/public/estimates/{e['public_token']}")).json()
    assert "email_status" not in body


async def test_first_view_stamps_and_notifies_once(client, db, owner_h, make_client):
    e = await sent_estimate(client, owner_h, make_client, name="Jane Doe")
    await client.get(f"/public/estimates/{e['public_token']}")
    row = await reload(db, Estimate, e["id"])
    first = row.first_viewed_at
    assert first is not None

    await client.get(f"/public/estimates/{e['public_token']}")
    assert (await reload(db, Estimate, e["id"])).first_viewed_at == first

    notes = await notifications(db)
    assert len(notes) == 1
    assert notes[0].type == "Estimates"
    assert notes[0].audience == "owner"
    assert notes[0].notification_message == "Est #001: Jane Doe opened the estimate."


async def test_public_view_unknown_token(client):
    r = await client.get("/public/estimates/does-not-exist")
    assert_not_found(r)
    assert r.json()["detail"] == "Estimate not found"


async def test_public_view_archived_estimate_is_hidden(client, db, owner_h, make_client):
    e = await sent_estimate(client, owner_h, make_client)
    await client.post(f"/estimates/{e['id']}/toggle-archive", headers=owner_h)
    r = await client.get(f"/public/estimates/{e['public_token']}")
    assert_not_found(r)
    assert await notifications(db) == []


@known_bug("drafts are viewable through their public link")
async def test_public_view_of_draft_is_404(client, db, owner_h, make_client):
    """Known bug (see the known_bug mark): drafts must not be reachable by link."""
    e = await draft_estimate(client, owner_h, make_client)
    r = await client.get(f"/public/estimates/{e['public_token']}")
    assert_not_found(r)
    assert (await reload(db, Estimate, e["id"])).first_viewed_at is None


# ---------------------------------------------------------------------------
# Approve
# ---------------------------------------------------------------------------

async def test_approve_estimate(client, db, owner_h, make_client):
    e = await sent_estimate(client, owner_h, make_client, name="Jane Doe")
    before = datetime.now(timezone.utc)
    r = await client.post(f"/public/estimates/{e['public_token']}/approve",
                          json={"signature": "  Jane Doe  "})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "Approved"
    assert body["signature"] == "Jane Doe"          # trimmed

    row = await reload(db, Estimate, e["id"])
    assert row.status == "Approved"
    assert row.signature == "Jane Doe"
    assert row.signed_date >= before.replace(microsecond=0)

    notes = await notifications(db)
    assert [n.notification_message for n in notes] == ["Est #001: Jane Doe approved the estimate."]


@known_bug("approving does not rebuild the PDF")
@pytest.mark.real_pdf
async def test_approve_regenerates_pdf_with_approval(client, db, owner_h, make_client):
    """The customer's PDF must show the APPROVED stamp and the signer's name once
    they approve. The signer is deliberately NOT the client's name, so a PDF
    missing the signature can't pass by matching the recipient line."""
    e = await sent_estimate(client, owner_h, make_client, name="Jane Doe")
    before = pdf_text((await reload(db, Estimate, e["id"])).pdf_path)
    assert "Pat Signer" not in before
    assert "APPROVED" not in before

    r = await client.post(f"/public/estimates/{e['public_token']}/approve",
                          json={"signature": "Pat Signer"})
    assert r.status_code == 200
    after = pdf_text((await reload(db, Estimate, e["id"])).pdf_path)
    assert "Pat Signer" in after
    # The stamp itself, not just the "APPROVED & SIGNED" label of the signature block.
    assert "APPROVED" in after.replace("APPROVED & SIGNED", "")
    assert "Total $250.00" in after


@pytest.mark.parametrize("signature", ["", "   "])
async def test_approve_requires_signature(client, db, owner_h, make_client, signature):
    e = await sent_estimate(client, owner_h, make_client)
    r = await client.post(f"/public/estimates/{e['public_token']}/approve",
                          json={"signature": signature})
    assert r.status_code == 400
    assert r.json()["detail"] == "A signature is required to approve"
    assert (await reload(db, Estimate, e["id"])).status == "Awaiting Response"


@pytest.mark.parametrize("status", ["Approved", "Awaiting Changes"])
async def test_approve_only_when_awaiting_response(client, db, owner_h, make_client, status):
    e = await sent_estimate(client, owner_h, make_client)
    await set_status(db, e["id"], status)
    r = await client.post(f"/public/estimates/{e['public_token']}/approve",
                          json={"signature": "Jane"})
    assert r.status_code == 400
    assert r.json()["detail"] == "This estimate is not awaiting a response"


async def test_approve_draft_rejected(client, db, owner_h, make_client):
    e = await draft_estimate(client, owner_h, make_client)
    r = await client.post(f"/public/estimates/{e['public_token']}/approve",
                          json={"signature": "Jane"})
    assert r.status_code in (400, 404)
    assert (await reload(db, Estimate, e["id"])).status == "Draft"


async def test_approve_archived_is_404(client, owner_h, make_client):
    e = await sent_estimate(client, owner_h, make_client)
    await client.post(f"/estimates/{e['id']}/toggle-archive", headers=owner_h)
    r = await client.post(f"/public/estimates/{e['public_token']}/approve",
                          json={"signature": "Jane"})
    assert_not_found(r)


async def test_approve_unknown_token(client):
    r = await client.post("/public/estimates/nope/approve", json={"signature": "Jane"})
    assert_not_found(r)


async def test_approve_missing_body(client, owner_h, make_client):
    e = await sent_estimate(client, owner_h, make_client)
    r = await client.post(f"/public/estimates/{e['public_token']}/approve", json={})
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# Request changes
# ---------------------------------------------------------------------------

async def test_request_changes(client, db, owner_h, make_client):
    e = await sent_estimate(client, owner_h, make_client, name="Jane Doe")
    r = await client.post(f"/public/estimates/{e['public_token']}/request-changes",
                          json={"change_request": "  Please add the deck.  "})
    assert r.status_code == 200
    assert r.json()["status"] == "Awaiting Changes"
    row = await reload(db, Estimate, e["id"])
    assert row.status == "Awaiting Changes"
    assert row.change_request == "Please add the deck."
    notes = await notifications(db)
    assert [n.notification_message for n in notes] == ["Est #001: Jane Doe requested changes."]


async def test_request_changes_then_owner_edits_and_resends(client, db, owner_h, make_client,
                                                            fake_email):
    e = await sent_estimate(client, owner_h, make_client)
    await client.post(f"/public/estimates/{e['public_token']}/request-changes",
                      json={"change_request": "cheaper please"})
    row = await reload(db, Estimate, e["id"])
    address_id = await row_address_id(db, row)
    edit = await client.put(f"/estimates/{e['id']}", json={
        "client_id": row.client_id,
        "client_address_id": address_id,
        "items": [{"name": "House Wash", "unit_price": 80.0, "quantity": 2}],
    }, headers=owner_h)
    assert edit.status_code == 200
    assert edit.json()["total"] == pytest.approx(160.0)
    resend = await client.post(f"/estimates/{e['id']}/send", headers=owner_h)
    assert resend.status_code == 200
    assert resend.json()["status"] == "Awaiting Response"
    approve = await client.post(f"/public/estimates/{e['public_token']}/approve",
                                json={"signature": "Jane"})
    assert approve.status_code == 200


async def row_address_id(db, estimate):
    from models.client_address import ClientAddress
    return (await db.execute(select(ClientAddress.id)
                             .where(ClientAddress.client_id == estimate.client_id))).scalars().first()


@pytest.mark.parametrize("message", ["", "   "])
async def test_request_changes_requires_message(client, db, owner_h, make_client, message):
    e = await sent_estimate(client, owner_h, make_client)
    r = await client.post(f"/public/estimates/{e['public_token']}/request-changes",
                          json={"change_request": message})
    assert r.status_code == 400
    assert (await reload(db, Estimate, e["id"])).status == "Awaiting Response"


@pytest.mark.parametrize("status", ["Approved", "Awaiting Changes"])
async def test_request_changes_only_when_awaiting_response(client, db, owner_h, make_client,
                                                           status):
    e = await sent_estimate(client, owner_h, make_client)
    await set_status(db, e["id"], status)
    r = await client.post(f"/public/estimates/{e['public_token']}/request-changes",
                          json={"change_request": "x"})
    assert r.status_code == 400


async def test_request_changes_unknown_token(client):
    r = await client.post("/public/estimates/nope/request-changes",
                          json={"change_request": "x"})
    assert_not_found(r)


# ---------------------------------------------------------------------------
# Public PDF
# ---------------------------------------------------------------------------

async def test_public_pdf(client, owner_h, make_client):
    e = await sent_estimate(client, owner_h, make_client)
    r = await client.get(f"/public/estimates/{e['public_token']}/pdf")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.content[:4] == b"%PDF"


async def test_public_pdf_draft_is_404(client, owner_h, make_client):
    e = await draft_estimate(client, owner_h, make_client)
    r = await client.get(f"/public/estimates/{e['public_token']}/pdf")
    assert_not_found(r)


async def test_public_pdf_archived_is_404(client, owner_h, make_client):
    e = await sent_estimate(client, owner_h, make_client)
    await client.post(f"/estimates/{e['id']}/toggle-archive", headers=owner_h)
    r = await client.get(f"/public/estimates/{e['public_token']}/pdf")
    assert_not_found(r)


async def test_public_pdf_missing_file_is_404(client, db, owner_h, make_client):
    import os
    e = await sent_estimate(client, owner_h, make_client)
    os.remove((await reload(db, Estimate, e["id"])).pdf_path)
    r = await client.get(f"/public/estimates/{e['public_token']}/pdf")
    assert_not_found(r)


async def test_public_pdf_unknown_token(client):
    r = await client.get("/public/estimates/nope/pdf")
    assert_not_found(r)


# ---------------------------------------------------------------------------
# Two requests at once (racy_known_bug: they don't always collide)
# ---------------------------------------------------------------------------

@racy_known_bug("a double-clicked Approve notifies the Owner twice")
async def test_double_clicked_approve_notifies_once(client, db, owner_h, make_client):
    e = await sent_estimate(client, owner_h, make_client)
    results = await asyncio.gather(*[
        client.post(f"/public/estimates/{e['public_token']}/approve", json={"signature": "Jane"})
        for _ in range(2)])
    assert 200 in [r.status_code for r in results]
    assert all(r.status_code < 500 for r in results)
    assert len(await notifications(db)) == 1


@racy_known_bug("simultaneous first views each notify the Owner")
async def test_three_first_views_at_once_notify_once(client, db, owner_h, make_client):
    e = await sent_estimate(client, owner_h, make_client)
    results = await asyncio.gather(*[client.get(f"/public/estimates/{e['public_token']}")
                                     for _ in range(3)])
    assert [r.status_code for r in results] == [200, 200, 200]
    assert len(await notifications(db)) == 1

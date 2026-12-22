"""
Payments (public, no login): the emailed "Pay Now" link
(/public/invoices/{token}/pay → Stripe checkout) and the Stripe webhook
(/public/invoices/stripe-webhook) that is the only thing allowed to mark an
invoice paid automatically. Stripe itself is faked; webhook signatures are
computed exactly the way Stripe does it.
"""

import asyncio
import time
from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select

from conftest import (SAMPLE_ITEMS, checkout_completed_event, pdf_text, reload,
                      sign_webhook)
from models.invoice import Invoice
from models.job import Job
from models.notification import Notification
from services import stripe_service
from conftest import assert_not_found, business_year, known_bug, racy_known_bug  # noqa: F401

WEBHOOK = "/public/invoices/stripe-webhook"


@pytest.fixture
async def job(make_client, make_job):
    c = await make_client(name="Jane Doe", email="jane@x.com")
    return await make_job(client=c, status="Completed")


async def sent_invoice(client, owner_h, job, **overrides):
    payload = {"job_id": job.id, "items": SAMPLE_ITEMS}
    payload.update(overrides)
    inv = (await client.post("/invoices/", json=payload, headers=owner_h)).json()
    r = await client.post(f"/invoices/{inv['id']}/send", headers=owner_h)
    assert r.status_code == 200, r.text
    return r.json()


async def set_invoice(db, inv_id, **fields):
    row = await reload(db, Invoice, inv_id)
    for k, v in fields.items():
        setattr(row, k, v)
    await db.commit()


async def post_webhook(client, event, **sign_kwargs):
    body, headers = sign_webhook(event, **sign_kwargs)
    return await client.post(WEBHOOK, content=body, headers=headers)


async def notification_count(db):
    return (await db.execute(select(func.count()).select_from(Notification))).scalar_one()


# ---------------------------------------------------------------------------
# Pay link
# ---------------------------------------------------------------------------

async def test_pay_link_redirects_to_stripe_checkout(client, owner_h, job, make_tax, fake_stripe):
    t = await make_tax(percentage=6.0)
    inv = await sent_invoice(client, owner_h, job, tax_location_id=t.id)    # $265.00
    r = await client.get(f"/public/invoices/{inv['public_token']}/pay")
    assert r.status_code == 303
    assert r.headers["location"] == fake_stripe.url

    assert len(fake_stripe.sessions) == 1
    s = fake_stripe.sessions[0]
    assert s["mode"] == "payment"
    item = s["line_items"][0]
    assert item["quantity"] == 1
    assert item["price_data"]["currency"] == "usd"
    assert item["price_data"]["unit_amount"] == 26500
    assert item["price_data"]["product_data"]["name"] == \
           f"Invoice #{business_year()}001 — Rad Power Washing"
    assert s["metadata"] == {"invoice_id": str(inv["id"]), "invoice_number": f"{business_year()}001"}
    assert s["success_url"] == \
           "http://frontend.test/pay/success?session_id={CHECKOUT_SESSION_ID}"
    assert s["cancel_url"] == "http://frontend.test/pay/cancel"


async def test_pay_link_uses_job_brand(client, owner_h, make_client, make_job, fake_stripe):
    c = await make_client()
    j = await make_job(client=c, job_type="Rad Renovations")
    inv = await sent_invoice(client, owner_h, j)
    await client.get(f"/public/invoices/{inv['public_token']}/pay")
    assert fake_stripe.sessions[0]["line_items"][0]["price_data"]["product_data"]["name"] \
        .endswith("— Rad Renovations")


async def test_pay_link_makes_a_fresh_session_each_time(client, owner_h, job, fake_stripe):
    inv = await sent_invoice(client, owner_h, job)
    await client.get(f"/public/invoices/{inv['public_token']}/pay")
    await client.get(f"/public/invoices/{inv['public_token']}/pay")
    assert len(fake_stripe.sessions) == 2


async def test_pay_link_does_not_mark_invoice_paid(client, db, owner_h, job, fake_stripe):
    inv = await sent_invoice(client, owner_h, job)
    await client.get(f"/public/invoices/{inv['public_token']}/pay")
    assert (await reload(db, Invoice, inv["id"])).status == "Sent"


@pytest.mark.parametrize("total, cents", [(19.999, 2000), (264.9999, 26500), (0.01, 1),
                                          (1234.56, 123456)])
async def test_pay_link_rounds_to_cents(client, db, owner_h, job, fake_stripe, total, cents):
    inv = await sent_invoice(client, owner_h, job)
    await set_invoice(db, inv["id"], total=total)
    await client.get(f"/public/invoices/{inv['public_token']}/pay")
    assert fake_stripe.sessions[0]["line_items"][0]["price_data"]["unit_amount"] == cents


@pytest.mark.parametrize("total", [0.0, 0.004, -5.0])
async def test_pay_link_zero_total_rejected(client, db, owner_h, job, fake_stripe, total):
    inv = await sent_invoice(client, owner_h, job)
    await set_invoice(db, inv["id"], total=total)
    r = await client.get(f"/public/invoices/{inv['public_token']}/pay")
    assert r.status_code == 400
    assert fake_stripe.sessions == []


async def test_pay_link_unknown_token(client, fake_stripe):
    r = await client.get("/public/invoices/nope/pay")
    assert_not_found(r)
    assert fake_stripe.sessions == []


async def test_pay_link_draft_rejected(client, owner_h, job, fake_stripe):
    inv = (await client.post("/invoices/", json={"job_id": job.id, "items": SAMPLE_ITEMS},
                             headers=owner_h)).json()
    r = await client.get(f"/public/invoices/{inv['public_token']}/pay")
    assert r.status_code == 400
    assert r.json()["detail"] == "This invoice isn't ready for payment yet"
    assert fake_stripe.sessions == []


async def test_pay_link_already_paid_redirects_to_friendly_page(client, owner_h, job,
                                                                fake_stripe):
    inv = await sent_invoice(client, owner_h, job)
    await client.post(f"/invoices/{inv['id']}/paid", headers=owner_h)
    r = await client.get(f"/public/invoices/{inv['public_token']}/pay")
    assert r.status_code == 303
    assert r.headers["location"] == "http://frontend.test/pay/already-paid"
    assert fake_stripe.sessions == []


@known_bug("pay link checks 'VOID' but the status is 'Void'")
async def test_pay_link_void_invoice_rejected(client, owner_h, job, fake_stripe):
    """Known bug (see the known_bug mark): the route checks "VOID" but voiding stores
    "Void", so a voided invoice can still be paid."""
    inv = await sent_invoice(client, owner_h, job)
    await client.post(f"/invoices/{inv['id']}/void", headers=owner_h)
    r = await client.get(f"/public/invoices/{inv['public_token']}/pay")
    assert r.status_code == 400
    assert r.json()["detail"] == "This invoice has been voided"
    assert fake_stripe.sessions == []


async def test_pay_link_when_stripe_not_configured(client, owner_h, job):
    inv = await sent_invoice(client, owner_h, job)
    r = await client.get(f"/public/invoices/{inv['public_token']}/pay")
    assert r.status_code == 503
    assert r.json()["detail"] == "Payments are not configured."


async def test_pay_link_when_stripe_errors(client, owner_h, job, fake_stripe):
    fake_stripe.fail = True
    inv = await sent_invoice(client, owner_h, job)
    r = await client.get(f"/public/invoices/{inv['public_token']}/pay")
    assert r.status_code == 502
    assert r.json()["detail"].startswith("Could not create payment session")


def test_is_stripe_configured_reflects_config(monkeypatch):
    """Kept on purpose: nothing calls is_stripe_configured yet. Delete with the
    helper if it is dropped."""
    assert stripe_service.is_stripe_configured() is False
    monkeypatch.setattr(stripe_service, "STRIPE_ENABLED", True)
    assert stripe_service.is_stripe_configured() is True


# ---------------------------------------------------------------------------
# Webhook
# ---------------------------------------------------------------------------

async def test_webhook_marks_invoice_paid(client, db, owner_h, job):
    inv = await sent_invoice(client, owner_h, job)
    r = await post_webhook(client, checkout_completed_event(inv["id"]))
    assert r.status_code == 200
    assert r.json() == {"received": True}
    row = await reload(db, Invoice, inv["id"])
    assert row.status == "Paid"
    assert row.date_paid is not None
    assert (await reload(db, Job, job.id)).status == "Paid"
    assert await notification_count(db) == 1


async def test_webhook_duplicate_delivery_is_idempotent(client, db, owner_h, job):
    inv = await sent_invoice(client, owner_h, job)
    await post_webhook(client, checkout_completed_event(inv["id"]))
    paid_at = (await reload(db, Invoice, inv["id"])).date_paid
    r = await post_webhook(client, checkout_completed_event(inv["id"]))
    assert r.status_code == 200
    assert (await reload(db, Invoice, inv["id"])).date_paid == paid_at
    assert await notification_count(db) == 1


async def test_webhook_ignores_unpaid_sessions(client, db, owner_h, job):
    inv = await sent_invoice(client, owner_h, job)
    r = await post_webhook(client, checkout_completed_event(inv["id"], payment_status="unpaid"))
    assert r.status_code == 200
    assert (await reload(db, Invoice, inv["id"])).status == "Sent"


async def test_webhook_ignores_other_event_types(client, db, owner_h, job):
    inv = await sent_invoice(client, owner_h, job)
    event = checkout_completed_event(inv["id"])
    event["type"] = "payment_intent.created"
    r = await post_webhook(client, event)
    assert r.status_code == 200
    assert (await reload(db, Invoice, inv["id"])).status == "Sent"


@pytest.mark.parametrize("metadata", [{}, {"invoice_number": "x"}])
async def test_webhook_ignores_sessions_without_invoice_id(client, db, owner_h, job, metadata):
    inv = await sent_invoice(client, owner_h, job)
    r = await post_webhook(client, checkout_completed_event(inv["id"], metadata=metadata))
    assert r.status_code == 200
    assert (await reload(db, Invoice, inv["id"])).status == "Sent"


@pytest.mark.parametrize("status", ["Draft"])
async def test_webhook_ignores_invoices_that_are_not_sent(client, db, owner_h, job, status):
    inv = await sent_invoice(client, owner_h, job)
    await set_invoice(db, inv["id"], status=status)
    r = await post_webhook(client, checkout_completed_event(inv["id"]))
    assert r.status_code == 200
    assert (await reload(db, Invoice, inv["id"])).status == status
    assert await notification_count(db) == 0


@known_bug("webhook returns 404 for unknown invoices, so Stripe retries")
async def test_webhook_unknown_invoice_is_acknowledged(client, db):
    """Known bug (see the known_bug mark): unknown invoice ids must get a 200 so Stripe
    stops retrying (currently 404)."""
    r = await post_webhook(client, checkout_completed_event(9999))
    assert r.status_code == 200
    assert await notification_count(db) == 0


async def test_webhook_bad_signature_rejected(client, db, owner_h, job):
    inv = await sent_invoice(client, owner_h, job)
    r = await post_webhook(client, checkout_completed_event(inv["id"]), secret="whsec_wrong")
    assert r.status_code == 400
    assert r.json()["detail"].startswith("Webhook verification failed")
    assert (await reload(db, Invoice, inv["id"])).status == "Sent"


async def test_webhook_missing_signature_rejected(client, db, owner_h, job):
    import json
    inv = await sent_invoice(client, owner_h, job)
    r = await client.post(WEBHOOK, content=json.dumps(checkout_completed_event(inv["id"])),
                          headers={"content-type": "application/json"})
    assert r.status_code == 400
    assert (await reload(db, Invoice, inv["id"])).status == "Sent"


async def test_webhook_tampered_body_rejected(client, db, owner_h, job, make_job):
    """Signature computed for one invoice, body swapped to another."""
    inv = await sent_invoice(client, owner_h, job)
    victim = await sent_invoice(client, owner_h, job)
    body, headers = sign_webhook(checkout_completed_event(inv["id"]))
    tampered = body.replace(f'"invoice_id": "{inv["id"]}"', f'"invoice_id": "{victim["id"]}"')
    r = await client.post(WEBHOOK, content=tampered, headers=headers)
    assert r.status_code == 400
    assert (await reload(db, Invoice, victim["id"])).status == "Sent"


async def test_webhook_replayed_old_event_rejected(client, db, owner_h, job):
    inv = await sent_invoice(client, owner_h, job)
    r = await post_webhook(client, checkout_completed_event(inv["id"]),
                           timestamp=int(time.time()) - 3600)
    assert r.status_code == 400
    assert (await reload(db, Invoice, inv["id"])).status == "Sent"


async def test_webhook_when_secret_not_configured(client, db, owner_h, job, monkeypatch):
    inv = await sent_invoice(client, owner_h, job)
    monkeypatch.setattr(stripe_service, "STRIPE_WEBHOOK_SECRET", "")
    r = await post_webhook(client, checkout_completed_event(inv["id"]))
    assert r.status_code == 503
    assert (await reload(db, Invoice, inv["id"])).status == "Sent"


# ---------------------------------------------------------------------------
# Rules added after review
# ---------------------------------------------------------------------------

@known_bug("totals aren't rounded to cents: the PDF shows $57.65 but Stripe charges $57.64")
@pytest.mark.real_pdf
async def test_stripe_charge_matches_pdf_total(client, db, owner_h, job, make_tax, fake_stripe):
    """$54.00 at 6.75% tax = $3.645 tax. Money is rounded to the cent once
    (half up -> $3.65, total $57.65) and the same figure is stored, printed on
    the PDF and charged."""
    t = await make_tax(name="Akron", percentage=6.75)
    inv = await sent_invoice(client, owner_h, job, tax_location_id=t.id,
                             items=[{"name": "Driveway", "unit_price": 54.0, "quantity": 1}])
    row = await reload(db, Invoice, inv["id"])
    assert row.tax_amount == 3.65
    assert row.total == 57.65
    assert "Total $57.65" in pdf_text(row.pdf_path)
    await client.get(f"/public/invoices/{inv['public_token']}/pay")
    assert fake_stripe.sessions[0]["line_items"][0]["price_data"]["unit_amount"] == 5765


@known_bug("checkout doesn't restrict payment methods to cards")
async def test_checkout_accepts_cards_only(client, owner_h, job, fake_stripe):
    """Agreed: cards only. Delayed methods (ACH) would need the
    async_payment_succeeded webhook, which the app doesn't handle."""
    inv = await sent_invoice(client, owner_h, job)
    await client.get(f"/public/invoices/{inv['public_token']}/pay")
    assert fake_stripe.sessions[0].get("payment_method_types") == ["card"]


@racy_known_bug("simultaneous duplicate deliveries each notify the owner")
async def test_simultaneous_duplicate_deliveries_notify_once(client, db, owner_h, job):
    inv = await sent_invoice(client, owner_h, job)
    event = checkout_completed_event(inv["id"])
    results = await asyncio.gather(*[post_webhook(client, event) for _ in range(3)])
    assert [r.status_code for r in results] == [200, 200, 200]
    assert (await reload(db, Invoice, inv["id"])).status == "Paid"
    assert await notification_count(db) == 1


@known_bug("a payment for a voided invoice is ignored and nobody is told")
async def test_payment_for_voided_invoice_notifies_owner(client, db, owner_h, job):
    """Agreed: the invoice stays Void (you refund or un-void by hand), but the
    Owner must be told the money arrived."""
    inv = await sent_invoice(client, owner_h, job)
    await client.post(f"/invoices/{inv['id']}/void", headers=owner_h)
    r = await post_webhook(client, checkout_completed_event(inv["id"]))
    assert r.status_code == 200
    assert (await reload(db, Invoice, inv["id"])).status == "Void"
    notes = (await db.execute(select(Notification))).scalars().all()
    assert len(notes) == 1
    assert notes[0].audience == "owner"
    assert f"{business_year()}001" in notes[0].notification_message


@known_bug("a payment for a voided invoice is ignored and nobody is told")
async def test_repeat_delivery_for_voided_invoice_notifies_once(client, db, owner_h, job):
    """Stripe can deliver the same event more than once. The voided-payment
    notification must not repeat with it."""
    inv = await sent_invoice(client, owner_h, job)
    await client.post(f"/invoices/{inv['id']}/void", headers=owner_h)
    event = checkout_completed_event(inv["id"])
    for _ in range(3):
        assert (await post_webhook(client, event)).status_code == 200
    assert (await reload(db, Invoice, inv["id"])).status == "Void"
    assert await notification_count(db) == 1


async def test_stripe_payment_moves_invoice_to_top_of_list(client, owner_h, job):
    a = await sent_invoice(client, owner_h, job)
    b = await sent_invoice(client, owner_h, job)
    await post_webhook(client, checkout_completed_event(a["id"]))
    ids = [i["id"] for i in (await client.get("/invoices/", headers=owner_h)).json()]
    assert ids == [a["id"], b["id"]]

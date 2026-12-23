from sqlalchemy.ext.asyncio import AsyncSession 
from sqlalchemy import select
from sqlalchemy.orm import selectinload 

from core.security import verify_password

import secrets

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

from fastapi import HTTPException

from models.estimate import Estimate
from models.estimate_item import EstimateItem 
from models.job import Job 
from models.client import Client 
from models.item import Item 
from models.tax_location import TaxLocation
from models.user import User

from services.numbering_service import next_number
from services.email_service import send_email
from services.email_templates import build_estimate_email
from services.pdf_service import generate_estimate_pdf
from services.notification_service import (
    notify_estimate_first_view,
    notify_estimate_approved,
    notify_estimate_change_request,
)

from schemas.estimate import EstimateCreate, DeleteEstimateRequest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# Round a money value to the nearest cent, half up. Python's round() uses
# banker's rounding, and a float like 3.645 is stored slightly off, so go
# through Decimal(str(...)) to get the intended half-up result.
def _round_cents(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

# Compute subtotal, tax, and total on an estimate, in one place.
#
# The tax RATE is passed in rather than read inside here, because it comes
# from different sources depending on lifecycle:
#   - Draft: the LIVE rate looked up from the selected tax_location.
#   - Sent (later): the FROZEN tax_percentage stored on the estimate.
# Passing the rate in lets both cases reuse this exact math.
def _recompute_money(estimate: Estimate, tax_percentage: float | None) -> None:
    estimate.subtotal = _round_cents(sum(
        line.unit_price * line.quantity
        for line in estimate.items
    ))

    if tax_percentage:
        # percentage is stored as a percent (8.0) so divide by 100
        estimate.tax_amount = _round_cents(estimate.subtotal * (tax_percentage / 100))
    else:
        estimate.tax_amount = 0.0

    # total is ALWAYS subtotal + tax_amount, regardless of wether there's tax
    estimate.total = _round_cents(estimate.subtotal + estimate.tax_amount)

# Look up the live rate for a draft's selected tax location. Returns None if
# no location is selected (no tax). Raises if an invalid id was sent.
async def _get_live_tax_rate(db: AsyncSession, tax_location_id: int | None) -> float | None:
    if tax_location_id is None:
        return None 
    
    result = await db.execute(
        select(TaxLocation).where(TaxLocation.id == tax_location_id)
    )
    location = result.scalar_one_or_none()

    if location is None:
        raise HTTPException(
            status_code=400,
            detail="Selected tax location does not exist",
        )
    
    return location.percentage

# Ensure a catalog item exists for this name (decision: creating a new item
# while invoicing also adds it to the catalog for future use). Reuses the same
# uniqueness idea from the item service — if the name is already in the
# catalog we leave it alone, otherwise we add it. This does NOT affect the
# estimate line itself; the line always keeps its own copied name/description.
async def _ensure_catalog_item(db: AsyncSession, name: str, description: str | None) -> None:
    existing = await db.execute(
        select(Item).where(Item.name == name)
    )

    if existing.scalar_one_or_none() is None: 
        db.add(Item(name=name, description=description))

# Produce the next estimate number: 4-digit year + 3-digit per-year sequence,
# e.g. "2026013" for the 13th estimate sent in 2026. The sequence comes from a
# persistent counter (numbering_service.next_number) so a deleted estimate's
# number is never reused, and two concurrent sends can't collide on it.
async def _generate_estimate_number(db: AsyncSession)  -> str:
    year = datetime.now(timezone.utc).year 
    return await next_number(db, "estimate", year)

# Resolve the frozen address string for an estimate, from whichever flow:
#   Flow 2 (job_id given): use the job's existing frozen address.
#   Flow 1 (client_address_id given): freeze the chosen client address.
# Also validates the client exists and (if given) the job belongs to the client.
async def _resolve_estimate_address(
        db: AsyncSession,
        client_id: int,
        job_id: int | None,
        client_address_id: int | None,
) -> str:

    # Flow 2: address comes from the job.
    if job_id is not None:
        result = await db.execute(select(Job).where(Job.id == job_id))
        job = result.scalar_one_or_none()
        if job is None:
            raise HTTPException(
                status_code=404,
                detail="Job does not exist",
            )
        return job.address
    # Flow 1: freeze the chosen client address.
    if client_address_id is not None:
        result = await db.execute(
            select(Client).where(Client.id == client_id)
            .options(selectinload(Client.addresses))
        )
        client = result.scalar_one_or_none()
        if client is None:
            raise HTTPException(
                status_code=404,
                detail="Client does not exist",
            )

        addr = next((a for a in client.addresses if a.id == client_address_id), None)
        if addr is None:
            raise HTTPException(
                status_code=400,
                detail="Chosen address does not belong to this client"
            )

        # Compose the frozen address string (same shape as jobs freeze).
        parts = [addr.street]
        if addr.street_line2:
            parts.append(addr.street_line2)
        parts.append(f"{addr.city}, {addr.state} {addr.zip}")
        return ", ".join(parts)

    # Neither given = can't build an addrss.
    raise HTTPException(
        status_code=400,
        detail="An estimate needs a job or a client address",
    )

# The "estimate phase" of a job's lifecycle is an ordered ladder. Estimates only
# ever drive a job within this phase; once a job has advanced beyond it
# (Scheduled, In Progress, Completed, Paid, Canceled), estimates never move it.
_ESTIMATE_PHASE_LEVEL = {
    "New (No Estimates)": 0,
    "Estimate Drafted": 1,
    "Estimate Sent": 2,
}
_LEVEL_TO_STATUS = {
    0: "New (No Estimates)",
    1: "Estimate Drafted",
    2: "Estimate Sent",
}

# Reflect a job's estimate-phase status from the estimates currently on it.
# No-op unless the job is still in the estimate phase. With no estimates left the
# job reverts to "New (No Estimates)"; otherwise any estimate that has gone out
# (non-Draft) means "Estimate Sent", else "Estimate Drafted". Movement is
# forward-only — a new draft never drags an already-"Estimate Sent" job back.
async def _reflect_estimate_phase_on_job(db: AsyncSession, job_id: int | None) -> None:
    if job_id is None:
        return 
    result = await db.execute(select(Job).where(Job.id == job_id))
    job = result.scalar_one_or_none()
    if job is None or job.status not in _ESTIMATE_PHASE_LEVEL:
        return 

    est_result = await db.execute(select(Estimate.status).where(Estimate.job_id == job_id))
    statuses = est_result.scalars().all()

    if len(statuses) == 0:
        # Last estimate removed -> back to the start of the phase.
        job.status = "New (No Estimates)"
        return 

    computed = 2 if any(s != "Draft" for s in statuses) else 1 
    # Forward-only: never move the job backward within the phase.
    target = max(_ESTIMATE_PHASE_LEVEL[job.status], computed)
    job.status = _LEVEL_TO_STATUS[target]

# ---------------------------------------------------------------------------
# Draft operations
# ---------------------------------------------------------------------------

async def create_estimate(db: AsyncSession, data: EstimateCreate) -> Estimate:

    # The client must exist (estimates always have a client).
    client_result = await db.execute(select(Client).where(Client.id == data.client_id))
    if client_result.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=404,
            detail="Client does not exist"
        )

    # Resolve the frozen address from whichever flow (job or client address).
    address = await _resolve_estimate_address(db, data.client_id, data.job_id, data.client_address_id)

    # Resolve job_type. Flow 2 (created from a job): inherit the JOB's job_type
    # so the two start matched — override whatever the client sent, since the
    # job is the source of truth at link time. Flow 1 (standalone): use the
    # owner's selection from the payload.
    if data.job_id is not None:
        job_result = await db.execute(select(Job).where(Job.id == data.job_id))
        linked_job = job_result.scalar_one_or_none()
        # (job existence already validated in _resolve_estimate_address, but
        #  guard defensively in case that changes.
        if linked_job is None:
            raise HTTPException(
                status_code=404,
                detail="Job does not exist"
            )

        # Same-client rule (mirrors link-job): a job-linked estimate must be
        # created for the job's own client, never another client's.
        if linked_job.client_id != data.client_id:
            raise HTTPException(
                status_code=400,
                detail="Job belongs to a different client",
            )

        job_type = linked_job.job_type
    else:
        job_type = data.job_type

    # Generate the permanent, unguessable public token for the customer link.
    token = secrets.token_urlsafe(32)
    
    # Create the parent. Status defaults to "Draft"; number/date/pdf stay null
    # until it's sent. We build the estimate empty, then attach lines below.
    estimate = Estimate(
        client_id=data.client_id,
        job_id=data.job_id,         # may be None (Flow 1)
        address=address,            # Frozen
        estimate_title=data.estimate_title,
        job_type=job_type,
        disclaimer=data.disclaimer,
        tax_location_id=data.tax_location_id,
        public_token=token,
        last_modified=datetime.now(timezone.utc)
    )

    # Attach each line as a child row. Appending to estimate.items is enough —
    # the relationship + cascade from piece 1 makes these real estimate_items
    # rows on commit, with estimate_id wired automatically.
    for line in data.items:

        # New-item-to-catalog rule: make sure the catalog has this item.
        await _ensure_catalog_item(db, line.name, line.description)

        # The line keeps its OWN copied values (frozen history).
        estimate.items.append(
            EstimateItem(
                name=line.name,
                description=line.description,
                unit_price=line.unit_price,
                quantity=line.quantity,
            )
        )

    # Server-side total from the lines we just attached.
    # Compute money using the LIVE rate from the selected location (draft).
    tax_rate = await _get_live_tax_rate(db, data.tax_location_id)
    _recompute_money(estimate, tax_rate)

    db.add(estimate)

    # If this estimate is tied to a job, reflect "Estimate Drafted" onto it.
    if data.job_id is not None:
        await _reflect_estimate_phase_on_job(db, data.job_id)

    await db.commit()
    return await get_estimate_by_id(db, estimate.id)

async def get_estimate_by_id(db: AsyncSession, estimate_id: int) -> Estimate:

    # selectinload(estimate.items) tells SQLAlchemy to fetch the child rows in
    # the same go, so estimate.items is populated when we return it. Without
    # this, accessing .items after the request could error under async (the
    # session would need a lazy follow-up query at a bad time).
    result = await db.execute(
        select(Estimate).where(Estimate.id == estimate_id).options(selectinload(Estimate.items))
    )

    estimate = result.scalar_one_or_none()

    if estimate is None:
        raise HTTPException(
            status_code=404,
            detail="estimate not found",
            )
    
    return estimate 

async def get_estimates(db: AsyncSession):

    # List all estimates, each with its lines eagerly loaded
    result = await db.execute(
        select(Estimate)
        # Read the backend gaurd for scaling purposes.
        # .where(Estimate.is_archived == False)       # Hide archived from default list
        .options(selectinload(Estimate.items))
        .order_by(Estimate.last_modified.desc().nullslast())
    )
    return result.scalars().all()

async def update_estimate(db: AsyncSession, estimate_id: int, data: EstimateCreate) -> Estimate:

    estimate = await get_estimate_by_id(db, estimate_id)

    # Remember the job the estimate was on; if this edit moves it off that job,
    # the old job may need to revert to "New (No Estimates)".
    old_job_id = estimate.job_id

    # Only drafts are editable. Once sent/paid it's locked.
    if estimate.status != "Draft" and estimate.status != "Awaiting Changes":
        raise HTTPException(
            status_code=400,
            detail="Only draft or awaiting-changes estimates can be edited",
        )

    # Validate the referenced rows BEFORE mutating the estimate. Assigning a bad
    # id first and only checking it later lets the next query autoflush it, so
    # Postgres' foreign key surfaces as a 500 instead of a clean 404/400. The
    # job flow of _resolve_estimate_address checks the job but not the client,
    # so check the client here to cover both flows.
    client_result = await db.execute(select(Client).where(Client.id == data.client_id))
    if client_result.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=404,
            detail="Client does not exist",
        )

    # Re-resolve the frozen address (the flow/source may have changed).
    address = await _resolve_estimate_address(db, data.client_id, data.job_id, data.client_address_id)

    # Validates the tax location (raises 400 if it's missing) and returns its rate.
    tax_rate = await _get_live_tax_rate(db, data.tax_location_id)
    
    # Replace the whole line set. Clearing the list deletes the old rows via
    # delete-orphan (from piece 1); re-appending creates the new ones. This
    # "replace everything" approach is simpler and less bug-prone than trying
    # to diff which individual lines changed.
    estimate.items.clear()

    estimate.client_id = data.client_id
    estimate.job_id = data.job_id
    estimate.address = address
    estimate.estimate_title = data.estimate_title
    estimate.disclaimer = data.disclaimer
    estimate.tax_location_id = data.tax_location_id

    # Two-way job_type sync: if this estimate is linked to a job and its
    # job_type is changing, update the job to match (they must always agree
    # once linked). Standalone estimates just update their own value.
    if data.job_type is not None and data.job_type != estimate.job_type:
        estimate.job_type = data.job_type
        if estimate.job_id is not None:
            # Update the job...
            job_result = await db.execute(select(Job).where(Job.id == estimate.job_id))
            linked_job = job_result.scalar_one_or_none()
            if linked_job is not None:
                linked_job.job_type = data.job_type
            # ...AND every other estimate on that same job, so all siblings match
            siblings = await db.execute(
                select(Estimate).where(
                    Estimate.job_id == estimate.job_id,
                    Estimate.id != estimate.id,
                )
            )
            for sib in siblings.scalars().all():
                sib.job_type = data.job_type

    for line in data.items:
        await _ensure_catalog_item(db, line.name, line.description)
        estimate.items.append(
            EstimateItem(
                name=line.name,
                description=line.description,
                unit_price=line.unit_price,
                quantity=line.quantity,
            )
        )

    _recompute_money(estimate, tax_rate)

    estimate.last_modified = datetime.now(timezone.utc)

    # Reflect the estimate phase onto the affected job(s). If the estimate was
    # moved OFF a job, that old job may revert to "New (No Estimates)"; the new
    # job (if any) advances. Skip the old job when it's unchanged — the new-job
    # call already covers it.
    if old_job_id is not None and old_job_id != data.job_id:
        await _reflect_estimate_phase_on_job(db, old_job_id)
    await _reflect_estimate_phase_on_job(db, data.job_id)

    await db.commit()
    return await get_estimate_by_id(db, estimate.id)

async def delete_estimate(db: AsyncSession, estimate_id: int, owner: User, data: DeleteEstimateRequest):

    estimate = await get_estimate_by_id(db, estimate_id)

    # Non-draft estimates require the owner's password (a re-auth gate on
    # deleting something that's actually been sent). Drafts delete freely.
    if estimate.status != "Draft":
        if not data.password or not verify_password(data.password, owner.password_hash):
            raise HTTPException(
                status_code=403,
                detail="Incorrect Password",
            )

    # Capture the job before the row is gone; deleting the last estimate from a
    # job still in the estimate phase reverts it to "New (No Estimates)".
    job_id = estimate.job_id
    
    await db.delete(estimate)
    await _reflect_estimate_phase_on_job(db, job_id)
    await db.commit()

    return {
        "message": "Estimate deleted"
    }

# ---------------------------------------------------------------------------
# Send operations
# ---------------------------------------------------------------------------

# Send (or re-send) an estimate to the customer. Allowed from Draft (first send)
# or Awaiting Changes (re-send after revising). Assigns a number only on the
# first send (a re-send keeps its number), freezes the tax, sets the sent date,
# flips to "Awaiting Response", and regenerates the PDF. The change_request is
# left intact — it stays as a reference until the customer submits a new one.
async def send_estimate(db: AsyncSession, estimate_id: int) -> Estimate:

    # Serialize concurrent sends of the same estimate: take a row lock up front
    # so two simultaneous sends can't both pass the Draft guard and email the
    # customer twice. The loser blocks here, then sees the already-sent status
    # below and is rejected — having done no work and sent no email.
    await db.execute(select(Estimate.id).where(Estimate.id == estimate_id).with_for_update())

    estimate = await get_estimate_by_id(db, estimate_id)

    # ----- Guards ------
    if estimate.status not in ("Draft", "Awaiting Changes"):
        raise HTTPException(
            status_code=400,
            detail="Only draft or awaiting-changes estimates can be sent",
        )

    if len(estimate.items) == 0:
        raise HTTPException(
            status_code=400,
            detail="Cannot send an estimate with no line items",
        )

    # ----- Recipient info for the PDF: client name + the frozen address -----
    client_result = await db.execute(
        select(Client).where(Client.id == estimate.client_id)
    )
    client = client_result.scalar_one_or_none()
    if client is None:
        raise HTTPException(
            status_code=400,
            detail="Estimate's client no longer exists"
        )

    client_name = client.name 
    address = estimate.address  # already frozen on the estimate

    # ----- Up-front missing-email guard -----
    # A client with NO email on file can never receive the estimate. We know
    # this BEFORE changing any state, so we refuse the whole send here — no
    # number assigned, no PDF, nothing half-done. This is distinct from a
    # DELIVERY failure (handled after commit): "no address at all" is a reason
    # to not send; "the address bounced" is reported after the fact.
    if not client.email:
        raise HTTPException(
            status_code=400,
            detail="This client has no email address. Add one before sending"
        )

    # ----- Freeze the tax (snapshot name + rate) -----
    if estimate.tax_location_id is not None:
        result = await db.execute(
            select(TaxLocation).where(TaxLocation.id == estimate.tax_location_id)
        )
        location = result.scalar_one_or_none()
        estimate.tax_name = location.name
        estimate.tax_percentage = location.percentage
    else: 
        estimate.tax_name = None 
        estimate.tax_percentage = None

    _recompute_money(estimate, estimate.tax_percentage)

    # ----- Assign a number ONLY if it doesn't have one (re-send keeps it) -----
    if estimate.estimate_number is None:
        estimate.estimate_number = await _generate_estimate_number(db)

    estimate.date_sent = datetime.now(timezone.utc)
    estimate.status = "Awaiting Response"

    # Re-arm the "first opened" signal. On a re-send (after revising for a
    # change request), clearing this makes the customer's next open count as a
    # fresh first-view and fire a new notification.
    estimate.first_viewed_at = None

    # ----- Regenerate the PDF (overwrites on re-send) -----
    pdf_path = generate_estimate_pdf(estimate, client_name, address)
    estimate.pdf_path = pdf_path 

    estimate.last_modified = datetime.now(timezone.utc)

    # A sent estimate advances its job to "Estimate Sent" (forward-only; a job
    # already past the estimate phase is left alone).
    await _reflect_estimate_phase_on_job(db, estimate.job_id)

    # ----- Commit the send FIRST -----
    # The estimate is now fully sent (number, PDF, status) and saved. Email is
    # attempted AFTER this commit so a delivery problem can never unwind the
    # send — exactly the decoupling the design calls for.
    await db.commit() 

    # ----- Attempt the email (never raises; result captured) -----
    # Build the body and send. send_email returns an EmailResult(success,error)
    # and NEVER throws, so nothing here can undo the committed send. We stash
    # the result on the returned object so the router/schema can surface it as
    # email_status (Piece 4). If email is unconfigured or fails, success=False
    # and the estimate is still fully sent.
    fresh = await get_estimate_by_id(db, estimate.id)
    html = build_estimate_email(client_name, fresh.job_type, fresh.estimate_number, fresh.public_token)
    email_result = await send_email(
        to_email=client.email,
        subject=f"Your estimate from {fresh.job_type} (Est #{fresh.estimate_number[4:]})",
        html_body=html,
    )

    # Attach the outcome as a plain attribute for the response layer to read.
    # It's NOT a DB column — just a per-response signal computed at send time.
    fresh.email_status = "sent" if email_result.success else "failed"

    return await get_estimate_by_id(db, estimate.id)

# Resend the estimate email for an already-sent estimate. Changes no estimate
# state — rebuilds the "View Estimate" email from the current token and fires
# it again. Returns the estimate with email_status set.
async def resend_estimate_email(db: AsyncSession, estimate_id: int) -> Estimate:

    estimate = await get_estimate_by_id(db, estimate_id)

    # A draft was never sent — nothing to resend (no number/token-facing send yet).
    if estimate.status == "Draft":
        raise HTTPException(
            status_code=400,
            detail="This estimate hasn't been sent yet",
        )

    # Resolve the client (estimates link to client_id directly).
    client_result = await db.execute(
        select(Client).where(Client.id == estimate.client_id)
    )
    client = client_result.scalar_one_or_none()
    if client is None:
        raise HTTPException(
            status_code=400,
            detail="Estimate's client no longer exists",
        )

    if not client.email:
        raise HTTPException(
            status_code=400,
            detail="This client has no email address. Add one before sending",
        )

    html = build_estimate_email(client.name, estimate.job_type, estimate.estimate_number, estimate.public_token)
    email_result = await send_email(
        to_email=client.email,
        subject=f"Your estimate from {estimate.job_type} (Est #{estimate.estimate_number[4:]})",
        html_body=html,
    )

    estimate.email_status = "sent" if email_result.success else "failed"
    return estimate

# Customer approves the estimate with their typed signature. Public/token-driven
# (the route resolves the estimate by token, then calls this). Only an estimate
# "Awaiting Response" can be approved — not a draft (never sent), not one already
# acted on. Records the signature + signed date and flips to "Approved".
async def approve_estimate(db: AsyncSession, estimate: Estimate, signature: str) -> Estimate:

    # Serialize concurrent approvals (a double-clicked Approve): re-read the
    # status under a row lock, so only the first approval flips it out of
    # "Awaiting Response" and notifies the owner; a duplicate sees "Approved"
    # and is rejected with 400 — the owner is notified exactly once.
    await db.refresh(estimate, attribute_names=["status"], with_for_update=True)

    if estimate.status != "Awaiting Response":
        raise HTTPException(
            status_code=400,
            detail="This estimate is not awaiting a response",
        )

    if not signature or signature.strip() == "":
        raise HTTPException(
            status_code=400,
            detail="A signature is required to approve",
        )

    estimate.signature = signature.strip()
    estimate.signed_date = datetime.now(timezone.utc)
    estimate.status = "Approved"

    estimate.last_modified = datetime.now(timezone.utc)

    # Rebuild the PDF so it reflects the approval — the APPROVED watermark and
    # the signature block both key off the now-updated status/signature.
    client_result = await db.execute(select(Client).where(Client.id == estimate.client_id))
    client = client_result.scalar_one_or_none()
    client_name = client.name if client is not None else ""
    estimate.pdf_path = generate_estimate_pdf(estimate, client_name, estimate.address)

    await notify_estimate_approved(db, estimate)

    await db.commit()
    return await get_estimate_by_id(db, estimate.id)

# Customer requests changes with a message. Public/token-driven. Only from
# "Awaiting Response". Overwrites change_request (replacing any prior one) and
# flips to "Awaiting Changes". The owner then revises and re-sends.
async def request_changes(db: AsyncSession, estimate: Estimate, message: str) -> Estimate:

    if estimate.status != "Awaiting Response":
        raise HTTPException(
            status_code=400,
            detail="This estimate is not awaiting a response",
        )

    if not message or message.strip() == "":
        raise HTTPException(
            status_code=400,
            detail="Please describe the changes you'd like"
        )

    estimate.change_request = message.strip()
    estimate.status = "Awaiting Changes"

    estimate.last_modified = datetime.now(timezone.utc)

    await notify_estimate_change_request(db, estimate)

    await db.commit() 
    return await get_estimate_by_id(db, estimate.id)

# Soft-hide an estimate: filtered from the default list AND made inaccessible on
# the public customer page (the public route checks is_archived). Any status.
async def toggle_archive(db: AsyncSession, estimate_id: int) -> Estimate:
    estimate = await get_estimate_by_id(db, estimate_id)
    estimate.is_archived = not estimate.is_archived
    estimate.last_modified = datetime.now(timezone.utc)
    await db.commit()
    return await get_estimate_by_id(db, estimate.id)

# Resolve an estimate by its PUBLIC TOKEN (the customer's "credential").
# This is how the unauthenticated customer routes identify which estimate —
# the token stands in for a login. Archived estimates are treated as NOT FOUND
# (archiving revokes customer access, per the spec).
async def get_estimate_by_token(db: AsyncSession, token: str) -> Estimate:
    result = await db.execute(
        select(Estimate)
        .where(Estimate.public_token == token)
        .options(selectinload(Estimate.items))
    )
    estimate = result.scalar_one_or_none()

    # Not found, archived, OR still a draft -> 404. We deliberately don't
    # distinguish them: a draft hasn't been sent to the customer and an archived
    # estimate is withdrawn, so a public link to either must look identical to a
    # nonexistent one (no information leak about whether it ever existed).
    if estimate is None or estimate.is_archived or estimate.status == "Draft":
        raise HTTPException(
            status_code=404,
            detail="Estimate not found"
        )

    return estimate

# Mark first-view (for the future notifications center). Stamps first_viewed_at
# ONLY if it's currently null — captures the first open, never overwrites.
async def mark_first_view(db: AsyncSession, estimate: Estimate) -> None:

    # Serialize concurrent first views: re-read first_viewed_at under a row lock
    # so only the first view stamps it and notifies the owner; simultaneous
    # views see it already set and skip — the owner is notified exactly once.
    await db.refresh(estimate, attribute_names=["first_viewed_at"], with_for_update=True)
    if estimate.first_viewed_at is None:
        estimate.first_viewed_at = datetime.now(timezone.utc)
        await notify_estimate_first_view(db, estimate)
        await db.commit()

# Link an existing (job-less) estimate to a newly-created job. Sets job_id, and
# updates the frozen address (in case it was corrected during conversion).
async def link_estimate_to_job(db: AsyncSession, estimate_id: int, job_id: int, address: str) -> Estimate:
    estimate = await get_estimate_by_id(db, estimate_id)

    # The job must exist (404) and belong to the same client as the estimate
    # (400). Check before assigning so a bad link never mutates the estimate.
    job_result = await db.execute(select(Job).where(Job.id == job_id))
    job = job_result.scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=404, 
            detail="Job does not exist",
        )
    if job.client_id != estimate.client_id:
        raise HTTPException(
            status_code=400,
            detail="Job belongs to a different client",
        )

    # Guard: only link an estimate that isn't already linked.
    if estimate.job_id is not None:
        raise HTTPException(
            status_code=400,
            detail="Estimate is already linked to a job",
        )

    estimate.job_id = job_id 
    estimate.address= address   # re-freeze (may have been corrected)
    estimate.last_modified = datetime.now(timezone.utc)

    # Linking advances the newly-linked job: a draft estimate -> "Estimate
    # Drafted", an already-sent one -> "Estimate Sent" (forward-only).
    await _reflect_estimate_phase_on_job(db, job_id)

    await db.commit()
    return await get_estimate_by_id(db, estimate.id)
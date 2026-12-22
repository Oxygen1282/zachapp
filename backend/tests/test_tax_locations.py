"""
Tax manager: /tax_locations routes — create (unique name, percentage >= 0),
list, get, edit, delete (estimates/invoices keep working), label helper.
"""

import pytest

from conftest import SAMPLE_ITEMS, reload
from models.estimate import Estimate
from models.tax_location import TaxLocation
from services.tax_location_service import format_tax_label
from conftest import assert_not_found, business_year, known_bug, racy_known_bug  # noqa: F401


async def test_create_tax_location(client, db, owner_h):
    r = await client.post("/tax_locations/", json={"name": "Boise City", "percentage": 6.0},
                          headers=owner_h)
    assert r.status_code == 200
    body = r.json()
    assert body == {"id": body["id"], "name": "Boise City", "percentage": 6.0}
    assert (await reload(db, TaxLocation, body["id"])).percentage == 6.0


async def test_zero_percent_allowed(client, owner_h):
    r = await client.post("/tax_locations/", json={"name": "Exempt", "percentage": 0},
                          headers=owner_h)
    assert r.status_code == 200


async def test_negative_percent_rejected(client, owner_h):
    r = await client.post("/tax_locations/", json={"name": "Bad", "percentage": -1},
                          headers=owner_h)
    assert r.status_code == 422


@pytest.mark.parametrize("payload", [{"name": "X"}, {"percentage": 5}, {"name": "X",
                                                                        "percentage": "six"}])
async def test_create_tax_location_validation(client, owner_h, payload):
    r = await client.post("/tax_locations/", json=payload, headers=owner_h)
    assert r.status_code == 422


@known_bug("blank tax location names are accepted")
@pytest.mark.parametrize("name", ["", "   "])
async def test_blank_name_rejected(client, owner_h, name):
    r = await client.post("/tax_locations/", json={"name": name, "percentage": 6},
                          headers=owner_h)
    assert r.status_code in (400, 422)


async def test_duplicate_name_rejected(client, owner_h):
    await client.post("/tax_locations/", json={"name": "Boise", "percentage": 6},
                      headers=owner_h)
    r = await client.post("/tax_locations/", json={"name": "Boise", "percentage": 7},
                          headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "A tax location with that name already exists"


async def test_list_tax_locations(client, owner_h, make_tax):
    await make_tax(name="A", percentage=1)
    await make_tax(name="B", percentage=2)
    r = await client.get("/tax_locations/", headers=owner_h)
    assert sorted(t["name"] for t in r.json()) == ["A", "B"]


async def test_get_tax_location_and_not_found(client, owner_h, make_tax):
    t = await make_tax()
    assert (await client.get(f"/tax_locations/{t.id}", headers=owner_h)).status_code == 200
    r = await client.get("/tax_locations/9999", headers=owner_h)
    assert_not_found(r)
    assert r.json()["detail"] == "Tax location not found"


async def test_update_tax_location(client, db, owner_h, make_tax):
    t = await make_tax(name="Boise", percentage=6)
    r = await client.put(f"/tax_locations/{t.id}", json={"name": "Boise City", "percentage": 6.5},
                         headers=owner_h)
    assert r.status_code == 200
    row = await reload(db, TaxLocation, t.id)
    assert (row.name, row.percentage) == ("Boise City", 6.5)


async def test_update_tax_location_keeping_own_name(client, owner_h, make_tax):
    t = await make_tax(name="Boise")
    r = await client.put(f"/tax_locations/{t.id}", json={"name": "Boise", "percentage": 9},
                         headers=owner_h)
    assert r.status_code == 200


async def test_update_tax_location_to_taken_name(client, owner_h, make_tax):
    await make_tax(name="A")
    b = await make_tax(name="B")
    r = await client.put(f"/tax_locations/{b.id}", json={"name": "A", "percentage": 1},
                         headers=owner_h)
    assert r.status_code == 400


async def test_update_tax_location_negative_rejected(client, owner_h, make_tax):
    t = await make_tax()
    r = await client.put(f"/tax_locations/{t.id}", json={"name": "x", "percentage": -0.5},
                         headers=owner_h)
    assert r.status_code == 422


async def test_update_tax_location_not_found(client, owner_h):
    r = await client.put("/tax_locations/9999", json={"name": "x", "percentage": 1},
                         headers=owner_h)
    assert_not_found(r)


async def test_delete_tax_location(client, db, owner_h, make_tax):
    t = await make_tax()
    r = await client.delete(f"/tax_locations/{t.id}", headers=owner_h)
    assert r.status_code == 200
    assert r.json() == {"message": "Tax location deleted"}
    assert await reload(db, TaxLocation, t.id) is None


async def test_delete_tax_location_in_use_unlinks_estimates(client, db, owner_h, make_tax,
                                                            make_client):
    c = await make_client()
    t = await make_tax(percentage=6)
    est = (await client.post("/estimates/", json={
        "client_id": c.id, "client_address_id": c.addresses[0].id,
        "tax_location_id": t.id, "items": SAMPLE_ITEMS,
    }, headers=owner_h)).json()
    r = await client.delete(f"/tax_locations/{t.id}", headers=owner_h)
    assert r.status_code == 200
    row = await reload(db, Estimate, est["id"])
    assert row is not None
    assert row.tax_location_id is None


async def test_delete_tax_location_not_found(client, owner_h):
    r = await client.delete("/tax_locations/9999", headers=owner_h)
    assert_not_found(r)


def test_format_tax_label():
    """Kept on purpose: nothing calls format_tax_label yet. Delete with the
    helper if it is dropped."""
    assert format_tax_label(TaxLocation(name="Boise City", percentage=6.0)) == "Boise City (6.0%)"

"""
Catalog manager: /items (line-item catalog used by estimates & invoices) and
/materials (material names used by accounting). Both are owner-only CRUD with
unique names.
"""

import pytest

from conftest import reload
from models.item import Item
from models.material import Material
from conftest import assert_not_found, business_year, known_bug, racy_known_bug  # noqa: F401

# ---------------------------------------------------------------------------
# Items
# ---------------------------------------------------------------------------


async def test_create_item(client, db, owner_h):
    r = await client.post("/items/", json={"name": "House Wash", "description": "Exterior"},
                          headers=owner_h)
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "House Wash" and body["description"] == "Exterior"
    assert (await reload(db, Item, body["id"])).name == "House Wash"


async def test_create_item_without_description(client, owner_h):
    r = await client.post("/items/", json={"name": "Gutters"}, headers=owner_h)
    assert r.status_code == 200
    assert r.json()["description"] is None


async def test_create_item_duplicate_name(client, owner_h):
    await client.post("/items/", json={"name": "House Wash"}, headers=owner_h)
    r = await client.post("/items/", json={"name": "House Wash"}, headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "An item with that name already exists"


async def test_create_item_requires_name(client, owner_h):
    r = await client.post("/items/", json={"description": "x"}, headers=owner_h)
    assert r.status_code == 422


@known_bug("blank catalog names are accepted")
@pytest.mark.parametrize("name", ["", "   "])
async def test_item_blank_name_rejected(client, db, owner_h, name):
    r = await client.post("/items/", json={"name": name}, headers=owner_h)
    assert r.status_code in (400, 422)
    assert (await client.get("/items/", headers=owner_h)).json() == []


async def test_list_items(client, owner_h):
    for n in ("A", "B"):
        await client.post("/items/", json={"name": n}, headers=owner_h)
    r = await client.get("/items/", headers=owner_h)
    assert sorted(i["name"] for i in r.json()) == ["A", "B"]


async def test_get_item_and_not_found(client, owner_h):
    i = (await client.post("/items/", json={"name": "A"}, headers=owner_h)).json()
    assert (await client.get(f"/items/{i['id']}", headers=owner_h)).json()["name"] == "A"
    r = await client.get("/items/9999", headers=owner_h)
    assert_not_found(r)
    assert r.json()["detail"] == "Item not found"


async def test_update_item(client, db, owner_h):
    i = (await client.post("/items/", json={"name": "A"}, headers=owner_h)).json()
    r = await client.put(f"/items/{i['id']}", json={"name": "A2", "description": "new"},
                         headers=owner_h)
    assert r.status_code == 200
    row = await reload(db, Item, i["id"])
    assert (row.name, row.description) == ("A2", "new")


async def test_update_item_keeping_own_name(client, owner_h):
    i = (await client.post("/items/", json={"name": "A"}, headers=owner_h)).json()
    r = await client.put(f"/items/{i['id']}", json={"name": "A", "description": "d"},
                         headers=owner_h)
    assert r.status_code == 200


async def test_update_item_to_taken_name(client, owner_h):
    await client.post("/items/", json={"name": "A"}, headers=owner_h)
    b = (await client.post("/items/", json={"name": "B"}, headers=owner_h)).json()
    r = await client.put(f"/items/{b['id']}", json={"name": "A"}, headers=owner_h)
    assert r.status_code == 400


async def test_update_item_not_found(client, owner_h):
    r = await client.put("/items/9999", json={"name": "A"}, headers=owner_h)
    assert_not_found(r)


async def test_delete_item(client, db, owner_h):
    i = (await client.post("/items/", json={"name": "A"}, headers=owner_h)).json()
    r = await client.delete(f"/items/{i['id']}", headers=owner_h)
    assert r.status_code == 200
    assert r.json() == {"message": "Item deleted"}
    assert await reload(db, Item, i["id"]) is None


async def test_delete_item_not_found(client, owner_h):
    r = await client.delete("/items/9999", headers=owner_h)
    assert_not_found(r)


async def test_deleting_catalog_item_keeps_existing_estimate_lines(client, owner_h,
                                                                   make_client):
    """Line items are copied onto estimates, so removing the catalog entry must
    not touch estimates that already use it."""
    c = await make_client()
    est = (await client.post("/estimates/", json={
        "client_id": c.id, "client_address_id": c.addresses[0].id,
        "items": [{"name": "Deck Seal", "unit_price": 10.0, "quantity": 1}],
    }, headers=owner_h)).json()
    items = (await client.get("/items/", headers=owner_h)).json()
    deck = next(i for i in items if i["name"] == "Deck Seal")
    await client.delete(f"/items/{deck['id']}", headers=owner_h)
    again = (await client.get(f"/estimates/{est['id']}", headers=owner_h)).json()
    assert [i["name"] for i in again["items"]] == ["Deck Seal"]


# ---------------------------------------------------------------------------
# Materials
# ---------------------------------------------------------------------------


async def test_create_material(client, db, owner_h):
    r = await client.post("/materials/", json={"name": "Soap"}, headers=owner_h)
    assert r.status_code == 200
    assert (await reload(db, Material, r.json()["id"])).name == "Soap"


async def test_create_material_duplicate_name(client, owner_h):
    await client.post("/materials/", json={"name": "Soap"}, headers=owner_h)
    r = await client.post("/materials/", json={"name": "Soap"}, headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "A material with that name already exists"


async def test_create_material_requires_name(client, owner_h):
    r = await client.post("/materials/", json={}, headers=owner_h)
    assert r.status_code == 422


@known_bug("blank catalog names are accepted")
@pytest.mark.parametrize("name", ["", "   "])
async def test_material_blank_name_rejected(client, owner_h, name):
    r = await client.post("/materials/", json={"name": name}, headers=owner_h)
    assert r.status_code in (400, 422)
    assert (await client.get("/materials/", headers=owner_h)).json() == []


async def test_list_materials(client, owner_h):
    for n in ("Soap", "Gas"):
        await client.post("/materials/", json={"name": n}, headers=owner_h)
    r = await client.get("/materials/", headers=owner_h)
    assert sorted(m["name"] for m in r.json()) == ["Gas", "Soap"]


async def test_get_material_and_not_found(client, owner_h):
    m = (await client.post("/materials/", json={"name": "Soap"}, headers=owner_h)).json()
    assert (await client.get(f"/materials/{m['id']}", headers=owner_h)).json()["name"] == "Soap"
    r = await client.get("/materials/9999", headers=owner_h)
    assert_not_found(r)
    assert r.json()["detail"] == "Material not found"


async def test_update_material(client, db, owner_h):
    m = (await client.post("/materials/", json={"name": "Soap"}, headers=owner_h)).json()
    r = await client.put(f"/materials/{m['id']}", json={"name": "Detergent"}, headers=owner_h)
    assert r.status_code == 200
    assert (await reload(db, Material, m["id"])).name == "Detergent"


async def test_update_material_keeping_own_name(client, owner_h):
    m = (await client.post("/materials/", json={"name": "Soap"}, headers=owner_h)).json()
    r = await client.put(f"/materials/{m['id']}", json={"name": "Soap"}, headers=owner_h)
    assert r.status_code == 200


async def test_update_material_to_taken_name(client, owner_h):
    await client.post("/materials/", json={"name": "Soap"}, headers=owner_h)
    g = (await client.post("/materials/", json={"name": "Gas"}, headers=owner_h)).json()
    r = await client.put(f"/materials/{g['id']}", json={"name": "Soap"}, headers=owner_h)
    assert r.status_code == 400


async def test_update_material_not_found(client, owner_h):
    r = await client.put("/materials/9999", json={"name": "x"}, headers=owner_h)
    assert_not_found(r)


async def test_delete_material(client, db, owner_h):
    m = (await client.post("/materials/", json={"name": "Soap"}, headers=owner_h)).json()
    r = await client.delete(f"/materials/{m['id']}", headers=owner_h)
    assert r.status_code == 200
    assert r.json() == {"message": "Material deleted"}
    assert await reload(db, Material, m["id"]) is None


async def test_delete_material_not_found(client, owner_h):
    r = await client.delete("/materials/9999", headers=owner_h)
    assert_not_found(r)

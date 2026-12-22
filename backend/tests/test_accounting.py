"""
Accounting page: /finances routes — per-job money in, materials, labor
(rates frozen at entry), profit, list order, get/update/delete.
"""

import pytest

from conftest import DEFAULT_PASSWORD, reload
from models.job_finances import JobFinances
from models.user import User
from conftest import assert_not_found, business_year, known_bug, racy_known_bug  # noqa: F401


def fin_payload(job, **overrides):
    data = {"job_id": job.id, "money_in": 500.0, "materials_out": {}, "employees_out": []}
    data.update(overrides)
    return data


async def test_create_finances_computes_totals(client, db, owner_h, make_job, employee, manager):
    j = await make_job()
    r = await client.post("/finances/", json=fin_payload(
        j,
        materials_out={"Soap": 20.0, "Gas": 30.0},
        employees_out=[
            {"user_id": employee.id, "hours": 5},              # pay_rate 20 → 100
            {"user_id": manager.id, "hours": 2, "rate": 25.0},  # explicit rate → 50
        ],
    ), headers=owner_h)
    assert r.status_code == 200
    body = r.json()
    assert body["job_id"] == j.id
    assert body["money_in"] == 500.0
    assert body["materials_out"] == {"Soap": 20.0, "Gas": 30.0}
    assert body["total_material_cost"] == pytest.approx(50.0)
    assert body["total_labor_cost"] == pytest.approx(150.0)
    assert body["job_profit"] == pytest.approx(300.0)
    assert body["employees_out"] == [
        {"user_id": employee.id, "name": "Eli Employee", "hours": 5.0, "rate": 20.0, "cost": 100.0},
        {"user_id": manager.id, "name": "Mia Manager", "hours": 2.0, "rate": 25.0, "cost": 50.0},
    ]
    assert body["last_modified"] is not None


async def test_create_finances_with_nothing_spent(client, owner_h, make_job):
    j = await make_job()
    body = (await client.post("/finances/", json=fin_payload(j, money_in=120.0),
                              headers=owner_h)).json()
    assert body["total_material_cost"] == 0.0
    assert body["total_labor_cost"] == 0.0
    assert body["job_profit"] == pytest.approx(120.0)


async def test_negative_profit_is_allowed(client, owner_h, make_job):
    j = await make_job()
    body = (await client.post("/finances/", json=fin_payload(
        j, money_in=10.0, materials_out={"Lumber": 100.0}), headers=owner_h)).json()
    assert body["job_profit"] == pytest.approx(-90.0)


async def test_create_finances_job_not_found(client, owner_h, make_job):
    j = await make_job()
    r = await client.post("/finances/", json=fin_payload(j, job_id=9999), headers=owner_h)
    assert_not_found(r)
    assert r.json()["detail"] == "Job does not exist"


async def test_create_finances_twice_for_same_job_rejected(client, owner_h, make_job):
    j = await make_job()
    await client.post("/finances/", json=fin_payload(j), headers=owner_h)
    r = await client.post("/finances/", json=fin_payload(j), headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "Job already has finances"


async def test_create_finances_unknown_employee(client, db, owner_h, make_job):
    j = await make_job()
    r = await client.post("/finances/", json=fin_payload(
        j, employees_out=[{"user_id": 9999, "hours": 1}]), headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "User 9999 does not exist"


async def test_create_finances_employee_without_pay_rate(client, owner_h, make_job, make_user):
    j = await make_job()
    u = await make_user("Employee", name="No Rate", pay_rate=None)
    r = await client.post("/finances/", json=fin_payload(
        j, employees_out=[{"user_id": u.id, "hours": 1}]), headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "No Rate has no pay rate set"


async def test_explicit_rate_works_for_employee_without_pay_rate(client, owner_h, make_job,
                                                                  make_user):
    j = await make_job()
    u = await make_user("Employee", pay_rate=None)
    r = await client.post("/finances/", json=fin_payload(
        j, employees_out=[{"user_id": u.id, "hours": 2, "rate": 15.0}]), headers=owner_h)
    assert r.status_code == 200
    assert r.json()["total_labor_cost"] == pytest.approx(30.0)


@pytest.mark.parametrize("bad", [
    {"money_in": None},
    {"money_in": "lots"},
    {"materials_out": {"Soap": "cheap"}},
    {"employees_out": [{"hours": 2}]},
])
async def test_create_finances_validation(client, owner_h, make_job, bad):
    j = await make_job()
    r = await client.post("/finances/", json=fin_payload(j, **bad), headers=owner_h)
    assert r.status_code == 422


async def test_list_finances_most_recently_modified_first(client, owner_h, make_job):
    j1 = await make_job()
    j2 = await make_job()
    await client.post("/finances/", json=fin_payload(j1), headers=owner_h)
    await client.post("/finances/", json=fin_payload(j2), headers=owner_h)
    r = await client.get("/finances/", headers=owner_h)
    assert [f["job_id"] for f in r.json()] == [j2.id, j1.id]
    await client.put(f"/finances/{j1.id}", json={"money_in": 1.0}, headers=owner_h)
    r = await client.get("/finances/", headers=owner_h)
    assert [f["job_id"] for f in r.json()] == [j1.id, j2.id]


async def test_get_finances_by_job(client, owner_h, make_job):
    other = await make_job(description="other")
    await client.post("/finances/", json=fin_payload(other, money_in=999.0), headers=owner_h)
    j = await make_job()
    await client.post("/finances/", json=fin_payload(j, money_in=42.0), headers=owner_h)
    r = await client.get(f"/finances/{j.id}", headers=owner_h)
    assert r.status_code == 200
    assert r.json()["money_in"] == 42.0
    assert r.json()["job_id"] == j.id


async def test_get_finances_not_found(client, owner_h, make_job):
    j = await make_job()
    r = await client.get(f"/finances/{j.id}", headers=owner_h)
    assert_not_found(r)
    assert r.json()["detail"] == "Finances not found for this job"


async def test_update_finances_recomputes(client, db, owner_h, make_job, employee):
    j = await make_job()
    created = (await client.post("/finances/", json=fin_payload(j), headers=owner_h)).json()
    r = await client.put(f"/finances/{j.id}", json={
        "money_in": 1000.0,
        "materials_out": {"Paint": 200.0},
        "employees_out": [{"user_id": employee.id, "hours": 10}],
    }, headers=owner_h)
    assert r.status_code == 200
    body = r.json()
    assert body["total_material_cost"] == pytest.approx(200.0)
    assert body["total_labor_cost"] == pytest.approx(200.0)
    assert body["job_profit"] == pytest.approx(600.0)
    assert body["last_modified"] > created["last_modified"]
    # The lists themselves are saved, not just the totals.
    row = (await client.get(f"/finances/{j.id}", headers=owner_h)).json()
    assert row["money_in"] == 1000.0
    assert row["materials_out"] == {"Paint": 200.0}
    assert [(e["user_id"], e["hours"]) for e in row["employees_out"]] == [(employee.id, 10.0)]


async def test_update_keeps_frozen_rate_when_sent_back(client, db, owner_h, make_job, employee):
    """The page sends the stored rate back on edit; a later raise must not
    rewrite what past labor cost."""
    j = await make_job()
    await client.post("/finances/", json=fin_payload(
        j, employees_out=[{"user_id": employee.id, "hours": 5}]), headers=owner_h)
    u = await reload(db, User, employee.id)
    u.pay_rate = 99.0
    await db.commit()

    r = await client.put(f"/finances/{j.id}", json={
        "money_in": 500.0,
        "employees_out": [{"user_id": employee.id, "hours": 5, "rate": 20.0}],
    }, headers=owner_h)
    assert r.json()["employees_out"][0]["rate"] == 20.0
    assert r.json()["total_labor_cost"] == pytest.approx(100.0)


async def test_update_without_rate_freezes_current_pay_rate(client, db, owner_h, make_job,
                                                            employee):
    j = await make_job()
    await client.post("/finances/", json=fin_payload(j), headers=owner_h)
    u = await reload(db, User, employee.id)
    u.pay_rate = 30.0
    await db.commit()
    r = await client.put(f"/finances/{j.id}", json={
        "money_in": 500.0, "employees_out": [{"user_id": employee.id, "hours": 2}],
    }, headers=owner_h)
    assert r.json()["employees_out"][0]["rate"] == 30.0


async def test_update_finances_not_found(client, owner_h, make_job):
    j = await make_job()
    r = await client.put(f"/finances/{j.id}", json={"money_in": 1.0}, headers=owner_h)
    assert_not_found(r)


async def test_update_finances_unknown_employee(client, owner_h, make_job):
    j = await make_job()
    await client.post("/finances/", json=fin_payload(j), headers=owner_h)
    r = await client.put(f"/finances/{j.id}", json={
        "money_in": 1.0, "employees_out": [{"user_id": 9999, "hours": 1}],
    }, headers=owner_h)
    assert r.status_code == 400


async def test_finances_keep_name_after_employee_is_deleted(client, db, owner_h, make_job,
                                                            make_user):
    j = await make_job()
    u = await make_user("Employee", name="Gone Soon", pay_rate=10.0)
    await client.post("/finances/", json=fin_payload(
        j, employees_out=[{"user_id": u.id, "hours": 3}]), headers=owner_h)
    r = await client.post(f"/users/{u.id}/delete", json={"password": DEFAULT_PASSWORD},
                          headers=owner_h)
    assert r.status_code == 200
    fin = (await client.get(f"/finances/{j.id}", headers=owner_h)).json()
    assert fin["employees_out"][0]["name"] == "Gone Soon"
    assert fin["total_labor_cost"] == pytest.approx(30.0)


async def test_delete_finances(client, db, owner_h, make_job):
    j = await make_job()
    created = (await client.post("/finances/", json=fin_payload(j), headers=owner_h)).json()
    r = await client.delete(f"/finances/{j.id}", headers=owner_h)
    assert r.status_code == 200
    assert r.json() == {"message": "Finances deleted"}
    assert await reload(db, JobFinances, created["id"]) is None


async def test_delete_finances_not_found(client, owner_h, make_job):
    j = await make_job()
    r = await client.delete(f"/finances/{j.id}", headers=owner_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# Rules added after review: no negative money or hours
# ---------------------------------------------------------------------------

@known_bug("negative money in, costs, rates and hours are accepted")
@pytest.mark.parametrize("field", ["money_in", "material_cost", "rate", "hours"])
async def test_negative_amounts_rejected(client, db, owner_h, make_job, employee, field):
    j = await make_job()
    payload = fin_payload(j, materials_out={"Soap": 10.0},
                          employees_out=[{"user_id": employee.id, "hours": 2, "rate": 20.0}])
    if field == "money_in":
        payload["money_in"] = -1.0
    elif field == "material_cost":
        payload["materials_out"] = {"Soap": -10.0}
    else:
        payload["employees_out"][0][field] = -1
    r = await client.post("/finances/", json=payload, headers=owner_h)
    assert r.status_code in (400, 422)
    assert (await client.get(f"/finances/{j.id}", headers=owner_h)).status_code == 404


async def test_zero_amounts_allowed(client, owner_h, make_job, employee):
    """Zero is fine (a free job, an unpaid helper); only negatives are rejected."""
    j = await make_job()
    r = await client.post("/finances/", json=fin_payload(
        j, money_in=0.0, materials_out={"Leftover soap": 0.0},
        employees_out=[{"user_id": employee.id, "hours": 0}]), headers=owner_h)
    assert r.status_code == 200

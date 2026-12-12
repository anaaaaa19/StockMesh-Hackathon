"""End-to-End functional tests for Real Mode, Demo Isolation, Stock Requests, Profitability, Route Optimization, Heatmaps & Procurement."""

from datetime import date, timedelta

from fastapi.testclient import TestClient

from stockmesh.api.app import create_app
from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.services.analysis import refresh_alerts


def _setup_real_and_demo_network(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKMESH_ADMIN_TOKEN", "test-admin-token")
    monkeypatch.setenv("STOCKMESH_SCHEDULER_ENABLED", "false")
    db_file = tmp_path / "e2e_workflows.sqlite"
    db = Database(f"sqlite:///{db_file.as_posix()}")
    migrate(db)

    with db.transaction() as connection:
        # 1 canonical product used across multiple shops
        db.execute(
            connection,
            "INSERT INTO canonical_products (canonical_product_id, standard_name, brand, variant, "
            "package_size, package_unit, category, base_unit) VALUES "
            "(1, 'India Gate Basmati Rice 1 kg', 'India Gate', 'Classic', 1, 'kg', 'staples', 'packet'), "
            "(2, 'Amul Taaza Milk 500 ml', 'Amul', 'Toned', 500, 'ml', 'dairy', 'packet')",
        )
        # Seed 1 isolated synthetic DEMO shop so we can prove REAL shops never see DEMO shops
        db.execute(
            connection,
            "INSERT INTO shops (shop_id, name, city, latitude, longitude, is_synthetic) VALUES "
            "(99, '[DEMO DATA] Synthetic Demo Mart', 'Pune', 18.5220, 73.8580, 1)",
        )
        db.execute(
            connection,
            "INSERT INTO shop_products (shop_product_id, shop_id, canonical_product_id, raw_name, unit, "
            "lead_time_days, reorder_point, selling_price, procurement_cost) VALUES "
            "(991, 99, 1, 'Basmati Rice', 'packet', 2, 10, 80, 50)",
        )
        db.execute(
            connection,
            "INSERT INTO inventory (shop_product_id, current_stock, reserved_stock) VALUES (991, 200, 0)",
        )

    app = create_app(db)
    return db, app


def _register_and_login(client: TestClient, *, name: str, owner: str, city: str, lat: float, lon: float, products: list[dict]) -> tuple[int, str]:
    reg = client.post(
        "/auth/register-shop",
        json={
            "owner_name": owner,
            "contact_phone": "9876543210",
            "email": f"{name.lower().replace(' ', '')}@example.com",
            "shop_name": name,
            "address": "MG Road",
            "city": city,
            "state": "Maharashtra",
            "pincode": "411001",
            "category": "General Kirana",
            "latitude": lat,
            "longitude": lon,
            "setup_mode": "manual",
            "products": products,
        },
    )
    assert reg.status_code == 201, reg.text
    creds = reg.json()
    shop_id = int(creds["shop_id"])
    api_key = creds["api_key"]
    login = client.post("/auth/session", json={"shop_id": shop_id, "api_key": api_key})
    assert login.status_code == 200, login.text
    return shop_id, api_key


def _auth_headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def test_real_mode_onboarding_csv_quarantine_stock_request_and_isolation(tmp_path, monkeypatch):
    """Covers Real Mode registration, CSV sales upload w/ quarantine, Mode isolation, Approval, Counter-Offer, Concurrent lock, Delivery & Ledgers."""
    db, app = _setup_real_and_demo_network(tmp_path, monkeypatch)
    buyer_client = TestClient(app)
    donor_client = TestClient(app)
    other_client = TestClient(app)

    # 1. Register REAL Buyer shop (low rice stock) & REAL Donor shop (surplus rice)
    buyer_id, buyer_key = _register_and_login(
        buyer_client,
        name="Real Buyer Kirana",
        owner="Asha",
        city="Pune",
        lat=18.5204,
        lon=73.8567,
        products=[
            {
                "product_name": "India Gate Basmati Rice 1 kg",
                "category": "staples",
                "unit": "packet",
                "opening_stock": 8,
                "purchase_price": 68,
                "selling_price": 82,
                "reorder_point": 15,
                "lead_time_days": 2,
            }
        ],
    )
    donor_id, donor_key = _register_and_login(
        donor_client,
        name="Real Donor Mart",
        owner="Vikram",
        city="Pune",
        lat=18.5320,
        lon=73.8680,
        products=[
            {
                "product_name": "India Gate Basmati Rice 1 kg",
                "category": "staples",
                "unit": "packet",
                "opening_stock": 120,
                "purchase_price": 52,
                "selling_price": 78,
                "reorder_point": 20,
                "lead_time_days": 2,
            }
        ],
    )
    _, outsider_key = _register_and_login(
        other_client,
        name="Outsider Store",
        owner="Karan",
        city="Pune",
        lat=18.5400,
        lon=73.8750,
        products=[
            {
                "product_name": "India Gate Basmati Rice 1 kg",
                "category": "staples",
                "unit": "packet",
                "opening_stock": 40,
                "purchase_price": 55,
                "selling_price": 80,
                "reorder_point": 10,
                "lead_time_days": 2,
            }
        ],
    )

    # Align canonical product IDs and source_sku so CSV sales import matches cleanly
    with db.transaction() as conn:
        for sid in (buyer_id, donor_id):
            sp = db.execute(conn, "SELECT shop_product_id, canonical_product_id FROM shop_products WHERE shop_id = ?", (sid,)).fetchone()
            db.execute(conn, "UPDATE shop_products SET canonical_product_id = 1, source_sku = 'RICE-1KG', raw_name = 'RICE-1KG' WHERE shop_product_id = ?", (sp["shop_product_id"],))

    # 2. Verify Mode badge in Real Mode
    sess = buyer_client.get("/auth/session").json()
    assert sess["authenticated"] is True
    assert sess["shop"]["mode"] == "real"
    assert sess["shop"]["is_synthetic"] is False

    # 3. Upload REAL Sales CSV with 2 valid rows and 1 invalid row -> verify quarantine & auto forecast refresh
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    two_days_ago = (date.today() - timedelta(days=2)).isoformat()
    three_days_ago = (date.today() - timedelta(days=3)).isoformat()
    csv_bytes = (
        f"source_sku,sale_date,quantity_sold,sales_amount\n"
        f"RICE-1KG,{two_days_ago},6,492\n"
        f"RICE-1KG,{yesterday},8,656\n"
        f"RICE-1KG,{three_days_ago},-5,100\n"
    ).encode("utf-8")
    imp = buyer_client.post(
        f"/shops/{buyer_id}/sales/import",
        files={"file": ("sales.csv", csv_bytes, "text/csv")},
        headers=_auth_headers(buyer_key),
    )
    assert imp.status_code == 200, imp.text
    imp_json = imp.json()
    assert imp_json["accepted_rows"] == 2
    assert imp_json["rejected_rows"] == 1
    assert imp_json["forecasts_refreshed"] is True
    assert imp_json["quarantine_file"]

    # 4. Strict Demo vs Real Mode Isolation: Real shop MUST NOT see synthetic shop #99!
    nearby = buyer_client.get(f"/shops/{buyer_id}/kirana/nearby?radius_km=50").json()
    donor_ids = {m["donor_shop_id"] for m in nearby["matches"]}
    assert donor_id in donor_ids
    assert 99 not in donor_ids, "Real shop contaminated by [DEMO DATA] shop!"

    # Cross-mode request to demo shop #99 is explicitly blocked
    cross = buyer_client.post(
        f"/shops/{buyer_id}/kirana/nearby/request",
        json={"donor_shop_id": 99, "canonical_product_id": 1, "quantity": 5},
    )
    assert cross.status_code in (400, 422)

    # 5. Request stock from Real Donor Mart
    req1 = buyer_client.post(
        f"/shops/{buyer_id}/kirana/nearby/request",
        json={
            "donor_shop_id": donor_id,
            "canonical_product_id": 1,
            "quantity": 20,
            "proposed_price": 60,
            "delivery_preference": "express",
            "notes": "Morning rush stock",
        },
    )
    assert req1.status_code == 201, req1.text
    tx_id = req1.json()["transaction_id"]
    assert req1.json()["state"] == "awaiting_approval"

    # Outsider cannot accept/reject/dispatch/inspect Buyer/Donor order
    forbidden = other_client.post(
        f"/shops/{buyer_id}/kirana/orders/{tx_id}/action",
        json={"action": "accept", "version": 1},
        headers=_auth_headers(outsider_key),
    )
    assert forbidden.status_code in (401, 403)

    # 6. Donor sees Incoming Request with expected earnings & stock left after transfer, sends Counter-Offer (18 packets @ ₹61)
    inc = donor_client.get(f"/shops/{donor_id}/kirana/orders").json()["incoming"]
    card = next(c for c in inc if c["transaction_id"] == tx_id)
    assert card["expected_earnings_paise"] > 0
    assert card["remaining_stock_after_transfer"] == 100.0

    ctr = donor_client.post(
        f"/shops/{donor_id}/kirana/orders/{tx_id}/action",
        json={"action": "counter", "version": 1, "counter_quantity": 18, "counter_price": 61, "note": "Can share 18"},
    )
    assert ctr.status_code == 200, ctr.text
    assert ctr.json()["version"] == 2

    # Buyer accepts counter-offer -> atomic reservation happens on donor inventory!
    acc = buyer_client.post(
        f"/shops/{buyer_id}/kirana/orders/{tx_id}/action",
        json={"action": "accept", "version": 2},
    )
    assert acc.status_code == 200, acc.text
    assert acc.json()["state"] == "reserved"

    with db.connection() as conn:
        d_inv = db.execute(conn, "SELECT i.current_stock, i.reserved_stock FROM inventory i JOIN shop_products sp USING (shop_product_id) WHERE sp.shop_id = ?", (donor_id,)).fetchone()
        assert float(d_inv["current_stock"]) == 120.0
        assert float(d_inv["reserved_stock"]) == 18.0

    # Concurrent / duplicate request attempting to take more than remaining safe stock (120 - 18 - 20 = 82) is blocked
    over_req = buyer_client.post(
        f"/shops/{buyer_id}/kirana/nearby/request",
        json={"donor_shop_id": donor_id, "canonical_product_id": 1, "quantity": 85},
    )
    assert over_req.status_code == 409

    # 7. Donor dispatches -> Buyer confirms delivery -> Buyer completes payment -> Ledgers match exact balances!
    disp = donor_client.post(
        f"/shops/{donor_id}/kirana/orders/{tx_id}/action",
        json={"action": "dispatch", "version": 2},
    )
    assert disp.status_code == 200 and disp.json()["state"] == "dispatched"

    dlv = buyer_client.post(f"/shops/{buyer_id}/kirana/orders/{tx_id}/confirm-delivery")
    assert dlv.status_code == 200 and dlv.json()["state"] == "delivered"

    pay = buyer_client.post(f"/shops/{buyer_id}/kirana/orders/{tx_id}/record-payment")
    assert pay.status_code == 200 and pay.json()["state"] == "completed"

    with db.connection() as conn:
        d_inv_after = db.execute(conn, "SELECT i.current_stock, i.reserved_stock FROM inventory i JOIN shop_products sp USING (shop_product_id) WHERE sp.shop_id = ?", (donor_id,)).fetchone()
        b_inv_after = db.execute(conn, "SELECT i.current_stock FROM inventory i JOIN shop_products sp USING (shop_product_id) WHERE sp.shop_id = ?", (buyer_id,)).fetchone()
        assert float(d_inv_after["current_stock"]) == 102.0
        assert float(d_inv_after["reserved_stock"]) == 0.0
        assert float(b_inv_after["current_stock"]) == 26.0

    # 8. Verify Inventory CSV export + Add/Delete isolated product cleanly
    csv_exp = buyer_client.get(f"/shops/{buyer_id}/kirana/inventory.csv")
    assert csv_exp.status_code == 200
    assert "product_name,category,unit,total_stock" in csv_exp.text
    added = buyer_client.post(
        f"/shops/{buyer_id}/kirana/products",
        json={"product_name": "Temp Sugar Pack", "category": "staples", "unit": "packet", "opening_stock": 5, "purchase_price": 40, "selling_price": 46, "reorder_point": 2, "lead_time_days": 1},
    )
    assert added.status_code == 201
    temp_sp = added.json()["shop_product_id"]
    deleted = buyer_client.delete(f"/shops/{buyer_id}/kirana/products/{temp_sp}")
    assert deleted.status_code == 200 and deleted.json()["deleted"] is True


def test_profitability_classification_routing_heatmaps_and_procurement(tmp_path, monkeypatch):
    """Covers Profitability (3 states + break-even + reject), OR-Tools VRP consolidation & capacities, Heatmaps, and Buy Stock POs."""
    db, app = _setup_real_and_demo_network(tmp_path, monkeypatch)
    c_buyer = TestClient(app)
    c_donor = TestClient(app)
    c_far = TestClient(app)
    c_expensive = TestClient(app)

    b_id, _ = _register_and_login(
        c_buyer, name="Buyer Store", owner="B", city="Pune", lat=18.5204, lon=73.8567,
        products=[{"product_name": "Rice 1kg", "category": "staples", "unit": "packet", "opening_stock": 2, "purchase_price": 72, "selling_price": 86, "reorder_point": 30, "lead_time_days": 2}],
    )
    d_id, _ = _register_and_login(
        c_donor, name="Nearby Cheap Donor", owner="D", city="Pune", lat=18.5250, lon=73.8610,
        products=[{"product_name": "Rice 1kg", "category": "staples", "unit": "packet", "opening_stock": 140, "purchase_price": 46, "selling_price": 75, "reorder_point": 15, "lead_time_days": 2}],
    )
    far_id, _ = _register_and_login(
        c_far, name="Far Away Mumbai Store", owner="F", city="Mumbai", lat=19.0760, lon=72.8777,
        products=[{"product_name": "Rice 1kg", "category": "staples", "unit": "packet", "opening_stock": 120, "purchase_price": 45, "selling_price": 75, "reorder_point": 15, "lead_time_days": 2}],
    )
    exp_id, _ = _register_and_login(
        c_expensive, name="Costly Margin Donor", owner="E", city="Pune", lat=18.5800, lon=73.9200,
        products=[{"product_name": "Rice 1kg", "category": "staples", "unit": "packet", "opening_stock": 80, "purchase_price": 72, "selling_price": 85, "reorder_point": 15, "lead_time_days": 2}],
    )

    with db.transaction() as conn:
        for sid in (b_id, d_id, far_id, exp_id):
            db.execute(conn, "UPDATE shop_products SET canonical_product_id = 1 WHERE shop_id = ?", (sid,))
        # Seed sales for forecast demand + observed demand
        today_s = date.today().isoformat()
        sp_b = db.execute(conn, "SELECT shop_product_id FROM shop_products WHERE shop_id = ?", (b_id,)).fetchone()["shop_product_id"]
        for ago in range(1, 16):
            day = (date.today() - timedelta(days=ago)).isoformat()
            db.execute(
                conn,
                "INSERT INTO historical_sales (shop_product_id, sale_date, quantity_sold, sales_amount) VALUES (?, ?, 4, 344)",
                (sp_b, day),
            )
    for sid in (b_id, d_id, far_id, exp_id):
        refresh_alerts(db, sid, horizons=(7,))

    # 1. Test Profitability classifications & Break-Even Delivery
    opp_res = c_buyer.get(f"/shops/{b_id}/kirana/opportunities?max_radius_km=50&scope=shop")
    assert opp_res.status_code == 200
    opps = opp_res.json()
    assert len(opps["profitable_opportunities"]) >= 1
    best = opps["profitable_opportunities"][0]
    assert best["donor_shop_id"] == d_id
    assert best["viability_status"] == "PROFITABLE_TRANSFER"
    assert best["network_benefit_paise"] > 0
    assert best["break_even_delivery_paise"] > best["delivery_cost_paise"]

    rejected_by_donor = {r["donor_shop_id"]: r for r in opps["rejected_or_unprofitable"]}
    assert far_id in rejected_by_donor, "Distant (>50km) donor must be excluded with reason"
    assert exp_id in rejected_by_donor, "Unprofitable high-cost donor must be marked NOT_ECONOMICALLY_VIABLE"
    assert rejected_by_donor[exp_id]["viability_status"] == "NOT_ECONOMICALLY_VIABLE"

    # Persist rejection of suggestion
    rej = c_buyer.post(
        f"/shops/{b_id}/kirana/opportunities/reject",
        json={"donor_shop_id": d_id, "buyer_shop_id": b_id, "canonical_product_id": 1, "reason": "No space today"},
    )
    assert rej.status_code == 200
    opps_after = c_buyer.get(f"/shops/{b_id}/kirana/opportunities?max_radius_km=50&scope=shop").json()
    assert all(o["donor_shop_id"] != d_id for o in opps_after["profitable_opportunities"])

    # 2. Test OR-Tools Route Optimization (first empty when no vehicles, then consolidated after registering fleet)
    # Create 2 approved/reserved transfers from d_id -> b_id (or via exp_id)
    for qty in (12, 10):
        rq = c_buyer.post(f"/shops/{b_id}/kirana/nearby/request", json={"donor_shop_id": d_id, "canonical_product_id": 1, "quantity": qty}).json()
        c_donor.post(f"/shops/{d_id}/kirana/orders/{rq['transaction_id']}/action", json={"action": "accept", "version": 1})

    # Real mode without vehicles returns EMPTY with guidance (never hardcoded fallback!)
    no_veh = c_buyer.post(f"/shops/{b_id}/kirana/transport/optimize", json={"objective": "balanced", "use_osrm": False}).json()
    assert no_veh["status"] == "EMPTY"
    assert "vehicle" in no_veh["reason"].lower()

    # Register two vehicles: small 15u scooter & larger 60u tempo
    v1 = c_buyer.post(f"/shops/{b_id}/kirana/vehicles", json={"name": "Scooter", "capacity_units": 15, "activation_cost_inr": 40, "cost_per_km_inr": 8})
    v2 = c_buyer.post(f"/shops/{b_id}/kirana/vehicles", json={"name": "Mini Tempo", "capacity_units": 60, "activation_cost_inr": 60, "cost_per_km_inr": 12})
    assert v1.status_code == 200 and v2.status_code == 200

    opt = c_buyer.post(f"/shops/{b_id}/kirana/transport/optimize", json={"objective": "balanced", "use_osrm": False}).json()
    assert opt["status"] in ("OPTIMAL", "FEASIBLE")
    plan = opt["plan"]
    assert plan["deliveries_count"] == 2
    assert plan["planned_routes_count"] >= 1
    assert plan["comparison"]["separate"]["estimated_cost_inr"] >= plan["comparison"]["consolidated"]["estimated_cost_inr"]
    assert plan["routes"][0]["estimated_fuel_inr"] >= 0
    assert plan["routes"][0]["stops"][1]["sequence"] == 1
    assert len(plan["routes"][0]["direction_arrows"]) >= 1

    # Simulation Preview Mode runs OR-Tools VRP without creating a saved plan or mutating transactions
    with db.connection() as conn:
        plans_before_sim = db.execute(conn, "SELECT COUNT(*) AS c FROM shop_route_plans WHERE shop_id = ?", (b_id,)).fetchone()["c"]
    sim = c_buyer.post(f"/shops/{b_id}/kirana/transport/simulate", json={"objective": "distance", "use_osrm": False})
    assert sim.status_code == 200
    sim_json = sim.json()
    assert sim_json["status"] in ("OPTIMAL", "FEASIBLE")
    assert sim_json["plan"]["is_simulation"] is True
    assert sim_json["plan"]["status"] == "simulation_preview"
    with db.connection() as conn:
        plans_after_sim = db.execute(conn, "SELECT COUNT(*) AS c FROM shop_route_plans WHERE shop_id = ?", (b_id,)).fetchone()["c"]
        assert plans_after_sim == plans_before_sim

    conf = c_buyer.post(f"/shops/{b_id}/kirana/transport/plans/{plan['plan_id']}/confirm").json()
    assert conf["status"] == "confirmed"

    # 3. Verify all Heatmap endpoints (incl. Transfer Opportunity & Date Range) isolate Demo #99 & include color statuses
    start_s = (date.today() - timedelta(days=14)).isoformat()
    end_s = date.today().isoformat()
    for metric in ("inventory_stock", "surplus", "shortages", "demand_observed", "demand_predicted", "opportunities"):
        tr = c_buyer.get(
            f"/shops/{b_id}/kirana/transport?days=14&heat_metric={metric}&product_id=1&city=Pune&start_date={start_s}&end_date={end_s}"
        ).json()
        shop_ids_in_map = {f["properties"]["shop_id"] for f in tr["shops_geojson"]["features"]}
        statuses_by_id = {f["properties"]["shop_id"]: f["properties"]["shop_status"] for f in tr["shops_geojson"]["features"]}
        assert 99 not in shop_ids_in_map
        assert b_id in shop_ids_in_map
        assert statuses_by_id[b_id] == "me"
        assert statuses_by_id[d_id] == "surplus"
        assert tr["route_plan"]["plan_id"] == plan["plan_id"]

    # Geocode endpoint returns coordinates with explicit confirmation without modifying DB until saved
    geo = c_buyer.post(f"/shops/{b_id}/kirana/geocode-address", json={"address": "Deccan Gymkhana", "city": "Pune", "pincode": "411004"})
    assert geo.status_code == 200
    geo_j = geo.json()
    assert geo_j["found"] is True and geo_j["requires_confirmation"] is True
    assert geo_j["latitude"] is not None and geo_j["longitude"] is not None

    # 4. Buy Stock: Manual PO does NOT increment stock until received + status counts accurate
    inv_before = c_buyer.get(f"/shops/{b_id}/kirana/inventory").json()["products"][0]
    start_stock = inv_before["total_stock"]

    po = c_buyer.post(
        f"/shops/{b_id}/kirana/purchase-orders",
        json={
            "shop_product_id": sp_b,
            "supplier_name": "Metro Wholesale",
            "quantity": 25,
            "unit_cost": 65,
            "delivery_charge": 50,
            "expected_at": (date.today() + timedelta(days=2)).isoformat(),
            "notes": "Urgent reorder",
            "initial_status": "confirmed",
        },
    )
    assert po.status_code == 201, po.text
    po_id = po.json()["purchase_id"]

    # Stock unchanged before receipt
    inv_mid = c_buyer.get(f"/shops/{b_id}/kirana/inventory").json()["products"][0]
    assert inv_mid["total_stock"] == start_stock

    c_buyer.post(f"/shops/{b_id}/kirana/purchase-orders/{po_id}/status", json={"status": "dispatched"})
    rec = c_buyer.post(f"/shops/{b_id}/kirana/purchase-orders/{po_id}/status", json={"status": "received"})
    assert rec.status_code == 200
    assert rec.json()["status"] == "received"
    assert rec.json()["inventory_updated"] is True

    inv_after = c_buyer.get(f"/shops/{b_id}/kirana/inventory").json()["products"][0]
    assert inv_after["total_stock"] == start_stock + 25

    proc = c_buyer.get(f"/shops/{b_id}/kirana/procurement").json()
    assert proc["status_counts"]["received"] >= 1
    assert any(p["purchase_id"] == po_id for p in proc["purchase_orders"])


def test_phase_enhancements_bulk_partial_po_selective_routing_and_analytics(tmp_path, monkeypatch):
    """Covers Phases 3-7: bulk inventory adjustments, partial PO receipt, order cancel/fail, selective VRP Route B, analytics."""
    db, app = _setup_real_and_demo_network(tmp_path, monkeypatch)
    c_buyer = TestClient(app)
    c_donor = TestClient(app)

    b_id, _ = _register_and_login(
        c_buyer, name="Buyer Alpha", owner="Ravi", city="Pune", lat=18.5204, lon=73.8567,
        products=[{"product_name": "Milk 500ml", "category": "dairy", "unit": "packet", "opening_stock": 10, "purchase_price": 24, "selling_price": 30, "reorder_point": 20, "lead_time_days": 1}],
    )
    d_id, _ = _register_and_login(
        c_donor, name="Donor Beta", owner="Sita", city="Pune", lat=18.5320, lon=73.8720,
        products=[{"product_name": "Milk 500ml", "category": "dairy", "unit": "packet", "opening_stock": 100, "purchase_price": 22, "selling_price": 29, "reorder_point": 15, "lead_time_days": 1}],
    )

    sp_b = c_buyer.get(f"/shops/{b_id}/kirana/inventory").json()["products"][0]["shop_product_id"]

    # 1. Bulk inventory adjustments + negative stock guard + product detail margin/forecast
    bulk_ok = c_buyer.post(
        f"/shops/{b_id}/kirana/inventory/bulk",
        json={"updates": [{"shop_product_id": sp_b, "mode": "add", "quantity": 10, "reason": "Morning shelf top-up"}]},
    )
    assert bulk_ok.status_code == 200 and bulk_ok.json()["updated_count"] == 1
    bulk_bad = c_buyer.post(
        f"/shops/{b_id}/kirana/inventory/bulk",
        json={"updates": [{"shop_product_id": sp_b, "mode": "reduce", "quantity": 999, "reason": "Invalid deduction"}]},
    )
    assert bulk_bad.status_code == 200 and bulk_bad.json()["updated_count"] == 0 and len(bulk_bad.json()["errors"]) == 1

    pd_res = c_buyer.get(f"/shops/{b_id}/kirana/products/{sp_b}").json()
    assert pd_res["product"]["profit_margin_pct"] == 20.0
    assert "forecast_summary" in pd_res

    # 2. Partial PO receipt + damaged/shortage note + duplicate over-receive guard
    po = c_buyer.post(
        f"/shops/{b_id}/kirana/purchase-orders",
        json={
            "shop_product_id": sp_b,
            "supplier_name": "Fresh Dairy",
            "quantity": 20,
            "unit_cost": 24,
            "expected_at": (date.today() + timedelta(days=1)).isoformat(),
            "initial_status": "confirmed",
        },
    ).json()
    po_id = po["purchase_id"]
    p1 = c_buyer.post(
        f"/shops/{b_id}/kirana/purchase-orders/{po_id}/status",
        json={"status": "partially_received", "received_quantity": 12, "damaged_quantity": 1, "delivery_notes": "Batch 1 arrived"},
    )
    assert p1.status_code == 200
    assert p1.json()["status"] == "partially_received"
    assert p1.json()["total_quantity_received"] == 12.0

    inv_mid = c_buyer.get(f"/shops/{b_id}/kirana/inventory").json()["products"][0]
    assert inv_mid["total_stock"] == 32.0  # 10 + 10 + 12

    over_recv = c_buyer.post(
        f"/shops/{b_id}/kirana/purchase-orders/{po_id}/status",
        json={"status": "received", "received_quantity": 10},
    )
    assert over_recv.status_code == 422

    p2 = c_buyer.post(
        f"/shops/{b_id}/kirana/purchase-orders/{po_id}/status",
        json={"status": "received", "received_quantity": 8},
    )
    assert p2.status_code == 200 and p2.json()["status"] == "received"

    # 3. Nearby categories + Selective VRP Route A/B + Pre-Dispatch checklist + Cancel & Fail delivery
    nb = c_buyer.get(f"/shops/{b_id}/kirana/nearby?radius_km=35").json()
    assert len(nb["matches"]) >= 1
    assert "category" in nb["matches"][0]
    cid = nb["matches"][0]["canonical_product_id"]

    req_a = c_buyer.post(
        f"/shops/{b_id}/kirana/nearby/request",
        json={"donor_shop_id": d_id, "canonical_product_id": cid, "quantity": 10, "notes": "Order A"},
    ).json()
    req_b = c_buyer.post(
        f"/shops/{b_id}/kirana/nearby/request",
        json={"donor_shop_id": d_id, "canonical_product_id": cid, "quantity": 8, "notes": "Order B"},
    ).json()
    c_donor.post(f"/shops/{d_id}/kirana/orders/{req_a['transaction_id']}/action", json={"action": "accept", "version": 1})
    c_donor.post(f"/shops/{d_id}/kirana/orders/{req_b['transaction_id']}/action", json={"action": "accept", "version": 1})

    c_donor.post(f"/shops/{d_id}/kirana/vehicles", json={"name": "Kirana Mini Van", "capacity_units": 50})
    opt = c_donor.post(
        f"/shops/{d_id}/kirana/transport/optimize",
        json={"objective": "balanced", "transaction_ids": [req_a["transaction_id"]]},
    ).json()
    assert opt["plan"]["deliveries_count"] == 1
    assert "route_b" in opt["plan"]["comparison"]
    assert opt["plan"]["validation_checklist"]["stock_reserved"] is True

    # Order Detail breakdown + cancel Order B (releases reservation) + dispatch then fail_delivery Order A
    detail = c_donor.get(f"/shops/{d_id}/kirana/orders/{req_a['transaction_id']}").json()
    assert "parties" in detail and "pricing_breakdown" in detail
    can_b = c_donor.post(f"/shops/{d_id}/kirana/orders/{req_b['transaction_id']}/action", json={"action": "cancel", "note": "Customer changed mind"})
    assert can_b.status_code == 200 and can_b.json()["state"] == "cancelled"

    c_donor.post(f"/shops/{d_id}/kirana/orders/{req_a['transaction_id']}/action", json={"action": "dispatch", "version": 1})
    fail_a = c_donor.post(f"/shops/{d_id}/kirana/orders/{req_a['transaction_id']}/action", json={"action": "fail_delivery", "note": "Buyer store closed"})
    assert fail_a.status_code == 200 and fail_a.json()["state"] == "failed"

    # 4. Overview days filter, Predictions forecast_quality/safety_stock, Finances transactions, Analytics 8 domains
    ov = c_buyer.get(f"/shops/{b_id}/kirana/overview?days=14").json()
    assert ov["trend_days"] == 14
    pred = c_buyer.get(f"/shops/{b_id}/kirana/predictions?horizon_days=14&grain=day").json()
    assert "forecast_quality" in pred
    fin = c_buyer.get(f"/shops/{b_id}/kirana/finances?range=30d").json()
    assert "transactions" in fin and "estimated_net_profit_paise" in fin["performance"]
    an = c_buyer.get(f"/shops/{b_id}/kirana/analytics?days=30").json()
    for sec in ("inventory", "products", "demand", "suppliers", "transfers", "logistics", "financial", "expiry_and_wastage"):
        assert sec in an


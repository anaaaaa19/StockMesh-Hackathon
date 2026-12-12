from datetime import date, timedelta
import json
from pathlib import Path

from fastapi.testclient import TestClient

from stockmesh.api.app import create_app
from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.services.analysis import refresh_alerts
from test_inventory_service import make_database


PROHIBITED_ML_TERMS = (
    "random forest",
    "xgboost",
    "moving average",
    "wape",
    "rmse",
    "mae",
    "forecast bias",
)


def _issue_shop_key(client: TestClient, shop_id: int) -> str:
    res = client.post(
        f"/admin/shops/{shop_id}/api-keys",
        headers={"X-Admin-Token": "test-admin-token"},
    )
    assert res.status_code == 200
    return res.json()["api_key"]


def test_centralized_cookie_session_lifecycle_and_restart_persistence(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKMESH_ADMIN_TOKEN", "test-admin-token")
    monkeypatch.setenv("STOCKMESH_SCHEDULER_ENABLED", "false")
    db_file = tmp_path / "restart_session.sqlite"
    db1 = Database(f"sqlite:///{db_file.as_posix()}")
    migrate(db1)
    with db1.transaction() as connection:
        db1.execute(
            connection,
            "INSERT INTO shops (shop_id, name, city, latitude, longitude) VALUES "
            "(1, 'Rajesh Kirana', 'Pune', 18.5204, 73.8567), "
            "(2, 'Kumar Stores', 'Pune', 18.5304, 73.8667)",
        )
        db1.execute(
            connection,
            "INSERT INTO canonical_products (canonical_product_id, standard_name, brand, variant, "
            "package_size, package_unit, category, base_unit) VALUES "
            "(1, 'Basmati Rice 1 kg', 'India Gate', 'Classic', 1, 'kg', 'staples', 'packet')",
        )
        db1.execute(
            connection,
            "INSERT INTO shop_products (shop_product_id, shop_id, canonical_product_id, raw_name, unit, "
            "lead_time_days, reorder_point, selling_price, procurement_cost) VALUES "
            "(11, 1, 1, 'Basmati Rice 1 kg', 'packet', 2, 10, 80, 60), "
            "(21, 2, 1, 'Basmati Rice 1 kg', 'packet', 2, 10, 78, 58)",
        )
        db1.execute(
            connection,
            "INSERT INTO inventory (shop_product_id, current_stock, reserved_stock) VALUES (11, 25, 2), (21, 90, 0)",
        )

    app1 = create_app(db1)
    client1 = TestClient(app1)
    shop1_key = _issue_shop_key(client1, 1)

    # Unauthenticated session check
    assert client1.get("/auth/session").json()["authenticated"] is False

    # Invalid credentials rejected
    bad = client1.post("/auth/session", json={"shop_id": 1, "api_key": "wrong-key"})
    assert bad.status_code == 401

    # Valid login sets HTTP-only cookie and persists owner metadata
    login = client1.post(
        "/auth/session",
        json={
            "shop_id": 1,
            "api_key": shop1_key,
            "owner_name": "Rajesh",
            "contact_phone": "9876543210",
        },
    )
    assert login.status_code == 200
    body = login.json()
    assert body["authenticated"] is True
    assert body["shop"]["owner_name"] == "Rajesh"
    assert "api_key" not in json.dumps(body)
    cookie_header = login.headers.get("set-cookie", "")
    assert "HttpOnly" in cookie_header or "httponly" in cookie_header.lower()
    session_cookie = client1.cookies.get("stockmesh_session")
    assert session_cookie

    # Shop 1 requests work without repeating headers
    assert client1.get("/shops/1/kirana/overview").status_code == 200
    assert client1.get("/shops/1/analytics").status_code == 200

    # Strict cross-shop isolation: Shop 1 session cannot touch Shop 2
    assert client1.get("/shops/2/kirana/overview").status_code == 401
    assert client1.get("/shops/2/analytics").status_code == 401
    assert client1.get("/shops/2/analytics/reports/overview.csv").status_code == 401

    # Simulate backend restart: fresh app + db instance on the same database
    db2 = Database(f"sqlite:///{db_file.as_posix()}")
    app2 = create_app(db2)
    client2 = TestClient(app2)
    client2.cookies.set("stockmesh_session", session_cookie)
    resumed = client2.get("/auth/session")
    assert resumed.status_code == 200
    assert resumed.json()["authenticated"] is True
    assert resumed.json()["shop"]["shop_id"] == 1

    # Logout revokes session server-side even if old token is re-sent
    logout = client2.post("/auth/logout")
    assert logout.status_code == 200
    assert logout.json()["authenticated"] is False

    replay = TestClient(app2)
    replay.cookies.set("stockmesh_session", session_cookie)
    assert replay.get("/auth/session").json()["authenticated"] is False
    assert replay.get("/shops/1/kirana/overview").status_code == 401


def test_kirana_endpoints_workflows_and_clean_ai_terminology(tmp_path, monkeypatch):
    db = make_database(tmp_path)
    monkeypatch.setenv("STOCKMESH_ADMIN_TOKEN", "test-admin-token")
    monkeypatch.setenv("STOCKMESH_SCHEDULER_ENABLED", "false")
    app = create_app(db)
    client = TestClient(app)

    # Add Shop 2 with coordinates, fresh historical sales, and extra stock for nearby matching
    today = date.today()
    with db.transaction() as connection:
        db.execute(connection, "UPDATE shops SET latitude = 18.5204, longitude = 73.8567 WHERE shop_id = 1")
        db.execute(connection, "UPDATE inventory SET current_stock = 3, reserved_stock = 0 WHERE shop_product_id = 11")
        db.execute(
            connection,
            "INSERT INTO shops (shop_id, name, city, latitude, longitude) "
            "VALUES (2, 'Kumar Stores', 'Pune', 18.5310, 73.8640)",
        )
        db.execute(
            connection,
            "INSERT INTO shop_products (shop_product_id, shop_id, canonical_product_id, raw_name, unit, "
            "lead_time_days, reorder_point, selling_price, procurement_cost) "
            "VALUES (21, 2, 1, 'Test Product 1 kg', 'pack', 3, 2, 10, 7)",
        )
        db.execute(
            connection,
            "INSERT INTO inventory (shop_product_id, current_stock, reserved_stock) VALUES (21, 120, 0)",
        )
        for d in range(14):
            day_str = (today - timedelta(days=d)).isoformat()
            db.execute(
                connection,
                "INSERT INTO historical_sales (shop_product_id, sale_date, quantity_sold) VALUES (?, ?, ?)",
                (11, day_str, 6),
            )
            db.execute(
                connection,
                "INSERT INTO historical_sales (shop_product_id, sale_date, quantity_sold) VALUES (?, ?, ?)",
                (21, day_str, 1),
            )
    refresh_alerts(db, 1, horizons=(7,))
    refresh_alerts(db, 2, horizons=(7,))

    shop1_key = _issue_shop_key(client, 1)
    assert client.post("/auth/session", json={"shop_id": 1, "api_key": shop1_key}).status_code == 200

    # Profile update
    prof = client.patch(
        "/shops/1/profile",
        json={"owner_name": "Suresh Kirana", "contact_phone": "9988776655"},
    )
    assert prof.status_code == 200
    assert prof.json()["owner_name"] == "Suresh Kirana"

    # Fetch every Kirana endpoint with cookie session only
    overview = client.get("/shops/1/kirana/overview")
    inventory = client.get("/shops/1/kirana/inventory")
    product_detail = client.get("/shops/1/kirana/products/11")
    predictions = client.get("/shops/1/kirana/predictions?horizon_days=14&grain=day")
    procurement = client.get("/shops/1/kirana/procurement")
    nearby = client.get("/shops/1/kirana/nearby?radius_km=35")
    orders = client.get("/shops/1/kirana/orders")
    finances = client.get("/shops/1/kirana/finances?range=30d")

    for resp in (overview, inventory, product_detail, predictions, procurement, nearby, orders, finances):
        assert resp.status_code == 200
        text_lower = resp.text.lower()
        for bad_term in PROHIBITED_ML_TERMS:
            assert bad_term not in text_lower, f"Unexpected ML term {bad_term!r} exposed in {resp.url}"

    # Verify nearby donor discovery & nearby stock request creation
    matches = nearby.json()["matches"]
    assert any(m["donor_shop_id"] == 2 for m in matches)
    match = next(m for m in matches if m["donor_shop_id"] == 2)
    req = client.post(
        "/shops/1/kirana/nearby/request",
        json={
            "donor_shop_id": 2,
            "canonical_product_id": match["canonical_product_id"],
            "quantity": 5,
        },
    )
    assert req.status_code == 201
    tx_id = req.json()["transaction_id"]

    # Outgoing request appears under Shop 1 Orders & Transfers with detail view
    orders_after = client.get("/shops/1/kirana/orders").json()
    assert any(c["transaction_id"] == tx_id for c in orders_after["outgoing"])
    detail = client.get(f"/shops/1/kirana/orders/{tx_id}")
    assert detail.status_code == 200
    assert detail.json()["transaction_id"] == tx_id


    # Also test Transport & Deliveries + real heatmap endpoint
    transport = client.get("/shops/1/kirana/transport?days=7&heat_metric=transfers")
    assert transport.status_code == 200
    tdata = transport.json()
    assert tdata["routes_geojson"]["type"] == "FeatureCollection"
    assert len(tdata["deliveries"]) >= 1
    assert tdata["heatmap_geojson"]["type"] == "FeatureCollection"
    assert len(tdata["heatmap_geojson"]["features"]) >= 1


def test_new_shop_registration_inventory_crud_suppliers_and_zero_leaflet(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKMESH_ADMIN_TOKEN", "test-admin-token")
    monkeypatch.setenv("STOCKMESH_SCHEDULER_ENABLED", "false")
    db = make_database(tmp_path)
    app = create_app(db)
    client = TestClient(app)

    # Issue existing shop 1 key and verify it stays intact after new shop registration
    existing_key = _issue_shop_key(client, 1)

    sample = client.get("/auth/sample-catalog")
    assert sample.status_code == 200
    assert len(sample.json()["products"]) >= 5

    # Register new shop independently (Step 1..5 API)
    reg = client.post(
        "/auth/register-shop",
        json={
            "owner_name": "Anita Verma",
            "contact_phone": "9811223344",
            "email": "anita@vermakirana.in",
            "shop_name": "Verma Kirana Store",
            "address": "Lane 4, Kothrud",
            "city": "Pune",
            "state": "Maharashtra",
            "pincode": "411038",
            "category": "General Kirana",
            "latitude": 18.5074,
            "longitude": 73.8077,
            "setup_mode": "sample",
        },
    )
    assert reg.status_code == 201
    rdata = reg.json()
    new_shop_id = rdata["shop_id"]
    new_api_key = rdata["api_key"]
    assert new_shop_id > 1
    assert rdata["products_initialized"] == len(sample.json()["products"])
    assert rdata["shop"]["is_synthetic"] is False

    # Existing shop still logs in cleanly with its untouched original API key
    assert client.post("/auth/session", json={"shop_id": 1, "api_key": existing_key}).status_code == 200
    client.post("/auth/logout")

    # Newly registered shop logs in cleanly using the existing Shop ID + API Key login endpoint
    login_new = client.post("/auth/session", json={"shop_id": new_shop_id, "api_key": new_api_key})
    assert login_new.status_code == 200
    assert login_new.json()["shop"]["name"] == "Verma Kirana Store"

    # Add product, edit product, import inventory CSV, add supplier
    added = client.post(
        f"/shops/{new_shop_id}/kirana/products",
        json={
            "product_name": "Kesar Mango Pulp 850 g",
            "category": "canned",
            "unit": "pack",
            "opening_stock": 12,
            "purchase_price": 95,
            "selling_price": 120,
            "reorder_point": 4,
            "expiry_date": "2027-06-30",
        },
    )
    assert added.status_code == 201
    new_sp_id = added.json()["shop_product_id"]

    edited = client.patch(
        f"/shops/{new_shop_id}/kirana/products/{new_sp_id}",
        json={"selling_price": 125, "reorder_point": 6},
    )
    assert edited.status_code == 200

    csv_body = "product_name,category,unit,opening_stock,purchase_price,selling_price,reorder_point\nJaggery Block 1 kg,staples,pack,15,52,65,5\n"
    imported = client.post(
        f"/shops/{new_shop_id}/kirana/inventory/import-csv",
        files={"file": ("catalog.csv", csv_body.encode("utf-8"), "text/csv")},
    )
    assert imported.status_code == 200
    assert imported.json()["inserted"] == 1

    sup = client.post(
        f"/shops/{new_shop_id}/kirana/suppliers",
        json={"name": "Pune Agro Traders", "phone": "9000011111", "city": "Pune", "lead_time_days": 2},
    )
    assert sup.status_code == 200
    sups = client.get(f"/shops/{new_shop_id}/kirana/suppliers").json()["suppliers"]
    assert any(s["name"] == "Pune Agro Traders" for s in sups)


def test_frontend_static_assets_have_no_ml_jargon_or_localstorage_secrets():
    static_dir = Path("src/stockmesh/static")
    for fname in ("dashboard.html", "kirana.js", "kirana_wizard.js", "kirana_transport.js", "maplibre_shared.js"):
        txt = (static_dir / fname).read_text(encoding="utf-8").lower()
        assert "localstorage" not in txt
        assert "sessionstorage" not in txt
        assert "leaflet" not in txt, f"Leaflet reference remained in {fname}"
        for bad_term in PROHIBITED_ML_TERMS:
            assert bad_term not in txt, f"Prohibited ML term {bad_term!r} in {fname}"

    html = (static_dir / "dashboard.html").read_text(encoding="utf-8").lower()
    assert 'href="/dashboard/map"' in html
    net_html = (static_dir / "network-map.html").read_text(encoding="utf-8").lower()
    net_js = (static_dir / "network-map.js").read_text(encoding="utf-8").lower()
    assert "leaflet" not in net_html and "leaflet" not in net_js
    assert "maplibre-gl" in net_html


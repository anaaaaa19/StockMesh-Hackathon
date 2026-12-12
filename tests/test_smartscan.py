"""Comprehensive automated tests for StockMesh SmartScan backend, calibration, and UI assets."""

from __future__ import annotations

import io
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from stockmesh.api.app import create_app
from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.services.smartscan import analyze_product_scan, parse_packaging_text


def _make_png_bytes(width: int = 320, height: int = 240, *, label: str = "PARLE-G") -> bytes:
    img = Image.new("RGB", (width, height), color=(245, 240, 225))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, width - 20, height - 20], outline=(40, 122, 85), width=4)
    draw.text((36, height // 2 - 8), label, fill=(30, 35, 32))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _setup_client(tmp_path, monkeypatch) -> tuple[Database, TestClient, int, int]:
    monkeypatch.setenv("STOCKMESH_ADMIN_TOKEN", "smartscan-admin-token")
    monkeypatch.setenv("STOCKMESH_SCHEDULER_ENABLED", "false")
    db_file = tmp_path / "smartscan_test.sqlite"
    db = Database(f"sqlite:///{db_file.as_posix()}")
    migrate(db)

    client = TestClient(create_app(db))
    shop_ids = []
    for idx, (shop_name, owner) in enumerate([("Om Sai Kirana", "Ramesh"), ("Ganesh Stores", "Suresh")], start=1):
        reg = client.post(
            "/auth/register-shop",
            json={
                "owner_name": owner,
                "contact_phone": f"987654321{idx}",
                "shop_name": shop_name,
                "city": "Pune",
                "latitude": 18.52 + idx * 0.01,
                "longitude": 73.85 + idx * 0.01,
                "setup_mode": "manual",
                "products": [
                    {
                        "product_name": "Tata Salt 1 kg",
                        "category": "staples",
                        "unit": "packet",
                        "opening_stock": 20,
                        "purchase_price": 22,
                        "selling_price": 28,
                        "reorder_point": 5,
                    }
                ],
            },
        )
        assert reg.status_code == 201, reg.text
        shop_ids.append(reg.json()["shop_id"])

    # Login as Shop 1 by default
    reg1 = client.post(
        "/auth/register-shop",
        json={
            "owner_name": "Anita",
            "contact_phone": "9822001122",
            "shop_name": "Shree Laxmi Kirana",
            "city": "Pune",
            "latitude": 18.53,
            "longitude": 73.86,
            "setup_mode": "manual",
            "products": [],
        },
    )
    assert reg1.status_code == 201
    shop1_creds = reg1.json()
    login = client.post(
        "/auth/session",
        json={"shop_id": shop1_creds["shop_id"], "api_key": shop1_creds["api_key"]},
    )
    assert login.status_code == 200, login.text
    return db, client, shop1_creds["shop_id"], shop_ids[1]


def test_smartscan_status_and_image_validation(tmp_path, monkeypatch):
    _, client, shop_id, _ = _setup_client(tmp_path, monkeypatch)

    g_status = client.get("/api/smartscan/status")
    assert g_status.status_code == 200
    assert g_status.json()["vision_runtime"]["status"] in {"not_configured", "ready", "runtime_missing"}
    assert g_status.json()["max_image_mb"] == 10

    s_status = client.get(f"/shops/{shop_id}/kirana/smartscan/status")
    assert s_status.status_code == 200
    assert s_status.json()["shop_id"] == shop_id

    # Corrupted bytes must fail cleanly with 400
    bad_img = client.post(
        f"/shops/{shop_id}/kirana/smartscan/analyze",
        files={"file": ("broken.png", b"not-a-valid-image", "image/png")},
    )
    assert bad_img.status_code == 400

    # No inputs at all must fail cleanly with 400
    empty_req = client.post(f"/shops/{shop_id}/kirana/smartscan/analyze")
    assert empty_req.status_code == 400


def test_smartscan_context_validated_mrp_and_packaging_parser():
    # Numbers without MRP/currency context (e.g. years or "100% pure") must NOT be misclassified as MRP
    tricky = parse_packaging_text(
        "Manufactured 2026 | 100% Pure Cold Pressed Sunflower Oil 1 L | Best Before Dec 2027"
    )
    assert tricky["mrp"] is None
    assert tricky["package_size"] == 1.0
    assert tricky["package_unit"] == "l"
    assert tricky["category_hint"] == "oil"
    assert tricky["expiry_date"] == "2027-12-31"

    # Explicit MRP context extracts exact price, pack size, batch, and expiry
    clear = parse_packaging_text(
        "Parle-G Gold Biscuits 250 gm | M.R.P. Rs. 25.00 (Incl of all taxes) | Batch No PG-19 | EXP 10/2027"
    )
    assert clear["mrp"] == 25.0
    assert clear["mrp_confidence"] == "HIGH"
    assert clear["package_size"] == 250.0
    assert clear["package_unit"] == "g"
    assert clear["category_hint"] == "biscuits"
    assert clear["batch_number"] == "PG-19"
    assert clear["expiry_date"] == "2027-10-31"


def test_smartscan_barcode_confirm_duplicate_idempotency_and_privacy(tmp_path, monkeypatch):
    db, client, shop1_id, shop2_id = _setup_client(tmp_path, monkeypatch)
    png = _make_png_bytes(label="PARLE-G 250g MRP Rs. 25")

    # Scan packaging image + label text -> MEDIUM confidence, unconfirmed brand initially
    scan_res = client.post(
        f"/shops/{shop1_id}/kirana/smartscan/analyze",
        files={"file": ("packet.png", png, "image/png")},
        data={"ocr_text_hint": "Glucose Biscuits 250g MRP Rs. 25 EXP 11/2027"},
    )
    assert scan_res.status_code == 200, scan_res.text
    payload = scan_res.json()
    assert payload["confidence_tier"] == "MEDIUM"
    assert payload["suggested_product"]["category"] == "biscuits"
    assert payload["suggested_product"]["mrp"] == 25.0
    assert payload["suggested_product"]["expiry_date"] == "2027-11-30"
    assert payload["duplicate_found"] is False

    # Confirm & persist new SKU with barcode into Shop 1 inventory
    confirm = client.post(
        f"/shops/{shop1_id}/kirana/smartscan/confirm",
        json={
            "mode": "create_new",
            "product_name": "Parle-G Biscuits 250g",
            "category": "biscuits",
            "brand": "Parle",
            "variant": "Original",
            "unit": "packet",
            "package_size": 250,
            "package_unit": "g",
            "barcode": "8901063152106",
            "quantity": 12,
            "purchase_price": 20,
            "selling_price": 25,
            "reorder_point": 5,
            "expiry_date": "2027-11-30",
        },
    )
    assert confirm.status_code == 200, confirm.text
    created_data = confirm.json()
    assert created_data["action"] == "created_new"
    assert created_data["current_stock"] == 12.0

    # Verify inventory view shows new item
    inv = client.get(f"/shops/{shop1_id}/kirana/inventory")
    assert inv.status_code == 200
    assert any(p["product_name"] == "Parle-G Biscuits 250g" and p["stock_available"] == 12 for p in inv.json()["products"])

    # Re-scan same barcode on Shop 1 -> HIGH certainty duplicate detected!
    rescan = client.post(
        f"/shops/{shop1_id}/kirana/smartscan/analyze",
        data={"barcode": "8901063152106"},
    )
    assert rescan.status_code == 200
    rp = rescan.json()
    assert rp["confidence_tier"] == "HIGH"
    assert rp["duplicate_found"] is True
    assert rp["existing_product"]["shop_product_id"] == created_data["shop_product_id"]
    assert rp["existing_product"]["available_stock"] == 12.0

    # Creating a duplicate SKU with mode=create_new must fail with 409 Conflict
    dup_block = client.post(
        f"/shops/{shop1_id}/kirana/smartscan/confirm",
        json={
            "mode": "create_new",
            "product_name": "Duplicate Parle-G",
            "barcode": "8901063152106",
            "quantity": 5,
            "selling_price": 25,
        },
    )
    assert dup_block.status_code == 409

    # Updating stock using mode=add_to_existing is atomic and idempotent
    add_stock = client.post(
        f"/shops/{shop1_id}/kirana/smartscan/confirm",
        json={
            "mode": "add_to_existing",
            "existing_shop_product_id": created_data["shop_product_id"],
            "quantity": 8,
            "expiry_date": "2027-12-31",
            "idempotency_key": "ss-idem-key-1",
        },
    )
    assert add_stock.status_code == 200, add_stock.text
    assert add_stock.json()["action"] == "updated_existing"
    assert add_stock.json()["current_stock"] == 20.0

    # Exact replay of idempotency_key must NOT double-increment
    replay = client.post(
        f"/shops/{shop1_id}/kirana/smartscan/confirm",
        json={
            "mode": "add_to_existing",
            "existing_shop_product_id": created_data["shop_product_id"],
            "quantity": 8,
            "expiry_date": "2027-12-31",
            "idempotency_key": "ss-idem-key-1",
        },
    )
    assert replay.status_code == 200
    assert replay.json()["current_stock"] == 20.0

    # Shared canonical lookup on Shop 2 resolves canonical info WITHOUT leaking Shop 1's prices!
    peer_scan = analyze_product_scan(db, shop2_id, barcode="8901063152106")
    assert peer_scan["confidence_tier"] == "HIGH"
    assert peer_scan["duplicate_found"] is False
    assert peer_scan["suggested_product"]["product_name"] == "Parle-G Biscuits 250g"
    assert peer_scan["suggested_product"]["selling_price"] is None
    assert peer_scan["suggested_product"]["purchase_price"] is None


def test_smartscan_low_confidence_unbranded_registration_and_feedback(tmp_path, monkeypatch):
    db, client, shop1_id, _ = _setup_client(tmp_path, monkeypatch)
    blank = _make_png_bytes(width=120, height=120, label="")

    low_res = client.post(
        f"/shops/{shop1_id}/kirana/smartscan/analyze",
        files={"file": ("blank.png", blank, "image/png")},
    )
    assert low_res.status_code == 200
    data = low_res.json()
    assert data["confidence_tier"] == "LOW"
    assert data["suggested_product"]["brand"] == ""
    assert data["suggested_product"]["brand_status"] == "awaiting_confirmation"
    # Honest low-resolution warning
    assert any("resolution" in w.lower() for w in data["image_info"]["warnings"])

    # Unbranded item saves cleanly without requiring a brand
    save_unbranded = client.post(
        f"/shops/{shop1_id}/kirana/smartscan/confirm",
        json={
            "mode": "create_new",
            "product_name": "Loose Organic Jaggery",
            "category": "staples",
            "brand": None,
            "unit": "kg",
            "quantity": 15,
            "purchase_price": 52,
            "selling_price": 68,
            "reorder_point": 4,
        },
    )
    assert save_unbranded.status_code == 200, save_unbranded.text
    assert save_unbranded.json()["current_stock"] == 15.0

    # Submit correction feedback -> stored in smartscan_feedback table
    fb = client.post(
        f"/shops/{shop1_id}/kirana/smartscan/feedback",
        json={
            "suggested_category": "general",
            "suggested_product": "",
            "corrected_category": "staples",
            "corrected_product": "Loose Organic Jaggery",
            "is_correct": False,
            "confidence_tier": "LOW",
            "detection_method": "manual_input_required",
        },
    )
    assert fb.status_code == 200, fb.text
    assert fb.json()["saved"] is True
    assert fb.json()["total_feedback"] == 1

    with db.connect() as conn:
        row = db.execute(conn, "SELECT corrected_product, is_correct FROM smartscan_feedback").fetchone()
        assert row["corrected_product"] == "Loose Organic Jaggery"
        assert int(row["is_correct"]) == 0


def test_smartscan_pluggable_multi_object_detector_and_calibration(tmp_path, monkeypatch):
    db, _, shop1_id, _ = _setup_client(tmp_path, monkeypatch)
    png = _make_png_bytes(width=400, height=300, label="SHELF ITEMS")

    def fake_multi_detector(_image_bytes: bytes) -> dict:
        return {
            "status": "ok",
            "detections": [
                {"index": 0, "label": "biscuits", "category": "biscuits", "confidence": 0.81, "bbox_norm": [0.05, 0.1, 0.45, 0.85]},
                {"index": 1, "label": "beverages", "category": "beverages", "confidence": 0.67, "bbox_norm": [0.52, 0.12, 0.94, 0.88]},
            ],
        }

    res = analyze_product_scan(db, shop1_id, image_bytes=png, detector=fake_multi_detector)
    assert res["vision"]["multi_object_detected"] is True
    assert len(res["vision"]["detections"]) == 2
    assert res["confidence_tier"] == "MEDIUM"
    # Even with 0.81 class score, brand must never be fabricated without catalog confirmation
    assert res["suggested_product"]["brand"] == ""
    assert res["suggested_product"]["brand_status"] == "awaiting_confirmation"


def test_smartscan_static_js_has_no_jargon_or_localstorage():
    js_path = Path("src/stockmesh/static/kirana_smartscan.js")
    text = js_path.read_text(encoding="utf-8").lower()
    for forbidden in ("localstorage", "sessionstorage", "yolo", "xgboost", "random forest", "tensor"):
        assert forbidden not in text, f"Unexpected forbidden term {forbidden!r} in kirana_smartscan.js"

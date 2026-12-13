"""Phase 7 end-to-end visual AI tests on real grocery photos, OCR images, barcodes, multi-item scenes, and edge cases."""

from __future__ import annotations

import io
import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from stockmesh.api.app import create_app
from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.vision.runtime import get_vision_runtime

SPLITS_PATH = Path("datasets") / "smartscan" / "splits.json"
MODEL_ONNX_PATH = Path("artifacts") / "models" / "smartscan_classifier.onnx"
DETECTOR_WEIGHTS_PATH = Path("artifacts") / "models" / "smartscan_detector" / "model.safetensors"


def _require_installed_models():
    if not MODEL_ONNX_PATH.is_file() or not DETECTOR_WEIGHTS_PATH.is_file():
        pytest.skip("SmartScan visual weights not installed in workspace")


def _encode_ean13_png(digits12: str = "890106315210") -> tuple[str, bytes]:
    """Render a crisp valid EAN-13 barcode image using standard EAN-13 parity/module widths."""
    # Check digit
    odd = sum(int(digits12[i]) for i in range(0, 12, 2))
    even = sum(int(digits12[i]) for i in range(1, 12, 2))
    check = (10 - ((odd + 3 * even) % 10)) % 10
    full = digits12 + str(check)

    L = {
        "0": "0001101", "1": "0011001", "2": "0010011", "3": "0111101", "4": "0100011",
        "5": "0110001", "6": "0101111", "7": "0111011", "8": "0110111", "9": "0001011",
    }
    G = {k: "".join("1" if c == "0" else "0" for c in v[::-1]) for k, v in L.items()}
    R = {k: "".join("1" if c == "0" else "0" for c in v) for k, v in L.items()}
    FIRST = {
        "0": "LLLLLL", "1": "LLGLGG", "2": "LLGGLG", "3": "LLGGGL", "4": "LGLLGG",
        "5": "LGGLLG", "6": "LGGGLL", "7": "LGLGLG", "8": "LGLGGL", "9": "LGGLGL",
    }

    pattern = FIRST[full[0]]
    bits = ["101"]
    for i in range(1, 7):
        bits.append((L if pattern[i - 1] == "L" else G)[full[i]])
    bits.append("01010")
    for i in range(7, 13):
        bits.append(R[full[i]])
    bits.append("101")
    code = "".join(bits)

    scale = 4
    margin = 36
    w = len(code) * scale + margin * 2
    h = 180
    img = Image.new("RGB", (w, h), "white")
    draw = ImageDraw.Draw(img)
    for idx, bit in enumerate(code):
        if bit == "1":
            x = margin + idx * scale
            draw.rectangle([x, 24, x + scale - 1, h - 24], fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return full, buf.getvalue()


def _setup_live_client(tmp_path, monkeypatch) -> tuple[TestClient, int]:
    monkeypatch.setenv("STOCKMESH_ADMIN_TOKEN", "visual-ai-test-token")
    monkeypatch.setenv("STOCKMESH_SCHEDULER_ENABLED", "false")
    db = Database(f"sqlite:///{(tmp_path / 'smartscan_visual.sqlite').as_posix()}")
    migrate(db)
    client = TestClient(create_app(db))
    reg = client.post(
        "/auth/register-shop",
        json={
            "owner_name": "Kiran Patel",
            "contact_phone": "9811223344",
            "shop_name": "Patel Kirana Mart",
            "city": "Pune",
            "latitude": 18.52,
            "longitude": 73.85,
            "setup_mode": "manual",
            "products": [],
        },
    )
    assert reg.status_code == 201, reg.text
    creds = reg.json()
    login = client.post(
        "/auth/session",
        json={"shop_id": creds["shop_id"], "api_key": creds["api_key"]},
    )
    assert login.status_code == 200
    return client, creds["shop_id"]


def test_real_visual_models_loaded_and_status_ready(tmp_path, monkeypatch):
    _require_installed_models()
    client, shop_id = _setup_live_client(tmp_path, monkeypatch)

    status = client.get("/api/smartscan/status")
    assert status.status_code == 200
    body = status.json()
    assert body["visual_ai_available"] is True
    assert body["vision_runtime"]["status"] == "ready"
    assert body["vision_runtime"]["detector"]["ready"] is True
    assert body["vision_runtime"]["classifier"]["ready"] is True
    assert body["vision_runtime"]["classifier"]["num_classes"] >= 20
    assert body["ocr_runtime"]["backend_ocr_installed"] is True
    assert body["barcode_runtime"]["backend_decoder_ready"] is True
    assert "optional" not in body["vision_runtime"]["message"].lower()

    shop_status = client.get(f"/shops/{shop_id}/kirana/smartscan/status")
    assert shop_status.status_code == 200
    assert shop_status.json()["visual_ai_available"] is True


def test_real_grocery_images_detection_classification_and_multi_object(tmp_path, monkeypatch):
    _require_installed_models()
    if not SPLITS_PATH.is_file():
        pytest.skip("Prepared dataset splits.json missing")
    manifest = json.loads(SPLITS_PATH.read_text(encoding="utf-8"))
    test_items = manifest["splits"]["test"]

    # Pick distinct held-out real grocery photos from test split
    samples_by_cls = {}
    wanted = {"Milk", "Juice", "Yoghurt", "Apple", "Orange", "Tomato", "Potato", "Onion", "MILK", "OIL", "CHIPS"}
    for row in test_items:
        if row["label"] in wanted and row["label"] not in samples_by_cls:
            samples_by_cls[row["label"]] = Path(row["path"])
    if len(samples_by_cls) < 3:
        for row in test_items:
            if row["label"] not in samples_by_cls:
                samples_by_cls[row["label"]] = Path(row["path"])
            if len(samples_by_cls) >= 4:
                break
    assert len(samples_by_cls) >= 3

    client, shop_id = _setup_live_client(tmp_path, monkeypatch)

    # 1. Single real grocery packaging photo inference via /api/smartscan/classify & /detect
    pkg_key = next((k for k in ("Milk", "Juice", "Yoghurt", "MILK", "OIL") if k in samples_by_cls), next(iter(samples_by_cls)))
    pkg_bytes = samples_by_cls[pkg_key].read_bytes()
    det_res = client.post(
        "/api/smartscan/detect",
        files={"file": ("product.jpg", pkg_bytes, "image/jpeg")},
        data={"score_threshold": "0.35"},
    )
    assert det_res.status_code == 200, det_res.text
    assert det_res.json()["status"] == "ok"

    clf_res = client.post(
        "/api/smartscan/classify",
        files={"file": ("product.jpg", pkg_bytes, "image/jpeg")},
    )
    assert clf_res.status_code == 200, clf_res.text
    top5 = clf_res.json()["top5_predictions"]
    assert len(top5) == 5
    assert pkg_key in [p["raw_class"] for p in top5]

    # 2. Composite multi-product scene (two distinct real items placed clearly on white counter)
    keys = list(samples_by_cls.keys())
    p1 = Image.open(samples_by_cls[keys[0]]).convert("RGB").resize((240, 240))
    p2 = Image.open(samples_by_cls[keys[1]]).convert("RGB").resize((240, 240))
    scene = Image.new("RGB", (680, 360), (242, 242, 238))
    scene.paste(p1, (55, 60))
    scene.paste(p2, (385, 60))
    buf = io.BytesIO()
    scene.save(buf, format="JPEG", quality=92)
    multi = client.post(
        "/api/smartscan/detect",
        files={"file": ("shelf.jpg", buf.getvalue(), "image/jpeg")},
        data={"score_threshold": "0.35"},
    )
    assert multi.status_code == 200, multi.text
    assert multi.json()["count"] >= 2
    for box in multi.json()["detections"]:
        assert len(box["bbox_norm"]) == 4
        assert box["classification_confidence"] > 0.0

    # 3. Unknown brand product scan keeps brand honest ('Not confirmed') and saves after confirmation
    scan_res = client.post(
        f"/shops/{shop_id}/kirana/smartscan/analyze",
        files={"file": ("milk_packet.jpg", samples_by_cls[pkg_key].read_bytes(), "image/jpeg")},
    )
    assert scan_res.status_code == 200, scan_res.text
    scan_json = scan_res.json()
    assert scan_json["confidence_tier"] in {"MEDIUM", "HIGH"}
    assert scan_json["suggested_product"]["brand"] == ""
    assert scan_json["suggested_product"]["brand_status"] == "not_confirmed"

    # Confirm via /api/smartscan/confirm & verify DB inventory updated
    confirm = client.post(
        "/api/smartscan/confirm",
        json={
            "mode": "create_new",
            "product_name": "Fresh Toned Milk 500ml",
            "category": scan_json["suggested_product"]["category"],
            "brand": "Mother Dairy",
            "unit": "packet",
            "quantity": 18,
            "purchase_price": 24,
            "selling_price": 28,
        },
    )
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()["current_stock"] == 18.0
    inv = client.get(f"/shops/{shop_id}/kirana/inventory")
    assert any(p["product_name"] == "Fresh Toned Milk 500ml" and p["stock_available"] == 18 for p in inv.json()["products"])


def test_real_ocr_and_barcode_decoding_from_images(tmp_path, monkeypatch):
    _require_installed_models()
    client, shop_id = _setup_live_client(tmp_path, monkeypatch)

    # 1. Image with crisp visible packaging text (NO ocr_text_hint passed!)
    pkg = Image.new("RGB", (620, 320), color=(252, 248, 232))
    d = ImageDraw.Draw(pkg)
    font = ImageFont.load_default(size=28)
    d.text((36, 40), "GOLD BISCUITS", fill=(20, 20, 20), font=font)
    d.text((36, 105), "Net Wt 250g MRP Rs. 25", fill=(20, 20, 20), font=font)
    d.text((36, 175), "EXP 10/2027", fill=(20, 20, 20), font=font)
    pkg_buf = io.BytesIO()
    pkg.save(pkg_buf, format="PNG")

    ocr_res = client.post(
        "/api/smartscan/ocr",
        files={"file": ("label.png", pkg_buf.getvalue(), "image/png")},
    )
    assert ocr_res.status_code == 200, ocr_res.text
    ocr_json = ocr_res.json()
    assert ocr_json["status"] == "ok"
    assert len(ocr_json["lines"]) >= 1
    assert ocr_json["parsed"]["mrp"] == 25.0
    assert ocr_json["parsed"]["package_size"] == 250.0
    assert ocr_json["parsed"]["package_unit"] == "g"

    # 2. Image with real scannable EAN-13 barcode -> decoded server-side via ZXing-C++
    ean13, bc_png = _encode_ean13_png("890149110183")
    bc_res = client.post(
        "/api/smartscan/barcode",
        files={"file": ("barcode.png", bc_png, "image/png")},
    )
    assert bc_res.status_code == 200, bc_res.text
    assert bc_res.json()["status"] == "detected"
    assert bc_res.json()["primary_barcode"] == ean13


def test_blank_and_blurry_dark_images_handled_safely(tmp_path, monkeypatch):
    _require_installed_models()
    client, shop_id = _setup_live_client(tmp_path, monkeypatch)

    # 1. Blank uniform image -> no fabricated detections or brand
    blank = Image.new("RGB", (400, 300), color=(235, 235, 235))
    b_buf = io.BytesIO()
    blank.save(b_buf, format="PNG")
    res_blank = client.post(
        f"/shops/{shop_id}/kirana/smartscan/analyze",
        files={"file": ("wall.png", b_buf.getvalue(), "image/png")},
    )
    assert res_blank.status_code == 200
    rj = res_blank.json()
    assert rj["no_product_detected"] is True
    assert rj["confidence_tier"] == "LOW"
    assert rj["suggested_product"]["brand"] == ""

    # 2. Dark + blurry image -> honest brightness and blur warnings
    dark = Image.new("RGB", (400, 300), color=(18, 18, 18)).filter(ImageFilter.GaussianBlur(radius=4))
    d_buf = io.BytesIO()
    dark.save(d_buf, format="PNG")
    res_dark = client.post(
        f"/shops/{shop_id}/kirana/smartscan/analyze",
        files={"file": ("dark.png", d_buf.getvalue(), "image/png")},
    )
    assert res_dark.status_code == 200
    warnings_txt = " ".join(res_dark.json()["image_info"]["warnings"]).lower()
    assert "dim" in warnings_txt
    assert "blurry" in warnings_txt

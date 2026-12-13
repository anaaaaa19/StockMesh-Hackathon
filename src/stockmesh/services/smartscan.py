"""StockMesh SmartScan: Kirana-friendly packaging analysis and duplicate-safe registration.

Designed with an Apache-2.0 / MIT-compatible architecture:
- Validates camera/uploaded packaging images with Pillow + NumPy.
- Reads barcode inputs (from browser BarcodeDetector, manual entry, or image text).
- Parses Indian kirana packaging text (context-validated MRP, net weight, expiry, category).
- Supports an optional ONNXRuntime object detector cleanly when configured (no AGPL deps).
- Uses strict 3-tier uncertainty (HIGH / MEDIUM / LOW) and never guesses unverified brands.
"""

from __future__ import annotations

import calendar
from datetime import date
from decimal import Decimal
import hashlib
import io
import os
from pathlib import Path
import re
from typing import Any, Callable

import numpy as np
from PIL import Image, ImageStat, UnidentifiedImageError
from rapidfuzz import fuzz

from stockmesh.services.analysis import refresh_alerts
from stockmesh.services.inventory import IdempotencyConflict, InventoryNotFound, apply_inventory_operation
from stockmesh.services.kirana_extensions import add_kirana_product, update_kirana_product
from stockmesh.vision.runtime import get_vision_runtime
from stockmesh.vision.taxonomy import map_class_to_kirana

MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB
ALLOWED_IMAGE_FORMATS = {"PNG", "JPEG", "WEBP", "BMP", "GIF", "MPO"}

DEFAULT_ONNX_MODEL_PATH = Path("artifacts") / "models" / "smartscan.onnx"
DEFAULT_KIRANA_CLASSES = [
    "biscuits",
    "dairy",
    "edible_oil",
    "staples",
    "beverages",
    "snacks",
    "personal_care",
    "household",
    "spices",
    "instant_food",
    "chocolates",
    "packaged_food",
]

_UNIT_MAP = {
    "g": "g",
    "gm": "g",
    "gms": "g",
    "gram": "g",
    "grams": "g",
    "kg": "kg",
    "kgs": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "ml": "ml",
    "l": "l",
    "ltr": "l",
    "ltrs": "l",
    "litre": "l",
    "litres": "l",
    "liter": "l",
    "liters": "l",
    "pc": "pcs",
    "pcs": "pcs",
    "piece": "pcs",
    "pieces": "pcs",
    "pack": "packet",
    "packs": "packet",
    "packet": "packet",
    "packets": "packet",
    "pouch": "pouch",
    "bottle": "bottle",
    "bottles": "bottle",
    "tin": "tin",
    "bar": "bar",
    "bars": "bar",
    "jar": "jar",
    "box": "box",
    "sachet": "sachet",
}

_CATEGORY_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("biscuits", ("biscuit", "biscuits", "cookie", "cookies", "rusk", "crackers", "marie", "glucose", "bourbon", "oreo", "parle")),
    ("dairy", ("milk", "curd", "dahi", "paneer", "butter", "cheese", "ghee", "lassi", "buttermilk", "amul", "mother dairy")),
    ("oil", ("cooking oil", "sunflower oil", "mustard oil", "groundnut oil", "refined oil", "fortune", "saffola", "oil")),
    ("staples", ("atta", "wheat flour", "flour", "rice", "basmati", "dal", "lentil", "toor", "moong", "chana", "sugar", "salt", "besan", "maida", "poha", "suji")),
    ("beverages", ("tea", "chai", "coffee", "juice", "cola", "soda", "drink", "water", "bournvita", "horlicks", "nescafe", "tata tea")),
    ("snacks", ("chips", "namkeen", "bhujia", "mixture", "wafer", "nachos", "popcorn", "kurkure", "lays", "haldiram")),
    ("instant_food", ("noodles", "pasta", "vermicelli", "maggi", "yippee", "soup", "oats", "cornflakes", "ketchup", "sauce", "jam")),
    ("spices", ("masala", "turmeric", "haldi", "chilli", "mirch", "coriander", "dhania", "cumin", "jeera", "garam masala", "spice", "everest", "mdh")),
    ("personal_care", ("soap", "shampoo", "toothpaste", "toothbrush", "hair oil", "cream", "lotion", "face wash", "deodorant", "dettol", "lifebuoy", "colgate")),
    ("household", ("detergent", "washing powder", "dishwash", "cleaner", "phenyl", "floor cleaner", "mosquito", "agarbatti", "matchbox", "surf", "vim", "harpic")),
    ("chocolates", ("chocolate", "candy", "toffee", "dairy milk", "kitkat", "munch", "perk")),
]

_MRP_REGEX = re.compile(
    r"(?:m\.?\s*r\.?\s*p\.?|max(?:imum)?\s*retail\s*price|₹|rs\.?|inr)\s*(?:\([^)]{0,24}\))?\s*[:=\-]?\s*(?:₹|rs\.?|inr)?\s*[:=\-]?\s*(\d{1,5}(?:\.\d{1,2})?)",
    re.IGNORECASE,
)
_SIZE_REGEX = re.compile(
    r"(?:net\s*(?:wt\.?|weight|vol\.?|volume|qty\.?)?\s*[:=\-]?\s*)?(\d+(?:\.\d+)?)\s*(kg|kgs|g|gm|gms|grams|gram|ml|l|ltr|ltrs|litre|litres|liter|liters|pcs|pc|pack|packs|packet|packets|pouch|bottle|bottles)\b",
    re.IGNORECASE,
)
_EXPIRY_LINE_REGEX = re.compile(
    r"(?:exp(?:iry)?(?:\s*date)?|best\s*before|use\s*by)\s*[:=\-]?\s*([A-Za-z0-9/\-.\s]{4,24})",
    re.IGNORECASE,
)
_BATCH_REGEX = re.compile(
    r"(?:batch\s*(?:no\.?|#)?|b\.?\s*no\.?|lot\s*(?:no\.?)?)\s*[:=\-]?\s*([A-Za-z0-9\-/]{2,24})",
    re.IGNORECASE,
)
_BARCODE_INLINE_REGEX = re.compile(r"\b(\d{8}|\d{12,14})\b")

_MONTH_NAMES = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}


class SmartScanError(Exception):
    """Base exception for SmartScan operations."""


class SmartScanValidationError(SmartScanError):
    """Raised when uploaded media or product fields fail validation."""


class SmartScanConflictError(SmartScanError):
    """Raised when attempting to register a duplicate barcode instead of updating."""

    def __init__(self, message: str, existing_product: dict[str, Any]):
        super().__init__(message)
        self.existing_product = existing_product


def _resolve_onnx_model_path() -> Path:
    configured = os.environ.get("STOCKMESH_SMARTSCAN_MODEL_PATH", "").strip()
    if configured:
        return Path(configured)
    return DEFAULT_ONNX_MODEL_PATH


def get_smartscan_status() -> dict[str, Any]:
    """Return actual model load state, versions, device, OCR, and barcode capabilities."""
    status = get_vision_runtime().get_status()
    status["max_image_mb"] = MAX_IMAGE_BYTES // (1024 * 1024)
    status["allowed_formats"] = sorted(ALLOWED_IMAGE_FORMATS)
    return status


def _validate_and_inspect_image(image_bytes: bytes) -> dict[str, Any]:
    if not image_bytes:
        raise SmartScanValidationError("Uploaded image file is empty.")
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise SmartScanValidationError(
            f"Image exceeds {MAX_IMAGE_BYTES // (1024 * 1024)} MB limit. Please capture or upload a smaller photo."
        )
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            fmt = (img.format or "").upper()
            if fmt not in ALLOWED_IMAGE_FORMATS:
                raise SmartScanValidationError(
                    f"Unsupported image format ({fmt or 'unknown'}). Use PNG, JPEG, or WebP."
                )
            rgb = img.convert("RGB")
            width, height = rgb.size
            if width < 16 or height < 16:
                raise SmartScanValidationError("Image is too small to inspect.")
            gray = rgb.convert("L")
            mean_brightness = float(ImageStat.Stat(gray).mean[0])
            std_contrast = float(ImageStat.Stat(gray).stddev[0])
            arr = np.asarray(gray.resize((min(width, 320), min(height, 320))), dtype=np.float32)
            # Lightweight edge variance proxy for blur guidance
            if arr.shape[0] > 4 and arr.shape[1] > 4:
                dx = np.abs(np.diff(arr, axis=1))[:-1, :]
                dy = np.abs(np.diff(arr, axis=0))[:, :-1]
                sharpness = float(np.mean(dx + dy))
            else:
                sharpness = 20.0
    except SmartScanValidationError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise SmartScanValidationError("Could not read image file. Please capture or choose a valid photo.") from exc

    warnings: list[str] = []
    if width < 220 or height < 220:
        warnings.append("Photo resolution is low; move closer or use clear lighting if packaging text is hard to read.")
    if mean_brightness < 45:
        warnings.append("Photo appears dim; brighter lighting improves packaging reading.")
    elif mean_brightness > 235:
        warnings.append("Photo appears overexposed / glare-heavy; tilting the packet can reduce glare.")
    if sharpness < 4.0 and width >= 120:
        warnings.append("Photo looks slightly blurry; hold steady or retake for sharper details.")

    return {
        "format": fmt,
        "width": width,
        "height": height,
        "mean_brightness": round(mean_brightness, 1),
        "std_contrast": round(std_contrast, 1),
        "sharpness_score": round(sharpness, 2),
        "warnings": warnings,
    }


def _extract_ocr_lines_backend(image_bytes: bytes, crops_norm: list[list[float]] | None = None) -> dict[str, Any]:
    """Extract packaging text using loaded RapidOCR ONNX runtime."""
    return get_vision_runtime().extract_ocr(image_bytes, crops_norm=crops_norm)


def _parse_date_candidate(text: str) -> str | None:
    cleaned = text.strip()
    if not cleaned:
        return None
    # ISO YYYY-MM-DD
    m = re.search(r"\b(20\d{2})[/\-.](\d{1,2})[/\-.](\d{1,2})\b", cleaned)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            try:
                return date(y, mo, d).isoformat()
            except ValueError:
                return None
    # DD/MM/YYYY or DD-MM-YYYY
    m = re.search(r"\b(\d{1,2})[/\-.](\d{1,2})[/\-.](20\d{2})\b", cleaned)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            try:
                return date(y, mo, d).isoformat()
            except ValueError:
                return None
    # MM/YYYY -> last day of that month
    m = re.search(r"\b(\d{1,2})[/\-.](20\d{2})\b", cleaned)
    if m:
        mo, y = int(m.group(1)), int(m.group(2))
        if 1 <= mo <= 12:
            last_day = calendar.monthrange(y, mo)[1]
            return date(y, mo, last_day).isoformat()
    # MMM YYYY e.g. Dec 2027
    m = re.search(r"\b([A-Za-z]{3,9})[\s,\-]+(20\d{2})\b", cleaned)
    if m:
        mo = _MONTH_NAMES.get(m.group(1).lower())
        y = int(m.group(2))
        if mo:
            last_day = calendar.monthrange(y, mo)[1]
            return date(y, mo, last_day).isoformat()
    return None


def parse_packaging_text(raw_text: str | None) -> dict[str, Any]:
    """Parse structured kirana packaging clues from raw OCR / label text without guessing unverified fields."""
    text = (raw_text or "").strip()
    if not text:
        return {
            "raw_text": "",
            "mrp": None,
            "mrp_confidence": "NONE",
            "package_size": None,
            "package_unit": None,
            "expiry_date": None,
            "batch_number": None,
            "inline_barcode": None,
            "category_hint": None,
            "matched_keywords": [],
            "extracted_summary": [],
        }

    # Context-validated MRP: NEVER pick bare numbers like years ("2026") or nutrition numbers ("100").
    mrp_val: float | None = None
    mrp_confidence = "NONE"
    for match in _MRP_REGEX.finditer(text):
        # Ignore matches immediately preceded by date/batch markers inside weird strings
        prefix_window = text[max(0, match.start() - 18) : match.start()].lower()
        if any(tok in prefix_window for tok in ("exp", "mfg", "pkd", "batch", "pin", "fssai", "helpline")):
            continue
        try:
            candidate = float(match.group(1))
        except ValueError:
            continue
        if 1.0 <= candidate <= 100000.0:
            mrp_val = round(candidate, 2)
            label_norm = re.sub(r"[\s.]+", "", match.group(0).lower())
            mrp_confidence = "HIGH" if ("mrp" in label_norm or "retailprice" in label_norm) else "MEDIUM"
            break

    # Package size & unit
    package_size: float | None = None
    package_unit: str | None = None
    size_match = _SIZE_REGEX.search(text)
    if size_match:
        try:
            package_size = float(size_match.group(1))
            package_unit = _UNIT_MAP.get(size_match.group(2).lower(), size_match.group(2).lower())
        except ValueError:
            package_size = None
            package_unit = None

    # Expiry date
    expiry_date: str | None = None
    exp_match = _EXPIRY_LINE_REGEX.search(text)
    if exp_match:
        expiry_date = _parse_date_candidate(exp_match.group(1))

    # Batch number
    batch_number: str | None = None
    batch_match = _BATCH_REGEX.search(text)
    if batch_match:
        batch_number = batch_match.group(1).strip()

    # Inline barcode
    inline_barcode: str | None = None
    bc_match = _BARCODE_INLINE_REGEX.search(text)
    if bc_match:
        inline_barcode = bc_match.group(1)

    # Category keywords
    lowered = text.lower()
    best_cat: str | None = None
    best_hits: list[str] = []
    for category_name, keywords in _CATEGORY_KEYWORDS:
        hits = [kw for kw in keywords if re.search(rf"\b{re.escape(kw)}\b", lowered)]
        if len(hits) > len(best_hits):
            best_hits = hits
            best_cat = category_name

    summary: list[str] = []
    if best_cat:
        summary.append(f"Category clue: {best_cat.replace('_', ' ')}")
    if package_size is not None and package_unit:
        qty_txt = int(package_size) if package_size == int(package_size) else package_size
        summary.append(f"Pack size: {qty_txt} {package_unit}")
    if mrp_val is not None:
        summary.append(f"MRP detected: ₹{mrp_val:g}")
    if expiry_date:
        summary.append(f"Expiry detected: {expiry_date}")
    if inline_barcode:
        summary.append(f"Barcode digits found: {inline_barcode}")

    return {
        "raw_text": text,
        "mrp": mrp_val,
        "mrp_confidence": mrp_confidence,
        "package_size": package_size,
        "package_unit": package_unit,
        "expiry_date": expiry_date,
        "batch_number": batch_number,
        "inline_barcode": inline_barcode,
        "category_hint": best_cat,
        "matched_keywords": best_hits,
        "extracted_summary": summary,
    }


def detect_smartscan_objects(image_bytes: bytes, *, score_threshold: float = 0.45) -> dict[str, Any]:
    """Run retail object detection + per-crop classification (read-only inference)."""
    image_meta = _validate_and_inspect_image(image_bytes)
    runtime = get_vision_runtime()
    det_res = runtime.detect_objects(image_bytes, score_threshold=score_threshold)
    detections = det_res.get("detections") or []
    full_clf = runtime.classify_image(image_bytes) if detections else None
    classified_boxes: list[dict[str, Any]] = []
    for det in detections:
        box = det.get("bbox_norm") or [0.0, 0.0, 1.0, 1.0]
        box_area = max(0.0, (box[2] - box[0]) * (box[3] - box[1]))
        clf = runtime.classify_image(image_bytes, bbox_norm=box) if box_area >= 0.08 else full_clf
        top = (clf or {}).get("top_prediction") or {}
        classified_boxes.append(
            {
                **det,
                "raw_class": top.get("raw_class"),
                "category": top.get("kirana_category") or det.get("category") or "general",
                "display_label": top.get("display_label") or "Packaged Product",
                "classification_confidence": top.get("confidence", 0.0),
                "top5_predictions": (clf or {}).get("top5_predictions") or [],
            }
        )
    return {
        "status": det_res.get("status", "unavailable"),
        "error": det_res.get("error"),
        "model": det_res.get("model"),
        "detections": classified_boxes,
        "count": len(classified_boxes),
        "no_product_detected": len(classified_boxes) == 0,
        "image_info": image_meta,
        "latency_ms": det_res.get("latency_ms", 0.0),
    }


def classify_smartscan_product(image_bytes: bytes, *, bbox_norm: list[float] | None = None) -> dict[str, Any]:
    """Run fine-grained grocery packaging classification (read-only inference)."""
    image_meta = _validate_and_inspect_image(image_bytes)
    res = get_vision_runtime().classify_image(image_bytes, bbox_norm=bbox_norm)
    return {
        **res,
        "image_info": image_meta,
    }


def extract_smartscan_ocr(image_bytes: bytes) -> dict[str, Any]:
    """Run RapidOCR + context-aware Indian packaging parser (read-only inference)."""
    image_meta = _validate_and_inspect_image(image_bytes)
    ocr_res = get_vision_runtime().extract_ocr(image_bytes)
    parsed = parse_packaging_text(ocr_res.get("full_text", ""))
    return {
        "status": ocr_res.get("status", "unavailable"),
        "error": ocr_res.get("error"),
        "engine": ocr_res.get("engine", "RapidOCR"),
        "lines": ocr_res.get("lines") or [],
        "full_text": ocr_res.get("full_text", ""),
        "parsed": parsed,
        "image_info": image_meta,
        "latency_ms": ocr_res.get("latency_ms", 0.0),
    }


def recognize_smartscan_barcode(
    database,
    shop_id: int | None = None,
    *,
    image_bytes: bytes | None = None,
    barcode: str | None = None,
) -> dict[str, Any]:
    """Decode barcodes from image via ZXing-C++ and match shop/canonical catalogs."""
    decoded: list[dict[str, Any]] = []
    latency_ms = 0.0
    if image_bytes is not None:
        _validate_and_inspect_image(image_bytes)
        res = get_vision_runtime().decode_barcodes(image_bytes)
        decoded = res.get("barcodes") or []
        latency_ms = float(res.get("latency_ms", 0.0))

    primary = re.sub(r"\s+", "", barcode or "").strip() or (decoded[0]["value"] if decoded else "")
    existing_product = None
    shared_canonical = None
    if primary:
        with database.connect() as connection:
            if shop_id is not None:
                existing_product = _lookup_shop_barcode(database, connection, shop_id, primary)
            if existing_product is None:
                shared_canonical = _lookup_shared_canonical_by_barcode(database, connection, primary)

    return {
        "status": "detected" if primary else "unavailable",
        "primary_barcode": primary or None,
        "barcodes_detected": decoded,
        "duplicate_found": existing_product is not None,
        "existing_product": existing_product,
        "canonical_match": shared_canonical,
        "latency_ms": latency_ms,
    }


def _lookup_shop_barcode(database, connection, shop_id: int, barcode: str) -> dict[str, Any] | None:
    row = database.execute(
        connection,
        "SELECT sp.shop_product_id, sp.shop_id, sp.canonical_product_id, sp.source_sku, "
        "sp.raw_name, sp.barcode, sp.unit, "
        "sp.selling_price, sp.procurement_cost, sp.reorder_point, sp.lead_time_days, "
        "COALESCE(i.current_stock, 0) AS current_stock, COALESCE(i.reserved_stock, 0) AS reserved_stock, "
        "cp.standard_name, cp.brand, cp.variant, cp.package_size, cp.package_unit, cp.category, "
        "MIN(CASE WHEN el.remaining_quantity > 0 THEN el.expiry_date ELSE NULL END) AS earliest_expiry_date "
        "FROM shop_products sp "
        "LEFT JOIN inventory i ON i.shop_product_id = sp.shop_product_id "
        "LEFT JOIN canonical_products cp ON cp.canonical_product_id = sp.canonical_product_id "
        "LEFT JOIN inventory_lots el ON el.shop_product_id = sp.shop_product_id "
        "WHERE sp.shop_id = ? AND sp.barcode = ? "
        "GROUP BY sp.shop_product_id, sp.shop_id, sp.canonical_product_id, sp.source_sku, "
        "sp.raw_name, sp.barcode, sp.unit, sp.selling_price, sp.procurement_cost, "
        "sp.reorder_point, sp.lead_time_days, i.current_stock, i.reserved_stock, "
        "cp.standard_name, cp.brand, cp.variant, cp.package_size, cp.package_unit, cp.category",
        (shop_id, barcode),
    ).fetchone()
    if row is None:
        return None
    avail = max(0.0, float(row["current_stock"] or 0) - float(row["reserved_stock"] or 0))
    return {
        "shop_product_id": int(row["shop_product_id"]),
        "canonical_product_id": int(row["canonical_product_id"]) if row["canonical_product_id"] else None,
        "product_name": row["raw_name"] or row["standard_name"],
        "barcode": row["barcode"],
        "brand": row["brand"] or "",
        "variant": row["variant"] or "",
        "category": row["category"] or "general",
        "unit": row["unit"] or "packet",
        "package_size": float(row["package_size"]) if row["package_size"] is not None else None,
        "package_unit": row["package_unit"],
        "current_stock": float(row["current_stock"] or 0),
        "reserved_stock": float(row["reserved_stock"] or 0),
        "available_stock": avail,
        "selling_price": round(float(row["selling_price"] or 0), 2),
        "purchase_price": round(float(row["procurement_cost"] or 0), 2),
        "reorder_point": float(row["reorder_point"] or 5),
        "earliest_expiry_date": row["earliest_expiry_date"],
    }


def _lookup_shared_canonical_by_barcode(database, connection, barcode: str) -> dict[str, Any] | None:
    """Resolve only canonical metadata when a verified barcode exists on another shop_products row (zero peer pricing leakage)."""
    row = database.execute(
        connection,
        "SELECT cp.canonical_product_id, cp.standard_name, cp.brand, cp.variant, "
        "cp.package_size, cp.package_unit, cp.category, cp.base_unit "
        "FROM shop_products sp "
        "JOIN canonical_products cp ON cp.canonical_product_id = sp.canonical_product_id "
        "WHERE sp.barcode = ? LIMIT 1",
        (barcode,),
    ).fetchone()
    if row is None:
        return None
    return {
        "canonical_product_id": int(row["canonical_product_id"]),
        "standard_name": row["standard_name"],
        "brand": row["brand"] or "",
        "variant": row["variant"] or "",
        "package_size": float(row["package_size"]) if row["package_size"] is not None else None,
        "package_unit": row["package_unit"],
        "category": row["category"] or "general",
        "base_unit": row["base_unit"] or "unit",
    }


def _fuzzy_catalog_matches(database, connection, shop_id: int, query_text: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Match packaging text against the shop's own inventory first, then canonical catalog."""
    cleaned = query_text.strip()
    if len(cleaned) < 3:
        return None, []

    own_rows = database.execute(
        connection,
        "SELECT sp.shop_product_id, sp.canonical_product_id, sp.raw_name, sp.barcode, sp.unit, "
        "sp.selling_price, sp.procurement_cost, sp.reorder_point, "
        "COALESCE(i.current_stock, 0) AS current_stock, COALESCE(i.reserved_stock, 0) AS reserved_stock, "
        "cp.standard_name, cp.brand, cp.variant, cp.package_size, cp.package_unit, cp.category "
        "FROM shop_products sp "
        "LEFT JOIN inventory i ON i.shop_product_id = sp.shop_product_id "
        "LEFT JOIN canonical_products cp ON cp.canonical_product_id = sp.canonical_product_id "
        "WHERE sp.shop_id = ?",
        (shop_id,),
    ).fetchall()

    best_own: dict[str, Any] | None = None
    best_own_score = 0.0
    for r in own_rows:
        candidate_label = " ".join(
            part for part in [r["raw_name"], r["brand"], r["variant"], r["category"]] if part
        )
        score = float(fuzz.token_set_ratio(cleaned.lower(), candidate_label.lower()))
        if score > best_own_score:
            best_own_score = score
            avail = max(0.0, float(r["current_stock"] or 0) - float(r["reserved_stock"] or 0))
            best_own = {
                "shop_product_id": int(r["shop_product_id"]),
                "canonical_product_id": int(r["canonical_product_id"]) if r["canonical_product_id"] else None,
                "product_name": r["raw_name"] or r["standard_name"],
                "barcode": r["barcode"],
                "brand": r["brand"] or "",
                "variant": r["variant"] or "",
                "category": r["category"] or "general",
                "unit": r["unit"] or "packet",
                "package_size": float(r["package_size"]) if r["package_size"] is not None else None,
                "package_unit": r["package_unit"],
                "current_stock": float(r["current_stock"] or 0),
                "reserved_stock": float(r["reserved_stock"] or 0),
                "available_stock": avail,
                "selling_price": round(float(r["selling_price"] or 0), 2),
                "purchase_price": round(float(r["procurement_cost"] or 0), 2),
                "reorder_point": float(r["reorder_point"] or 5),
                "score": round(score, 1),
            }

    canon_rows = database.execute(
        connection,
        "SELECT canonical_product_id, standard_name, brand, variant, package_size, package_unit, category, base_unit "
        "FROM canonical_products",
    ).fetchall()
    canon_hits: list[dict[str, Any]] = []
    for r in canon_rows:
        label = " ".join(part for part in [r["brand"], r["standard_name"], r["variant"]] if part)
        score = float(fuzz.token_set_ratio(cleaned.lower(), label.lower()))
        if score >= 62.0:
            canon_hits.append(
                {
                    "canonical_product_id": int(r["canonical_product_id"]),
                    "standard_name": r["standard_name"],
                    "brand": r["brand"] or "",
                    "variant": r["variant"] or "",
                    "package_size": float(r["package_size"]) if r["package_size"] is not None else None,
                    "package_unit": r["package_unit"],
                    "category": r["category"] or "general",
                    "base_unit": r["base_unit"] or "unit",
                    "score": round(score, 1),
                }
            )
    canon_hits.sort(key=lambda item: item["score"], reverse=True)

    matched_own = best_own if best_own and best_own_score >= 76.0 else None
    return matched_own, canon_hits[:5]


def _build_spoken_summary(
    *,
    product_name: str,
    category: str,
    confidence_tier: str,
    existing_product: dict[str, Any] | None,
    brand_confirmed: bool,
    no_product_detected: bool,
    mrp: float | None,
    package_size: float | None,
    package_unit: str | None,
) -> dict[str, str]:
    size_part = ""
    if package_size is not None and package_unit:
        qty_txt = int(package_size) if package_size == int(package_size) else package_size
        size_part = f" ({qty_txt} {package_unit})"

    if no_product_detected:
        return {
            "en": "No grocery product could be detected in this photo. Please place a packet clearly in light or enter details manually.",
            "hi": "Is photo mein koi grocery packet nahi dikh raha hai. Kripya packet saaf roshni mein rakhein ya details khud bharein.",
        }

    if existing_product:
        en = (
            f"Found {existing_product['product_name']}{size_part} already in your shop inventory. "
            f"Current available stock is {existing_product['available_stock']:g} {existing_product['unit']}. "
            "You can add incoming stock or edit details."
        )
        hi = (
            f"Yah product {existing_product['product_name']} aapke stock mein pehle se hai. "
            f"Abhi {existing_product['available_stock']:g} {existing_product['unit']} uplabdh hai. "
            "Aap naya stock jod sakte hain ya jaankari badal sakte hain."
        )
        return {"en": en, "hi": hi}

    cat_label = (category or "General").replace("_", " ").title()
    if confidence_tier == "HIGH":
        mrp_txt = f" MRP {mrp:g} rupees." if mrp else ""
        en = (
            f"Product detected: {product_name}{size_part}. Category: {cat_label}.{mrp_txt} "
            "Please review price and quantity before adding to stock."
        )
        hi = (
            f"Product pehchan liya gaya hai: {product_name}. "
            "Stock mein jodne se pehle daam aur matra check karein."
        )
        return {"en": en, "hi": hi}

    if confidence_tier == "MEDIUM":
        brand_clause = "Brand could not be confirmed." if not brand_confirmed else ""
        mrp_clause = f" MRP detected: {mrp:g} rupees." if mrp else ""
        en = (
            f"Product detected. Category: {cat_label}.{mrp_clause} {brand_clause} Please confirm the product details."
        ).replace("  ", " ").strip()
        hi = (
            f"Product pehchan: Category {cat_label}. Brand pakka nahi hai. Kripya product ki jaankari check karke save karein."
        )
        return {"en": en, "hi": hi}

    en = "Not confidently identified. Please type the product name, category, price, and quantity manually."
    hi = "Product ki pakki pehchan nahi ho paayi. Kripya naam, category, daam aur matra khud bharein."
    return {"en": en, "hi": hi}


def analyze_product_scan(
    database,
    shop_id: int,
    *,
    image_bytes: bytes | None = None,
    filename: str | None = None,
    barcode: str | None = None,
    ocr_text_hint: str | None = None,
    detector: Callable[[bytes], dict[str, Any]] | None = None,
    classifier: Callable[[bytes, list[float] | None], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute full multi-stage SmartScan recognition pipeline without auto-saving DB state."""
    import time as _time

    t_start = _time.perf_counter()
    normalized_barcode = re.sub(r"\s+", "", barcode or "").strip()
    if len(normalized_barcode) > 64:
        raise SmartScanValidationError("Barcode value is too long.")

    image_meta: dict[str, Any] | None = None
    vision_result: dict[str, Any] = {"status": "no_image", "detections": [], "latency_ms": 0.0}
    classifier_result: dict[str, Any] = {"status": "no_image", "predictions": [], "top5_predictions": [], "latency_ms": 0.0}
    ocr_result: dict[str, Any] = {"status": "no_image", "lines": [], "full_text": "", "latency_ms": 0.0}
    barcode_decode_result: dict[str, Any] = {"status": "no_image", "barcodes": [], "latency_ms": 0.0}
    runtime = get_vision_runtime()

    if image_bytes is not None:
        image_meta = _validate_and_inspect_image(image_bytes)
        if detector is not None:
            vision_result = detector(image_bytes)
        else:
            vision_result = runtime.detect_objects(image_bytes, score_threshold=0.45)

        raw_boxes = vision_result.get("detections") or []
        crop_boxes = [b["bbox_norm"] for b in raw_boxes if b.get("bbox_norm")]

        # Run classifier on each detected bounding box (using full-frame context when boxes are dense tiny shelf tiles < 8% area)
        enriched_boxes: list[dict[str, Any]] = []
        clf_total_ms = 0.0
        if raw_boxes:
            need_full = any(
                max(0.0, (b["bbox_norm"][2] - b["bbox_norm"][0]) * (b["bbox_norm"][3] - b["bbox_norm"][1])) < 0.08
                for b in raw_boxes
                if b.get("bbox_norm")
            )
            full_clf = (
                (classifier(image_bytes, None) if classifier is not None else runtime.classify_image(image_bytes))
                if need_full
                else None
            )
            if full_clf is not None:
                clf_total_ms += float(full_clf.get("latency_ms", 0.0))

            for b in raw_boxes:
                box = b.get("bbox_norm")
                box_area = max(0.0, (box[2] - box[0]) * (box[3] - box[1])) if (box and len(box) == 4) else 0.0
                if classifier is not None:
                    clf = classifier(image_bytes, box)
                elif detector is not None and b.get("category") and b.get("confidence", 0) >= 0.45:
                    clf = runtime.classify_image(image_bytes, bbox_norm=box) if box_area >= 0.08 else (full_clf or runtime.classify_image(image_bytes))
                    if clf.get("status") != "ok":
                        mapped = map_class_to_kirana(b["category"])
                        clf = {"status": "ok", "top_prediction": {"raw_class": b["category"], "kirana_category": mapped["category"], "display_label": mapped["display_label"], "suggested_unit": mapped["suggested_unit"], "confidence": b["confidence"]}, "top5_predictions": [], "latency_ms": 0.0}
                elif box_area >= 0.08:
                    clf = runtime.classify_image(image_bytes, bbox_norm=box)
                    clf_total_ms += float(clf.get("latency_ms", 0.0))
                else:
                    clf = full_clf or runtime.classify_image(image_bytes)
                top = clf.get("top_prediction") or {}
                enriched_boxes.append(
                    {
                        **b,
                        "raw_class": top.get("raw_class") or b.get("raw_class"),
                        "category": (b.get("category") if (detector is not None and b.get("category") != "packaged_product") else top.get("kirana_category")) or b.get("category") or "general",
                        "display_label": top.get("display_label") or b.get("display_label") or str(b.get("category") or "Packaged Product").replace("_", " ").title(),
                        "classification_confidence": top.get("confidence", b.get("confidence", 0.0)),
                        "top5_predictions": clf.get("top5_predictions") or [],
                    }
                )
            vision_result["detections"] = enriched_boxes
            classifier_result = {
                "status": "ok",
                "top_prediction": enriched_boxes[0],
                "top5_predictions": enriched_boxes[0].get("top5_predictions") or [],
                "latency_ms": round(clf_total_ms, 2),
            }
        else:
            classifier_result = classifier(image_bytes, None) if classifier is not None else runtime.classify_image(image_bytes)

        ocr_result = _extract_ocr_lines_backend(image_bytes, crops_norm=crop_boxes)
        barcode_decode_result = runtime.decode_barcodes(image_bytes, crops_norm=crop_boxes)

    if not image_bytes and not normalized_barcode and not (ocr_text_hint or "").strip():
        raise SmartScanValidationError(
            "Provide a product photo, barcode, or packaging text to run SmartScan."
        )

    backend_ocr_text = ocr_result.get("full_text", "")
    combined_text = "\n".join(
        part for part in [backend_ocr_text.strip(), (ocr_text_hint or "").strip()] if part
    ).strip()
    parsed = parse_packaging_text(combined_text)

    server_decoded_barcode = (
        barcode_decode_result["barcodes"][0]["value"]
        if barcode_decode_result.get("barcodes")
        else ""
    )
    effective_barcode = normalized_barcode or server_decoded_barcode or (parsed.get("inline_barcode") or "")

    with database.connect() as connection:
        shop_row = database.execute(
            connection, "SELECT shop_id, name FROM shops WHERE shop_id = ?", (shop_id,)
        ).fetchone()
        if shop_row is None:
            raise InventoryNotFound(f"Unknown shop: {shop_id}")

        existing_product = (
            _lookup_shop_barcode(database, connection, shop_id, effective_barcode)
            if effective_barcode
            else None
        )
        shared_canonical = (
            _lookup_shared_canonical_by_barcode(database, connection, effective_barcode)
            if effective_barcode and existing_product is None
            else None
        )

        fuzzy_own: dict[str, Any] | None = None
        canon_candidates: list[dict[str, Any]] = []
        if existing_product is None and combined_text:
            fuzzy_own, canon_candidates = _fuzzy_catalog_matches(database, connection, shop_id, combined_text)

    detections = vision_result.get("detections") or []
    top_detection = detections[0] if detections else None
    top_clf = classifier_result.get("top_prediction") or {}
    top_clf_conf = float(top_clf.get("classification_confidence") or top_clf.get("confidence") or 0.0)
    top_clf_cat = top_clf.get("kirana_category") or top_clf.get("category")
    top_clf_unit = top_clf.get("suggested_unit")

    # Detect blank / uniform / unsupported images honestly instead of guessing
    is_blank_or_uniform = bool(
        image_meta
        and not detections
        and (image_meta.get("std_contrast", 25.0) < 10.0 or image_meta.get("sharpness_score", 20.0) < 1.2)
        and not effective_barcode
        and not combined_text
    )
    no_product_detected = bool(
        image_bytes is not None
        and not detections
        and (is_blank_or_uniform or (top_clf_conf < 0.45 and not effective_barcode and not combined_text))
    )

    top_canon = canon_candidates[0] if canon_candidates else None

    suggested_brand = ""
    brand_status = "not_confirmed"
    brand_display = "Not confirmed"
    suggested_variant = ""
    variant_status = "not_confirmed"
    variant_display = "Not confirmed"
    suggested_name = ""
    suggested_category = (
        parsed.get("category_hint")
        or (top_detection.get("category") if top_detection else None)
        or (top_clf_cat if (not no_product_detected and top_clf_conf >= 0.45) else None)
        or "general"
    )
    suggested_unit = parsed.get("package_unit") or top_clf_unit or "packet"
    suggested_size = parsed.get("package_size")
    suggested_mrp = parsed.get("mrp")
    suggested_expiry = parsed.get("expiry_date")
    canonical_product_id: int | None = None
    detection_method = "manual_input_required"
    confidence_tier = "LOW"
    confidence_score = 0.0

    if existing_product is not None:
        confidence_tier = "HIGH"
        confidence_score = 0.99
        detection_method = "barcode_shop_inventory_match"
        suggested_name = existing_product["product_name"]
        suggested_category = existing_product["category"] or suggested_category
        suggested_brand = existing_product["brand"] or ""
        brand_status = "verified_catalog" if suggested_brand else "not_confirmed"
        brand_display = suggested_brand or "Not confirmed"
        suggested_variant = existing_product["variant"] or ""
        variant_status = "verified_catalog" if suggested_variant else "not_confirmed"
        variant_display = suggested_variant or "Not confirmed"
        suggested_unit = existing_product["unit"] or suggested_unit
        suggested_size = existing_product["package_size"] or suggested_size
        canonical_product_id = existing_product["canonical_product_id"]
        if suggested_mrp is None and existing_product["selling_price"] > 0:
            suggested_mrp = existing_product["selling_price"]
        if suggested_expiry is None:
            suggested_expiry = existing_product.get("earliest_expiry_date")
    elif shared_canonical is not None:
        confidence_tier = "HIGH"
        confidence_score = 0.93
        detection_method = "barcode_shared_catalog_match"
        suggested_name = shared_canonical["standard_name"]
        suggested_category = shared_canonical["category"] or suggested_category
        suggested_brand = shared_canonical["brand"] or ""
        brand_status = "verified_catalog" if suggested_brand else "not_confirmed"
        brand_display = suggested_brand or "Not confirmed"
        suggested_variant = shared_canonical["variant"] or ""
        variant_status = "verified_catalog" if suggested_variant else "not_confirmed"
        variant_display = suggested_variant or "Not confirmed"
        suggested_unit = shared_canonical["package_unit"] or shared_canonical["base_unit"] or suggested_unit
        suggested_size = shared_canonical["package_size"] or suggested_size
        canonical_product_id = shared_canonical["canonical_product_id"]
    elif fuzzy_own is not None and fuzzy_own["score"] >= 86.0:
        existing_product = fuzzy_own
        confidence_tier = "HIGH"
        confidence_score = round(fuzzy_own["score"] / 100.0, 2)
        detection_method = "ocr_inventory_match"
        suggested_name = fuzzy_own["product_name"]
        suggested_category = fuzzy_own["category"] or suggested_category
        suggested_brand = fuzzy_own["brand"] or ""
        brand_status = "verified_catalog" if suggested_brand else "not_confirmed"
        brand_display = suggested_brand or "Not confirmed"
        suggested_variant = fuzzy_own["variant"] or ""
        variant_status = "verified_catalog" if suggested_variant else "not_confirmed"
        variant_display = suggested_variant or "Not confirmed"
        suggested_unit = fuzzy_own["unit"] or suggested_unit
        suggested_size = fuzzy_own["package_size"] or suggested_size
        canonical_product_id = fuzzy_own["canonical_product_id"]
    elif top_canon is not None and top_canon["score"] >= 86.0:
        confidence_tier = "HIGH"
        confidence_score = round(top_canon["score"] / 100.0, 2)
        detection_method = "ocr_canonical_match"
        suggested_name = top_canon["standard_name"]
        suggested_category = top_canon["category"] or suggested_category
        suggested_brand = top_canon["brand"] or ""
        brand_status = "verified_catalog" if suggested_brand else "not_confirmed"
        brand_display = suggested_brand or "Not confirmed"
        suggested_variant = top_canon["variant"] or ""
        variant_status = "verified_catalog" if suggested_variant else "not_confirmed"
        variant_display = suggested_variant or "Not confirmed"
        suggested_unit = top_canon["package_unit"] or top_canon["base_unit"] or suggested_unit
        suggested_size = top_canon["package_size"] or suggested_size
        canonical_product_id = top_canon["canonical_product_id"]
    elif not no_product_detected and (
        (top_canon is not None and top_canon["score"] >= 62.0)
        or (fuzzy_own is not None and fuzzy_own["score"] >= 76.0)
        or parsed.get("category_hint")
        or parsed.get("mrp") is not None
        or (parsed.get("package_size") is not None)
        or (top_detection is not None and float(top_detection.get("confidence", 0)) >= 0.45)
        or (top_clf_conf >= 0.45 and top_clf_cat)
    ):
        confidence_tier = "MEDIUM"
        best_partial = max(
            float(top_canon["score"] / 100.0) if top_canon else 0.0,
            float(fuzzy_own["score"] / 100.0) if fuzzy_own else 0.0,
            float(top_detection.get("confidence", 0.0)) if top_detection else 0.0,
            top_clf_conf if top_clf_conf >= 0.45 else 0.0,
            0.55 if parsed.get("category_hint") else 0.45,
        )
        confidence_score = round(min(0.84, best_partial), 2)
        if top_canon and top_canon["score"] >= 62.0:
            suggested_name = top_canon["standard_name"]
            suggested_category = top_canon["category"] or suggested_category
            suggested_brand = ""
            brand_status = "not_confirmed"
            brand_display = f"Candidate: {top_canon['brand']} (Not confirmed)" if top_canon.get("brand") else "Not confirmed"
            canonical_product_id = top_canon["canonical_product_id"]
            detection_method = "partial_ocr_catalog_match"
        elif top_detection is not None or top_clf_conf >= 0.45:
            suggested_category = suggested_category or "general"
            suggested_name = ""
            brand_status = "not_confirmed"
            brand_display = "Not confirmed"
            detection_method = "visual_detection_and_classification"
        else:
            suggested_name = ""
            brand_status = "not_confirmed"
            brand_display = "Not confirmed"
            detection_method = "packaging_ocr_partial"
    else:
        confidence_tier = "LOW"
        confidence_score = round(max(float(top_detection.get("confidence", 0.0)) if top_detection else 0.0, top_clf_conf if not is_blank_or_uniform else 0.0), 2)
        brand_status = "not_confirmed"
        brand_display = "Not confirmed"
        detection_method = "no_product_detected" if no_product_detected else "manual_input_required"

    tier_copy = {
        "HIGH": {
            "label": "High Certainty",
            "tone": "green",
            "guidance": (
                "Matched cleanly in your catalog. Confirm stock count and price below."
                if existing_product
                else "Strong catalog & packaging match found. Verify details before saving."
            ),
        },
        "MEDIUM": {
            "label": "Category Detected · Confirm Brand",
            "tone": "orange",
            "guidance": (
                f"Detected {suggested_category.replace('_', ' ')} packaging. "
                "Brand could not be confirmed automatically — please enter or confirm product name, brand, and prices."
            ),
        },
        "LOW": {
            "label": "No Product Detected" if no_product_detected else "Not Confidently Identified",
            "tone": "red",
            "guidance": (
                "No packaged grocery product was detected in this photo. Retake in bright light or fill details manually."
                if no_product_detected
                else "Could not identify this item confidently. Please enter product name, brand (or Unbranded), price, and quantity."
            ),
        },
    }[confidence_tier]

    runtime_status = get_smartscan_status()
    spoken = _build_spoken_summary(
        product_name=suggested_name or (suggested_category.replace("_", " ").title() if suggested_category else "Product"),
        category=suggested_category,
        confidence_tier=confidence_tier,
        existing_product=existing_product,
        brand_confirmed=(brand_status == "verified_catalog"),
        no_product_detected=no_product_detected,
        mrp=suggested_mrp,
        package_size=suggested_size,
        package_unit=suggested_unit,
    )

    total_ms = round((_time.perf_counter() - t_start) * 1000.0, 2)
    return {
        "shop_id": shop_id,
        "confidence_tier": confidence_tier,
        "confidence_score": confidence_score,
        "tier_display": tier_copy,
        "requires_confirmation": True,
        "detection_method": detection_method,
        "no_product_detected": no_product_detected,
        "duplicate_found": existing_product is not None,
        "existing_product": existing_product,
        "image_info": image_meta,
        "vision": {
            "status": vision_result.get("status", runtime_status["vision_runtime"]["status"]),
            "detections": detections,
            "multi_object_detected": len(detections) > 1,
            "top5_predictions": classifier_result.get("top5_predictions") or [],
            "runtime_message": runtime_status["vision_runtime"]["message"],
        },
        "ocr": {
            "status": ocr_result.get("status", "no_image"),
            "lines": ocr_result.get("lines") or [],
            "full_text": combined_text,
        },
        "barcode": {
            "value": effective_barcode or None,
            "status": "Detected" if effective_barcode else "Unavailable",
            "decoded_from_image": barcode_decode_result.get("barcodes") or [],
        },
        "extracted": parsed,
        "suggested_product": {
            "canonical_product_id": canonical_product_id,
            "product_name": suggested_name,
            "category": suggested_category,
            "brand": suggested_brand,
            "brand_status": brand_status,
            "brand_display": brand_display,
            "variant": suggested_variant,
            "variant_status": variant_status,
            "variant_display": variant_display,
            "unit": suggested_unit or "packet",
            "package_size": suggested_size,
            "package_unit": parsed.get("package_unit") or (existing_product["package_unit"] if existing_product else None),
            "barcode": effective_barcode or None,
            "mrp": suggested_mrp,
            "selling_price": (
                existing_product["selling_price"]
                if existing_product
                else (suggested_mrp if suggested_mrp is not None else None)
            ),
            "purchase_price": existing_product["purchase_price"] if existing_product else None,
            "expiry_date": suggested_expiry,
            "reorder_point": existing_product["reorder_point"] if existing_product else 5,
        },
        "catalog_candidates": canon_candidates,
        "spoken_summary": spoken,
        "pipeline_metrics": {
            "detection_ms": vision_result.get("latency_ms", 0.0),
            "classification_ms": classifier_result.get("latency_ms", 0.0),
            "ocr_ms": ocr_result.get("latency_ms", 0.0),
            "barcode_ms": barcode_decode_result.get("latency_ms", 0.0),
            "total_ms": total_ms,
        },
        "filename": filename,
    }


def _validate_expiry_iso(expiry_raw: str | None) -> tuple[str | None, str | None]:
    if expiry_raw is None or not str(expiry_raw).strip():
        return None, None
    cleaned = str(expiry_raw).strip()
    try:
        parsed_dt = date.fromisoformat(cleaned)
    except ValueError as exc:
        raise SmartScanValidationError("Expiry date must use YYYY-MM-DD format.") from exc
    today = date.today()
    warning = None
    if parsed_dt < today:
        warning = f"Warning: {cleaned} is already past today's date."
    elif (parsed_dt - today).days <= 14:
        warning = f"Heads up: {cleaned} expires within 14 days."
    return parsed_dt.isoformat(), warning


def confirm_smartscan_product(database, shop_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    """Persist shopkeeper-confirmed SmartScan entry either by adding stock or creating a new SKU safely."""
    mode = payload.get("mode", "auto")
    barcode = re.sub(r"\s+", "", payload.get("barcode") or "").strip() or None
    product_name = (payload.get("product_name") or "").strip()
    category = (payload.get("category") or "general").strip() or "general"
    brand = (payload.get("brand") or "").strip()
    if brand.lower() in {"awaiting confirmation", "unverified"}:
        brand = ""
    variant = (payload.get("variant") or "").strip()
    unit = (payload.get("unit") or "packet").strip() or "packet"
    package_size = payload.get("package_size")
    package_unit = (payload.get("package_unit") or "").strip() or None
    quantity = float(payload.get("quantity") if payload.get("quantity") is not None else payload.get("opening_stock") or 0)
    purchase_price = float(payload.get("purchase_price") or 0)
    selling_price = float(payload.get("selling_price") or 0)
    reorder_point = float(payload.get("reorder_point") if payload.get("reorder_point") is not None else 5)
    lead_time_days = int(payload.get("lead_time_days") if payload.get("lead_time_days") is not None else 2)
    expiry_iso, expiry_warning = _validate_expiry_iso(payload.get("expiry_date"))

    if quantity < 0 or purchase_price < 0 or selling_price < 0 or reorder_point < 0:
        raise SmartScanValidationError("Stock quantity, prices, and minimum stock cannot be negative.")

    target_sp_id = payload.get("existing_shop_product_id")
    existing_row: dict[str, Any] | None = None

    with database.connect() as connection:
        shop_check = database.execute(
            connection, "SELECT shop_id FROM shops WHERE shop_id = ?", (shop_id,)
        ).fetchone()
        if shop_check is None:
            raise InventoryNotFound(f"Unknown shop: {shop_id}")

        if target_sp_id is not None:
            row = database.execute(
                connection,
                "SELECT sp.shop_product_id, sp.raw_name, sp.barcode, sp.unit, sp.procurement_cost, "
                "COALESCE(i.current_stock, 0) AS current_stock, COALESCE(i.reserved_stock, 0) AS reserved_stock "
                "FROM shop_products sp LEFT JOIN inventory i ON i.shop_product_id = sp.shop_product_id "
                "WHERE sp.shop_product_id = ? AND sp.shop_id = ?",
                (int(target_sp_id), shop_id),
            ).fetchone()
            if row is None:
                raise InventoryNotFound(f"Product {target_sp_id} not found for shop {shop_id}")
            existing_row = dict(row)
        elif barcode:
            existing_row = _lookup_shop_barcode(database, connection, shop_id, barcode)

    if mode == "create_new" and existing_row is not None:
        raise SmartScanConflictError(
            f"Barcode {barcode} is already registered to {existing_row.get('product_name') or existing_row.get('raw_name')}. "
            "Use 'Add Stock to Existing' instead of creating a duplicate item.",
            existing_product=existing_row,
        )

    use_existing = existing_row is not None and mode in {"auto", "add_to_existing"}

    if use_existing and existing_row is not None:
        sp_id = int(existing_row["shop_product_id"])
        if quantity > 0:
            idem_key = (payload.get("idempotency_key") or "").strip() or (
                f"smartscan-add-{shop_id}-{sp_id}-"
                + hashlib.sha256(f"{quantity}-{expiry_iso or ''}-{payload.get('note') or ''}".encode()).hexdigest()[:16]
            )
            snapshot = apply_inventory_operation(
                database,
                sp_id,
                "purchase",
                Decimal(str(quantity)),
                idempotency_key=idem_key,
                note=(payload.get("note") or "Added via SmartScan").strip()[:240],
            )
        else:
            with database.connect() as conn:
                inv = database.execute(
                    conn,
                    "SELECT current_stock, reserved_stock FROM inventory WHERE shop_product_id = ?",
                    (sp_id,),
                ).fetchone()
                cur = float(inv["current_stock"] or 0) if inv else 0.0
                resv = float(inv["reserved_stock"] or 0) if inv else 0.0
                snapshot = {"current_stock": Decimal(str(cur)), "available_stock": Decimal(str(cur - resv))}

        # Optionally update prices / reorder point / expiry lot cleanly if supplied
        updates: dict[str, Any] = {}
        if payload.get("update_prices") and selling_price > 0:
            updates["selling_price"] = selling_price
        if payload.get("update_prices") and purchase_price > 0:
            updates["purchase_price"] = purchase_price
        if payload.get("update_prices") and payload.get("reorder_point") is not None:
            updates["reorder_point"] = reorder_point
        if updates:
            update_kirana_product(database, shop_id, sp_id, updates)

        if expiry_iso and quantity > 0:
            lot_suffix = hashlib.sha256(idem_key.encode()).hexdigest()[:6]
            lot_code = f"SMARTSCAN-{sp_id}-{expiry_iso}-{lot_suffix}"
            lot_cost = purchase_price if purchase_price > 0 else float(existing_row.get("purchase_price") or existing_row.get("procurement_cost") or 0)
            with database.transaction() as connection:
                existing_lot = database.execute(
                    connection,
                    "SELECT lot_id FROM inventory_lots WHERE shop_product_id = ? AND lot_code = ?",
                    (sp_id, lot_code),
                ).fetchone()
                if existing_lot is None:
                    database.execute(
                        connection,
                        "INSERT INTO inventory_lots "
                        "(shop_product_id, lot_code, quantity, remaining_quantity, unit_cost, received_at, expiry_date, is_synthetic) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, FALSE)",
                        (
                            sp_id,
                            lot_code,
                            Decimal(str(quantity)),
                            Decimal(str(quantity)),
                            Decimal(str(lot_cost)),
                            date.today().isoformat(),
                            expiry_iso,
                        ),
                    )

        refresh_alerts(database, shop_id, horizons=(7, 14, 30))
        return {
            "action": "updated_existing",
            "shop_id": shop_id,
            "shop_product_id": sp_id,
            "product_name": existing_row.get("product_name") or existing_row.get("raw_name"),
            "added_quantity": quantity,
            "current_stock": float(snapshot["current_stock"]),
            "available_stock": float(snapshot["available_stock"]),
            "expiry_date": expiry_iso,
            "expiry_warning": expiry_warning,
        }

    # Otherwise create a new SKU via existing shop-scoped transactional helper
    if not product_name:
        raise SmartScanValidationError("Product name is required to add a new item to inventory.")

    try:
        created = add_kirana_product(
            database,
            shop_id,
            {
                "product_name": product_name,
                "category": category,
                "brand": brand,
                "variant": variant,
                "unit": unit,
                "package_size": package_size,
                "package_unit": package_unit,
                "barcode": barcode,
                "opening_stock": quantity,
                "purchase_price": purchase_price,
                "selling_price": selling_price,
                "reorder_point": reorder_point,
                "lead_time_days": lead_time_days,
                "expiry_date": expiry_iso,
            },
        )
    except IdempotencyConflict as exc:
        raise SmartScanConflictError(str(exc), existing_product={"product_name": product_name, "barcode": barcode}) from exc
    return {
        "action": "created_new",
        "shop_id": shop_id,
        "shop_product_id": created["shop_product_id"],
        "product_name": product_name,
        "added_quantity": quantity,
        "current_stock": quantity,
        "available_stock": quantity,
        "expiry_date": expiry_iso,
        "expiry_warning": expiry_warning,
    }


def save_smartscan_feedback(database, shop_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    """Persist shopkeeper confirmation/correction feedback to smartscan_feedback."""
    tier = str(payload.get("confidence_tier") or "LOW").upper()
    if tier not in {"HIGH", "MEDIUM", "LOW"}:
        tier = "LOW"
    is_correct = 1 if payload.get("is_correct", True) else 0

    with database.transaction() as connection:
        shop_row = database.execute(
            connection, "SELECT shop_id FROM shops WHERE shop_id = ?", (shop_id,)
        ).fetchone()
        if shop_row is None:
            raise InventoryNotFound(f"Unknown shop: {shop_id}")

        cursor = database.execute(
            connection,
            "INSERT INTO smartscan_feedback ("
            "shop_id, barcode, ocr_text_snippet, suggested_category, suggested_brand, suggested_product, "
            "corrected_category, corrected_brand, corrected_product, is_correct, confidence_tier, detection_method"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                shop_id,
                (payload.get("barcode") or "").strip()[:64] or None,
                (payload.get("ocr_text_snippet") or "").strip()[:300] or None,
                (payload.get("suggested_category") or "").strip()[:80] or None,
                (payload.get("suggested_brand") or "").strip()[:80] or None,
                (payload.get("suggested_product") or "").strip()[:200] or None,
                (payload.get("corrected_category") or "").strip()[:80] or None,
                (payload.get("corrected_brand") or "").strip()[:80] or None,
                (payload.get("corrected_product") or "").strip()[:200] or None,
                is_correct,
                tier,
                (payload.get("detection_method") or "").strip()[:80] or None,
            ),
        )
        feedback_id = int(cursor.lastrowid) if getattr(cursor, "lastrowid", None) else None

        summary = database.execute(
            connection,
            "SELECT COUNT(*) AS total_count, SUM(is_correct) AS correct_count "
            "FROM smartscan_feedback WHERE shop_id = ?",
            (shop_id,),
        ).fetchone()

    return {
        "saved": True,
        "feedback_id": feedback_id,
        "shop_id": shop_id,
        "total_feedback": int(summary["total_count"] or 0) if summary else 1,
        "confirmed_correct": int(summary["correct_count"] or 0) if summary else is_correct,
    }

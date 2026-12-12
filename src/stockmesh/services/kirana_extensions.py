"""Shop registration, inventory CRUD, supplier registry, and Transport & Heatmap services."""

import csv
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import io
from math import atan2, ceil, cos, degrees, radians, sin
import json
import secrets
from time import time
from types import SimpleNamespace
from urllib.parse import urlencode
from urllib.request import Request as UrlRequest, urlopen

from stockmesh.db.database import Database
from stockmesh.optimization.geography import haversine_km
from stockmesh.preprocessing.units import normalize_unit
from stockmesh.services.analysis import refresh_alerts
from stockmesh.services.execution_views import list_transactions
from stockmesh.services.inventory import (
    IdempotencyConflict,
    InsufficientStock,
    InventoryNotFound,
    apply_inventory_operation,
    set_inventory_count,
)
from stockmesh.services.kirana import _SHOP_SELECT_COLS, _shop_dict, confirm_kirana_delivery


SAMPLE_CATALOG_PRODUCTS = [
    {"product_name": "Amul Taaza Milk 500 ml", "category": "dairy", "unit": "packet", "opening_stock": 40, "purchase_price": 24, "selling_price": 28, "reorder_point": 15, "lead_time_days": 1},
    {"product_name": "India Gate Basmati Rice 1 kg", "category": "staples", "unit": "packet", "opening_stock": 35, "purchase_price": 68, "selling_price": 85, "reorder_point": 12, "lead_time_days": 2},
    {"product_name": "Aashirvaad Atta 5 kg", "category": "staples", "unit": "pack", "opening_stock": 20, "purchase_price": 195, "selling_price": 230, "reorder_point": 8, "lead_time_days": 2},
    {"product_name": "Fortune Mustard Oil 1 L", "category": "oil", "unit": "bottle", "opening_stock": 28, "purchase_price": 135, "selling_price": 160, "reorder_point": 10, "lead_time_days": 2},
    {"product_name": "Tata Sampann Toor Dal 1 kg", "category": "staples", "unit": "packet", "opening_stock": 24, "purchase_price": 115, "selling_price": 140, "reorder_point": 8, "lead_time_days": 2},
    {"product_name": "Parle-G Gold Biscuits 100 g", "category": "snacks", "unit": "packet", "opening_stock": 60, "purchase_price": 8, "selling_price": 10, "reorder_point": 20, "lead_time_days": 2},
    {"product_name": "Tata Tea Gold 250 g", "category": "beverages", "unit": "packet", "opening_stock": 22, "purchase_price": 112, "selling_price": 135, "reorder_point": 8, "lead_time_days": 3},
    {"product_name": "Madhur Pure Sugar 1 kg", "category": "staples", "unit": "packet", "opening_stock": 30, "purchase_price": 42, "selling_price": 50, "reorder_point": 10, "lead_time_days": 2},
    {"product_name": "Dettol Antiseptic Soap 125 g", "category": "personal_care", "unit": "packet", "opening_stock": 32, "purchase_price": 34, "selling_price": 42, "reorder_point": 10, "lead_time_days": 3},
    {"product_name": "Colgate Strong Teeth 200 g", "category": "personal_care", "unit": "packet", "opening_stock": 18, "purchase_price": 86, "selling_price": 105, "reorder_point": 6, "lead_time_days": 3},
]

_CITY_COORDS = {
    "pune": (18.5204, 73.8567),
    "mumbai": (19.0760, 72.8777),
    "nashik": (19.9975, 73.7898),
    "nagpur": (21.1458, 79.0882),
    "bengaluru": (12.9716, 77.5946),
    "delhi": (28.6139, 77.2090),
}


def get_sample_catalog() -> list[dict]:
    return [dict(item) for item in SAMPLE_CATALOG_PRODUCTS]


def _safe_normalize_unit(unit: str | None) -> str:
    key = (unit or "pack").strip().lower()
    if key in {"bag", "bags", "pouch", "pouches", "box", "boxes", "jar", "jars", "tin", "tins"}:
        key = "pack"
    return normalize_unit(key)


def _resolve_or_create_canonical(
    database: Database,
    connection,
    *,
    product_name: str,
    category: str,
    unit: str,
    brand: str | None = None,
    variant: str | None = None,
    package_size: Decimal | None = None,
    package_unit: str | None = None,
) -> int:
    clean_name = product_name.strip()
    if not clean_name:
        raise ValueError("Product name is required")
    norm_unit = _safe_normalize_unit(unit)
    existing = database.execute(
        connection,
        "SELECT canonical_product_id FROM canonical_products "
        "WHERE LOWER(TRIM(standard_name)) = LOWER(?) LIMIT 1",
        (clean_name,),
    ).fetchone()
    if existing is not None:
        return int(existing["canonical_product_id"])

    next_cid = int(
        database.execute(
            connection,
            "SELECT COALESCE(MAX(canonical_product_id), 1000) + 1 AS nid FROM canonical_products",
        ).fetchone()["nid"]
    )
    pkg_sz = package_size if (package_size is not None and package_size > 0) else Decimal("1")
    pkg_u = (package_unit or norm_unit).strip().lower()
    database.execute(
        connection,
        "INSERT INTO canonical_products "
        "(canonical_product_id, standard_name, brand, variant, package_size, package_unit, category, base_unit) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            next_cid,
            clean_name,
            (brand or "Unbranded").strip()[:80],
            (variant or "Standard").strip()[:80],
            pkg_sz,
            pkg_u,
            (category or "general").strip().lower(),
            norm_unit,
        ),
    )
    return next_cid


def _insert_shop_product_tx(
    database: Database,
    connection,
    shop_id: int,
    item: dict,
) -> int:
    name = str(item.get("product_name") or item.get("raw_name") or "").strip()
    if not name:
        raise ValueError("Product name cannot be blank")
    category = str(item.get("category") or "general").strip().lower() or "general"
    unit = _safe_normalize_unit(str(item.get("unit") or "packet"))
    barcode = str(item.get("barcode") or "").strip() or None
    brand = str(item.get("brand") or "").strip() or None
    variant = str(item.get("variant") or "").strip() or None
    pkg_size = Decimal(str(item["package_size"])) if item.get("package_size") else None
    pkg_unit = str(item.get("package_unit") or "").strip() or None
    opening_stock = Decimal(str(item.get("opening_stock") or item.get("initial_stock") or 0))
    purchase_price = Decimal(str(item.get("purchase_price") or item.get("procurement_cost") or 0))
    selling_price = Decimal(str(item.get("selling_price") or 0))
    reorder_point = Decimal(str(item.get("reorder_point") or item.get("min_stock") or 5))
    lead_time_days = int(item.get("lead_time_days") or 2)
    expiry_date = str(item.get("expiry_date") or "").strip() or None
    if expiry_date:
        date.fromisoformat(expiry_date)
    if any(not v.is_finite() or v < 0 for v in (opening_stock, purchase_price, selling_price, reorder_point)):
        raise ValueError(f"Stock quantities and prices for '{name}' must be zero or positive")

    if barcode:
        bc_dup = database.execute(
            connection,
            "SELECT shop_product_id FROM shop_products WHERE shop_id = ? AND barcode = ?",
            (shop_id, barcode),
        ).fetchone()
        if bc_dup is not None:
            raise IdempotencyConflict(f"Barcode {barcode} already exists in this shop")

    cid = _resolve_or_create_canonical(
        database,
        connection,
        product_name=name,
        category=category,
        unit=unit,
        brand=brand,
        variant=variant,
        package_size=pkg_size,
        package_unit=pkg_unit,
    )
    dup = database.execute(
        connection,
        "SELECT shop_product_id FROM shop_products WHERE shop_id = ? AND canonical_product_id = ?",
        (shop_id, cid),
    ).fetchone()
    if dup is not None:
        raise IdempotencyConflict(f"{name} already exists in this shop")

    next_sp = int(
        database.execute(
            connection,
            "SELECT COALESCE(MAX(shop_product_id), ?) + 1 AS nid FROM shop_products",
            (shop_id * 100,),
        ).fetchone()["nid"]
    )
    database.execute(
        connection,
        "INSERT INTO shop_products "
        "(shop_product_id, shop_id, canonical_product_id, raw_name, unit, barcode, lead_time_days, "
        "reorder_point, selling_price, procurement_cost) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (next_sp, shop_id, cid, name, unit, barcode, max(0, lead_time_days), reorder_point, selling_price, purchase_price),
    )
    database.execute(
        connection,
        "INSERT INTO inventory (shop_product_id, current_stock, reserved_stock) VALUES (?, ?, 0)",
        (next_sp, opening_stock),
    )
    if opening_stock > 0:
        database.execute(
            connection,
            "INSERT INTO inventory_movements "
            "(shop_product_id, movement_type, quantity_delta, reserved_delta, idempotency_key, request_hash, note) "
            "VALUES (?, 'initial_stock', ?, 0, ?, ?, ?)",
            (
                next_sp,
                opening_stock,
                f"init-{next_sp}-{int(time())}",
                hashlib.sha256(f"init|{next_sp}|{opening_stock}".encode()).hexdigest(),
                "Opening shop inventory setup",
            ),
        )
    if expiry_date and opening_stock > 0:
        database.execute(
            connection,
            "INSERT INTO inventory_lots "
            "(shop_product_id, lot_code, quantity, remaining_quantity, unit_cost, received_at, expiry_date, is_synthetic) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, FALSE)",
            (next_sp, f"LOT-{next_sp}-1", opening_stock, opening_stock, purchase_price, date.today().isoformat(), expiry_date),
        )
    return next_sp


def parse_catalog_csv_bytes(raw_bytes: bytes) -> tuple[list[dict], list[dict]]:
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("CSV file has no header row")
    items, errors = [], []
    for row_num, raw in enumerate(reader, start=2):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        name = row.get("product_name") or row.get("name") or row.get("product") or ""
        if not name:
            errors.append({"row": row_num, "error": "Missing product_name"})
            continue
        try:
            items.append({
                "product_name": name,
                "category": row.get("category") or "general",
                "unit": row.get("unit") or "packet",
                "opening_stock": float(row.get("opening_stock") or row.get("stock") or row.get("quantity") or 0),
                "purchase_price": float(row.get("purchase_price") or row.get("cost") or 0),
                "selling_price": float(row.get("selling_price") or row.get("price") or 0),
                "reorder_point": float(row.get("reorder_point") or row.get("min_stock") or 5),
                "expiry_date": row.get("expiry_date") or None,
            })
        except ValueError as exc:
            errors.append({"row": row_num, "error": str(exc)})
    return items, errors


def register_new_shop(database: Database, payload: dict) -> dict:
    owner_name = (payload.get("owner_name") or "").strip()
    contact_phone = (payload.get("contact_phone") or "").strip()
    email = (payload.get("email") or "").strip() or None
    shop_name = (payload.get("shop_name") or "").strip()
    city = (payload.get("city") or "").strip()
    state_name = (payload.get("state") or "").strip() or None
    pincode = (payload.get("pincode") or "").strip() or None
    address = (payload.get("address") or "").strip() or None
    category = (payload.get("category") or "General Kirana").strip()
    if not owner_name or not contact_phone or not shop_name or not city:
        raise ValueError("Owner name, mobile number, shop name, and city are required")

    lat = payload.get("latitude")
    lon = payload.get("longitude")
    if lat is None or lon is None:
        default_lat, default_lon = _CITY_COORDS.get(city.lower(), (18.5204, 73.8567))
        lat = default_lat
        lon = default_lon

    setup_mode = (payload.get("setup_mode") or "sample").lower()
    raw_products = list(payload.get("products") or [])
    if setup_mode == "sample" and not raw_products:
        raw_products = get_sample_catalog()

    raw_api_key = f"sk_shop_{secrets.token_urlsafe(24)}"
    key_digest = hashlib.sha256(raw_api_key.encode("utf-8")).hexdigest()

    with database.transaction() as connection:
        next_shop_id = int(
            database.execute(
                connection, "SELECT COALESCE(MAX(shop_id), 0) + 1 AS nid FROM shops"
            ).fetchone()["nid"]
        )
        database.execute(
            connection,
            "INSERT INTO shops "
            "(shop_id, name, city, state, pincode, address, category, timezone, "
            "latitude, longitude, size_tier, owner_name, contact_phone, email, is_synthetic) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'Asia/Kolkata', ?, ?, 'medium', ?, ?, ?, FALSE)",
            (
                next_shop_id,
                shop_name,
                city,
                state_name,
                pincode,
                address,
                category,
                float(lat),
                float(lon),
                owner_name,
                contact_phone,
                email,
            ),
        )
        database.execute(
            connection,
            "INSERT INTO shop_api_keys (shop_id, key_hash, key_name) VALUES (?, ?, 'owner-primary')",
            (next_shop_id, key_digest),
        )
        created_products = 0
        for item in raw_products:
            _insert_shop_product_tx(database, connection, next_shop_id, item)
            created_products += 1
        shop_row = database.execute(
            connection, f"SELECT {_SHOP_SELECT_COLS} FROM shops WHERE shop_id = ?", (next_shop_id,)
        ).fetchone()

    if created_products:
        refresh_alerts(database, next_shop_id, horizons=(7, 14, 30))

    return {
        "shop_id": next_shop_id,
        "api_key": raw_api_key,
        "shop": _shop_dict(shop_row),
        "products_initialized": created_products,
        "notice": "Save this Shop ID and API Key privately. Use Existing Shop Login anytime with these credentials.",
    }


def add_kirana_product(database: Database, shop_id: int, item: dict) -> dict:
    with database.transaction() as connection:
        shop = database.execute(connection, "SELECT shop_id FROM shops WHERE shop_id = ?", (shop_id,)).fetchone()
        if shop is None:
            raise InventoryNotFound(f"Unknown shop: {shop_id}")
        sp_id = _insert_shop_product_tx(database, connection, shop_id, item)
    refresh_alerts(database, shop_id, horizons=(7, 14, 30))
    return {"shop_id": shop_id, "shop_product_id": sp_id, "created": True}


def update_kirana_product(database: Database, shop_id: int, shop_product_id: int, item: dict) -> dict:
    with database.transaction() as connection:
        existing = database.execute(
            connection,
            "SELECT shop_product_id FROM shop_products WHERE shop_id = ? AND shop_product_id = ?",
            (shop_id, shop_product_id),
        ).fetchone()
        if existing is None:
            raise InventoryNotFound("Product not found in this shop")
        database.execute(
            connection,
            "UPDATE shop_products SET "
            "raw_name = COALESCE(?, raw_name), "
            "unit = COALESCE(?, unit), "
            "reorder_point = COALESCE(?, reorder_point), "
            "selling_price = COALESCE(?, selling_price), "
            "procurement_cost = COALESCE(?, procurement_cost), "
            "lead_time_days = COALESCE(?, lead_time_days) "
            "WHERE shop_id = ? AND shop_product_id = ?",
            (
                str(item["product_name"]).strip() if item.get("product_name") else None,
                _safe_normalize_unit(item["unit"]) if item.get("unit") else None,
                Decimal(str(item["reorder_point"])) if item.get("reorder_point") is not None else None,
                Decimal(str(item["selling_price"])) if item.get("selling_price") is not None else None,
                Decimal(str(item["purchase_price"])) if item.get("purchase_price") is not None else None,
                int(item["lead_time_days"]) if item.get("lead_time_days") is not None else None,
                shop_id,
                shop_product_id,
            ),
        )
    refresh_alerts(database, shop_id, horizons=(7, 14, 30))
    return {"shop_id": shop_id, "shop_product_id": shop_product_id, "updated": True}


def delete_kirana_product(database: Database, shop_id: int, shop_product_id: int) -> dict:
    with database.transaction() as connection:
        existing = database.execute(
            connection,
            "SELECT sp.shop_product_id, i.reserved_stock "
            "FROM shop_products sp JOIN inventory i USING (shop_product_id) "
            "WHERE sp.shop_id = ? AND sp.shop_product_id = ?",
            (shop_id, shop_product_id),
        ).fetchone()
        if existing is None:
            raise InventoryNotFound("Product not found in this shop")
        if float(existing["reserved_stock"] or 0) > 0:
            raise IdempotencyConflict("Cannot delete a product with stock reserved for an active order")
        active_tx = database.execute(
            connection,
            "SELECT COUNT(*) AS cnt FROM execution_lines l "
            "JOIN execution_transactions t USING (transaction_id) "
            "WHERE (l.source_product_id = ? OR l.destination_product_id = ?) "
            "AND t.state IN ('proposed', 'awaiting_approval', 'reserved', 'scheduled', 'dispatched', 'partially_delivered')",
            (shop_product_id, shop_product_id),
        ).fetchone()["cnt"]
        if int(active_tx) > 0:
            raise IdempotencyConflict("Cannot delete a product involved in an active transfer or order")

        for tbl in (
            "alerts",
            "geo_analytics",
            "forecasts",
            "inventory_lots",
            "inventory_movements",
            "historical_sales",
            "incoming_purchases",
            "unmet_demand",
            "inventory",
            "shop_products",
        ):
            try:
                database.execute(connection, f"DELETE FROM {tbl} WHERE shop_product_id = ?", (shop_product_id,))
            except Exception:
                pass
    return {"shop_id": shop_id, "shop_product_id": shop_product_id, "deleted": True}


def import_kirana_inventory_csv(database: Database, shop_id: int, raw_bytes: bytes) -> dict:
    items, parse_errors = parse_catalog_csv_bytes(raw_bytes)
    inserted = 0
    updated = 0
    errors = list(parse_errors)
    with database.transaction() as connection:
        for item in items:
            try:
                _insert_shop_product_tx(database, connection, shop_id, item)
                inserted += 1
            except IdempotencyConflict:
                existing = database.execute(
                    connection,
                    "SELECT shop_product_id FROM shop_products WHERE shop_id = ? AND LOWER(TRIM(raw_name)) = LOWER(?)",
                    (shop_id, item["product_name"].strip()),
                ).fetchone()
                if existing is not None:
                    database.execute(
                        connection,
                        "UPDATE shop_products SET selling_price = ?, procurement_cost = ?, reorder_point = ? "
                        "WHERE shop_product_id = ?",
                        (item["selling_price"], item["purchase_price"], item["reorder_point"], existing["shop_product_id"]),
                    )
                    updated += 1
            except Exception as exc:
                errors.append({"product": item["product_name"], "error": str(exc)})
    refresh_alerts(database, shop_id, horizons=(7, 14, 30))
    return {"inserted": inserted, "updated": updated, "errors": errors}


def list_kirana_suppliers(database: Database, shop_id: int) -> list[dict]:
    with database.connection() as connection:
        rows = database.execute(
            connection,
            "SELECT supplier_id, name, phone, email, city, lead_time_days, notes, created_at "
            "FROM shop_suppliers WHERE shop_id = ? ORDER BY name",
            (shop_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def upsert_kirana_supplier(database: Database, shop_id: int, payload: dict) -> dict:
    name = (payload.get("name") or "").strip()
    if not name:
        raise ValueError("Supplier name is required")
    supplier_id = payload.get("supplier_id")
    phone = (payload.get("phone") or "").strip() or None
    email = (payload.get("email") or "").strip() or None
    city = (payload.get("city") or "").strip() or None
    lead_days = max(0, int(payload.get("lead_time_days") or 2))
    notes = (payload.get("notes") or "").strip() or None

    with database.transaction() as connection:
        if supplier_id:
            res = database.execute(
                connection,
                "UPDATE shop_suppliers SET name = ?, phone = ?, email = ?, city = ?, lead_time_days = ?, notes = ? "
                "WHERE supplier_id = ? AND shop_id = ?",
                (name, phone, email, city, lead_days, notes, int(supplier_id), shop_id),
            )
            if res.rowcount != 1:
                raise InventoryNotFound("Supplier not found for this shop")
            sid = int(supplier_id)
        else:
            sid = int(
                database.execute(
                    connection, "SELECT COALESCE(MAX(supplier_id), 0) + 1 AS nid FROM shop_suppliers"
                ).fetchone()["nid"]
            )
            database.execute(
                connection,
                "INSERT INTO shop_suppliers (supplier_id, shop_id, name, phone, email, city, lead_time_days, notes) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (sid, shop_id, name, phone, email, city, lead_days, notes),
            )
        row = database.execute(
            connection,
            "SELECT supplier_id, name, phone, email, city, lead_time_days, notes, created_at "
            "FROM shop_suppliers WHERE supplier_id = ?",
            (sid,),
        ).fetchone()
    return dict(row)


def _road_waypoints(lon1: float, lat1: float, lon2: float, lat2: float, seed_idx: int) -> list[list[float]]:
    """Build smooth multi-segment corridor coordinates reflecting street turns between two shops."""
    dlon, dlat = lon2 - lon1, lat2 - lat1
    dist = max(0.0001, (dlon ** 2 + dlat ** 2) ** 0.5)
    # Normal vector perpendicular to line for realistic road-bend waypoints
    nx, ny = -dlat / dist, dlon / dist
    sign = 1.0 if seed_idx % 2 == 0 else -1.0
    offset = min(0.018, dist * 0.22) * sign
    p1 = [round(lon1, 6), round(lat1, 6)]
    p2 = [round(lon1 + dlon * 0.28 + nx * offset * 0.7, 6), round(lat1 + dlat * 0.28 + ny * offset * 0.7, 6)]
    p3 = [round(lon1 + dlon * 0.58 + nx * offset, 6), round(lat1 + dlat * 0.58 + ny * offset, 6)]
    p4 = [round(lon1 + dlon * 0.82 + nx * offset * 0.4, 6), round(lat1 + dlat * 0.82 + ny * offset * 0.4, 6)]
    p5 = [round(lon2, 6), round(lat2, 6)]
    return [p1, p2, p3, p4, p5]


def _transport_status_label(state: str, delivery_epoch: int | None, now_epoch: int) -> str:
    if state in ("completed", "delivered"):
        return "Delivered"
    if state in ("disputed", "partially_delivered"):
        return "Delayed"
    if state == "dispatched":
        if delivery_epoch and now_epoch > delivery_epoch + 900:
            return "Delayed"
        return "In Transit"
    if state == "scheduled":
        return "Ready for Pickup"
    if state == "reserved":
        return "Preparing"
    if state == "awaiting_approval":
        return "Preparing"
    return "Preparing"


def get_kirana_transport(
    database: Database,
    shop_id: int,
    *,
    days: int = 7,
    status_filter: str = "",
    heat_metric: str = "transfers",
    product_id: int | None = None,
    city: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> dict:
    cutoff_epoch = int(time()) - max(1, days) * 86400
    now_epoch = int(time())
    txs = list_transactions(database, f"shop:{shop_id}", limit=100)
    eff_start = start_date.isoformat() if start_date else (date.today() - timedelta(days=max(1, days))).isoformat()
    eff_end = end_date.isoformat() if end_date else date.today().isoformat()

    with database.connection() as connection:
        shops = database.execute(
            connection,
            f"SELECT {_SHOP_SELECT_COLS} FROM shops",
        ).fetchall()
        prod_names = {
            int(r["canonical_product_id"]): r["standard_name"]
            for r in database.execute(
                connection, "SELECT canonical_product_id, standard_name FROM canonical_products"
            ).fetchall()
        }
        inv_rows = database.execute(
            connection,
            "SELECT sp.shop_id, sp.canonical_product_id, cp.standard_name, sp.unit, "
            "sp.reorder_point, i.current_stock, i.reserved_stock "
            "FROM shop_products sp JOIN inventory i USING (shop_product_id) "
            "JOIN canonical_products cp USING (canonical_product_id)"
            + (" WHERE sp.canonical_product_id = ?" if product_id is not None else ""),
            ([product_id] if product_id is not None else []),
        ).fetchall()
        geo_rows = database.execute(
            connection,
            "SELECT sp.shop_id, sp.canonical_product_id, cp.standard_name, sp.unit, "
            "g.shortage, g.transferable, g.predicted "
            "FROM geo_analytics g JOIN shop_products sp USING (shop_product_id) "
            "JOIN canonical_products cp USING (canonical_product_id) "
            "WHERE g.horizon_days = 7 AND g.recorded_day = ("
            "SELECT MAX(g2.recorded_day) FROM geo_analytics g2 WHERE g2.shop_product_id = g.shop_product_id AND g2.horizon_days = 7)"
            + (" AND sp.canonical_product_id = ?" if product_id is not None else ""),
            ([product_id] if product_id is not None else []),
        ).fetchall()
        sales_rows = database.execute(
            connection,
            "SELECT sp.shop_id, COALESCE(SUM(h.quantity_sold), 0) AS qty "
            "FROM historical_sales h JOIN shop_products sp USING (shop_product_id) "
            "WHERE h.sale_date >= ? AND h.sale_date <= ?"
            + (" AND sp.canonical_product_id = ?" if product_id is not None else "")
            + " GROUP BY sp.shop_id",
            ([eff_start, eff_end, product_id] if product_id is not None else [eff_start, eff_end]),
        ).fetchall()
        unmet_rows = database.execute(
            connection,
            "SELECT u.shop_id, COALESCE(SUM(u.unmet_quantity), 0) AS qty "
            "FROM unmet_demand u LEFT JOIN shop_products sp USING (shop_product_id) "
            "WHERE u.occurred_at >= ? AND u.occurred_at <= ?"
            + (" AND sp.canonical_product_id = ?" if product_id is not None else "")
            + " GROUP BY u.shop_id",
            ([eff_start, eff_end, product_id] if product_id is not None else [eff_start, eff_end]),
        ).fetchall()

    all_shops = {int(s["shop_id"]): dict(s) for s in shops}
    me = all_shops.get(shop_id)
    if me is None:
        raise InventoryNotFound(f"Unknown shop: {shop_id}")
    me_demo = bool(me.get("is_synthetic")) or str(me.get("name") or "").startswith("[DEMO DATA]")
    city_filter = city.strip().casefold() if city and city.strip() else None

    shop_by_id = {
        sid: s
        for sid, s in all_shops.items()
        if (bool(s.get("is_synthetic")) or str(s.get("name") or "").startswith("[DEMO DATA]")) == me_demo
        and (sid == shop_id or city_filter is None or str(s.get("city") or "").strip().casefold() == city_filter)
    }

    stock_by_shop = {}
    items_by_shop = {}
    live_surplus_by_shop = {}
    live_shortage_by_shop = {}
    for ir in inv_rows:
        sid = int(ir["shop_id"])
        if sid not in shop_by_id:
            continue
        avail = max(0.0, float(ir["current_stock"] or 0) - float(ir["reserved_stock"] or 0))
        reorder = float(ir["reorder_point"] or 0)
        stock_by_shop[sid] = stock_by_shop.get(sid, 0.0) + max(0.0, float(ir["current_stock"] or 0))
        items_by_shop.setdefault(sid, []).append({
            "product_name": ir["standard_name"],
            "available_stock": round(avail, 1),
            "unit": ir["unit"],
        })
        if avail > reorder:
            live_surplus_by_shop[sid] = live_surplus_by_shop.get(sid, 0.0) + (avail - reorder)
        elif avail <= reorder:
            live_shortage_by_shop[sid] = live_shortage_by_shop.get(sid, 0.0) + max(1.0, reorder - avail)

    surplus_by_shop = {}
    surplus_units_by_shop = {}
    shortage_by_shop = {}
    shortage_items_by_shop = {}
    predicted_by_shop = {}
    for g in geo_rows:
        sid = int(g["shop_id"])
        if sid not in shop_by_id:
            continue
        if float(g["transferable"] or 0) > 0:
            surplus_by_shop[sid] = surplus_by_shop.get(sid, 0) + 1
            surplus_units_by_shop[sid] = surplus_units_by_shop.get(sid, 0.0) + float(g["transferable"] or 0)
        sh_qty = max(0.0, float(g["shortage"] or 0))
        if sh_qty > 0:
            shortage_items_by_shop.setdefault(sid, []).append({
                "product_name": g["standard_name"],
                "shortage_qty": round(sh_qty, 1),
                "unit": g["unit"],
            })
        shortage_by_shop[sid] = shortage_by_shop.get(sid, 0.0) + sh_qty
        predicted_by_shop[sid] = predicted_by_shop.get(sid, 0.0) + max(0.0, float(g["predicted"] or 0))

    # Ensure shops with live stock above protected minimum (or below reorder point) reflect accurate map status & heat even before 14d forecast build-up
    for sid in shop_by_id:
        if surplus_by_shop.get(sid, 0) == 0 and live_surplus_by_shop.get(sid, 0.0) > 0:
            surplus_by_shop[sid] = 1
            surplus_units_by_shop[sid] = live_surplus_by_shop[sid]
        if shortage_by_shop.get(sid, 0.0) == 0 and live_shortage_by_shop.get(sid, 0.0) > 0:
            shortage_by_shop[sid] = live_shortage_by_shop[sid]
    sales_by_shop = {int(r["shop_id"]): float(r["qty"] or 0) for r in sales_rows}
    unmet_by_shop = {int(r["shop_id"]): float(r["qty"] or 0) for r in unmet_rows}
    observed_demand_by_shop = {
        sid: sales_by_shop.get(sid, 0.0) + unmet_by_shop.get(sid, 0.0)
        for sid in shop_by_id
    }

    deliveries = []
    route_features = []
    vehicle_features = []
    transfer_activity_by_shop = {}
    delivery_activity_by_shop = {}
    total_distance_km = 0.0
    total_value_paise = 0

    for idx, tx in enumerate(txs):
        first_line = tx.lines[0] if tx.lines else None
        if not first_line:
            continue
        if tx.state in ("rejected", "cancelled", "expired", "failed"):
            continue
        line_epoch = first_line.pickup_epoch or first_line.delivery_epoch or now_epoch
        if line_epoch < cutoff_epoch and tx.state == "completed":
            continue

        src_id = first_line.source_shop_id
        dst_id = first_line.destination_shop_id
        if src_id:
            transfer_activity_by_shop[src_id] = transfer_activity_by_shop.get(src_id, 0) + 1
        transfer_activity_by_shop[dst_id] = transfer_activity_by_shop.get(dst_id, 0) + 1
        if tx.state in ("dispatched", "delivered", "completed"):
            if src_id:
                delivery_activity_by_shop[src_id] = delivery_activity_by_shop.get(src_id, 0) + 1
            delivery_activity_by_shop[dst_id] = delivery_activity_by_shop.get(dst_id, 0) + 1

        src = shop_by_id.get(src_id) if src_id else None
        dst = shop_by_id.get(dst_id)
        if not src or not dst or src["latitude"] is None or dst["latitude"] is None:
            continue

        st_label = _transport_status_label(tx.state, first_line.delivery_epoch, now_epoch)
        if status_filter and st_label.lower() != status_filter.strip().lower():
            continue

        lat1, lon1 = float(src["latitude"]), float(src["longitude"])
        lat2, lon2 = float(dst["latitude"]), float(dst["longitude"])
        dist_km = round(
            haversine_km(
                SimpleNamespace(latitude=lat1, longitude=lon1),
                SimpleNamespace(latitude=lat2, longitude=lon2),
            ),
            1,
        )
        eta_min = max(8, int(round(dist_km / 24.0 * 60.0)))
        dlv_id = f"DLV-{1040 + idx}"
        direction = "outgoing" if src_id == shop_id else "incoming"
        coords = _road_waypoints(lon1, lat1, lon2, lat2, idx)
        qty = float(sum(l.quantity for l in tx.lines))
        prod_label = prod_names.get(first_line.canonical_product_id, "Stock Item")
        val_paise = sum((l.obligations_paise if l.obligations_paise is not None else (l.product_paise or 0)) for l in tx.lines)
        total_distance_km += dist_km
        total_value_paise += val_paise

        deliveries.append({
            "delivery_id": dlv_id,
            "transaction_id": tx.transaction_id,
            "state": tx.state,
            "version": tx.version,
            "status_label": st_label,
            "direction": direction,
            "origin_shop": src["name"].replace("[DEMO DATA] ", ""),
            "destination_shop": dst["name"].replace("[DEMO DATA] ", ""),
            "origin_shop_id": src_id,
            "destination_shop_id": dst_id,
            "product_name": prod_label,
            "quantity": qty,
            "unit": first_line.unit,
            "distance_km": dist_km,
            "eta_label": "Delivered" if st_label == "Delivered" else f"{eta_min} min",
            "total_paise": val_paise,
            "vehicle_label": dlv_id,
            "center": [round((lon1 + lon2) / 2, 6), round((lat1 + lat2) / 2, 6)],
            "can_confirm_delivery": dst_id == shop_id and tx.state in ("dispatched", "partially_delivered"),
        })

        route_features.append({
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": coords},
            "properties": {
                "delivery_id": dlv_id,
                "transaction_id": tx.transaction_id,
                "direction": direction,
                "status_label": st_label,
                "product_name": prod_label,
                "origin_shop": src["name"].replace("[DEMO DATA] ", ""),
                "destination_shop": dst["name"].replace("[DEMO DATA] ", ""),
                "distance_km": dist_km,
                "eta_label": "Delivered" if st_label == "Delivered" else f"{eta_min} min",
            },
        })

        # Interpolate active vehicle marker along the multi-segment route
        v_coord = coords[2] if st_label in ("In Transit", "Delayed", "Picked Up") else (coords[4] if st_label == "Delivered" else coords[0])
        vehicle_features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": v_coord},
            "properties": {
                "delivery_id": dlv_id,
                "transaction_id": tx.transaction_id,
                "status_label": st_label,
                "product_name": prod_label,
                "quantity": qty,
                "unit": first_line.unit,
                "origin_shop": src["name"].replace("[DEMO DATA] ", ""),
                "destination_shop": dst["name"].replace("[DEMO DATA] ", ""),
                "eta_label": "Delivered" if st_label == "Delivered" else f"{eta_min} min",
            },
        })

    shop_features = []
    heat_features = []
    my_lat = float(me["latitude"]) if me["latitude"] is not None else 18.5204
    my_lon = float(me["longitude"]) if me["longitude"] is not None else 73.8567

    missing_coords_shops = []
    for sid, s in shop_by_id.items():
        if s["latitude"] is None or s["longitude"] is None:
            missing_coords_shops.append({"shop_id": sid, "name": s["name"].replace("[DEMO DATA] ", ""), "city": s.get("city")})
            continue
        lat, lon = float(s["latitude"]), float(s["longitude"])
        dist = round(
            haversine_km(
                SimpleNamespace(latitude=my_lat, longitude=my_lon),
                SimpleNamespace(latitude=lat, longitude=lon),
            ),
            1,
        )
        clean_name = s["name"].replace("[DEMO DATA] ", "")
        top_items = sorted(items_by_shop.get(sid, []), key=lambda x: -x["available_stock"])[:5]
        needed_items = sorted(shortage_items_by_shop.get(sid, []), key=lambda x: -x["shortage_qty"])[:4]
        s_items_cnt = len(items_by_shop.get(sid, []))
        surp_cnt = surplus_by_shop.get(sid, 0)
        sh_units = round(shortage_by_shop.get(sid, 0.0), 1)
        if sid == shop_id:
            shop_status = "me"
        elif s_items_cnt == 0:
            shop_status = "inactive"
        elif sh_units > 0 and surp_cnt == 0:
            shop_status = "critical_shortage"
        elif sh_units > 0:
            shop_status = "low_stock"
        elif surp_cnt > 0:
            shop_status = "surplus"
        else:
            shop_status = "healthy"
        est_deliv_inr = round(max(25.0, dist * 10.0), 0) if sid != shop_id else 0.0
        opp_score = float(surplus_units_by_shop.get(sid, 0.0) if sid != shop_id else 0.0) + (
            float(sh_units) if sid != shop_id else 0.0
        )
        shop_features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [lon, lat]},
            "properties": {
                "shop_id": sid,
                "name": clean_name,
                "city": s["city"],
                "address": s.get("address") or s["city"],
                "category": s.get("category") or "General Kirana",
                "is_me": sid == shop_id,
                "shop_status": shop_status,
                "distance_km": dist,
                "estimated_delivery_cost_inr": est_deliv_inr,
                "total_stock_units": round(stock_by_shop.get(sid, 0.0), 1),
                "surplus_items": surp_cnt,
                "surplus_units": round(surplus_units_by_shop.get(sid, 0.0), 1),
                "shortage_units": sh_units,
                "observed_demand_units": round(observed_demand_by_shop.get(sid, 0.0), 1),
                "predicted_demand_units": round(predicted_by_shop.get(sid, 0.0), 1),
                "top_items": top_items,
                "needed_items": needed_items,
                "transfer_opportunities_count": surp_cnt if sid != shop_id else len(deliveries),
            },
        })

        weight = 0.0
        if heat_metric == "transfers":
            weight = float(transfer_activity_by_shop.get(sid, 0) + surplus_by_shop.get(sid, 0) * 0.25)
        elif heat_metric == "deliveries":
            weight = float(delivery_activity_by_shop.get(sid, 0))
        elif heat_metric == "inventory_stock":
            weight = float(stock_by_shop.get(sid, 0.0))
        elif heat_metric == "surplus":
            weight = float(surplus_units_by_shop.get(sid, 0.0))
        elif heat_metric in ("demand", "demand_observed"):
            weight = float(observed_demand_by_shop.get(sid, 0.0))
        elif heat_metric == "demand_predicted":
            weight = float(predicted_by_shop.get(sid, 0.0))
        elif heat_metric == "shortages":
            weight = float(shortage_by_shop.get(sid, 0.0))
        elif heat_metric == "opportunities":
            weight = opp_score
        if weight > 0:
            heat_features.append({
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [lon, lat]},
                "properties": {
                    "weight": weight,
                    "shop_id": sid,
                    "shop_name": clean_name,
                    "city": s["city"],
                    "metric": heat_metric,
                    "shortage_units": sh_units,
                    "surplus_units": round(surplus_units_by_shop.get(sid, 0.0), 1),
                    "observed_demand": round(observed_demand_by_shop.get(sid, 0.0), 1),
                },
            })

    # Normalize heatmap weights 0..1 cleanly from real DB values
    if heat_features:
        max_w = max(f["properties"]["weight"] for f in heat_features) or 1.0
        for f in heat_features:
            f["properties"]["intensity"] = round(f["properties"]["weight"] / max_w, 3)

    delivered_cnt = sum(1 for d in deliveries if d["status_label"] == "Delivered")
    transit_cnt = sum(1 for d in deliveries if d["status_label"] in ("In Transit", "Picked Up"))
    delayed_cnt = sum(1 for d in deliveries if d["status_label"] == "Delayed")
    active_cnt = sum(1 for d in deliveries if d["status_label"] != "Delivered")

    cities = sorted({str(s.get("city") or "").strip() for s in all_shops.values() if (bool(s.get("is_synthetic")) or str(s.get("name") or "").startswith("[DEMO DATA]")) == me_demo and s.get("city")})
    return {
        "shop": _shop_dict(me),
        "days": days,
        "heat_metric": heat_metric,
        "available_cities": cities,
        "available_products": [{"canonical_product_id": cid, "product_name": pname} for cid, pname in sorted(prod_names.items(), key=lambda x: x[1])],
        "missing_coordinates_shops": missing_coords_shops,
        "shop_has_coordinates": me["latitude"] is not None and me["longitude"] is not None,
        "summary": {
            "active_deliveries": active_cnt,
            "delivered": delivered_cnt,
            "in_transit": transit_cnt,
            "delayed": delayed_cnt,
            "total_route_distance_km": round(total_distance_km, 1),
            "estimated_delivery_value_paise": total_value_paise,
        },
        "deliveries": deliveries,
        "shops_geojson": {"type": "FeatureCollection", "features": shop_features},
        "routes_geojson": {"type": "FeatureCollection", "features": route_features},
        "vehicles_geojson": {"type": "FeatureCollection", "features": vehicle_features},
        "heatmap_geojson": {
            "type": "FeatureCollection",
            "features": heat_features,
            "empty_reason": None if heat_features else "No geographical activity recorded for this heatmap filter.",
        },
    }


def dispatch_or_confirm_kirana_transport(
    database: Database, shop_id: int, transaction_id: str, action: str
) -> dict:
    if action == "confirm_delivery":
        return confirm_kirana_delivery(database, shop_id, transaction_id)
    raise ValueError(f"Unsupported transport action: {action}")


_CITY_FALLBACK_CENTERS = {
    "pune": (18.5204, 73.8567, "Pune, Maharashtra, India (City Center Approximate)"),
    "mumbai": (19.0760, 72.8777, "Mumbai, Maharashtra, India (City Center Approximate)"),
    "bengaluru": (12.9716, 77.5946, "Bengaluru, Karnataka, India (City Center Approximate)"),
    "bangalore": (12.9716, 77.5946, "Bengaluru, Karnataka, India (City Center Approximate)"),
    "delhi": (28.6139, 77.2090, "New Delhi, Delhi, India (City Center Approximate)"),
    "hyderabad": (17.3850, 78.4867, "Hyderabad, Telangana, India (City Center Approximate)"),
    "chennai": (13.0827, 80.2707, "Chennai, Tamil Nadu, India (City Center Approximate)"),
    "nashik": (19.9975, 73.7898, "Nashik, Maharashtra, India (City Center Approximate)"),
    "nagpur": (21.1458, 79.0882, "Nagpur, Maharashtra, India (City Center Approximate)"),
    "ahmedabad": (23.0225, 72.5714, "Ahmedabad, Gujarat, India (City Center Approximate)"),
}


def geocode_shop_address(address: str | None, city: str, pincode: str | None = None) -> dict:
    """Resolve address to coordinates with explicit provenance for user confirmation."""
    parts = [p.strip() for p in (address or "", city or "", pincode or "", "India") if p and p.strip()]
    query = ", ".join(parts)
    try:
        req = UrlRequest(
            f"https://nominatim.openstreetmap.org/search?{urlencode({'q': query, 'format': 'json', 'limit': 1})}",
            headers={"User-Agent": "StockMesh-KiranaGeo/1.0"},
        )
        with urlopen(req, timeout=4.0) as resp:
            hits = json.loads(resp.read().decode("utf-8"))
        if hits:
            return {
                "found": True,
                "latitude": round(float(hits[0]["lat"]), 6),
                "longitude": round(float(hits[0]["lon"]), 6),
                "display_name": hits[0].get("display_name") or query,
                "source": "nominatim_geocoder",
                "requires_confirmation": True,
            }
    except Exception:
        pass

    fallback = _CITY_FALLBACK_CENTERS.get((city or "").strip().casefold())
    if fallback:
        return {
            "found": True,
            "latitude": fallback[0],
            "longitude": fallback[1],
            "display_name": fallback[2],
            "source": "city_center_fallback_needs_pin_adjust",
            "requires_confirmation": True,
        }
    return {
        "found": False,
        "latitude": None,
        "longitude": None,
        "display_name": query,
        "source": "unavailable",
        "requires_confirmation": True,
        "message": "Geocoding service unreachable and city not in offline directory. Please click the map to set your shop pin.",
    }


def bulk_update_kirana_inventory(database: Database, shop_id: int, updates: list[dict]) -> dict:
    """Validate and apply bulk inventory adjustments with mandatory audit reasons."""
    applied = []
    errors = []
    for row in updates:
        sp_id = int(row["shop_product_id"])
        mode = str(row["mode"]).strip().lower()
        qty = Decimal(str(row["quantity"]))
        reason = str(row.get("reason") or "").strip()
        if not reason:
            errors.append({"shop_product_id": sp_id, "error": "Adjustment reason is required"})
            continue
        with database.connection() as connection:
            sp = database.execute(
                connection,
                "SELECT sp.shop_product_id, sp.shop_id, i.current_stock, i.reserved_stock "
                "FROM shop_products sp JOIN inventory i USING (shop_product_id) WHERE sp.shop_product_id = ?",
                (sp_id,),
            ).fetchone()
        if sp is None or int(sp["shop_id"]) != shop_id:
            errors.append({"shop_product_id": sp_id, "error": "Product does not belong to this shop"})
            continue

        cur = Decimal(str(sp["current_stock"]))
        res = Decimal(str(sp["reserved_stock"]))
        avail = cur - res
        idem = f"kirana-bulk-{shop_id}-{sp_id}-{mode}-{int(time() * 1000)}"
        try:
            if mode == "set":
                if qty < res:
                    raise InsufficientStock(f"Cannot set stock below reserved orders ({res})")
                out = set_inventory_count(database, sp_id, qty, idempotency_key=idem, note=f"Count Correction: {reason}")
            elif mode == "add":
                out = apply_inventory_operation(database, sp_id, "purchase", qty, idempotency_key=idem, note=f"Stock Added: {reason}")
            elif mode in ("damaged", "expired"):
                if qty > avail:
                    raise InsufficientStock(f"Cannot deduct {qty} above available stock ({avail})")
                out = apply_inventory_operation(database, sp_id, "waste", qty, idempotency_key=idem, note=f"{mode.title()} Stock: {reason}")
            elif mode == "reduce":
                if qty > avail:
                    raise InsufficientStock(f"Cannot reduce {qty} above available stock ({avail})")
                out = apply_inventory_operation(database, sp_id, "adjustment", -qty, idempotency_key=idem, note=f"Stock Reduced: {reason}")
            else:
                raise ValueError(f"Unsupported adjustment mode: {mode}")
            applied.append(out)
        except Exception as exc:
            errors.append({"shop_product_id": sp_id, "error": str(exc)})

    if applied:
        refresh_alerts(database, shop_id, horizons=(7, 14, 30))
    return {"shop_id": shop_id, "updated_count": len(applied), "updated": applied, "errors": errors}

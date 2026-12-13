"""Kirana-first business services built on top of StockMesh core engines."""

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
from math import ceil, sqrt
import secrets
from time import time
from types import SimpleNamespace

from stockmesh.analytics.business_common import as_date, number, paise
from stockmesh.analytics.business_report import business_report
from stockmesh.analytics.business_schemas import ReportFilters
from stockmesh.api.execution_schemas import (
    ApprovalRequest,
    DeliveryRequest,
    LineRequest,
    ProposalRequest,
    SettlementRequest,
    TokenRequest,
)
from stockmesh.db.database import Database
from stockmesh.optimization.geography import haversine_km
from stockmesh.services.analysis import analyze_shop_inventory, refresh_alerts
from stockmesh.services.execution import execute
from stockmesh.services.execution_handover import issue_token
from stockmesh.services.execution_plan import create_proposal
from stockmesh.services.execution_store import ADMIN, ExecutionConflict
from stockmesh.services.execution_views import audit_history, list_transactions, transaction_view
from stockmesh.services.inventory import InventoryNotFound


SESSION_COOKIE_NAME = "stockmesh_session"
SESSION_TTL_DAYS = 7
IST = timezone(timedelta(hours=5, minutes=30))

FORECAST_STATUS_LABELS = {
    "TRAINED": "Smart Prediction Active",
    "BASELINE": "Standard Sales Estimate",
    "INSUFFICIENT_DATA": "Needs More Sales History",
    "FAILED": "Prediction Temporarily Unavailable",
}


_SHOP_SELECT_COLS = (
    "shop_id, name, city, state, pincode, address, category, "
    "latitude, longitude, size_tier, owner_name, contact_phone, email, is_synthetic"
)


def _shop_dict(row) -> dict:
    d = dict(row)
    return {
        "shop_id": int(d["shop_id"]),
        "name": d["name"],
        "city": d.get("city"),
        "state": d.get("state"),
        "pincode": d.get("pincode"),
        "address": d.get("address"),
        "category": d.get("category"),
        "latitude": float(d["latitude"]) if d.get("latitude") is not None else None,
        "longitude": float(d["longitude"]) if d.get("longitude") is not None else None,
        "size_tier": d.get("size_tier") or "medium",
        "owner_name": d.get("owner_name"),
        "contact_phone": d.get("contact_phone"),
        "email": d.get("email"),
        "is_synthetic": bool(d.get("is_synthetic")) or str(d.get("name") or "").startswith("[DEMO DATA]"),
        "mode": "demo" if (bool(d.get("is_synthetic")) or str(d.get("name") or "").startswith("[DEMO DATA]")) else "real",
    }


def create_shop_session(
    database: Database,
    *,
    shop_id: int,
    api_key: str,
    owner_name: str | None = None,
    contact_phone: str | None = None,
) -> dict:
    """Validate shop credentials and issue a database-backed session token."""
    token = api_key.strip()
    if not token:
        raise ValueError("API key is required")
    key_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc)
    expires = now + timedelta(days=SESSION_TTL_DAYS)
    raw_session = secrets.token_urlsafe(32)
    session_hash = hashlib.sha256(raw_session.encode("utf-8")).hexdigest()

    with database.transaction() as connection:
        shop = database.execute(
            connection,
            f"SELECT {_SHOP_SELECT_COLS} FROM shops WHERE shop_id = ?",
            (shop_id,),
        ).fetchone()
        if shop is None:
            raise InventoryNotFound(f"Shop #{shop_id} was not found")

        key_row = database.execute(
            connection,
            "SELECT api_key_id, shop_id FROM shop_api_keys "
            "WHERE key_hash = ? AND revoked_at IS NULL",
            (key_digest,),
        ).fetchone()
        if key_row is None or int(key_row["shop_id"]) != int(shop_id):
            raise PermissionError("Invalid Shop ID or API key")

        if owner_name is not None or contact_phone is not None:
            database.execute(
                connection,
                "UPDATE shops SET owner_name = COALESCE(?, owner_name), "
                "contact_phone = COALESCE(?, contact_phone) WHERE shop_id = ?",
                (
                    owner_name.strip() if owner_name and owner_name.strip() else None,
                    contact_phone.strip() if contact_phone and contact_phone.strip() else None,
                    shop_id,
                ),
            )
            shop = database.execute(
                connection,
                f"SELECT {_SHOP_SELECT_COLS} FROM shops WHERE shop_id = ?",
                (shop_id,),
            ).fetchone()

        database.execute(
            connection,
            "INSERT INTO shop_sessions (token_hash, shop_id, api_key_id, expires_at) "
            "VALUES (?, ?, ?, ?)",
            (session_hash, shop_id, key_row["api_key_id"], expires.isoformat()),
        )

    return {
        "session_token": raw_session,
        "expires_at": expires.isoformat(),
        "shop": _shop_dict(shop),
    }


def resolve_shop_session(database: Database, raw_session: str | None) -> dict | None:
    """Resolve an active, unrevoked, unexpired HTTP-only session token."""
    if not raw_session:
        return None
    session_hash = hashlib.sha256(raw_session.encode("utf-8")).hexdigest()
    with database.connection() as connection:
        row = database.execute(
            connection,
            "SELECT s.session_id, s.shop_id, s.expires_at, "
            "sh.name, sh.city, sh.state, sh.pincode, sh.address, sh.category, "
            "sh.latitude, sh.longitude, sh.size_tier, sh.owner_name, sh.contact_phone, "
            "sh.email, sh.is_synthetic "
            "FROM shop_sessions s "
            "JOIN shops sh USING (shop_id) "
            "LEFT JOIN shop_api_keys k ON k.api_key_id = s.api_key_id "
            "WHERE s.token_hash = ? AND s.revoked_at IS NULL "
            "AND (s.api_key_id IS NULL OR k.revoked_at IS NULL)",
            (session_hash,),
        ).fetchone()
    if row is None:
        return None
    expires_at = datetime.fromisoformat(str(row["expires_at"]).replace("Z", "+00:00"))
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= datetime.now(timezone.utc):
        return None
    out = _shop_dict(row)
    out["session_id"] = int(row["session_id"])
    out["expires_at"] = expires_at.isoformat()
    return out


def revoke_shop_session(database: Database, raw_session: str | None) -> None:
    if not raw_session:
        return
    session_hash = hashlib.sha256(raw_session.encode("utf-8")).hexdigest()
    with database.transaction() as connection:
        database.execute(
            connection,
            "UPDATE shop_sessions SET revoked_at = CURRENT_TIMESTAMP "
            "WHERE token_hash = ? AND revoked_at IS NULL",
            (session_hash,),
        )


def update_shop_profile(
    database: Database,
    shop_id: int,
    *,
    name: str | None = None,
    city: str | None = None,
    state: str | None = None,
    pincode: str | None = None,
    address: str | None = None,
    category: str | None = None,
    owner_name: str | None = None,
    contact_phone: str | None = None,
    email: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
) -> dict:
    with database.transaction() as connection:
        existing = database.execute(
            connection, "SELECT shop_id FROM shops WHERE shop_id = ?", (shop_id,)
        ).fetchone()
        if existing is None:
            raise InventoryNotFound(f"Unknown shop: {shop_id}")
        clean = lambda v: v.strip() if v and v.strip() else None
        database.execute(
            connection,
            "UPDATE shops SET "
            "name = COALESCE(?, name), "
            "city = COALESCE(?, city), "
            "state = COALESCE(?, state), "
            "pincode = COALESCE(?, pincode), "
            "address = COALESCE(?, address), "
            "category = COALESCE(?, category), "
            "owner_name = ?, "
            "contact_phone = ?, "
            "email = COALESCE(?, email), "
            "latitude = COALESCE(?, latitude), "
            "longitude = COALESCE(?, longitude) "
            "WHERE shop_id = ?",
            (
                clean(name),
                clean(city),
                clean(state),
                clean(pincode),
                clean(address),
                clean(category),
                clean(owner_name),
                clean(contact_phone),
                clean(email),
                latitude,
                longitude,
                shop_id,
            ),
        )
        row = database.execute(
            connection,
            f"SELECT {_SHOP_SELECT_COLS} FROM shops WHERE shop_id = ?",
            (shop_id,),
        ).fetchone()
    return _shop_dict(row)


def _lot_summary_by_product(database: Database, shop_id: int, today: date) -> dict[int, dict]:
    with database.connection() as connection:
        rows = database.execute(
            connection,
            "SELECT l.shop_product_id, l.remaining_quantity, l.received_at, l.expiry_date "
            "FROM inventory_lots l JOIN shop_products sp USING (shop_product_id) "
            "WHERE sp.shop_id = ? AND l.remaining_quantity > 0",
            (shop_id,),
        ).fetchall()
    summary: dict[int, dict] = {}
    for row in rows:
        sp_id = int(row["shop_product_id"])
        qty = float(row["remaining_quantity"])
        entry = summary.setdefault(
            sp_id,
            {"near_expiry_qty": 0.0, "earliest_expiry": None, "weighted_age_sum": 0.0, "total_qty": 0.0},
        )
        if row["expiry_date"] is not None:
            exp_day = as_date(row["expiry_date"])
            if (exp_day - today).days <= 14:
                entry["near_expiry_qty"] += qty
            if entry["earliest_expiry"] is None or exp_day < entry["earliest_expiry"]:
                entry["earliest_expiry"] = exp_day
        rec_day = as_date(str(row["received_at"])[:10])
        entry["weighted_age_sum"] += qty * max(0, (today - rec_day).days)
        entry["total_qty"] += qty
    for entry in summary.values():
        entry["avg_age_days"] = (
            round(entry["weighted_age_sum"] / entry["total_qty"], 1) if entry["total_qty"] > 0 else None
        )
        entry["earliest_expiry"] = entry["earliest_expiry"].isoformat() if entry["earliest_expiry"] else None
    return summary


def _waste_by_product(database: Database, shop_id: int, days: int = 30) -> dict[int, float]:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with database.connection() as connection:
        rows = database.execute(
            connection,
            "SELECT m.shop_product_id, SUM(-m.quantity_delta) AS wasted "
            "FROM inventory_movements m JOIN shop_products sp USING (shop_product_id) "
            "WHERE sp.shop_id = ? AND m.movement_type = 'waste' AND m.occurred_at >= ? "
            "GROUP BY m.shop_product_id",
            (shop_id, cutoff),
        ).fetchall()
    return {int(r["shop_product_id"]): float(r["wasted"] or 0) for r in rows}


def _simple_status(item: dict, near_expiry_qty: float) -> str:
    if item["available_stock"] <= 0:
        return "Out of Stock"
    if near_expiry_qty > 0:
        return "Near Expiry"
    min_keep = max(float(item["safety_stock"]), float(item["reorder_point"]))
    if item["shortage"] > 0 or item["available_stock"] < min_keep:
        return "Running Low"
    if item["transferable_surplus"] > 0:
        return "Extra Stock"
    return "Healthy"


def _simple_status_tone(status: str) -> str:
    return {
        "Healthy": "green",
        "Running Low": "orange",
        "Out of Stock": "red",
        "Extra Stock": "blue",
        "Near Expiry": "purple",
    }.get(status, "grey")


def _build_inventory_items(database: Database, shop_id: int, report: dict) -> list[dict]:
    today = date.today()
    lots = _lot_summary_by_product(database, shop_id, today)
    wastes = _waste_by_product(database, shop_id, days=30)
    with database.connection() as connection:
        age_rows = {
            int(r["shop_product_id"]): r
            for r in database.execute(
                connection,
                "SELECT h.shop_product_id, MIN(h.sale_date) AS first_sale, "
                "MAX(CASE WHEN h.quantity_sold > 0 THEN h.sale_date END) AS last_sale "
                "FROM historical_sales h JOIN shop_products sp USING (shop_product_id) "
                "WHERE sp.shop_id = ? GROUP BY h.shop_product_id",
                (shop_id,),
            ).fetchall()
        }
    items = []
    for prod in report["products"]:
        sp_id = int(prod["shop_product_id"])
        lot = lots.get(sp_id, {})
        near_exp = float(lot.get("near_expiry_qty", 0.0))
        status = _simple_status(prod, near_exp)
        age_info = age_rows.get(sp_id)
        days_since_sale = (
            (today - as_date(age_info["last_sale"])).days
            if age_info and age_info["last_sale"]
            else None
        )
        days_stored = lot.get("avg_age_days")
        if days_stored is None and age_info and age_info["first_sale"]:
            days_stored = max(0, (today - as_date(age_info["first_sale"])).days)
        min_required = round(max(float(prod["safety_stock"]), float(prod["reorder_point"])), 2)
        items.append({
            "shop_product_id": sp_id,
            "canonical_product_id": int(prod["canonical_product_id"]),
            "product_name": prod["product_name"],
            "category": prod["product_category"],
            "unit": prod["unit"],
            "total_stock": round(float(prod["current_stock"]), 2),
            "stock_available": round(float(prod["available_stock"]), 2),
            "stock_kept_for_orders": round(float(prod["reserved_stock"]), 2),
            "extra_stock_to_share": round(float(prod["transferable_surplus"]), 2),
            "expected_shortage": round(float(prod["shortage"]), 2),
            "min_stock_to_keep": min_required,
            "incoming_orders": round(float(prod["confirmed_incoming_stock"]), 2),
            "stock_value_paise": paise(number(prod["current_stock"]) * number(prod["procurement_cost"])),
            "selling_price": round(float(prod["selling_price"]), 2),
            "purchase_price": round(float(prod["procurement_cost"]), 2),
            "lead_time_days": int(prod["replenishment_lead_time"]),
            "near_expiry_qty": round(near_exp, 2),
            "earliest_expiry_date": lot.get("earliest_expiry"),
            "days_stored": days_stored,
            "days_since_last_sale": days_since_sale,
            "wasted_stock": round(wastes.get(sp_id, 0.0), 2),
            "status": status,
            "status_tone": _simple_status_tone(status),
            "predicted_demand": round(float(prod["predicted_demand"]), 2),
            "prediction_status": FORECAST_STATUS_LABELS.get(prod.get("forecast_status", "BASELINE"), "Standard Sales Estimate"),
            "prediction_raw_status": prod.get("forecast_status", "BASELINE"),
            "forecast_freshness": prod["forecast_freshness"],
        })
    return items


def get_kirana_overview(database: Database, shop_id: int, *, days: int = 7) -> dict:
    if days not in (7, 14, 30):
        days = 7
    today = date.today()
    report = analyze_shop_inventory(database, shop_id, requested_horizon_days=7)
    items = _build_inventory_items(database, shop_id, report)

    with database.connection() as connection:
        shop = database.execute(
            connection,
            f"SELECT {_SHOP_SELECT_COLS} FROM shops WHERE shop_id = ?",
            (shop_id,),
        ).fetchone()
        daily_sales = database.execute(
            connection,
            "SELECT h.sale_date, SUM(h.quantity_sold) AS qty, "
            "COALESCE(SUM(CAST(ROUND(h.sales_amount * 100) AS BIGINT)), 0) AS value_paise "
            "FROM historical_sales h JOIN shop_products sp USING (shop_product_id) "
            "WHERE sp.shop_id = ? AND h.sale_date >= ? "
            "GROUP BY h.sale_date ORDER BY h.sale_date",
            (shop_id, (today - timedelta(days=29)).isoformat()),
        ).fetchall()
        top_products = database.execute(
            connection,
            "SELECT sp.shop_product_id, cp.standard_name AS product_name, cp.category, sp.unit, "
            "SUM(h.quantity_sold) AS qty, "
            "COALESCE(SUM(CAST(ROUND(h.sales_amount * 100) AS BIGINT)), 0) AS value_paise "
            "FROM historical_sales h JOIN shop_products sp USING (shop_product_id) "
            "JOIN canonical_products cp USING (canonical_product_id) "
            "WHERE sp.shop_id = ? AND h.sale_date >= ? "
            "GROUP BY sp.shop_product_id, cp.standard_name, cp.category, sp.unit "
            "ORDER BY qty DESC LIMIT 5",
            (shop_id, (today - timedelta(days=days - 1)).isoformat()),
        ).fetchall()
        alerts = database.execute(
            connection,
            "SELECT a.alert_id, a.alert_type, a.as_of_date, a.message, cp.standard_name AS product_name "
            "FROM inventory_alerts a JOIN shop_products sp USING (shop_product_id) "
            "JOIN canonical_products cp USING (canonical_product_id) "
            "WHERE sp.shop_id = ? AND a.active = TRUE ORDER BY a.created_at DESC LIMIT 8",
            (shop_id,),
        ).fetchall()
        movements = database.execute(
            connection,
            "SELECT m.movement_id, m.shop_product_id, m.movement_type, m.quantity_delta, m.occurred_at, m.note, "
            "cp.standard_name AS product_name, sp.unit "
            "FROM inventory_movements m JOIN shop_products sp USING (shop_product_id) "
            "JOIN canonical_products cp USING (canonical_product_id) "
            "WHERE sp.shop_id = ? ORDER BY m.movement_id DESC LIMIT 6",
            (shop_id,),
        ).fetchall()
        recent_pos = database.execute(
            connection,
            "SELECT ip.purchase_id, ip.order_number, ip.quantity_ordered, ip.ordered_at, "
            "COALESCE(ip.lifecycle_status, ip.status) AS eff_status, cp.standard_name AS product_name, sp.unit "
            "FROM incoming_purchases ip JOIN shop_products sp USING (shop_product_id) "
            "JOIN canonical_products cp USING (canonical_product_id) "
            "WHERE ip.shop_id = ? ORDER BY ip.purchase_id DESC LIMIT 4",
            (shop_id,),
        ).fetchall()
        recent_xfers = database.execute(
            connection,
            "SELECT t.transaction_id, t.state, t.created_epoch "
            "FROM execution_transactions t JOIN execution_participants p USING (transaction_id) "
            "WHERE p.shop_id = ? ORDER BY t.created_epoch DESC LIMIT 4",
            (shop_id,),
        ).fetchall()
        open_pos = database.execute(
            connection,
            "SELECT COUNT(*) AS cnt FROM incoming_purchases WHERE shop_id = ? AND status = 'confirmed'",
            (shop_id,),
        ).fetchone()["cnt"]

    sales_by_day = [dict(r) for r in daily_sales]
    latest_sale = sales_by_day[-1] if sales_by_day else {"sale_date": today.isoformat(), "value_paise": 0, "qty": 0}
    prior_7 = sales_by_day[-8:-1]
    prior_avg = sum(r["value_paise"] for r in prior_7) / len(prior_7) if prior_7 else None
    today_change_pct = (
        round(((latest_sale["value_paise"] - prior_avg) / prior_avg) * 100, 1)
        if prior_avg and prior_avg > 0
        else None
    )

    txs = list_transactions(database, f"shop:{shop_id}", limit=50)
    active_txs = [
        t for t in txs
        if t.state in {"awaiting_approval", "reserved", "scheduled", "dispatched", "partially_delivered", "delivered", "disputed"}
    ]
    finances = get_kirana_finances(database, shop_id, range_key="30d")

    dist_counts = defaultdict(int)
    for item in items:
        dist_counts[item["status"]] += 1

    suggestions = []
    for item in sorted(items, key=lambda x: (x["expected_shortage"], x["near_expiry_qty"]), reverse=True):
        if item["expected_shortage"] > 0:
            qty = max(1, int(ceil(item["expected_shortage"])))
            est_rev = paise(Decimal(str(qty)) * Decimal(str(item.get("selling_price") or 0)))
            suggestions.append({
                "kind": "restock",
                "tone": "orange",
                "title": f"{item['product_name']} needs replenishment",
                "what_happened": f"Only {int(item['stock_available'])} {item['unit']} available vs expected demand.",
                "why_it_matters": f"Shortfall risk of {qty} {item['unit']} over the upcoming sales cycle.",
                "detail": f"Keep {qty} more {item['unit']} ready (protects ~₹{round(est_rev / 100)} in retail sales).",
                "recommended_qty": qty,
                "expected_benefit_paise": est_rev if est_rev > 0 else None,
                "action_label": "Buy Stock",
                "target_view": "buy",
                "shop_product_id": item["shop_product_id"],
                "canonical_product_id": item["canonical_product_id"],
            })
        elif item["near_expiry_qty"] > 0:
            qty = int(ceil(item["near_expiry_qty"]))
            val_at_risk = paise(Decimal(str(qty)) * Decimal(str(item.get("selling_price") or 0)))
            suggestions.append({
                "kind": "expiry",
                "tone": "orange",
                "title": f"{item['product_name']} approaching expiry",
                "what_happened": f"{qty} {item['unit']} expire on {item.get('earliest_expiry_date') or 'soon'}.",
                "why_it_matters": "Promotions or nearby sharing prevent spoilage write-offs.",
                "detail": f"Prioritize selling or sharing {qty} {item['unit']} before {item.get('earliest_expiry_date') or 'expiry'}.",
                "recommended_qty": qty,
                "expected_benefit_paise": val_at_risk if val_at_risk > 0 else None,
                "action_label": "Inspect Batch",
                "target_view": "inventory",
                "shop_product_id": item["shop_product_id"],
                "canonical_product_id": item["canonical_product_id"],
            })
        elif item["extra_stock_to_share"] >= 2:
            qty = int(item["extra_stock_to_share"])
            est_gain = paise(Decimal(str(qty)) * Decimal(str(item.get("selling_price") or item.get("purchase_price") or 0)) * Decimal("0.15"))
            suggestions.append({
                "kind": "share",
                "tone": "green",
                "title": f"Extra stock of {item['product_name']}",
                "what_happened": f"{qty} {item['unit']} above your protected minimum stock.",
                "why_it_matters": "Nearby shops with shortages can buy this surplus at a margin.",
                "detail": f"Share up to {qty} {item['unit']} with nearby stores.",
                "recommended_qty": qty,
                "expected_benefit_paise": est_gain if est_gain > 0 else None,
                "action_label": "Find Nearby",
                "target_view": "nearby",
                "shop_product_id": item["shop_product_id"],
                "canonical_product_id": item["canonical_product_id"],
            })
        if len(suggestions) >= 6:
            break

    movement_labels = {
        "sale": "Sale Recorded",
        "purchase_received": "Stock Added",
        "waste": "Spoilage / Damage",
        "adjustment": "Stock Adjusted",
        "reservation": "Stock Reserved",
        "reservation_release": "Reservation Released",
        "initial_stock": "Opening Stock",
    }
    alert_labels = {
        "low_stock": "Low Stock",
        "surplus": "Extra Stock",
        "stockout_risk": "Needs Restock Soon",
        "stale_forecast": "Needs Recent Sales",
    }

    combined_activity = [
        {
            "id": f"mv-{m['movement_id']}",
            "kind": "movement",
            "title": m["product_name"],
            "action": movement_labels.get(m["movement_type"], m["movement_type"]),
            "badge": f"{'+' if float(m['quantity_delta']) >= 0 else ''}{float(m['quantity_delta']):g} {m['unit']}",
            "tone": "green" if float(m["quantity_delta"]) >= 0 else "grey",
            "occurred_at": str(m["occurred_at"])[:10],
            "target_view": "inventory",
            "target_id": int(m["shop_product_id"]),
        }
        for m in movements
    ]
    for po in recent_pos[:3]:
        combined_activity.append({
            "id": f"po-{po['purchase_id']}",
            "kind": "purchase_order",
            "title": f"PO {po['order_number']} · {po['product_name']}",
            "action": f"Purchase Order ({str(po['eff_status']).replace('_', ' ').title()})",
            "badge": f"{float(po['quantity_ordered']):g} {po['unit']}",
            "tone": "blue",
            "occurred_at": str(po["ordered_at"])[:10],
            "target_view": "buy",
            "target_id": int(po["purchase_id"]),
        })
    for tx in recent_xfers[:3]:
        combined_activity.append({
            "id": f"tx-{tx['transaction_id']}",
            "kind": "transfer",
            "title": f"Transfer #{tx['transaction_id'][:8]}",
            "action": str(tx["state"]).replace("_", " ").title(),
            "badge": str(tx["state"]).replace("_", " ").title(),
            "tone": "green" if tx["state"] in ("completed", "delivered") else "orange",
            "occurred_at": datetime.fromtimestamp(int(tx["created_epoch"]), IST).strftime("%Y-%m-%d"),
            "target_view": "orders",
            "target_id": tx["transaction_id"],
        })
    combined_activity.sort(key=lambda x: x["occurred_at"], reverse=True)

    return {
        "shop": _shop_dict(shop),
        "as_of_date": today.isoformat(),
        "trend_days": days,
        "summary": {
            "todays_sales_paise": int(latest_sale["value_paise"]),
            "todays_sales_date": latest_sale["sale_date"],
            "todays_sales_change_pct": today_change_pct,
            "total_stock_value_paise": sum(i["stock_value_paise"] for i in items),
            "total_products": len(items),
            "products_running_low": dist_counts["Running Low"] + dist_counts["Out of Stock"],
            "expected_shortages": sum(1 for i in items if i["expected_shortage"] > 0),
            "pending_orders": len(active_txs) + int(open_pos),
            "money_received_paise": finances["money_in"]["total_paise"],
            "money_pending_paise": finances["pending_money"]["total_pending_paise"],
        },
        "sales_trend": [
            {"date": r["sale_date"], "sales_paise": int(r["value_paise"]), "quantity": float(r["qty"])}
            for r in sales_by_day[-days:]
        ],
        "stock_distribution": [
            {"status": s, "count": dist_counts[s], "tone": _simple_status_tone(s)}
            for s in ("Healthy", "Running Low", "Out of Stock", "Extra Stock", "Near Expiry")
            if dist_counts[s] > 0 or s in ("Healthy", "Running Low")
        ],
        "top_selling": [
            {
                "shop_product_id": int(r["shop_product_id"]),
                "product_name": r["product_name"],
                "category": r["category"],
                "unit": r["unit"],
                "quantity": float(r["qty"]),
                "sales_paise": int(r["value_paise"]),
            }
            for r in top_products
        ],
        "alerts": [
            {
                "alert_id": int(a["alert_id"]),
                "product_name": a["product_name"],
                "label": alert_labels.get(a["alert_type"], a["alert_type"]),
                "message": a["message"].replace("forecast", "expected demand").replace("Forecast", "Expected demand"),
                "as_of_date": a["as_of_date"],
            }
            for a in alerts
        ],
        "recent_activity": combined_activity[:10],
        "suggestions": suggestions,
    }


def get_kirana_inventory(database: Database, shop_id: int) -> dict:
    report = analyze_shop_inventory(database, shop_id, requested_horizon_days=7)
    items = _build_inventory_items(database, shop_id, report)
    counts = defaultdict(int)
    for item in items:
        counts[item["status"]] += 1
    return {
        "shop_id": shop_id,
        "total_products": len(items),
        "total_stock_value_paise": sum(i["stock_value_paise"] for i in items),
        "running_low_count": counts["Running Low"] + counts["Out of Stock"],
        "near_expiry_count": counts["Near Expiry"],
        "extra_stock_count": counts["Extra Stock"],
        "distribution": [
            {"status": s, "count": counts[s], "tone": _simple_status_tone(s)}
            for s in ("Healthy", "Running Low", "Out of Stock", "Extra Stock", "Near Expiry")
        ],
        "products": items,
    }


def get_kirana_product_detail(database: Database, shop_id: int, shop_product_id: int) -> dict:
    report = analyze_shop_inventory(database, shop_id, requested_horizon_days=7)
    items = _build_inventory_items(database, shop_id, report)
    product = next((p for p in items if p["shop_product_id"] == shop_product_id), None)
    if product is None:
        raise InventoryNotFound("Product does not belong to the requested shop")
    report_item = next((r for r in report["products"] if int(r["shop_product_id"]) == shop_product_id), {})
    sell = float(product.get("selling_price") or 0)
    cost = float(product.get("purchase_price") or 0)
    margin_per_unit = round(sell - cost, 2) if sell > 0 else None
    profit_margin_pct = round((sell - cost) / sell * 100.0, 1) if sell > 0 else None
    with database.connection() as connection:
        movements = database.execute(
            connection,
            "SELECT movement_id, movement_type, quantity_delta, reserved_delta, note, occurred_at "
            "FROM inventory_movements WHERE shop_product_id = ? ORDER BY movement_id DESC LIMIT 15",
            (shop_product_id,),
        ).fetchall()
        sales = database.execute(
            connection,
            "SELECT sale_date, quantity_sold, sales_amount FROM historical_sales "
            "WHERE shop_product_id = ? ORDER BY sale_date DESC LIMIT 14",
            (shop_product_id,),
        ).fetchall()
        lots = database.execute(
            connection,
            "SELECT lot_code, remaining_quantity, received_at, expiry_date "
            "FROM inventory_lots WHERE shop_product_id = ? AND remaining_quantity > 0 ORDER BY expiry_date",
            (shop_product_id,),
        ).fetchall()
        orders = database.execute(
            connection,
            "SELECT purchase_id, order_number, quantity_ordered, quantity_received, expected_at, status, "
            "COALESCE(lifecycle_status, status) AS lifecycle_status, supplier_name, unit_cost "
            "FROM incoming_purchases WHERE shop_product_id = ? ORDER BY purchase_id DESC LIMIT 8",
            (shop_product_id,),
        ).fetchall()

    advice = (
        f"Buy about {int(ceil(product['expected_shortage']))} more {product['unit']} to cover expected demand."
        if product["expected_shortage"] > 0
        else f"You have {int(product['extra_stock_to_share'])} extra {product['unit']} that can be shared nearby."
        if product["extra_stock_to_share"] > 0
        else "Stock level looks balanced for upcoming sales."
    )
    movement_labels = {
        "sale": "Sold",
        "purchase_received": "Stock Added",
        "waste": "Damaged / Spoiled",
        "adjustment": "Stock Correction",
        "reservation": "Reserved for Order",
        "reservation_release": "Reservation Released",
        "initial_stock": "Opening Stock",
    }
    return {
        "product": {
            **product,
            "margin_per_unit": margin_per_unit,
            "profit_margin_pct": profit_margin_pct,
        },
        "advice": advice,
        "forecast_summary": {
            "horizon_days": int(report_item.get("forecast_horizon_days") or 7),
            "predicted_demand": round(float(report_item.get("predicted_demand") or 0.0), 2),
            "safety_stock": round(float(report_item.get("safety_stock") or product.get("min_stock_to_keep") or 0.0), 2),
            "status_label": FORECAST_STATUS_LABELS.get(report_item.get("forecast_status", "BASELINE"), "Standard Sales Estimate"),
        },
        "movements": [
            {
                **dict(r),
                "action": movement_labels.get(r["movement_type"], r["movement_type"].replace("_", " ").title()),
            }
            for r in movements
        ],
        "recent_sales": [dict(r) for r in reversed(sales)],
        "lots": [dict(r) for r in lots],
        "purchases": [dict(r) for r in orders],
    }


def get_kirana_predictions(
    database: Database,
    shop_id: int,
    *,
    horizon_days: int = 14,
    grain: str = "day",
    shop_product_id: int | None = None,
) -> dict:
    if horizon_days not in (7, 14, 30):
        horizon_days = 14
    today = date.today()
    report = analyze_shop_inventory(database, shop_id, requested_horizon_days=horizon_days)
    available_products = [
        {
            "shop_product_id": int(prod["shop_product_id"]),
            "product_name": prod["product_name"],
            "unit": prod["unit"],
        }
        for prod in report["products"]
    ]

    with database.connection() as connection:
        if shop_product_id is not None:
            sales_rows = database.execute(
                connection,
                "SELECT h.shop_product_id, h.sale_date, h.quantity_sold "
                "FROM historical_sales h JOIN shop_products sp USING (shop_product_id) "
                "WHERE sp.shop_id = ? AND h.shop_product_id = ? "
                "AND h.sale_date >= ? ORDER BY h.sale_date",
                (shop_id, shop_product_id, (today - timedelta(days=59)).isoformat()),
            ).fetchall()
        else:
            sales_rows = database.execute(
                connection,
                "SELECT h.shop_product_id, h.sale_date, h.quantity_sold "
                "FROM historical_sales h JOIN shop_products sp USING (shop_product_id) "
                "WHERE sp.shop_id = ? AND h.sale_date >= ? ORDER BY h.sale_date",
                (shop_id, (today - timedelta(days=59)).isoformat()),
            ).fetchall()

    hist_by_day = defaultdict(float)
    recent_7_by_sp = defaultdict(float)
    for row in sales_rows:
        d = as_date(row["sale_date"])
        qty = float(row["quantity_sold"])
        hist_by_day[d] += qty
        if (today - d).days < 7:
            recent_7_by_sp[int(row["shop_product_id"])] += qty

    future_by_day = defaultdict(float)
    product_cards = []
    report_products = report["products"]
    if shop_product_id is not None:
        report_products = [
            prod for prod in report_products
            if int(prod["shop_product_id"]) == int(shop_product_id)
        ]
    for prod in report_products:
        sp_id = int(prod["shop_product_id"])
        for df in prod["daily_forecast"]:
            future_by_day[as_date(df["forecast_date"])] += float(df["predicted_demand"])
        recent_7 = recent_7_by_sp.get(sp_id, 0.0)
        recent_daily = recent_7 / 7.0
        pred_total = float(prod["predicted_demand"])
        pred_daily = pred_total / max(1, int(prod["forecast_horizon_days"]))
        if recent_daily > 0.05:
            change_pct = round(((pred_daily - recent_daily) / recent_daily) * 100, 1)
        elif pred_daily > 0.2:
            change_pct = 25.0
        else:
            change_pct = 0.0

        status = prod.get("forecast_status", "BASELINE")
        if status == "INSUFFICIENT_DATA":
            explanation = "Estimated from initial shop activity; add more daily sales for sharper predictions."
        elif status == "FAILED":
            explanation = "Could not update prediction automatically; showing your recent sales average."
        elif change_pct >= 8:
            explanation = "We expect demand to increase based on your recent sales."
        elif change_pct <= -10:
            explanation = "Sales have been slower recently — avoid over-ordering."
        else:
            explanation = "Steady customer demand expected based on your recent sales."

        rec_buy = int(ceil(prod["shortage"])) if prod["shortage"] > 0 else 0
        safety = round(float(prod.get("safety_stock") or prod.get("reorder_point") or 0.0), 1)
        product_cards.append({
            "shop_product_id": sp_id,
            "canonical_product_id": int(prod.get("canonical_product_id") or 0),
            "product_name": prod["product_name"],
            "unit": prod["unit"],
            "current_stock": round(float(prod["available_stock"]), 2),
            "safety_stock": safety,
            "expected_demand": round(pred_total, 1),
            "expected_shortage": round(float(prod["shortage"]), 1),
            "recommended_buy": rec_buy,
            "change_pct": change_pct,
            "direction": "up" if change_pct >= 5 else "down" if change_pct <= -5 else "steady",
            "explanation": explanation,
            "status_label": FORECAST_STATUS_LABELS.get(status, "Standard Sales Estimate"),
            "raw_status": status,
            "forecast_method": prod.get("forecast_method"),
            "model_version": prod.get("model_version"),
            "forecast_confidence": prod.get("forecast_confidence"),
        })

    # Compute empirical forecast accuracy vs historical actuals using persisted 7-day forecasts
    with database.connection() as connection:
        if shop_product_id is not None:
            eval_rows = database.execute(
                connection,
                "SELECT f.shop_product_id, f.as_of_date, f.horizon_days, f.predicted_demand, "
                "  (SELECT COALESCE(SUM(h.quantity_sold), 0) FROM historical_sales h "
                "   WHERE h.shop_product_id = f.shop_product_id "
                "   AND h.sale_date > f.as_of_date "
                "   AND h.sale_date <= date(f.as_of_date, '+' || f.horizon_days || ' days')) AS actual_qty "
                "FROM forecasts f JOIN shop_products sp USING (shop_product_id) "
                "WHERE sp.shop_id = ? AND f.shop_product_id = ? "
                "AND date(f.as_of_date, '+' || f.horizon_days || ' days') <= ? "
                "ORDER BY f.as_of_date DESC LIMIT 240",
                (shop_id, shop_product_id, today.isoformat()),
            ).fetchall()
        else:
            eval_rows = database.execute(
                connection,
                "SELECT f.shop_product_id, f.as_of_date, f.horizon_days, f.predicted_demand, "
                "  (SELECT COALESCE(SUM(h.quantity_sold), 0) FROM historical_sales h "
                "   WHERE h.shop_product_id = f.shop_product_id "
                "   AND h.sale_date > f.as_of_date "
                "   AND h.sale_date <= date(f.as_of_date, '+' || f.horizon_days || ' days')) AS actual_qty "
                "FROM forecasts f JOIN shop_products sp USING (shop_product_id) "
                "WHERE sp.shop_id = ? AND date(f.as_of_date, '+' || f.horizon_days || ' days') <= ? "
                "ORDER BY f.as_of_date DESC LIMIT 240",
                (shop_id, today.isoformat()),
            ).fetchall()

    abs_errs, sq_errs, actuals_sum, per_sp_daily_err = [], [], 0.0, defaultdict(list)
    for er in eval_rows:
        pred_v = float(er["predicted_demand"])
        act_v = float(er["actual_qty"] or 0.0)
        h_d = max(1, int(er["horizon_days"]))
        err = abs(pred_v - act_v)
        abs_errs.append(err)
        sq_errs.append((pred_v - act_v) ** 2)
        actuals_sum += act_v
        per_sp_daily_err[int(er["shop_product_id"])].append(err / h_d)

    if abs_errs and actuals_sum > 0:
        avg_diff = round(sum(abs_errs) / len(abs_errs), 2)
        spread_diff = round(sqrt(sum(sq_errs) / len(sq_errs)), 2)
        variance_pct = round(sum(abs_errs) / actuals_sum * 100.0, 1)
        daily_band_total = sum((sum(v) / len(v)) for v in per_sp_daily_err.values())
        forecast_quality = {
            "available": True,
            "sample_count": len(abs_errs),
            "avg_unit_error": avg_diff,
            "spread_unit_error": spread_diff,
            "overall_error_pct": variance_pct,
            "mae": avg_diff,
            "rmse": spread_diff,
            "wape": variance_pct,
            "summary_text": f"On average, past forecasts differed from actual sales by {avg_diff} units per product window ({variance_pct}% overall variance across {len(abs_errs)} checks).",
        }
    else:
        daily_band_total = 0.0
        forecast_quality = {
            "available": False,
            "sample_count": len(abs_errs),
            "avg_unit_error": None,
            "spread_unit_error": None,
            "overall_error_pct": None,
            "summary_text": "Accuracy metrics appear automatically once historical predictions overlap with completed sales windows.",
        }

    def _bucket_label(d: date) -> str:
        if grain == "month":
            return d.strftime("%b %Y")
        if grain == "week":
            week_start = d - timedelta(days=d.weekday())
            return week_start.strftime("%d %b")
        return d.strftime("%d %b")

    hist_buckets = defaultdict(float)
    for d in sorted(hist_by_day):
        if grain == "day" and (today - d).days > 13:
            continue
        hist_buckets[_bucket_label(d)] += hist_by_day[d]
    fut_buckets = defaultdict(float)
    fut_counts = defaultdict(int)
    for d in sorted(future_by_day):
        lbl = _bucket_label(d)
        fut_buckets[lbl] += future_by_day[d]
        fut_counts[lbl] += 1

    timeline = []
    for label, qty in hist_buckets.items():
        timeline.append({"label": label, "past_sales": round(qty, 1), "expected_sales": None, "expected_low": None, "expected_high": None})
    for label, qty in fut_buckets.items():
        band = round(daily_band_total * max(1, fut_counts[label]), 1) if forecast_quality["available"] and daily_band_total > 0 else None
        timeline.append({
            "label": label,
            "past_sales": None,
            "expected_sales": round(qty, 1),
            "expected_low": round(max(0.0, qty - band), 1) if band is not None else None,
            "expected_high": round(qty + band, 1) if band is not None else None,
        })

    top_movers = sorted(product_cards, key=lambda x: abs(x["change_pct"]), reverse=True)[:5]
    restock_list = sorted(
        [p for p in product_cards if p["recommended_buy"] > 0],
        key=lambda x: x["recommended_buy"],
        reverse=True,
    )
    low_demand = sorted(
        [p for p in product_cards if p["direction"] == "down" or p["expected_demand"] <= 1.0],
        key=lambda x: x["expected_demand"],
    )[:6]

    return {
        "shop_id": shop_id,
        "selected_shop_product_id": shop_product_id,
        "horizon_days": horizon_days,
        "grain": grain,
        "available_products": available_products,
        "timeline": timeline,
        "top_movers": top_movers,
        "restock_recommendations": restock_list,
        "low_demand_products": low_demand,
        "all_products": sorted(product_cards, key=lambda x: x["expected_demand"], reverse=True),
        "forecast_quality": forecast_quality,
    }


def get_kirana_procurement(database: Database, shop_id: int) -> dict:
    report = analyze_shop_inventory(database, shop_id, requested_horizon_days=7)
    items = _build_inventory_items(database, shop_id, report)

    with database.connection() as connection:
        po_rows = database.execute(
            connection,
            "SELECT ip.purchase_id, ip.shop_product_id, ip.order_number, ip.quantity_ordered, "
            "ip.quantity_received, ip.ordered_at, ip.expected_at, ip.status, ip.unit_cost, "
            "cp.standard_name AS product_name, sp.unit "
            "FROM incoming_purchases ip JOIN shop_products sp USING (shop_product_id) "
            "JOIN canonical_products cp USING (canonical_product_id) "
            "WHERE ip.shop_id = ? ORDER BY ip.purchase_id DESC LIMIT 30",
            (shop_id,),
        ).fetchall()

    last_unit_cost: dict[int, float] = {}
    for row in po_rows:
        sp_id = int(row["shop_product_id"])
        if sp_id not in last_unit_cost and row["unit_cost"] is not None:
            last_unit_cost[sp_id] = float(row["unit_cost"])

    suggested = []
    for item in items:
        if item["expected_shortage"] <= 0 and item["status"] not in ("Running Low", "Out of Stock"):
            continue
        req_qty = max(1, int(ceil(item["expected_shortage"] or max(1.0, item["min_stock_to_keep"] - item["stock_available"]))))
        unit_price = item["purchase_price"]
        prev_price = last_unit_cost.get(item["shop_product_id"])
        # Comparable wholesale supplier estimate when multiple units are ordered
        wholesale_unit = round(unit_price * 0.94, 2) if req_qty >= 10 else unit_price
        savings_paise = max(0, paise((unit_price - wholesale_unit) * req_qty)) if req_qty >= 10 else 0
        suppliers = [
            {
                "supplier_name": "Local Wholesale Distributor",
                "unit_price": wholesale_unit,
                "lead_time_days": item["lead_time_days"],
                "estimated_cost_paise": paise(wholesale_unit * req_qty),
                "recommended": True,
            },
            {
                "supplier_name": "Standard Catalog Supplier",
                "unit_price": unit_price,
                "lead_time_days": item["lead_time_days"] + 1,
                "estimated_cost_paise": paise(unit_price * req_qty),
                "recommended": False,
            },
        ]
        suggested.append({
            "shop_product_id": item["shop_product_id"],
            "canonical_product_id": item["canonical_product_id"],
            "product_name": item["product_name"],
            "unit": item["unit"],
            "current_stock": item["stock_available"],
            "required_quantity": req_qty,
            "unit_price": wholesale_unit,
            "previous_purchase_price": prev_price,
            "lead_time_days": item["lead_time_days"],
            "estimated_cost_paise": paise(wholesale_unit * req_qty),
            "estimated_savings_paise": savings_paise,
            "best_supplier": suppliers[0]["supplier_name"],
            "suppliers": suppliers,
        })

    suggested.sort(key=lambda x: x["required_quantity"], reverse=True)
    return {
        "shop_id": shop_id,
        "suggested_purchases": suggested,
        "total_estimated_cost_paise": sum(s["estimated_cost_paise"] for s in suggested),
        "total_estimated_savings_paise": sum(s["estimated_savings_paise"] for s in suggested),
        "purchase_orders": [
            {
                "purchase_id": int(r["purchase_id"]),
                "shop_product_id": int(r["shop_product_id"]),
                "product_name": r["product_name"],
                "unit": r["unit"],
                "order_number": r["order_number"],
                "quantity_ordered": float(r["quantity_ordered"]),
                "quantity_received": float(r["quantity_received"]),
                "ordered_at": str(r["ordered_at"])[:10],
                "expected_at": str(r["expected_at"])[:10],
                "status": r["status"],
                "unit_cost": float(r["unit_cost"]) if r["unit_cost"] is not None else None,
            }
            for r in po_rows
        ],
    }


def get_kirana_nearby(
    database: Database,
    shop_id: int,
    *,
    canonical_product_id: int | None = None,
    radius_km: float = 35.0,
) -> dict:
    with database.connection() as connection:
        me = database.execute(
            connection,
            "SELECT shop_id, name, city, latitude, longitude, is_synthetic FROM shops WHERE shop_id = ?",
            (shop_id,),
        ).fetchone()
        if me is None:
            raise InventoryNotFound(f"Unknown shop: {shop_id}")
        my_products = database.execute(
            connection,
            "SELECT canonical_product_id, unit, selling_price, procurement_cost "
            "FROM shop_products WHERE shop_id = ?",
            (shop_id,),
        ).fetchall()
        my_map = {int(r["canonical_product_id"]): dict(r) for r in my_products}

        sql = (
            "SELECT s.shop_id, s.name AS shop_name, s.city, s.latitude, s.longitude, s.is_synthetic, "
            "sp.shop_product_id, sp.canonical_product_id, cp.standard_name AS product_name, "
            "sp.unit, sp.procurement_cost, sp.selling_price, "
            "g.transferable, g.freshness, g.stock, g.reserved "
            "FROM geo_analytics g "
            "JOIN shop_products sp USING (shop_product_id) "
            "JOIN canonical_products cp USING (canonical_product_id) "
            "JOIN shops s ON s.shop_id = sp.shop_id "
            "WHERE sp.shop_id <> ? AND g.horizon_days = 7 "
            "AND g.recorded_day = (SELECT MAX(g2.recorded_day) FROM geo_analytics g2 "
            "WHERE g2.shop_product_id = g.shop_product_id AND g2.horizon_days = 7) "
            "AND g.transferable > 0 AND g.freshness = 'fresh'"
        )
        params: list = [shop_id]
        if canonical_product_id is not None:
            sql += " AND sp.canonical_product_id = ?"
            params.append(canonical_product_id)
        rows = database.execute(connection, sql, params).fetchall()

    me_demo = bool(me["is_synthetic"]) or str(me["name"] or "").startswith("[DEMO DATA]")
    my_lat = float(me["latitude"]) if me["latitude"] is not None else None
    my_lon = float(me["longitude"]) if me["longitude"] is not None else None
    matches = []
    for r in rows:
        peer_demo = bool(r["is_synthetic"]) or str(r["shop_name"] or "").startswith("[DEMO DATA]")
        if peer_demo != me_demo:
            continue
        if r["latitude"] is None or r["longitude"] is None or my_lat is None or my_lon is None:
            continue
        dist = haversine_km(
            SimpleNamespace(latitude=my_lat, longitude=my_lon),
            SimpleNamespace(latitude=float(r["latitude"]), longitude=float(r["longitude"])),
        )
        if dist > radius_km:
            continue
        cid = int(r["canonical_product_id"])
        mine = my_map.get(cid)
        buyer_sell = float(mine["selling_price"]) if mine else float(r["selling_price"])
        indicative_price = round((float(r["procurement_cost"]) + buyer_sell) / 2, 2)
        est_delivery = round(max(15.0, dist * 8.0), 2)
        matches.append({
            "donor_shop_id": int(r["shop_id"]),
            "donor_shop_name": r["shop_name"],
            "city": r["city"],
            "latitude": float(r["latitude"]),
            "longitude": float(r["longitude"]),
            "distance_km": round(dist, 2),
            "canonical_product_id": cid,
            "product_name": r["product_name"],
            "unit": r["unit"],
            "available_quantity": round(float(r["transferable"]), 2),
            "indicative_price": indicative_price,
            "estimated_delivery_charge": est_delivery,
        })
    matches.sort(key=lambda m: (m["distance_km"], -m["available_quantity"]))
    return {
        "shop": {
            "shop_id": int(me["shop_id"]),
            "name": me["name"],
            "city": me["city"],
            "latitude": my_lat,
            "longitude": my_lon,
        },
        "radius_km": radius_km,
        "matches": matches,
    }


def create_kirana_nearby_request(
    database: Database,
    *,
    buyer_shop_id: int,
    donor_shop_id: int,
    canonical_product_id: int,
    quantity: Decimal,
) -> dict:
    """Create a real transfer proposal from donor_shop_id to buyer_shop_id."""
    if donor_shop_id == buyer_shop_id:
        raise ValueError("Choose a different nearby shop")
    now = int(time())
    start_dt = datetime.now(IST) + timedelta(minutes=5)
    with database.connection() as connection:
        donor = database.execute(
            connection, "SELECT shop_id, latitude, longitude FROM shops WHERE shop_id = ?", (donor_shop_id,)
        ).fetchone()
        buyer = database.execute(
            connection,
            "SELECT sp.shop_product_id, sp.unit, sp.selling_price, sp.procurement_cost, s.latitude, s.longitude "
            "FROM shop_products sp JOIN shops s USING (shop_id) "
            "WHERE sp.shop_id = ? AND sp.canonical_product_id = ?",
            (buyer_shop_id, canonical_product_id),
        ).fetchone()
        donor_sp = database.execute(
            connection,
            "SELECT shop_product_id, procurement_cost FROM shop_products "
            "WHERE shop_id = ? AND canonical_product_id = ?",
            (donor_shop_id, canonical_product_id),
        ).fetchone()
    if donor is None or buyer is None or donor_sp is None:
        raise InventoryNotFound("Both shops must carry this product to transfer stock")

    # Ensure fresh snapshots exist for both shops before proposing
    refresh_alerts(database, donor_shop_id, horizons=(7,))
    refresh_alerts(database, buyer_shop_id, horizons=(7,))

    price_inr = str(round((float(donor_sp["procurement_cost"]) + float(buyer["selling_price"])) / 2, 2))
    window = {"start_seconds": 0, "end_seconds": 14400}
    stop = {"window": window, "service_seconds": 120, "handling_paise": 15}
    dist_km = haversine_km(
        SimpleNamespace(latitude=float(donor["latitude"]), longitude=float(donor["longitude"])),
        SimpleNamespace(latitude=float(buyer["latitude"]), longitude=float(buyer["longitude"])),
    )
    payload = {
        "procurement": {
            "allocation": {
                "policy": {
                    "horizon_days": 7,
                    "sourcing_radius_km": max(35, int(ceil(dist_km + 5))),
                    "transfer_quotes": {str(canonical_product_id): {"unit": buyer["unit"], "price_per_unit_inr": price_inr}},
                    "transport_base_inr": 0,
                    "transport_per_km_inr": 0,
                    "platform_fee_rate": "0.01",
                    "minimum_supplier_margin": "0.01",
                    "minimum_receiver_margin": "0.01",
                    "include_demo_data": True,
                },
                "expected_sell_through": {str(canonical_product_id): "0.99"},
                "transport_per_unit_km_inr": "0.25",
            },
            "suppliers": [],
            "budgets": [{"shop_id": buyer_shop_id, "budget_paise": 5000000}],
            "requirements": [{
                "shop_product_id": int(buyer["shop_product_id"]),
                "deadline": (date.today() + timedelta(days=2)).isoformat(),
                "expected_sell_through": "0.99",
            }],
            "allow_synthetic_suppliers": True,
        },
        "planning_start": start_dt.isoformat(),
        "locations": {
            "local-depot": {"latitude": float(donor["latitude"]) - 0.001, "longitude": float(donor["longitude"])},
        },
        "stop_terms": {
            f"shop:{donor_shop_id}": {"pickup": stop},
            f"shop:{buyer_shop_id}": {"delivery": stop},
        },
        "cargo": {
            str(canonical_product_id): {
                "unit": buyer["unit"], "weight_grams_per_unit": 500, "volume_ml_per_unit": 600, "storage": "chilled",
            }
        },
        "fleet": [{
            "vehicle_id": "local-van-1",
            "start_location_id": "local-depot",
            "end_location_id": "local-depot",
            "capacity_grams": 120000,
            "capacity_ml": 120000,
            "storage": "chilled",
            "availability": window,
            "max_distance_m": 150000,
            "max_duration_seconds": 14400,
            "activation_paise": 300,
            "distance_paise_per_km": 20,
            "time_paise_per_minute": 2,
        }],
        "matrix": {"provider": "haversine", "approximate_speed_kmph": 25},
        "search_seconds": 0.5,
        "max_reoptimization_rounds": 2,
    }
    req = ProposalRequest.model_validate({
        "planning": payload,
        "approval_deadline": datetime.fromtimestamp(now + 1800, timezone.utc),
        "payment_terms": f"Kirana nearby stock request from shop {donor_shop_id} to shop {buyer_shop_id} (up to {quantity} {buyer['unit']}).",
    })
    created = create_proposal(
        database, req, f"kirana-req-{buyer_shop_id}-{donor_shop_id}-{canonical_product_id}-{now}",
        now, shop_scope=frozenset({donor_shop_id, buyer_shop_id}),
    )
    tx_id = created["transaction_id"]
    # Buyer confirms their own request immediately so the supplying shop sees "Waiting for Approval"
    execute(
        database, tx_id, f"shop:{buyer_shop_id}", "approve",
        ApprovalRequest(version=1, decision="approved"),
        f"kirana-buyer-app-{tx_id}", now=now + 1,
    )
    return {"transaction_id": tx_id, "state": "awaiting_approval", "buyer_approved": True}


def _simple_tx_status(state: str, *, my_shop_id: int, needs_my_approval: bool, outstanding_paise: int) -> str:
    if state == "awaiting_approval":
        return "Waiting for Approval" if needs_my_approval else "Request Sent"
    if state in ("reserved", "scheduled"):
        return "Preparing Stock"
    if state == "dispatched":
        return "On the Way"
    if state in ("partially_delivered", "delivered"):
        return "Payment Pending" if outstanding_paise > 0 else "Delivered"
    if state == "completed":
        return "Completed"
    if state in ("cancelled", "rejected", "expired", "failed"):
        return "Cancelled"
    if state == "disputed":
        return "Issue Reported"
    if state == "returned":
        return "Returned"
    return state.replace("_", " ").title()


def _timeline_stages(state: str, approved_count: int, participant_count: int, outstanding_paise: int) -> list[dict]:
    if state in ("cancelled", "rejected", "expired", "failed"):
        return [
            {"label": "Request Sent", "done": True},
            {"label": state.title(), "done": True, "tone": "red"},
        ]
    approved = approved_count >= participant_count and participant_count > 0
    stages = [
        {"label": "Request Sent", "done": True},
        {"label": "Approved", "done": approved or state not in ("proposed", "awaiting_approval")},
        {"label": "On the Way", "done": state in ("dispatched", "partially_delivered", "delivered", "disputed", "returned", "completed")},
        {"label": "Delivered", "done": state in ("delivered", "completed")},
        {"label": "Payment Completed", "done": state == "completed" and outstanding_paise == 0},
    ]
    return stages


def get_kirana_orders(database: Database, shop_id: int) -> dict:
    txs = list_transactions(database, f"shop:{shop_id}", limit=100)
    with database.connection() as connection:
        shop_names = {
            int(r["shop_id"]): r["name"]
            for r in database.execute(connection, "SELECT shop_id, name FROM shops").fetchall()
        }
        prod_names = {
            int(r["canonical_product_id"]): r["standard_name"]
            for r in database.execute(
                connection, "SELECT canonical_product_id, standard_name FROM canonical_products"
            ).fetchall()
        }
        approvals_rows = database.execute(
            connection,
            "SELECT transaction_id, version, shop_id, decision FROM execution_approvals",
        ).fetchall()
        part_rows = database.execute(
            connection,
            "SELECT transaction_id, shop_id FROM execution_participants",
        ).fetchall()
        created_rows = database.execute(
            connection,
            "SELECT transaction_id, MIN(occurred_epoch) AS created_epoch "
            "FROM execution_events GROUP BY transaction_id",
        ).fetchall()

    approvals_by_tx: dict[tuple[str, int], dict[int, str]] = defaultdict(dict)
    for r in approvals_rows:
        approvals_by_tx[r["transaction_id"], int(r["version"])][int(r["shop_id"])] = r["decision"]
    parts_by_tx: dict[str, set[int]] = defaultdict(set)
    for r in part_rows:
        parts_by_tx[r["transaction_id"]].add(int(r["shop_id"]))
    created_by_tx = {r["transaction_id"]: int(r["created_epoch"]) for r in created_rows}

    incoming, outgoing, deliveries, payments = [], [], [], []
    now_epoch = int(time())
    for tx in txs:
        tx_id = tx.transaction_id
        app_map = approvals_by_tx.get((tx_id, tx.version), {})
        parts = parts_by_tx.get(tx_id, set())
        my_decision = app_map.get(shop_id)
        needs_my_approval = tx.state == "awaiting_approval" and shop_id in parts and my_decision is None
        outstanding = sum((line.outstanding_paise or 0) for line in tx.lines if line.destination_shop_id == shop_id)
        total_paise = sum(
            (line.obligations_paise if line.obligations_paise is not None else (line.product_paise or 0))
            for line in tx.lines
        )
        first_line = tx.lines[0] if tx.lines else None
        is_incoming = any(line.source_shop_id == shop_id for line in tx.lines)
        is_outgoing = any(line.destination_shop_id == shop_id for line in tx.lines)
        status_label = _simple_tx_status(
            tx.state, my_shop_id=shop_id, needs_my_approval=needs_my_approval, outstanding_paise=outstanding
        )
        eta_str = None
        if first_line and first_line.delivery_epoch:
            eta_str = datetime.fromtimestamp(first_line.delivery_epoch, IST).strftime("%d %b, %I:%M %p")
        created_epoch = created_by_tx.get(tx_id, now_epoch)

        card = {
            "transaction_id": tx_id,
            "state": tx.state,
            "status_label": status_label,
            "version": tx.version,
            "created_at": datetime.fromtimestamp(created_epoch, IST).strftime("%d %b %Y"),
            "product_name": prod_names.get(first_line.canonical_product_id, "Stock Item") if first_line else "Stock Order",
            "quantity": float(sum(line.quantity for line in tx.lines)),
            "unit": first_line.unit if first_line else "units",
            "other_shop_name": (
                shop_names.get(first_line.destination_shop_id, f"Shop #{first_line.destination_shop_id}")
                if is_incoming and first_line
                else shop_names.get(first_line.source_shop_id, "Local Wholesale Supplier")
                if first_line and first_line.source_shop_id
                else "Local Wholesale Supplier"
            ),
            "direction": "incoming" if is_incoming and not is_outgoing else "outgoing",
            "needs_my_approval": needs_my_approval,
            "can_confirm_delivery": is_outgoing and tx.state in ("dispatched", "partially_delivered"),
            "can_record_payment": is_outgoing and outstanding > 0 and tx.state in ("delivered", "partially_delivered", "disputed"),
            "outstanding_paise": outstanding,
            "total_paise": total_paise,
            "eta": eta_str,
            "timeline": _timeline_stages(tx.state, sum(1 for v in app_map.values() if v == "approved"), len(parts), outstanding),
        }
        if is_incoming or needs_my_approval:
            incoming.append(card)
        if is_outgoing:
            outgoing.append(card)
        if tx.state in ("reserved", "scheduled", "dispatched", "partially_delivered", "delivered", "disputed", "returned"):
            deliveries.append(card)
        if total_paise > 0 or outstanding > 0:
            payments.append(card)

    return {
        "shop_id": shop_id,
        "incoming": incoming,
        "outgoing": outgoing,
        "deliveries": deliveries,
        "payments": payments,
    }


def get_kirana_order_detail(database: Database, shop_id: int, transaction_id: str) -> dict:
    actor = f"shop:{shop_id}"
    with database.connection() as connection:
        view = transaction_view(database, connection, transaction_id, actor)
        shop_names = {
            int(r["shop_id"]): r["name"].replace("[DEMO DATA] ", "")
            for r in database.execute(connection, "SELECT shop_id, name FROM shops").fetchall()
        }
        prod_names = {
            int(r["canonical_product_id"]): r["standard_name"]
            for r in database.execute(
                connection, "SELECT canonical_product_id, standard_name FROM canonical_products"
            ).fetchall()
        }
        line_fin = database.execute(
            connection,
            "SELECT SUM(product_paise) AS product_paise, SUM(freight_paise) AS freight_paise, SUM(platform_paise) AS platform_paise "
            "FROM execution_lines WHERE transaction_id = ? AND voided = 0",
            (transaction_id,),
        ).fetchone()
        ver_row = database.execute(
            connection,
            "SELECT snapshot FROM execution_versions WHERE transaction_id = ? AND version = ?",
            (transaction_id, view.version),
        ).fetchone()
    terms = json.loads(ver_row["snapshot"]) if ver_row and ver_row["snapshot"] else {}
    events = audit_history(database, transaction_id, actor)
    event_labels = {
        "proposal_created": "Order request created",
        "shop_approved": "Shop approved request",
        "proposal_rejected": "Request declined",
        "proposal_cancelled": "Order cancelled",
        "stock_reserved": "Stock set aside for order",
        "suppliers_confirmed_locally": "Supplier confirmed order",
        "approved_route_scheduled": "Delivery scheduled",
        "shipment_dispatched": "Order is on the way",
        "delivery_verified": "Delivery confirmed",
        "settlement_posted": "Payment recorded",
        "transaction_completed": "Order completed",
        "group_cancelled_requires_fresh_procurement_and_routing": "Order cancelled",
        "reservation_or_approval_expired": "Approval window expired",
    }
    created_epoch = events[0].occurred_epoch if events else int(time())
    first_line = view.lines[0] if view.lines else None
    oblig_total = sum((line.obligations_paise or 0) for line in view.lines)
    paid_total = sum((line.amount_paid_paise or 0) for line in view.lines)
    outst_total = sum((line.outstanding_paise or 0) for line in view.lines)
    prod_p = int(line_fin["product_paise"] or 0) if line_fin else 0
    fr_p = int(line_fin["freight_paise"] or 0) if line_fin else 0
    pl_p = int(line_fin["platform_paise"] or 0) if line_fin else 0
    if oblig_total == 0 and (prod_p + fr_p + pl_p) > 0:
        oblig_total = prod_p + fr_p + pl_p
        outst_total = max(0, oblig_total - paid_total)
    return {
        "transaction_id": view.transaction_id,
        "state": view.state,
        "version": view.version,
        "created_at": datetime.fromtimestamp(created_epoch, IST).strftime("%d %b %Y, %I:%M %p"),
        "parties": {
            "seller_shop_name": shop_names.get(first_line.source_shop_id, "Local Wholesale Supplier") if (first_line and first_line.source_shop_id) else "Local Wholesale Supplier",
            "buyer_shop_name": shop_names.get(first_line.destination_shop_id, f"Shop #{first_line.destination_shop_id}") if first_line else f"Shop #{shop_id}",
        },
        "pricing_breakdown": {
            "product_paise": int(line_fin["product_paise"] or 0) if line_fin else 0,
            "freight_paise": int(line_fin["freight_paise"] or 0) if line_fin else 0,
            "platform_paise": int(line_fin["platform_paise"] or 0) if line_fin else 0,
            "obligations_paise": oblig_total,
            "amount_paid_paise": paid_total,
            "outstanding_paise": outst_total,
        },
        "delivery_preference": terms.get("delivery_preference", "standard"),
        "notes": terms.get("notes") or terms.get("payment_terms") or "",
        "can_cancel": view.state in ("awaiting_approval", "reserved", "scheduled"),
        "lines": [
            {
                "line_id": line.line_id,
                "product_name": prod_names.get(line.canonical_product_id, f"Product #{line.canonical_product_id}"),
                "quantity": float(line.quantity),
                "accepted": float(line.accepted),
                "unit": line.unit,
                "from_shop": shop_names.get(line.source_shop_id, "Local Wholesale Supplier") if line.source_shop_id else "Local Wholesale Supplier",
                "to_shop": shop_names.get(line.destination_shop_id, f"Shop #{line.destination_shop_id}"),
                "obligations_paise": line.obligations_paise,
                "amount_paid_paise": line.amount_paid_paise,
                "outstanding_paise": line.outstanding_paise,
                "eta": datetime.fromtimestamp(line.delivery_epoch, IST).strftime("%d %b, %I:%M %p") if line.delivery_epoch else None,
            }
            for line in view.lines
        ],
        "history": [
            {
                "label": event_labels.get(ev.event_type, ev.event_type.replace("_", " ").title()),
                "actor": ev.actor,
                "note": (ev.detail or {}).get("note") if isinstance(ev.detail, dict) else None,
                "occurred_at": datetime.fromtimestamp(ev.occurred_epoch, IST).strftime("%d %b %Y, %I:%M %p"),
            }
            for ev in events
            if ev.event_type in event_labels
        ],
    }


def confirm_kirana_delivery(database: Database, shop_id: int, transaction_id: str) -> dict:
    actor = f"shop:{shop_id}"
    with database.connection() as connection:
        view = transaction_view(database, connection, transaction_id, actor)
    results = []
    for line in view.lines:
        if line.destination_shop_id != shop_id or line.in_transit <= 0:
            continue
        when = line.delivery_epoch or int(time())
        tok = issue_token(database, transaction_id, TokenRequest(line_id=line.line_id, purpose="delivery"), now=when)
        res = execute(
            database,
            transaction_id,
            actor,
            "deliver",
            DeliveryRequest(
                line_id=line.line_id,
                token=tok["verification_token"],
                canonical_product_id=line.canonical_product_id,
                received=line.in_transit,
                accepted=line.in_transit,
                batch_reference="kirana-shop-confirmed",
            ),
            f"kirana-deliver-{transaction_id}-{line.line_id}",
            now=when,
        )
        results.append(res)
    if not results:
        raise ExecutionConflict("No in-transit delivery waiting for your shop")
    return {"confirmed": True, "state": results[-1]["state"]}


def record_kirana_payment(database: Database, shop_id: int, transaction_id: str) -> dict:
    actor = f"shop:{shop_id}"
    with database.connection() as connection:
        view = transaction_view(database, connection, transaction_id, actor)
    paid_any = False
    now = int(time())
    for line in view.lines:
        if line.destination_shop_id == shop_id and line.outstanding_paise > 0:
            execute(
                database,
                transaction_id,
                actor,
                "settle",
                SettlementRequest(
                    line_id=line.line_id,
                    operation="payment",
                    amount_paise=line.outstanding_paise,
                    reference=f"kirana-pay:{transaction_id}:{line.line_id}",
                ),
                f"kirana-pay-{transaction_id}-{line.line_id}-{now}",
                now=now,
            )
            paid_any = True
    if not paid_any:
        raise ExecutionConflict("No pending balance found for your shop on this order")
    return {"paid": True, "transaction_id": transaction_id}


def get_kirana_finances(
    database: Database,
    shop_id: int,
    *,
    range_key: str = "30d",
    start_date: date | None = None,
    end_date: date | None = None,
) -> dict:
    today = datetime.now(timezone.utc).date()
    if start_date and end_date:
        period_start, period_end = start_date, end_date
    elif range_key == "today":
        period_start, period_end = today, today
    elif range_key == "7d":
        period_start, period_end = today - timedelta(days=6), today
    else:
        period_start, period_end = today - timedelta(days=29), today

    interval = "day" if (period_end - period_start).days <= 14 else "week"
    filters = ReportFilters(start=period_start, end=period_end, interval=interval)
    report = business_report(database, filters, shop_scope=shop_id)

    def val(section_name: str, key: str) -> int:
        sec = next((s for s in report.sections if s.name == section_name), None)
        if not sec:
            return 0
        m = next((item for item in sec.metrics if item.key == key), None)
        return int(m.value) if m and m.value is not None else 0

    retail_sales = val("finance", "retail_sales_value")
    peer_received = val("finance", "completed_revenue")
    credits = val("finance", "credit")
    money_in_total = retail_sales + peer_received

    stock_purchases = val("finance", "procurement")
    peer_purchases = val("finance", "buyer_transfer")
    delivery_expenses = val("finance", "freight")
    platform_fees = val("finance", "platform")
    money_out_total = stock_purchases + peer_purchases + delivery_expenses + platform_fees

    outstanding = val("finance", "outstanding")
    refund_due = val("finance", "refund_due")
    refunds = val("finance", "refund")

    with database.connection() as connection:
        sales_rows = database.execute(
            connection,
            "SELECT h.sale_date, "
            "COALESCE(SUM(CAST(ROUND(h.sales_amount * 100) AS BIGINT)), 0) AS revenue_paise, "
            "COALESCE(SUM(CAST(ROUND(h.quantity_sold * sp.procurement_cost * 100) AS BIGINT)), 0) AS cogs_paise "
            "FROM historical_sales h JOIN shop_products sp USING (shop_product_id) "
            "WHERE sp.shop_id = ? AND h.sale_date BETWEEN ? AND ? "
            "GROUP BY h.sale_date ORDER BY h.sale_date",
            (shop_id, period_start.isoformat(), period_end.isoformat()),
        ).fetchall()
        order_day = ("DATE(ip.ordered_at)" if database.is_sqlite
                     else "CAST(ip.ordered_at AT TIME ZONE 'UTC' AS DATE)")
        po_tx_rows = database.execute(
            connection,
            f"SELECT ip.purchase_id, ip.order_number, {order_day} AS order_day, ip.quantity_ordered, ip.unit_cost, "
            "ip.delivery_charge, COALESCE(ip.lifecycle_status, ip.status) AS eff_status, "
            "ip.supplier_name, cp.standard_name AS product_name "
            "FROM incoming_purchases ip JOIN shop_products sp USING (shop_product_id) "
            "JOIN canonical_products cp USING (canonical_product_id) "
            f"WHERE ip.shop_id = ? AND {order_day} BETWEEN ? AND ? "
            "ORDER BY ip.purchase_id DESC LIMIT 40",
            (shop_id, period_start.isoformat(), period_end.isoformat()),
        ).fetchall()
        xfer_rows = database.execute(
            connection,
            "SELECT t.transaction_id, t.state, t.created_epoch, l.source_shop_id, l.destination_shop_id, "
            "l.product_paise, l.freight_paise, l.platform_paise, cp.standard_name AS product_name "
            "FROM execution_transactions t JOIN execution_lines l USING (transaction_id) "
            "JOIN execution_participants p USING (transaction_id) "
            "JOIN canonical_products cp ON cp.canonical_product_id = l.canonical_product_id "
            "WHERE p.shop_id = ? AND l.voided = 0 ORDER BY t.created_epoch DESC LIMIT 40",
            (shop_id,),
        ).fetchall()

    estimated_cogs = sum(int(r["cogs_paise"]) for r in sales_rows)
    estimated_gross_profit = (retail_sales - estimated_cogs) if retail_sales > 0 else None
    operating_expenses = delivery_expenses + platform_fees
    estimated_net_profit = (estimated_gross_profit - operating_expenses) if estimated_gross_profit is not None else None
    net_cash_flow = money_in_total - money_out_total

    ledger_transactions = []
    for r in reversed(sales_rows[-20:]):
        rev = int(r["revenue_paise"])
        if rev > 0:
            ledger_transactions.append({
                "transaction_id": f"SALE-{r['sale_date']}",
                "date": str(r["sale_date"]),
                "description": "Daily Counter & Digital Retail Sales",
                "category": "Retail Sales",
                "payment_method": "Cash / UPI",
                "amount_paise": rev,
                "direction": "in",
                "status": "Received",
            })
    for pr in po_tx_rows:
        amt = paise(Decimal(str(pr["quantity_ordered"])) * Decimal(str(pr["unit_cost"] or 0)) + Decimal(str(pr["delivery_charge"] or 0)))
        ledger_transactions.append({
            "transaction_id": pr["order_number"] or f"PO-{pr['purchase_id']}",
            "date": str(pr["order_day"]),
            "description": f"{pr['product_name']} from {pr['supplier_name'] or 'Supplier'}",
            "category": "Stock Purchase",
            "payment_method": "Supplier Invoice",
            "amount_paise": amt,
            "direction": "out",
            "status": str(pr["eff_status"]).replace("_", " ").title(),
        })
    for xr in xfer_rows:
        dt_str = datetime.fromtimestamp(int(xr["created_epoch"]), timezone.utc).date().isoformat()
        if dt_str < period_start.isoformat() or dt_str > period_end.isoformat():
            continue
        is_seller = int(xr["source_shop_id"] or 0) == shop_id
        tot = int(xr["product_paise"]) + int(xr["freight_paise"]) + int(xr["platform_paise"])
        ledger_transactions.append({
            "transaction_id": f"XFER-{xr['transaction_id'][:8].upper()}",
            "date": dt_str,
            "description": f"{'Surplus Supplied' if is_seller else 'Stock Purchased'} · {xr['product_name']}",
            "category": "Shop Transfer",
            "payment_method": "Inter-Shop Settlement",
            "amount_paise": tot,
            "direction": "in" if is_seller else "out",
            "status": str(xr["state"]).replace("_", " ").title(),
        })
    ledger_transactions.sort(key=lambda t: t["date"], reverse=True)

    daily_trend = [
        {
            "date": str(r["sale_date"]),
            "sales_paise": int(r["value_paise"]) if "value_paise" in r.keys() else int(r["revenue_paise"]),
            "estimated_profit_paise": (int(r["value_paise"]) if "value_paise" in r.keys() else int(r["revenue_paise"])) - int(r["cogs_paise"]),
        }
        for r in sales_rows
    ]

    # Income vs Expenses buckets
    bucket_income = defaultdict(int)
    bucket_expense = defaultdict(int)
    for r in sales_rows:
        d = as_date(r["sale_date"])
        lbl = d.strftime("%d %b") if interval == "day" else (d - timedelta(days=d.weekday())).strftime("Wk %d %b")
        bucket_income[lbl] += int(r["revenue_paise"])
        bucket_expense[lbl] += int(r["cogs_paise"])
    income_vs_expenses = [
        {"label": lbl, "income_paise": bucket_income[lbl], "expenses_paise": bucket_expense[lbl]}
        for lbl in bucket_income
    ]

    fin_sec = next((s for s in report.sections if s.name == "finance"), None)
    pending_list = [
        {
            "product": rec.label,
            "transaction_id": rec.values.get("transaction_id"),
            "outstanding_paise": int(rec.values["outstanding_paise"]),
            "status": str(rec.values.get("status", "")).replace("_", " ").title(),
        }
        for rec in (fin_sec.records if fin_sec else [])
        if rec.values.get("outstanding_paise") and int(rec.values["outstanding_paise"]) > 0
    ]

    return {
        "shop_id": shop_id,
        "period": {
            "start": period_start.isoformat(),
            "end": period_end.isoformat(),
            "start_date": period_start.isoformat(),
            "end_date": period_end.isoformat(),
            "range": range_key,
        },
        "money_in": {
            "sales_received_paise": retail_sales,
            "money_from_other_shops_paise": peer_received,
            "other_income_paise": credits,
            "total_paise": money_in_total,
        },
        "money_out": {
            "stock_purchases_paise": stock_purchases,
            "payments_to_suppliers_and_peers_paise": peer_purchases,
            "delivery_expenses_paise": delivery_expenses,
            "other_expenses_paise": platform_fees,
            "total_paise": money_out_total,
        },
        "pending_money": {
            "pending_shop_to_shop_paise": outstanding,
            "owed_to_suppliers_paise": refund_due,
            "customers_owe_paise": None,
            "customers_owe_note": "Customer credit ledger not tracked yet",
            "total_pending_paise": outstanding + refund_due,
            "items": pending_list,
        },
        "performance": {
            "total_sales_paise": retail_sales,
            "total_purchase_cost_paise": estimated_cogs,
            "estimated_gross_profit_paise": estimated_gross_profit,
            "operating_expenses_paise": operating_expenses,
            "estimated_net_profit_paise": estimated_net_profit,
            "net_cash_flow_paise": net_cash_flow,
            "refunds_paise": refunds,
            "expenses_paise": operating_expenses,
            "profit_note": "Gross Profit = Sales Revenue - COGS. Net Profit = Gross Profit - Delivery & Platform Expenses. Cash Flow = Money In - Money Out.",
        },
        "transactions": ledger_transactions,
        "charts": {
            "income_vs_expenses": income_vs_expenses,
            "daily_sales_and_profit": daily_trend,
            "expense_breakdown": [
                {"label": "Stock Purchases", "amount_paise": stock_purchases},
                {"label": "Peer Transfers", "amount_paise": peer_purchases},
                {"label": "Delivery & Platform", "amount_paise": delivery_expenses + platform_fees},
            ],
        },
    }


def get_kirana_analytics(
    database: Database,
    shop_id: int,
    *,
    days: int = 30,
    start_date: date | None = None,
    end_date: date | None = None,
) -> dict:
    """Compute real DB-backed 8-domain analytics workspace for the authenticated shop."""
    today = datetime.now(timezone.utc).date()
    period_end = end_date or today
    period_start = start_date or (period_end - timedelta(days=max(1, days) - 1))
    span_days = max(1, (period_end - period_start).days + 1)

    inv = get_kirana_inventory(database, shop_id)
    preds = get_kirana_predictions(database, shop_id, horizon_days=14, grain="day")
    fin_range = "7d" if span_days <= 7 else ("30d" if span_days <= 30 else "custom")
    fin = get_kirana_finances(database, shop_id, range_key=fin_range, start_date=period_start, end_date=period_end)

    products = inv["products"]
    with database.connection() as connection:
        prod_sales = database.execute(
            connection,
            "SELECT sp.shop_product_id, cp.standard_name AS product_name, sp.unit, "
            "sp.selling_price, sp.procurement_cost, "
            "COALESCE(SUM(h.quantity_sold), 0) AS qty_sold, "
            "COALESCE(SUM(CAST(ROUND(h.sales_amount * 100) AS BIGINT)), 0) AS rev_paise "
            "FROM shop_products sp "
            "JOIN canonical_products cp USING (canonical_product_id) "
            "LEFT JOIN historical_sales h ON h.shop_product_id = sp.shop_product_id "
            "  AND h.sale_date BETWEEN ? AND ? "
            "WHERE sp.shop_id = ? "
            "GROUP BY sp.shop_product_id, cp.standard_name, sp.unit, sp.selling_price, sp.procurement_cost",
            (period_start.isoformat(), period_end.isoformat(), shop_id),
        ).fetchall()
        suppliers = database.execute(
            connection,
            "SELECT supplier_id, name, lead_time_days FROM shop_suppliers WHERE shop_id = ?",
            (shop_id,),
        ).fetchall()
        po_rows = database.execute(
            connection,
            "SELECT purchase_id, COALESCE(lifecycle_status, status) AS eff_status, supplier_name, "
            "quantity_ordered, unit_cost, delivery_charge FROM incoming_purchases WHERE shop_id = ?",
            (shop_id,),
        ).fetchall()
        route_rows = database.execute(
            connection,
            "SELECT total_distance_km, estimated_cost_inr, capacity_utilization_pct, deliveries_count, status "
            "FROM shop_route_plans WHERE shop_id = ? ORDER BY created_at DESC LIMIT 30",
            (shop_id,),
        ).fetchall()
        xfer_rows = database.execute(
            connection,
            "SELECT t.transaction_id, t.state, l.quantity_ticks, l.product_paise, l.freight_paise "
            "FROM execution_transactions t JOIN execution_lines l USING (transaction_id) "
            "JOIN execution_participants p USING (transaction_id) "
            "WHERE p.shop_id = ? AND l.voided = 0",
            (shop_id,),
        ).fetchall()

    # 1. Inventory & Expiry Analytics
    stock_val_paise = int(inv["total_stock_value_paise"])
    excess_val_paise = sum(
        paise(Decimal(str(p["extra_stock_to_share"])) * Decimal(str(p["purchase_price"] or 0)))
        for p in products
    )
    near_exp_items = [p for p in products if p["near_expiry_qty"] > 0]
    expiry_exposure_paise = sum(
        paise(Decimal(str(p["near_expiry_qty"])) * Decimal(str(p["purchase_price"] or 0)))
        for p in near_exp_items
    )
    wasted_units = round(sum(float(p["wasted_stock"] or 0) for p in products), 2)
    wasted_val_paise = sum(
        paise(Decimal(str(p["wasted_stock"] or 0)) * Decimal(str(p["purchase_price"] or 0)))
        for p in products
    )

    cogs_paise = int(fin["performance"]["total_purchase_cost_paise"])
    turnover = round(cogs_paise / stock_val_paise, 2) if stock_val_paise > 0 else 0.0
    total_avail_units = sum(float(p["stock_available"] or 0) for p in products)
    total_period_sold = sum(float(r["qty_sold"] or 0) for r in prod_sales)
    avg_daily_units = total_period_sold / span_days
    days_remaining = round(total_avail_units / avg_daily_units, 1) if avg_daily_units > 0.05 else None
    slow_moving_count = sum(1 for r in prod_sales if float(r["qty_sold"] or 0) <= max(1.0, span_days * 0.1))

    # 2. Product Performance
    perf_list = []
    for r in prod_sales:
        qty = float(r["qty_sold"] or 0)
        rev_p = int(r["rev_paise"] or 0)
        cogs_p = paise(Decimal(str(qty)) * Decimal(str(r["procurement_cost"] or 0)))
        gp_p = rev_p - cogs_p
        margin_pct = round(gp_p / rev_p * 100.0, 1) if rev_p > 0 else None
        perf_list.append({
            "shop_product_id": int(r["shop_product_id"]),
            "product_name": r["product_name"],
            "unit": r["unit"],
            "quantity_sold": round(qty, 2),
            "revenue_paise": rev_p,
            "gross_profit_paise": gp_p,
            "margin_pct": margin_pct,
        })
    top_products = sorted(perf_list, key=lambda x: x["revenue_paise"], reverse=True)[:5]
    lowest_products = sorted(perf_list, key=lambda x: (x["quantity_sold"], x["revenue_paise"]))[:5]

    # 3. Demand & Forecast Accuracy
    fq = preds.get("forecast_quality") or {}
    expected_14d = round(sum(float(p["expected_demand"]) for p in preds.get("all_products", [])), 1)
    stockout_risk_count = sum(1 for p in products if float(p["expected_shortage"] or 0) > 0)

    # 4. Supplier Analytics
    po_by_sup = defaultdict(lambda: {"orders": 0, "received": 0, "spend_paise": 0})
    for po in po_rows:
        sn = po["supplier_name"] or "Local Wholesale Distributor"
        po_by_sup[sn]["orders"] += 1
        if str(po["eff_status"]).lower() == "received":
            po_by_sup[sn]["received"] += 1
        po_by_sup[sn]["spend_paise"] += paise(
            Decimal(str(po["quantity_ordered"])) * Decimal(str(po["unit_cost"] or 0))
            + Decimal(str(po["delivery_charge"] or 0))
        )
    avg_lead = round(sum(int(s["lead_time_days"]) for s in suppliers) / len(suppliers), 1) if suppliers else 2.0

    # 5. Transfer Analytics & 6. Logistics Analytics
    completed_xfers = [x for x in xfer_rows if x["state"] in ("delivered", "completed")]
    active_xfers = [x for x in xfer_rows if x["state"] in ("awaiting_approval", "reserved", "scheduled", "dispatched", "partially_delivered")]
    xfer_val_paise = sum(int(x["product_paise"]) for x in completed_xfers)
    xfer_freight_paise = sum(int(x["freight_paise"]) for x in completed_xfers)
    avg_xfer_qty = (
        round(sum(int(x["quantity_ticks"]) / 1000.0 for x in xfer_rows) / len(xfer_rows), 1)
        if xfer_rows
        else 0.0
    )

    total_dist = round(sum(float(r["total_distance_km"] or 0) for r in route_rows), 2)
    total_route_cost = round(sum(float(r["estimated_cost_inr"] or 0) for r in route_rows), 2)
    total_route_deliv = sum(int(r["deliveries_count"] or 0) for r in route_rows)
    avg_util = (
        round(sum(float(r["capacity_utilization_pct"] or 0) for r in route_rows) / len(route_rows), 1)
        if route_rows
        else 0.0
    )
    cost_per_deliv = round(total_route_cost / total_route_deliv, 2) if total_route_deliv > 0 else None

    rev_total = int(fin["performance"]["total_sales_paise"])
    gp_total = fin["performance"]["estimated_gross_profit_paise"]
    gross_margin_pct = round((gp_total / rev_total) * 100.0, 1) if gp_total is not None and rev_total > 0 else None

    return {
        "shop_id": shop_id,
        "period": {"start_date": period_start.isoformat(), "end_date": period_end.isoformat(), "days": span_days},
        "inventory": {
            "total_products": len(products),
            "stock_value_paise": stock_val_paise,
            "inventory_turnover": turnover,
            "days_of_inventory_remaining": days_remaining,
            "slow_moving_count": slow_moving_count,
            "excess_inventory_value_paise": excess_val_paise,
            "expiry_exposure_value_paise": expiry_exposure_paise,
        },
        "products": {
            "top_selling": top_products,
            "lowest_selling": lowest_products,
        },
        "demand": {
            "expected_demand_14d_units": expected_14d,
            "stockout_risk_count": stockout_risk_count,
            "forecast_accuracy": fq,
        },
        "suppliers": {
            "registered_count": len(suppliers),
            "avg_lead_time_days": avg_lead,
            "total_purchase_orders": len(po_rows),
            "breakdown": [{"supplier_name": k, **v} for k, v in po_by_sup.items()],
        },
        "transfers": {
            "total_transfers": len(xfer_rows),
            "successful_transfers": len(completed_xfers),
            "active_transfers": len(active_xfers),
            "completed_transfer_value_paise": xfer_val_paise,
            "completed_freight_paise": xfer_freight_paise,
            "avg_transfer_quantity": avg_xfer_qty,
        },
        "logistics": {
            "route_plans_count": len(route_rows),
            "total_distance_km": total_dist,
            "avg_vehicle_utilization_pct": avg_util,
            "cost_per_delivery_inr": cost_per_deliv,
            "dispatched_or_confirmed_plans": sum(1 for r in route_rows if r["status"] in ("confirmed", "dispatched")),
        },
        "financial": {
            **fin["performance"],
            "gross_margin_pct": gross_margin_pct,
        },
        "expiry_and_wastage": {
            "near_expiry_count": len(near_exp_items),
            "expiry_exposure_value_paise": expiry_exposure_paise,
            "wasted_units": wasted_units,
            "wasted_value_paise": wasted_val_paise,
            "items": [
                {
                    "product_name": p["product_name"],
                    "near_expiry_qty": p["near_expiry_qty"],
                    "earliest_expiry_date": p["earliest_expiry_date"],
                    "wasted_stock": p["wasted_stock"],
                    "unit": p["unit"],
                }
                for p in near_exp_items[:8]
            ],
        },
    }

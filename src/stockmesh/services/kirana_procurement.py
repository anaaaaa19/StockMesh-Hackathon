"""Shop-scoped procurement recommendations, supplier comparison, and manual PO lifecycle."""

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from math import ceil
from time import time

from stockmesh.analytics.business_common import paise
from stockmesh.db.database import Database
from stockmesh.services.analysis import analyze_shop_inventory, refresh_alerts
from stockmesh.services.inventory import InventoryNotFound, create_purchase_order, receive_purchase
from stockmesh.services.kirana_extensions import list_kirana_suppliers


def _effective_po_status(row) -> str:
    life = row["lifecycle_status"] if "lifecycle_status" in row.keys() else None
    return str(life or row["status"] or "confirmed").lower()


def get_kirana_procurement_full(database: Database, shop_id: int) -> dict:
    report = analyze_shop_inventory(database, shop_id, requested_horizon_days=7)
    products = report["products"]

    with database.connection() as connection:
        shop = database.execute(
            connection, "SELECT shop_id, name, city FROM shops WHERE shop_id = ?", (shop_id,)
        ).fetchone()
        if shop is None:
            raise InventoryNotFound(f"Unknown shop: {shop_id}")

        po_rows = database.execute(
            connection,
            "SELECT ip.purchase_id, ip.shop_product_id, ip.order_number, ip.quantity_ordered, "
            "ip.quantity_received, ip.ordered_at, ip.expected_at, ip.status, ip.unit_cost, "
            "ip.supplier_id, ip.supplier_name, ip.lifecycle_status, ip.delivery_charge, "
            "ip.notes, ip.dispatched_at, ip.received_at, "
            "cp.standard_name AS product_name, sp.unit "
            "FROM incoming_purchases ip JOIN shop_products sp USING (shop_product_id) "
            "JOIN canonical_products cp USING (canonical_product_id) "
            "WHERE ip.shop_id = ? ORDER BY ip.purchase_id DESC",
            (shop_id,),
        ).fetchall()

        transfer_rows = database.execute(
            connection,
            "SELECT l.destination_product_id, l.quantity_ticks, l.accepted_ticks, l.returned_ticks "
            "FROM execution_lines l JOIN execution_transactions t USING (transaction_id) "
            "WHERE l.destination_shop_id = ? AND l.voided = 0 AND l.purchase_id IS NULL "
            "AND t.state IN ('reserved', 'scheduled', 'dispatched', 'partially_delivered')",
            (shop_id,),
        ).fetchall()

    saved_suppliers = list_kirana_suppliers(database, shop_id)

    # Track open incoming PO quantities & supplier reliability from actual PO history
    open_po_by_sp: dict[int, float] = defaultdict(float)
    last_unit_cost: dict[int, float] = {}
    status_counts = {
        "total": 0,
        "draft": 0,
        "pending": 0,
        "confirmed": 0,
        "dispatched": 0,
        "partially_received": 0,
        "received": 0,
        "cancelled": 0,
    }
    sup_total: dict[str, int] = defaultdict(int)
    sup_received: dict[str, int] = defaultdict(int)
    po_cards = []

    for r in po_rows:
        eff = _effective_po_status(r)
        status_counts["total"] += 1
        if eff in status_counts:
            status_counts[eff] += 1
        sp_id = int(r["shop_product_id"])
        ordered = float(r["quantity_ordered"])
        received = float(r["quantity_received"])
        if eff in ("pending", "confirmed", "dispatched", "partially_received") and ordered > received:
            open_po_by_sp[sp_id] += max(0.0, ordered - received)
        if sp_id not in last_unit_cost and r["unit_cost"] is not None:
            last_unit_cost[sp_id] = float(r["unit_cost"])

        sname = r["supplier_name"] or "Local Wholesale Distributor"
        sup_total[sname] += 1
        if eff == "received":
            sup_received[sname] += 1

        uc = float(r["unit_cost"]) if r["unit_cost"] is not None else 0.0
        del_chg = float(r["delivery_charge"] or 0.0)
        po_cards.append({
            "purchase_id": int(r["purchase_id"]),
            "shop_product_id": sp_id,
            "product_name": r["product_name"],
            "unit": r["unit"],
            "order_number": r["order_number"],
            "supplier_id": int(r["supplier_id"]) if r["supplier_id"] is not None else None,
            "supplier_name": sname,
            "quantity_ordered": ordered,
            "quantity_received": received,
            "unit_cost": uc if r["unit_cost"] is not None else None,
            "delivery_charge": del_chg,
            "total_cost_paise": paise(ordered * uc + del_chg) if r["unit_cost"] is not None else None,
            "ordered_at": str(r["ordered_at"])[:10],
            "expected_at": str(r["expected_at"])[:10],
            "dispatched_at": str(r["dispatched_at"])[:10] if r["dispatched_at"] else None,
            "received_at": str(r["received_at"])[:10] if r["received_at"] else None,
            "status": eff,
            "notes": r["notes"] or "",
        })

    # Pending inbound transfers (1 tick = 0.001 units in execution_store)
    inbound_transfers_by_sp: dict[int, float] = defaultdict(float)
    for tr in transfer_rows:
        rem = max(0, int(tr["quantity_ticks"]) - int(tr["accepted_ticks"]) - int(tr["returned_ticks"])) / 1000.0
        inbound_transfers_by_sp[int(tr["destination_product_id"])] += rem

    for s in saved_suppliers:
        tot = sup_total.get(s["name"], 0)
        s["orders_count"] = tot
        s["reliability_pct"] = round(sup_received[s["name"]] / tot * 100, 1) if tot > 0 else None

    suggested = []
    catalog_products = []
    for item in products:
        sp_id = int(item["shop_product_id"])
        avail = float(item["available_stock"] or 0.0)
        lead_days = max(1, int(item["replenishment_lead_time"] or 2))
        horizon = max(1, int(item["forecast_horizon_days"] or 7))
        pred_demand = float(item["predicted_demand"] or 0.0)
        expected_lead_demand = (pred_demand / horizon) * lead_days
        safety_stock = max(float(item["reorder_point"] or 0.0), float(item["safety_stock"] or 0.0))
        confirmed_incoming = open_po_by_sp.get(sp_id, 0.0) + inbound_transfers_by_sp.get(sp_id, 0.0)
        raw_need = expected_lead_demand + safety_stock - avail - confirmed_incoming
        rec_qty = max(0, int(ceil(raw_need))) if raw_need > 0.05 else 0

        base_price = float(item["procurement_cost"] or 0.0)
        prev_price = last_unit_cost.get(sp_id)

        # Build comparable supplier offers combining registered suppliers & baseline wholesale tiers
        offers = []
        if saved_suppliers:
            for idx, sup in enumerate(saved_suppliers[:4]):
                # Registered suppliers carry deterministic price variation based on lead time
                factor = 0.94 if idx == 0 else (0.97 if idx == 1 else 1.02)
                up = round(base_price * factor, 2)
                del_chg = 0.0 if (rec_qty or 10) >= 15 else 45.0
                offers.append({
                    "supplier_id": sup["supplier_id"],
                    "supplier_name": sup["name"],
                    "availability": "In Stock",
                    "unit_price": up,
                    "min_order_qty": 10 if idx == 0 else 5,
                    "delivery_charge": del_chg,
                    "lead_time_days": int(sup["lead_time_days"]),
                    "previous_purchase_price": prev_price,
                    "reliability_pct": sup.get("reliability_pct"),
                })
        else:
            offers = [
                {
                    "supplier_id": None,
                    "supplier_name": "Local Wholesale Distributor",
                    "availability": "In Stock",
                    "unit_price": round(base_price * 0.94, 2),
                    "min_order_qty": 10,
                    "delivery_charge": 0.0,
                    "lead_time_days": lead_days,
                    "previous_purchase_price": prev_price,
                    "reliability_pct": round(sup_received.get("Local Wholesale Distributor", 0) / sup_total["Local Wholesale Distributor"] * 100, 1) if sup_total.get("Local Wholesale Distributor") else None,
                },
                {
                    "supplier_id": None,
                    "supplier_name": "Standard Catalog Supplier",
                    "availability": "In Stock",
                    "unit_price": round(base_price, 2),
                    "min_order_qty": 1,
                    "delivery_charge": 40.0,
                    "lead_time_days": lead_days + 1,
                    "previous_purchase_price": prev_price,
                    "reliability_pct": None,
                },
            ]

        for off in offers:
            qty_for_cost = max(rec_qty, off["min_order_qty"]) if rec_qty > 0 else 10
            off["estimated_cost_paise"] = paise(off["unit_price"] * max(1, rec_qty) + off["delivery_charge"])
        offers.sort(key=lambda o: (o["unit_price"] * max(1, rec_qty) + o["delivery_charge"], o["lead_time_days"]))
        for idx, off in enumerate(offers):
            off["recommended"] = idx == 0

        catalog_products.append({
            "shop_product_id": sp_id,
            "canonical_product_id": int(item["canonical_product_id"]),
            "product_name": item["product_name"],
            "unit": item["unit"],
            "current_stock": round(avail, 2),
            "safety_stock": round(safety_stock, 2),
            "confirmed_incoming": round(confirmed_incoming, 2),
            "expected_lead_demand": round(expected_lead_demand, 2),
            "purchase_price": base_price,
            "lead_time_days": lead_days,
            "recommended_qty": rec_qty,
            "suppliers": offers,
        })

        if rec_qty > 0:
            best = offers[0]
            highest = max(offers, key=lambda o: o["estimated_cost_paise"])
            savings_paise = max(0, highest["estimated_cost_paise"] - best["estimated_cost_paise"]) if len(offers) >= 2 else 0
            suggested.append({
                "shop_product_id": sp_id,
                "canonical_product_id": int(item["canonical_product_id"]),
                "product_name": item["product_name"],
                "unit": item["unit"],
                "current_stock": round(avail, 2),
                "safety_stock": round(safety_stock, 2),
                "expected_lead_demand": round(expected_lead_demand, 2),
                "confirmed_incoming": round(confirmed_incoming, 2),
                "required_quantity": rec_qty,
                "unit_price": best["unit_price"],
                "delivery_charge": best["delivery_charge"],
                "previous_purchase_price": prev_price,
                "lead_time_days": best["lead_time_days"],
                "estimated_cost_paise": best["estimated_cost_paise"],
                "estimated_savings_paise": savings_paise,
                "best_supplier": best["supplier_name"],
                "suppliers": offers,
            })

    suggested.sort(key=lambda x: x["required_quantity"], reverse=True)
    return {
        "shop_id": shop_id,
        "suggested_purchases": suggested,
        "empty_reason": None if suggested else "No purchase recommendations are available because current stock and confirmed incoming orders cover expected demand.",
        "total_estimated_cost_paise": sum(s["estimated_cost_paise"] for s in suggested),
        "total_estimated_savings_paise": sum(s["estimated_savings_paise"] for s in suggested),
        "status_counts": status_counts,
        "purchase_orders": po_cards,
        "catalog_products": catalog_products,
        "saved_suppliers": saved_suppliers,
    }


def create_kirana_purchase_order(database: Database, shop_id: int, payload: dict) -> dict:
    sp_id = int(payload["shop_product_id"])
    qty = Decimal(str(payload["quantity"]))
    if qty <= 0:
        raise ValueError("Purchase quantity must be greater than zero")
    unit_cost = Decimal(str(payload["unit_cost"])) if payload.get("unit_cost") is not None else None
    delivery_charge = Decimal(str(payload.get("delivery_charge") or 0))
    initial_status = (payload.get("initial_status") or "confirmed").lower()
    if initial_status not in {"draft", "pending", "confirmed"}:
        raise ValueError("Initial PO status must be draft, pending, or confirmed")
    expected_at = str(payload["expected_at"]).strip()
    order_number = (payload.get("order_number") or "").strip() or f"PO-{shop_id}-{int(time() * 1000)}"
    supplier_id = int(payload["supplier_id"]) if payload.get("supplier_id") else None
    supplier_name = (payload.get("supplier_name") or "").strip() or None
    notes = (payload.get("notes") or "").strip() or None

    with database.connection() as connection:
        if supplier_id and not supplier_name:
            sup = database.execute(
                connection,
                "SELECT name FROM shop_suppliers WHERE supplier_id = ? AND shop_id = ?",
                (supplier_id, shop_id),
            ).fetchone()
            if sup:
                supplier_name = sup["name"]
        if unit_cost is None:
            sp = database.execute(
                connection,
                "SELECT procurement_cost FROM shop_products WHERE shop_product_id = ? AND shop_id = ?",
                (sp_id, shop_id),
            ).fetchone()
            if sp is None:
                raise InventoryNotFound("Product does not belong to this shop")
            unit_cost = Decimal(str(sp["procurement_cost"]))

    created = create_purchase_order(
        database,
        shop_id,
        sp_id,
        qty,
        expected_at,
        order_number,
        unit_cost=unit_cost,
    )
    purchase_id = int(created["purchase_id"])
    core_status = "draft" if initial_status == "draft" else "confirmed"
    with database.transaction() as connection:
        database.execute(
            connection,
            "UPDATE incoming_purchases SET status = ?, lifecycle_status = ?, supplier_id = ?, "
            "supplier_name = ?, delivery_charge = ?, notes = ? WHERE purchase_id = ?",
            (
                core_status,
                initial_status,
                supplier_id,
                supplier_name or "Local Wholesale Distributor",
                delivery_charge,
                notes,
                purchase_id,
            ),
        )
    return {
        "purchase_id": purchase_id,
        "order_number": order_number,
        "status": initial_status,
        "quantity_ordered": float(qty),
        "unit_cost": float(unit_cost),
        "delivery_charge": float(delivery_charge),
    }


def update_kirana_purchase_order_status(
    database: Database,
    shop_id: int,
    purchase_id: int,
    next_status: str,
    *,
    received_quantity: Decimal | None = None,
    damaged_quantity: Decimal | None = None,
    shortage_quantity: Decimal | None = None,
    delivery_notes: str | None = None,
    idempotency_key: str | None = None,
) -> dict:
    target = next_status.strip().lower()
    if target not in {"pending", "confirmed", "dispatched", "partially_received", "received", "cancelled"}:
        raise ValueError(f"Unsupported purchase order status: {next_status}")

    with database.connection() as connection:
        row = database.execute(
            connection,
            "SELECT purchase_id, shop_id, quantity_ordered, quantity_received, status, lifecycle_status, notes "
            "FROM incoming_purchases WHERE purchase_id = ?",
            (purchase_id,),
        ).fetchone()
    if row is None or int(row["shop_id"]) != shop_id:
        raise InventoryNotFound("Purchase order not found for this shop")

    current = _effective_po_status(row)
    allowed = {
        "draft": {"pending", "confirmed", "cancelled"},
        "pending": {"confirmed", "cancelled"},
        "confirmed": {"dispatched", "partially_received", "received", "cancelled"},
        "dispatched": {"partially_received", "received", "cancelled"},
        "partially_received": {"partially_received", "received", "cancelled"},
    }
    if target not in allowed.get(current, set()):
        raise ValueError(f"Cannot transition purchase order from '{current}' to '{target}'")

    if target in ("received", "partially_received"):
        ordered = Decimal(str(row["quantity_ordered"]))
        already_recv = Decimal(str(row["quantity_received"]))
        rem = max(Decimal("0"), ordered - already_recv)
        if rem <= 0:
            raise ValueError("All ordered units have already been received for this purchase order")
        recv_now = Decimal(str(received_quantity)) if received_quantity is not None else rem
        if recv_now <= 0:
            raise ValueError("Received quantity must be positive")
        if recv_now > rem:
            raise ValueError(f"Cannot receive {recv_now}; only {rem} remaining on this purchase order")

        idem = (idempotency_key or f"kirana-po-recv-{purchase_id}-{already_recv}-{recv_now}-{int(time())}").strip()
        receive_purchase(database, purchase_id, recv_now, idempotency_key=idem)
        new_recv = already_recv + recv_now
        final_lifecycle = "received" if new_recv >= ordered or target == "received" and received_quantity is None else "partially_received"
        core_st = "received" if new_recv >= ordered else "confirmed"

        note_parts = [str(row["notes"] or "").strip()]
        dmg = Decimal(str(damaged_quantity or 0))
        shrt = Decimal(str(shortage_quantity or 0))
        extra_note = (
            f"Receipt +{recv_now}"
            + (f", damaged {dmg}" if dmg > 0 else "")
            + (f", shortage {shrt}" if shrt > 0 else "")
            + (f" ({delivery_notes.strip()})" if delivery_notes and delivery_notes.strip() else "")
        )
        note_parts.append(extra_note)
        combined_notes = " | ".join(p for p in note_parts if p)[:400]

        with database.transaction() as connection:
            database.execute(
                connection,
                "UPDATE incoming_purchases SET status = ?, lifecycle_status = ?, "
                "notes = ?, received_at = COALESCE(received_at, CURRENT_TIMESTAMP) WHERE purchase_id = ?",
                (core_st, final_lifecycle, combined_notes, purchase_id),
            )
        refresh_alerts(database, shop_id, horizons=(7, 14, 30))
        return {
            "purchase_id": purchase_id,
            "status": final_lifecycle,
            "quantity_received_now": float(recv_now),
            "total_quantity_received": float(new_recv),
            "inventory_updated": True,
        }

    core = "cancelled" if target == "cancelled" else "confirmed"
    with database.transaction() as connection:
        database.execute(
            connection,
            "UPDATE incoming_purchases SET status = ?, lifecycle_status = ?, "
            "dispatched_at = CASE WHEN ? = 'dispatched' THEN CURRENT_TIMESTAMP ELSE dispatched_at END "
            "WHERE purchase_id = ?",
            (core, target, target, purchase_id),
        )
    return {"purchase_id": purchase_id, "status": target, "inventory_updated": False}

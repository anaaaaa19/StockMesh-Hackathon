"""Complete shop-scoped stock discovery, direct transfer requests, donor approvals, reservations & dispatch."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from math import ceil
from time import time
from types import SimpleNamespace
from uuid import uuid4

from stockmesh.analytics.business_common import paise
from stockmesh.db.database import Database
from stockmesh.optimization.geography import haversine_km
from stockmesh.preprocessing.units import normalize_unit
from stockmesh.services.analysis import refresh_alerts
from stockmesh.services.execution_store import ADMIN, ExecutionConflict, digest, dump, units
from stockmesh.services.inventory import InventoryNotFound, apply_inventory_operation
from stockmesh.services.kirana import IST, _simple_tx_status


def _is_demo_row(name: str | None, is_synthetic) -> bool:
    return bool(is_synthetic) or str(name or "").startswith("[DEMO DATA]")


def _ticks(qty: Decimal) -> int:
    return int((qty * Decimal("1000")).to_integral_value())


def get_kirana_nearby_v2(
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
            "SELECT canonical_product_id, shop_product_id, unit, selling_price, procurement_cost "
            "FROM shop_products WHERE shop_id = ?",
            (shop_id,),
        ).fetchall()
        my_map = {int(r["canonical_product_id"]): dict(r) for r in my_products}

        rows = database.execute(
            connection,
            "SELECT s.shop_id, s.name AS shop_name, s.city, s.latitude, s.longitude, s.is_synthetic, "
            "sp.shop_product_id, sp.canonical_product_id, cp.standard_name AS product_name, cp.category, "
            "sp.unit, sp.reorder_point, sp.procurement_cost, sp.selling_price, "
            "i.current_stock, i.reserved_stock, i.updated_at AS stock_updated_at, "
            "g.transferable AS geo_transferable, g.freshness AS geo_freshness "
            "FROM shop_products sp "
            "JOIN inventory i USING (shop_product_id) "
            "JOIN canonical_products cp USING (canonical_product_id) "
            "JOIN shops s ON s.shop_id = sp.shop_id "
            "LEFT JOIN geo_analytics g ON g.shop_product_id = sp.shop_product_id AND g.horizon_days = 7 "
            "AND g.recorded_day = (SELECT MAX(g2.recorded_day) FROM geo_analytics g2 "
            "WHERE g2.shop_product_id = sp.shop_product_id AND g2.horizon_days = 7) "
            "WHERE sp.shop_id <> ?"
            + (" AND sp.canonical_product_id = ?" if canonical_product_id is not None else ""),
            ([shop_id, canonical_product_id] if canonical_product_id is not None else [shop_id]),
        ).fetchall()

    me_demo = _is_demo_row(me["name"], me["is_synthetic"])
    my_lat = float(me["latitude"]) if me["latitude"] is not None else None
    my_lon = float(me["longitude"]) if me["longitude"] is not None else None
    matches = []

    for r in rows:
        if _is_demo_row(r["shop_name"], r["is_synthetic"]) != me_demo:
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
        if mine is None:
            continue
        try:
            if normalize_unit(r["unit"]) != normalize_unit(mine["unit"]):
                continue
        except ValueError:
            continue

        available = max(0.0, float(r["current_stock"] or 0) - float(r["reserved_stock"] or 0))
        protected_min = float(r["reorder_point"] or 0)
        raw_surplus = max(0.0, available - protected_min)
        if r["geo_transferable"] is not None and r["geo_freshness"] == "fresh":
            surplus = min(raw_surplus, float(r["geo_transferable"]))
        else:
            surplus = raw_surplus
        if surplus < 1.0:
            continue

        buyer_sell = float(mine["selling_price"])
        buyer_supplier = float(mine["procurement_cost"] or 0.0)
        indicative_price = round((float(r["procurement_cost"]) + buyer_sell) / 2, 2)
        est_delivery = round(max(25.0, dist * 10.0), 2)
        eta_min = max(15, int(round(dist * 1.25 / 24.0 * 60.0 + 10)))
        matches.append({
            "donor_shop_id": int(r["shop_id"]),
            "donor_shop_name": r["shop_name"],
            "city": r["city"],
            "latitude": float(r["latitude"]),
            "longitude": float(r["longitude"]),
            "distance_km": round(dist, 2),
            "canonical_product_id": cid,
            "product_name": r["product_name"],
            "category": r["category"] or "Grocery",
            "unit": r["unit"],
            "available_quantity": round(surplus, 2),
            "protected_min_stock": round(protected_min, 2),
            "indicative_price": indicative_price,
            "supplier_unit_cost": round(buyer_supplier, 2) if buyer_supplier > 0 else None,
            "estimated_delivery_charge": est_delivery,
            "eta_minutes": eta_min,
            "stock_updated_at": str(r["stock_updated_at"] or "")[:16],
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


def create_kirana_nearby_request_v2(
    database: Database,
    *,
    buyer_shop_id: int,
    donor_shop_id: int,
    canonical_product_id: int,
    quantity: Decimal,
    proposed_price: Decimal | None = None,
    delivery_preference: str = "standard",
    notes: str | None = None,
) -> dict:
    if donor_shop_id == buyer_shop_id:
        raise ValueError("Cannot request stock from your own shop")
    qty = Decimal(str(quantity))
    if not qty.is_finite() or qty <= 0:
        raise ValueError("Requested quantity must be positive")
    pref = (delivery_preference or "standard").strip().lower()
    if pref not in {"standard", "express", "self_pickup"}:
        pref = "standard"

    with database.connection() as connection:
        donor = database.execute(
            connection,
            "SELECT s.shop_id, s.name, s.latitude, s.longitude, s.is_synthetic, "
            "sp.shop_product_id, sp.unit, sp.reorder_point, sp.procurement_cost, "
            "i.current_stock, i.reserved_stock "
            "FROM shop_products sp JOIN shops s USING (shop_id) JOIN inventory i USING (shop_product_id) "
            "WHERE sp.shop_id = ? AND sp.canonical_product_id = ?",
            (donor_shop_id, canonical_product_id),
        ).fetchone()
        buyer = database.execute(
            connection,
            "SELECT s.shop_id, s.name, s.latitude, s.longitude, s.is_synthetic, "
            "sp.shop_product_id, sp.unit, sp.selling_price, sp.procurement_cost "
            "FROM shop_products sp JOIN shops s USING (shop_id) "
            "WHERE sp.shop_id = ? AND sp.canonical_product_id = ?",
            (buyer_shop_id, canonical_product_id),
        ).fetchone()

    if donor is None or buyer is None:
        raise InventoryNotFound("Both shops must carry this product to transfer stock")
    if _is_demo_row(donor["name"], donor["is_synthetic"]) != _is_demo_row(buyer["name"], buyer["is_synthetic"]):
        raise ValueError("Cannot request stock across demo and real shop networks")
    if normalize_unit(donor["unit"]) != normalize_unit(buyer["unit"]):
        raise ValueError(f"Incompatible product units ({donor['unit']} vs {buyer['unit']})")

    donor_avail = Decimal(str(donor["current_stock"])) - Decimal(str(donor["reserved_stock"]))
    protected_min = Decimal(str(donor["reorder_point"]))
    max_shareable = max(Decimal("0"), donor_avail - protected_min)
    if qty > donor_avail or qty > max_shareable:
        raise ExecutionConflict(
            f"Requested {qty} exceeds donor's safe transferable stock ({max_shareable} {donor['unit']} above protected minimum)"
        )

    dist_km = 5.0
    if donor["latitude"] is not None and buyer["latitude"] is not None:
        dist_km = haversine_km(
            SimpleNamespace(latitude=float(donor["latitude"]), longitude=float(donor["longitude"])),
            SimpleNamespace(latitude=float(buyer["latitude"]), longitude=float(buyer["longitude"])),
        )

    unit_price = (
        Decimal(str(proposed_price))
        if proposed_price is not None and Decimal(str(proposed_price)) > 0
        else Decimal(str(round((float(donor["procurement_cost"]) + float(buyer["selling_price"])) / 2, 2)))
    )
    product_paise = paise(unit_price * qty)
    freight_paise = 0 if pref == "self_pickup" else paise(max(25.0, dist_km * 10.0) * (1.25 if pref == "express" else 1.0))
    platform_paise = max(100, paise(product_paise * Decimal("0.01")))
    qty_ticks = _ticks(qty)
    now = int(time())
    tx_id = uuid4().hex
    line_id = f"{tx_id[:12]}-1"
    route_id = f"route-{donor_shop_id}-{buyer_shop_id}-{now}"
    pickup_epoch = now + (1800 if pref == "express" else 3600)
    delivery_epoch = pickup_epoch + max(900, int(dist_km / 24.0 * 3600))
    deadline = now + 86400

    line_term = {
        "line_id": line_id,
        "route_id": route_id,
        "source_kind": "transfer",
        "source_shop_id": donor_shop_id,
        "destination_shop_id": buyer_shop_id,
        "source_product_id": int(donor["shop_product_id"]),
        "destination_product_id": int(buyer["shop_product_id"]),
        "canonical_product_id": canonical_product_id,
        "unit": buyer["unit"],
        "quantity_ticks": qty_ticks,
        "unit_price": str(unit_price),
        "donor_cost_paise": paise(Decimal(str(donor["procurement_cost"])) * qty),
        "product_paise": product_paise,
        "freight_paise": freight_paise,
        "platform_paise": platform_paise,
        "buyer_margin": "0.15",
        "seller_margin": "0.12",
        "pickup_epoch": pickup_epoch,
        "delivery_epoch": delivery_epoch,
        "dispatch_by": pickup_epoch + 1800,
    }
    terms = {
        "mode": "direct_kirana_request",
        "horizon_days": 7,
        "payment_terms": notes or f"Stock transfer request ({pref}) from shop #{donor_shop_id} to shop #{buyer_shop_id}.",
        "delivery_preference": pref,
        "notes": notes or "",
        "reservation_minutes": 120,
        "approval_deadline": deadline,
        "lines": {line_id: line_term},
        "inventory_versions": {},
    }
    rec_hash = digest({"tx_id": tx_id, "line": line_term})

    with database.transaction() as connection:
        database.execute(
            connection,
            "INSERT INTO execution_transactions "
            "(transaction_id, state, version, approval_deadline, recommendation_hash, suppliers_confirmed, created_epoch) "
            "VALUES (?, 'awaiting_approval', 1, ?, ?, 1, ?)",
            (tx_id, deadline, rec_hash, now),
        )
        database.execute(
            connection,
            "INSERT INTO execution_versions (transaction_id, version, snapshot) VALUES (?, 1, ?)",
            (tx_id, dump(terms)),
        )
        for sid in (donor_shop_id, buyer_shop_id):
            database.execute(
                connection,
                "INSERT INTO execution_participants (transaction_id, shop_id) VALUES (?, ?)",
                (tx_id, sid),
            )
        database.execute(
            connection,
            "INSERT INTO execution_lines "
            "(transaction_id, line_id, route_id, source_kind, source_shop_id, destination_shop_id, "
            "source_product_id, destination_product_id, canonical_product_id, unit, quantity_ticks, "
            "product_paise, freight_paise, platform_paise) "
            "VALUES (?, ?, ?, 'transfer', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                tx_id,
                line_id,
                route_id,
                donor_shop_id,
                buyer_shop_id,
                int(donor["shop_product_id"]),
                int(buyer["shop_product_id"]),
                canonical_product_id,
                buyer["unit"],
                qty_ticks,
                product_paise,
                freight_paise,
                platform_paise,
            ),
        )
        database.execute(
            connection,
            "INSERT INTO execution_approvals (transaction_id, version, shop_id, decision, decided_epoch) "
            "VALUES (?, 1, ?, 'approved', ?)",
            (tx_id, buyer_shop_id, now),
        )
        database.execute(
            connection,
            "INSERT INTO execution_events (event_id, transaction_id, sequence, actor, event_type, from_state, to_state, occurred_epoch, detail) "
            "VALUES (?, ?, 1, ?, 'proposal_created', NULL, 'awaiting_approval', ?, ?)",
            (uuid4().hex, tx_id, f"shop:{buyer_shop_id}", now, dump({"line_id": line_id, "quantity": str(qty), "proposed_price": str(unit_price), "delivery_preference": pref})),
        )
        database.execute(
            connection,
            "INSERT INTO execution_events (event_id, transaction_id, sequence, actor, event_type, from_state, to_state, occurred_epoch, detail) "
            "VALUES (?, ?, 2, ?, 'shop_approved', 'awaiting_approval', 'awaiting_approval', ?, ?)",
            (uuid4().hex, tx_id, f"shop:{buyer_shop_id}", now, dump({"shop_id": buyer_shop_id})),
        )

    return {
        "transaction_id": tx_id,
        "line_id": line_id,
        "state": "awaiting_approval",
        "status_label": "Request Sent",
        "buyer_approved": True,
        "unit_price": float(unit_price),
        "total_paise": product_paise + freight_paise + platform_paise,
    }


def _next_seq(database: Database, connection, tx_id: str) -> int:
    row = database.execute(
        connection,
        "SELECT COALESCE(MAX(sequence), 0) + 1 AS ns FROM execution_events WHERE transaction_id = ?",
        (tx_id,),
    ).fetchone()
    return int(row["ns"])


def donor_or_shop_order_action(
    database: Database,
    shop_id: int,
    transaction_id: str,
    *,
    action: str,
    version: int | None = None,
    counter_quantity: Decimal | None = None,
    counter_price: Decimal | None = None,
    note: str | None = None,
) -> dict:
    """Execute shop-authorized transfer stage transitions: accept(+reserve), reject, counter, prepare, dispatch."""
    act = action.strip().lower()
    now = int(time())

    with database.transaction() as connection:
        tx = database.execute(
            connection,
            "SELECT transaction_id, state, version FROM execution_transactions WHERE transaction_id = ?",
            (transaction_id,),
        ).fetchone()
        if tx is None:
            raise InventoryNotFound("Order request not found")
        if version is not None and int(tx["version"]) != int(version):
            raise ExecutionConflict("This request was updated concurrently. Refresh and retry.")

        part = database.execute(
            connection,
            "SELECT shop_id FROM execution_participants WHERE transaction_id = ? AND shop_id = ?",
            (transaction_id, shop_id),
        ).fetchone()
        if part is None:
            raise PermissionError("Your shop is not authorized to access this transfer")

        lines = database.execute(
            connection,
            "SELECT * FROM execution_lines WHERE transaction_id = ? AND voided = 0",
            (transaction_id,),
        ).fetchall()
        if not lines:
            raise InventoryNotFound("No active lines on transfer")
        line = lines[0]

        ver_row = database.execute(
            connection,
            "SELECT snapshot FROM execution_versions WHERE transaction_id = ? AND version = ?",
            (transaction_id, tx["version"]),
        ).fetchone()
        terms = json.loads(ver_row["snapshot"]) if ver_row else {}
        seq = _next_seq(database, connection, transaction_id)
        cur_state = tx["state"]

        if act == "reject":
            if cur_state not in ("awaiting_approval", "reserved", "scheduled"):
                raise ExecutionConflict(f"Cannot reject order in state {cur_state}")
            if cur_state in ("reserved", "scheduled") and line["source_product_id"] and int(line["reserved_ticks"]) > 0:
                rel_qty = Decimal(int(line["reserved_ticks"])) / Decimal("1000")
                apply_inventory_operation(
                    database,
                    int(line["source_product_id"]),
                    "release",
                    rel_qty,
                    connection=connection,
                    idempotency_key=f"kirana-rel-rej-{transaction_id}-{now}",
                    note=f"Released reservation on rejected order {transaction_id}",
                    managed_reservation=True,
                )
                database.execute(
                    connection,
                    "UPDATE execution_lines SET reserved_ticks = 0 WHERE transaction_id = ?",
                    (transaction_id,),
                )
            database.execute(
                connection,
                "UPDATE execution_transactions SET state = 'rejected' WHERE transaction_id = ?",
                (transaction_id,),
            )
            database.execute(
                connection,
                "INSERT INTO execution_approvals (transaction_id, version, shop_id, decision, decided_epoch) "
                "VALUES (?, ?, ?, 'rejected', ?) "
                "ON CONFLICT (transaction_id, version, shop_id) DO UPDATE SET decision = 'rejected', decided_epoch = excluded.decided_epoch",
                (transaction_id, tx["version"], shop_id, now),
            )
            database.execute(
                connection,
                "INSERT INTO execution_events (event_id, transaction_id, sequence, actor, event_type, from_state, to_state, occurred_epoch, detail) "
                "VALUES (?, ?, ?, ?, 'proposal_rejected', ?, 'rejected', ?, ?)",
                (uuid4().hex, transaction_id, seq, f"shop:{shop_id}", cur_state, now, dump({"note": note or "Declined by shop"})),
            )
            return {"transaction_id": transaction_id, "state": "rejected", "status_label": "Cancelled"}

        if act == "counter":
            if cur_state != "awaiting_approval":
                raise ExecutionConflict("Counter-offers are only allowed while waiting for approval")
            new_qty = Decimal(str(counter_quantity)) if counter_quantity is not None else Decimal(int(line["quantity_ticks"])) / Decimal("1000")
            if new_qty <= 0:
                raise ValueError("Proposed quantity must be positive")
            old_qty = Decimal(int(line["quantity_ticks"])) / Decimal("1000")
            old_unit_price = (Decimal(int(line["product_paise"])) / Decimal("100")) / old_qty if old_qty > 0 else Decimal("0")
            new_price = Decimal(str(counter_price)) if counter_price is not None else old_unit_price
            if new_price <= 0:
                raise ValueError("Proposed price must be positive")

            if line["source_product_id"]:
                sp = database.execute(
                    connection,
                    "SELECT sp.reorder_point, i.current_stock, i.reserved_stock "
                    "FROM shop_products sp JOIN inventory i USING (shop_product_id) WHERE sp.shop_product_id = ?",
                    (line["source_product_id"],),
                ).fetchone()
                avail = Decimal(str(sp["current_stock"])) - Decimal(str(sp["reserved_stock"]))
                if new_qty > max(Decimal("0"), avail - Decimal(str(sp["reorder_point"]))):
                    raise ExecutionConflict("Counter quantity exceeds donor safe transferable surplus")

            new_ticks = _ticks(new_qty)
            new_prod_paise = paise(new_price * new_qty)
            new_plat_paise = max(100, paise(new_prod_paise * Decimal("0.01")))
            new_ver = int(tx["version"]) + 1
            rec_hash = digest({"tx_id": transaction_id, "v": new_ver, "qty": new_ticks, "price": new_prod_paise})
            database.execute(
                connection,
                "UPDATE execution_lines SET quantity_ticks = ?, product_paise = ?, platform_paise = ? "
                "WHERE transaction_id = ? AND line_id = ?",
                (new_ticks, new_prod_paise, new_plat_paise, transaction_id, line["line_id"]),
            )
            database.execute(
                connection,
                "UPDATE execution_transactions SET version = ?, recommendation_hash = ? WHERE transaction_id = ?",
                (new_ver, rec_hash, transaction_id),
            )
            database.execute(
                connection,
                "INSERT INTO execution_versions (transaction_id, version, snapshot) VALUES (?, ?, ?)",
                (transaction_id, new_ver, dump(terms)),
            )
            # Counter-offer sender automatically approves new terms; counterparty must review & approve
            database.execute(
                connection,
                "INSERT INTO execution_approvals (transaction_id, version, shop_id, decision, decided_epoch) "
                "VALUES (?, ?, ?, 'approved', ?)",
                (transaction_id, new_ver, shop_id, now),
            )
            database.execute(
                connection,
                "INSERT INTO execution_events (event_id, transaction_id, sequence, actor, event_type, from_state, to_state, occurred_epoch, detail) "
                "VALUES (?, ?, ?, ?, 'proposal_revised', 'awaiting_approval', 'awaiting_approval', ?, ?)",
                (uuid4().hex, transaction_id, seq, f"shop:{shop_id}", now, dump({"quantity": str(new_qty), "unit_price": str(new_price), "note": note or "Revised offer"})),
            )
            return {"transaction_id": transaction_id, "state": "awaiting_approval", "version": new_ver, "status_label": "Counter-Offer Sent"}

        if act == "accept":
            if cur_state != "awaiting_approval":
                raise ExecutionConflict(f"Order is already {cur_state}")
            database.execute(
                connection,
                "INSERT INTO execution_approvals (transaction_id, version, shop_id, decision, decided_epoch) "
                "VALUES (?, ?, ?, 'approved', ?) "
                "ON CONFLICT (transaction_id, version, shop_id) DO UPDATE SET decision = 'approved', decided_epoch = excluded.decided_epoch",
                (transaction_id, tx["version"], shop_id, now),
            )
            participants = {
                int(r["shop_id"])
                for r in database.execute(
                    connection, "SELECT shop_id FROM execution_participants WHERE transaction_id = ?", (transaction_id,)
                ).fetchall()
            }
            approved_by = {
                int(r["shop_id"])
                for r in database.execute(
                    connection,
                    "SELECT shop_id FROM execution_approvals WHERE transaction_id = ? AND version = ? AND decision = 'approved'",
                    (transaction_id, tx["version"]),
                ).fetchall()
            }
            if participants <= approved_by:
                # Atomically reserve stock on every donor line (concurrency-safe!)
                for ln in lines:
                    if ln["source_product_id"] is None:
                        continue
                    qty = Decimal(int(ln["quantity_ticks"])) / Decimal("1000")
                    sp = database.execute(
                        connection,
                        "SELECT sp.reorder_point, i.current_stock, i.reserved_stock "
                        "FROM shop_products sp JOIN inventory i USING (shop_product_id) WHERE sp.shop_product_id = ?",
                        (ln["source_product_id"],),
                    ).fetchone()
                    avail = Decimal(str(sp["current_stock"])) - Decimal(str(sp["reserved_stock"]))
                    if qty > avail:
                        raise ExecutionConflict("Insufficient unreserved stock on donor shop for atomic reservation")
                    if avail - qty < Decimal(str(sp["reorder_point"])):
                        raise ExecutionConflict("Transfer would drop donor shop below protected minimum stock")

                    apply_inventory_operation(
                        database,
                        int(ln["source_product_id"]),
                        "reserve",
                        qty,
                        connection=connection,
                        idempotency_key=f"kirana-reserve-{transaction_id}-{ln['line_id']}-v{tx['version']}",
                        note=f"Reserved for stock transfer {transaction_id}",
                        managed_reservation=True,
                    )
                    database.execute(
                        connection,
                        "UPDATE execution_lines SET reserved_ticks = quantity_ticks WHERE transaction_id = ? AND line_id = ?",
                        (transaction_id, ln["line_id"]),
                    )
                    existing_fin = database.execute(
                        connection,
                        "SELECT COUNT(*) AS cnt FROM execution_finance WHERE transaction_id = ? AND line_id = ? AND kind IN ('product','freight','platform')",
                        (transaction_id, ln["line_id"]),
                    ).fetchone()["cnt"]
                    if int(existing_fin) == 0:
                        for fin_kind, fin_amt in (
                            ("product", int(ln["product_paise"])),
                            ("freight", int(ln["freight_paise"])),
                            ("platform", int(ln["platform_paise"])),
                        ):
                            if fin_amt > 0:
                                database.execute(
                                    connection,
                                    "INSERT INTO execution_finance (entry_id, transaction_id, line_id, kind, amount_paise, occurred_epoch) "
                                    "VALUES (?, ?, ?, ?, ?, ?)",
                                    (uuid4().hex, transaction_id, ln["line_id"], fin_kind, fin_amt, now),
                                )
                res_exp = now + 86400
                database.execute(
                    connection,
                    "UPDATE execution_transactions SET state = 'reserved', reservation_expires = ? WHERE transaction_id = ?",
                    (res_exp, transaction_id),
                )
                database.execute(
                    connection,
                    "INSERT INTO execution_events (event_id, transaction_id, sequence, actor, event_type, from_state, to_state, occurred_epoch, detail) "
                    "VALUES (?, ?, ?, ?, 'stock_reserved', 'awaiting_approval', 'reserved', ?, ?)",
                    (uuid4().hex, transaction_id, seq, f"shop:{shop_id}", now, dump({"reservation_expires": res_exp})),
                )
                return {"transaction_id": transaction_id, "state": "reserved", "status_label": "Stock Reserved"}

            return {"transaction_id": transaction_id, "state": "awaiting_approval", "status_label": "Approved"}

        if act == "prepare":
            if int(line["source_shop_id"] or 0) != shop_id:
                raise PermissionError("Only the supplying shop can mark stock as preparing/ready")
            if cur_state != "reserved":
                raise ExecutionConflict("Stock must be reserved before preparing")
            database.execute(
                connection,
                "UPDATE execution_transactions SET state = 'scheduled' WHERE transaction_id = ?",
                (transaction_id,),
            )
            database.execute(
                connection,
                "INSERT INTO execution_events (event_id, transaction_id, sequence, actor, event_type, from_state, to_state, occurred_epoch, detail) "
                "VALUES (?, ?, ?, ?, 'approved_route_scheduled', 'reserved', 'scheduled', ?, ?)",
                (uuid4().hex, transaction_id, seq, f"shop:{shop_id}", now, dump({"stage": "Preparing / Ready for Pickup"})),
            )
            return {"transaction_id": transaction_id, "state": "scheduled", "status_label": "Preparing Stock"}

        if act == "dispatch":
            if int(line["source_shop_id"] or 0) != shop_id:
                raise PermissionError("Only the supplying shop can dispatch this transfer")
            if cur_state not in ("reserved", "scheduled"):
                raise ExecutionConflict(f"Order must be reserved or preparing before dispatch (currently {cur_state})")
            for ln in lines:
                qty = Decimal(int(ln["quantity_ticks"])) / Decimal("1000")
                if ln["source_product_id"] is not None:
                    if int(ln["reserved_ticks"]) > 0:
                        apply_inventory_operation(
                            database,
                            int(ln["source_product_id"]),
                            "release",
                            qty,
                            connection=connection,
                            idempotency_key=f"kirana-disp-rel-{transaction_id}-{ln['line_id']}",
                            note=f"Release reservation at dispatch {transaction_id}",
                            managed_reservation=True,
                        )
                    apply_inventory_operation(
                        database,
                        int(ln["source_product_id"]),
                        "adjustment",
                        -qty,
                        connection=connection,
                        idempotency_key=f"kirana-disp-out-{transaction_id}-{ln['line_id']}",
                        note=f"Dispatched to shop #{ln['destination_shop_id']} ({transaction_id})",
                    )
                database.execute(
                    connection,
                    "UPDATE execution_lines SET reserved_ticks = 0, transit_ticks = quantity_ticks, dispatched_epoch = ? "
                    "WHERE transaction_id = ? AND line_id = ?",
                    (now, transaction_id, ln["line_id"]),
                )
            database.execute(
                connection,
                "UPDATE execution_transactions SET state = 'dispatched' WHERE transaction_id = ?",
                (transaction_id,),
            )
            database.execute(
                connection,
                "INSERT INTO execution_events (event_id, transaction_id, sequence, actor, event_type, from_state, to_state, occurred_epoch, detail) "
                "VALUES (?, ?, ?, ?, 'shipment_dispatched', ?, 'dispatched', ?, ?)",
                (uuid4().hex, transaction_id, seq, f"shop:{shop_id}", cur_state, now, dump({"dispatched_by": shop_id})),
            )
            return {"transaction_id": transaction_id, "state": "dispatched", "status_label": "In Transit"}

        if act == "cancel":
            if cur_state not in ("awaiting_approval", "reserved", "scheduled"):
                raise ExecutionConflict(f"Cannot cancel order once it is {cur_state}")
            if cur_state in ("reserved", "scheduled") and line["source_product_id"] and int(line["reserved_ticks"]) > 0:
                rel_qty = Decimal(int(line["reserved_ticks"])) / Decimal("1000")
                apply_inventory_operation(
                    database,
                    int(line["source_product_id"]),
                    "release",
                    rel_qty,
                    connection=connection,
                    idempotency_key=f"kirana-rel-cancel-{transaction_id}-{now}",
                    note=f"Released reservation on cancelled order {transaction_id}",
                    managed_reservation=True,
                )
                database.execute(
                    connection,
                    "UPDATE execution_lines SET reserved_ticks = 0, voided = 1 WHERE transaction_id = ?",
                    (transaction_id,),
                )
            database.execute(
                connection,
                "UPDATE execution_transactions SET state = 'cancelled' WHERE transaction_id = ?",
                (transaction_id,),
            )
            database.execute(
                connection,
                "INSERT INTO execution_events (event_id, transaction_id, sequence, actor, event_type, from_state, to_state, occurred_epoch, detail) "
                "VALUES (?, ?, ?, ?, 'proposal_cancelled', ?, 'cancelled', ?, ?)",
                (uuid4().hex, transaction_id, seq, f"shop:{shop_id}", cur_state, now, dump({"note": note or "Cancelled by participant"})),
            )
            return {"transaction_id": transaction_id, "state": "cancelled", "status_label": "Cancelled"}

        if act == "fail_delivery":
            if cur_state not in ("scheduled", "dispatched"):
                raise ExecutionConflict(f"Cannot mark delivery failed from state {cur_state}")
            for ln in lines:
                qty = Decimal(int(ln["quantity_ticks"])) / Decimal("1000")
                if ln["source_product_id"] is not None:
                    if int(ln["reserved_ticks"]) > 0:
                        apply_inventory_operation(
                            database,
                            int(ln["source_product_id"]),
                            "release",
                            Decimal(int(ln["reserved_ticks"])) / Decimal("1000"),
                            connection=connection,
                            idempotency_key=f"kirana-fail-rel-{transaction_id}-{ln['line_id']}",
                            note=f"Release reservation on failed delivery {transaction_id}",
                            managed_reservation=True,
                        )
                    if int(ln["transit_ticks"]) > 0:
                        apply_inventory_operation(
                            database,
                            int(ln["source_product_id"]),
                            "adjustment",
                            qty,
                            connection=connection,
                            idempotency_key=f"kirana-fail-rest-{transaction_id}-{ln['line_id']}",
                            note=f"Restored stock after failed delivery {transaction_id}",
                        )
                database.execute(
                    connection,
                    "UPDATE execution_lines SET reserved_ticks = 0, transit_ticks = 0 WHERE transaction_id = ? AND line_id = ?",
                    (transaction_id, ln["line_id"]),
                )
            database.execute(
                connection,
                "UPDATE execution_transactions SET state = 'failed' WHERE transaction_id = ?",
                (transaction_id,),
            )
            database.execute(
                connection,
                "INSERT INTO execution_events (event_id, transaction_id, sequence, actor, event_type, from_state, to_state, occurred_epoch, detail) "
                "VALUES (?, ?, ?, ?, 'delivery_failed', ?, 'failed', ?, ?)",
                (uuid4().hex, transaction_id, seq, f"shop:{shop_id}", cur_state, now, dump({"note": note or "Delivery failed / returned"})),
            )
            return {"transaction_id": transaction_id, "state": "failed", "status_label": "Failed Delivery"}

        raise ValueError(f"Unsupported action: {action}")


def confirm_kirana_delivery_v2(database: Database, shop_id: int, transaction_id: str) -> dict:
    now = int(time())
    affected_shops = {shop_id}
    with database.transaction() as connection:
        tx = database.execute(
            connection,
            "SELECT transaction_id, state FROM execution_transactions WHERE transaction_id = ?",
            (transaction_id,),
        ).fetchone()
        if tx is None:
            raise InventoryNotFound("Order not found")
        if tx["state"] not in ("dispatched", "partially_delivered"):
            raise ExecutionConflict("Order is not currently in transit")

        lines = database.execute(
            connection,
            "SELECT * FROM execution_lines WHERE transaction_id = ? AND voided = 0",
            (transaction_id,),
        ).fetchall()
        delivered_any = False
        for ln in lines:
            if int(ln["destination_shop_id"]) != shop_id or int(ln["transit_ticks"]) <= 0:
                continue
            if ln["source_shop_id"]:
                affected_shops.add(int(ln["source_shop_id"]))
            qty = Decimal(int(ln["transit_ticks"])) / Decimal("1000")
            apply_inventory_operation(
                database,
                int(ln["destination_product_id"]),
                "purchase",
                qty,
                connection=connection,
                idempotency_key=f"kirana-dlv-in-{transaction_id}-{ln['line_id']}",
                note=f"Delivery received from transfer {transaction_id}",
            )
            database.execute(
                connection,
                "UPDATE execution_lines SET transit_ticks = 0, accepted_ticks = quantity_ticks "
                "WHERE transaction_id = ? AND line_id = ?",
                (transaction_id, ln["line_id"]),
            )
            delivered_any = True
        if not delivered_any:
            raise ExecutionConflict("No in-transit delivery waiting for your shop on this order")

        seq = _next_seq(database, connection, transaction_id)
        database.execute(
            connection,
            "UPDATE execution_transactions SET state = 'delivered' WHERE transaction_id = ?",
            (transaction_id,),
        )
        database.execute(
            connection,
            "INSERT INTO execution_events (event_id, transaction_id, sequence, actor, event_type, from_state, to_state, occurred_epoch, detail) "
            "VALUES (?, ?, ?, ?, 'delivery_verified', ?, 'delivered', ?, ?)",
            (uuid4().hex, transaction_id, seq, f"shop:{shop_id}", tx["state"], now, dump({"confirmed_by": shop_id})),
        )

    for sid in affected_shops:
        refresh_alerts(database, sid, horizons=(7, 14, 30))
    return {"confirmed": True, "state": "delivered", "status_label": "Delivered"}


def record_kirana_payment_v2(database: Database, shop_id: int, transaction_id: str) -> dict:
    now = int(time())
    with database.transaction() as connection:
        tx = database.execute(
            connection,
            "SELECT transaction_id, state FROM execution_transactions WHERE transaction_id = ?",
            (transaction_id,),
        ).fetchone()
        if tx is None:
            raise InventoryNotFound("Order not found")
        if tx["state"] not in ("delivered", "partially_delivered"):
            raise ExecutionConflict("Delivery must be confirmed before recording payment")

        lines = database.execute(
            connection,
            "SELECT l.* FROM execution_lines l WHERE l.transaction_id = ? AND l.voided = 0",
            (transaction_id,),
        ).fetchall()
        paid_any = False
        for ln in lines:
            if int(ln["destination_shop_id"]) != shop_id:
                continue
            fin_rows = database.execute(
                connection,
                "SELECT kind, COALESCE(SUM(amount_paise), 0) AS total "
                "FROM execution_finance WHERE transaction_id = ? AND line_id = ? GROUP BY kind",
                (transaction_id, ln["line_id"]),
            ).fetchall()
            fin_map = {r["kind"]: int(r["total"]) for r in fin_rows}
            gross = sum(fin_map.get(k, 0) for k in ("product", "freight", "platform"))
            if gross == 0:
                for fin_kind, fin_amt in (
                    ("product", int(ln["product_paise"])),
                    ("freight", int(ln["freight_paise"])),
                    ("platform", int(ln["platform_paise"])),
                ):
                    if fin_amt > 0:
                        database.execute(
                            connection,
                            "INSERT INTO execution_finance (entry_id, transaction_id, line_id, kind, amount_paise, occurred_epoch) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            (uuid4().hex, transaction_id, ln["line_id"], fin_kind, fin_amt, now),
                        )
                        gross += fin_amt
            oblig = max(0, gross - fin_map.get("credit", 0))
            paid = max(0, fin_map.get("payment", 0) - fin_map.get("refund", 0))
            due = oblig - paid
            if due > 0:
                database.execute(
                    connection,
                    "INSERT INTO execution_finance (entry_id, transaction_id, line_id, kind, amount_paise, occurred_epoch) "
                    "VALUES (?, ?, ?, 'payment', ?, ?)",
                    (uuid4().hex, transaction_id, ln["line_id"], due, now),
                )
                paid_any = True
        if not paid_any:
            raise ExecutionConflict("No pending balance found for your shop on this order")

        seq = _next_seq(database, connection, transaction_id)
        database.execute(
            connection,
            "UPDATE execution_transactions SET state = 'completed' WHERE transaction_id = ?",
            (transaction_id,),
        )
        database.execute(
            connection,
            "INSERT INTO execution_events (event_id, transaction_id, sequence, actor, event_type, from_state, to_state, occurred_epoch, detail) "
            "VALUES (?, ?, ?, ?, 'settlement_posted', ?, 'completed', ?, ?)",
            (uuid4().hex, transaction_id, seq, f"shop:{shop_id}", tx["state"], now, dump({"paid_by": shop_id})),
        )
    return {"paid": True, "transaction_id": transaction_id, "state": "completed"}


def get_kirana_orders_v2(database: Database, shop_id: int) -> dict:
    with database.connection() as connection:
        tx_rows = database.execute(
            connection,
            "SELECT t.* FROM execution_transactions t "
            "JOIN execution_participants p USING (transaction_id) "
            "WHERE p.shop_id = ? ORDER BY t.created_epoch DESC LIMIT 100",
            (shop_id,),
        ).fetchall()
        shop_names = {
            int(r["shop_id"]): r["name"]
            for r in database.execute(connection, "SELECT shop_id, name FROM shops").fetchall()
        }
        prod_names = {
            int(r["canonical_product_id"]): r["standard_name"]
            for r in database.execute(connection, "SELECT canonical_product_id, standard_name FROM canonical_products").fetchall()
        }
        line_rows = database.execute(
            connection,
            "SELECT l.*, f.obligations_paise, f.amount_paid_paise, "
            "sp.procurement_cost AS donor_cost, i.current_stock AS donor_curr, i.reserved_stock AS donor_res "
            "FROM execution_lines l "
            "LEFT JOIN ("
            "  SELECT transaction_id, line_id, "
            "    COALESCE(SUM(CASE WHEN kind IN ('product','freight','platform') THEN amount_paise ELSE 0 END), 0) "
            "    - COALESCE(SUM(CASE WHEN kind = 'credit' THEN amount_paise ELSE 0 END), 0) AS obligations_paise, "
            "    COALESCE(SUM(CASE WHEN kind = 'payment' THEN amount_paise ELSE 0 END), 0) "
            "    - COALESCE(SUM(CASE WHEN kind = 'refund' THEN amount_paise ELSE 0 END), 0) AS amount_paid_paise "
            "  FROM execution_finance GROUP BY transaction_id, line_id"
            ") f ON f.transaction_id = l.transaction_id AND f.line_id = l.line_id "
            "LEFT JOIN shop_products sp ON sp.shop_product_id = l.source_product_id "
            "LEFT JOIN inventory i ON i.shop_product_id = l.source_product_id "
            "WHERE l.voided = 0",
        ).fetchall()
        approvals_rows = database.execute(
            connection, "SELECT transaction_id, version, shop_id, decision FROM execution_approvals"
        ).fetchall()
        part_rows = database.execute(
            connection, "SELECT transaction_id, shop_id FROM execution_participants"
        ).fetchall()
        ver_rows = database.execute(
            connection, "SELECT transaction_id, version, snapshot FROM execution_versions"
        ).fetchall()

    lines_by_tx = defaultdict(list)
    for r in line_rows:
        lines_by_tx[r["transaction_id"]].append(r)
    approvals_by_tx = defaultdict(dict)
    for r in approvals_rows:
        approvals_by_tx[r["transaction_id"], int(r["version"])][int(r["shop_id"])] = r["decision"]
    parts_by_tx = defaultdict(set)
    for r in part_rows:
        parts_by_tx[r["transaction_id"]].add(int(r["shop_id"]))
    terms_by_tx_ver = {(r["transaction_id"], int(r["version"])): json.loads(r["snapshot"]) for r in ver_rows}

    incoming, outgoing, deliveries, payments = [], [], [], []
    for tx in tx_rows:
        tx_id = tx["transaction_id"]
        lines = lines_by_tx.get(tx_id, [])
        if not lines:
            continue
        fl = lines[0]
        ver = int(tx["version"])
        app_map = approvals_by_tx.get((tx_id, ver), {})
        parts = parts_by_tx.get(tx_id, set())
        my_dec = app_map.get(shop_id)
        tx_state = tx["state"]
        needs_my_approval = tx_state == "awaiting_approval" and shop_id in parts and my_dec is None
        is_incoming = any(int(l["source_shop_id"] or 0) == shop_id for l in lines)
        is_outgoing = any(int(l["destination_shop_id"]) == shop_id for l in lines)

        outstanding = 0
        total_paise = 0
        for l in lines:
            fallback_oblig = int(l["product_paise"]) + int(l["freight_paise"]) + int(l["platform_paise"])
            oblig = int(l["obligations_paise"]) if (l["obligations_paise"] is not None and int(l["obligations_paise"]) > 0) else fallback_oblig
            paid = int(l["amount_paid_paise"] or 0)
            total_paise += oblig
            if int(l["destination_shop_id"]) == shop_id:
                outstanding += max(0, oblig - paid)

        qty = float(sum(Decimal(int(l["quantity_ticks"])) / Decimal("1000") for l in lines))
        product_paise = sum(int(l["product_paise"]) for l in lines)
        unit_price = round((product_paise / 100.0) / qty, 2) if qty > 0 else 0.0
        donor_cost_paise = paise(Decimal(str(fl["donor_cost"] or 0)) * Decimal(str(qty)))
        expected_earnings_paise = product_paise - donor_cost_paise
        donor_avail = (
            max(0.0, float(fl["donor_curr"] or 0) - float(fl["donor_res"] or 0))
            if fl["donor_curr"] is not None
            else None
        )
        remaining_after = (
            round(max(0.0, donor_avail - qty), 2)
            if donor_avail is not None and tx_state == "awaiting_approval"
            else donor_avail
        )

        status_label = _simple_tx_status(
            tx_state, my_shop_id=shop_id, needs_my_approval=needs_my_approval, outstanding_paise=outstanding
        )
        if tx_state == "reserved":
            status_label = "Stock Reserved"

        terms = terms_by_tx_ver.get((tx_id, ver), {})
        stages = [
            {"label": "Request Sent", "done": True},
            {"label": "Approved", "done": tx_state in ("reserved", "scheduled", "dispatched", "partially_delivered", "delivered", "completed")},
            {"label": "Stock Reserved", "done": tx_state in ("reserved", "scheduled", "dispatched", "partially_delivered", "delivered", "completed")},
            {"label": "Dispatched", "done": tx_state in ("dispatched", "partially_delivered", "delivered", "completed")},
            {"label": "Delivered", "done": tx_state in ("delivered", "completed")},
            {"label": "Payment Completed", "done": tx_state == "completed" and outstanding == 0},
        ]
        if tx_state in ("rejected", "cancelled", "expired", "failed"):
            stages = [{"label": "Request Sent", "done": True}, {"label": tx_state.title(), "done": True, "tone": "red"}]

        card = {
            "transaction_id": tx_id,
            "state": tx_state,
            "status_label": status_label,
            "version": ver,
            "created_at": datetime.fromtimestamp(int(tx["created_epoch"]), IST).strftime("%d %b %Y"),
            "product_name": prod_names.get(int(fl["canonical_product_id"]), "Stock Item"),
            "quantity": qty,
            "approved_quantity": qty if tx_state in ("reserved", "scheduled", "dispatched", "partially_delivered", "delivered", "completed") else None,
            "unit": fl["unit"],
            "unit_price": unit_price,
            "buyer_shop_name": shop_names.get(int(fl["destination_shop_id"]), f"Shop #{fl['destination_shop_id']}").replace("[DEMO DATA] ", ""),
            "seller_shop_name": (
                shop_names.get(int(fl["source_shop_id"]), "Local Wholesale Supplier").replace("[DEMO DATA] ", "")
                if fl["source_shop_id"]
                else "Local Wholesale Supplier"
            ),
            "other_shop_name": (
                shop_names.get(int(fl["destination_shop_id"]), f"Shop #{fl['destination_shop_id']}")
                if is_incoming
                else shop_names.get(int(fl["source_shop_id"]), "Local Wholesale Supplier")
                if fl["source_shop_id"]
                else "Local Wholesale Supplier"
            ),
            "direction": "incoming" if is_incoming and not is_outgoing else "outgoing",
            "needs_my_approval": needs_my_approval,
            "can_prepare": is_incoming and tx_state == "reserved",
            "can_dispatch": is_incoming and tx_state in ("reserved", "scheduled"),
            "can_cancel": tx_state in ("awaiting_approval", "reserved", "scheduled"),
            "can_confirm_delivery": is_outgoing and tx_state in ("dispatched", "partially_delivered"),
            "can_record_payment": is_outgoing and outstanding > 0 and tx_state in ("delivered", "partially_delivered", "disputed"),
            "can_counter": needs_my_approval and is_incoming,
            "expected_earnings_paise": expected_earnings_paise if is_incoming else None,
            "expected_revenue_paise": product_paise if is_incoming else None,
            "remaining_stock_after_transfer": remaining_after if is_incoming else None,
            "outstanding_paise": outstanding,
            "total_paise": total_paise,
            "delivery_preference": terms.get("delivery_preference", "standard"),
            "notes": terms.get("notes") or terms.get("payment_terms") or "",
            "eta": None,
            "timeline": stages,
        }
        if is_incoming or needs_my_approval:
            incoming.append(card)
        if is_outgoing:
            outgoing.append(card)
        if tx_state in ("reserved", "scheduled", "dispatched", "partially_delivered", "delivered", "disputed"):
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

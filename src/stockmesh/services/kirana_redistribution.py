"""Profitable Stock Opportunities calculation, filtering, ranking, and persistence."""

from datetime import date
from decimal import Decimal
from math import floor
from types import SimpleNamespace

from stockmesh.analytics.business_common import paise
from stockmesh.db.database import Database
from stockmesh.optimization.geography import haversine_km
from stockmesh.preprocessing.units import is_indivisible_unit, normalize_unit
from stockmesh.services.analysis import analyze_network_inventory


def get_kirana_opportunities(
    database: Database,
    shop_id: int,
    *,
    max_radius_km: float = 50.0,
    scope: str = "shop",
) -> dict:
    """Evaluate donor-recipient stock redistribution pairs using true net economic benefit."""
    today = date.today()
    network = analyze_network_inventory(database, requested_horizon_days=7)
    recs = network["recommendations"]

    with database.connection() as connection:
        shop_rows = database.execute(
            connection,
            "SELECT shop_id, name, city, latitude, longitude, is_synthetic FROM shops",
        ).fetchall()
        lot_rows = database.execute(
            connection,
            "SELECT shop_product_id, MIN(expiry_date) AS earliest_expiry "
            "FROM inventory_lots WHERE remaining_quantity > 0 AND expiry_date IS NOT NULL "
            "GROUP BY shop_product_id",
        ).fetchall()
        sp_reorder_rows = database.execute(
            connection, "SELECT shop_product_id, reorder_point, selling_price FROM shop_products"
        ).fetchall()
        rejected_rows = database.execute(
            connection,
            "SELECT donor_shop_id, buyer_shop_id, canonical_product_id "
            "FROM rejected_opportunities WHERE shop_id = ?",
            (shop_id,),
        ).fetchall()

    shops = {int(r["shop_id"]): dict(r) for r in shop_rows}
    if shop_id not in shops:
        return {
            "shop_id": shop_id,
            "profitable_opportunities": [],
            "rejected_or_unprofitable": [],
            "empty_reason": "Shop not found.",
        }
    me_demo = bool(shops[shop_id].get("is_synthetic")) or str(shops[shop_id].get("name") or "").startswith("[DEMO DATA]")
    expiry_by_sp = {int(r["shop_product_id"]): str(r["earliest_expiry"]) for r in lot_rows}
    reorder_by_sp = {int(r["shop_product_id"]): float(r["reorder_point"] or 0) for r in sp_reorder_rows}
    selling_by_sp = {int(r["shop_product_id"]): float(r["selling_price"] or 0) for r in sp_reorder_rows}
    user_rejected = {
        (int(r["donor_shop_id"]), int(r["buyer_shop_id"]), int(r["canonical_product_id"]))
        for r in rejected_rows
    }

    # Build donor & recipient pools by canonical_product_id using explicit Surplus & Shortage formulas
    by_canon: dict[int, list[dict]] = {}
    for row in recs:
        by_canon.setdefault(int(row["canonical_product_id"]), []).append(row)

    profitable = []
    rejected = []

    for cid, rows in by_canon.items():
        # Evaluate pairs involving shop_id (unless scope=='network')
        for donor in rows:
            d_shop = int(donor["shop_id"])
            donor_meta = shops.get(d_shop, {})
            d_demo = bool(donor_meta.get("is_synthetic")) or str(donor_meta.get("name") or "").startswith("[DEMO DATA]")
            if d_demo != me_demo:
                continue
            for buyer in rows:
                b_shop = int(buyer["shop_id"])
                buyer_meta = shops.get(b_shop, {})
                b_demo = bool(buyer_meta.get("is_synthetic")) or str(buyer_meta.get("name") or "").startswith("[DEMO DATA]")
                if b_demo != me_demo:
                    continue
                if d_shop == b_shop:
                    continue
                if scope != "network" and shop_id not in (d_shop, b_shop):
                    continue
                if (d_shop, b_shop, cid) in user_rejected:
                    continue

                # Both shops need coordinates for delivery & transport cost calculation
                if donor["latitude"] is None or donor["longitude"] is None or buyer["latitude"] is None or buyer["longitude"] is None:
                    continue

                try:
                    if normalize_unit(donor["unit"]) != normalize_unit(buyer["unit"]):
                        rejected.append({
                            "canonical_product_id": cid,
                            "product_name": buyer["product_name"],
                            "donor_shop_id": d_shop,
                            "donor_shop_name": shops[d_shop]["name"].replace("[DEMO DATA] ", ""),
                            "recipient_shop_id": b_shop,
                            "recipient_shop_name": shops[b_shop]["name"].replace("[DEMO DATA] ", ""),
                            "reasons": ["Incompatible product units across shops"],
                        })
                        continue
                except ValueError:
                    continue

                donor_avail = float(donor["available_stock"] or 0.0)
                donor_protected_min = float(reorder_by_sp.get(int(donor["shop_product_id"]), donor.get("safety_stock") or 0.0))
                donor_demand_buffer = max(float(donor["safety_stock"] or 0.0), float(donor["predicted_demand"] or 0.0) * 0.5)
                donor_surplus = max(0.0, donor_avail - donor_protected_min - donor_demand_buffer)
                if donor_surplus <= 0:
                    donor_surplus = float(donor.get("transferable_surplus") or 0.0)

                buyer_shortage = float(buyer["shortage"] or 0.0)
                if buyer_shortage <= 0:
                    continue

                if donor_surplus <= 0:
                    rejected.append({
                        "canonical_product_id": cid,
                        "product_name": buyer["product_name"],
                        "donor_shop_id": d_shop,
                        "donor_shop_name": shops[d_shop]["name"].replace("[DEMO DATA] ", ""),
                        "recipient_shop_id": b_shop,
                        "recipient_shop_name": shops[b_shop]["name"].replace("[DEMO DATA] ", ""),
                        "reasons": ["Donor stock is needed for its own safety stock and expected demand"],
                    })
                    continue

                qty_raw = min(donor_surplus, buyer_shortage)
                qty = float(floor(qty_raw)) if is_indivisible_unit(buyer["unit"]) else round(qty_raw, 2)
                if qty < 1.0:
                    continue

                dist_km = haversine_km(
                    SimpleNamespace(latitude=float(donor["latitude"]), longitude=float(donor["longitude"])),
                    SimpleNamespace(latitude=float(buyer["latitude"]), longitude=float(buyer["longitude"])),
                )
                if dist_km > max_radius_km:
                    rejected.append({
                        "canonical_product_id": cid,
                        "product_name": buyer["product_name"],
                        "donor_shop_id": d_shop,
                        "donor_shop_name": shops[d_shop]["name"].replace("[DEMO DATA] ", ""),
                        "recipient_shop_id": b_shop,
                        "recipient_shop_name": shops[b_shop]["name"].replace("[DEMO DATA] ", ""),
                        "distance_km": round(dist_km, 1),
                        "reasons": [f"Distance ({round(dist_km, 1)} km) exceeds feasible local delivery limit ({max_radius_km} km)"],
                    })
                    continue

                donor_cost_unit = float(donor["procurement_cost"] or 0.0)
                buyer_supplier_unit = float(buyer["procurement_cost"] or 0.0)
                buyer_sell_price = float(selling_by_sp.get(int(buyer["shop_product_id"]), 0.0))
                if donor_cost_unit <= 0 or buyer_supplier_unit <= 0:
                    rejected.append({
                        "canonical_product_id": cid,
                        "product_name": buyer["product_name"],
                        "unit": buyer["unit"],
                        "donor_shop_id": d_shop,
                        "donor_shop_name": shops[d_shop]["name"].replace("[DEMO DATA] ", ""),
                        "recipient_shop_id": b_shop,
                        "recipient_shop_name": shops[b_shop]["name"].replace("[DEMO DATA] ", ""),
                        "transfer_quantity": qty,
                        "distance_km": round(dist_km, 1),
                        "viability_status": "INSUFFICIENT_DATA",
                        "viability_label": "Insufficient Price or Cost Data",
                        "reasons": ["Supplier purchase price or donor procurement cost is missing for economic comparison"],
                    })
                    continue

                # Supplier independent cost: supplier price * qty + standard supplier delivery fee if smaller order
                supplier_delivery = 80.0 if qty < 25 else 0.0
                supplier_purchase_cost = buyer_supplier_unit * qty + supplier_delivery

                # Transfer pricing targets fair split between donor acquisition cost and buyer supplier alternative
                if donor_cost_unit < buyer_supplier_unit:
                    transfer_unit_price = round((donor_cost_unit + buyer_supplier_unit) / 2, 2)
                else:
                    transfer_unit_price = round(buyer_supplier_unit * 0.90, 2)

                proposed_transfer_val = transfer_unit_price * qty
                transport_cost = round(35.0 + dist_km * 12.0, 2)
                handling_cost = round(max(10.0, proposed_transfer_val * 0.01), 2)
                recipient_total_cost = proposed_transfer_val + transport_cost + handling_cost
                recipient_savings = supplier_purchase_cost - recipient_total_cost
                donor_acq_cost = donor_cost_unit * qty
                donor_gross_margin = proposed_transfer_val - donor_acq_cost
                network_benefit = supplier_purchase_cost - (donor_acq_cost + transport_cost + handling_cost)
                break_even_delivery = max(0.0, supplier_purchase_cost - proposed_transfer_val - handling_cost)
                avoided_lost_sales = max(0.0, buyer_sell_price - buyer_supplier_unit) * qty
                route_summary = (
                    f"{shops[d_shop]['name'].replace('[DEMO DATA] ', '')} -> "
                    f"{shops[b_shop]['name'].replace('[DEMO DATA] ', '')} ({round(dist_km, 1)} km)"
                )

                fail_reasons = []
                if recipient_savings <= 0:
                    fail_reasons.append(
                        f"Independent supplier purchase (₹{round(supplier_purchase_cost)}) is cheaper than transfer landed cost (₹{round(recipient_total_cost)})"
                    )
                if donor_gross_margin <= 0:
                    fail_reasons.append("Transfer price does not cover donor acquisition cost")
                if network_benefit <= 0 and "supplier" not in " ".join(fail_reasons).lower():
                    fail_reasons.append("Logistics and handling costs exceed supplier savings")

                exp_str = expiry_by_sp.get(int(donor["shop_product_id"]))
                days_to_expiry = (date.fromisoformat(exp_str) - today).days if exp_str else None
                expiry_bonus = 1 if (days_to_expiry is not None and days_to_expiry <= 14) else 0

                if fail_reasons:
                    rejected.append({
                        "canonical_product_id": cid,
                        "product_name": buyer["product_name"],
                        "unit": buyer["unit"],
                        "donor_shop_id": d_shop,
                        "donor_shop_name": shops[d_shop]["name"].replace("[DEMO DATA] ", ""),
                        "recipient_shop_id": b_shop,
                        "recipient_shop_name": shops[b_shop]["name"].replace("[DEMO DATA] ", ""),
                        "transfer_quantity": qty,
                        "distance_km": round(dist_km, 1),
                        "supplier_purchase_cost_paise": paise(supplier_purchase_cost),
                        "proposed_transfer_value_paise": paise(proposed_transfer_val),
                        "delivery_cost_paise": paise(transport_cost),
                        "handling_cost_paise": paise(handling_cost),
                        "recipient_total_cost_paise": paise(recipient_total_cost),
                        "recipient_savings_paise": paise(recipient_savings),
                        "break_even_delivery_paise": paise(break_even_delivery),
                        "net_benefit_paise": paise(network_benefit),
                        "viability_status": "NOT_ECONOMICALLY_VIABLE",
                        "viability_label": "Not Economically Viable",
                        "reasons": fail_reasons,
                    })
                    continue

                urgency = buyer_shortage / max(1.0, float(buyer["predicted_demand"] or 1.0))
                profitable.append({
                    "canonical_product_id": cid,
                    "product_name": buyer["product_name"],
                    "unit": buyer["unit"],
                    "donor_shop_id": d_shop,
                    "donor_shop_name": shops[d_shop]["name"].replace("[DEMO DATA] ", ""),
                    "recipient_shop_id": b_shop,
                    "recipient_shop_name": shops[b_shop]["name"].replace("[DEMO DATA] ", ""),
                    "role": "recipient" if b_shop == shop_id else ("donor" if d_shop == shop_id else "network"),
                    "transfer_quantity": qty,
                    "donor_available_stock": round(donor_avail, 1),
                    "distance_km": round(dist_km, 1),
                    "proposed_unit_price": transfer_unit_price,
                    "supplier_purchase_cost_paise": paise(supplier_purchase_cost),
                    "proposed_transfer_value_paise": paise(proposed_transfer_val),
                    "delivery_cost_paise": paise(transport_cost),
                    "handling_cost_paise": paise(handling_cost),
                    "recipient_total_cost_paise": paise(recipient_total_cost),
                    "recipient_savings_paise": paise(recipient_savings),
                    "donor_gross_margin_paise": paise(donor_gross_margin),
                    "network_benefit_paise": paise(network_benefit),
                    "expected_avoided_lost_sales_paise": paise(avoided_lost_sales),
                    "break_even_delivery_paise": paise(break_even_delivery),
                    "recommended_route_summary": route_summary,
                    "viability_status": "PROFITABLE_TRANSFER",
                    "viability_label": "Profitable Transfer",
                    "urgency_score": round(urgency, 2),
                    "days_to_expiry": days_to_expiry,
                    "feasible": True,
                    "_rank": (
                        paise(network_benefit),
                        round(urgency, 2),
                        donor_avail,
                        -dist_km,
                        expiry_bonus,
                    ),
                })

    profitable.sort(key=lambda item: item["_rank"], reverse=True)
    for item in profitable:
        item.pop("_rank", None)

    return {
        "shop_id": shop_id,
        "profitable_opportunities": profitable,
        "rejected_or_unprofitable": rejected[:25],
        "empty_reason": (
            None
            if profitable
            else "No economically beneficial stock transfers were identified using the current prices and delivery costs."
        ),
    }


def reject_kirana_opportunity(
    database: Database,
    shop_id: int,
    *,
    donor_shop_id: int,
    buyer_shop_id: int,
    canonical_product_id: int,
    reason: str | None = None,
) -> dict:
    with database.transaction() as connection:
        database.execute(
            connection,
            "INSERT INTO rejected_opportunities "
            "(shop_id, donor_shop_id, buyer_shop_id, canonical_product_id, reason) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (shop_id, donor_shop_id, buyer_shop_id, canonical_product_id) "
            "DO UPDATE SET reason = excluded.reason",
            (shop_id, donor_shop_id, buyer_shop_id, canonical_product_id, reason or "Rejected by shopkeeper"),
        )
    return {"rejected": True}

"""Deterministic, connected end-to-end demo dataset and scenario initializer."""

from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import json
import random

import pandas as pd

from stockmesh.api.execution_schemas import (
    ApprovalRequest,
    DeliveryRequest,
    LineRequest,
    ProposalRequest,
    ResolutionRequest,
    ReturnRequest,
    SettlementRequest,
    TokenRequest,
)
from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.forecasting.data import load_training_data
from stockmesh.forecasting.evaluation import train_and_evaluate
from stockmesh.forecasting.forecast import forecast_demand
from stockmesh.forecasting.persistence import load_available_models
from stockmesh.preprocessing.product_standardization import normalize_product_name
from stockmesh.services.analysis import MODEL_DIRECTORY, analyze_network_inventory, refresh_alerts
from stockmesh.services.execution import execute, expire_transactions
from stockmesh.services.execution_handover import issue_token
from stockmesh.services.execution_plan import create_proposal
from stockmesh.services.execution_store import ADMIN
from stockmesh.services.execution_views import transaction_view
from stockmesh.services.replay_clock import ReplayClock, replay_clock


IST = timezone(timedelta(hours=5, minutes=30))

DEMO_SHOPS = [
    (1, "[DEMO DATA] Pune Shivajinagar Mart", "Pune", 18.5308, 73.8475, "large"),
    (2, "[DEMO DATA] Mumbai Dadar Provisions", "Mumbai", 19.0178, 72.8478, "large"),
    (3, "[DEMO DATA] Nashik College Rd Store", "Nashik", 20.0059, 73.7604, "medium"),
    (4, "[DEMO DATA] Pune Kothrud Grocers", "Pune", 18.5074, 73.8077, "medium"),
    (5, "[DEMO DATA] Thane Naupada Bazaar", "Thane", 19.1943, 72.9718, "medium"),
    (6, "[DEMO DATA] Mumbai Bandra Express", "Mumbai", 19.0596, 72.8295, "small"),
    (7, "[DEMO DATA] Nagpur Dharampeth Market", "Nagpur", 21.1404, 79.0604, "medium"),
    (8, "[DEMO DATA] Kolhapur Rajarampuri Mart", "Kolhapur", 16.6956, 74.2432, "small"),
    (9, "[DEMO DATA] Aurangabad Cidco Store", "Aurangabad", 19.8726, 75.3578, "medium"),
    (10, "[DEMO DATA] Solapur Station Grocers", "Solapur", 17.6599, 75.9064, "small"),
    (11, "[DEMO DATA] Pune Deccan Donor Hub", "Pune", 18.5196, 73.8414, "large"),
    (12, "[DEMO DATA] Pune Swargate Corner Mart", "Pune", 18.5018, 73.8636, "medium"),
]

# 20 canonical products across 6 categories
DEMO_PRODUCTS = [
    (1001, "Amul Taaza Milk 500 ml", "Amul", "Taaza", "0.5", "l", "dairy", "pack", "pack", 25.0, 29.0, 1, True),
    (1002, "Aashirvaad Atta 5 kg", "Aashirvaad", "Whole Wheat", "5", "kg", "staples", "pack", "pack", 215.0, 255.0, 2, False),
    (1003, "Parle-G Gold Biscuits 100 g", "Parle", "Gold", "0.1", "kg", "snacks", "pack", "pack", 8.0, 10.0, 1, False),
    (1004, "Fortune Sunlite Oil 1 L", "Fortune", "Sunlite", "1", "l", "oil", "bottle", "bottle", 128.0, 152.0, 2, False),
    (1005, "Mother Dairy Curd 400 g", "Mother Dairy", "Classic", "0.4", "kg", "dairy", "pack", "pack", 30.0, 36.0, 1, True),
    (1006, "Tata Salt 1 kg", "Tata", "Iodized", "1", "kg", "staples", "pack", "pack", 21.0, 26.0, 2, False),
    (1007, "Tata Tea Gold 250 g", "Tata", "Gold", "0.25", "kg", "beverages", "pack", "pack", 118.0, 145.0, 2, False),
    (1008, "Amul Paneer Fresh 200 g", "Amul", "Fresh", "0.2", "kg", "dairy", "pack", "pack", 76.0, 92.0, 1, True),
    (1009, "Britannia Brown Bread 400 g", "Britannia", "Whole Wheat", "0.4", "kg", "dairy", "pack", "pack", 38.0, 48.0, 1, True),
    (1010, "India Gate Basmati Rice 1 kg", "India Gate", "Classic", "1", "kg", "staples", "pack", "pack", 92.0, 114.0, 2, False),
    (1011, "Toor Dal Premium 1 kg", "Sampann", "Unpolished", "1", "kg", "staples", "pack", "pack", 136.0, 162.0, 2, False),
    (1012, "Haldiram Aloo Bhujia 200 g", "Haldiram", "Classic", "0.2", "kg", "snacks", "pack", "pack", 42.0, 52.0, 1, False),
    (1013, "Lays Classic Salted 50 g", "Lays", "Classic", "0.05", "kg", "snacks", "pack", "pack", 16.0, 20.0, 1, False),
    (1014, "Tropicana Orange Juice 1 L", "Tropicana", "100% Orange", "1", "l", "beverages", "bottle", "bottle", 96.0, 120.0, 2, True),
    (1015, "Nescafe Classic Jar 50 g", "Nescafe", "Classic", "0.05", "kg", "beverages", "bottle", "bottle", 142.0, 175.0, 3, False),
    (1016, "Saffola Gold Oil 1 L", "Saffola", "Gold", "1", "l", "oil", "bottle", "bottle", 156.0, 188.0, 2, False),
    (1017, "Dhara Mustard Oil 1 L", "Dhara", "Kachi Ghani", "1", "l", "oil", "bottle", "bottle", 138.0, 166.0, 2, False),
    (1018, "Dove Cream Beauty Bar 100 g", "Dove", "Original", "0.1", "kg", "personal_care", "pack", "pack", 46.0, 58.0, 2, False),
    (1019, "Colgate Strong Teeth 200 g", "Colgate", "Strong Teeth", "0.2", "kg", "personal_care", "pack", "pack", 88.0, 110.0, 2, False),
    (1020, "Dettol Antiseptic Liquid 250 ml", "Dettol", "Original", "0.25", "l", "personal_care", "bottle", "bottle", 104.0, 130.0, 3, False),
]

SIZE_SCALE = {"small": 0.75, "medium": 1.0, "large": 1.35}
SHOP_ARCHETYPES = {
    1: "donor_pune",
    2: "donor_mumbai",
    4: "shortage_pune",
    5: "shortage_mumbai",
    6: "shortage_mumbai",
    11: "donor_pune",
    12: "shortage_pune",
}


@contextmanager
def _clock_at(dt: datetime):
    token = replay_clock.set(ReplayClock(now=lambda: dt))
    try:
        yield
    finally:
        replay_clock.reset(token)


def _clear_synthetic_demo_tables(database: Database) -> dict[int, list[tuple]]:
    """Reset the local demo database when no non-synthetic merchant records exist."""
    with database.connection() as connection:
        real_sales = database.execute(
            connection, "SELECT COUNT(*) AS c FROM historical_sales WHERE NOT is_synthetic"
        ).fetchone()["c"]
        real_unmet = database.execute(
            connection, "SELECT COUNT(*) AS c FROM unmet_demand WHERE NOT is_synthetic"
        ).fetchone()["c"]
        if real_sales or real_unmet:
            raise RuntimeError(
                "Refusing to reset database because non-synthetic merchant records exist"
            )
        preserved_keys = [
            (row["shop_id"], row["key_hash"], row["key_name"], row["created_at"], row["revoked_at"])
            for row in database.execute(
                connection,
                "SELECT shop_id, key_hash, key_name, created_at, revoked_at "
                "FROM shop_api_keys WHERE revoked_at IS NULL",
            ).fetchall()
        ]

    tables_in_delete_order = (
        "execution_dispatch_grants",
        "execution_finance",
        "execution_disputes",
        "execution_tokens",
        "execution_events",
        "execution_commands",
        "execution_claims",
        "execution_lines",
        "execution_approvals",
        "execution_participants",
        "execution_versions",
        "execution_transactions",
        "geo_analytics",
        "inventory_alerts",
        "forecasts",
        "inventory_lots",
        "inventory_idempotency",
        "inventory_movements",
        "incoming_purchases",
        "unmet_demand",
        "historical_sales",
        "event_calendar",
        "csv_imports",
        "invoice_imports",
        "inventory",
        "product_aliases",
        "shop_products",
        "canonical_products",
        "rejected_opportunities",
        "shop_route_plans",
        "shop_vehicles",
        "shop_suppliers",
        "shop_sessions",
        "shop_api_keys",
        "shops",
        "job_leases",
    )
    with database.transaction() as connection:
        for table in tables_in_delete_order:
            database.execute(connection, f"DELETE FROM {table}")
    return preserved_keys


def _shop_product_id(shop_id: int, canonical_id: int) -> int:
    return shop_id * 100 + (canonical_id - 1000)


def _scenario_payload(
    network,
    *,
    donor_shop_id: int,
    buyer_shop_id: int,
    canonical_id: int,
    start_dt: datetime,
    transfer_price_inr: str | None = None,
    supplier_qty: int = 8,
    include_procurement: bool = True,
    extra_buyers: list[tuple[int, int]] | None = None,
) -> dict:
    rows = [row for row in network["recommendations"] if row["canonical_product_id"] == canonical_id]
    donor = next((r for r in rows if r["shop_id"] == donor_shop_id), None)
    buyer = next((r for r in rows if r["shop_id"] == buyer_shop_id), None)
    assert buyer is not None, f"Missing buyer {buyer_shop_id} for product {canonical_id}"
    start_date = start_dt.date()
    window = {"start_seconds": 0, "end_seconds": 14400}
    stop = {"window": window, "service_seconds": 120, "handling_paise": 15}
    unit = buyer["unit"]
    price_inr = transfer_price_inr or str(round((buyer["procurement_cost"] + buyer["selling_price"]) / 2, 2))
    ref_lat = donor["latitude"] if donor else buyer["latitude"]
    ref_lon = donor["longitude"] if donor else buyer["longitude"]

    covered = [buyer_shop_id]
    budgets = [{"shop_id": buyer_shop_id, "budget_paise": 2500000}]
    requirements = [{
        "shop_product_id": buyer["shop_product_id"],
        "deadline": (start_date + timedelta(days=2)).isoformat(),
        "expected_sell_through": "0.99",
    }]
    stop_terms = {
        f"shop:{buyer_shop_id}": {"delivery": stop},
        "supplier:demo-wholesaler": {"pickup": stop},
    }
    if donor is not None:
        stop_terms[f"shop:{donor_shop_id}"] = {"pickup": stop}

    for extra_shop_id, extra_sp_id in (extra_buyers or []):
        covered.append(extra_shop_id)
        budgets.append({"shop_id": extra_shop_id, "budget_paise": 2500000})
        requirements.append({
            "shop_product_id": extra_sp_id,
            "deadline": (start_date + timedelta(days=2)).isoformat(),
            "expected_sell_through": "0.99",
        })
        stop_terms[f"shop:{extra_shop_id}"] = {"delivery": stop}

    suppliers = []
    if include_procurement:
        suppliers.append({
            "supplier_id": "demo-wholesaler",
            "provenance": "synthetic",
            "covered_shop_ids": covered,
            "fixed_delivery_paise": 1200,
            "platform_fee_paise": 15,
            "catalogue": [{
                "quote_id": f"demo-quote-{canonical_id}",
                "canonical_product_id": canonical_id,
                "unit": unit,
                "valid_from": start_date.isoformat(),
                "valid_until": (start_date + timedelta(days=3)).isoformat(),
                "unit_price_paise": int(round(buyer["procurement_cost"] * 100)),
                "available_quantity": supplier_qty,
                "pack_size": 1,
                "variable_delivery_paise_per_unit": 0,
                "lead_days": 0,
            }],
        })

    return {
        "procurement": {
            "allocation": {
                "policy": {
                    "horizon_days": 7,
                    "sourcing_radius_km": 30,
                    "transfer_quotes": {str(canonical_id): {"unit": unit, "price_per_unit_inr": price_inr}},
                    "transport_base_inr": 0,
                    "transport_per_km_inr": 0,
                    "platform_fee_rate": "0.01",
                    "minimum_supplier_margin": "0.01",
                    "minimum_receiver_margin": "0.01",
                    "include_demo_data": True,
                },
                "expected_sell_through": {str(canonical_id): "0.99"},
                "transport_per_unit_km_inr": "0.25",
            },
            "suppliers": suppliers,
            "budgets": budgets,
            "requirements": requirements,
            "allow_synthetic_suppliers": True,
        },
        "planning_start": (start_dt + timedelta(minutes=5)).isoformat(),
        "locations": {
            "demo-depot": {"latitude": ref_lat - 0.002, "longitude": ref_lon},
            "supplier:demo-wholesaler": {"latitude": ref_lat, "longitude": ref_lon - 0.003},
        },
        "stop_terms": stop_terms,
        "cargo": {
            str(canonical_id): {
                "unit": unit, "weight_grams_per_unit": 500, "volume_ml_per_unit": 600, "storage": "chilled",
            }
        },
        "fleet": [{
            "vehicle_id": "demo-van-1",
            "start_location_id": "demo-depot",
            "end_location_id": "demo-depot",
            "capacity_grams": 80000,
            "capacity_ml": 80000,
            "storage": "chilled",
            "availability": window,
            "max_distance_m": 120000,
            "max_duration_seconds": 14400,
            "activation_paise": 400,
            "distance_paise_per_km": 20,
            "time_paise_per_minute": 2,
        }],
        "matrix": {"provider": "haversine", "approximate_speed_kmph": 25},
        "search_seconds": 0.5,
        "max_reoptimization_rounds": 2,
    }


def _run_completed_scenario(
    database: Database,
    *,
    tag: str,
    dt: datetime,
    shop_scope: frozenset[int],
    payload: dict,
    partial_with_dispute: bool = False,
    leave_outstanding: bool = False,
) -> str:
    now = int(dt.timestamp())
    with _clock_at(dt):
        req = ProposalRequest.model_validate({
            "planning": payload,
            "approval_deadline": datetime.fromtimestamp(now + 1800, timezone.utc),
            "payment_terms": f"[DEMO DATA] Synthetic {tag} transaction",
        })
        created = create_proposal(database, req, f"{tag}-propose", now, shop_scope=shop_scope)
        tx_id = created["transaction_id"]
        with database.connection() as connection:
            view = transaction_view(database, connection, tx_id, ADMIN)
        shops = sorted({s for line in view.lines for s in (line.source_shop_id, line.destination_shop_id) if s})
        for shop_id in shops:
            execute(database, tx_id, f"shop:{shop_id}", "approve",
                    ApprovalRequest(version=1, decision="approved"), f"{tag}-app-{shop_id}", now=now + 120)
        execute(database, tx_id, ADMIN, "reserve", None, f"{tag}-reserve", now=now + 180)
        if any(line.source_kind == "procurement" for line in view.lines):
            execute(database, tx_id, ADMIN, "confirm-suppliers", None, f"{tag}-confirm", now=now + 240)
        execute(database, tx_id, ADMIN, "schedule", None, f"{tag}-schedule", now=now + 270)
        with database.connection() as connection:
            lines = sorted(transaction_view(database, connection, tx_id, ADMIN).lines,
                           key=lambda item: (item.pickup_epoch, item.line_id))
        for line in lines:
            execute(database, tx_id, ADMIN, "dispatch", LineRequest(line_id=line.line_id),
                    f"{tag}-disp-{line.line_id}", now=line.pickup_epoch)

        for idx, line in enumerate(lines):
            tok = issue_token(database, tx_id, TokenRequest(line_id=line.line_id, purpose="delivery"),
                              now=line.delivery_epoch)
            if partial_with_dispute and idx == 0 and line.quantity >= 3:
                accepted = line.quantity - Decimal("2")
                execute(
                    database, tx_id, f"shop:{line.destination_shop_id}", "deliver",
                    DeliveryRequest(
                        line_id=line.line_id,
                        token=tok["verification_token"],
                        canonical_product_id=line.canonical_product_id,
                        received=accepted + 1,
                        accepted=accepted,
                        damaged=1,
                        missing=1,
                        batch_reference=f"demo-{tag}",
                    ),
                    f"{tag}-deliv-{line.line_id}",
                    now=line.delivery_epoch,
                )
                if line.source_kind == "transfer":
                    ret_tok = issue_token(database, tx_id, TokenRequest(line_id=line.line_id, purpose="return"),
                                          now=line.delivery_epoch + 10)
                    execute(
                        database, tx_id, f"shop:{line.source_shop_id}", "return",
                        ReturnRequest(
                            line_id=line.line_id,
                            token=ret_tok["verification_token"],
                            canonical_product_id=line.canonical_product_id,
                            quantity=1,
                            resalable=True,
                        ),
                        f"{tag}-ret-{line.line_id}",
                        now=line.delivery_epoch + 20,
                    )
                with database.connection() as connection:
                    disputes = database.execute(
                        connection,
                        "SELECT dispute_id FROM execution_disputes WHERE transaction_id = ? AND line_id = ? AND resolved_epoch IS NULL",
                        (tx_id, line.line_id),
                    ).fetchall()
                for d_row in disputes:
                    execute(
                        database, tx_id, ADMIN, "resolve",
                        ResolutionRequest(
                            dispute_id=d_row["dispute_id"],
                            lost_quantity=1,
                            resolution="Synthetic missing unit written off and credit issued",
                        ),
                        f"{tag}-resolve-{d_row['dispute_id']}",
                        now=line.delivery_epoch + 40,
                    )
            else:
                execute(
                    database, tx_id, f"shop:{line.destination_shop_id}", "deliver",
                    DeliveryRequest(
                        line_id=line.line_id,
                        token=tok["verification_token"],
                        canonical_product_id=line.canonical_product_id,
                        received=line.quantity,
                        accepted=line.quantity,
                        batch_reference=f"demo-{tag}",
                    ),
                    f"{tag}-deliv-{line.line_id}",
                    now=line.delivery_epoch,
                )

        last_epoch = max(line.delivery_epoch for line in lines) + 60
        with database.connection() as connection:
            updated_lines = transaction_view(database, connection, tx_id, ADMIN).lines
        for idx, line in enumerate(updated_lines):
            if line.outstanding_paise <= 0:
                continue
            if leave_outstanding and idx == 0 and line.outstanding_paise > 1000:
                pay_amount = line.outstanding_paise // 2
            else:
                pay_amount = line.outstanding_paise
            execute(
                database, tx_id, ADMIN, "settle",
                SettlementRequest(
                    line_id=line.line_id,
                    operation="payment",
                    amount_paise=pay_amount,
                    reference=f"sim-pay:{tag}:{line.line_id}",
                ),
                f"{tag}-pay-{line.line_id}",
                now=last_epoch,
            )
            if partial_with_dispute and idx == 0:
                execute(
                    database, tx_id, ADMIN, "settle",
                    SettlementRequest(
                        line_id=line.line_id,
                        operation="credit",
                        amount_paise=500,
                        reference=f"sim-credit:{tag}:{line.line_id}",
                    ),
                    f"{tag}-credit-{line.line_id}",
                    now=last_epoch + 3,
                )
                execute(
                    database, tx_id, ADMIN, "settle",
                    SettlementRequest(
                        line_id=line.line_id,
                        operation="refund",
                        amount_paise=500,
                        reference=f"sim-refund:{tag}:{line.line_id}",
                    ),
                    f"{tag}-refund-{line.line_id}",
                    now=last_epoch + 5,
                )
        if not leave_outstanding:
            execute(database, tx_id, ADMIN, "complete", None, f"{tag}-complete", now=last_epoch + 10)
    return tx_id


def _backfill_leakage_free_forecasts(database: Database, origins: list[date]) -> int:
    """Persist historical pre-outcome forecasts so Demand accuracy metrics are real and leakage-free."""
    models, metadata = load_available_models(MODEL_DIRECTORY)
    default_method = metadata.get("selected_method", "moving_average")
    model_version = metadata.get("model_version", "baseline-v1")
    per_product = metadata.get("per_product_selected_method", {})
    per_shop = metadata.get("per_shop_selected_method", {})

    with database.connection() as connection:
        shop_rows = {
            r["shop_id"]: r["size_tier"]
            for r in database.execute(connection, "SELECT shop_id, size_tier FROM shops").fetchall()
        }
        cat_rows = database.execute(
            connection, "SELECT DISTINCT category FROM canonical_products ORDER BY category"
        ).fetchall()
        cat_codes = {r["category"]: i + 1 for i, r in enumerate(cat_rows)}
        sp_rows = database.execute(
            connection,
            "SELECT sp.shop_product_id, sp.shop_id, sp.canonical_product_id, cp.category "
            "FROM shop_products sp JOIN canonical_products cp USING (canonical_product_id) "
            "ORDER BY sp.shop_product_id",
        ).fetchall()
        sales_all = database.execute(
            connection,
            "SELECT shop_product_id, sale_date, quantity_sold FROM historical_sales ORDER BY sale_date",
        ).fetchall()
        unmet_all = database.execute(
            connection,
            "SELECT shop_product_id, occurred_at, unmet_quantity FROM unmet_demand WHERE shop_product_id IS NOT NULL",
        ).fetchall()

    sales_by_sp: dict[int, list[tuple[date, float]]] = {}
    for row in sales_all:
        sales_by_sp.setdefault(int(row["shop_product_id"]), []).append(
            (date.fromisoformat(str(row["sale_date"])[:10]), float(row["quantity_sold"]))
        )
    unmet_by_sp: dict[int, dict[date, float]] = {}
    for row in unmet_all:
        d = date.fromisoformat(str(row["occurred_at"])[:10])
        sp_map = unmet_by_sp.setdefault(int(row["shop_product_id"]), {})
        sp_map[d] = sp_map.get(d, 0.0) + float(row["unmet_quantity"])

    inserted = 0
    rows_to_insert = []
    for sp in sp_rows:
        sp_id = int(sp["shop_product_id"])
        shop_id = int(sp["shop_id"])
        cid = int(sp["canonical_product_id"])
        chosen_method = per_product.get(str(cid)) or per_shop.get(str(shop_id)) or default_method
        if chosen_method not in models and chosen_method != "moving_average":
            chosen_method = default_method
        chosen_model = None if chosen_method == "moving_average" else models.get(chosen_method)
        chosen_version = "baseline-v1" if chosen_method == "moving_average" else model_version
        sp_sales = sales_by_sp.get(sp_id, [])
        sp_unmet = unmet_by_sp.get(sp_id, {})

        for origin in origins:
            hist_rows = []
            for s_day, qty in sp_sales:
                if s_day <= origin:
                    u_qty = sp_unmet.get(s_day, 0.0)
                    hist_rows.append({
                        "sale_date": s_day.isoformat(),
                        "demand_target": qty + u_qty,
                        "recorded_unmet": u_qty,
                    })
            if not hist_rows:
                continue
            history_df = pd.DataFrame(hist_rows)
            generated_at = f"{origin.isoformat()}T22:00:00+00:00"
            for horizon in (7, 14):
                fc = forecast_demand(
                    history_df,
                    horizon,
                    model=chosen_model,
                    model_name=chosen_method,
                    model_version=chosen_version,
                    shop_id=shop_id,
                    canonical_product_id=cid,
                    shop_size_factor=SIZE_SCALE.get(shop_rows.get(shop_id, "medium"), 1.0),
                    category_code=cat_codes.get(sp["category"], 0),
                )
                rows_to_insert.append((
                    sp_id,
                    origin.isoformat(),
                    generated_at,
                    horizon,
                    fc["predicted_demand"],
                    fc["confidence"],
                    fc["method"],
                    "fresh",
                    True,
                    fc["forecast_status"],
                    fc["model_version"],
                ))

    with database.transaction() as connection:
        database.executemany(
            connection,
            "INSERT INTO forecasts "
            "(shop_product_id, as_of_date, generated_at, horizon_days, predicted_demand, "
            "confidence, forecast_method, data_freshness, contains_synthetic_data, "
            "forecast_status, model_version) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (shop_product_id, as_of_date, horizon_days, forecast_method) "
            "DO UPDATE SET generated_at = excluded.generated_at, "
            "predicted_demand = excluded.predicted_demand, "
            "forecast_status = excluded.forecast_status, "
            "model_version = excluded.model_version",
            rows_to_insert,
        )
        inserted = len(rows_to_insert)
    return inserted


def setup_complete_demo(
    database: Database | None = None,
    *,
    as_of_date: date | None = None,
    seed: int = 20261211,
    reset: bool = False,
    output_dir: str = str(MODEL_DIRECTORY),
) -> dict:
    """Initialize a complete, connected, deterministic StockMesh demo database."""
    database = database or Database()
    migrate(database)
    today = as_of_date or datetime.now(timezone.utc).date()
    rng = random.Random(seed)

    with database.connection() as connection:
        existing_shops = database.execute(
            connection, "SELECT COUNT(*) AS count FROM shops"
        ).fetchone()["count"]
    preserved_keys = []
    if existing_shops and not reset:
        return {"initialized": False, "reason": "Database already contains shops; pass --reset to rebuild demo data"}
    if existing_shops and reset:
        preserved_keys = _clear_synthetic_demo_tables(database)

    start_date = today - timedelta(days=179)
    days = [start_date + timedelta(days=offset) for offset in range(180)]

    # Build catalog, shops, and initial inventory
    with database.transaction() as connection:
        database.executemany(
            connection,
            "INSERT INTO shops (shop_id, name, city, timezone, latitude, longitude, size_tier, is_synthetic) "
            "VALUES (?, ?, ?, 'Asia/Kolkata', ?, ?, ?, TRUE)",
            DEMO_SHOPS,
        )
        database.executemany(
            connection,
            "INSERT INTO canonical_products "
            "(canonical_product_id, standard_name, brand, variant, package_size, package_unit, category, base_unit) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (cid, name, brand, variant, psize, punit, cat, bunit)
                for cid, name, brand, variant, psize, punit, cat, bunit, *_ in DEMO_PRODUCTS
            ],
        )

        sp_rows = []
        alias_rows = []
        event_rows = []
        for shop_id, _sname, _city, _lat, _lon, tier in DEMO_SHOPS:
            for offset_days in (18, 42, 75, 108, 142, 168):
                ev_day = start_date + timedelta(days=offset_days)
                event_rows.append((shop_id, ev_day.isoformat(), "Local Market Festival", True))
            for cid, name, brand, _variant, _psize, _punit, _cat, _bunit, unit, cost, price, lead_days, _perish in DEMO_PRODUCTS:
                sp_id = _shop_product_id(shop_id, cid)
                sku = f"SM-{shop_id:02d}-{cid}"
                sp_rows.append((
                    sp_id, shop_id, cid, sku, name, unit, f"890{shop_id:02d}{cid:05d}",
                    lead_days, round(4 * SIZE_SCALE[tier], 2), price, cost,
                ))
                alias_rows.append((shop_id, cid, f"{brand} {cid}", normalize_product_name(f"{brand} {cid}"), 1))
        database.executemany(
            connection,
            "INSERT INTO shop_products "
            "(shop_product_id, shop_id, canonical_product_id, source_sku, raw_name, unit, barcode, "
            "lead_time_days, reorder_point, selling_price, procurement_cost) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            sp_rows,
        )
        database.executemany(
            connection,
            "INSERT INTO product_aliases (shop_id, canonical_product_id, alias_text, normalized_alias, is_confirmed) "
            "VALUES (?, ?, ?, ?, ?)",
            alias_rows,
        )
        database.executemany(
            connection,
            "INSERT INTO event_calendar (shop_id, event_date, event_name, is_synthetic) VALUES (?, ?, ?, ?)",
            event_rows,
        )
        valid_shop_ids = {row[0] for row in DEMO_SHOPS}
        keys_to_restore = [row for row in preserved_keys if row[0] in valid_shop_ids]
        if keys_to_restore:
            database.executemany(
                connection,
                "INSERT INTO shop_api_keys (shop_id, key_hash, key_name, created_at, revoked_at) VALUES (?, ?, ?, ?, ?)",
                keys_to_restore,
            )

    event_lookup = {(row[0], row[1]) for row in event_rows}
    # Deterministic SKU classification for slow-moving (cid=1018 in shops 1..6) and dead stock (cid=1020 in shops 7..10)
    # and deliberate surplus/shortage engineering for Scenarios A & C
    stock_state: dict[int, float] = {}
    reserved_state: dict[int, float] = {}
    sales_by_day: dict[date, list[tuple]] = {d: [] for d in days}
    movements_by_day: dict[date, list[tuple]] = {d: [] for d in days}
    unmet_by_day: dict[date, list[tuple]] = {d: [] for d in days}
    lot_rows: list[tuple] = []
    purchase_rows: list[tuple] = []

    for shop_id, _sname, _city, _lat, _lon, tier in DEMO_SHOPS:
        scale = SIZE_SCALE[tier]
        arch = SHOP_ARCHETYPES.get(shop_id, "balanced")
        for cid, _name, _b, _v, _ps, _pu, cat, _bu, _u, cost, price, lead_days, perishable in DEMO_PRODUCTS:
            sp_id = _shop_product_id(shop_id, cid)
            is_slow = cid == 1018 and shop_id <= 6
            is_dead = cid == 1020 and shop_id >= 7
            base_rate = {
                "dairy": 4.8, "staples": 2.6, "snacks": 3.4, "oil": 1.8, "beverages": 2.4, "personal_care": 1.4,
            }[cat] * scale

            initial_qty = float(round(base_rate * 28 + 30))
            if is_slow or is_dead:
                initial_qty += 90.0
            if arch.startswith("donor") and cid in (1001, 1002, 1004, 1005, 1008):
                initial_qty += 80.0
            elif arch.startswith("shortage") and cid in (1001, 1002, 1004, 1005, 1008):
                initial_qty = max(12.0, round(base_rate * 4))
            stock_state[sp_id] = initial_qty
            reserved_state[sp_id] = 2.0 if (cid in (1002, 1004) and shop_id in (1, 2, 11)) else 0.0

            movements_by_day[start_date].append((
                sp_id, "initial_stock", initial_qty, 0.0, f"init-{sp_id}", "Initial opening demo stock",
                f"{(start_date - timedelta(days=1)).isoformat()} 06:00:00",
            ))

            for day_idx, d in enumerate(days):
                days_from_end = (today - d).days
                is_event = (shop_id, d.isoformat()) in event_lookup
                if is_dead and days_from_end <= 98:
                    qty = 0
                elif is_slow and days_from_end <= 40:
                    qty = 0
                else:
                    weekend_boost = 1.25 if d.weekday() >= 5 else 1.0
                    event_boost = 1.65 if is_event else 1.0
                    noise = rng.uniform(0.65, 1.35)
                    qty = max(0, int(round(base_rate * weekend_boost * event_boost * noise)))

                # Periodic replenishment receipts before current window & mid-window
                if not is_slow and not is_dead and day_idx in (25, 55, 85, 115, 145, 166):
                    replenish = float(round(base_rate * 26))
                    if arch.startswith("donor") and cid in (1001, 1002, 1004, 1005, 1008):
                        replenish += 40.0
                    elif arch.startswith("shortage") and cid in (1001, 1002, 1004, 1005, 1008) and day_idx >= 155:
                        replenish = 0.0
                    if replenish > 0:
                        stock_state[sp_id] += replenish
                        movements_by_day[d].append((
                            sp_id, "purchase_received", replenish, 0.0,
                            f"po-recv-{sp_id}-{day_idx}", "Scheduled demo replenishment receipt",
                            f"{d.isoformat()} 07:00:00",
                        ))
                        if day_idx in (115, 145):
                            purchase_rows.append((
                                shop_id, sp_id, f"PO-HIST-{sp_id}-{day_idx}", replenish, replenish,
                                (d - timedelta(days=lead_days)).isoformat() + "T09:00:00+00:00",
                                d.isoformat() + "T09:00:00+00:00",
                                "received", f"INV-{sp_id}-{day_idx}", cost,
                            ))

                # Keep enough stock for sales unless shortage scenario in final days
                actual_sold = min(qty, int(max(0.0, stock_state[sp_id] - reserved_state[sp_id])))
                if qty > actual_sold and days_from_end <= 28:
                    unmet_qty = qty - actual_sold
                    unmet_by_day[d].append((
                        shop_id, sp_id, float(qty), float(actual_sold), float(unmet_qty),
                        f"{d.isoformat()}T18:30:00+05:30", "out_of_stock", True,
                    ))
                stock_state[sp_id] -= actual_sold
                if actual_sold > 0:
                    movements_by_day[d].append((
                        sp_id, "sale", -float(actual_sold), 0.0,
                        f"sale-{sp_id}-{d.isoformat()}", "Daily synthetic retail sales",
                        f"{d.isoformat()} 20:00:00",
                    ))
                sales_by_day[d].append((
                    sp_id, d.isoformat(), float(actual_sold), round(actual_sold * price, 2),
                    is_event, True,
                ))

                # Realistic perishable waste inside last 25 days
                if perishable and days_from_end in (6, 16) and stock_state[sp_id] - reserved_state[sp_id] >= 3:
                    waste_qty = 1.0 if days_from_end == 16 else 2.0
                    stock_state[sp_id] -= waste_qty
                    movements_by_day[d].append((
                        sp_id, "waste", -waste_qty, 0.0,
                        f"waste-{sp_id}-{d.isoformat()}", "Recorded perishable spoilage",
                        f"{d.isoformat()} 21:00:00",
                    ))

            # Ensure deliberate crisp donor/shortage positions by wave endpoints
            if arch.startswith("donor") and cid in (1001, 1002, 1004, 1005, 1008):
                if stock_state[sp_id] < 95.0:
                    top_up = round(105.0 - stock_state[sp_id], 3)
                    stock_state[sp_id] += top_up
                    movements_by_day[today - timedelta(days=11)].append((
                        sp_id, "purchase_received", top_up, 0.0,
                        f"donor-topup-{sp_id}", "Donor wholesale restock",
                        f"{(today - timedelta(days=11)).isoformat()} 07:30:00",
                    ))
            elif arch.startswith("shortage") and cid in (1001, 1002, 1004, 1005, 1008):
                # Ensure shortage shops have low stock (<= 4) in last 10 days so shortage > 0
                if stock_state[sp_id] > 5.0:
                    adj = stock_state[sp_id] - 3.0
                    stock_state[sp_id] = 3.0
                    movements_by_day[today - timedelta(days=11)].append((
                        sp_id, "adjustment", -adj, 0.0,
                        f"shortage-adj-{sp_id}", "Stock reconciliation adjustment",
                        f"{(today - timedelta(days=11)).isoformat()} 08:00:00",
                    ))
                # Record recent unmet demand event for visibility
                unmet_by_day[today - timedelta(days=1)].append((
                    shop_id, sp_id, 6.0, 2.0, 4.0,
                    f"{(today - timedelta(days=1)).isoformat()}T17:15:00+05:30", "out_of_stock", True,
                ))

            # Confirmed incoming PO for non-shortage demo shops + overdue PO on shop 3
            if shop_id == 3 and cid == 1002:
                purchase_rows.append((
                    shop_id, sp_id, f"PO-OVERDUE-{sp_id}", 12.0, 0.0,
                    (today - timedelta(days=6)).isoformat() + "T09:00:00+00:00",
                    (today - timedelta(days=2)).isoformat() + "T09:00:00+00:00",
                    "confirmed", None, cost,
                ))
            elif shop_id in (1, 2, 7, 11) and cid in (1006, 1010):
                purchase_rows.append((
                    shop_id, sp_id, f"PO-CONF-{sp_id}", 20.0, 0.0,
                    (today - timedelta(days=1)).isoformat() + "T09:00:00+00:00",
                    (today + timedelta(days=2)).isoformat() + "T09:00:00+00:00",
                    "confirmed", None, cost,
                ))

            # Dated lots for perishable items
            if perishable and stock_state[sp_id] > 0:
                total = stock_state[sp_id]
                near_qty = round(min(total, max(1.0, total * 0.35)), 3)
                fresh_qty = round(max(0.0, total - near_qty), 3)
                lot_rows.append((
                    sp_id, f"LOT-{sp_id}-A", near_qty, near_qty, cost,
                    (today - timedelta(days=6)).isoformat() + "T08:00:00+00:00",
                    (today + timedelta(days=4)).isoformat(), True,
                ))
                if fresh_qty > 0:
                    lot_rows.append((
                        sp_id, f"LOT-{sp_id}-B", fresh_qty, fresh_qty, cost,
                        (today - timedelta(days=2)).isoformat() + "T08:00:00+00:00",
                        (today + timedelta(days=20)).isoformat(), True,
                    ))

    def _insert_wave(wave_days: list[date]) -> None:
        with database.transaction() as connection:
            for d in wave_days:
                if sales_by_day[d]:
                    database.executemany(
                        connection,
                        "INSERT INTO historical_sales "
                        "(shop_product_id, sale_date, quantity_sold, sales_amount, is_local_event, is_synthetic) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        sales_by_day[d],
                    )
                if movements_by_day[d]:
                    database.executemany(
                        connection,
                        "INSERT INTO inventory_movements "
                        "(shop_product_id, movement_type, quantity_delta, reserved_delta, idempotency_key, note, occurred_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        movements_by_day[d],
                    )
                if unmet_by_day[d]:
                    database.executemany(
                        connection,
                        "INSERT INTO unmet_demand "
                        "(shop_id, shop_product_id, requested_quantity, fulfilled_quantity, unmet_quantity, "
                        "occurred_at, reason, is_synthetic) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        unmet_by_day[d],
                    )
            # Reconcile inventory table to cumulative net movements as of end of wave
            database.execute(
                connection,
                "INSERT INTO inventory (shop_product_id, current_stock, reserved_stock, outstanding_backorders, updated_at) "
                "SELECT m.shop_product_id, MAX(0, SUM(m.quantity_delta)), "
                "CASE WHEN MAX(0, SUM(m.quantity_delta)) >= COALESCE(i.reserved_stock, 0) THEN COALESCE(i.reserved_stock, 0) ELSE 0 END, "
                "0, ? "
                "FROM inventory_movements m LEFT JOIN inventory i USING (shop_product_id) "
                "GROUP BY m.shop_product_id "
                "ON CONFLICT (shop_product_id) DO UPDATE SET "
                "current_stock = excluded.current_stock, updated_at = excluded.updated_at",
                (f"{wave_days[-1].isoformat()}T22:00:00+00:00",),
            )

    # Wave 1: up to today - 10 -> Scenario A1 (Pune completed) + Rejected proposal
    w1_end = today - timedelta(days=10)
    _insert_wave([d for d in days if d <= w1_end])
    dt1 = datetime.combine(w1_end, time(8, 0), tzinfo=IST)
    with _clock_at(dt1):
        net1 = analyze_network_inventory(database, shop_ids=frozenset({11, 12}))
    _run_completed_scenario(
        database, tag="scen-a1", dt=dt1, shop_scope=frozenset({11, 12}),
        payload=_scenario_payload(net1, donor_shop_id=11, buyer_shop_id=12, canonical_id=1001, start_dt=dt1),
    )
    # Rejected proposal
    with _clock_at(dt1 + timedelta(hours=1)):
        net_rej = analyze_network_inventory(database, shop_ids=frozenset({1, 4}))
        rej_req = ProposalRequest.model_validate({
            "planning": _scenario_payload(net_rej, donor_shop_id=1, buyer_shop_id=4, canonical_id=1004,
                                          start_dt=dt1 + timedelta(hours=1), include_procurement=False),
            "approval_deadline": datetime.fromtimestamp(int((dt1 + timedelta(hours=1)).timestamp()) + 1800, timezone.utc),
            "payment_terms": "[DEMO DATA] Rejected transfer proposal",
        })
        rej_tx = create_proposal(database, rej_req, "scen-rej-propose", int((dt1 + timedelta(hours=1)).timestamp()),
                                 shop_scope=frozenset({1, 4}))["transaction_id"]
        execute(database, rej_tx, "shop:4", "approve", ApprovalRequest(version=1, decision="rejected"),
                "scen-rej-dec", now=int((dt1 + timedelta(hours=1, minutes=10)).timestamp()))

    # Wave 2: today - 9 .. today - 6 -> Scenario A2 (Mumbai completed), Scenario C (Collective procurement), Expired proposal
    w2_end = today - timedelta(days=6)
    _insert_wave([d for d in days if w1_end < d <= w2_end])
    dt2 = datetime.combine(w2_end, time(8, 30), tzinfo=IST)
    with _clock_at(dt2):
        net2 = analyze_network_inventory(database, shop_ids=frozenset({2, 5}))
    _run_completed_scenario(
        database, tag="scen-a2", dt=dt2, shop_scope=frozenset({2, 5}),
        payload=_scenario_payload(net2, donor_shop_id=2, buyer_shop_id=5, canonical_id=1002, start_dt=dt2),
    )
    # Scenario C: Collective procurement for shops 4 & 12 (no nearby donor for cid=1003 or scoped without donor)
    dt2c = dt2 + timedelta(hours=1)
    with _clock_at(dt2c):
        net2c = analyze_network_inventory(database, shop_ids=frozenset({4, 12}))
    _run_completed_scenario(
        database, tag="scen-c", dt=dt2c, shop_scope=frozenset({4, 12}),
        payload=_scenario_payload(
            net2c, donor_shop_id=4, buyer_shop_id=12, canonical_id=1002, start_dt=dt2c,
            supplier_qty=60, include_procurement=True, extra_buyers=[(4, _shop_product_id(4, 1002))],
        ),
    )
    # Expired proposal
    dt2e = dt2 + timedelta(hours=2)
    with _clock_at(dt2e):
        net2e = analyze_network_inventory(database, shop_ids=frozenset({2, 6}))
        exp_req = ProposalRequest.model_validate({
            "planning": _scenario_payload(net2e, donor_shop_id=2, buyer_shop_id=6, canonical_id=1004,
                                          start_dt=dt2e, include_procurement=False),
            "approval_deadline": datetime.fromtimestamp(int(dt2e.timestamp()) + 1200, timezone.utc),
            "payment_terms": "[DEMO DATA] Expired transfer proposal",
        })
        create_proposal(database, exp_req, "scen-exp-propose", int(dt2e.timestamp()), shop_scope=frozenset({2, 6}))
    expire_transactions(database, now=int(dt2e.timestamp()) + 1500)

    # Wave 3: today - 5 .. today - 2 -> Partial/Dispute/Return/Refund, Cancelled, Outstanding
    w3_end = today - timedelta(days=2)
    _insert_wave([d for d in days if w2_end < d <= w3_end])
    dt3 = datetime.combine(w3_end, time(8, 0), tzinfo=IST)
    with _clock_at(dt3):
        net3 = analyze_network_inventory(database, shop_ids=frozenset({1, 4}))
    _run_completed_scenario(
        database, tag="scen-disp", dt=dt3, shop_scope=frozenset({1, 4}),
        payload=_scenario_payload(net3, donor_shop_id=1, buyer_shop_id=4, canonical_id=1008, start_dt=dt3,
                                  include_procurement=False),
        partial_with_dispute=True,
    )
    # Cancelled after reserve
    dt3c = dt3 + timedelta(hours=1)
    with _clock_at(dt3c):
        net3c = analyze_network_inventory(database, shop_ids=frozenset({11, 12}))
        can_req = ProposalRequest.model_validate({
            "planning": _scenario_payload(net3c, donor_shop_id=11, buyer_shop_id=12, canonical_id=1005,
                                          start_dt=dt3c, include_procurement=True),
            "approval_deadline": datetime.fromtimestamp(int(dt3c.timestamp()) + 1800, timezone.utc),
            "payment_terms": "[DEMO DATA] Cancelled reserved proposal",
        })
        can_tx = create_proposal(database, can_req, "scen-can-propose", int(dt3c.timestamp()),
                                 shop_scope=frozenset({11, 12}))["transaction_id"]
        for s_id in (11, 12):
            execute(database, can_tx, f"shop:{s_id}", "approve", ApprovalRequest(version=1, decision="approved"),
                    f"scen-can-app-{s_id}", now=int(dt3c.timestamp()) + 60)
        execute(database, can_tx, ADMIN, "reserve", None, "scen-can-res", now=int(dt3c.timestamp()) + 120)
        execute(database, can_tx, ADMIN, "cancel", None, "scen-can-cancel", now=int(dt3c.timestamp()) + 180)

    # Outstanding settlement group
    dt3o = dt3 + timedelta(hours=2)
    with _clock_at(dt3o):
        net3o = analyze_network_inventory(database, shop_ids=frozenset({2, 6}))
    _run_completed_scenario(
        database, tag="scen-out", dt=dt3o, shop_scope=frozenset({2, 6}),
        payload=_scenario_payload(net3o, donor_shop_id=2, buyer_shop_id=6, canonical_id=1008, start_dt=dt3o,
                                  include_procurement=False),
        leave_outstanding=True,
    )

    # Disputed transaction left open in 'disputed' state
    dt3d = dt3 + timedelta(hours=3)
    with _clock_at(dt3d):
        net3d = analyze_network_inventory(database, shop_ids=frozenset({1, 4}))
        disp_req = ProposalRequest.model_validate({
            "planning": _scenario_payload(net3d, donor_shop_id=1, buyer_shop_id=4, canonical_id=1004,
                                          start_dt=dt3d, include_procurement=False),
            "approval_deadline": datetime.fromtimestamp(int(dt3d.timestamp()) + 1800, timezone.utc),
            "payment_terms": "[DEMO DATA] Open dispute scenario",
        })
        disp_tx = create_proposal(database, disp_req, "scen-open-disp", int(dt3d.timestamp()),
                                  shop_scope=frozenset({1, 4}))["transaction_id"]
        for s_id in (1, 4):
            execute(database, disp_tx, f"shop:{s_id}", "approve", ApprovalRequest(version=1, decision="approved"),
                    f"scen-od-app-{s_id}", now=int(dt3d.timestamp()) + 60)
        execute(database, disp_tx, ADMIN, "reserve", None, "scen-od-res", now=int(dt3d.timestamp()) + 120)
        execute(database, disp_tx, ADMIN, "schedule", None, "scen-od-sch", now=int(dt3d.timestamp()) + 150)
        with database.connection() as connection:
            d_line = transaction_view(database, connection, disp_tx, ADMIN).lines[0]
        execute(database, disp_tx, ADMIN, "dispatch", LineRequest(line_id=d_line.line_id),
                "scen-od-disp", now=d_line.pickup_epoch)
        d_tok = issue_token(database, disp_tx, TokenRequest(line_id=d_line.line_id, purpose="delivery"),
                            now=d_line.delivery_epoch)
        execute(
            database, disp_tx, f"shop:{d_line.destination_shop_id}", "deliver",
            DeliveryRequest(
                line_id=d_line.line_id, token=d_tok["verification_token"],
                canonical_product_id=d_line.canonical_product_id,
                received=d_line.quantity, accepted=d_line.quantity - Decimal("1"), damaged=1,
                batch_reference="demo-dispute",
            ),
            "scen-od-deliv", now=d_line.delivery_epoch,
        )

    # Returned transaction ending in 'returned' state
    dt3r = dt3 + timedelta(hours=4)
    with _clock_at(dt3r):
        net3r = analyze_network_inventory(database, shop_ids=frozenset({2, 6}))
        ret_req = ProposalRequest.model_validate({
            "planning": _scenario_payload(net3r, donor_shop_id=2, buyer_shop_id=6, canonical_id=1004,
                                          start_dt=dt3r, include_procurement=False),
            "approval_deadline": datetime.fromtimestamp(int(dt3r.timestamp()) + 1800, timezone.utc),
            "payment_terms": "[DEMO DATA] Full rejection and return scenario",
        })
        ret_tx = create_proposal(database, ret_req, "scen-full-ret", int(dt3r.timestamp()),
                                 shop_scope=frozenset({2, 6}))["transaction_id"]
        for s_id in (2, 6):
            execute(database, ret_tx, f"shop:{s_id}", "approve", ApprovalRequest(version=1, decision="approved"),
                    f"scen-fr-app-{s_id}", now=int(dt3r.timestamp()) + 60)
        execute(database, ret_tx, ADMIN, "reserve", None, "scen-fr-res", now=int(dt3r.timestamp()) + 120)
        execute(database, ret_tx, ADMIN, "schedule", None, "scen-fr-sch", now=int(dt3r.timestamp()) + 150)
        with database.connection() as connection:
            r_line = transaction_view(database, connection, ret_tx, ADMIN).lines[0]
        execute(database, ret_tx, ADMIN, "dispatch", LineRequest(line_id=r_line.line_id),
                "scen-fr-disp", now=r_line.pickup_epoch)
        r_tok = issue_token(database, ret_tx, TokenRequest(line_id=r_line.line_id, purpose="delivery"),
                            now=r_line.delivery_epoch)
        execute(
            database, ret_tx, f"shop:{r_line.destination_shop_id}", "deliver",
            DeliveryRequest(
                line_id=r_line.line_id, token=r_tok["verification_token"],
                canonical_product_id=r_line.canonical_product_id,
                received=r_line.quantity, accepted=0, rejected=r_line.quantity,
                batch_reference="demo-rejected-return",
            ),
            "scen-fr-deliv", now=r_line.delivery_epoch,
        )
        rr_tok = issue_token(database, ret_tx, TokenRequest(line_id=r_line.line_id, purpose="return"),
                             now=r_line.delivery_epoch + 10)
        execute(
            database, ret_tx, f"shop:{r_line.source_shop_id}", "return",
            ReturnRequest(
                line_id=r_line.line_id, token=rr_tok["verification_token"],
                canonical_product_id=r_line.canonical_product_id,
                quantity=r_line.quantity, resalable=True,
            ),
            "scen-fr-ret", now=r_line.delivery_epoch + 20,
        )
        with database.connection() as connection:
            ret_disputes = database.execute(
                connection,
                "SELECT dispute_id FROM execution_disputes WHERE transaction_id = ? AND resolved_epoch IS NULL",
                (ret_tx,),
            ).fetchall()
        for rd in ret_disputes:
            execute(
                database, ret_tx, ADMIN, "resolve",
                ResolutionRequest(
                    dispute_id=rd["dispute_id"],
                    lost_quantity=0,
                    resolution="Full shipment returned to supplying shop",
                ),
                f"scen-fr-res-{rd['dispute_id']}", now=r_line.delivery_epoch + 30,
            )

    # Wave 4: today - 1 .. today -> final sales, movements, POs, lots
    _insert_wave([d for d in days if d > w3_end])
    with database.transaction() as connection:
        database.executemany(
            connection,
            "INSERT INTO incoming_purchases "
            "(shop_id, shop_product_id, order_number, quantity_ordered, quantity_received, "
            "ordered_at, expected_at, status, invoice_number, unit_cost) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            purchase_rows,
        )
        database.executemany(
            connection,
            "INSERT INTO inventory_lots "
            "(shop_product_id, lot_code, quantity, remaining_quantity, unit_cost, received_at, expiry_date, is_synthetic) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            lot_rows,
        )

        # Seed registered suppliers & multi-capacity delivery vehicles per shop for Procurement & VRP
        sup_id_seq = 1
        veh_id_seq = 1
        sup_rows = []
        veh_rows = []
        for s_id, s_name, s_city, s_lat, s_lon, _tier in DEMO_SHOPS:
            clean_shop = s_name.replace("[DEMO DATA] ", "")
            for sup_name, sup_phone, lead_d in (
                (f"{s_city} Anand Wholesale", "9820011001", 2),
                (f"{s_city} FreshMart Direct", "9820011002", 1),
                ("Sahyadri Metro Supply", "9820011003", 3),
            ):
                sup_rows.append((sup_id_seq, s_id, sup_name, sup_phone, s_city, lead_d))
                sup_id_seq += 1
            for v_name, cap_u, act_c, km_c, max_km in (
                (f"{clean_shop} Kirana Auto", 25, 45.0, 9.0, 60.0),
                (f"{clean_shop} City Tempo", 75, 75.0, 12.0, 120.0),
                (f"{clean_shop} Metro Van", 160, 110.0, 15.0, 220.0),
            ):
                veh_rows.append((veh_id_seq, s_id, v_name, cap_u, cap_u * 1000, cap_u * 1000, s_lat, s_lon, clean_shop, act_c, km_c, max_km))
                veh_id_seq += 1
        database.executemany(
            connection,
            "INSERT INTO shop_suppliers (supplier_id, shop_id, name, phone, city, lead_time_days) VALUES (?, ?, ?, ?, ?, ?)",
            sup_rows,
        )
        database.executemany(
            connection,
            "INSERT INTO shop_vehicles "
            "(vehicle_id, shop_id, name, capacity_units, capacity_grams, capacity_ml, "
            "start_latitude, start_longitude, start_label, activation_cost_inr, cost_per_km_inr, max_distance_km) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            veh_rows,
        )
        # Ensure Shop 11 also demonstrates real low-stock replenishment items & realistic supplier price spreads for profitable/unprofitable comparisons
        database.execute(
            connection,
            "UPDATE inventory SET current_stock = 4, reserved_stock = 0 WHERE shop_product_id IN (?, ?)",
            (_shop_product_id(11, 1018), _shop_product_id(11, 1019)),
        )
        database.execute(
            connection,
            "UPDATE shop_products SET reorder_point = 14 WHERE shop_product_id IN (?, ?)",
            (_shop_product_id(11, 1018), _shop_product_id(11, 1019)),
        )
        database.execute(
            connection,
            "UPDATE shop_products SET procurement_cost = procurement_cost * 1.18 WHERE shop_id IN (4, 12) AND canonical_product_id IN (1001, 1003, 1016)",
        )
        database.execute(
            connection,
            "UPDATE incoming_purchases SET supplier_name = 'Pune Anand Wholesale', "
            "lifecycle_status = CASE WHEN status = 'received' THEN 'received' WHEN purchase_id % 3 = 0 THEN 'dispatched' WHEN purchase_id % 2 = 0 THEN 'pending' ELSE 'confirmed' END",
        )

    # Train and evaluate forecasting models across all 120-day sales & unmet demand
    data = load_training_data(database)
    training_report = train_and_evaluate(
        data["sales"],
        data["unmet_demand"],
        shops=data["shops"],
        products=data["products"],
        output_dir=output_dir,
    )

    # Backfill leakage-free historical forecasts for accuracy metrics in Demand dashboard
    backfilled = _backfill_leakage_free_forecasts(
        database,
        origins=[today - timedelta(days=22), today - timedelta(days=15), today - timedelta(days=8)],
    )

    # Create one live awaiting-approval proposal for today's active recommendations
    dt_live = datetime.combine(today, time(9, 0), tzinfo=IST)
    with _clock_at(dt_live):
        net_live = analyze_network_inventory(database, shop_ids=frozenset({11, 12}))
        live_req = ProposalRequest.model_validate({
            "planning": _scenario_payload(net_live, donor_shop_id=11, buyer_shop_id=12, canonical_id=1004,
                                          start_dt=dt_live, include_procurement=True),
            "approval_deadline": datetime.fromtimestamp(int(dt_live.timestamp()) + 1800, timezone.utc),
            "payment_terms": "[DEMO DATA] Pending approval redistribution and procurement proposal",
        })
        live_tx = create_proposal(database, live_req, "scen-live-pending", int(dt_live.timestamp()),
                                  shop_scope=frozenset({11, 12}))["transaction_id"]

    # Create 5 approved & reserved multi-shop transfer deliveries ready for VRP consolidation & MapLibre visualization
    from stockmesh.services.kirana_transfers import create_kirana_nearby_request_v2, donor_or_shop_order_action
    for donor_id, buyer_id, cid, qty in (
        (11, 12, 1001, Decimal("12")),
        (11, 4, 1001, Decimal("14")),
        (11, 12, 1003, Decimal("8")),
        (1, 12, 1004, Decimal("10")),
        (11, 4, 1016, Decimal("6")),
    ):
        try:
            req_res = create_kirana_nearby_request_v2(
                database,
                buyer_shop_id=buyer_id,
                donor_shop_id=donor_id,
                canonical_product_id=cid,
                quantity=qty,
                delivery_preference="standard",
                notes="[DEMO DATA] Approved stock transfer queued for consolidated delivery",
            )
            donor_or_shop_order_action(database, donor_id, req_res["transaction_id"], action="accept")
        except Exception:
            pass

    # Refresh alerts, geo snapshots, and persisted 7/14/30-day forecasts for all 12 shops
    total_alerts = 0
    with _clock_at(dt_live):
        for shop_id, *_ in DEMO_SHOPS:
            total_alerts += refresh_alerts(database, shop_id, horizons=(7, 14, 30))

    return {
        "initialized": True,
        "as_of_date": today.isoformat(),
        "shops": len(DEMO_SHOPS),
        "canonical_products": len(DEMO_PRODUCTS),
        "shop_products": len(DEMO_SHOPS) * len(DEMO_PRODUCTS),
        "historical_days": len(days),
        "lots": len(lot_rows),
        "selected_model": training_report["selected_method"],
        "model_version": training_report["model_version"],
        "backfilled_forecasts": backfilled,
        "pending_proposal_id": live_tx,
        "alerts_created": total_alerts,
        "synthetic": True,
    }

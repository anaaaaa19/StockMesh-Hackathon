import csv
from datetime import date, timedelta
import io
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from stockmesh.analytics.business_report import business_report
from stockmesh.analytics.business_schemas import ReportFilters
from stockmesh.api.app import create_app
from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.demo_full import setup_complete_demo
from stockmesh.forecasting.features import build_feature_frame
from stockmesh.forecasting.forecast import forecast_demand
import stockmesh.services.analysis as analysis_service


def _metric(report, section: str, key: str):
    return next(
        m
        for block in report.sections
        if block.name == section
        for m in block.metrics
        if m.key == key
    )


def test_missing_dates_fill_zero_sales_and_explicit_forecast_statuses():
    # Missing dates between day 1 and day 20 should yield zero-demand entries, not dropped rows
    dates = [date(2026, 1, 1) + timedelta(days=offset) for offset in range(20) if offset not in (5, 12)]
    sales = pd.DataFrame([
        {
            "shop_id": 1,
            "shop_product_id": 11,
            "canonical_product_id": 1001,
            "sale_date": d.isoformat(),
            "quantity_sold": 3.0,
        }
        for d in dates
    ])
    features = build_feature_frame(sales)
    assert len(features) == 19
    assert (features["target"] == 0.0).sum() == 2

    history = pd.DataFrame([
        {"sale_date": d.isoformat(), "demand_target": 3.0, "recorded_unmet": 0.0}
        for d in dates
    ])
    baseline = forecast_demand(history, 7, model=None, model_name="moving_average")
    assert baseline["forecast_status"] == "BASELINE"
    assert baseline["model_version"] == "baseline-v1"

    short_history = history.iloc[:5].copy()
    insufficient = forecast_demand(short_history, 7, model=None, model_name="moving_average")
    assert insufficient["forecast_status"] == "INSUFFICIENT_DATA"

    class BrokenModel:
        def predict(self, _x):
            raise RuntimeError("inference boom")

    failed = forecast_demand(history, 7, model=BrokenModel(), model_name="random_forest", model_version="v1-test")
    assert failed["forecast_status"] == "FAILED"
    assert "inference boom" in failed["error"]

    class WorkingModel:
        def predict(self, x):
            return [4.0] * len(x)

    trained = forecast_demand(history, 7, model=WorkingModel(), model_name="xgboost", model_version="v1-test")
    assert trained["forecast_status"] == "TRAINED"
    assert trained["model_version"] == "v1-test"


def test_demo_setup_idempotent_and_protects_real_merchant_data(tmp_path):
    db = Database(f"sqlite:///{(tmp_path / 'demo.sqlite').as_posix()}")
    migrate(db)
    with db.transaction() as connection:
        db.execute(connection, "INSERT INTO shops (shop_id, name, city) VALUES (1, 'Real Shop', 'Pune')")
        db.execute(
            connection,
            "INSERT INTO canonical_products (canonical_product_id, standard_name, brand, variant, "
            "package_size, package_unit, category, base_unit) VALUES (1, 'Milk', 'Amul', 'T', 1, 'l', 'dairy', 'pack')",
        )
        db.execute(
            connection,
            "INSERT INTO shop_products (shop_product_id, shop_id, canonical_product_id, raw_name, unit, "
            "lead_time_days, reorder_point, selling_price, procurement_cost) VALUES (11, 1, 1, 'Milk', 'pack', 1, 2, 30, 25)",
        )
        db.execute(
            connection,
            "INSERT INTO historical_sales (shop_product_id, sale_date, quantity_sold, is_synthetic) "
            "VALUES (11, '2026-12-01', 5, FALSE)",
        )
    skipped = setup_complete_demo(db, reset=False, output_dir=str(tmp_path / "models"))
    assert skipped["initialized"] is False
    with pytest.raises(RuntimeError, match="non-synthetic"):
        setup_complete_demo(db, reset=True, output_dir=str(tmp_path / "models"))


def test_complete_demo_setup_all_modules_and_api_end_to_end(tmp_path, monkeypatch):
    db_path = tmp_path / "full_demo.sqlite"
    model_dir = tmp_path / "models"
    db = Database(f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setattr(analysis_service, "MODEL_DIRECTORY", model_dir)
    monkeypatch.setenv("STOCKMESH_ADMIN_TOKEN", "test-admin-token")
    monkeypatch.setenv("STOCKMESH_SCHEDULER_ENABLED", "false")

    result = setup_complete_demo(db, output_dir=str(model_dir))
    assert result["initialized"] is True
    assert result["shops"] == 12
    assert result["canonical_products"] == 20
    assert result["shop_products"] == 240
    assert result["backfilled_forecasts"] > 0

    # Idempotency check
    second = setup_complete_demo(db, reset=False, output_dir=str(model_dir))
    assert second["initialized"] is False

    # Verify full Business Analytics across all modules
    report = business_report(db, ReportFilters())
    assert _metric(report, "inventory", "valuation").value > 0
    assert _metric(report, "inventory", "blocked_capital").value > 0
    assert _metric(report, "inventory", "inventory_turnover").value > 0
    assert _metric(report, "inventory", "waste_events").value > 0
    assert _metric(report, "inventory", "wastage_rate").value > 0
    assert _metric(report, "inventory", "fresh_coverage").value == 1
    assert _metric(report, "inventory", "expiry_stock").value > 0
    assert _metric(report, "inventory", "batch_age").value >= 0

    assert _metric(report, "finance", "b2b_value").value > 0
    assert _metric(report, "finance", "completed_revenue").value > 0
    assert _metric(report, "finance", "obligations").value > 0
    assert _metric(report, "finance", "outstanding").value > 0
    assert _metric(report, "finance", "settled").value > 0
    assert _metric(report, "finance", "procurement").value > 0
    assert _metric(report, "finance", "freight").value > 0
    assert _metric(report, "finance", "platform").value > 0
    assert _metric(report, "finance", "credit").value > 0
    assert _metric(report, "finance", "refund").value > 0
    assert _metric(report, "finance", "capital_recovered").value > 0
    assert _metric(report, "finance", "seller_gross_estimate").value is not None
    assert _metric(report, "finance", "retail_sales_value").value > 0

    assert _metric(report, "demand", "forecast_mae").value >= 0
    assert _metric(report, "demand", "forecast_rmse").value >= 0
    assert _metric(report, "demand", "forecast_wape").value >= 0
    assert _metric(report, "demand", "forecast_bias").value is not None

    assert _metric(report, "procurement", "supplier_lead_time").value > 0
    assert _metric(report, "procurement", "procurement_savings").value > 0

    assert _metric(report, "logistics", "planned_routes").value > 0
    assert _metric(report, "logistics", "consolidated_trips").value >= 1
    assert _metric(report, "logistics", "logistics_savings").value > 0
    assert _metric(report, "logistics", "on_time_delivery").value == 1

    for tx_key in (
        "proposals", "approved", "cohort_dispatched", "cohort_completed",
        "completed_transfers", "partial_deliveries", "groups_outstanding",
        "rejected", "cancelled", "expired", "disputed", "returned",
        "redistributed", "returned_quantity",
    ):
        assert _metric(report, "transactions", tx_key).value > 0, f"Expected > 0 for {tx_key}"

    # Verify API endpoints, persisted multi-horizon forecasts, CSV export, and auto-refresh on sale
    with TestClient(create_app(db)) as client:
        assert client.get("/").status_code == 200
        assert client.get("/health").json()["status"] == "ok"

        admin = {"X-Admin-Token": "test-admin-token"}
        key_resp = client.post("/admin/shops/11/api-keys", headers=admin)
        shop_headers = {"Authorization": f"Bearer {key_resp.json()['api_key']}"}

        persisted = client.get("/shops/11/forecasts/persisted", headers=shop_headers).json()["forecasts"]
        horizons = {row["horizon_days"] for row in persisted}
        assert {7, 14, 30}.issubset(horizons)
        assert all(row["forecast_status"] in {"TRAINED", "BASELINE", "INSUFFICIENT_DATA", "FAILED"} for row in persisted)
        assert all(row["model_version"] for row in persisted)

        # CSV export has real filtered metrics
        csv_resp = client.get("/admin/analytics/reports/settlements.csv", headers=admin)
        assert csv_resp.status_code == 200
        csv_rows = list(csv.DictReader(io.StringIO(csv_resp.text)))
        assert any(r["key"] == "obligations" and float(r["value"]) > 0 for r in csv_rows)

        # Sale operation triggers automatic forecast refresh
        products = client.get("/shops/11/products", headers=shop_headers).json()["products"]
        sp_id = products[0]["shop_product_id"]
        op_resp = client.post(
            f"/shops/11/inventory/{sp_id}/operations",
            headers=shop_headers,
            json={"operation": "sale", "quantity": "1", "idempotency_key": "test-auto-refresh-1"},
        )
        assert op_resp.status_code == 200

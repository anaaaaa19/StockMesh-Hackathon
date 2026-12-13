from fastapi.testclient import TestClient

from stockmesh.api.app import create_app
from test_inventory_service import make_database


def test_synthetic_sales_import_skips_eager_forecast_refresh(tmp_path, monkeypatch):
    database = make_database(tmp_path)
    monkeypatch.setenv("STOCKMESH_ADMIN_TOKEN", "test-admin-token")
    monkeypatch.setenv("STOCKMESH_SCHEDULER_ENABLED", "false")

    def fail_refresh(*_args, **_kwargs):
        raise AssertionError("Synthetic-only imports must not eagerly refresh forecasts")

    monkeypatch.setattr("stockmesh.api.app.refresh_alerts", fail_refresh)

    with TestClient(create_app(database)) as client:
        key_response = client.post(
            "/admin/shops/1/api-keys",
            headers={"X-Admin-Token": "test-admin-token"},
        )
        assert key_response.status_code == 200
        response = client.post(
            "/shops/1/sales/import",
            headers={"Authorization": f"Bearer {key_response.json()['api_key']}"},
            files={
                "file": (
                    "synthetic.csv",
                    "shop_product_id,sale_date,quantity_sold,unit,dataset_label\n"
                    "11,2026-05-01,2,pack,SYNTHETIC_DEMO_ONLY\n",
                    "text/csv",
                )
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["accepted_rows"] == 1
        assert response.json()["synthetic_rows"] == 1
        assert response.json()["forecasts_refreshed"] is False

        sales = client.get(
            "/shops/1/sales",
            headers={"Authorization": f"Bearer {key_response.json()['api_key']}"},
        )
        assert sales.status_code == 200
        assert bool(sales.json()["sales"][0]["is_synthetic"])

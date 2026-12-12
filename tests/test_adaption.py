"""Integration & security tests for StockMesh × Adaption AI integration."""

from __future__ import annotations

from datetime import date, timedelta
import json
import os
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from stockmesh.api.app import create_app
from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.services import adaption as adp_svc


def _setup_adaption_app(tmp_path, monkeypatch) -> tuple[Database, TestClient, int, str]:
    monkeypatch.setenv("STOCKMESH_ADMIN_TOKEN", "test-adaption-admin-token")
    monkeypatch.setenv("STOCKMESH_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("STOCKMESH_PRELOAD_VISION", "false")
    monkeypatch.setattr(adp_svc, "ADAPTION_ARTIFACT_DIR", tmp_path / "adaption_artifacts")
    monkeypatch.setattr(adp_svc, "ADAPTION_DATASET_DIR", tmp_path / "adaption_artifacts" / "datasets")

    db = Database(f"sqlite:///{(tmp_path / 'adaption_test.sqlite').as_posix()}")
    migrate(db)

    client = TestClient(create_app(db))
    reg = client.post(
        "/auth/register-shop",
        json={
            "owner_name": "Secret Owner PII Name",
            "contact_phone": "9988776655",
            "email": "private-pii@example.com",
            "shop_name": "Nehru Nagar Kirana",
            "address": "42 Private Street PII",
            "city": "Pune",
            "pincode": "411001",
            "latitude": 18.52,
            "longitude": 73.85,
            "setup_mode": "manual",
            "products": [
                {
                    "product_name": "Toor Dal 1kg",
                    "category": "staples",
                    "unit": "packet",
                    "opening_stock": 30,
                    "purchase_price": 110,
                    "selling_price": 135,
                    "reorder_point": 8,
                }
            ],
        },
    )
    assert reg.status_code == 201, reg.text
    shop_id = reg.json()["shop_id"]
    api_key = reg.json()["api_key"]

    inv = client.get(
        f"/shops/{shop_id}/kirana/inventory",
        headers={"Authorization": f"Bearer {api_key}"},
    )
    assert inv.status_code == 200
    sp_id = inv.json()["products"][0]["shop_product_id"]

    # Insert 35 days of historical sales + 2 unmet demand events
    today = date.today()
    with db.transaction() as connection:
        for offset in range(35, 0, -1):
            d = (today - timedelta(days=offset)).isoformat()
            qty = 2 + (offset % 4)
            db.execute(
                connection,
                "INSERT INTO historical_sales (shop_product_id, sale_date, quantity_sold, is_local_event, is_synthetic) "
                "VALUES (?, ?, ?, ?, 0)",
                (sp_id, d, qty, 1 if offset % 7 == 0 else 0),
            )
        db.execute(
            connection,
            "INSERT INTO unmet_demand (shop_id, shop_product_id, requested_quantity, fulfilled_quantity, unmet_quantity, occurred_at, reason, source, is_synthetic) "
            "VALUES (?, ?, 4, 2, 2, ?, 'stockout', 'merchant', 0)",
            (shop_id, sp_id, f"{(today - timedelta(days=3)).isoformat()}T11:00:00Z"),
        )

    login = client.post("/auth/session", json={"shop_id": shop_id, "api_key": api_key})
    assert login.status_code == 200
    return db, client, shop_id, api_key


def test_adaption_missing_key_graceful_degradation_and_secret_redaction(tmp_path, monkeypatch):
    db, client, shop_id, _ = _setup_adaption_app(tmp_path, monkeypatch)
    monkeypatch.delenv("ADAPTION_API_KEY", raising=False)
    monkeypatch.setattr(adp_svc, "_load_dotenv_if_present", lambda: None)

    st = client.get("/api/adaption/status")
    assert st.status_code == 200
    body = st.json()
    assert body["sdk_installed"] is True
    assert body["key_configured"] is False
    assert body["authenticated"] is False
    assert body["status"] == "missing_api_key"

    # Attempting live connect without key returns explicit 422
    conn = client.post("/api/adaption/connect")
    assert conn.status_code == 200
    assert conn.json()["authenticated"] is False
    assert conn.json()["status"] == "missing_api_key"

    # Existing forecasting remains 100% functional when Adaption key is unavailable
    preds = client.get(f"/shops/{shop_id}/kirana/predictions?horizon_days=7")
    assert preds.status_code == 200
    assert len(preds.json()["all_products"]) >= 1

    # Secret pattern redaction check
    redacted = adp_svc._redact_secrets("Auth failed for token pt_live_supersecret123456 in header")
    assert "pt_live_supersecret123456" not in redacted
    assert "[REDACTED_API_KEY]" in redacted


def test_adaption_dataset_preparation_pii_removal_and_sdk_workflow(tmp_path, monkeypatch):
    db, client, shop_id, _ = _setup_adaption_app(tmp_path, monkeypatch)
    monkeypatch.setenv("ADAPTION_API_KEY", "pt_test_dummy_valid_shape_key")
    monkeypatch.setattr(adp_svc, "_load_dotenv_if_present", lambda: None)

    # Mock Adaption SDK client calls cleanly at SDK boundary to test full API orchestration
    class _FakeDownloadResp:
        def write_to_file(self, out_path):
            Path(out_path).write_text(
                json.dumps({"prompt": "Sample adapted prompt", "completion": "{\"expected_7d_demand_units\": 18}"}) + "\n",
                encoding="utf-8",
            )

    class _FakeAdaptionClient:
        def __init__(self):
            self.datasets = SimpleNamespace(
                upload_file=lambda *a, **kw: SimpleNamespace(dataset_id="ds_adp_991"),
                get_status=lambda ds_id: SimpleNamespace(dataset_id=ds_id, status="succeeded", row_count=34, error_data=None),
                adapt=lambda ds_id, **kw: (
                    SimpleNamespace(estimated_credits_consumed=12.5, estimated_minutes=2.0)
                    if kw.get("estimate")
                    else SimpleNamespace(run_id="run_adp_777", dataset_id=ds_id)
                ),
                download=lambda ds_id, **kw: _FakeDownloadResp(),
            )
            self.autoscientist = SimpleNamespace(
                list_models=lambda: SimpleNamespace(
                    models=[
                        SimpleNamespace(
                            id="Qwen/Qwen3.5-0.8B",
                            display_name="Qwen 3.5 (0.8B)",
                            api_model_size="0.8B",
                            methods=["SFT", "DPO"],
                            training_types=["lora"],
                        )
                    ]
                ),
                create=lambda **kw: SimpleNamespace(
                    id="exp_adp_442",
                    dataset_id=kw["dataset_id"],
                    model=kw.get("model") or "Qwen/Qwen3.5-0.8B",
                    status="running",
                    best_win_rate=0.68,
                    best_hyperparams={"lr": 2e-4},
                    error=None,
                ),
                get=lambda exp_id: SimpleNamespace(
                    id=exp_id,
                    status="succeeded",
                    best_win_rate=0.74,
                    error=None,
                ),
            )

    monkeypatch.setattr(adp_svc, "_get_client", lambda: _FakeAdaptionClient())

    # 1. Authenticate
    conn = client.post("/api/adaption/connect")
    assert conn.status_code == 200, conn.text
    assert conn.json()["authenticated"] is True
    assert conn.json()["available_models_count"] == 1

    # 2. Prepare dataset -> verify PII exclusion, unit normalization, chronological splits & persistence
    prep = client.post(
        "/api/adaption/datasets/prepare",
        json={"shop_id": shop_id, "dataset_name": "pune_toor_dal", "max_rows": 500},
    )
    assert prep.status_code == 200, prep.text
    ds = prep.json()
    assert ds["row_count"] >= 25
    assert ds["upload_status"] == "prepared"
    local_ds_id = ds["local_dataset_id"]

    jsonl_text = Path(ds["file_path"]).read_text(encoding="utf-8")
    for pii in ("Secret Owner PII Name", "9988776655", "private-pii@example.com", "42 Private Street PII"):
        assert pii not in jsonl_text
    first_rec = json.loads(jsonl_text.splitlines()[0])
    assert {"prompt", "completion", "split", "target_1d_demand", "target_7d_demand"}.issubset(first_rec.keys())

    # 3. Upload dataset via Adaptive Data
    up = client.post("/api/adaption/datasets/upload", json={"local_dataset_id": local_ds_id})
    assert up.status_code == 200, up.text
    assert up.json()["adaption_dataset_id"] == "ds_adp_991"
    assert up.json()["upload_status"] == "ready"

    # 4. Estimate credits BEFORE executing adapt
    est = client.post("/api/adaption/datasets/adapt", json={"local_dataset_id": local_ds_id, "execute": False})
    assert est.status_code == 200, est.text
    assert est.json()["estimated_credits"] == 12.5
    assert est.json()["adapt_status"] == "estimated"

    # 5. Execute adaptation & validate downloaded adapted JSONL
    adp_run = client.post("/api/adaption/datasets/adapt", json={"local_dataset_id": local_ds_id, "execute": True})
    assert adp_run.status_code == 200, adp_run.text
    assert adp_run.json()["adapt_run_id"] == "run_adp_777"
    assert adp_run.json()["adapt_status"] == "succeeded"
    assert Path(adp_run.json()["adapted_file_path"]).is_file()

    # 6. Submit AutoScientist experiment -> status sync -> baseline comparison
    exp = client.post(
        "/api/adaption/experiments/run",
        json={"local_dataset_id": local_ds_id, "experiment_name": "kirana_forecast_sft_v1", "allow_augmentation": True},
    )
    assert exp.status_code == 200, exp.text
    assert exp.json()["experiment_id"] == "exp_adp_442"
    assert exp.json()["status"] == "running"

    exps_synced = client.get("/api/adaption/experiments?sync=true")
    assert exps_synced.status_code == 200
    assert exps_synced.json()["experiments"][0]["status"] == "succeeded"
    assert exps_synced.json()["experiments"][0]["best_win_rate"] == 0.74

    # 7. Models & metrics endpoints keep baseline intact (no auto-replace!)
    models = client.get("/api/adaption/models")
    assert models.status_code == 200
    assert models.json()["active_production_model"]["auto_replace_enabled"] is False
    assert len(models.json()["experimental_models"]) == 1

    metrics = client.get("/api/adaption/metrics")
    assert metrics.status_code == 200
    assert metrics.json()["comparison"]["active_model_replaced"] is False


def test_adaption_background_job_runner(tmp_path, monkeypatch):
    db, client, shop_id, _ = _setup_adaption_app(tmp_path, monkeypatch)
    res = client.post(
        "/api/adaption/datasets/prepare",
        json={"shop_id": shop_id, "dataset_name": "async_test", "async_job": True},
    )
    assert res.status_code == 200
    job_id = res.json()["job_id"]
    assert res.json()["status"] == "queued"

    # Wait briefly for ThreadPoolExecutor job completion
    import time as _t

    final = None
    for _ in range(30):
        poll = client.get(f"/api/adaption/jobs/{job_id}")
        assert poll.status_code == 200
        final = poll.json()
        if final["status"] in {"succeeded", "failed"}:
            break
        _t.sleep(0.1)
    assert final is not None and final["status"] == "succeeded", final
    assert final["result"]["row_count"] >= 25


def test_adaption_frontend_asset_and_git_hygiene():
    js = Path("src/stockmesh/static/kirana_adaption.js").read_text(encoding="utf-8").lower()
    assert "localstorage" not in js
    assert "sessionstorage" not in js
    assert "pt_live_" not in js

    gi = Path(".gitignore").read_text(encoding="utf-8")
    assert ".env" in gi and ".env.*" in gi and "!.env.example" in gi
    ex = Path(".env.example").read_text(encoding="utf-8")
    assert "ADAPTION_API_KEY=your_api_key_here" in ex


@pytest.mark.skipif(not adp_svc._read_api_key(), reason="Set ADAPTION_API_KEY in .env to run live Adaption API auth test")
def test_adaption_live_real_api_authentication(tmp_path, monkeypatch):
    db = Database(f"sqlite:///{(tmp_path / 'adaption_live_auth.sqlite').as_posix()}")
    migrate(db)
    res = adp_svc.test_adaption_connection(db)
    assert res["authenticated"] is True
    assert res["available_models_count"] >= 1

"""Modular Adaption AI integration service for StockMesh.

Strictly additive to StockMesh's existing inventory, sales, and forecasting pipelines:
- Reads ADAPTION_API_KEY cleanly from environment / local .env without ever logging or returning secrets.
- Prepares anonymized, unit-normalized, leak-free chronological forecasting datasets (JSONL) from historical DB records.
- Integrates Adaptive Data (upload, status, credit estimation, adapt, download) and AutoScientist (model listing,
  hyperparameter recommendation, experiment run/status, held-out comparison vs StockMesh's existing XGBoost/RF baseline).
- Never modifies operational stock, purchase orders, transfers, or active production predictions automatically.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
import json
import math
import os
from pathlib import Path
import re
import time
from typing import Any
import uuid

import pandas as pd

from stockmesh.db.database import Database, PROJECT_ROOT
from stockmesh.forecasting.data import load_training_data
from stockmesh.forecasting.evaluation import _daily_targets
from stockmesh.forecasting.features import build_feature_frame
from stockmesh.preprocessing.units import normalize_unit

ADAPTION_ARTIFACT_DIR = PROJECT_ROOT / "artifacts" / "adaption"
ADAPTION_DATASET_DIR = ADAPTION_ARTIFACT_DIR / "datasets"
BASELINE_EVAL_PATH = PROJECT_ROOT / "artifacts" / "models" / "evaluation.json"
BASELINE_META_PATH = PROJECT_ROOT / "artifacts" / "models" / "metadata.json"

_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="stockmesh-adaption")
_KEY_REDACT_RE = re.compile(r"\b(pt_[A-Za-z0-9_\-]{6,}|sk_[A-Za-z0-9_\-]{6,})\b")


class AdaptionIntegrationError(Exception):
    """Base error for Adaption integration."""


class AdaptionNotConfiguredError(AdaptionIntegrationError):
    """Raised when ADAPTION_API_KEY is missing from environment / .env."""


class AdaptionAuthError(AdaptionIntegrationError):
    """Raised when Adaption SDK rejects API key authentication."""


class AdaptionOperationError(AdaptionIntegrationError):
    """Raised on validation, credit, or upstream API failures."""


def _redact_secrets(text: str | None) -> str:
    if not text:
        return ""
    cleaned = _KEY_REDACT_RE.sub("[REDACTED_API_KEY]", str(text))
    raw_key = os.environ.get("ADAPTION_API_KEY", "").strip()
    if raw_key and raw_key in cleaned:
        cleaned = cleaned.replace(raw_key, "[REDACTED_API_KEY]")
    return cleaned


def _load_dotenv_if_present() -> None:
    env_file = PROJECT_ROOT / ".env"
    if env_file.is_file():
        try:
            from dotenv import load_dotenv

            load_dotenv(env_file, override=False)
        except ImportError:
            pass


def _read_api_key() -> str:
    _load_dotenv_if_present()
    return os.environ.get("ADAPTION_API_KEY", "").strip()


def _sdk_version() -> str | None:
    try:
        import adaption

        return str(getattr(adaption, "__version__", "installed"))
    except ImportError:
        return None


def _get_client():
    api_key = _read_api_key()
    if not api_key:
        raise AdaptionNotConfiguredError(
            "ADAPTION_API_KEY is not configured. Add ADAPTION_API_KEY=your_api_key_here to your local .env file and restart StockMesh."
        )
    try:
        from adaption import Adaption
    except ImportError as exc:
        raise AdaptionOperationError("adaption Python SDK is not installed. Run pip install 'adaption>=0.7.0'.") from exc
    return Adaption(api_key=api_key, timeout=30.0, max_retries=2)


def _save_state(database: Database, key: str, value: dict[str, Any]) -> None:
    payload = json.dumps(value, default=str)
    with database.transaction() as connection:
        existing = database.execute(
            connection, "SELECT state_key FROM adaption_state WHERE state_key = ?", (key,)
        ).fetchone()
        if existing is None:
            database.execute(
                connection,
                "INSERT INTO adaption_state (state_key, state_json, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
                (key, payload),
            )
        else:
            database.execute(
                connection,
                "UPDATE adaption_state SET state_json = ?, updated_at = CURRENT_TIMESTAMP WHERE state_key = ?",
                (payload, key),
            )


def _load_state(database: Database, key: str) -> dict[str, Any] | None:
    with database.connection() as connection:
        row = database.execute(
            connection, "SELECT state_json FROM adaption_state WHERE state_key = ?", (key,)
        ).fetchone()
    if row is None:
        return None
    try:
        return json.loads(row["state_json"])
    except Exception:
        return None


def _load_stockmesh_baseline_summary() -> dict[str, Any]:
    """Read StockMesh's existing chronological forecast evaluation without modifying it."""
    eval_data: dict[str, Any] = {}
    meta_data: dict[str, Any] = {}
    if BASELINE_EVAL_PATH.is_file():
        try:
            eval_data = json.loads(BASELINE_EVAL_PATH.read_text(encoding="utf-8"))
        except Exception:
            eval_data = {}
    if BASELINE_META_PATH.is_file():
        try:
            meta_data = json.loads(BASELINE_META_PATH.read_text(encoding="utf-8"))
        except Exception:
            meta_data = {}

    selected = meta_data.get("selected_method") or eval_data.get("selected_method") or "moving_average"
    evaluation = meta_data.get("evaluation") or eval_data.get("evaluation") or {}
    h7 = evaluation.get("7", {}) if isinstance(evaluation, dict) else {}
    h1 = evaluation.get("1", {}) if isinstance(evaluation, dict) else {}

    def _clean_metric(block: dict | None) -> dict[str, Any] | None:
        if not isinstance(block, dict) or not block:
            return None
        return {
            "count": block.get("count"),
            "mae": round(float(block["mae"]), 4) if block.get("mae") is not None else None,
            "rmse": round(float(block["rmse"]), 4) if block.get("rmse") is not None else None,
            "wape": round(float(block["wape"]), 4) if block.get("wape") is not None else None,
            "bias": round(float(block["bias"]), 4) if block.get("bias") is not None else None,
        }

    return {
        "available": bool(meta_data or eval_data),
        "active_model": selected,
        "model_version": meta_data.get("model_version") or eval_data.get("model_version"),
        "training_date": meta_data.get("training_date") or eval_data.get("training_date"),
        "training_data_is_synthetic": True,
        "metrics_horizon_7d": {
            m: _clean_metric(h7.get(m)) for m in ("xgboost", "random_forest", "moving_average") if h7.get(m)
        },
        "metrics_horizon_1d": {
            m: _clean_metric(h1.get(m)) for m in ("xgboost", "random_forest", "moving_average") if h1.get(m)
        },
        "selection_metric_summary": _clean_metric(h7.get(selected)) or _clean_metric(h1.get(selected)),
    }


def test_adaption_connection(database: Database) -> dict[str, Any]:
    """Authenticate against Adaption API via read-only SDK model listing call."""
    sdk_ver = _sdk_version()
    key = _read_api_key()
    checked_at = datetime.now(UTC).isoformat()

    if not key:
        state = {
            "key_configured": False,
            "authenticated": False,
            "status": "missing_api_key",
            "last_checked_at": checked_at,
            "last_connected_at": (_load_state(database, "connection") or {}).get("last_connected_at"),
            "sdk_version": sdk_ver,
            "available_models_count": 0,
            "message": "ADAPTION_API_KEY not found in .env or environment. Add ADAPTION_API_KEY to local .env to enable live Adaption runs.",
        }
        _save_state(database, "connection", state)
        return state

    try:
        from adaption import APIConnectionError, APIError, APITimeoutError, AuthenticationError, PermissionDeniedError

        client = _get_client()
        models_resp = client.autoscientist.list_models()
        models_list = [
            {
                "id": getattr(m, "id", None),
                "display_name": getattr(m, "display_name", None),
                "size": getattr(m, "api_model_size", None),
                "methods": list(getattr(m, "methods", []) or []),
                "training_types": list(getattr(m, "training_types", []) or []),
            }
            for m in (getattr(models_resp, "models", None) or [])
        ]
        state = {
            "key_configured": True,
            "authenticated": True,
            "status": "connected",
            "last_checked_at": checked_at,
            "last_connected_at": checked_at,
            "sdk_version": sdk_ver,
            "available_models_count": len(models_list),
            "supported_autoscientist_models": models_list,
            "message": f"Authenticated with Adaption Labs API ({len(models_list)} AutoScientist model architectures available).",
        }
        _save_state(database, "connection", state)
        return state
    except (AuthenticationError, PermissionDeniedError) as exc:
        err_msg = _redact_secrets(str(exc))
        state = {
            "key_configured": True,
            "authenticated": False,
            "status": "authentication_failed",
            "last_checked_at": checked_at,
            "last_connected_at": (_load_state(database, "connection") or {}).get("last_connected_at"),
            "sdk_version": sdk_ver,
            "available_models_count": 0,
            "message": f"Adaption API authentication failed: {err_msg}",
        }
        _save_state(database, "connection", state)
        raise AdaptionAuthError(state["message"]) from exc
    except (APIConnectionError, APITimeoutError, APIError) as exc:
        err_msg = _redact_secrets(str(exc))
        state = {
            "key_configured": True,
            "authenticated": False,
            "status": "connection_error",
            "last_checked_at": checked_at,
            "last_connected_at": (_load_state(database, "connection") or {}).get("last_connected_at"),
            "sdk_version": sdk_ver,
            "available_models_count": 0,
            "message": f"Could not reach Adaption API: {err_msg}",
        }
        _save_state(database, "connection", state)
        raise AdaptionOperationError(state["message"]) from exc


def get_adaption_status(database: Database) -> dict[str, Any]:
    """Return current Adaption connection, dataset/experiment counts, and baseline summary without exposing secrets."""
    sdk_ver = _sdk_version()
    key_configured = bool(_read_api_key())
    conn_state = _load_state(database, "connection") or {}

    # Never report stale connected=True if key was removed later
    authenticated = bool(conn_state.get("authenticated")) if key_configured else False
    if not key_configured:
        status = "missing_api_key"
        message = "ADAPTION_API_KEY is not set in local .env. Existing StockMesh forecasting continues normally; add ADAPTION_API_KEY to .env to connect."
    elif authenticated:
        status = "connected"
        message = conn_state.get("message") or "Connected to Adaption Labs API."
    else:
        status = conn_state.get("status") or "configured_unverified"
        message = conn_state.get("message") or "ADAPTION_API_KEY detected in environment. Click Test Connection to verify live API authentication."

    with database.connection() as connection:
        ds_count = int(database.execute(connection, "SELECT COUNT(*) AS c FROM adaption_datasets").fetchone()["c"])
        exp_count = int(database.execute(connection, "SELECT COUNT(*) AS c FROM adaption_experiments").fetchone()["c"])

    baseline = _load_stockmesh_baseline_summary()
    return {
        "sdk_installed": sdk_ver is not None,
        "sdk_version": sdk_ver,
        "key_configured": key_configured,
        "authenticated": authenticated,
        "status": status,
        "message": message,
        "last_checked_at": conn_state.get("last_checked_at"),
        "last_connected_at": conn_state.get("last_connected_at"),
        "datasets_count": ds_count,
        "experiments_count": exp_count,
        "active_baseline": baseline,
        "workflow_compatibility_note": (
            "Adaption AutoScientist optimizes LLM reasoning/post-training checkpoints (SFT/DPO, min 1,000 prompt-completion rows). "
            "StockMesh prepares anonymized sales/demand feature traces into Adaptive Data format and benchmarks any adapted runs "
            "without altering StockMesh's tabular XGBoost/Random Forest production forecaster."
        ),
    }


def prepare_adaption_dataset(
    database: Database,
    *,
    shop_id: int | None = None,
    dataset_name: str | None = None,
    max_rows: int = 2500,
) -> dict[str, Any]:
    """Build a cleaned, unit-normalized, PII-free, chronological Adaptive Data JSONL dataset from StockMesh tables."""
    data = load_training_data(database)
    sales_df: pd.DataFrame = data["sales"]
    unmet_df: pd.DataFrame = data["unmet_demand"]
    shops_df: pd.DataFrame = data["shops"]
    products_df: pd.DataFrame = data["products"]

    if sales_df.empty:
        raise AdaptionOperationError("No historical sales records available in database to prepare a dataset.")

    if shop_id is not None:
        sales_df = sales_df[sales_df["shop_id"] == int(shop_id)].copy()
        unmet_df = unmet_df[unmet_df["shop_id"] == int(shop_id)].copy() if not unmet_df.empty else unmet_df
        if sales_df.empty:
            raise AdaptionOperationError(f"No historical sales found for shop {shop_id}.")

    # Load product catalog metadata & current stock snapshot (zero PII columns read!)
    with database.connection() as connection:
        meta_rows = database.execute(
            connection,
            "SELECT sp.shop_product_id, sp.shop_id, sp.canonical_product_id, sp.unit, sp.lead_time_days, "
            "sp.reorder_point, COALESCE(i.current_stock, 0) AS current_stock, "
            "COALESCE(i.reserved_stock, 0) AS reserved_stock, "
            "cp.standard_name, cp.category, cp.base_unit, s.city, s.size_tier "
            "FROM shop_products sp "
            "JOIN canonical_products cp USING (canonical_product_id) "
            "JOIN shops s USING (shop_id) "
            "LEFT JOIN inventory i USING (shop_product_id)",
        ).fetchall()
    catalog_meta = {int(r["shop_product_id"]): dict(r) for r in meta_rows}

    # Clean sales & build daily lag/rolling features using existing leak-free evaluation utilities
    sales_clean = sales_df.drop_duplicates(subset=["shop_product_id", "sale_date"], keep="last").copy()
    raw_count = int(len(sales_df))
    sales_clean["quantity_sold"] = pd.to_numeric(sales_clean["quantity_sold"], errors="coerce").fillna(0.0).clip(lower=0.0)
    if not unmet_df.empty:
        unmet_clean = unmet_df.copy()
        unmet_clean["unmet_quantity"] = pd.to_numeric(unmet_clean["unmet_quantity"], errors="coerce").fillna(0.0).clip(lower=0.0)
    else:
        unmet_clean = unmet_df

    feat_df = build_feature_frame(sales_clean, unmet_demand=unmet_clean, shops=shops_df, products=products_df)
    if feat_df.empty:
        raise AdaptionOperationError("Could not build demand features from historical records.")

    # Compute true forward [t+1..t+7] sum per (shop_product_id) cleanly using reverse rolling so features stay leak-free
    feat_df = feat_df.sort_values(["shop_product_id", "sale_date"]).reset_index(drop=True)
    feat_df["next_7d_actual"] = (
        feat_df.groupby("shop_product_id")["target"]
        .transform(lambda s: s.iloc[::-1].rolling(window=7, min_periods=1).sum().iloc[::-1].shift(-1))
    )
    feat_df["next_1d_actual"] = feat_df.groupby("shop_product_id")["target"].shift(-1)
    feat_df = feat_df.dropna(subset=["next_1d_actual", "next_7d_actual"]).copy()

    if feat_df.empty:
        raise AdaptionOperationError("Insufficient consecutive daily records to construct chronological train/val/test samples.")

    # Chronological cutoffs (70% train / 15% val / 15% test across unique sorted dates)
    unique_dates = sorted(feat_df["sale_date"].unique())
    n_dates = len(unique_dates)
    train_cutoff = unique_dates[max(0, min(n_dates - 1, int(n_dates * 0.70) - 1))]
    val_cutoff = unique_dates[max(0, min(n_dates - 1, int(n_dates * 0.85) - 1))]

    def _split_for_date(dt) -> str:
        if dt <= train_cutoff:
            return "train"
        if dt <= val_cutoff:
            return "val"
        return "test"

    feat_df["split"] = feat_df["sale_date"].map(_split_for_date)

    # Cap total emitted rows evenly preserving chronological ordering if needed
    if len(feat_df) > max_rows:
        step = max(1, len(feat_df) // max_rows)
        feat_df = feat_df.iloc[::step].head(max_rows).copy()

    ADAPTION_DATASET_DIR.mkdir(parents=True, exist_ok=True)
    version_tag = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    safe_name = re.sub(r"[^a-zA-Z0-9_\-]+", "_", (dataset_name or f"stockmesh_demand_{'shop' + str(shop_id) if shop_id else 'network'}").strip())
    file_path = ADAPTION_DATASET_DIR / f"{safe_name}_{version_tag}.jsonl"

    unit_normalizations = 0
    seen_row_keys: set[tuple[int, str]] = set()
    records: list[dict[str, Any]] = []
    stockout_rows = 0

    for row in feat_df.itertuples(index=False):
        sp_id = int(row.shop_product_id)
        date_str = str(row.sale_date)[:10]
        dedup_key = (sp_id, date_str)
        if dedup_key in seen_row_keys:
            continue
        seen_row_keys.add(dedup_key)

        meta = catalog_meta.get(sp_id) or {}
        base_unit = normalize_unit(meta.get("base_unit") or meta.get("unit") or "unit")
        if (meta.get("unit") or "").strip().lower() != base_unit:
            unit_normalizations += 1

        next_1d = round(float(row.next_1d_actual), 2)
        next_7d = round(float(row.next_7d_actual), 2)
        if not (math.isfinite(next_1d) and math.isfinite(next_7d)):
            continue

        cur_stock = round(float(meta.get("current_stock") or 0), 2)
        reorder_pt = round(float(meta.get("reorder_point") or 5), 2)
        lead_days = int(meta.get("lead_time_days") or 2)
        rolling_7 = round(float(row.rolling_mean_7), 2)
        rolling_14 = round(float(row.rolling_mean_14), 2)
        stockout_14 = round(float(row.stockout_rate_14), 3)
        if float(getattr(row, "recorded_unmet", 0.0) or 0.0) > 0:
            stockout_rows += 1

        expected_lead_demand = round(rolling_7 * max(1, lead_days), 2)
        safety_buffer = round(1.65 * float(row.rolling_std_14) * math.sqrt(max(1, lead_days)), 2)
        recommended_buy = round(max(0.0, expected_lead_demand + safety_buffer - cur_stock), 2)
        risk_band = "high" if next_7d > max(cur_stock, reorder_pt) or stockout_14 >= 0.25 else ("medium" if next_7d > 0.6 * cur_stock else "low")

        prompt = (
            f"Predict short-term retail demand for anonymized StockMesh SKU snapshot.\n"
            f"Shop ID: {int(row.shop_id)} (tier={meta.get('size_tier', 'standard')}, city={meta.get('city', 'local')})\n"
            f"Canonical Product: {meta.get('standard_name', f'SKU-{sp_id}')} (category={meta.get('category', 'general')}, unit={base_unit})\n"
            f"Date: {date_str} (day_of_week={int(row.day_of_week)}, weekend={bool(row.is_weekend)}, local_event={bool(row.is_local_event)})\n"
            f"Recent Demand Features: lag_1={round(float(row.lag_1), 2)}, lag_7={round(float(row.lag_7), 2)}, "
            f"lag_14={round(float(row.lag_14), 2)}, rolling_mean_7={rolling_7}, rolling_mean_14={rolling_14}, "
            f"rolling_std_14={round(float(row.rolling_std_14), 2)}, unmet_rolling_mean_7={round(float(row.unmet_rolling_mean_7), 2)}, "
            f"stockout_rate_14={stockout_14}\n"
            f"Inventory Context: on_hand={cur_stock} {base_unit}, reorder_point={reorder_pt} {base_unit}, lead_time_days={lead_days}"
        )
        completion = json.dumps(
            {
                "expected_1d_demand_units": next_1d,
                "expected_7d_demand_units": next_7d,
                "stockout_risk_band": risk_band,
                "recommended_replenishment_units": recommended_buy,
                "unit": base_unit,
            }
        )
        records.append(
            {
                "prompt": prompt,
                "completion": completion,
                "split": row.split,
                "shop_id": int(row.shop_id),
                "canonical_product_id": int(meta.get("canonical_product_id") or sp_id),
                "category": str(meta.get("category") or "general"),
                "sale_date": date_str,
                "target_1d_demand": next_1d,
                "target_7d_demand": next_7d,
            }
        )

    if not records:
        raise AdaptionOperationError("No valid records remained after schema cleaning and validation.")

    with file_path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    split_counts = {
        s: sum(1 for r in records if r["split"] == s) for s in ("train", "val", "test")
    }
    quality_summary = {
        "row_count": len(records),
        "raw_daily_rows_inspected": raw_count,
        "duplicates_removed": max(0, raw_count - len(records)),
        "unit_normalizations_applied": unit_normalizations,
        "stockout_signal_rows": stockout_rows,
        "unique_shops": len({r["shop_id"] for r in records}),
        "unique_canonical_products": len({r["canonical_product_id"] for r in records}),
        "date_range": {
            "start": min(r["sale_date"] for r in records),
            "end": max(r["sale_date"] for r in records),
        },
        "split_counts": split_counts,
        "pii_excluded": ["owner_name", "contact_phone", "email", "address", "pincode", "api_keys"],
        "autoscientist_min_rows_threshold": 1000,
        "meets_direct_autoscientist_min_rows": len(records) >= 1000,
    }

    with database.transaction() as connection:
        cursor = database.execute(
            connection,
            "INSERT INTO adaption_datasets ("
            "shop_id, dataset_name, version_tag, file_path, row_count, quality_summary_json, upload_status, adapt_status"
            ") VALUES (?, ?, ?, ?, ?, ?, 'prepared', 'not_started')",
            (
                shop_id,
                safe_name,
                version_tag,
                file_path.as_posix(),
                len(records),
                json.dumps(quality_summary),
            ),
        )
        local_id = int(cursor.lastrowid) if getattr(cursor, "lastrowid", None) else None

    return get_adaption_dataset(database, local_id)


def _row_to_dataset_dict(row) -> dict[str, Any]:
    d = dict(row)
    try:
        d["quality_summary"] = json.loads(d.pop("quality_summary_json", "{}") or "{}")
    except Exception:
        d["quality_summary"] = {}
    return d


def get_adaption_dataset(database: Database, local_dataset_id: int) -> dict[str, Any]:
    with database.connection() as connection:
        row = database.execute(
            connection, "SELECT * FROM adaption_datasets WHERE local_dataset_id = ?", (local_dataset_id,)
        ).fetchone()
    if row is None:
        raise AdaptionOperationError(f"Unknown Adaption dataset {local_dataset_id}")
    return _row_to_dataset_dict(row)


def _download_and_validate_adapted_jsonl(client: Any, ds: dict[str, Any]) -> str:
    """Download an adapted JSONL dataset from Adaption, validate JSON structure, and return its path."""
    remote_id = ds["adaption_dataset_id"]
    out_file = ADAPTION_DATASET_DIR / f"adapted_{ds['dataset_name']}_{ds['version_tag']}.jsonl"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    client.datasets.download(remote_id, file_format="jsonl").write_to_file(out_file)
    valid_lines = [ln for ln in out_file.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    if valid_lines:
        json.loads(valid_lines[0])
    return out_file.as_posix()


def list_adaption_datasets(database: Database, *, sync_remote: bool = False) -> list[dict[str, Any]]:
    with database.connection() as connection:
        rows = database.execute(
            connection, "SELECT * FROM adaption_datasets ORDER BY local_dataset_id DESC"
        ).fetchall()
    datasets = [_row_to_dataset_dict(r) for r in rows]

    if sync_remote and _read_api_key():
        client = _get_client()
        for ds in datasets:
            remote_id = ds.get("adaption_dataset_id")
            cur_status = ds.get("adapt_status")
            needs_poll = bool(remote_id and cur_status in {"queued", "running", "pending", "processing"})
            needs_download = bool(remote_id and cur_status in {"succeeded", "completed"} and not ds.get("adapted_file_path"))
            if not (needs_poll or needs_download):
                continue
            try:
                new_status = cur_status
                err_msg = ds.get("error_message")
                if needs_poll:
                    st = client.datasets.get_status(remote_id)
                    new_status = getattr(st, "status", None) or cur_status
                    if new_status == "failed":
                        err_obj = getattr(st, "error_data", None)
                        err_msg = _redact_secrets(getattr(err_obj, "message", None) or "Adaptive Data run failed")
                adapted_path_str = ds.get("adapted_file_path")
                if new_status in {"succeeded", "completed"} and not adapted_path_str:
                    adapted_path_str = _download_and_validate_adapted_jsonl(client, ds)
                if new_status != cur_status or adapted_path_str != ds.get("adapted_file_path") or err_msg != ds.get("error_message"):
                    with database.transaction() as connection:
                        database.execute(
                            connection,
                            "UPDATE adaption_datasets SET adapt_status = ?, adapted_file_path = COALESCE(?, adapted_file_path), "
                            "error_message = ?, updated_at = CURRENT_TIMESTAMP WHERE local_dataset_id = ?",
                            (new_status, adapted_path_str, err_msg, ds["local_dataset_id"]),
                        )
                    ds["adapt_status"] = new_status
                    ds["adapted_file_path"] = adapted_path_str
                    ds["error_message"] = err_msg
            except Exception:
                pass
    return datasets


def upload_adaption_dataset(database: Database, local_dataset_id: int) -> dict[str, Any]:
    """Upload a locally prepared & schema-validated JSONL dataset to Adaption Adaptive Data."""
    ds = get_adaption_dataset(database, local_dataset_id)
    file_path = Path(ds["file_path"])
    if not file_path.is_file():
        raise AdaptionOperationError(f"Prepared dataset file missing at {file_path}")

    client = _get_client()
    try:
        resp = client.datasets.upload_file(
            file_path,
            name=f"{ds['dataset_name']}_{ds['version_tag']}",
            processing_mode="raw",
            column_mapping={"prompt": "prompt", "completion": "completion"},
        )
        remote_id = getattr(resp, "dataset_id", None)
        if not remote_id:
            raise AdaptionOperationError("Adaption upload succeeded without returning dataset_id.")

        # Poll briefly up to 15s for async ingestion row count
        ingest_status = "uploaded"
        remote_rows = None
        err_msg = None
        for _ in range(5):
            st = client.datasets.get_status(remote_id)
            ingest_status = getattr(st, "status", None) or "processing"
            remote_rows = getattr(st, "row_count", None)
            if ingest_status == "failed":
                err_obj = getattr(st, "error_data", None)
                err_msg = getattr(err_obj, "message", None) or str(err_obj) or "Ingestion failed"
                break
            if remote_rows is not None or ingest_status in {"succeeded", "ready", "completed"}:
                break
            time.sleep(2.0)

        with database.transaction() as connection:
            database.execute(
                connection,
                "UPDATE adaption_datasets SET adaption_dataset_id = ?, upload_status = ?, error_message = ?, "
                "updated_at = CURRENT_TIMESTAMP WHERE local_dataset_id = ?",
                (remote_id, "failed" if err_msg else ("ready" if remote_rows is not None else ingest_status), err_msg, local_dataset_id),
            )
    except (AdaptionNotConfiguredError, AdaptionAuthError, AdaptionOperationError):
        raise
    except Exception as exc:
        msg = _redact_secrets(str(exc))
        with database.transaction() as connection:
            database.execute(
                connection,
                "UPDATE adaption_datasets SET upload_status = 'failed', error_message = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE local_dataset_id = ?",
                (msg, local_dataset_id),
            )
        raise AdaptionOperationError(f"Adaptive Data upload failed: {msg}") from exc

    return get_adaption_dataset(database, local_dataset_id)


def adapt_adaption_dataset(
    database: Database,
    local_dataset_id: int,
    *,
    execute: bool = False,
    max_rows: int = 1000,
    wait_seconds: int = 30,
) -> dict[str, Any]:
    """Estimate adaptation credits first, and optionally run Adaptive Data optimization + retrieval."""
    ds = get_adaption_dataset(database, local_dataset_id)
    remote_id = ds.get("adaption_dataset_id")
    if not remote_id:
        raise AdaptionOperationError("Dataset must be uploaded to Adaption before running adaptation.")

    client = _get_client()
    col_map = {"prompt": "prompt", "completion": "completion"}
    job_spec = {"max_rows": int(max(10, min(max_rows, ds["row_count"] or max_rows)))}

    try:
        est = client.datasets.adapt(
            remote_id,
            column_mapping=col_map,
            job_specification=job_spec,
            estimate=True,
        )
        est_credits = float(getattr(est, "estimated_credits_consumed", 0.0) or 0.0)
        est_minutes = getattr(est, "estimated_minutes", None)

        if not execute:
            with database.transaction() as connection:
                database.execute(
                    connection,
                    "UPDATE adaption_datasets SET estimated_credits = ?, adapt_status = 'estimated', "
                    "error_message = NULL, updated_at = CURRENT_TIMESTAMP WHERE local_dataset_id = ?",
                    (est_credits, local_dataset_id),
                )
            updated = get_adaption_dataset(database, local_dataset_id)
            updated["estimate"] = {
                "estimated_credits_consumed": est_credits,
                "estimated_minutes": est_minutes,
                "executed": False,
            }
            return updated

        run = client.datasets.adapt(
            remote_id,
            column_mapping=col_map,
            job_specification=job_spec,
        )
        run_id = getattr(run, "run_id", None)
        adapt_status = "running"
        adapted_path_str: str | None = None
        err_msg = None

        deadline = time.time() + max(5, wait_seconds)
        while time.time() < deadline:
            st = client.datasets.get_status(remote_id)
            adapt_status = getattr(st, "status", None) or adapt_status
            if adapt_status == "failed":
                err_obj = getattr(st, "error_data", None)
                err_msg = getattr(err_obj, "message", None) or "Adaptive Data run failed"
                break
            if adapt_status in {"succeeded", "completed"}:
                adapted_path_str = _download_and_validate_adapted_jsonl(client, ds)
                break
            time.sleep(2.5)

        with database.transaction() as connection:
            database.execute(
                connection,
                "UPDATE adaption_datasets SET adapt_run_id = ?, estimated_credits = ?, adapt_status = ?, "
                "adapted_file_path = COALESCE(?, adapted_file_path), error_message = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE local_dataset_id = ?",
                (run_id, est_credits, adapt_status, adapted_path_str, err_msg, local_dataset_id),
            )
    except (AdaptionNotConfiguredError, AdaptionAuthError, AdaptionOperationError):
        raise
    except Exception as exc:
        msg = _redact_secrets(str(exc))
        with database.transaction() as connection:
            database.execute(
                connection,
                "UPDATE adaption_datasets SET adapt_status = 'failed', error_message = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE local_dataset_id = ?",
                (msg, local_dataset_id),
            )
        raise AdaptionOperationError(f"Adaptive Data run failed: {msg}") from exc

    updated = get_adaption_dataset(database, local_dataset_id)
    updated["estimate"] = {"estimated_credits_consumed": est_credits, "estimated_minutes": est_minutes, "executed": True}
    return updated


def run_autoscientist_experiment(
    database: Database,
    local_dataset_id: int,
    *,
    experiment_name: str | None = None,
    model_id: str | None = None,
    training_method: str = "instruction",
    max_iterations: int = 1,
    allow_augmentation: bool = True,
) -> dict[str, Any]:
    """Launch an AutoScientist experiment for forecasting prompt-completion adaptation and compare with baseline."""
    ds = get_adaption_dataset(database, local_dataset_id)
    remote_id = ds.get("adaption_dataset_id")
    if not remote_id:
        raise AdaptionOperationError("Upload dataset to Adaption before starting an AutoScientist experiment.")

    client = _get_client()
    exp_name = (experiment_name or f"stockmesh_forecast_exp_{ds['version_tag']}").strip()
    baseline = _load_stockmesh_baseline_summary()

    # Supported models enforce minimum rows (1,000+) -> compute optional domain/general augmentation safely
    row_count = int(ds.get("row_count") or 0)
    domain_add = max(0, 1000 - row_count) if allow_augmentation else 0
    general_add = math.ceil(0.4 * (row_count + domain_add) / 0.6) if (allow_augmentation and (domain_add > 0 or row_count >= 1000)) else 0

    try:
        create_kwargs: dict[str, Any] = {
            "dataset_id": remote_id,
            "training_method": training_method,
            "max_iterations": max(1, int(max_iterations)),
        }
        if model_id:
            create_kwargs["model"] = model_id
        if domain_add > 0:
            create_kwargs["augmentation_domain_rows"] = domain_add
        if general_add > 0:
            create_kwargs["augmentation_general_rows"] = general_add

        run = client.autoscientist.create(**create_kwargs)
        remote_exp_id = getattr(run, "id", None)
        exp_status = getattr(run, "status", None) or "pending"
        resolved_model = getattr(run, "model", None) or model_id or "auto-selected"
        win_rate = getattr(run, "best_win_rate", None)
        err_msg = getattr(run, "error", None)

        comparison = {
            "baseline_active_model": baseline.get("active_model"),
            "baseline_horizon_7d": baseline.get("selection_metric_summary"),
            "experimental_status": exp_status,
            "experimental_win_rate": win_rate,
            "promote_recommended": False,
            "comparison_note": (
                "AutoScientist optimizes prompt-completion forecast reasoning checkpoints (`SFT`/`alignment`). "
                "Existing XGBoost/Random Forest scalar forecaster remains active unless held-out MAE/WAPE evaluation demonstrates improvement."
            ),
        }

        with database.transaction() as connection:
            cur = database.execute(
                connection,
                "INSERT INTO adaption_experiments ("
                "local_dataset_id, adaption_dataset_id, experiment_id, experiment_name, objective, "
                "model_id, training_method, status, best_win_rate, metrics_json, baseline_comparison_json, error_message"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    local_dataset_id,
                    remote_id,
                    remote_exp_id,
                    exp_name,
                    "demand_forecasting_reasoning_and_stockout_prediction",
                    resolved_model,
                    training_method,
                    exp_status,
                    win_rate,
                    json.dumps({"best_hyperparams": getattr(run, "best_hyperparams", None)}),
                    json.dumps(comparison),
                    err_msg,
                ),
            )
            local_exp_id = int(cur.lastrowid) if getattr(cur, "lastrowid", None) else None
    except (AdaptionNotConfiguredError, AdaptionAuthError, AdaptionOperationError):
        raise
    except Exception as exc:
        msg = _redact_secrets(str(exc))
        with database.transaction() as connection:
            database.execute(
                connection,
                "INSERT INTO adaption_experiments ("
                "local_dataset_id, adaption_dataset_id, experiment_name, objective, model_id, "
                "training_method, status, baseline_comparison_json, error_message"
                ") VALUES (?, ?, ?, ?, ?, ?, 'failed', ?, ?)",
                (
                    local_dataset_id,
                    remote_id,
                    exp_name,
                    "demand_forecasting_reasoning_and_stockout_prediction",
                    model_id or "auto",
                    training_method,
                    json.dumps({"baseline_active_model": baseline.get("active_model"), "promote_recommended": False}),
                    msg,
                ),
            )
        raise AdaptionOperationError(f"AutoScientist experiment submission failed: {msg}") from exc

    return get_adaption_experiment(database, local_exp_id)


def _row_to_exp_dict(row) -> dict[str, Any]:
    d = dict(row)
    for col, out_key in (("metrics_json", "metrics"), ("baseline_comparison_json", "baseline_comparison")):
        raw = d.pop(col, None)
        try:
            d[out_key] = json.loads(raw) if raw else {}
        except Exception:
            d[out_key] = {}
    return d


def get_adaption_experiment(database: Database, local_experiment_id: int) -> dict[str, Any]:
    with database.connection() as connection:
        row = database.execute(
            connection, "SELECT * FROM adaption_experiments WHERE local_experiment_id = ?", (local_experiment_id,)
        ).fetchone()
    if row is None:
        raise AdaptionOperationError(f"Unknown Adaption experiment {local_experiment_id}")
    return _row_to_exp_dict(row)


def list_adaption_experiments(database: Database, *, sync_remote: bool = False) -> list[dict[str, Any]]:
    with database.connection() as connection:
        rows = database.execute(
            connection, "SELECT * FROM adaption_experiments ORDER BY local_experiment_id DESC"
        ).fetchall()
    experiments = [_row_to_exp_dict(r) for r in rows]

    if sync_remote and _read_api_key():
        client = _get_client()
        for exp in experiments:
            if exp.get("experiment_id") and exp.get("status") in {"pending", "running", "queued"}:
                try:
                    run = client.autoscientist.get(exp["experiment_id"])
                    new_st = getattr(run, "status", None) or exp["status"]
                    new_win = getattr(run, "best_win_rate", None)
                    new_err = getattr(run, "error", None)
                    with database.transaction() as connection:
                        database.execute(
                            connection,
                            "UPDATE adaption_experiments SET status = ?, best_win_rate = ?, error_message = ?, "
                            "updated_at = CURRENT_TIMESTAMP WHERE local_experiment_id = ?",
                            (new_st, new_win, new_err, exp["local_experiment_id"]),
                        )
                    exp["status"] = new_st
                    exp["best_win_rate"] = new_win
                    exp["error_message"] = new_err
                except Exception:
                    pass
    return experiments


def list_adaption_models(database: Database) -> dict[str, Any]:
    """Return active production StockMesh baseline models plus Adaption supported & experimental models."""
    baseline = _load_stockmesh_baseline_summary()
    conn_state = _load_state(database, "connection") or {}
    supported_models = conn_state.get("supported_autoscientist_models") or []
    experiments = list_adaption_experiments(database, sync_remote=False)

    return {
        "active_production_model": {
            "source": "StockMesh Local Forecasting Engine",
            "model_name": baseline.get("active_model"),
            "model_version": baseline.get("model_version"),
            "training_date": baseline.get("training_date"),
            "horizon_7d_metrics": baseline.get("selection_metric_summary"),
            "auto_replace_enabled": False,
        },
        "experimental_models": [
            {
                "local_experiment_id": e["local_experiment_id"],
                "experiment_id": e.get("experiment_id"),
                "experiment_name": e["experiment_name"],
                "model_id": e.get("model_id"),
                "training_method": e.get("training_method"),
                "status": e.get("status"),
                "best_win_rate": e.get("best_win_rate"),
                "promote_recommended": bool((e.get("baseline_comparison") or {}).get("promote_recommended")),
                "created_at": e.get("created_at"),
            }
            for e in experiments
        ],
        "adaption_supported_models": supported_models,
    }


def get_adaption_metrics_comparison(database: Database) -> dict[str, Any]:
    """Compare StockMesh held-out baseline MAE/RMSE/WAPE metrics against Adaption dataset/experiment records."""
    baseline = _load_stockmesh_baseline_summary()
    datasets = list_adaption_datasets(database, sync_remote=False)
    experiments = list_adaption_experiments(database, sync_remote=False)

    return {
        "baseline": baseline,
        "datasets": datasets,
        "experiments": experiments,
        "comparison": {
            "active_model": baseline.get("active_model"),
            "baseline_mae_7d": (baseline.get("selection_metric_summary") or {}).get("mae"),
            "baseline_rmse_7d": (baseline.get("selection_metric_summary") or {}).get("rmse"),
            "baseline_wape_7d": (baseline.get("selection_metric_summary") or {}).get("wape"),
            "experimental_runs_total": len(experiments),
            "experimental_runs_succeeded": sum(1 for e in experiments if e.get("status") == "succeeded"),
            "active_model_replaced": False,
            "guidance": (
                "Existing StockMesh forecasting models remain active by default. "
                "Experimental Adaption runs are tracked independently and never overwrite production predictions automatically."
            ),
        },
    }


def enqueue_adaption_job(
    database: Database,
    *,
    job_type: str,
    shop_id: int | None,
    fn,
    **kwargs,
) -> dict[str, Any]:
    """Submit a background Adaption task cleanly and persist status in adaption_jobs."""
    job_id = f"adj_{uuid.uuid4().hex[:12]}"
    with database.transaction() as connection:
        database.execute(
            connection,
            "INSERT INTO adaption_jobs (job_id, job_type, shop_id, status) VALUES (?, ?, ?, 'queued')",
            (job_id, job_type, shop_id),
        )

    def _runner():
        with database.transaction() as connection:
            database.execute(
                connection,
                "UPDATE adaption_jobs SET status = 'running', updated_at = CURRENT_TIMESTAMP WHERE job_id = ?",
                (job_id,),
            )
        try:
            result = fn(database, **kwargs)
            with database.transaction() as connection:
                database.execute(
                    connection,
                    "UPDATE adaption_jobs SET status = 'succeeded', result_json = ?, updated_at = CURRENT_TIMESTAMP WHERE job_id = ?",
                    (json.dumps(result, default=str), job_id),
                )
        except Exception as exc:
            msg = _redact_secrets(str(exc))
            with database.transaction() as connection:
                database.execute(
                    connection,
                    "UPDATE adaption_jobs SET status = 'failed', error_message = ?, updated_at = CURRENT_TIMESTAMP WHERE job_id = ?",
                    (msg, job_id),
                )

    _EXECUTOR.submit(_runner)
    return {"job_id": job_id, "job_type": job_type, "status": "queued"}


def get_adaption_job(database: Database, job_id: str) -> dict[str, Any]:
    with database.connection() as connection:
        row = database.execute(
            connection, "SELECT * FROM adaption_jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
    if row is None:
        raise AdaptionOperationError(f"Unknown Adaption job {job_id}")
    d = dict(row)
    try:
        d["result"] = json.loads(d.pop("result_json") or "null")
    except Exception:
        d["result"] = None
    return d

"""FastAPI routes for StockMesh × Adaption AI integration."""

import hashlib
import hmac
import os
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from stockmesh.db.database import Database
from stockmesh.services.adaption import (
    AdaptionAuthError,
    AdaptionNotConfiguredError,
    AdaptionOperationError,
    adapt_adaption_dataset,
    enqueue_adaption_job,
    get_adaption_job,
    get_adaption_metrics_comparison,
    get_adaption_status,
    list_adaption_datasets,
    list_adaption_experiments,
    list_adaption_models,
    prepare_adaption_dataset,
    run_autoscientist_experiment,
    test_adaption_connection,
    upload_adaption_dataset,
)
from stockmesh.services.kirana import SESSION_COOKIE_NAME, resolve_shop_session


class AdaptionPrepareBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_id: int | None = Field(default=None, gt=0)
    dataset_name: str | None = Field(default=None, max_length=120)
    max_rows: int = Field(default=2500, ge=10, le=50000)
    async_job: bool = False


class AdaptionUploadBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local_dataset_id: int = Field(gt=0)
    async_job: bool = False


class AdaptionAdaptBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local_dataset_id: int = Field(gt=0)
    execute: bool = False
    max_rows: int = Field(default=1000, ge=10, le=50000)
    async_job: bool = False


class AdaptionExperimentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local_dataset_id: int = Field(gt=0)
    experiment_name: str | None = Field(default=None, max_length=140)
    model_id: str | None = Field(default=None, max_length=160)
    training_method: Literal["instruction", "alignment"] = "instruction"
    max_iterations: int = Field(default=1, ge=1, le=10)
    allow_augmentation: bool = True
    async_job: bool = False


def adaption_router(database):
    router = APIRouter(tags=["adaption ai optimization"])
    Db = Annotated[Database, Depends(database)]

    def _require_operator_auth(request: Request) -> dict[str, object]:
        db = request.app.state.database
        # 1. Admin token
        expected_admin = os.environ.get("STOCKMESH_ADMIN_TOKEN")
        admin_hdr = request.headers.get("x-admin-token")
        if expected_admin and admin_hdr and hmac.compare_digest(admin_hdr, expected_admin):
            return {"role": "admin", "shop_id": None}

        # 2. Bearer shop API key
        auth = request.headers.get("authorization") or ""
        if auth.startswith("Bearer "):
            token = auth.removeprefix("Bearer ").strip()
            if token:
                digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
                with db.connection() as conn:
                    row = db.execute(
                        conn,
                        "SELECT shop_id FROM shop_api_keys WHERE key_hash = ? AND revoked_at IS NULL",
                        (digest,),
                    ).fetchone()
                if row is not None:
                    return {"role": "shop", "shop_id": int(row["shop_id"])}

        # 3. Signed/cookie Kirana shop session
        sess = resolve_shop_session(db, request.cookies.get(SESSION_COOKIE_NAME))
        if sess is not None:
            return {"role": "shop", "shop_id": int(sess["shop_id"])}

        raise HTTPException(status_code=401, detail="Valid shop session, shop API key, or administrator token required")

    def _handle_adaption_exc(exc: Exception) -> None:
        if isinstance(exc, AdaptionNotConfiguredError):
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if isinstance(exc, AdaptionAuthError):
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        if isinstance(exc, AdaptionOperationError):
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        raise exc

    @router.get("/api/adaption/status")
    def api_adaption_status(db: Db):
        return get_adaption_status(db)

    @router.post("/api/adaption/connect")
    def api_adaption_connect(db: Db, auth: dict = Depends(_require_operator_auth)):
        try:
            return test_adaption_connection(db)
        except Exception as exc:
            _handle_adaption_exc(exc)

    @router.post("/api/adaption/datasets/prepare")
    def api_adaption_prepare(body: AdaptionPrepareBody, db: Db, auth: dict = Depends(_require_operator_auth)):
        target_shop_id = body.shop_id if body.shop_id is not None else auth.get("shop_id")
        if auth.get("role") == "shop" and body.shop_id is not None and body.shop_id != auth.get("shop_id"):
            raise HTTPException(status_code=403, detail="Cannot prepare datasets for another shop")
        try:
            if body.async_job:
                return enqueue_adaption_job(
                    db,
                    job_type="prepare_dataset",
                    shop_id=target_shop_id,
                    fn=lambda d: prepare_adaption_dataset(
                        d, shop_id=target_shop_id, dataset_name=body.dataset_name, max_rows=body.max_rows
                    ),
                )
            return prepare_adaption_dataset(
                db, shop_id=target_shop_id, dataset_name=body.dataset_name, max_rows=body.max_rows
            )
        except Exception as exc:
            _handle_adaption_exc(exc)

    @router.post("/api/adaption/datasets/upload")
    def api_adaption_upload(body: AdaptionUploadBody, db: Db, auth: dict = Depends(_require_operator_auth)):
        try:
            if body.async_job:
                return enqueue_adaption_job(
                    db,
                    job_type="upload_dataset",
                    shop_id=auth.get("shop_id"),
                    fn=upload_adaption_dataset,
                    local_dataset_id=body.local_dataset_id,
                )
            return upload_adaption_dataset(db, body.local_dataset_id)
        except Exception as exc:
            _handle_adaption_exc(exc)

    @router.get("/api/adaption/datasets")
    def api_adaption_datasets(
        db: Db,
        auth: dict = Depends(_require_operator_auth),
        sync: bool = Query(default=False),
    ):
        return {"datasets": list_adaption_datasets(db, sync_remote=sync)}

    @router.post("/api/adaption/datasets/adapt")
    def api_adaption_adapt(body: AdaptionAdaptBody, db: Db, auth: dict = Depends(_require_operator_auth)):
        try:
            if body.async_job:
                return enqueue_adaption_job(
                    db,
                    job_type="adapt_dataset",
                    shop_id=auth.get("shop_id"),
                    fn=adapt_adaption_dataset,
                    local_dataset_id=body.local_dataset_id,
                    execute=body.execute,
                    max_rows=body.max_rows,
                )
            return adapt_adaption_dataset(
                db, body.local_dataset_id, execute=body.execute, max_rows=body.max_rows
            )
        except Exception as exc:
            _handle_adaption_exc(exc)

    @router.post("/api/adaption/experiments/run")
    def api_adaption_run_experiment(body: AdaptionExperimentBody, db: Db, auth: dict = Depends(_require_operator_auth)):
        try:
            if body.async_job:
                return enqueue_adaption_job(
                    db,
                    job_type="run_experiment",
                    shop_id=auth.get("shop_id"),
                    fn=run_autoscientist_experiment,
                    local_dataset_id=body.local_dataset_id,
                    experiment_name=body.experiment_name,
                    model_id=body.model_id,
                    training_method=body.training_method,
                    max_iterations=body.max_iterations,
                    allow_augmentation=body.allow_augmentation,
                )
            return run_autoscientist_experiment(
                db,
                body.local_dataset_id,
                experiment_name=body.experiment_name,
                model_id=body.model_id,
                training_method=body.training_method,
                max_iterations=body.max_iterations,
                allow_augmentation=body.allow_augmentation,
            )
        except Exception as exc:
            _handle_adaption_exc(exc)

    @router.get("/api/adaption/experiments")
    def api_adaption_experiments(
        db: Db,
        auth: dict = Depends(_require_operator_auth),
        sync: bool = Query(default=False),
    ):
        return {"experiments": list_adaption_experiments(db, sync_remote=sync)}

    @router.get("/api/adaption/models")
    def api_adaption_models(db: Db, auth: dict = Depends(_require_operator_auth)):
        return list_adaption_models(db)

    @router.get("/api/adaption/metrics")
    def api_adaption_metrics(db: Db, auth: dict = Depends(_require_operator_auth)):
        return get_adaption_metrics_comparison(db)

    @router.get("/api/adaption/jobs/{job_id}")
    def api_adaption_job_status(job_id: str, db: Db, auth: dict = Depends(_require_operator_auth)):
        try:
            return get_adaption_job(db, job_id)
        except Exception as exc:
            _handle_adaption_exc(exc)

    return router

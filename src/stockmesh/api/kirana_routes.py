from datetime import date
from decimal import Decimal
import hashlib
import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from stockmesh.db.database import Database
from stockmesh.services.execution_store import ExecutionConflict
from stockmesh.services.inventory import InventoryNotFound
from stockmesh.services.kirana import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_DAYS,
    create_shop_session,
    get_kirana_analytics,
    get_kirana_finances,
    get_kirana_inventory,
    get_kirana_order_detail,
    get_kirana_overview,
    get_kirana_predictions,
    get_kirana_product_detail,
    resolve_shop_session,
    revoke_shop_session,
    update_shop_profile,
)
from stockmesh.services.kirana_extensions import (
    add_kirana_product,
    bulk_update_kirana_inventory,
    delete_kirana_product,
    get_sample_catalog,
    import_kirana_inventory_csv,
    list_kirana_suppliers,
    parse_catalog_csv_bytes,
    register_new_shop,
    update_kirana_product,
    upsert_kirana_supplier,
)
from stockmesh.services.kirana_procurement import (
    create_kirana_purchase_order,
    get_kirana_procurement_full,
    update_kirana_purchase_order_status,
)
from stockmesh.services.kirana_redistribution import (
    get_kirana_opportunities,
    reject_kirana_opportunity,
)
from stockmesh.services.kirana_routing import (
    confirm_kirana_route_plan,
    dispatch_kirana_route_plan,
    generate_kirana_route_plan,
    get_kirana_transport_v2,
    list_kirana_vehicles,
    simulate_kirana_route_plan,
    upsert_kirana_vehicle,
)
from stockmesh.services.kirana_extensions import geocode_shop_address
from stockmesh.services.inventory import InventoryNotFound
from stockmesh.services.smartscan import (
    SmartScanConflictError,
    SmartScanValidationError,
    analyze_product_scan,
    classify_smartscan_product,
    confirm_smartscan_product,
    detect_smartscan_objects,
    extract_smartscan_ocr,
    get_smartscan_status,
    recognize_smartscan_barcode,
    save_smartscan_feedback,
)
from stockmesh.services.kirana_transfers import (
    confirm_kirana_delivery_v2,
    create_kirana_nearby_request_v2,
    donor_or_shop_order_action,
    get_kirana_nearby_v2,
    get_kirana_orders_v2,
    record_kirana_payment_v2,
)


class SessionLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_id: int = Field(gt=0)
    api_key: str = Field(min_length=1, max_length=256)
    owner_name: str | None = Field(default=None, max_length=120)
    contact_phone: str | None = Field(default=None, max_length=40)


class RegisterProductInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_name: str = Field(min_length=1, max_length=200)
    category: str = Field(default="general", max_length=80)
    brand: str | None = Field(default=None, max_length=80)
    variant: str | None = Field(default=None, max_length=80)
    unit: str = Field(default="packet", max_length=32)
    package_size: float | None = Field(default=None, gt=0)
    package_unit: str | None = Field(default=None, max_length=24)
    barcode: str | None = Field(default=None, max_length=64)
    opening_stock: float = Field(default=0, ge=0)
    purchase_price: float = Field(default=0, ge=0)
    selling_price: float = Field(default=0, ge=0)
    reorder_point: float = Field(default=5, ge=0)
    lead_time_days: int = Field(default=2, ge=0, le=30)
    expiry_date: str | None = Field(default=None, max_length=20)


class ShopRegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner_name: str = Field(min_length=1, max_length=120)
    contact_phone: str = Field(min_length=6, max_length=40)
    email: str | None = Field(default=None, max_length=160)
    shop_name: str = Field(min_length=1, max_length=160)
    address: str | None = Field(default=None, max_length=280)
    city: str = Field(min_length=1, max_length=100)
    state: str | None = Field(default=None, max_length=100)
    pincode: str | None = Field(default=None, max_length=20)
    category: str = Field(default="General Kirana", max_length=80)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    setup_mode: Literal["manual", "csv", "sample"] = "sample"
    products: list[RegisterProductInput] = Field(default_factory=list, max_length=200)


class ProfileUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    city: str | None = Field(default=None, min_length=1, max_length=80)
    state: str | None = Field(default=None, max_length=100)
    pincode: str | None = Field(default=None, max_length=20)
    address: str | None = Field(default=None, max_length=280)
    category: str | None = Field(default=None, max_length=80)
    owner_name: str | None = Field(default=None, max_length=120)
    contact_phone: str | None = Field(default=None, max_length=40)
    email: str | None = Field(default=None, max_length=160)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)


class ProductUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_name: str | None = Field(default=None, min_length=1, max_length=200)
    unit: str | None = Field(default=None, max_length=32)
    reorder_point: float | None = Field(default=None, ge=0)
    selling_price: float | None = Field(default=None, ge=0)
    purchase_price: float | None = Field(default=None, ge=0)
    lead_time_days: int | None = Field(default=None, ge=0, le=30)


class SupplierUpsertBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supplier_id: int | None = Field(default=None, gt=0)
    name: str = Field(min_length=1, max_length=160)
    phone: str | None = Field(default=None, max_length=40)
    email: str | None = Field(default=None, max_length=160)
    city: str | None = Field(default=None, max_length=80)
    lead_time_days: int = Field(default=2, ge=0, le=30)
    notes: str | None = Field(default=None, max_length=300)


class ManualPurchaseOrderBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_product_id: int = Field(gt=0)
    supplier_id: int | None = Field(default=None, gt=0)
    supplier_name: str | None = Field(default=None, max_length=160)
    quantity: Decimal = Field(gt=0)
    unit_cost: Decimal | None = Field(default=None, ge=0)
    delivery_charge: Decimal = Field(default=Decimal("0"), ge=0)
    expected_at: str = Field(min_length=4, max_length=64)
    order_number: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=400)
    initial_status: Literal["draft", "pending", "confirmed"] = "confirmed"


class PurchaseOrderStatusBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["pending", "confirmed", "dispatched", "partially_received", "received", "cancelled"]
    received_quantity: Decimal | None = Field(default=None, gt=0)
    damaged_quantity: Decimal | None = Field(default=None, ge=0)
    shortage_quantity: Decimal | None = Field(default=None, ge=0)
    delivery_notes: str | None = Field(default=None, max_length=300)
    idempotency_key: str | None = Field(default=None, max_length=120)


class NearbyStockRequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    donor_shop_id: int = Field(gt=0)
    canonical_product_id: int = Field(gt=0)
    quantity: Decimal = Field(gt=0)
    proposed_price: Decimal | None = Field(default=None, gt=0)
    delivery_preference: Literal["standard", "express", "self_pickup"] = "standard"
    notes: str | None = Field(default=None, max_length=400)


class OrderActionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["accept", "reject", "cancel", "counter", "prepare", "dispatch", "fail_delivery"]
    version: int | None = Field(default=None, gt=0)
    counter_quantity: Decimal | None = Field(default=None, gt=0)
    counter_price: Decimal | None = Field(default=None, gt=0)
    note: str | None = Field(default=None, max_length=400)


class BulkInventoryItemBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_product_id: int = Field(gt=0)
    mode: Literal["add", "reduce", "set", "damaged", "expired"]
    quantity: Decimal = Field(ge=0)
    reason: str = Field(min_length=2, max_length=240)


class BulkInventoryUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    updates: list[BulkInventoryItemBody] = Field(min_length=1, max_length=100)


class RejectOpportunityBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    donor_shop_id: int = Field(gt=0)
    buyer_shop_id: int = Field(gt=0)
    canonical_product_id: int = Field(gt=0)
    reason: str | None = Field(default=None, max_length=300)


class VehicleUpsertBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vehicle_id: int | None = Field(default=None, gt=0)
    name: str = Field(min_length=1, max_length=120)
    capacity_units: int = Field(default=60, gt=0, le=5000)
    start_latitude: float | None = Field(default=None, ge=-90, le=90)
    start_longitude: float | None = Field(default=None, ge=-180, le=180)
    start_label: str | None = Field(default=None, max_length=120)
    activation_cost_inr: float = Field(default=60.0, ge=0)
    cost_per_km_inr: float = Field(default=12.0, ge=0)
    speed_kmph: float = Field(default=24.0, gt=0, le=120)
    max_distance_km: float = Field(default=150.0, gt=0, le=1000)
    available: bool = True


class RouteOptimizeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    objective: Literal["balanced", "distance", "time", "vehicles"] = "balanced"
    use_osrm: bool = False
    transaction_ids: list[str] | None = None


class GeocodeAddressBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    address: str | None = Field(default=None, max_length=280)
    city: str = Field(min_length=1, max_length=100)
    pincode: str | None = Field(default=None, max_length=20)


class SmartScanConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_id: int | None = Field(default=None, gt=0)
    mode: Literal["auto", "add_to_existing", "create_new"] = "auto"
    existing_shop_product_id: int | None = Field(default=None, gt=0)
    product_name: str = Field(default="", max_length=200)
    category: str = Field(default="general", max_length=80)
    brand: str | None = Field(default=None, max_length=80)
    variant: str | None = Field(default=None, max_length=80)
    unit: str = Field(default="packet", max_length=32)
    package_size: float | None = Field(default=None, gt=0)
    package_unit: str | None = Field(default=None, max_length=24)
    barcode: str | None = Field(default=None, max_length=64)
    quantity: float = Field(default=0, ge=0)
    purchase_price: float = Field(default=0, ge=0)
    selling_price: float = Field(default=0, ge=0)
    reorder_point: float = Field(default=5, ge=0)
    lead_time_days: int = Field(default=2, ge=0, le=30)
    expiry_date: str | None = Field(default=None, max_length=20)
    update_prices: bool = False
    idempotency_key: str | None = Field(default=None, max_length=120)
    note: str | None = Field(default=None, max_length=240)


class SmartScanFeedbackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    barcode: str | None = Field(default=None, max_length=64)
    ocr_text_snippet: str | None = Field(default=None, max_length=300)
    suggested_category: str | None = Field(default=None, max_length=80)
    suggested_brand: str | None = Field(default=None, max_length=80)
    suggested_product: str | None = Field(default=None, max_length=200)
    corrected_category: str | None = Field(default=None, max_length=80)
    corrected_brand: str | None = Field(default=None, max_length=80)
    corrected_product: str | None = Field(default=None, max_length=200)
    is_correct: bool = True
    confidence_tier: Literal["HIGH", "MEDIUM", "LOW"] = "LOW"
    detection_method: str | None = Field(default=None, max_length=80)


def kirana_router(database, shop_access):
    router = APIRouter(tags=["kirana retail workspace"])
    Db = Annotated[Database, Depends(database)]
    Scope = Depends(shop_access)

    @router.post("/auth/session")
    def login_session(body: SessionLoginRequest, request: Request, response: Response, db: Db):
        try:
            issued = create_shop_session(
                db,
                shop_id=body.shop_id,
                api_key=body.api_key,
                owner_name=body.owner_name,
                contact_phone=body.contact_phone,
            )
        except InventoryNotFound as exc:
            raise HTTPException(status_code=404, detail=f"Shop #{body.shop_id} was not found") from exc
        except PermissionError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=issued["session_token"],
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
            max_age=SESSION_TTL_DAYS * 24 * 3600,
            path="/",
        )
        return {
            "authenticated": True,
            "expires_at": issued["expires_at"],
            "shop": issued["shop"],
        }

    @router.get("/auth/session")
    def current_session(request: Request, db: Db):
        session = resolve_shop_session(db, request.cookies.get(SESSION_COOKIE_NAME))
        if session is None:
            return {"authenticated": False, "shop": None}
        shop = dict(session)
        expires = shop.pop("expires_at")
        shop.pop("session_id", None)
        return {
            "authenticated": True,
            "expires_at": expires,
            "shop": shop,
        }

    @router.post("/auth/logout")
    def logout_session(request: Request, response: Response, db: Db):
        revoke_shop_session(db, request.cookies.get(SESSION_COOKIE_NAME))
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/", samesite="lax")
        return {"authenticated": False}

    @router.get("/auth/sample-catalog")
    def sample_catalog():
        return {"products": get_sample_catalog()}

    @router.post("/auth/parse-catalog-csv")
    async def parse_catalog_csv(file: UploadFile = File(...)):
        raw = await file.read()
        if len(raw) > 2 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="CSV file exceeds 2 MB limit")
        items, errors = parse_catalog_csv_bytes(raw)
        return {"products": items, "errors": errors}

    @router.post("/auth/register-shop", status_code=201)
    def register_shop(body: ShopRegisterRequest, db: Db):
        return register_new_shop(db, body.model_dump())

    @router.patch("/shops/{shop_id}/profile", dependencies=[Scope])
    def edit_profile(shop_id: int, body: ProfileUpdateRequest, db: Db):
        return update_shop_profile(db, shop_id, **body.model_dump())

    @router.get("/shops/{shop_id}/kirana/overview", dependencies=[Scope])
    def overview(shop_id: int, db: Db, days: int = Query(default=7, ge=7, le=30)):
        return get_kirana_overview(db, shop_id, days=days)

    @router.get("/shops/{shop_id}/kirana/inventory", dependencies=[Scope])
    def inventory(shop_id: int, db: Db):
        return get_kirana_inventory(db, shop_id)

    @router.post("/shops/{shop_id}/kirana/products", dependencies=[Scope], status_code=201)
    def add_product(shop_id: int, body: RegisterProductInput, db: Db):
        return add_kirana_product(db, shop_id, body.model_dump())

    @router.patch("/shops/{shop_id}/kirana/products/{shop_product_id}", dependencies=[Scope])
    def edit_product(shop_id: int, shop_product_id: int, body: ProductUpdateBody, db: Db):
        return update_kirana_product(db, shop_id, shop_product_id, body.model_dump())

    @router.delete("/shops/{shop_id}/kirana/products/{shop_product_id}", dependencies=[Scope])
    def remove_product(shop_id: int, shop_product_id: int, db: Db):
        return delete_kirana_product(db, shop_id, shop_product_id)

    @router.get("/shops/{shop_id}/kirana/inventory.csv", dependencies=[Scope])
    def export_inventory_csv(shop_id: int, db: Db):
        import csv
        import io
        data = get_kirana_inventory(db, shop_id)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["product_name", "category", "unit", "total_stock", "stock_available", "min_stock_to_keep", "purchase_price", "selling_price", "status"])
        for p in data.get("products", []):
            writer.writerow([
                p.get("product_name"),
                p.get("category"),
                p.get("unit"),
                p.get("total_stock"),
                p.get("stock_available"),
                p.get("min_stock_to_keep"),
                p.get("purchase_price"),
                p.get("selling_price"),
                p.get("status"),
            ])
        return Response(
            content=buf.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="stockmesh-shop-{shop_id}-inventory.csv"'},
        )

    @router.post("/shops/{shop_id}/kirana/inventory/import-csv", dependencies=[Scope])
    async def import_inventory(shop_id: int, db: Db, file: UploadFile = File(...)):
        raw = await file.read()
        if len(raw) > 2 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="CSV file exceeds 2 MB limit")
        return import_kirana_inventory_csv(db, shop_id, raw)

    @router.post("/shops/{shop_id}/kirana/inventory/bulk", dependencies=[Scope])
    def bulk_inventory_update(shop_id: int, body: BulkInventoryUpdateBody, db: Db):
        return bulk_update_kirana_inventory(db, shop_id, [item.model_dump() for item in body.updates])

    @router.get("/shops/{shop_id}/kirana/products/{shop_product_id}", dependencies=[Scope])
    def product_detail(shop_id: int, shop_product_id: int, db: Db):
        return get_kirana_product_detail(db, shop_id, shop_product_id)

    @router.get("/shops/{shop_id}/kirana/predictions", dependencies=[Scope])
    def predictions(
        shop_id: int,
        db: Db,
        horizon_days: int = Query(default=14, ge=7, le=30),
        grain: Literal["day", "week", "month"] = Query(default="day"),
        shop_product_id: int | None = Query(default=None, ge=1),
    ):
        return get_kirana_predictions(
            db,
            shop_id,
            horizon_days=horizon_days,
            grain=grain,
            shop_product_id=shop_product_id,
        )

    @router.get("/shops/{shop_id}/kirana/procurement", dependencies=[Scope])
    def procurement(shop_id: int, db: Db):
        return get_kirana_procurement_full(db, shop_id)

    @router.post("/shops/{shop_id}/kirana/purchase-orders", dependencies=[Scope], status_code=201)
    def create_manual_po(shop_id: int, body: ManualPurchaseOrderBody, db: Db):
        return create_kirana_purchase_order(db, shop_id, body.model_dump())

    @router.post("/shops/{shop_id}/kirana/purchase-orders/{purchase_id}/status", dependencies=[Scope])
    def update_po_status(shop_id: int, purchase_id: int, body: PurchaseOrderStatusBody, db: Db):
        return update_kirana_purchase_order_status(
            db,
            shop_id,
            purchase_id,
            body.status,
            received_quantity=body.received_quantity,
            damaged_quantity=body.damaged_quantity,
            shortage_quantity=body.shortage_quantity,
            delivery_notes=body.delivery_notes,
            idempotency_key=body.idempotency_key,
        )

    @router.get("/shops/{shop_id}/kirana/suppliers", dependencies=[Scope])
    def get_suppliers(shop_id: int, db: Db):
        return {"shop_id": shop_id, "suppliers": list_kirana_suppliers(db, shop_id)}

    @router.post("/shops/{shop_id}/kirana/suppliers", dependencies=[Scope])
    def save_supplier(shop_id: int, body: SupplierUpsertBody, db: Db):
        return upsert_kirana_supplier(db, shop_id, body.model_dump())

    @router.get("/shops/{shop_id}/kirana/nearby", dependencies=[Scope])
    def nearby(
        shop_id: int,
        db: Db,
        product_id: int | None = Query(default=None, gt=0),
        radius_km: float = Query(default=35.0, gt=0, le=200),
    ):
        return get_kirana_nearby_v2(db, shop_id, canonical_product_id=product_id, radius_km=radius_km)

    @router.post("/shops/{shop_id}/kirana/nearby/request", dependencies=[Scope], status_code=201)
    def request_nearby_stock(shop_id: int, body: NearbyStockRequestBody, db: Db):
        try:
            return create_kirana_nearby_request_v2(
                db,
                buyer_shop_id=shop_id,
                donor_shop_id=body.donor_shop_id,
                canonical_product_id=body.canonical_product_id,
                quantity=body.quantity,
                proposed_price=body.proposed_price,
                delivery_preference=body.delivery_preference,
                notes=body.notes,
            )
        except ExecutionConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/shops/{shop_id}/kirana/opportunities", dependencies=[Scope])
    def opportunities(
        shop_id: int,
        db: Db,
        max_radius_km: float = Query(default=50.0, gt=0, le=250),
        scope: Literal["shop", "network", "all"] = Query(default="shop"),
    ):
        eff_scope = "network" if scope == "all" else scope
        return get_kirana_opportunities(db, shop_id, max_radius_km=max_radius_km, scope=eff_scope)

    @router.post("/shops/{shop_id}/kirana/opportunities/reject", dependencies=[Scope])
    def reject_opportunity(shop_id: int, body: RejectOpportunityBody, db: Db):
        return reject_kirana_opportunity(
            db,
            shop_id,
            donor_shop_id=body.donor_shop_id,
            buyer_shop_id=body.buyer_shop_id,
            canonical_product_id=body.canonical_product_id,
            reason=body.reason,
        )

    @router.get("/shops/{shop_id}/kirana/orders", dependencies=[Scope])
    def orders(shop_id: int, db: Db):
        return get_kirana_orders_v2(db, shop_id)

    @router.get("/shops/{shop_id}/kirana/orders/{transaction_id}", dependencies=[Scope])
    def order_detail(shop_id: int, transaction_id: str, db: Db):
        return get_kirana_order_detail(db, shop_id, transaction_id)

    @router.post("/shops/{shop_id}/kirana/orders/{transaction_id}/action", dependencies=[Scope])
    def order_action(shop_id: int, transaction_id: str, body: OrderActionBody, db: Db):
        try:
            return donor_or_shop_order_action(
                db,
                shop_id,
                transaction_id,
                action=body.action,
                version=body.version,
                counter_quantity=body.counter_quantity,
                counter_price=body.counter_price,
                note=body.note,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ExecutionConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/shops/{shop_id}/kirana/orders/{transaction_id}/confirm-delivery", dependencies=[Scope])
    def confirm_delivery(shop_id: int, transaction_id: str, db: Db):
        try:
            return confirm_kirana_delivery_v2(db, shop_id, transaction_id)
        except ExecutionConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/shops/{shop_id}/kirana/orders/{transaction_id}/record-payment", dependencies=[Scope])
    def record_payment(shop_id: int, transaction_id: str, db: Db):
        try:
            return record_kirana_payment_v2(db, shop_id, transaction_id)
        except ExecutionConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/shops/{shop_id}/kirana/transport", dependencies=[Scope])
    def transport(
        shop_id: int,
        db: Db,
        days: int = Query(default=7, ge=1, le=90),
        status: str = Query(default="", max_length=40),
        heat_metric: Literal[
            "transfers",
            "deliveries",
            "inventory_stock",
            "surplus",
            "demand",
            "demand_observed",
            "demand_predicted",
            "shortages",
            "opportunities",
        ] = Query(default="transfers"),
        product_id: int | None = Query(default=None, gt=0),
        city: str | None = Query(default=None, max_length=100),
        start_date: date | None = Query(default=None),
        end_date: date | None = Query(default=None),
    ):
        return get_kirana_transport_v2(
            db,
            shop_id,
            days=days,
            status_filter=status,
            heat_metric=heat_metric,
            product_id=product_id,
            city=city,
            start_date=start_date,
            end_date=end_date,
        )

    @router.post("/shops/{shop_id}/kirana/geocode-address", dependencies=[Scope])
    def geocode_address(shop_id: int, body: GeocodeAddressBody):
        return geocode_shop_address(body.address, body.city, body.pincode)

    @router.get("/shops/{shop_id}/kirana/vehicles", dependencies=[Scope])
    def get_vehicles(shop_id: int, db: Db):
        return {"shop_id": shop_id, "vehicles": list_kirana_vehicles(db, shop_id)}

    @router.post("/shops/{shop_id}/kirana/vehicles", dependencies=[Scope])
    def save_vehicle(shop_id: int, body: VehicleUpsertBody, db: Db):
        return upsert_kirana_vehicle(db, shop_id, body.model_dump())

    @router.post("/shops/{shop_id}/kirana/transport/optimize", dependencies=[Scope])
    def optimize_routes(shop_id: int, body: RouteOptimizeBody, db: Db):
        return generate_kirana_route_plan(
            db, shop_id, objective=body.objective, use_osrm=body.use_osrm, transaction_ids=body.transaction_ids
        )

    @router.post("/shops/{shop_id}/kirana/transport/simulate", dependencies=[Scope])
    def simulate_routes(shop_id: int, body: RouteOptimizeBody, db: Db):
        return simulate_kirana_route_plan(
            db, shop_id, objective=body.objective, use_osrm=body.use_osrm, transaction_ids=body.transaction_ids
        )

    @router.post("/shops/{shop_id}/kirana/transport/plans/{plan_id}/confirm", dependencies=[Scope])
    def confirm_route_plan(shop_id: int, plan_id: str, db: Db):
        return confirm_kirana_route_plan(db, shop_id, plan_id)

    @router.post("/shops/{shop_id}/kirana/transport/plans/{plan_id}/dispatch", dependencies=[Scope])
    def dispatch_route_plan(shop_id: int, plan_id: str, db: Db):
        return dispatch_kirana_route_plan(db, shop_id, plan_id)

    @router.get("/shops/{shop_id}/kirana/finances", dependencies=[Scope])
    def finances(
        shop_id: int,
        db: Db,
        range: Literal["today", "7d", "30d", "custom"] = Query(default="30d"),
        start: date | None = Query(default=None),
        end: date | None = Query(default=None),
    ):
        return get_kirana_finances(db, shop_id, range_key=range, start_date=start, end_date=end)

    @router.get("/shops/{shop_id}/kirana/analytics", dependencies=[Scope])
    def analytics(
        shop_id: int,
        db: Db,
        days: int = Query(default=30, ge=1, le=90),
        start: date | None = Query(default=None),
        end: date | None = Query(default=None),
    ):
        return get_kirana_analytics(db, shop_id, days=days, start_date=start, end_date=end)

    @router.get("/api/smartscan/status")
    def smartscan_global_status():
        return get_smartscan_status()

    def _resolve_auth_shop_id(request: Request, db: Database, requested_shop_id: int | None = None, *, required: bool = True) -> int | None:
        auth = request.headers.get("authorization") or ""
        resolved: int | None = None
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
                    resolved = int(row["shop_id"])
        if resolved is None:
            sess = resolve_shop_session(db, request.cookies.get(SESSION_COOKIE_NAME))
            if sess is not None:
                resolved = int(sess["shop_id"])
        if resolved is None:
            if required:
                raise HTTPException(status_code=401, detail="A valid shop session or API key is required")
            return None
        if requested_shop_id is not None and resolved != requested_shop_id:
            raise HTTPException(status_code=403, detail="Authenticated session does not match requested shop_id")
        return resolved

    @router.post("/api/smartscan/detect")
    async def api_smartscan_detect(
        request: Request,
        db: Db,
        file: UploadFile = File(...),
        score_threshold: float = Form(default=0.45),
    ):
        _resolve_auth_shop_id(request, db, required=True)
        image_bytes = await file.read()
        try:
            return detect_smartscan_objects(image_bytes, score_threshold=score_threshold)
        except SmartScanValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/smartscan/classify")
    async def api_smartscan_classify(
        request: Request,
        db: Db,
        file: UploadFile = File(...),
        bbox_norm: str | None = Form(default=None),
    ):
        _resolve_auth_shop_id(request, db, required=True)
        image_bytes = await file.read()
        parsed_box = None
        if bbox_norm:
            try:
                cand = json.loads(bbox_norm)
                if isinstance(cand, list) and len(cand) == 4:
                    parsed_box = [float(v) for v in cand]
            except (ValueError, TypeError) as exc:
                raise HTTPException(status_code=400, detail="Invalid bbox_norm JSON") from exc
        try:
            return classify_smartscan_product(image_bytes, bbox_norm=parsed_box)
        except SmartScanValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/smartscan/ocr")
    async def api_smartscan_ocr(
        request: Request,
        db: Db,
        file: UploadFile = File(...),
    ):
        _resolve_auth_shop_id(request, db, required=True)
        image_bytes = await file.read()
        try:
            return extract_smartscan_ocr(image_bytes)
        except SmartScanValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/smartscan/barcode")
    async def api_smartscan_barcode(
        request: Request,
        db: Db,
        file: UploadFile | None = File(default=None),
        barcode: str | None = Form(default=None),
        shop_id: int | None = Form(default=None),
    ):
        resolved_shop_id = _resolve_auth_shop_id(request, db, shop_id, required=True)
        image_bytes = await file.read() if file is not None else None
        if not image_bytes and not (barcode or "").strip():
            raise HTTPException(status_code=400, detail="Provide an image or barcode string.")
        try:
            return recognize_smartscan_barcode(
                db,
                resolved_shop_id,
                image_bytes=image_bytes,
                barcode=barcode,
            )
        except SmartScanValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/smartscan/confirm")
    def api_smartscan_confirm(request: Request, body: SmartScanConfirmBody, db: Db):
        resolved_shop_id = _resolve_auth_shop_id(request, db, body.shop_id, required=True)
        payload = body.model_dump()
        payload.pop("shop_id", None)
        try:
            return confirm_smartscan_product(db, int(resolved_shop_id), payload)
        except SmartScanConflictError as exc:
            raise HTTPException(
                status_code=409,
                detail={"message": str(exc), "existing_product": exc.existing_product},
            ) from exc
        except SmartScanValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except InventoryNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.get("/shops/{shop_id}/kirana/smartscan/status", dependencies=[Scope])
    def smartscan_shop_status(shop_id: int):
        return {"shop_id": shop_id, **get_smartscan_status()}

    @router.post("/shops/{shop_id}/kirana/smartscan/analyze", dependencies=[Scope])
    async def smartscan_analyze(
        shop_id: int,
        db: Db,
        file: UploadFile | None = File(default=None),
        barcode: str | None = Form(default=None),
        ocr_text_hint: str | None = Form(default=None),
    ):
        image_bytes = await file.read() if file is not None else None
        try:
            return analyze_product_scan(
                db,
                shop_id,
                image_bytes=image_bytes,
                filename=file.filename if file is not None else None,
                barcode=barcode,
                ocr_text_hint=ocr_text_hint,
            )
        except SmartScanValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except InventoryNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/shops/{shop_id}/kirana/smartscan/confirm", dependencies=[Scope])
    def smartscan_confirm(shop_id: int, body: SmartScanConfirmBody, db: Db):
        try:
            return confirm_smartscan_product(db, shop_id, body.model_dump())
        except SmartScanConflictError as exc:
            raise HTTPException(
                status_code=409,
                detail={"message": str(exc), "existing_product": exc.existing_product},
            ) from exc
        except SmartScanValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except InventoryNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/shops/{shop_id}/kirana/smartscan/feedback", dependencies=[Scope])
    def smartscan_feedback(shop_id: int, body: SmartScanFeedbackBody, db: Db):
        try:
            return save_smartscan_feedback(db, shop_id, body.model_dump())
        except InventoryNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    return router

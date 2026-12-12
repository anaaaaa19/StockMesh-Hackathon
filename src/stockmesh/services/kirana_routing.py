"""Real OR-Tools Capacitated Vehicle Routing & Multi-Stop Route Plans for Transport & Deliveries."""

from datetime import date, datetime, timedelta
from decimal import Decimal
import json
from math import atan2, ceil, cos, degrees, radians, sin
from time import time
from uuid import uuid4

from stockmesh.db.database import Database
from stockmesh.optimization.logistics_matrix import build_matrix, road_geometry
from stockmesh.optimization.logistics_routes import _try_trip, validate_trip
from stockmesh.optimization.logistics_schemas import (
    Coordinates,
    HORIZON_SECONDS,
    MatrixConfig,
    Shipment,
    StopTerms,
    Vehicle,
    Window,
)
from stockmesh.optimization.logistics_solver import solve_routes
from stockmesh.services.inventory import InventoryNotFound
from stockmesh.services.kirana_extensions import _road_waypoints, get_kirana_transport
from stockmesh.services.kirana_redistribution import get_kirana_opportunities
from stockmesh.services.kirana_transfers import donor_or_shop_order_action


def _segment_bearing(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    dlon = radians(lon2 - lon1)
    y = sin(dlon) * cos(radians(lat2))
    x = cos(radians(lat1)) * sin(radians(lat2)) - sin(radians(lat1)) * cos(radians(lat2)) * cos(dlon)
    return round((degrees(atan2(y, x)) + 360.0) % 360.0, 1)


_ROUTE_COLORS = ("#7c3aed", "#0891b2", "#16a34a", "#d97706", "#db2777")


def list_kirana_vehicles(database: Database, shop_id: int) -> list[dict]:
    with database.connection() as connection:
        rows = database.execute(
            connection,
            "SELECT vehicle_id, shop_id, name, capacity_units, capacity_grams, capacity_ml, "
            "start_latitude, start_longitude, start_label, activation_cost_inr, cost_per_km_inr, "
            "speed_kmph, max_distance_km, available FROM shop_vehicles WHERE shop_id = ? ORDER BY vehicle_id",
            (shop_id,),
        ).fetchall()
    return [
        {
            "vehicle_id": int(r["vehicle_id"]),
            "shop_id": int(r["shop_id"]),
            "name": r["name"],
            "capacity_units": int(r["capacity_units"]),
            "capacity_grams": int(r["capacity_grams"]),
            "capacity_ml": int(r["capacity_ml"]),
            "start_latitude": float(r["start_latitude"]) if r["start_latitude"] is not None else None,
            "start_longitude": float(r["start_longitude"]) if r["start_longitude"] is not None else None,
            "start_label": r["start_label"] or "Shop Hub",
            "activation_cost_inr": float(r["activation_cost_inr"]),
            "cost_per_km_inr": float(r["cost_per_km_inr"]),
            "speed_kmph": float(r["speed_kmph"]),
            "max_distance_km": float(r["max_distance_km"]),
            "available": bool(r["available"]),
        }
        for r in rows
    ]


def upsert_kirana_vehicle(database: Database, shop_id: int, payload: dict) -> dict:
    name = (payload.get("name") or "").strip()
    if not name:
        raise ValueError("Vehicle name is required")
    cap_units = max(1, int(payload.get("capacity_units") or 60))
    cap_grams = max(1000, int(payload.get("capacity_grams") or cap_units * 1000))
    cap_ml = max(1000, int(payload.get("capacity_ml") or cap_units * 1000))
    act_inr = max(0.0, float(payload.get("activation_cost_inr") if payload.get("activation_cost_inr") is not None else 60.0))
    km_inr = max(0.0, float(payload.get("cost_per_km_inr") if payload.get("cost_per_km_inr") is not None else 12.0))
    speed = max(5.0, float(payload.get("speed_kmph") or 24.0))
    max_dist = max(10.0, float(payload.get("max_distance_km") or 150.0))
    available = bool(payload.get("available", True))

    with database.transaction() as connection:
        shop = database.execute(
            connection, "SELECT shop_id, name, latitude, longitude FROM shops WHERE shop_id = ?", (shop_id,)
        ).fetchone()
        if shop is None:
            raise InventoryNotFound(f"Unknown shop: {shop_id}")
        lat = payload.get("start_latitude") if payload.get("start_latitude") is not None else shop["latitude"]
        lon = payload.get("start_longitude") if payload.get("start_longitude") is not None else shop["longitude"]
        label = (payload.get("start_label") or shop["name"] or "Shop Hub").replace("[DEMO DATA] ", "")

        vid = payload.get("vehicle_id")
        if vid:
            res = database.execute(
                connection,
                "UPDATE shop_vehicles SET name = ?, capacity_units = ?, capacity_grams = ?, capacity_ml = ?, "
                "start_latitude = ?, start_longitude = ?, start_label = ?, activation_cost_inr = ?, "
                "cost_per_km_inr = ?, speed_kmph = ?, max_distance_km = ?, available = ? "
                "WHERE vehicle_id = ? AND shop_id = ?",
                (name, cap_units, cap_grams, cap_ml, lat, lon, label, act_inr, km_inr, speed, max_dist, available, int(vid), shop_id),
            )
            if res.rowcount != 1:
                raise InventoryNotFound("Vehicle not found for this shop")
            target_id = int(vid)
        else:
            target_id = int(
                database.execute(
                    connection, "SELECT COALESCE(MAX(vehicle_id), 0) + 1 AS nid FROM shop_vehicles"
                ).fetchone()["nid"]
            )
            database.execute(
                connection,
                "INSERT INTO shop_vehicles "
                "(vehicle_id, shop_id, name, capacity_units, capacity_grams, capacity_ml, "
                "start_latitude, start_longitude, start_label, activation_cost_inr, cost_per_km_inr, "
                "speed_kmph, max_distance_km, available) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (target_id, shop_id, name, cap_units, cap_grams, cap_ml, lat, lon, label, act_inr, km_inr, speed, max_dist, available),
            )

    return next(v for v in list_kirana_vehicles(database, shop_id) if v["vehicle_id"] == target_id)


def _is_demo(s: dict) -> bool:
    return bool(s.get("is_synthetic")) or str(s.get("name") or "").startswith("[DEMO DATA]")


def _fetch_eligible_deliveries(database: Database, shop_id: int) -> tuple[list[dict], dict[int, dict], dict[int, str]]:
    with database.connection() as connection:
        shops = {
            int(r["shop_id"]): dict(r)
            for r in database.execute(
                connection, "SELECT shop_id, name, city, latitude, longitude, is_synthetic FROM shops"
            ).fetchall()
        }
        prod_names = {
            int(r["canonical_product_id"]): r["standard_name"]
            for r in database.execute(
                connection, "SELECT canonical_product_id, standard_name FROM canonical_products"
            ).fetchall()
        }
        rows = database.execute(
            connection,
            "SELECT t.transaction_id, t.state, l.line_id, l.source_shop_id, l.destination_shop_id, "
            "l.destination_product_id, l.canonical_product_id, l.unit, l.quantity_ticks "
            "FROM execution_transactions t "
            "JOIN execution_lines l USING (transaction_id) "
            "JOIN execution_participants p ON p.transaction_id = t.transaction_id "
            "WHERE p.shop_id = ? AND l.voided = 0 AND l.source_shop_id IS NOT NULL "
            "AND t.state IN ('reserved', 'scheduled') "
            "ORDER BY t.created_epoch DESC",
            (shop_id,),
        ).fetchall()
    me = shops.get(shop_id)
    if me is None:
        return [], shops, prod_names
    me_demo = _is_demo(me)
    isolated = [
        dict(r)
        for r in rows
        if r["source_shop_id"] in shops
        and r["destination_shop_id"] in shops
        and _is_demo(shops[int(r["source_shop_id"])]) == me_demo
        and _is_demo(shops[int(r["destination_shop_id"])]) == me_demo
    ]
    return isolated, shops, prod_names


def _build_corridor_route(stop_coords: list[list[float]], seed_idx: int) -> list[list[float]]:
    if len(stop_coords) < 2:
        return stop_coords
    full = []
    for idx, (a, b) in enumerate(zip(stop_coords, stop_coords[1:])):
        seg = _road_waypoints(a[0], a[1], b[0], b[1], seed_idx + idx)
        if full:
            full.extend(seg[1:])
        else:
            full.extend(seg)
    return full


def _solve_routes_core(
    database: Database,
    shop_id: int,
    deliveries: list[dict],
    shops: dict[int, dict],
    prod_names: dict[int, str],
    vehicles_raw: list[dict],
    *,
    objective: str = "balanced",
    use_osrm: bool = False,
    persist: bool = True,
    is_simulation: bool = False,
) -> dict:
    me = shops[shop_id]
    locations: dict[str, Coordinates] = {}
    loc_labels: dict[str, str] = {}
    shipments: dict[str, Shipment] = {}
    meta_by_ship: dict[str, dict] = {}
    rejected_deliveries = []

    window = Window(start_seconds=0, end_seconds=28800)
    stop_terms = StopTerms(window=window, service_seconds=180, handling_paise=1500)

    for row in deliveries:
        src_id = int(row["source_shop_id"])
        dst_id = int(row["destination_shop_id"])
        src = shops.get(src_id)
        dst = shops.get(dst_id)
        if not src or not dst or src["latitude"] is None or dst["latitude"] is None:
            rejected_deliveries.append({"transaction_id": row["transaction_id"], "reason": "Missing shop coordinates"})
            continue

        s_key = f"shop:{src_id}"
        d_key = f"shop:{dst_id}"
        locations[s_key] = Coordinates(latitude=float(src["latitude"]), longitude=float(src["longitude"]))
        locations[d_key] = Coordinates(latitude=float(dst["latitude"]), longitude=float(dst["longitude"]))
        loc_labels[s_key] = src["name"].replace("[DEMO DATA] ", "")
        loc_labels[d_key] = dst["name"].replace("[DEMO DATA] ", "")

        qty = Decimal(int(row["quantity_ticks"])) / Decimal("1000")
        weight_g = max(500, int(ceil(float(qty) * 1000)))
        ship_id = f"{row['transaction_id']}:{row['line_id']}"
        shipments[ship_id] = Shipment(
            shipment_id=ship_id,
            source_recommendation_id=row["transaction_id"],
            source="transfer",
            source_approval_status="pending_both_approvals",
            pickup_location_id=s_key,
            delivery_location_id=d_key,
            pickup_coordinates=locations[s_key],
            delivery_coordinates=locations[d_key],
            supplier_shop_id=src_id,
            recipient_shop_id=dst_id,
            recipient_shop_product_id=int(row["destination_product_id"]),
            canonical_product_id=int(row["canonical_product_id"]),
            quantity=qty,
            unit=row["unit"],
            weight_grams=weight_g,
            volume_ml=weight_g,
            storage="ambient",
            pickup=stop_terms,
            delivery=stop_terms,
            priority=1,
            extra_cost_paise=0,
            demo_only=False,
        )
        meta_by_ship[ship_id] = {
            "transaction_id": row["transaction_id"],
            "line_id": row["line_id"],
            "product_name": prod_names.get(int(row["canonical_product_id"]), "Stock Item"),
            "quantity": float(qty),
            "unit": row["unit"],
            "origin_shop": loc_labels[s_key],
            "destination_shop": loc_labels[d_key],
        }

    if not shipments:
        return {
            "status": "EMPTY",
            "reason": "Eligible deliveries are missing valid geographical coordinates.",
            "plan": None,
        }

    # Objective multipliers adjust cost balance while respecting hard capacities
    act_mult = 3.0 if objective == "vehicles" else 1.0
    dist_mult = 2.0 if objective == "distance" else 1.0
    time_mult = 2.5 if objective == "time" else 1.0

    fleet: list[Vehicle] = []
    veh_lookup: dict[str, dict] = {}
    for v in vehicles_raw:
        lat = v["start_latitude"] if v["start_latitude"] is not None else float(me["latitude"] or 18.5204)
        lon = v["start_longitude"] if v["start_longitude"] is not None else float(me["longitude"] or 73.8567)
        depot_key = f"depot:{v['vehicle_id']}"
        locations[depot_key] = Coordinates(latitude=float(lat), longitude=float(lon))
        loc_labels[depot_key] = v["start_label"] or me["name"].replace("[DEMO DATA] ", "")
        vid_str = f"veh-{v['vehicle_id']}"
        veh_lookup[vid_str] = v
        fleet.append(
            Vehicle(
                vehicle_id=vid_str,
                start_location_id=depot_key,
                end_location_id=depot_key,
                capacity_grams=int(v["capacity_grams"]),
                capacity_ml=int(v["capacity_ml"]),
                storage="ambient",
                availability=Window(start_seconds=0, end_seconds=min(HORIZON_SECONDS, 43200)),
                max_distance_m=max(10000, int(v["max_distance_km"] * 1000)),
                max_duration_seconds=min(HORIZON_SECONDS, 43200),
                activation_paise=int(round(v["activation_cost_inr"] * 100 * act_mult)),
                distance_paise_per_km=int(round(v["cost_per_km_inr"] * 100 * dist_mult)),
                time_paise_per_minute=int(round(200 * time_mult)),
            )
        )

    matrix = build_matrix(
        MatrixConfig(
            provider="osrm" if use_osrm else "haversine",
            approximate_speed_kmph=Decimal("24"),
            allow_offline_fallback=use_osrm,
        ),
        locations,
    )

    outcome = solve_routes(shipments, fleet, matrix, "ortools", 3.0)
    if outcome.status not in ("OPTIMAL", "FEASIBLE") or not outcome.trips:
        # Fallback: drop deliveries exceeding maximum single vehicle capacity cleanly with explicit diagnostic
        max_cap = max(v.capacity_grams for v in fleet)
        fit_shipments = {k: s for k, s in shipments.items() if s.weight_grams <= max_cap}
        for k, s in shipments.items():
            if s.weight_grams > max_cap:
                rejected_deliveries.append({
                    "transaction_id": meta_by_ship[k]["transaction_id"],
                    "reason": f"Shipment weight ({s.weight_grams/1000:.1f} kg) exceeds largest vehicle capacity ({max_cap/1000:.1f} kg)",
                })
        if fit_shipments:
            outcome = solve_routes(fit_shipments, fleet, matrix, "ortools", 3.0)
            shipments = fit_shipments

    validated_routes = []
    covered_ship_ids = set()
    total_dist_m = 0
    total_dur_sec = 0
    total_cost_paise = 0
    util_samples = []

    fleet_by_id = {v.vehicle_id: v for v in fleet}
    for idx, (veh_id, events) in enumerate(sorted(outcome.trips.items())):
        if not events:
            continue
        veh = fleet_by_id[veh_id]
        trip = validate_trip(veh, events, shipments, matrix)
        peak_g = max((item[0] for item in trip.loads), default=0)
        util_pct = round((peak_g / veh.capacity_grams) * 100.0, 1)
        util_samples.append(util_pct)
        total_dist_m += trip.distance_m
        total_dur_sec += trip.duration
        total_cost_paise += trip.costs.total_paise

        stop_loc_ids = [veh.start_location_id]
        stop_details = [{
            "sequence": 0,
            "kind": "depot",
            "label": loc_labels[veh.start_location_id],
            "lng": locations[veh.start_location_id].longitude,
            "lat": locations[veh.start_location_id].latitude,
        }]
        assigned_tx_ids = []
        stop_shipments = []
        stop_seq = 0
        for ship_id, kind in events:
            stop_seq += 1
            covered_ship_ids.add(ship_id)
            s = shipments[ship_id]
            loc_id = s.pickup_location_id if kind == "pickup" else s.delivery_location_id
            stop_loc_ids.append(loc_id)
            m = meta_by_ship[ship_id]
            if m["transaction_id"] not in assigned_tx_ids:
                assigned_tx_ids.append(m["transaction_id"])
            if kind == "delivery":
                stop_shipments.append(m)
            stop_details.append({
                "sequence": stop_seq,
                "kind": kind,
                "label": loc_labels[loc_id],
                "lng": locations[loc_id].longitude,
                "lat": locations[loc_id].latitude,
                "product_name": m["product_name"],
                "quantity": m["quantity"],
                "unit": m["unit"],
                "transaction_id": m["transaction_id"],
            })
        stop_loc_ids.append(veh.end_location_id)
        stop_details.append({
            "sequence": stop_seq + 1,
            "kind": "depot_return",
            "label": loc_labels[veh.end_location_id],
            "lng": locations[veh.end_location_id].longitude,
            "lat": locations[veh.end_location_id].latitude,
        })

        raw_coords = [[locations[lid].longitude, locations[lid].latitude] for lid in stop_loc_ids]
        geom_source = "corridor_estimate"
        route_coords = _build_corridor_route(raw_coords, idx)
        if matrix.provenance == "osrm_road_estimate":
            try:
                road = road_geometry([locations[lid] for lid in stop_loc_ids], 3.0)
                if road and len(road) >= 2:
                    route_coords = [[c.longitude, c.latitude] for c in road]
                    geom_source = "osrm_road_geometry"
            except Exception:
                pass

        # Compute direction arrows along distinct non-zero segments for map visualization
        direction_arrows = []
        for a, b in zip(raw_coords, raw_coords[1:]):
            if abs(a[0] - b[0]) < 1e-5 and abs(a[1] - b[1]) < 1e-5:
                continue
            direction_arrows.append({
                "lng": round((a[0] + b[0]) / 2.0, 6),
                "lat": round((a[1] + b[1]) / 2.0, 6),
                "bearing": _segment_bearing(a[0], a[1], b[0], b[1]),
            })

        veh_meta = veh_lookup[veh_id]
        dist_km_val = round(trip.distance_m / 1000.0, 2)
        validated_routes.append({
            "route_id": f"RT-{idx + 1}",
            "vehicle_id": veh_meta["vehicle_id"],
            "vehicle_name": veh_meta["name"],
            "driver_label": f"Fleet Driver #{veh_meta['vehicle_id']}",
            "capacity_units": veh_meta["capacity_units"],
            "capacity_utilization_pct": util_pct,
            "color": _ROUTE_COLORS[idx % len(_ROUTE_COLORS)],
            "distance_km": dist_km_val,
            "duration_min": round(trip.duration / 60.0, 1),
            "estimated_fuel_inr": round(dist_km_val * 4.5, 2),
            "estimated_cost_inr": round(trip.costs.total_paise / 100.0, 2),
            "deliveries_count": len(stop_shipments),
            "stops_count": len(events),
            "transaction_ids": assigned_tx_ids,
            "deliveries": stop_shipments,
            "stops": stop_details,
            "direction_arrows": direction_arrows,
            "coordinates": route_coords,
            "geometry_source": geom_source,
        })

    # Compute comparable Independent (1 vehicle trip per delivery) baseline using the exact same matrix & vehicle costs
    ind_dist_m = 0
    ind_dur_sec = 0
    ind_cost_paise = 0
    ind_vehicles = 0
    for ship_id in covered_ship_ids:
        single_trips = [
            _try_trip(veh, [(ship_id, "pickup"), (ship_id, "delivery")], shipments, matrix)
            for veh in fleet
        ]
        feasible = [t for t in single_trips if t is not None]
        if feasible:
            best = min(feasible, key=lambda t: t.costs.total_paise)
            ind_dist_m += best.distance_m
            ind_dur_sec += best.duration
            ind_cost_paise += best.costs.total_paise
            ind_vehicles += 1

    cons_dist_km = round(total_dist_m / 1000.0, 2)
    ind_dist_km = round(ind_dist_m / 1000.0, 2)
    cons_dur_min = round(total_dur_sec / 60.0, 1)
    ind_dur_min = round(ind_dur_sec / 60.0, 1)
    cons_cost_inr = round(total_cost_paise / 100.0, 2)
    ind_cost_inr = round(ind_cost_paise / 100.0, 2)
    savings_inr = round(ind_cost_inr - cons_cost_inr, 2)
    avg_util = round(sum(util_samples) / len(util_samples), 1) if util_samples else 0.0

    comparison = {
        "separate": {
            "total_distance_km": ind_dist_km,
            "vehicles_required": ind_vehicles,
            "estimated_cost_inr": ind_cost_inr,
            "delivery_time_min": ind_dur_min,
        },
        "consolidated": {
            "total_distance_km": cons_dist_km,
            "vehicles_required": len(validated_routes),
            "estimated_cost_inr": cons_cost_inr,
            "delivery_time_min": cons_dur_min,
        },
        "savings_inr": savings_inr,
        "distance_saved_km": round(ind_dist_km - cons_dist_km, 2),
        "routing_provider": matrix.provenance,
        "provider_note": (
            "Verified road-network distances via OSRM"
            if matrix.provenance == "osrm_road_estimate"
            else "Approximate straight-line distance & speed fallback (external OSRM routing server unavailable or offline mode)"
        ),
    }

    plan_id = f"{'sim' if is_simulation else 'plan'}-{int(time() * 1000)}-{uuid4().hex[:6]}"
    if persist:
        with database.transaction() as connection:
            database.execute(
                connection,
                "INSERT INTO shop_route_plans "
                "(plan_id, shop_id, status, routing_provider, objective, total_distance_km, total_duration_min, "
                "estimated_cost_inr, independent_cost_inr, independent_distance_km, independent_vehicles, "
                "consolidated_vehicles, savings_inr, capacity_utilization_pct, deliveries_count, routes_json, comparison_json) "
                "VALUES (?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    plan_id,
                    shop_id,
                    matrix.provenance,
                    objective,
                    cons_dist_km,
                    cons_dur_min,
                    cons_cost_inr,
                    ind_cost_inr,
                    ind_dist_km,
                    ind_vehicles,
                    len(validated_routes),
                    savings_inr,
                    avg_util,
                    len(covered_ship_ids),
                    json.dumps(validated_routes),
                    json.dumps(comparison),
                ),
            )

    plan_obj = {
        "plan_id": plan_id,
        "status": "simulation_preview" if is_simulation else "draft",
        "is_simulation": is_simulation,
        "objective": objective,
        "solver": "OR-Tools Capacitated Vehicle Routing",
        "solver_status": outcome.status,
        "routing_provider": matrix.provenance,
        "planned_routes_count": len(validated_routes),
        "deliveries_count": len(covered_ship_ids),
        "total_distance_km": cons_dist_km,
        "total_duration_min": cons_dur_min,
        "estimated_cost_inr": cons_cost_inr,
        "capacity_utilization_pct": avg_util,
        "savings_inr": savings_inr,
        "routes": validated_routes,
        "comparison": comparison,
        "unscheduled": rejected_deliveries,
    }
    return {"status": outcome.status, "plan": plan_obj}


def generate_kirana_route_plan(
    database: Database,
    shop_id: int,
    *,
    objective: str = "balanced",
    use_osrm: bool = False,
    transaction_ids: list[str] | None = None,
) -> dict:
    deliveries, shops, prod_names = _fetch_eligible_deliveries(database, shop_id)
    if transaction_ids is not None:
        wanted = set(transaction_ids)
        deliveries = [d for d in deliveries if d["transaction_id"] in wanted]
    if shop_id not in shops:
        raise InventoryNotFound(f"Unknown shop: {shop_id}")
    if not deliveries:
        return {
            "status": "EMPTY",
            "reason": "No approved deliveries match your selection. Approve and reserve stock transfers first, or run Simulation Preview.",
            "plan": None,
        }

    vehicles_raw = [v for v in list_kirana_vehicles(database, shop_id) if v["available"]]
    if not vehicles_raw:
        return {
            "status": "EMPTY",
            "reason": "No delivery vehicles are registered yet. Register at least one vehicle using + Add Vehicle to generate optimized routes.",
            "plan": None,
        }

    # Compute alternative objective (Route B) cleanly in-memory for Route A vs Route B comparison
    alt_objective = "distance" if objective != "distance" else "balanced"
    alt_outcome = _solve_routes_core(
        database,
        shop_id,
        deliveries,
        shops,
        prod_names,
        vehicles_raw,
        objective=alt_objective,
        use_osrm=use_osrm,
        persist=False,
        is_simulation=True,
    )
    primary = _solve_routes_core(
        database,
        shop_id,
        deliveries,
        shops,
        prod_names,
        vehicles_raw,
        objective=objective,
        use_osrm=use_osrm,
        persist=True,
        is_simulation=False,
    )
    plan = primary.get("plan")
    alt_plan = alt_outcome.get("plan") if isinstance(alt_outcome, dict) else None
    if plan and alt_plan:
        alt_summary = {
            "objective": alt_objective,
            "objective_label": "Minimum Distance" if alt_objective == "distance" else "Balanced Cost & Distance",
            "total_distance_km": alt_plan["total_distance_km"],
            "total_duration_min": alt_plan["total_duration_min"],
            "estimated_cost_inr": alt_plan["estimated_cost_inr"],
            "planned_routes_count": alt_plan["planned_routes_count"],
            "capacity_utilization_pct": alt_plan["capacity_utilization_pct"],
            "stops_count": sum(r.get("stops_count", 0) for r in alt_plan.get("routes", [])),
        }
        diff_cost = round(float(alt_plan["estimated_cost_inr"]) - float(plan["estimated_cost_inr"]), 2)
        diff_dist = round(float(alt_plan["total_distance_km"]) - float(plan["total_distance_km"]), 2)
        if abs(diff_cost) < 1 and abs(diff_dist) < 0.1:
            tradeoff = "Route A and Route B produce the same stop sequence for these deliveries."
        else:
            tradeoff = (
                f"Selected Plan ({objective}) vs {alt_summary['objective_label']}: "
                f"{'saves' if diff_cost > 0 else 'adds'} ₹{abs(diff_cost)} cost and "
                f"{'reduces' if diff_dist > 0 else 'adds'} {abs(diff_dist)} km travel."
            )
        plan["comparison"]["route_b"] = alt_summary
        plan["comparison"]["tradeoff_note"] = tradeoff
    if plan:
        plan["validation_checklist"] = {
            "route_feasible": bool(plan.get("routes")),
            "vehicles_available": len(vehicles_raw) > 0,
            "stock_reserved": all(d.get("state") in ("reserved", "scheduled") for d in deliveries),
            "coordinates_verified": len(plan.get("unscheduled") or []) == 0,
        }
    return primary


def simulate_kirana_route_plan(
    database: Database,
    shop_id: int,
    *,
    objective: str = "balanced",
    use_osrm: bool = False,
    transaction_ids: list[str] | None = None,
) -> dict:
    """Hypothetical non-persistent VRP simulation over pending requests or profitable redistribution candidates."""
    _, shops, prod_names = _fetch_eligible_deliveries(database, shop_id)
    if shop_id not in shops:
        raise InventoryNotFound(f"Unknown shop: {shop_id}")
    me = shops[shop_id]
    me_demo = _is_demo(me)

    with database.connection() as connection:
        pending_rows = database.execute(
            connection,
            "SELECT t.transaction_id, t.state, l.line_id, l.source_shop_id, l.destination_shop_id, "
            "l.destination_product_id, l.canonical_product_id, l.unit, l.quantity_ticks "
            "FROM execution_transactions t "
            "JOIN execution_lines l USING (transaction_id) "
            "JOIN execution_participants p ON p.transaction_id = t.transaction_id "
            "WHERE p.shop_id = ? AND l.voided = 0 AND l.source_shop_id IS NOT NULL "
            "AND t.state IN ('awaiting_approval', 'reserved', 'scheduled') "
            "ORDER BY t.created_epoch DESC LIMIT 12",
            (shop_id,),
        ).fetchall()

    candidate_deliveries = [
        dict(r)
        for r in pending_rows
        if r["source_shop_id"] in shops
        and r["destination_shop_id"] in shops
        and _is_demo(shops[int(r["source_shop_id"])]) == me_demo
        and _is_demo(shops[int(r["destination_shop_id"])]) == me_demo
    ]

    if not candidate_deliveries:
        # Synthesize non-persistent simulation candidates from real profitable transfer opportunities
        opps = get_kirana_opportunities(database, shop_id, max_radius_km=50.0, scope="network")
        for idx, o in enumerate((opps.get("profitable_opportunities") or [])[:6]):
            candidate_deliveries.append({
                "transaction_id": f"sim-opp-{idx + 1}",
                "state": "simulation_candidate",
                "line_id": f"sim-line-{idx + 1}",
                "source_shop_id": int(o["donor_shop_id"]),
                "destination_shop_id": int(o["recipient_shop_id"]),
                "destination_product_id": int(o["canonical_product_id"]),
                "canonical_product_id": int(o["canonical_product_id"]),
                "unit": o.get("unit") or "packet",
                "quantity_ticks": int(round(float(o["transfer_quantity"]) * 1000)),
            })

    if not candidate_deliveries:
        return {
            "status": "EMPTY",
            "is_simulation": True,
            "reason": "No pending requests or profitable redistribution pairs exist to simulate yet. Add inventory & sales or request nearby stock first.",
            "plan": None,
        }

    vehicles_raw = [v for v in list_kirana_vehicles(database, shop_id) if v["available"]]
    if not vehicles_raw:
        if me["latitude"] is None or me["longitude"] is None:
            return {"status": "EMPTY", "is_simulation": True, "reason": "Shop coordinates required to run route simulation.", "plan": None}
        vehicles_raw = [{
            "vehicle_id": 901,
            "shop_id": shop_id,
            "name": "Simulated Fleet Van (Preview Only)",
            "capacity_units": 80,
            "capacity_grams": 80000,
            "capacity_ml": 80000,
            "start_latitude": float(me["latitude"]),
            "start_longitude": float(me["longitude"]),
            "start_label": me["name"].replace("[DEMO DATA] ", ""),
            "activation_cost_inr": 60.0,
            "cost_per_km_inr": 12.0,
            "speed_kmph": 24.0,
            "max_distance_km": 150.0,
        }]

    return _solve_routes_core(
        database,
        shop_id,
        candidate_deliveries,
        shops,
        prod_names,
        vehicles_raw,
        objective=objective,
        use_osrm=use_osrm,
        persist=False,
        is_simulation=True,
    )


def get_latest_route_plan(database: Database, shop_id: int) -> dict | None:
    with database.connection() as connection:
        row = database.execute(
            connection,
            "SELECT * FROM shop_route_plans WHERE shop_id = ? ORDER BY created_at DESC, plan_id DESC LIMIT 1",
            (shop_id,),
        ).fetchone()
    if row is None:
        return None
    routes = json.loads(row["routes_json"])
    comparison = json.loads(row["comparison_json"])
    return {
        "plan_id": row["plan_id"],
        "status": row["status"],
        "objective": row["objective"],
        "routing_provider": row["routing_provider"],
        "planned_routes_count": len(routes),
        "deliveries_count": int(row["deliveries_count"]),
        "total_distance_km": float(row["total_distance_km"]),
        "total_duration_min": float(row["total_duration_min"]),
        "estimated_cost_inr": float(row["estimated_cost_inr"]),
        "capacity_utilization_pct": float(row["capacity_utilization_pct"]),
        "savings_inr": float(row["savings_inr"]),
        "routes": routes,
        "comparison": comparison,
        "created_at": str(row["created_at"]),
    }


def confirm_kirana_route_plan(database: Database, shop_id: int, plan_id: str) -> dict:
    plan = get_latest_route_plan(database, shop_id)
    if plan is None or plan["plan_id"] != plan_id:
        with database.connection() as connection:
            row = database.execute(
                connection, "SELECT * FROM shop_route_plans WHERE plan_id = ? AND shop_id = ?", (plan_id, shop_id)
            ).fetchone()
        if row is None:
            raise InventoryNotFound("Route plan not found for this shop")
        routes = json.loads(row["routes_json"])
    else:
        routes = plan["routes"]

    scheduled_tx = []
    for r in routes:
        for tx_id in r.get("transaction_ids", []):
            try:
                res = donor_or_shop_order_action(database, shop_id, tx_id, action="prepare")
                if res.get("state") == "scheduled":
                    scheduled_tx.append(tx_id)
            except Exception:
                # Transfer may already be scheduled or belong to another origin shop for multi-hop
                pass

    with database.transaction() as connection:
        database.execute(
            connection,
            "UPDATE shop_route_plans SET status = 'confirmed', confirmed_at = CURRENT_TIMESTAMP "
            "WHERE plan_id = ? AND shop_id = ?",
            (plan_id, shop_id),
        )
    return {"plan_id": plan_id, "status": "confirmed", "scheduled_transactions": scheduled_tx}


def dispatch_kirana_route_plan(database: Database, shop_id: int, plan_id: str) -> dict:
    with database.connection() as connection:
        row = database.execute(
            connection, "SELECT * FROM shop_route_plans WHERE plan_id = ? AND shop_id = ?", (plan_id, shop_id)
        ).fetchone()
    if row is None:
        raise InventoryNotFound("Route plan not found for this shop")
    routes = json.loads(row["routes_json"])
    if not routes:
        raise ExecutionConflict("Cannot dispatch an empty route plan")
    active_vehicles = {int(v["vehicle_id"]) for v in list_kirana_vehicles(database, shop_id) if v["available"]}
    missing_v = [r.get("vehicle_name") for r in routes if r.get("vehicle_id") is not None and int(r["vehicle_id"]) not in active_vehicles]
    if missing_v:
        raise ExecutionConflict(f"Assigned vehicle(s) unavailable for dispatch: {', '.join(missing_v)}")
    tx_ids_all = [tx_id for r in routes for tx_id in r.get("transaction_ids", [])]
    if not tx_ids_all:
        raise ExecutionConflict("Route plan contains no assigned delivery transactions")
    dispatched_tx = []
    for r in routes:
        for tx_id in r.get("transaction_ids", []):
            try:
                res = donor_or_shop_order_action(database, shop_id, tx_id, action="dispatch")
                if res.get("state") == "dispatched":
                    dispatched_tx.append(tx_id)
            except Exception:
                pass
    with database.transaction() as connection:
        database.execute(
            connection,
            "UPDATE shop_route_plans SET status = 'dispatched', dispatched_at = CURRENT_TIMESTAMP "
            "WHERE plan_id = ? AND shop_id = ?",
            (plan_id, shop_id),
        )
    return {"plan_id": plan_id, "status": "dispatched", "dispatched_transactions": dispatched_tx}


def get_kirana_transport_v2(
    database: Database,
    shop_id: int,
    *,
    days: int = 7,
    status_filter: str = "",
    heat_metric: str = "transfers",
    product_id: int | None = None,
    city: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> dict:
    base = get_kirana_transport(
        database,
        shop_id,
        days=days,
        status_filter=status_filter,
        heat_metric=heat_metric,
        product_id=product_id,
        city=city,
        start_date=start_date,
        end_date=end_date,
    )
    eligible, shops_map, prod_names = _fetch_eligible_deliveries(database, shop_id)
    plan = get_latest_route_plan(database, shop_id)
    vehicles = list_kirana_vehicles(database, shop_id)

    # Overlay multi-stop optimized route geometries & colors when a confirmed/draft plan exists
    optimized_routes_geojson = {"type": "FeatureCollection", "features": []}
    if plan and plan.get("routes"):
        feats = []
        for r in plan["routes"]:
            feats.append({
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": r["coordinates"]},
                "properties": {
                    "route_id": r["route_id"],
                    "vehicle_name": r["vehicle_name"],
                    "color": r["color"],
                    "distance_km": r["distance_km"],
                    "duration_min": r["duration_min"],
                    "estimated_cost_inr": r["estimated_cost_inr"],
                    "capacity_utilization_pct": r["capacity_utilization_pct"],
                    "stops_count": r["stops_count"],
                    "geometry_source": r["geometry_source"],
                },
            })
        optimized_routes_geojson["features"] = feats

    base["eligible_for_routing_count"] = len(eligible)
    base["eligible_deliveries"] = [
        {
            "transaction_id": d["transaction_id"],
            "product_name": prod_names.get(int(d["canonical_product_id"]), "Stock Item"),
            "destination_shop": shops_map.get(int(d["destination_shop_id"]), {}).get("name", f"Shop #{d['destination_shop_id']}").replace("[DEMO DATA] ", ""),
            "quantity": round(int(d["quantity_ticks"]) / 1000.0, 2),
            "unit": d["unit"],
            "state": d["state"],
        }
        for d in eligible
    ]
    base["vehicles"] = vehicles
    base["vehicles_available_count"] = sum(1 for v in vehicles if v.get("available"))
    base["route_plan"] = plan
    base["optimized_routes_geojson"] = optimized_routes_geojson
    return base

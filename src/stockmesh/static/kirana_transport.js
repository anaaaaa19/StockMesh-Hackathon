import { createStockMeshMap } from "/geo-assets/maplibre_shared.js";
import { renderHorizontalCarousel, wireCarousels, animateCounters } from "/geo-assets/kirana_ui.js?v=20261213-25";

function esc(v) {
  return String(v ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

export async function renderTransportDashboard({
  root,
  shopId,
  apiFetch,
  formatINR,
  formatQty,
  onNavigate,
  onAfterAction,
  openModal,
  closeModal,
}) {
  const localState = {
    mapTab: "routes", // "routes" | "heatmap" | "network"
    styleMode: "local", // "local" | "street" | "satellite" | "hybrid" | "terrain"
    days: 7,
    startDate: "",
    endDate: "",
    status: "",
    heatMetric: "demand_observed",
    heatOpacity: 0.82,
    heatIntensity: 1.4,
    productId: "",
    city: "",
    shopQuery: "",
    objective: "balanced",
    useOsrm: false,
    showRoutes: true,
    showHeatmap: false,
    showShops: true,
    showVehicles: true,
    showComparison: false,
    simulationPlan: null,
    selectedTxId: null,
    selectedRouteId: null,
    selectedEligible: null, // null -> default all checked
  };
  let mapCtx = null;
  let renderSeq = 0;
  let unmounted = false;

  function clearMap() {
    if (mapCtx) {
      mapCtx.destroy();
      mapCtx = null;
    }
  }

  function destroy() {
    unmounted = true;
    renderSeq += 1;
    clearMap();
  }

  function statusTone(lbl) {
    if (lbl === "Delivered") return "green";
    if (lbl === "Delayed") return "red";
    if (lbl === "In Transit" || lbl === "Picked Up") return "purple";
    return "blue";
  }

  function openVehicleModal(shopLat, shopLon, shopName) {
    if (!openModal) return;
    openModal(
      "Register Delivery Vehicle",
      `
      <form id="veh-form" class="form-stack">
        <div id="veh-msg" class="notice error" hidden></div>
        <div class="form-row-2">
          <label class="field"><span>Vehicle Name *</span><input id="v-name" type="text" placeholder="e.g. City Tempo #4" required /></label>
          <label class="field"><span>Capacity (units) *</span><input id="v-cap" type="number" min="1" max="5000" value="60" required /></label>
        </div>
        <div class="form-row-2">
          <label class="field"><span>Fixed Trip Cost (₹)</span><input id="v-act" type="number" min="0" value="60" /></label>
          <label class="field"><span>Per-km Cost (₹)</span><input id="v-km" type="number" min="0" value="12" /></label>
        </div>
        <div class="form-row-2">
          <label class="field"><span>Speed (km/h)</span><input id="v-spd" type="number" min="5" max="100" value="24" /></label>
          <label class="field"><span>Max Distance (km)</span><input id="v-maxd" type="number" min="10" max="500" value="140" /></label>
        </div>
        <label class="field"><span>Start Hub Label</span><input id="v-hub" type="text" value="${esc(shopName || "My Shop Hub")}" /></label>
        <button type="submit" class="btn">Save Vehicle</button>
      </form>
    `,
      (modal) => {
        modal.querySelector("#veh-form").addEventListener("submit", async (e) => {
          e.preventDefault();
          try {
            await apiFetch(`/shops/${shopId}/kirana/vehicles`, {
              method: "POST",
              body: JSON.stringify({
                name: modal.querySelector("#v-name").value.trim(),
                capacity_units: Number(modal.querySelector("#v-cap").value),
                activation_cost_inr: Number(modal.querySelector("#v-act").value || 60),
                cost_per_km_inr: Number(modal.querySelector("#v-km").value || 12),
                speed_kmph: Number(modal.querySelector("#v-spd").value || 24),
                max_distance_km: Number(modal.querySelector("#v-maxd").value || 140),
                start_latitude: shopLat,
                start_longitude: shopLon,
                start_label: modal.querySelector("#v-hub").value.trim(),
              }),
            });
            closeModal();
            refresh();
          } catch (err) {
            const msg = modal.querySelector("#veh-msg");
            msg.textContent = err.message;
            msg.hidden = false;
          }
        });
      }
    );
  }

  async function refresh() {
    const seq = ++renderSeq;
    clearMap();
    const qs = new URLSearchParams({
      days: String(localState.days),
      status: localState.status,
      heat_metric: localState.heatMetric,
    });
    if (localState.productId) qs.set("product_id", localState.productId);
    if (localState.city) qs.set("city", localState.city);
    if (localState.startDate) qs.set("start_date", localState.startDate);
    if (localState.endDate) qs.set("end_date", localState.endDate);
    const data = await apiFetch(`/shops/${shopId}/kirana/transport?${qs.toString()}`);
    if (unmounted || seq !== renderSeq) return;
    const s = data.summary || {};
    const deliveries = data.deliveries || [];
    const activePlan = localState.simulationPlan || data.route_plan;
    const plan = activePlan;
    const vehicles = data.vehicles || [];
    const availVehicles = data.vehicles_available_count ?? vehicles.filter((v) => v.available).length;
    const eligibleList = data.eligible_deliveries || [];
    const eligibleCount = data.eligible_for_routing_count || eligibleList.length || 0;
    if (localState.selectedEligible === null && eligibleList.length) {
      localState.selectedEligible = new Set(eligibleList.map((e) => e.transaction_id));
    }
    const comp = plan?.comparison || null;
    const heatActive = localState.mapTab === "heatmap" || localState.showHeatmap;
    const heatFeatures = data.heatmap_geojson?.features || [];
    const allShopFeatures = data.shops_geojson?.features || [];
    const sq = localState.shopQuery.trim().toLowerCase();
    const shopFeatures = sq
      ? allShopFeatures.filter((f) => `${f.properties.name} ${f.properties.city} ${f.properties.address || ""}`.toLowerCase().includes(sq))
      : allShopFeatures;
    const topHeatBars = [...heatFeatures]
      .sort((a, b) => (b.properties.weight || 0) - (a.properties.weight || 0))
      .slice(0, 6);

    root.innerHTML = `
      <div class="page-header">
        <div>
          <h1>Logistics &amp; Routes</h1>
          <div class="page-sub">Plan delivery routes, track active vehicles, inspect demand heatmaps, and explore the shop network.</div>
        </div>
        <div class="header-actions">
          <select id="tr-days" style="width:auto">
            <option value="7" ${localState.days === 7 ? "selected" : ""}>Last 7 Days</option>
            <option value="14" ${localState.days === 14 ? "selected" : ""}>Last 14 Days</option>
            <option value="30" ${localState.days === 30 ? "selected" : ""}>Last 30 Days</option>
          </select>
          <select id="tr-status" style="width:auto">
            <option value="">All Deliveries</option>
            <option value="In Transit" ${localState.status === "In Transit" ? "selected" : ""}>In Transit</option>
            <option value="Preparing" ${localState.status === "Preparing" ? "selected" : ""}>Preparing</option>
            <option value="Ready for Pickup" ${localState.status === "Ready for Pickup" ? "selected" : ""}>Ready for Pickup</option>
            <option value="Delivered" ${localState.status === "Delivered" ? "selected" : ""}>Delivered</option>
            <option value="Delayed" ${localState.status === "Delayed" ? "selected" : ""}>Delayed</option>
          </select>
          <button type="button" class="btn secondary" id="tr-add-vehicle">+ Add Vehicle (${vehicles.length})</button>
          <button type="button" class="btn" id="tr-create-transfer">+ Create Transfer</button>
        </div>
      </div>

      <div class="tabs" id="tr-mode-tabs">
        <button type="button" class="tab-btn ${localState.mapTab === "routes" ? "active" : ""}" data-mtab="routes">Transport &amp; Routes</button>
        <button type="button" class="tab-btn ${localState.mapTab === "heatmap" ? "active" : ""}" data-mtab="heatmap">Demand &amp; Shortage Heatmap</button>
        <button type="button" class="tab-btn ${localState.mapTab === "network" ? "active" : ""}" data-mtab="network">Shop Network Map (${shopFeatures.length})</button>
      </div>

      <section class="kpi-grid">
        <div class="kpi-card"><div class="kpi-icon">→</div><div><div class="kpi-value">${esc(s.active_deliveries ?? 0)}</div><div class="kpi-label">Active Deliveries · ${esc(s.in_transit ?? 0)} in transit (${esc(s.delayed ?? 0)} delayed)</div></div></div>
        <div class="kpi-card tone-green"><div class="kpi-icon">🚚</div><div><div class="kpi-value">${esc(availVehicles)} / ${esc(vehicles.length)}</div><div class="kpi-label">Vehicles Ready · ${plan ? `${esc(plan.capacity_utilization_pct)}% utilized` : "Ready to assign"}</div></div></div>
        <div class="kpi-card"><div class="kpi-icon">✓</div><div><div class="kpi-value">${esc(s.delivered ?? 0)}</div><div class="kpi-label">Deliveries Completed</div></div></div>
        <div class="kpi-card"><div class="kpi-icon">₹</div><div><div class="kpi-value">${esc(plan ? plan.total_distance_km : (s.total_route_distance_km ?? 0))} km</div><div class="kpi-label">${plan ? "Planned Distance" : "Route Distance"} · Est. Cost ${plan ? `₹${esc(plan.estimated_cost_inr)}` : esc(formatINR(s.estimated_delivery_value_paise ?? 0))}</div></div></div>
      </section>

      <!-- Route Optimization Control & Comparison Card -->
      <section class="card">
        <div class="card-title">
          <div>
            <span>Delivery Route Planner ${plan?.is_simulation ? `<span class="pill purple">SIMULATION PREVIEW (Read-Only)</span>` : ""}</span>
            <div style="font-size:12px;color:var(--muted);font-weight:400">${eligibleCount} approved/reserved deliveries available · ${availVehicles} vehicles ready</div>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
            <select id="tr-objective" style="width:auto">
              <option value="balanced" ${localState.objective === "balanced" ? "selected" : ""}>Balanced Cost &amp; Distance</option>
              <option value="distance" ${localState.objective === "distance" ? "selected" : ""}>Minimize Total Distance</option>
              <option value="time" ${localState.objective === "time" ? "selected" : ""}>Minimize Delivery Time</option>
              <option value="vehicles" ${localState.objective === "vehicles" ? "selected" : ""}>Maximize Vehicle Utilization</option>
            </select>
            <label style="display:inline-flex;align-items:center;gap:6px;font-size:12px;color:var(--muted);cursor:pointer;white-space:nowrap" title="Use road-network routing when available">
              <input type="checkbox" id="tr-use-osrm" ${localState.useOsrm ? "checked" : ""} /> Road-Network Routing
            </label>
            <button type="button" class="btn sm" id="tr-generate-routes">${data.route_plan ? "Recalculate Routes" : "Generate Routes"}</button>
            <button type="button" class="btn secondary sm" id="tr-simulate-routes">Simulation Preview</button>
            ${localState.simulationPlan ? `<button type="button" class="btn secondary sm" id="tr-exit-sim">Exit Preview</button>` : ""}
            ${plan ? `<button type="button" class="btn secondary sm" id="tr-toggle-compare">${localState.showComparison ? "Hide Comparison" : "Compare Route Plans"}</button>` : ""}
            ${plan && !plan.is_simulation && plan.status === "draft" ? `<button type="button" class="btn soft-green sm" id="tr-confirm-plan">Confirm Route Plan</button>` : ""}
            ${plan && !plan.is_simulation && plan.status !== "dispatched" ? `<button type="button" class="btn sm" id="tr-dispatch-plan" style="background:#6B46C1;border-color:#6B46C1">Dispatch Routes</button>` : ""}
          </div>
        </div>

        ${
          eligibleList.length
            ? `<div style="margin-bottom:10px;padding:8px 10px;background:var(--surface-soft);border-radius:8px;display:flex;gap:10px;flex-wrap:wrap;align-items:center;font-size:12.5px">
                <strong>Eligible Transfers for Routing:</strong>
                ${eligibleList
                  .map(
                    (el) => `<label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;background:#fff;padding:3px 8px;border:1px solid var(--border);border-radius:6px">
                      <input type="checkbox" class="tr-elig-chk" data-tx="${esc(el.transaction_id)}" ${!localState.selectedEligible || localState.selectedEligible.has(el.transaction_id) ? "checked" : ""} style="width:auto" />
                      <span>${esc(el.product_name)} (${esc(formatQty(el.quantity, el.unit))} → ${esc(el.destination_shop)})</span>
                    </label>`
                  )
                  .join("")}
              </div>`
            : ""
        }

        <div id="tr-opt-msg" class="notice" hidden></div>
        <div id="tr-tile-fallback" class="notice" hidden></div>
        ${(data.missing_coordinates_shops || []).length ? `<div class="notice"><strong>${data.missing_coordinates_shops.length}</strong> network shop(s) do not have verified coordinates yet and were not plotted without confirmation.</div>` : ""}

        ${
          plan
            ? `
          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px;font-size:12px">
            ${plan.validation_checklist ? `
              <span class="pill ${plan.validation_checklist.route_feasible ? "green" : "red"}">${plan.validation_checklist.route_feasible ? "✓ Route Validated" : "! Route Incomplete"}</span>
              <span class="pill ${plan.validation_checklist.vehicles_available ? "green" : "red"}">${plan.validation_checklist.vehicles_available ? "✓ Vehicle Ready" : "! No Vehicle"}</span>
              <span class="pill ${plan.validation_checklist.stock_reserved ? "green" : "orange"}">${plan.validation_checklist.stock_reserved ? "✓ Stock Reserved" : "Simulation Candidates"}</span>
              <span class="pill ${plan.validation_checklist.coordinates_verified ? "green" : "orange"}">${plan.validation_checklist.coordinates_verified ? "✓ Coords Verified" : "Missing Some Coords"}</span>
            ` : ""}
          </div>
          <div class="grid-3" style="margin-bottom:10px">
            <div style="background:var(--surface-soft);padding:10px 12px;border-radius:10px">
              <div style="font-size:12px;color:var(--muted)">Planned Routes &amp; Utilization</div>
              <div style="font-weight:700;font-size:16px">${plan.planned_routes_count} route(s) · ${plan.capacity_utilization_pct}% avg capacity</div>
              <div style="font-size:12px;color:var(--muted)">Status: <strong>${esc(plan.status.toUpperCase())}</strong> (${esc(plan.deliveries_count)} deliveries)</div>
            </div>
            <div style="background:var(--surface-soft);padding:10px 12px;border-radius:10px">
              <div style="font-size:12px;color:var(--muted)">Consolidated Cost &amp; Time</div>
              <div style="font-weight:700;font-size:16px">₹${esc(plan.estimated_cost_inr)} · ${esc(plan.total_duration_min)} min</div>
              <div style="font-size:12px;color:var(--muted)">${esc(comp?.provider_note || "")}</div>
            </div>
            <div style="background:var(--green-soft);padding:10px 12px;border-radius:10px">
              <div style="font-size:12px;color:var(--green-dark)">Consolidation Savings</div>
              <div style="font-weight:700;font-size:16px;color:var(--green-dark)">₹${esc(plan.savings_inr)} (${esc(comp?.distance_saved_km ?? 0)} km saved)</div>
              <div style="font-size:12px;color:var(--green-dark)">Independent ₹${esc(comp?.separate?.estimated_cost_inr ?? 0)} vs Consolidated ₹${esc(comp?.consolidated?.estimated_cost_inr ?? 0)}</div>
            </div>
          </div>

          ${
            localState.showComparison && comp
              ? `<div class="table-wrap" style="margin-top:8px">
                  <table>
                    <thead><tr><th>Metric</th><th>Separate Deliveries</th><th>Route A (${esc(plan.objective)})</th>${comp.route_b ? `<th>Route B (${esc(comp.route_b.objective_label)})</th>` : ""}</tr></thead>
                    <tbody>
                      <tr><td>Total Distance</td><td>${esc(comp.separate.total_distance_km)} km</td><td><strong>${esc(comp.consolidated.total_distance_km)} km</strong></td>${comp.route_b ? `<td>${esc(comp.route_b.total_distance_km)} km</td>` : ""}</tr>
                      <tr><td>Vehicles / Routes</td><td>${esc(comp.separate.vehicles_required)}</td><td><strong>${esc(comp.consolidated.vehicles_required)}</strong></td>${comp.route_b ? `<td>${esc(comp.route_b.planned_routes_count)}</td>` : ""}</tr>
                      <tr><td>Estimated Cost</td><td>₹${esc(comp.separate.estimated_cost_inr)}</td><td><strong>₹${esc(comp.consolidated.estimated_cost_inr)}</strong></td>${comp.route_b ? `<td>₹${esc(comp.route_b.estimated_cost_inr)}</td>` : ""}</tr>
                      <tr><td>Delivery Time</td><td>${esc(comp.separate.delivery_time_min)} min</td><td><strong>${esc(comp.consolidated.delivery_time_min)} min</strong></td>${comp.route_b ? `<td>${esc(comp.route_b.total_duration_min)} min</td>` : ""}</tr>
                    </tbody>
                  </table>
                  ${comp.tradeoff_note ? `<div style="font-size:12px;color:var(--muted);padding-top:6px"><strong>Trade-off:</strong> ${esc(comp.tradeoff_note)}</div>` : ""}
                </div>`
              : ""
          }

          <div style="display:grid;gap:8px;margin-top:8px">
            ${(plan.routes || [])
              .map(
                (r) => `
              <div class="route-plan-row" data-route-id="${esc(r.route_id)}" style="cursor:pointer;display:flex;justify-content:space-between;align-items:center;gap:10px;padding:8px 12px;border:1px solid ${localState.selectedRouteId === r.route_id ? "var(--green)" : "var(--border)"};border-left:4px solid ${esc(r.color)};background:${localState.selectedRouteId === r.route_id ? "var(--surface-soft)" : "var(--surface)"};border-radius:8px;font-size:13px;flex-wrap:wrap">
                <div>
                  <strong>${esc(r.route_id)} · ${esc(r.vehicle_name)}</strong> (${esc(r.driver_label || "Fleet Operator")}) · ${r.capacity_utilization_pct}% of ${r.capacity_units}u cap · ${esc(r.deliveries_count ?? r.stops_count)} deliveries
                  <div style="font-size:12px;color:var(--muted)">${(r.stops || []).map((st) => `${st.sequence ? `#${st.sequence} ` : ""}${esc(st.label)}`).join(" → ")}</div>
                </div>
                <div style="text-align:right">
                  <strong>${r.distance_km} km · ${r.duration_min} min · ₹${r.estimated_cost_inr}</strong>
                  <div style="font-size:11px;color:var(--muted)">Est. fuel: ₹${esc(r.estimated_fuel_inr ?? Math.round(r.distance_km * 4.5))} · Click to zoom route</div>
                </div>
              </div>`
              )
              .join("")}
          </div>
          `
            : `<div style="color:var(--muted);font-size:13px">
                ${
                  eligibleCount === 0
                    ? `No approved deliveries are available for operational route planning. Approve and reserve a transfer in <button type="button" class="btn secondary sm" id="tr-go-orders">Orders &amp; Transfers</button> or click <strong>Simulation Preview</strong> to test candidate routes.`
                    : `Click <strong>Generate Routes</strong> to run vehicle capacity routing across ${eligibleCount} approved deliveries, or <strong>Simulation Preview</strong> for hypothetical testing.`
                }
              </div>`
        }
      </section>

      ${
        heatActive
          ? `<div class="card" style="padding:12px 16px;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
              <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
                <strong>Heatmap Layer:</strong>
                <select id="tr-heat-metric" style="width:auto">
                  <option value="demand_observed" ${localState.heatMetric === "demand_observed" ? "selected" : ""}>Demand Density (Observed)</option>
                  <option value="demand_predicted" ${localState.heatMetric === "demand_predicted" ? "selected" : ""}>Demand Density (Predicted)</option>
                  <option value="shortages" ${localState.heatMetric === "shortages" ? "selected" : ""}>Inventory Shortage</option>
                  <option value="surplus" ${localState.heatMetric === "surplus" ? "selected" : ""}>Inventory Surplus</option>
                  <option value="transfers" ${localState.heatMetric === "transfers" ? "selected" : ""}>Transportation Density</option>
                  <option value="opportunities" ${localState.heatMetric === "opportunities" ? "selected" : ""}>Transfer Opportunity</option>
                  <option value="inventory_stock" ${localState.heatMetric === "inventory_stock" ? "selected" : ""}>Total Stock Density</option>
                  <option value="deliveries" ${localState.heatMetric === "deliveries" ? "selected" : ""}>Delivery Frequency</option>
                </select>
                <select id="tr-heat-product" style="width:auto">
                  <option value="">All Products</option>
                  ${(data.available_products || [])
                    .map((p) => `<option value="${p.canonical_product_id}" ${String(localState.productId) === String(p.canonical_product_id) ? "selected" : ""}>${esc(p.product_name)}</option>`)
                    .join("")}
                </select>
                <select id="tr-heat-city" style="width:auto">
                  <option value="">All Cities</option>
                  ${(data.available_cities || [])
                    .map((c) => `<option value="${esc(c)}" ${localState.city === c ? "selected" : ""}>${esc(c)}</option>`)
                    .join("")}
                </select>
                <input id="tr-start-date" type="date" style="width:auto" value="${esc(localState.startDate)}" title="From Date" />
                <input id="tr-end-date" type="date" style="width:auto" value="${esc(localState.endDate)}" title="To Date" />
              </div>
              <div style="display:flex;align-items:center;gap:12px;font-size:12px;color:var(--muted);flex-wrap:wrap">
                <label style="display:flex;align-items:center;gap:5px">Opacity <input id="tr-heat-opacity" type="range" min="0.2" max="1" step="0.1" value="${localState.heatOpacity}" style="width:72px" /></label>
                <label style="display:flex;align-items:center;gap:5px">Intensity <input id="tr-heat-intensity" type="range" min="0.5" max="3" step="0.25" value="${localState.heatIntensity}" style="width:72px" /></label>
                <span>${esc(data.heatmap_geojson?.empty_reason || "Click highlighted hotspots for shop-level metrics.")}</span>
              </div>
            </div>`
          : ""
      }

      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
        <input id="tr-shop-search" type="search" placeholder="Search nearby shops by name, city, or locality..." value="${esc(localState.shopQuery)}" style="max-width:340px" />
        <span style="font-size:12px;color:var(--muted)">Markers: <strong style="color:#2563eb">● You</strong> · <strong style="color:#16a34a">● Surplus</strong> · <strong style="color:#d97706">● Low Stock</strong> · <strong style="color:#dc2626">● Critical Shortage</strong> · <strong style="color:#6b7280">● Inactive</strong></span>
      </div>

      <div class="${localState.mapTab === "heatmap" ? "geo-heatmap-layout" : "transport-container-mobile"}">
        <div class="transport-map-wrap ${localState.mapTab !== "network" ? "dark-map-shell" : ""}">
          <div id="transport-map" aria-label="Transport routes and heatmap"></div>

          ${
            localState.mapTab === "routes"
              ? `<aside class="floating-deliveries-panel" aria-label="Active Deliveries">
                  <div style="display:flex;justify-content:space-between;align-items:center">
                    <strong style="font-size:15px">Active Deliveries (${deliveries.length})</strong>
                    <span class="pill purple">Live Map</span>
                  </div>
                  ${
                    deliveries.length
                      ? deliveries
                          .map(
                            (d) => `
                    <div class="delivery-row ${localState.selectedTxId === d.transaction_id ? "active" : ""}" data-tx="${esc(d.transaction_id)}">
                      <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
                        <strong>${esc(d.delivery_id)} · ${esc(d.product_name)}</strong>
                        <span class="pill ${statusTone(d.status_label)}">${esc(d.status_label)}</span>
                      </div>
                      <div style="font-size:12px;color:var(--muted)">${esc(d.origin_shop)} &rarr; ${esc(d.destination_shop)}</div>
                      <div style="display:flex;justify-content:space-between;align-items:center;font-size:12px;margin-top:2px">
                        <span>${esc(formatQty(d.quantity, d.unit))} · ${esc(d.distance_km)} km</span>
                        <strong>ETA: ${esc(d.eta_label)}</strong>
                      </div>
                      ${
                        d.can_confirm_delivery
                          ? `<div style="display:flex;gap:6px;margin-top:4px;flex-wrap:wrap"><button type="button" class="btn soft-green sm tr-confirm-btn" data-tx="${esc(d.transaction_id)}">Confirm Delivery</button><button type="button" class="btn danger sm tr-fail-btn" data-tx="${esc(d.transaction_id)}">Mark Failed</button></div>`
                          : ""
                      }
                    </div>`
                          )
                          .join("")
                      : `<div style="font-size:13px;color:var(--muted);padding:12px 0">No active deliveries match the current filters.</div>`
                  }
                </aside>`
              : ""
          }

          <div class="floating-layer-pills">
            <button type="button" class="layer-pill ${localState.showRoutes && localState.mapTab !== "heatmap" ? "active" : ""}" data-layer="routes">Routes</button>
            <button type="button" class="layer-pill ${heatActive ? "active" : ""}" data-layer="heat">Heatmap</button>
            <button type="button" class="layer-pill ${localState.showShops ? "active" : ""}" data-layer="shops">Shops</button>
            <button type="button" class="layer-pill ${localState.showVehicles && localState.mapTab !== "heatmap" ? "active" : ""}" data-layer="vehicles">Vehicles</button>
          </div>

          <div class="ml-style-bar" role="group" aria-label="Map style selector">
            ${[["local", "Vector"], ["street", "Street"], ["satellite", "Satellite"], ["hybrid", "Hybrid"], ["terrain", "Terrain"]]
              .map(([sm, lbl]) => `<button type="button" class="layer-pill ${localState.styleMode === sm ? "active" : ""}" data-style-mode="${sm}">${lbl}</button>`)
              .join("")}
          </div>

          <div class="floating-map-controls" style="bottom: 84px">
            <button type="button" class="map-ctrl-btn" id="tr-zoom-in" title="Zoom in">+</button>
            <button type="button" class="map-ctrl-btn" id="tr-zoom-out" title="Zoom out">−</button>
            <button type="button" class="map-ctrl-btn" id="tr-reset-orient" title="Reset orientation (North up)">N</button>
            <button type="button" class="map-ctrl-btn" id="tr-fit-all" title="Fit all shops and routes">⤢</button>
            <button type="button" class="map-ctrl-btn" id="tr-center-me" title="Center on my shop">◎</button>
          </div>

          <div class="floating-legend">
            ${
              localState.mapTab === "heatmap"
                ? `<span><span class="legend-swatch" style="background:linear-gradient(90deg,#9333ea,#db2777,#f97316,#fef08a);width:42px;height:6px"></span>Low &rarr; Peak Activity Intensity</span>`
                : `<span><span class="legend-swatch" style="background:#a855f7"></span>Outgoing / Plan Route</span>
                   <span><span class="legend-swatch" style="background:#22d3ee"></span>Incoming Route</span>
                   <span><span class="legend-swatch" style="background:#22c55e"></span>Consolidated Stop</span>
                   <span>● Vehicle Pin</span>`
            }
          </div>
        </div>

        ${
          localState.mapTab === "heatmap"
            ? `<aside class="heatmap-widgets-panel" aria-label="Heatmap Analytics Widgets">
                <div style="display:flex;justify-content:space-between;align-items:center">
                  <strong style="font-size:15px">Geospatial Widgets</strong>
                  <span class="pill blue">${esc(heatFeatures.length)} hotspots</span>
                </div>
                <div class="widget-block">
                  <div style="font-weight:700;font-size:13px">Top Hotspots (${esc(localState.heatMetric.replace("_", " "))})</div>
                  ${
                    topHeatBars.length
                      ? topHeatBars
                          .map((hb) => {
                            const pct = Math.max(8, Math.round((hb.properties.intensity || 0) * 100));
                            return `<div class="hist-bar-row"><span>${esc(hb.properties.shop_name)}</span><strong class="num">${esc(Math.round(hb.properties.weight))}</strong><div class="hist-track"><div class="hist-fill" style="width:${pct}%"></div></div></div>`;
                          })
                          .join("")
                      : `<div style="font-size:12px;color:var(--muted);margin-top:6px">No density data for selected filters.</div>`
                  }
                </div>
                <div class="widget-block">
                  <div style="font-weight:700;font-size:13px">Network Snapshot</div>
                  <div style="font-size:12px;color:var(--muted);display:grid;gap:4px;margin-top:6px">
                    <div>Participating shops shown: <strong>${shopFeatures.length}</strong></div>
                    <div>Total shortage need: <strong>${Math.round(shopFeatures.reduce((a, f) => a + (f.properties.shortage_units || 0), 0))} units</strong></div>
                    <div>Extra stock pool: <strong>${Math.round(shopFeatures.reduce((a, f) => a + (f.properties.surplus_units || 0), 0))} units</strong></div>
                  </div>
                </div>
              </aside>`
            : ""
        }
      </div>

      ${
        vehicles.length
          ? renderHorizontalCarousel({
              id: "tr-vehicles-carousel",
              title: "Registered Fleet & Active Deliveries",
              subtitle: "Live vehicles available for local route consolidation",
              compact: true,
              items: vehicles,
              renderItem: (v) => `
                <div class="sm-carousel-card">
                  <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:6px">
                    <div style="font-weight:800;color:#263D20;font-size:13.5px">${esc(v.name || v.vehicle_name || `Vehicle #${v.vehicle_id}`)}</div>
                    <span class="pill ${v.status === "available" || v.is_available ? "green" : "orange"}">${esc(v.status || (v.is_available ? "Ready" : "Assigned"))}</span>
                  </div>
                  <div style="font-size:12px;color:#64734D">${esc(v.vehicle_type || "Delivery Van")} · Cap: <strong class="num">${esc(v.capacity_units || 0)}u</strong></div>
                  <div style="font-size:12px;color:#263D20">${esc(v.driver_name || v.driver_label || "Shop Fleet")}</div>
                </div>`,
            })
          : ""
      }
    `;

    const shopLat = data.shop?.latitude || 18.5204;
    const shopLon = data.shop?.longitude || 73.8567;

    root.querySelectorAll("#tr-mode-tabs .tab-btn").forEach((b) =>
      b.addEventListener("click", () => {
        localState.mapTab = b.dataset.mtab;
        if (localState.mapTab === "heatmap") {
          localState.showHeatmap = true;
        }
        refresh();
      })
    );
    root.querySelector("#tr-days").addEventListener("change", (e) => { localState.days = Number(e.target.value); refresh(); });
    root.querySelector("#tr-status").addEventListener("change", (e) => { localState.status = e.target.value; refresh(); });
    root.querySelector("#tr-objective").addEventListener("change", (e) => { localState.objective = e.target.value; });
    root.querySelector("#tr-use-osrm")?.addEventListener("change", (e) => { localState.useOsrm = Boolean(e.target.checked); });
    root.querySelector("#tr-heat-metric")?.addEventListener("change", (e) => { localState.heatMetric = e.target.value; refresh(); });
    root.querySelector("#tr-heat-product")?.addEventListener("change", (e) => { localState.productId = e.target.value; refresh(); });
    root.querySelector("#tr-heat-city")?.addEventListener("change", (e) => { localState.city = e.target.value; refresh(); });
    root.querySelector("#tr-start-date")?.addEventListener("change", (e) => { localState.startDate = e.target.value; refresh(); });
    root.querySelector("#tr-end-date")?.addEventListener("change", (e) => { localState.endDate = e.target.value; refresh(); });
    root.querySelector("#tr-shop-search")?.addEventListener("input", (e) => { localState.shopQuery = e.target.value; refresh(); });
    root.querySelector("#tr-create-transfer").addEventListener("click", () => onNavigate("nearby"));
    root.querySelector("#tr-go-orders")?.addEventListener("click", () => onNavigate("orders"));
    root.querySelector("#tr-add-vehicle").addEventListener("click", () => openVehicleModal(shopLat, shopLon, data.shop?.name));
    root.querySelector("#tr-toggle-compare")?.addEventListener("click", () => { localState.showComparison = !localState.showComparison; refresh(); });
    root.querySelector("#tr-exit-sim")?.addEventListener("click", () => { localState.simulationPlan = null; refresh(); });

    root.querySelectorAll("[data-style-mode]").forEach((btn) =>
      btn.addEventListener("click", () => {
        localState.styleMode = btn.dataset.styleMode;
        refresh();
      })
    );

    root.querySelectorAll(".tr-elig-chk").forEach((chk) =>
      chk.addEventListener("change", () => {
        if (!localState.selectedEligible) localState.selectedEligible = new Set(eligibleList.map((e) => e.transaction_id));
        if (chk.checked) localState.selectedEligible.add(chk.dataset.tx);
        else localState.selectedEligible.delete(chk.dataset.tx);
      })
    );

    root.querySelector("#tr-simulate-routes")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      const msg = root.querySelector("#tr-opt-msg");
      try {
        const selectedIds = localState.selectedEligible && localState.selectedEligible.size ? Array.from(localState.selectedEligible) : null;
        const res = await apiFetch(`/shops/${shopId}/kirana/transport/simulate`, {
          method: "POST",
          body: JSON.stringify({ objective: localState.objective, use_osrm: localState.useOsrm, transaction_ids: selectedIds }),
        });
        if (res.status === "EMPTY") {
          msg.className = "notice error";
          msg.textContent = res.reason;
          msg.hidden = false;
          btn.disabled = false;
          return;
        }
        localState.simulationPlan = res.plan;
        localState.showComparison = true;
        refresh();
      } catch (err) {
        msg.className = "notice error";
        msg.textContent = err.message;
        msg.hidden = false;
        btn.disabled = false;
      }
    });

    root.querySelector("#tr-generate-routes").addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      const msg = root.querySelector("#tr-opt-msg");
      try {
        localState.simulationPlan = null;
        const selectedIds = localState.selectedEligible ? Array.from(localState.selectedEligible) : null;
        const res = await apiFetch(`/shops/${shopId}/kirana/transport/optimize`, {
          method: "POST",
          body: JSON.stringify({ objective: localState.objective, use_osrm: localState.useOsrm, transaction_ids: selectedIds }),
        });
        if (res.status === "EMPTY") {
          msg.className = "notice error";
          msg.textContent = res.reason;
          msg.hidden = false;
          btn.disabled = false;
          return;
        }
        localState.showComparison = true;
        refresh();
      } catch (err) {
        msg.className = "notice error";
        msg.textContent = err.message;
        msg.hidden = false;
        btn.disabled = false;
      }
    });

    root.querySelector("#tr-confirm-plan")?.addEventListener("click", async (e) => {
      e.currentTarget.disabled = true;
      try {
        await apiFetch(`/shops/${shopId}/kirana/transport/plans/${plan.plan_id}/confirm`, { method: "POST" });
        if (onAfterAction) onAfterAction();
        refresh();
      } catch (err) {
        e.currentTarget.disabled = false;
        alert(err.message);
      }
    });

    root.querySelector("#tr-dispatch-plan")?.addEventListener("click", async (e) => {
      e.currentTarget.disabled = true;
      try {
        await apiFetch(`/shops/${shopId}/kirana/transport/plans/${plan.plan_id}/dispatch`, { method: "POST" });
        if (onAfterAction) onAfterAction();
        refresh();
      } catch (err) {
        e.currentTarget.disabled = false;
        alert(err.message);
      }
    });

    root.querySelectorAll(".tr-fail-btn").forEach((btn) =>
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const reason = prompt("Reason delivery failed (e.g. customer closed / road blocked):")?.trim();
        if (!reason) return;
        btn.disabled = true;
        try {
          await apiFetch(`/shops/${shopId}/kirana/orders/${btn.dataset.tx}/action`, {
            method: "POST",
            body: JSON.stringify({ action: "fail_delivery", note: reason }),
          });
          if (onAfterAction) onAfterAction();
          refresh();
        } catch (err) {
          btn.disabled = false;
          alert(err.message);
        }
      })
    );

    root.querySelectorAll(".layer-pill").forEach((btn) =>
      btn.addEventListener("click", () => {
        const lyr = btn.dataset.layer;
        if (lyr === "routes") localState.showRoutes = !localState.showRoutes;
        if (lyr === "heat") localState.showHeatmap = !localState.showHeatmap;
        if (lyr === "shops") localState.showShops = !localState.showShops;
        if (lyr === "vehicles") localState.showVehicles = !localState.showVehicles;
        refresh();
      })
    );
    root.querySelectorAll(".tr-confirm-btn").forEach((btn) =>
      btn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        btn.disabled = true;
        try {
          await apiFetch(`/shops/${shopId}/kirana/orders/${btn.dataset.tx}/confirm-delivery`, { method: "POST" });
          if (onAfterAction) onAfterAction();
          refresh();
        } catch (err) {
          btn.disabled = false;
          alert(err.message);
        }
      })
    );

    const mapHost = root.querySelector("#transport-map");
    if (!mapHost) return;
    const nextMapCtx = await createStockMeshMap(mapHost, {
      center: [shopLon, shopLat],
      zoom: 11.5,
      theme: localState.mapTab === "network" || localState.styleMode !== "local" ? "light" : "dark",
      styleMode: localState.styleMode,
      controls: true,
      onStyleFallback: (failedMode, reason) => {
        const banner = root.querySelector("#tr-tile-fallback");
        if (banner) {
          banner.textContent = `${failedMode.toUpperCase()} basemap unavailable (${reason})`;
          banner.hidden = false;
        }
      },
    });
    if (unmounted || seq !== renderSeq || !root.querySelector("#transport-map")) {
      nextMapCtx.destroy();
      return;
    }
    mapCtx = nextMapCtx;
    const { map } = mapCtx;

    // Separate native MapLibre heatmap layer + adjustable intensity/opacity
    mapCtx.setGeoJSON("transport-heat", data.heatmap_geojson || { type: "FeatureCollection", features: [] });
    map.addLayer({
      id: "transport-heat-layer",
      type: "heatmap",
      source: "transport-heat",
      layout: { visibility: heatActive ? "visible" : "none" },
      paint: {
        "heatmap-weight": ["coalesce", ["get", "intensity"], 0.5],
        "heatmap-intensity": localState.heatIntensity,
        "heatmap-radius": 38,
        "heatmap-color": [
          "interpolate", ["linear"], ["heatmap-density"],
          0, "rgba(192, 38, 211, 0)",
          0.25, "#9333ea",
          0.5, "#db2777",
          0.75, "#f97316",
          1, "#fef08a",
        ],
        "heatmap-opacity": localState.heatOpacity,
      },
    });

    root.querySelector("#tr-heat-opacity")?.addEventListener("input", (e) => {
      localState.heatOpacity = Number(e.target.value);
      if (map.getLayer("transport-heat-layer")) map.setPaintProperty("transport-heat-layer", "heatmap-opacity", localState.heatOpacity);
    });
    root.querySelector("#tr-heat-intensity")?.addEventListener("input", (e) => {
      localState.heatIntensity = Number(e.target.value);
      if (map.getLayer("transport-heat-layer")) map.setPaintProperty("transport-heat-layer", "heatmap-intensity", localState.heatIntensity);
    });

    if (heatActive) {
      map.addLayer({
        id: "transport-heat-regions",
        type: "circle",
        source: "transport-heat",
        paint: {
          "circle-radius": 14,
          "circle-color": "rgba(255,255,255,0.06)",
          "circle-stroke-color": "rgba(255,255,255,0.4)",
          "circle-stroke-width": 1,
        },
      });
      map.on("click", "transport-heat-regions", (ev) => {
        const f = ev.features?.[0];
        if (!f) return;
        const p = f.properties;
        new globalThis.maplibregl.Popup({ offset: 12 })
          .setLngLat(f.geometry.coordinates)
          .setHTML(`<strong>${esc(p.shop_name)}</strong> (${esc(p.city || "")})<br/>Metric (${esc(p.metric)}): <strong>${esc(p.weight)}</strong><br/>Demand: ${esc(p.observed_demand)} · Shortage: ${esc(p.shortage_units)}u · Surplus: ${esc(p.surplus_units)}u`)
          .addTo(map);
      });
    }

    // Prefer consolidated / simulated multi-stop route lines
    const showRoutesNow = localState.showRoutes && localState.mapTab !== "heatmap";
    const activeRouteGeo =
      plan?.routes?.length
        ? {
            type: "FeatureCollection",
            features: plan.routes.map((r) => ({
              type: "Feature",
              geometry: { type: "LineString", coordinates: r.coordinates },
              properties: {
                route_id: r.route_id,
                vehicle_name: r.vehicle_name,
                color: r.color,
                distance_km: r.distance_km,
                duration_min: r.duration_min,
                estimated_cost_inr: r.estimated_cost_inr,
              },
            })),
          }
        : (data.routes_geojson || { type: "FeatureCollection", features: [] });
    const routeGeo = activeRouteGeo;
    mapCtx.setGeoJSON("transport-routes", routeGeo);
    map.addLayer({
      id: "transport-routes-casing",
      type: "line",
      source: "transport-routes",
      layout: { visibility: showRoutesNow ? "visible" : "none", "line-cap": "round", "line-join": "round" },
      paint: { "line-color": "#0b101d", "line-width": 7, "line-opacity": 0.9 },
    });
    map.addLayer({
      id: "transport-routes-line",
      type: "line",
      source: "transport-routes",
      layout: { visibility: showRoutesNow ? "visible" : "none", "line-cap": "round", "line-join": "round" },
      paint: {
        "line-color": [
          "coalesce",
          ["get", "color"],
          ["match", ["get", "direction"], "outgoing", "#a855f7", "#22d3ee"],
        ],
        "line-width": 4.5,
      },
    });

    // Numbered Stop Markers & Direction Arrows for planned/simulated routes
    if (showRoutesNow && plan?.routes?.length) {
      plan.routes.forEach((r) => {
        (r.stops || []).forEach((st) => {
          if (!st.sequence || st.kind === "depot" || st.kind === "depot_return") return;
          const el = document.createElement("button");
          el.type = "button";
          el.className = "ml-stop-num";
          el.style.background = r.color || "#1b5e3f";
          el.textContent = String(st.sequence);
          mapCtx.addMarker(
            [st.lng, st.lat],
            el,
            `<strong>Stop #${st.sequence} (${esc(st.kind === "pickup" ? "Pickup" : "Drop-off")})</strong><br/>${esc(st.label)}<br/>${esc(st.product_name)}: ${esc(formatQty(st.quantity, st.unit))}<br/>Vehicle: ${esc(r.vehicle_name)} (${esc(r.route_id)})`
          );
        });
        (r.direction_arrows || []).forEach((arr) => {
          const arrowEl = document.createElement("div");
          arrowEl.className = "ml-route-arrow";
          arrowEl.style.color = r.color || "#ffffff";
          arrowEl.style.transform = `rotate(${arr.bearing}deg)`;
          arrowEl.textContent = "▲";
          mapCtx.addMarker([arr.lng, arr.lat], arrowEl);
        });
      });
    }

    if (localState.showShops) {
      shopFeatures.forEach((f) => {
        const p = f.properties;
        const el = document.createElement("button");
        el.type = "button";
        el.className = `ml-shop-pin ${esc(p.shop_status || (p.is_me ? "me" : "surplus"))}`;
        el.textContent = p.is_me ? `${p.name} (Your Shop)` : p.name;
        const topLines = (p.top_items || [])
          .map((it) => `<div>• ${esc(it.product_name)}: <strong>${esc(formatQty(it.available_stock, it.unit))}</strong></div>`)
          .join("");
        const needLines = (p.needed_items || [])
          .map((it) => `<div style="color:#b42318">• Needs ${esc(it.product_name)}: <strong>${esc(formatQty(it.shortage_qty, it.unit))}</strong></div>`)
          .join("");
        mapCtx.addMarker(
          f.geometry.coordinates,
          el,
          `<div style="min-width:210px;font-size:12px;line-height:1.45">
            <strong>${esc(p.name)}</strong> (${esc(p.city || "")})<br/>
            <span style="color:#4b5563">${esc(p.address || "")} · ${esc(p.distance_km)} km away</span><br/>
            <span>Status: <strong>${esc((p.shop_status || "").replace("_", " "))}</strong> · Est. delivery: ₹${esc(p.estimated_delivery_cost_inr ?? 0)}</span><br/>
            <span>Available stock: ${esc(p.total_stock_units ?? 0)}u · Opportunities: ${esc(p.transfer_opportunities_count ?? 0)}</span>
            ${topLines ? `<div style="margin-top:5px;padding-top:5px;border-top:1px solid #e5e7eb"><strong>Available</strong>${topLines}</div>` : ""}
            ${needLines ? `<div style="margin-top:4px">${needLines}</div>` : ""}
          </div>`
        );
      });
    }

    if (localState.showVehicles && localState.mapTab !== "heatmap") {
      (data.vehicles_geojson?.features || []).forEach((f) => {
        const p = f.properties;
        const match = deliveries.find((d) => d.transaction_id === p.transaction_id);
        const isInc = match?.direction === "incoming";
        const el = document.createElement("button");
        el.type = "button";
        el.className = `ml-vehicle-pin ${p.status_label === "Delayed" ? "delayed" : p.status_label === "Delivered" ? "delivered" : isInc ? "incoming" : ""}`;
        el.textContent = p.delivery_id;
        mapCtx.addMarker(
          f.geometry.coordinates,
          el,
          `<strong>${esc(p.delivery_id)}</strong> (${esc(p.status_label)})<br/>${esc(p.product_name)}: ${esc(formatQty(p.quantity, p.unit))}<br/>${esc(p.origin_shop)} &rarr; ${esc(p.destination_shop)}<br/>ETA: ${esc(p.eta_label)}`
        );
      });
    }

    const allFitCoords = [
      ...(data.shops_geojson?.features || []).map((f) => f.geometry.coordinates),
      ...(activeRouteGeo?.features || []).flatMap((f) => f.geometry.coordinates),
    ];
    const routeOnlyCoords = (activeRouteGeo?.features || []).flatMap((f) => f.geometry.coordinates);
    if (localState.mapTab === "routes" && routeOnlyCoords.length > 1) {
      mapCtx.fitCoordinates(routeOnlyCoords, { top: 64, bottom: 82, left: 324, right: 72 }, 13.5);
    } else if (allFitCoords.length > 1) {
      mapCtx.fitCoordinates(allFitCoords);
    }

    root.querySelectorAll(".delivery-row").forEach((row) =>
      row.addEventListener("click", () => {
        localState.selectedTxId = row.dataset.tx;
        root.querySelectorAll(".delivery-row").forEach((r) => r.classList.toggle("active", r === row));
        const dlv = deliveries.find((d) => d.transaction_id === row.dataset.tx);
        if (dlv?.center) map.easeTo({ center: dlv.center, zoom: 13 });
      })
    );

    root.querySelectorAll(".route-plan-row").forEach((row) =>
      row.addEventListener("click", () => {
        localState.selectedRouteId = row.dataset.routeId;
        const routeObj = (plan?.routes || []).find((r) => r.route_id === row.dataset.routeId);
        if (routeObj?.coordinates?.length) {
          mapCtx?.fitCoordinates(routeObj.coordinates, { top: 64, bottom: 82, left: 324, right: 72 }, 13.5);
        }
        root.querySelectorAll(".route-plan-row").forEach((r) => {
          r.style.borderColor = r === row ? "var(--green)" : "var(--border)";
          r.style.background = r === row ? "var(--surface-soft)" : "var(--surface)";
        });
      })
    );

    root.querySelector("#tr-zoom-in")?.addEventListener("click", () => map.zoomIn());
    root.querySelector("#tr-zoom-out")?.addEventListener("click", () => map.zoomOut());
    root.querySelector("#tr-reset-orient")?.addEventListener("click", () => mapCtx?.resetOrientation());
    root.querySelector("#tr-fit-all")?.addEventListener("click", () => mapCtx?.fitCoordinates(allFitCoords));
    root.querySelector("#tr-center-me")?.addEventListener("click", () => map.easeTo({ center: [shopLon, shopLat], zoom: 12.8 }));
    wireCarousels(root);
    animateCounters(root);
  }

  await refresh();
  return { destroy };
}

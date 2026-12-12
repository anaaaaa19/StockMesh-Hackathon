import { createStockMeshMap } from "/geo-assets/maplibre_shared.js";

const get = id => document.getElementById("geo-" + id);
const colors = { surplus: "#176b58", shortage: "#a53d2a", balanced: "#335973",
  stale: "#805718", missing: "#546670", mixed: "#62467e", supplier: "#315f96",
  depot: "#533a78", route_stop: "#533a78", candidate: "#487c82", allocation: "#087c66",
  procurement: "#315f96", vehicle_route: "#7c3aed", transaction_transfer: "#06b6d4",
  transaction_procurement: "#315f96", intensity: "#ac492c", cell: "#815c99", opportunity: "#a76b27" };
const symbols = { surplus: "+", shortage: "−", balanced: "=", mixed: "±",
  missing: "?", stale: "?", supplier: "S", depot: "D", route_stop: "•" };
const filters = ["product", "category", "name", "radius", "horizon", "freshness", "start", "end", "metric", "transaction"];

let mapCtx = null;
let credentials = null;
let request = null;
let layers = {};
let preview = [];
let refreshTimer;
let firstFit = false;

function label(value) {
  return typeof value === "string" ? value.replaceAll("_", " ") : String(value ?? "—");
}

function node(tag, value) {
  const element = document.createElement(tag);
  element.textContent = label(value);
  return element;
}

function status(message, error = false) {
  get("status").textContent = message;
  get("status").classList.toggle("error", error);
}

function enabled(name) {
  return get("layers").querySelector(`input[value="${name}"]`).checked;
}

function zoomBounds() {
  if (!mapCtx?.map || !firstFit) return {};
  const bounds = mapCtx.map.getBounds();
  const normalize = angle => ((angle + 180) % 360 + 360) % 360 - 180;
  const whole = bounds.getEast() - bounds.getWest() >= 359;
  const round = number => Number(number.toFixed(5));
  return {
    west: whole ? -180 : round(normalize(bounds.getWest())),
    east: whole ? 180 : round(normalize(bounds.getEast())),
    south: round(Math.max(-90, bounds.getSouth())),
    north: round(Math.min(90, bounds.getNorth())),
  };
}

function query(kind) {
  const result = new URLSearchParams(zoomBounds());
  const names = { product: "product_id", category: "category", horizon: "horizon", freshness: "freshness" };
  for (const [id, key] of Object.entries(names)) {
    if (get(id).value && (kind !== "transactions" || id !== "freshness")) result.set(key, get(id).value);
  }
  if (get("start").value && get("end").value) {
    result.set("start", get("start").value);
    result.set("end", get("end").value);
  }
  if (kind === "businesses") {
    if (get("name").value) result.set("name", get("name").value);
    if (credentials.admin && Number(get("radius").value) > 0 && mapCtx?.map) {
      const center = mapCtx.map.getCenter();
      result.set("radius_km", get("radius").value);
      result.set("latitude", center.lat);
      result.set("longitude", center.lng);
    }
  }
  if (["heat", "cells", "opportunities"].includes(kind)) result.set("metric", get("metric").value);
  if (kind === "cells" && credentials.admin) result.set("grouped", "true");
  if (kind === "transactions" && get("transaction").value) result.set("status", get("transaction").value);
  return result;
}

async function fetchJSON(path, who, options = {}) {
  const headers = who.admin ? { "X-Admin-Token": who.token } : { Authorization: `Bearer ${who.token}` };
  const reply = await fetch(path, { ...options, cache: "no-store", headers: { ...headers, ...options.headers } });
  const body = await reply.json();
  if (!reply.ok) throw new Error(typeof body.detail === "string" ? body.detail : `Request failed (${reply.status})`);
  return body;
}

async function ensureMap() {
  if (mapCtx) return mapCtx;
  mapCtx = await createStockMeshMap(get("map"), { center: [73.8567, 18.52], zoom: 12 });
  const { map } = mapCtx;
  const empty = { type: "FeatureCollection", features: [] };
  mapCtx.setGeoJSON("geo-polygons", empty);
  mapCtx.setGeoJSON("geo-lines", empty);
  mapCtx.setGeoJSON("geo-heat", empty);

  map.addLayer({
    id: "geo-polygons-fill",
    type: "fill",
    source: "geo-polygons",
    paint: { "fill-color": ["get", "color"], "fill-opacity": ["get", "opacity"] },
  });
  map.addLayer({
    id: "geo-lines-solid",
    type: "line",
    source: "geo-lines",
    filter: ["!=", ["get", "dashed"], true],
    paint: { "line-color": ["get", "color"], "line-width": 3 },
  });
  map.addLayer({
    id: "geo-lines-dashed",
    type: "line",
    source: "geo-lines",
    filter: ["==", ["get", "dashed"], true],
    paint: { "line-color": ["get", "color"], "line-width": 2.5, "line-dasharray": [2, 2] },
  });
  map.addLayer({
    id: "geo-heat-layer",
    type: "heatmap",
    source: "geo-heat",
    paint: {
      "heatmap-weight": ["coalesce", ["get", "intensity"], 0.5],
      "heatmap-intensity": 1.2,
      "heatmap-radius": 28,
      "heatmap-color": [
        "interpolate", ["linear"], ["heatmap-density"],
        0, "rgba(33,102,172,0)",
        0.25, "#67e8f9",
        0.5, "#3b82f6",
        0.75, "#7c3aed",
        1, "#f97316"
      ],
      "heatmap-opacity": 0.78,
    },
  });

  map.on("moveend", () => { render(); if (firstFit) schedule(); });
  return mapCtx;
}

async function load() {
  if (!credentials) return;
  await ensureMap();
  request?.abort();
  request = new AbortController();
  const current = request, who = credentials;
  status("Loading map layers…");
  const wanted = { businesses: "businesses" };
  if (enabled("heat")) wanted.heat = "heat";
  if (enabled("cells")) wanted.cells = who.admin ? "heat" : "neighbourhood";
  if (enabled("opportunities")) wanted.opportunities = "opportunities";
  if (enabled("transactions")) wanted.transactions = "transactions";
  const results = await Promise.allSettled(Object.entries(wanted).map(async ([kind, path]) =>
    [kind, await fetchJSON(`${who.prefix}/${path}?${query(kind)}`, who, { signal: current.signal })]
  ));
  if (current.signal.aborted || who !== credentials) return;
  layers = Object.fromEntries(results.filter(result => result.status === "fulfilled").map(result => result.value));
  const errors = results.filter(result => result.status === "rejected").map(result => result.reason.message);
  if (errors.length) status(errors[0], true);
  render();
  if (!firstFit && Object.keys(layers).length) {
    firstFit = true;
    const points = layers.businesses?.features.filter(item => item.geometry.type === "Point") ?? [];
    if (mapCtx && points.length) mapCtx.fitCoordinates(points.map(item => item.geometry.coordinates));
  }
  const active = layers.heat?.metadata ?? layers.cells?.metadata ?? layers.opportunities?.metadata;
  get("heat-legend").textContent = active
    ? `Intensity 0–1 · ${active.legend?.normalization || "whole-cell severity bands"}. Participating businesses only. Heat smoothing is visual.`
    : "";
  if (!errors.length) {
    const diagnostics = [...new Set(Object.values(layers).map(value => value.metadata?.diagnostic).filter(Boolean))];
    const provenance = layers.businesses?.metadata.spatial_backend;
    const missing = layers.businesses?.metadata.missing_locations;
    const more = Object.values(layers).some(value => value.metadata?.has_more);
    status(`${visibleFeatures().length} visible features${provenance ? ` · ${label(provenance)}` : ""}${missing ? ` · ${missing} missing coordinates` : ""}${more ? " · Zoom in for additional results" : ""}${diagnostics.length ? ` · ${diagnostics.join(" · ")}` : ""}`);
  }
}

function schedule() {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(load, 300);
}

function visibleFeatures() {
  const selected = [];
  if (enabled("shops")) selected.push(...(layers.businesses?.features ?? []));
  for (const [source, control] of [["heat", "heat"], ["cells", "cells"], ["opportunities", "opportunities"], ["transactions", "transactions"]]) {
    if (enabled(control)) selected.push(...(layers[source]?.features ?? []).filter(showRoute));
  }
  const controls = { candidate: "candidates", allocation: "allocations", procurement: "procurement",
    supplier: "procurement", vehicle_route: "routes", route_stop: "routes", depot: "routes" };
  const product = Number(get("product").value);
  const category = get("category").value.trim().toLowerCase();
  selected.push(...preview.filter(feature => {
    const prop = feature.properties;
    return controls[prop.kind] && enabled(controls[prop.kind])
      && (!product || !prop.canonical_product_id || prop.canonical_product_id === product)
      && (!category || !prop.category || prop.category.toLowerCase() === category);
  }));
  return selected;
}

function showRoute(feature) {
  return !["vehicle_route", "depot", "route_stop"].includes(feature.properties.kind) || enabled("routes");
}

function rows(feature) {
  const p = feature.properties;
  if (p.products?.length) {
    return p.products.map(item => [
      p.label, "Business", item.freshness, item.product_name,
      `On hand ${item.observed_stock ?? "—"}; shortage ${item.shortage ?? "—"}; surplus ${item.surplus ?? "—"} ${item.unit ?? ""}`,
    ]);
  }
  const value = p.quantity ?? p.value;
  const detail = value != null ? `${value} ${p.unit || ""}`
    : p.participation_band ? `${p.participation_band} businesses · ${label(p.severity_band)} severity`
    : p.geometry_provenance ?? p.geometry_warning ?? (p.participants != null ? `${p.participants} businesses` : "—");
  return [[p.label || feature.id, p.kind, p.status || p.freshness, p.product_name ?? p.canonical_product_id, detail]];
}

function contentsElement(feature) {
  const div = document.createElement("div");
  const p = feature.properties;
  div.append(node("strong", p.label || feature.id));
  for (const [, kind, statusText, product, detail] of rows(feature)) {
    div.append(node("p", `${label(kind)} · ${label(statusText)} · ${label(product)} · ${detail}`));
  }
  if (p.synthetic) div.append(node("small", "Synthetic demo data"));
  if (p.geometry_provenance) div.append(node("p", label(p.geometry_provenance)));
  if (p.forecast_as_of) div.append(node("p", `Forecast ${p.forecast_as_of} · ${label(p.freshness)}`));
  if (p.solver_status) div.append(node("p", `Solver ${p.solver_status}`));
  if (p.estimated_logistics_paise != null) div.append(node("p", `Estimated logistics ₹${(p.estimated_logistics_paise / 100).toFixed(2)}`));
  if (p.shop_order_landed_paise != null) div.append(node("p", `Estimated landed cost ₹${(p.shop_order_landed_paise / 100).toFixed(2)}`));
  if (p.distance_m != null && p.duration_seconds != null) {
    div.append(node("p", `${(p.distance_m / 1000).toFixed(2)} km · ${(p.duration_seconds / 60).toFixed(1)} min`));
  }
  if (p.arrival) div.append(node("p", `Stop ${p.sequence} · ${p.arrival}`));
  return div;
}

function render() {
  const features = visibleFeatures();
  get("rows").replaceChildren();
  const points = [], heatFeatures = [], lineFeatures = [], polygonFeatures = [];

  for (const feature of features) {
    for (const record of rows(feature)) {
      const row = document.createElement("tr");
      for (const value of record) row.append(node("td", value));
      get("rows").append(row);
    }
    const p = feature.properties;
    if (p.kind === "intensity" && p.intensity > 0) {
      heatFeatures.push(feature);
    } else if (feature.geometry.type === "Point") {
      points.push(feature);
    } else if (feature.geometry.type === "LineString") {
      const color = colors[p.kind] ?? "#41545e";
      const dashed = p.geometry_provenance !== "osrm_estimated_road";
      lineFeatures.push({
        type: "Feature",
        geometry: feature.geometry,
        properties: { ...p, color, dashed },
      });
    } else if (feature.geometry.type === "Polygon" || feature.geometry.type === "MultiPolygon") {
      const color = colors[p.kind] ?? "#815c99";
      const intensity = p.intensity ?? (p.severity_band === "high" ? 0.85 : p.severity_band === "moderate" ? 0.55 : 0.25);
      polygonFeatures.push({
        type: "Feature",
        geometry: feature.geometry,
        properties: { ...p, color, opacity: intensity * 0.45 },
      });
    }
  }

  if (mapCtx) {
    mapCtx.clearMarkers();
    mapCtx.setGeoJSON("geo-heat", { type: "FeatureCollection", features: heatFeatures });
    mapCtx.setGeoJSON("geo-lines", { type: "FeatureCollection", features: lineFeatures });
    mapCtx.setGeoJSON("geo-polygons", { type: "FeatureCollection", features: polygonFeatures });

    for (const feature of points) {
      const p = feature.properties;
      const state = p.kind === "shop" ? p.status : p.kind;
      const el = document.createElement("button");
      el.type = "button";
      el.className = "geo-mark";
      el.textContent = symbols[state] ?? "?";
      el.style.backgroundColor = colors[state] ?? colors.missing;
      el.style.width = el.style.height = "26px";
      el.style.border = "0";
      el.style.cursor = "pointer";
      el.title = `${p.label} · ${label(state)}`;
      el.setAttribute("aria-label", `${p.label} · ${label(state)}`);

      const marker = new globalThis.maplibregl.Marker({ element: el }).setLngLat(feature.geometry.coordinates);
      const popupNode = contentsElement(feature);
      const popup = new globalThis.maplibregl.Popup({ offset: 18 }).setDOMContent(popupNode);
      marker.setPopup(popup);
      marker.addTo(mapCtx.map);
      // Store cleanup
      mapCtx._extra = mapCtx._extra || [];
      mapCtx._extra.push(marker);
    }
    const origClear = mapCtx.clearMarkers.bind(mapCtx);
    if (!mapCtx._wrappedClear) {
      mapCtx._wrappedClear = true;
      mapCtx.clearMarkers = () => {
        origClear();
        while (mapCtx._extra?.length) mapCtx._extra.pop().remove();
      };
    }
  }

  globalThis.__geoMapMeta = {
    engine: "maplibre-gl",
    lineCount: lineFeatures.length,
    heatCount: heatFeatures.length,
    markerCount: points.length,
  };

  if (!get("rows").children.length) {
    const row = document.createElement("tr"), cell = node("td", "No features for the current filters.");
    cell.colSpan = 5;
    row.append(cell);
    get("rows").append(row);
  }
}

get("scope").addEventListener("change", () => {
  const admin = get("scope").value === "admin";
  get("shop").disabled = admin;
  get("radius").disabled = !admin;
});
get("scope").dispatchEvent(new Event("change"));
get("connect").addEventListener("submit", event => {
  event.preventDefault();
  const admin = get("scope").value === "admin", shop = Number(get("shop").value);
  credentials = { admin, token: get("token").value, prefix: admin ? "/admin/geo" : `/shops/${shop}/geo` };
  get("token").value = "";
  get("preview-panel").hidden = !admin;
  get("preview-json").value = "";
  get("rejections").replaceChildren();
  get("refresh").disabled = false;
  layers = {};
  preview = [];
  firstFit = false;
  render();
  load();
});
get("refresh").addEventListener("click", load);
for (const id of filters) get(id).addEventListener("change", schedule);
get("name").addEventListener("input", schedule);
get("layers").addEventListener("change", () => { render(); schedule(); });
get("clear-preview").addEventListener("click", () => { preview = []; get("rejections").replaceChildren(); render(); });
get("preview").addEventListener("click", async () => {
  if (!credentials?.admin) return;
  const who = credentials;
  get("preview").disabled = true;
  status("Computing read-only planning preview…");
  try {
    const result = await fetchJSON("/admin/geo/preview", who, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ planning: JSON.parse(get("preview-json").value), filters: Object.fromEntries(query("preview")) }),
    });
    if (who !== credentials) return;
    preview = result.features;
    get("rejections").replaceChildren(...(result.metadata.rejected_pairs ?? []).map(item =>
      node("li", `${item.supplying_shop_product_id} → ${item.receiving_shop_product_id}: ${item.reasons.join(", ")}`)
    ));
    render();
    status(`Planning preview · ${preview.length} features · routing ${label(result.metadata.routing_status)}`);
  } catch (error) {
    if (who === credentials) status(error.message, true);
  } finally {
    get("preview").disabled = false;
  }
});

ensureMap().catch(err => status(err.message, true));
setInterval(() => { if (credentials && !document.hidden) load(); }, 60_000);

import { createStockMeshMap } from "/geo-assets/maplibre_shared.js";
import { createRegistrationWizard } from "/geo-assets/kirana_wizard.js";
import { renderTransportDashboard } from "/geo-assets/kirana_transport.js";

const state = {
  authenticated: false,
  expiresAt: null,
  shop: null,
  view: "home",
  overviewRange: 7,
  inventoryTab: "all",
  inventorySearch: "",
  inventoryCategory: "",
  inventoryExpiryFilter: "all",
  inventoryMaxPrice: "",
  inventorySortBy: "name",
  inventorySortDir: "asc",
  inventoryPage: 1,
  inventorySelected: new Set(),
  predictionHorizon: 14,
  predictionGrain: "day",
  buyTab: "suggested",
  buyStatusFilter: "all",
  nearbyTab: "nearby",
  nearbyStyleMode: "local",
  nearbySearch: "",
  nearbyProductId: "",
  nearbyCategory: "",
  nearbyMinQty: "",
  nearbyMaxPrice: "",
  nearbySort: "distance",
  nearbyRadius: 35,
  ordersTab: "incoming",
  financeRange: "30d",
  financeStart: "",
  financeEnd: "",
  financeTxQuery: "",
  financeTxCategory: "all",
  analyticsTab: "overview",
  pendingPrefill: null,
  charts: {},
  mapCtx: null,
  transportHandle: null,
  wizardHandle: null,
  overviewCache: null,
  inventoryCache: null,
};

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function formatINR(paiseOrRupees, { isPaise = true, decimals = 0 } = {}) {
  if (paiseOrRupees === null || paiseOrRupees === undefined || Number.isNaN(Number(paiseOrRupees))) {
    return "Not available";
  }
  const rupees = isPaise ? Number(paiseOrRupees) / 100 : Number(paiseOrRupees);
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  }).format(rupees);
}

function formatQty(val, unit = "") {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "--";
  const num = Number(val);
  const formatted = Number.isInteger(num) ? num.toLocaleString("en-IN") : num.toFixed(1);
  return unit ? `${formatted} ${unit}` : formatted;
}

function greetingForNow(ownerName) {
  const hour = new Date().getHours();
  const base = hour < 12 ? "Good Morning" : hour < 17 ? "Good Afternoon" : "Good Evening";
  const who = ownerName && ownerName.trim() ? ownerName.trim() : "Shopkeeper";
  return `${base}, ${who}!`;
}

function todayLabel() {
  return new Date().toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
}

function destroyViews() {
  Object.values(state.charts).forEach((chart) => {
    try { chart.destroy(); } catch { /* ignore */ }
  });
  state.charts = {};
  if (state.mapCtx) {
    state.mapCtx.destroy();
    state.mapCtx = null;
  }
  if (state.transportHandle) {
    state.transportHandle.destroy();
    state.transportHandle = null;
  }
}

async function apiFetch(url, options = {}) {
  const response = await fetch(url, {
    credentials: "same-origin",
    headers: {
      ...(options.body && !(options.body instanceof FormData) ? { "Content-Type": "application/json" } : {}),
      ...(options.headers || {}),
    },
    ...options,
  });

  if (response.status === 401 && !url.startsWith("/auth/")) {
    showSetupScreen("Your shop session expired. Please sign in again.");
    throw new Error("Session expired");
  }

  const contentType = response.headers.get("content-type") || "";
  const payload = contentType.includes("application/json")
    ? await response.json().catch(() => ({}))
    : await response.text().catch(() => "");

  if (!response.ok) {
    const detail = typeof payload === "object" && payload && payload.detail ? payload.detail : `Request failed (${response.status})`;
    throw new Error(detail);
  }
  return payload;
}

function showSetupScreen(message = "") {
  state.authenticated = false;
  state.shop = null;
  destroyViews();
  $("#app-shell").hidden = true;
  $("#setup-screen").hidden = false;
  $("#auth-landing").hidden = false;
  $("#register-wizard").hidden = true;
  if (state.wizardHandle) {
    state.wizardHandle.destroy();
    state.wizardHandle = null;
  }
  const errEl = $("#setup-error");
  if (message) {
    errEl.textContent = message;
    errEl.hidden = false;
  } else {
    errEl.hidden = true;
  }
}

function openRegistrationWizard() {
  $("#auth-landing").hidden = true;
  const wizEl = $("#register-wizard");
  wizEl.hidden = false;
  state.wizardHandle = createRegistrationWizard({
    container: wizEl,
    onBackToLogin: () => showSetupScreen(""),
    onRegisteredLoginPrefill: (shopId, apiKey) => {
      showSetupScreen("");
      $("#setup-shop-id").value = String(shopId);
      $("#setup-api-key").value = apiKey;
      const err = $("#setup-error");
      err.className = "notice";
      err.textContent = `Shop #${shopId} is ready! Click "Login to Your Shop" below to open your dashboard.`;
      err.hidden = false;
    },
  });
}

function showAppShell() {
  if (state.wizardHandle) {
    state.wizardHandle.destroy();
    state.wizardHandle = null;
  }
  $("#setup-screen").hidden = true;
  $("#app-shell").hidden = false;
  const shop = state.shop || {};
  $("#topbar-shop-name").textContent = (shop.name || `Shop #${shop.shop_id || "--"}`).replace("[DEMO DATA] ", "");
  $("#topbar-shop-meta").textContent = `Shop ID: ${shop.shop_id || "--"} · ${shop.city || "India"}`;
  const badge = $("#topbar-mode-badge");
  badge.hidden = false;
  if (shop.is_synthetic) {
    badge.className = "mode-badge demo";
    badge.textContent = "DEMO MODE";
  } else {
    badge.className = "mode-badge live";
    badge.textContent = "REAL SHOP";
  }
  const letter = (shop.owner_name || shop.name || "S").replace("[DEMO DATA] ", "").trim().charAt(0).toUpperCase() || "S";
  $("#avatar-btn").textContent = letter;
}

function showToast(message, tone = "success", durationMs = 3200) {
  const root = $("#toast-root");
  if (!root || !message) return;
  const el = document.createElement("div");
  el.className = `toast ${tone}`;
  el.textContent = message;
  root.appendChild(el);
  setTimeout(() => el.remove(), durationMs);
}

async function withBusyButton(btn, fn) {
  if (!btn) return fn();
  btn.disabled = true;
  btn.classList.add("is-loading");
  try {
    return await fn();
  } finally {
    btn.disabled = false;
    btn.classList.remove("is-loading");
  }
}

function navigateWithPrefill(view, prefill = null) {
  state.pendingPrefill = prefill;
  return navigate(view);
}

function consumePrefill(targetView) {
  if (!state.pendingPrefill || state.pendingPrefill.target !== targetView) return null;
  const p = state.pendingPrefill;
  state.pendingPrefill = null;
  return p;
}

function openModal(title, bodyHtml, onBind = null, { wide = false } = {}) {
  const backdrop = $("#modal-backdrop");
  const modal = $("#modal");
  modal.classList.toggle("modal-wide", Boolean(wide));
  modal.innerHTML = `
    <div class="modal-head">
      <h2 id="modal-title" style="font-size: 19px;">${esc(title)}</h2>
      <button type="button" class="btn secondary sm" id="modal-close-btn">Close</button>
    </div>
    <div id="modal-body">${bodyHtml}</div>
  `;
  backdrop.hidden = false;
  $("#modal-close-btn", modal).addEventListener("click", closeModal);
  if (onBind) onBind(modal);
}

function closeModal() {
  $("#modal-backdrop").hidden = true;
  const modal = $("#modal");
  modal.classList.remove("modal-wide");
  modal.innerHTML = "";
}

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && $("#modal-backdrop") && !$("#modal-backdrop").hidden) {
    closeModal();
  }
});

function setActiveNav(view) {
  state.view = view;
  $$("#sidebar-nav .nav-item, .sidebar-footer .nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === view);
  });
  $$(".mobile-nav button").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === view);
  });
  $("#sidebar").classList.remove("open");
}

function statusPill(label, tone = "grey") {
  const dot = tone === "green" ? "●" : tone === "orange" ? "▲" : tone === "red" ? "!" : "●";
  return `<span class="pill ${esc(tone)}"><span>${dot}</span><span>${esc(label)}</span></span>`;
}

function setLoading(title = "Loading...") {
  destroyViews();
  $("#view-root").innerHTML = `
    <div aria-busy="true" aria-label="${esc(title)}" style="display:grid;gap:16px">
      <div style="display:flex;justify-content:space-between;align-items:center">
        <div class="skeleton-block" style="width:220px;height:28px"></div>
        <div class="skeleton-block" style="width:160px;height:32px"></div>
      </div>
      <div class="kpi-grid">
        <div class="skeleton-block" style="height:86px"></div>
        <div class="skeleton-block" style="height:86px"></div>
        <div class="skeleton-block" style="height:86px"></div>
        <div class="skeleton-block" style="height:86px"></div>
      </div>
      <div class="skeleton-block" style="height:260px"></div>
      <div style="font-size:12.5px;color:var(--muted)">Fetching latest shop records...</div>
    </div>
  `;
}

function renderErrorCard(message, retryFn) {
  $("#view-root").innerHTML = `
    <div class="card">
      <div class="notice error">${esc(message)}</div>
      <button type="button" class="btn secondary" id="retry-view-btn">Try Again</button>
    </div>
  `;
  $("#retry-view-btn")?.addEventListener("click", retryFn);
}

async function navigate(view) {
  setActiveNav(view);
  if (view === "home") return renderHome();
  if (view === "inventory") return renderInventory();
  if (view === "predictions") return renderPredictions();
  if (view === "buy") return renderBuyStock();
  if (view === "nearby") return renderNearby();
  if (view === "orders") return renderOrders();
  if (view === "transport") return renderTransport();
  if (view === "finances") return renderFinances();
  if (view === "insights") return renderInsights();
  if (view === "settings") return renderSettings();
}

/* ==================== DATA ENTRY MODALS ==================== */

async function ensureInventoryList() {
  if (!state.inventoryCache) {
    state.inventoryCache = await apiFetch(`/shops/${state.shop.shop_id}/kirana/inventory`);
  }
  return state.inventoryCache.products || [];
}

async function openStockOperationModal(defaultOp = "sale", preselectedSpId = null) {
  const products = await ensureInventoryList().catch(() => []);
  if (!products.length) {
    openModal("No Products Yet", `<p style="color:var(--muted)">Add a product first using "+ Add Product".</p>`);
    return;
  }
  const titleMap = { sale: "Record Sale", purchase: "Add Stock Received", waste: "Record Damaged / Wasted Stock" };
  const optionsHtml = products
    .map(
      (p) =>
        `<option value="${p.shop_product_id}" data-price="${p.selling_price}" ${Number(preselectedSpId) === Number(p.shop_product_id) ? "selected" : ""}>${esc(p.product_name)} (${formatQty(p.stock_available, p.unit)} avail · ₹${p.selling_price})</option>`
    )
    .join("");

  openModal(
    titleMap[defaultOp] || "Update Stock",
    `
    <form id="stock-op-form" class="form-stack">
      <div id="stock-op-msg" class="notice error" hidden></div>
      <label class="field">
        <span>Action</span>
        <select id="op-type">
          <option value="sale" ${defaultOp === "sale" ? "selected" : ""}>Customer Sale (Stock Out)</option>
          <option value="purchase" ${defaultOp === "purchase" ? "selected" : ""}>Stock Received / Added (Stock In)</option>
          <option value="waste" ${defaultOp === "waste" ? "selected" : ""}>Wasted / Damaged Stock</option>
        </select>
      </label>
      <label class="field">
        <span>Product</span>
        <select id="op-product">${optionsHtml}</select>
      </label>
      <div class="form-row-2">
        <label class="field">
          <span>Quantity</span>
          <input id="op-qty" type="number" step="0.1" min="0.1" value="1" required />
        </label>
        <div class="field">
          <span>Calculated Total</span>
          <div id="op-total-preview" style="padding:9px 12px;border:1px solid var(--border);border-radius:10px;background:var(--surface-soft);color:var(--text);font-weight:700">₹0</div>
        </div>
      </div>
      <label class="field">
        <span>Note (optional)</span>
        <input id="op-note" type="text" placeholder="e.g. Counter sale" maxlength="200" />
      </label>
      <button type="submit" class="btn">Save Record</button>
    </form>
  `,
    (modal) => {
      const updateTotal = () => {
        const sel = $("#op-product", modal);
        const price = Number(sel.options[sel.selectedIndex]?.dataset.price || 0);
        const qty = Number($("#op-qty", modal).value || 0);
        const op = $("#op-type", modal).value;
        $("#op-total-preview", modal).textContent = op === "sale" ? formatINR(price * qty, { isPaise: false }) : "Stock update";
      };
      $("#op-product", modal).addEventListener("change", updateTotal);
      $("#op-qty", modal).addEventListener("input", updateTotal);
      $("#op-type", modal).addEventListener("change", updateTotal);
      updateTotal();

      $("#stock-op-form", modal).addEventListener("submit", async (event) => {
        event.preventDefault();
        const op = $("#op-type", modal).value;
        const spId = $("#op-product", modal).value;
        const qty = Number($("#op-qty", modal).value);
        const note = $("#op-note", modal).value.trim() || `${op} recorded in StockMesh`;
        try {
          await apiFetch(`/shops/${state.shop.shop_id}/inventory/${spId}/operations`, {
            method: "POST",
            body: JSON.stringify({
              operation: op,
              quantity: qty,
              idempotency_key: `kirana-${op}-${spId}-${Date.now()}`,
              note,
            }),
          });
          state.inventoryCache = null;
          state.overviewCache = null;
          closeModal();
          navigate(state.view);
        } catch (err) {
          const msg = $("#stock-op-msg", modal);
          msg.textContent = err.message;
          msg.hidden = false;
        }
      });
    }
  );
}

function openAddProductModal(existing = null) {
  const isEdit = Boolean(existing);
  openModal(
    isEdit ? `Edit ${existing.product_name}` : "Add New Product",
    `
    <form id="prod-crud-form" class="form-stack">
      <div id="prod-crud-msg" class="notice error" hidden></div>
      <div class="form-row-2">
        <label class="field"><span>Product Name *</span><input id="pr-name" type="text" value="${esc(existing?.product_name || "")}" required /></label>
        <label class="field"><span>Category</span><input id="pr-cat" type="text" value="${esc(existing?.category || "general")}" ${isEdit ? "disabled" : ""} /></label>
      </div>
      <div class="form-row-2">
        <label class="field"><span>Unit</span><input id="pr-unit" type="text" value="${esc(existing?.unit || "packet")}" /></label>
        <label class="field"><span>Min. Stock to Keep</span><input id="pr-min" type="number" min="0" step="1" value="${esc(existing?.min_stock_to_keep ?? 5)}" required /></label>
      </div>
      <div class="form-row-2">
        <label class="field"><span>Purchase Price (₹)</span><input id="pr-cost" type="number" min="0" step="0.5" value="${esc(existing?.purchase_price ?? 40)}" required /></label>
        <label class="field"><span>Selling Price (₹)</span><input id="pr-price" type="number" min="0" step="0.5" value="${esc(existing?.selling_price ?? 50)}" required /></label>
      </div>
      ${
        !isEdit
          ? `<div class="form-row-2">
              <label class="field"><span>Opening Stock</span><input id="pr-stock" type="number" min="0" step="1" value="10" required /></label>
              <label class="field"><span>Expiry Date (optional)</span><input id="pr-exp" type="date" /></label>
            </div>`
          : ""
      }
      <button type="submit" class="btn">${isEdit ? "Save Changes" : "Add Product to Inventory"}</button>
    </form>
  `,
    (modal) => {
      $("#prod-crud-form", modal).addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          if (isEdit) {
            await apiFetch(`/shops/${state.shop.shop_id}/kirana/products/${existing.shop_product_id}`, {
              method: "PATCH",
              body: JSON.stringify({
                product_name: $("#pr-name", modal).value.trim(),
                unit: $("#pr-unit", modal).value.trim() || "packet",
                reorder_point: Number($("#pr-min", modal).value),
                purchase_price: Number($("#pr-cost", modal).value),
                selling_price: Number($("#pr-price", modal).value),
              }),
            });
          } else {
            await apiFetch(`/shops/${state.shop.shop_id}/kirana/products`, {
              method: "POST",
              body: JSON.stringify({
                product_name: $("#pr-name", modal).value.trim(),
                category: $("#pr-cat", modal).value.trim() || "general",
                unit: $("#pr-unit", modal).value.trim() || "packet",
                reorder_point: Number($("#pr-min", modal).value),
                purchase_price: Number($("#pr-cost", modal).value),
                selling_price: Number($("#pr-price", modal).value),
                opening_stock: Number($("#pr-stock", modal).value || 0),
                expiry_date: $("#pr-exp", modal).value || null,
              }),
            });
          }
          state.inventoryCache = null;
          state.overviewCache = null;
          closeModal();
          navigate(state.view);
        } catch (err) {
          const m = $("#prod-crud-msg", modal);
          m.textContent = err.message;
          m.hidden = false;
        }
      });
    }
  );
}

function openCsvUploadModal(kind = "sales") {
  const isInv = kind === "inventory";
  openModal(
    isInv ? "Import Inventory Catalogue CSV" : "Upload Daily Sales CSV",
    `
    <form id="csv-upload-form" class="form-stack">
      <div id="csv-msg" class="notice" hidden></div>
      <p style="font-size:13px;color:var(--muted)">
        ${isInv ? "Columns: product_name, category, unit, opening_stock, purchase_price, selling_price, reorder_point, expiry_date" : "Upload a CSV file containing sales dates, product names or SKUs, and quantities sold."}
      </p>
      <label class="field">
        <span>Choose CSV File</span>
        <input id="csv-file-input" type="file" accept=".csv,text/csv" required />
      </label>
      <button type="submit" class="btn">Upload &amp; Import</button>
    </form>
  `,
    (modal) => {
      $("#csv-upload-form", modal).addEventListener("submit", async (event) => {
        event.preventDefault();
        const file = $("#csv-file-input", modal).files?.[0];
        if (!file) return;
        const formData = new FormData();
        formData.append("file", file);
        const msg = $("#csv-msg", modal);
        try {
          const url = isInv
            ? `/shops/${state.shop.shop_id}/kirana/inventory/import-csv`
            : `/shops/${state.shop.shop_id}/sales/import`;
          const res = await apiFetch(url, { method: "POST", body: formData });
          msg.className = res.rejected_rows > 0 && !(res.accepted_rows > 0) ? "notice error" : "notice";
          if (isInv) {
            const errs = res.errors || [];
            msg.innerHTML = `<div>Added <strong>${esc(res.inserted)}</strong> products, updated <strong>${esc(res.updated)}</strong>.${errs.length ? ` Rejected: <strong>${errs.length}</strong>.` : ""}</div>`
              + (errs.length ? `<ul style="margin:6px 0 0 18px;font-size:12px">${errs.slice(0, 6).map((e) => `<li>${esc(typeof e === "string" ? e : JSON.stringify(e))}</li>`).join("")}</ul>` : "");
          } else {
            const errs = res.validation_errors || [];
            msg.innerHTML = `<div>Accepted <strong>${esc(res.accepted_rows ?? 0)}</strong> sales rows.${res.rejected_rows ? ` Quarantined invalid rows: <strong>${esc(res.rejected_rows)}</strong>.` : ""}</div>`
              + (errs.length ? `<ul style="margin:6px 0 0 18px;font-size:12px">${errs.slice(0, 6).map((e) => `<li>${esc(e)}</li>`).join("")}</ul>` : "");
          }
          msg.hidden = false;
          state.inventoryCache = null;
          state.overviewCache = null;
        } catch (err) {
          msg.className = "notice error";
          msg.textContent = err.message;
          msg.hidden = false;
        }
      });
    }
  );
}

/* ==================== 1. HOME OVERVIEW ==================== */

async function renderHome() {
  setLoading("Loading Shop Overview...");
  try {
    const data = await apiFetch(`/shops/${state.shop.shop_id}/kirana/overview`);
    state.overviewCache = data;
    state.shop = { ...state.shop, ...data.shop };
    showAppShell();
    updateNotificationBell(data.alerts || []);

    const s = data.summary || {};
    const changePct = s.todays_sales_change_pct;
    const trendBadge =
      changePct === null || changePct === undefined
        ? ""
        : `<span class="pill ${changePct >= 0 ? "green" : "orange"}">${changePct >= 0 ? "+" : ""}${changePct}% vs recent avg</span>`;

    const alertsHtml = (data.alerts || []).length
      ? data.alerts
          .slice(0, 5)
          .map(
            (a) => `
        <div class="suggestion-row orange">
          <div>
            <div style="font-weight:700">${esc(a.product_name || "Inventory Item")}</div>
            <div style="font-size:13px;color:var(--muted)">${esc(a.message)}</div>
          </div>
          <span class="pill orange">${esc(a.label || "Alert")}</span>
        </div>`
          )
          .join("")
      : `<div style="color:var(--muted);font-size:14px">All stocked products look healthy right now.</div>`;

    const suggestionsHtml = (data.suggestions || []).length
      ? data.suggestions
          .map(
            (sg) => `
        <div class="suggestion-row ${esc(sg.tone || "")}">
          <div>
            <div style="font-weight:700">${esc(sg.title)}</div>
            <div style="font-size:13px;color:var(--muted)">${esc(sg.detail)}</div>
          </div>
          <button type="button" class="btn soft-green sm" data-nav-target="${esc(sg.target_view || "buy")}">${esc(sg.action_label || "Open")}</button>
        </div>`
          )
          .join("")
      : `<div style="color:var(--muted);font-size:14px">No urgent suggestions right now.</div>`;

    const topSelling = data.top_selling || [];
    const activityHtml = (data.recent_activity || []).length
      ? data.recent_activity
          .map(
            (act) => `
        <div style="display:flex;justify-content:space-between;align-items:center;padding:8px 0;border-bottom:1px solid #edf2ef;gap:10px">
          <div>
            <div style="font-weight:600;font-size:14px">${esc(act.product_name)}</div>
            <div style="font-size:12px;color:var(--muted)">${esc(act.action)} · ${esc(String(act.occurred_at || "").slice(0, 10))}</div>
          </div>
          <span class="pill ${Number(act.quantity_delta) >= 0 ? "green" : "grey"}">${Number(act.quantity_delta) >= 0 ? "+" : ""}${formatQty(act.quantity_delta, act.unit)}</span>
        </div>`
          )
          .join("")
      : `<div style="color:var(--muted);font-size:14px">No recent stock activity recorded.</div>`;

    $("#view-root").innerHTML = `
      <div class="page-header">
        <div>
          <h1>${esc(greetingForNow(data.shop?.owner_name))}</h1>
          <div class="page-sub">Here's how your shop is doing as of ${esc(data.as_of_date || todayLabel())}.</div>
        </div>
        <div class="header-actions">
          <button type="button" class="btn" id="qa-add-sale">+ Add Sale</button>
          <button type="button" class="btn soft-green" id="qa-add-stock">+ Add Stock</button>
          <button type="button" class="btn secondary" id="qa-add-prod">+ Add Product</button>
          <button type="button" class="btn secondary" data-nav-target="nearby">Find Nearby Stock</button>
          <button type="button" class="btn secondary" data-nav-target="buy">Place Purchase Order</button>
        </div>
      </div>

      <section class="kpi-grid">
        <div class="kpi-card"><div class="kpi-icon">₹</div><div><div class="kpi-value">${esc(formatINR(s.todays_sales_paise))}</div><div class="kpi-label">Today's Sales</div>${changePct !== null && changePct !== undefined ? `<div class="kpi-meta">${changePct >= 0 ? "+" : ""}${changePct}% vs 7-day avg</div>` : ""}</div></div>
        <div class="kpi-card"><div class="kpi-icon">□</div><div><div class="kpi-value">${esc(formatINR(s.total_stock_value_paise))}</div><div class="kpi-label">Total Stock Value (${esc(s.total_products || 0)} items)</div></div></div>
        <div class="kpi-card tone-orange"><div class="kpi-icon">!</div><div><div class="kpi-value">${esc(s.products_running_low ?? 0)} / ${esc(s.expected_shortages ?? 0)}</div><div class="kpi-label">Running Low / Expected Shortages</div></div></div>
        <div class="kpi-card tone-purple"><div class="kpi-icon">#</div><div><div class="kpi-value">${esc(s.pending_orders ?? 0)}</div><div class="kpi-label">Pending Orders · Dues ${esc(formatINR(s.money_pending_paise))}</div></div></div>
      </section>

      <section class="grid-2">
        <div class="card"><div class="card-title"><span>Sales Trend (Last 7 Days)</span>${trendBadge}</div><div class="chart-box"><canvas id="home-sales-chart"></canvas></div></div>
        <div class="card"><div class="card-title"><span>Stock Overview</span></div><div class="chart-box"><canvas id="home-stock-donut"></canvas></div></div>
      </section>

      <section class="grid-even">
        <div class="card"><div class="card-title"><span>Top-Selling Products</span></div><div class="chart-box"><canvas id="home-top-chart"></canvas></div></div>
        <div class="card"><div class="card-title"><span>Your Shop Assistant</span><span class="pill green">${(data.suggestions || []).length} suggestions</span></div><div class="list-stack">${suggestionsHtml}</div></div>
      </section>

      <section class="grid-even">
        <div class="card"><div class="card-title"><span>Low-Stock Alerts</span></div><div class="list-stack">${alertsHtml}</div></div>
        <div class="card"><div class="card-title"><span>Recent Shop Activity</span></div><div>${activityHtml}</div></div>
      </section>
    `;

    $("#qa-add-sale").addEventListener("click", () => openStockOperationModal("sale"));
    $("#qa-add-stock").addEventListener("click", () => openStockOperationModal("purchase"));
    $("#qa-add-prod").addEventListener("click", () => openAddProductModal(null));
    $$("[data-nav-target]").forEach((btn) => btn.addEventListener("click", () => navigate(btn.dataset.navTarget)));

    if (window.Chart) {
      const trend = data.sales_trend || [];
      state.charts.sales = new Chart($("#home-sales-chart"), {
        type: "line",
        data: {
          labels: trend.map((r) => r.date.slice(5)),
          datasets: [{ label: "Daily Sales (₹)", data: trend.map((r) => Math.round((r.sales_paise || 0) / 100)), borderColor: "#1b5e3f", backgroundColor: "rgba(27, 94, 63, 0.08)", borderWidth: 2, fill: true, tension: 0.3 }],
        },
        options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { y: { beginAtZero: true } } },
      });

      const dist = data.stock_distribution || [];
      const colorMap = { green: "#1b5e3f", orange: "#c27803", red: "#b42318", blue: "#52796f", grey: "#9ca3af" };
      state.charts.donut = new Chart($("#home-stock-donut"), {
        type: "doughnut",
        data: {
          labels: dist.map((d) => `${d.status} (${d.count})`),
          datasets: [{ data: dist.map((d) => d.count), backgroundColor: dist.map((d) => colorMap[d.tone] || "#1b5e3f"), borderWidth: 2, borderColor: "#fff" }],
        },
        options: { responsive: true, maintainAspectRatio: false, cutout: "66%", plugins: { legend: { position: "right" } } },
      });

      state.charts.top = new Chart($("#home-top-chart"), {
        type: "bar",
        data: {
          labels: topSelling.map((t) => t.product_name),
          datasets: [{ label: "Sales Revenue (₹)", data: topSelling.map((t) => Math.round((t.sales_paise || 0) / 100)), backgroundColor: "#1b5e3f", borderRadius: 4 }],
        },
        options: { indexAxis: "y", responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { x: { beginAtZero: true } } },
      });
    }
  } catch (err) {
    if (err.message !== "Session expired") renderErrorCard(err.message, renderHome);
  }
}

/* ==================== 2. MY INVENTORY ==================== */

async function openProductDetailModal(shopProductId) {
  openModal("Product Details", `<p style="color:var(--muted)">Loading product history...</p>`);
  try {
    const data = await apiFetch(`/shops/${state.shop.shop_id}/kirana/products/${shopProductId}`);
    const p = data.product || {};
    const movements = (data.movements || [])
      .slice(0, 6)
      .map((m) => `<div style="display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px solid #edf2ef;font-size:13px"><span>${esc(m.action)} (${esc(String(m.occurred_at || "").slice(0, 10))})</span><strong>${Number(m.quantity_delta) >= 0 ? "+" : ""}${formatQty(m.quantity_delta, p.unit)}</strong></div>`)
      .join("");
    const lotsHtml = (data.lots || []).length
      ? data.lots.map((l) => `<div style="display:flex;justify-content:space-between;padding:6px 0;font-size:13px"><span>Batch ${esc(l.lot_code || l.lot_id)} · Expires ${esc(l.expiry_date || "N/A")}</span><strong>${formatQty(l.remaining_quantity, p.unit)}</strong></div>`).join("")
      : `<div style="font-size:13px;color:var(--muted)">No dated batches recorded for this item.</div>`;

    $("#modal-title").textContent = p.product_name || "Product Details";
    $("#modal-body").innerHTML = `
      <div style="display:grid;gap:14px">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
          ${statusPill(p.status, p.status_tone)}
          <span style="font-size:13px;color:var(--muted)">Category: ${esc(p.category || "General")}</span>
        </div>
        <div class="notice" style="margin:0">${esc(data.advice)}</div>
        <div class="grid-3">
          <div class="card" style="padding:12px"><div style="font-size:12px;color:var(--muted)">Stock Available</div><div style="font-size:18px;font-weight:700">${esc(formatQty(p.stock_available, p.unit))}</div></div>
          <div class="card" style="padding:12px"><div style="font-size:12px;color:var(--muted)">Min. Stock to Keep</div><div style="font-size:18px;font-weight:700">${esc(formatQty(p.min_stock_to_keep, p.unit))}</div></div>
          <div class="card" style="padding:12px"><div style="font-size:12px;color:var(--muted)">Total Stock Value</div><div style="font-size:18px;font-weight:700">${esc(formatINR(p.stock_value_paise))}</div></div>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;font-size:13px;background:var(--surface-soft);padding:12px;border-radius:10px">
          <div>Total Stock: <strong>${esc(formatQty(p.total_stock, p.unit))}</strong></div>
          <div>Kept for Orders: <strong>${esc(formatQty(p.stock_kept_for_orders, p.unit))}</strong></div>
          <div>Extra Stock to Share: <strong>${esc(formatQty(p.extra_stock_to_share, p.unit))}</strong></div>
          <div>Expected Shortage: <strong>${esc(formatQty(p.expected_shortage, p.unit))}</strong></div>
          <div>Selling Price: <strong>${esc(formatINR(p.selling_price, { isPaise: false, decimals: 2 }))}</strong></div>
          <div>Purchase Price: <strong>${esc(formatINR(p.purchase_price, { isPaise: false, decimals: 2 }))}</strong></div>
          <div>Stored For: <strong>${p.days_stored !== null ? `${p.days_stored} days` : "N/A"}</strong></div>
          <div>Wasted Stock: <strong>${esc(formatQty(p.wasted_stock, p.unit))}</strong></div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="button" class="btn sm" id="pd-add-sale">Record Sale</button>
          <button type="button" class="btn soft-green sm" id="pd-add-stock">Update Stock</button>
          <button type="button" class="btn secondary sm" id="pd-edit-prod">Edit Product</button>
          <button type="button" class="btn danger sm" id="pd-waste">Record Damaged Stock</button>
          <button type="button" class="btn danger sm" id="pd-del-prod">Delete Product</button>
        </div>
        <div><h4 style="margin-bottom:6px">Batches &amp; Expiry</h4>${lotsHtml}</div>
        <div><h4 style="margin-bottom:6px">Recent Stock Movements</h4>${movements || `<div style="font-size:13px;color:var(--muted)">No recent movements recorded.</div>`}</div>
      </div>
    `;
    $("#pd-add-sale").addEventListener("click", () => openStockOperationModal("sale", shopProductId));
    $("#pd-add-stock").addEventListener("click", () => openStockOperationModal("purchase", shopProductId));
    $("#pd-edit-prod").addEventListener("click", () => openAddProductModal(p));
    $("#pd-waste").addEventListener("click", () => openStockOperationModal("waste", shopProductId));
    $("#pd-del-prod").addEventListener("click", async () => {
      if (!confirm(`Delete ${p.product_name} from your inventory?`)) return;
      try {
        await apiFetch(`/shops/${state.shop.shop_id}/kirana/products/${shopProductId}`, { method: "DELETE" });
        state.inventoryCache = null;
        state.overviewCache = null;
        closeModal();
        renderInventory();
      } catch (err) {
        alert(err.message);
      }
    });
  } catch (err) {
    $("#modal-body").innerHTML = `<div class="notice error">${esc(err.message)}</div>`;
  }
}

async function renderInventory() {
  setLoading("Loading My Inventory...");
  try {
    const data = await apiFetch(`/shops/${state.shop.shop_id}/kirana/inventory`);
    state.inventoryCache = data;
    const allProducts = data.products || [];

    $("#view-root").innerHTML = `
      <div class="page-header">
        <div>
          <h1>My Inventory</h1>
          <div class="page-sub">Manage products, stock levels, prices, and CSV imports.</div>
        </div>
        <div class="header-actions">
          <button type="button" class="btn" id="inv-add-prod">+ Add Product</button>
          <button type="button" class="btn soft-green" id="inv-add-stock">Update Stock</button>
          <button type="button" class="btn secondary" id="inv-add-sale">+ Record Sale</button>
          <button type="button" class="btn secondary" id="inv-import-csv">Import Inventory CSV</button>
          <button type="button" class="btn secondary" id="inv-upload-csv">Import Sales CSV</button>
          <button type="button" class="btn secondary" id="inv-export-csv">Download CSV</button>
        </div>
      </div>

      <section class="kpi-grid">
        <div class="kpi-card tone-green"><div class="kpi-icon">#</div><div><div class="kpi-value">${esc(data.total_products)}</div><div class="kpi-label">Total Products</div></div></div>
        <div class="kpi-card tone-green"><div class="kpi-icon">₹</div><div><div class="kpi-value">${esc(formatINR(data.total_stock_value_paise))}</div><div class="kpi-label">Total Stock Value</div></div></div>
        <div class="kpi-card tone-orange"><div class="kpi-icon">!</div><div><div class="kpi-value">${esc(data.running_low_count)}</div><div class="kpi-label">Running Low / Out</div></div></div>
        <div class="kpi-card tone-purple"><div class="kpi-icon">⏱</div><div><div class="kpi-value">${esc(data.near_expiry_count)}</div><div class="kpi-label">Products Near Expiry</div></div></div>
      </section>

      <section class="grid-even">
        <div class="card"><div class="card-title"><span>Inventory Distribution</span></div><div class="chart-box"><canvas id="inv-dist-chart"></canvas></div></div>
        <div class="card"><div class="card-title"><span>Product-Wise Stock Comparison</span></div><div class="chart-box"><canvas id="inv-bar-chart"></canvas></div></div>
      </section>

      <section class="card">
        <div class="card-title">
          <div class="tabs" id="inv-tabs">
            <button type="button" class="tab-btn ${state.inventoryTab === "all" ? "active" : ""}" data-tab="all">All Products (${allProducts.length})</button>
            <button type="button" class="tab-btn ${state.inventoryTab === "low" ? "active" : ""}" data-tab="low">Running Low (${data.running_low_count})</button>
            <button type="button" class="tab-btn ${state.inventoryTab === "extra" ? "active" : ""}" data-tab="extra">Extra Stock (${data.extra_stock_count})</button>
            <button type="button" class="tab-btn ${state.inventoryTab === "expiry" ? "active" : ""}" data-tab="expiry">Near Expiry (${data.near_expiry_count})</button>
          </div>
          <input id="inv-search" type="search" placeholder="Search product (e.g., Rice, Milk)" value="${esc(state.inventorySearch)}" style="max-width:260px" />
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Product</th><th>Stock Available</th><th>Min. Stock to Keep</th><th>Extra Stock to Share</th><th>Status</th><th>Selling Price</th><th>Purchase Price</th></tr></thead>
            <tbody id="inv-table-body"></tbody>
          </table>
        </div>
      </section>
    `;

    function drawTable() {
      const q = state.inventorySearch.trim().toLowerCase();
      const filtered = allProducts.filter((p) => {
        if (q && !`${p.product_name} ${p.category}`.toLowerCase().includes(q)) return false;
        if (state.inventoryTab === "low") return p.status === "Running Low" || p.status === "Out of Stock";
        if (state.inventoryTab === "extra") return p.status === "Extra Stock" || p.extra_stock_to_share > 0;
        if (state.inventoryTab === "expiry") return p.status === "Near Expiry" || p.near_expiry_qty > 0;
        return true;
      });
      const tbody = $("#inv-table-body");
      if (!filtered.length) {
        tbody.innerHTML = `<tr><td colspan="7" style="color:var(--muted);text-align:center;padding:24px">No products match this filter.</td></tr>`;
        return;
      }
      tbody.innerHTML = filtered
        .map(
          (p) => `
        <tr class="clickable" data-sp-id="${p.shop_product_id}">
          <td><div style="font-weight:700">${esc(p.product_name)}</div><div style="font-size:12px;color:var(--muted)">${esc(p.category || "Grocery")}${p.earliest_expiry_date ? ` · Exp ${esc(p.earliest_expiry_date)}` : ""}</div></td>
          <td><strong>${esc(formatQty(p.stock_available, p.unit))}</strong></td>
          <td>${esc(formatQty(p.min_stock_to_keep, p.unit))}</td>
          <td>${esc(formatQty(p.extra_stock_to_share, p.unit))}</td>
          <td>${statusPill(p.status, p.status_tone)}</td>
          <td>${esc(formatINR(p.selling_price, { isPaise: false, decimals: 0 }))}</td>
          <td>${esc(formatINR(p.purchase_price, { isPaise: false, decimals: 0 }))}</td>
        </tr>`
        )
        .join("");
      $$("#inv-table-body tr.clickable").forEach((tr) => tr.addEventListener("click", () => openProductDetailModal(tr.dataset.spId)));
    }
    drawTable();

    $("#inv-add-prod").addEventListener("click", () => openAddProductModal(null));
    $("#inv-add-stock").addEventListener("click", () => openStockOperationModal("purchase"));
    $("#inv-add-sale").addEventListener("click", () => openStockOperationModal("sale"));
    $("#inv-import-csv").addEventListener("click", () => openCsvUploadModal("inventory"));
    $("#inv-upload-csv").addEventListener("click", () => openCsvUploadModal("sales"));
    $("#inv-export-csv").addEventListener("click", () => {
      window.location.href = `/shops/${state.shop.shop_id}/kirana/inventory.csv`;
    });
    $("#inv-search").addEventListener("input", (e) => { state.inventorySearch = e.target.value; drawTable(); });
    $$("#inv-tabs .tab-btn").forEach((btn) =>
      btn.addEventListener("click", () => {
        state.inventoryTab = btn.dataset.tab;
        $$("#inv-tabs .tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
        drawTable();
      })
    );

    if (window.Chart) {
      const dist = data.distribution || [];
      const colorMap = { green: "#1b5e3f", orange: "#c27803", red: "#b42318", blue: "#52796f", grey: "#9ca3af" };
      state.charts.invDonut = new Chart($("#inv-dist-chart"), {
        type: "doughnut",
        data: { labels: dist.map((d) => `${d.status} (${d.count})`), datasets: [{ data: dist.map((d) => d.count), backgroundColor: dist.map((d) => colorMap[d.tone] || "#1b5e3f"), borderWidth: 2, borderColor: "#fff" }] },
        options: { responsive: true, maintainAspectRatio: false, cutout: "64%", plugins: { legend: { position: "right" } } },
      });
      const sample = allProducts.slice(0, 8);
      state.charts.invBar = new Chart($("#inv-bar-chart"), {
        type: "bar",
        data: { labels: sample.map((p) => p.product_name), datasets: [{ label: "Stock Available", data: sample.map((p) => p.stock_available), backgroundColor: "#1b5e3f", borderRadius: 4 }, { label: "Min. Stock to Keep", data: sample.map((p) => p.min_stock_to_keep), backgroundColor: "#cbd5cf", borderRadius: 4 }] },
        options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true } } },
      });
    }
  } catch (err) {
    if (err.message !== "Session expired") renderErrorCard(err.message, renderInventory);
  }
}

/* ==================== 3. SMART DEMAND PREDICTIONS ==================== */

async function renderPredictions() {
  setLoading("Loading Smart Demand Predictions...");
  try {
    const data = await apiFetch(
      `/shops/${state.shop.shop_id}/kirana/predictions?horizon_days=${state.predictionHorizon}&grain=${state.predictionGrain}`
    );
    const movers = data.top_movers || [];
    const restock = data.restock_recommendations || [];
    const lowDemand = data.low_demand_products || [];

    $("#view-root").innerHTML = `
      <div class="page-header">
        <div>
          <h1>Smart Demand Predictions</h1>
          <div class="page-sub">Know what will sell more and when to restock using our Smart Prediction System.</div>
        </div>
        <div class="header-actions">
          <div class="tabs" id="pred-horizon-tabs">
            ${[7, 14, 30].map((h) => `<button type="button" class="tab-btn ${state.predictionHorizon === h ? "active" : ""}" data-horizon="${h}">${h} Days</button>`).join("")}
          </div>
          <div class="tabs" id="pred-grain-tabs">
            ${[["day", "Daily"], ["week", "Weekly"], ["month", "Monthly"]].map(([g, lbl]) => `<button type="button" class="tab-btn ${state.predictionGrain === g ? "active" : ""}" data-grain="${g}">${lbl}</button>`).join("")}
          </div>
        </div>
      </div>

      <section class="grid-2">
        <div class="card"><div class="card-title"><span>Past Sales vs Expected Sales</span><span class="pill green">Next ${state.predictionHorizon} Days</span></div><div class="chart-box"><canvas id="pred-timeline-chart"></canvas></div></div>
        <div class="card"><div class="card-title"><span>Top Demand Changes</span></div><div class="list-stack">
          ${movers.length ? movers.map((m) => `<div class="suggestion-row"><div><div style="font-weight:700">${esc(m.product_name)}</div><div style="font-size:12px;color:var(--muted)">Expected: ${formatQty(m.expected_demand, m.unit)}</div></div><span class="pill ${m.direction === "up" ? "green" : "red"}">${m.change_pct >= 0 ? "+" : ""}${m.change_pct}%</span></div>`).join("") : `<div style="color:var(--muted);font-size:14px">Add daily sales to unlock demand change comparisons.</div>`}
        </div></div>
      </section>

      <section class="card"><div class="card-title"><span>Predicted Stock Shortages (${state.predictionHorizon} Days)</span></div><div class="chart-box"><canvas id="pred-shortage-chart"></canvas></div></section>

      <section class="card">
        <div class="card-title"><span>Restock Recommendations</span><span class="pill orange">${restock.length} items need attention</span></div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Product</th><th>Current Stock</th><th>Expected Demand</th><th>Recommended Quantity</th><th>Why We Suggest This</th><th>Action</th></tr></thead>
            <tbody>
              ${
                restock.length
                  ? restock.map((r) => `<tr><td><strong>${esc(r.product_name)}</strong><div style="font-size:12px;color:var(--muted)">${esc(r.prediction_label)}</div></td><td>${esc(formatQty(r.current_stock, r.unit))}</td><td>${esc(formatQty(r.expected_demand, r.unit))}</td><td>${statusPill(`Buy ${formatQty(r.recommended_buy_quantity, r.unit)}`, "orange")}</td><td style="font-size:13px;color:var(--muted);max-width:280px">${esc(r.explanation)}</td><td><button type="button" class="btn sm go-buy-btn">Buy Stock</button></td></tr>`).join("")
                  : `<tr><td colspan="6" style="color:var(--muted);text-align:center;padding:24px">No stock shortages expected over the next ${state.predictionHorizon} days.</td></tr>`
              }
            </tbody>
          </table>
        </div>
      </section>

      <section class="card">
        <div class="card-title"><span>Products Likely to Have Slow Demand</span></div>
        <div class="list-stack">${lowDemand.length ? lowDemand.map((p) => `<div class="suggestion-row"><div><strong>${esc(p.product_name)}</strong><div style="font-size:13px;color:var(--muted)">${esc(p.explanation)}</div></div><span>Current: <strong>${esc(formatQty(p.current_stock, p.unit))}</strong></span></div>`).join("") : `<div style="color:var(--muted);font-size:14px">No slow-demand items identified.</div>`}</div>
      </section>
    `;

    $$("#pred-horizon-tabs .tab-btn").forEach((b) => b.addEventListener("click", () => { state.predictionHorizon = Number(b.dataset.horizon); renderPredictions(); }));
    $$("#pred-grain-tabs .tab-btn").forEach((b) => b.addEventListener("click", () => { state.predictionGrain = b.dataset.grain; renderPredictions(); }));
    $$(".go-buy-btn").forEach((b) => b.addEventListener("click", () => navigate("buy")));

    if (window.Chart) {
      const tl = data.timeline || [];
      state.charts.predLine = new Chart($("#pred-timeline-chart"), {
        type: "line",
        data: { labels: tl.map((t) => t.label), datasets: [{ label: "Past Sales (units)", data: tl.map((t) => t.past_sales), borderColor: "#64748b", borderWidth: 1.75, tension: 0.25 }, { label: "Expected Sales (units)", data: tl.map((t) => t.expected_sales), borderColor: "#1b5e3f", borderWidth: 2, borderDash: [5, 5], backgroundColor: "rgba(27, 94, 63, 0.08)", fill: true, tension: 0.25 }] },
        options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true } } },
      });
      const comp = (restock.length ? restock : data.all_products || []).slice(0, 8);
      state.charts.predBar = new Chart($("#pred-shortage-chart"), {
        type: "bar",
        data: { labels: comp.map((c) => c.product_name), datasets: [{ label: "Current Stock", data: comp.map((c) => c.current_stock), backgroundColor: "#1b5e3f", borderRadius: 4 }, { label: `Expected Demand (${state.predictionHorizon}d)`, data: comp.map((c) => c.expected_demand), backgroundColor: "#c27803", borderRadius: 4 }] },
        options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true } } },
      });
    }
  } catch (err) {
    if (err.message !== "Session expired") renderErrorCard(err.message, renderPredictions);
  }
}

/* ==================== 4. BUY STOCK (PROCUREMENT + SUPPLIERS) ==================== */

function openSupplierModal(existing = null) {
  openModal(
    existing ? `Edit ${existing.name}` : "Add Supplier",
    `
    <form id="sup-form" class="form-stack">
      <div id="sup-msg" class="notice error" hidden></div>
      <label class="field"><span>Supplier Name *</span><input id="sup-name" type="text" value="${esc(existing?.name || "")}" required /></label>
      <div class="form-row-2">
        <label class="field"><span>Mobile / Phone</span><input id="sup-phone" type="tel" value="${esc(existing?.phone || "")}" /></label>
        <label class="field"><span>City</span><input id="sup-city" type="text" value="${esc(existing?.city || "")}" /></label>
      </div>
      <div class="form-row-2">
        <label class="field"><span>Email</span><input id="sup-email" type="email" value="${esc(existing?.email || "")}" /></label>
        <label class="field"><span>Lead Time (Days)</span><input id="sup-lead" type="number" min="0" max="30" value="${esc(existing?.lead_time_days ?? 2)}" /></label>
      </div>
      <label class="field"><span>Notes</span><input id="sup-notes" type="text" value="${esc(existing?.notes || "")}" /></label>
      <button type="submit" class="btn">Save Supplier</button>
    </form>
  `,
    (modal) => {
      $("#sup-form", modal).addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          await apiFetch(`/shops/${state.shop.shop_id}/kirana/suppliers`, {
            method: "POST",
            body: JSON.stringify({
              supplier_id: existing?.supplier_id || null,
              name: $("#sup-name", modal).value.trim(),
              phone: $("#sup-phone", modal).value.trim() || null,
              city: $("#sup-city", modal).value.trim() || null,
              email: $("#sup-email", modal).value.trim() || null,
              lead_time_days: Number($("#sup-lead", modal).value || 2),
              notes: $("#sup-notes", modal).value.trim() || null,
            }),
          });
          closeModal();
          state.buyTab = "suppliers";
          renderBuyStock();
        } catch (err) {
          const msg = $("#sup-msg", modal);
          msg.textContent = err.message;
          msg.hidden = false;
        }
      });
    }
  );
}

function openCreatePurchaseOrderModal(preselectedItem = null, procurementData = null) {
  const catalogList = procurementData?.catalog_products || state.inventoryCache?.products || [];
  const suppliersList = procurementData?.saved_suppliers || [];
  const defaultSp = preselectedItem?.shop_product_id || catalogList[0]?.shop_product_id || "";
  const defaultQty = preselectedItem?.required_quantity || 20;
  const leadDays = preselectedItem?.lead_time_days || 2;
  const defaultDate = new Date(Date.now() + leadDays * 86400000).toISOString().slice(0, 10);

  openModal(
    "Create Purchase Order",
    `
    <form id="po-create-form" class="form-stack">
      <div id="po-form-msg" class="notice error" hidden></div>
      <label class="field">
        <span>Search Products</span>
        <input id="po-prod-search" type="search" placeholder="Filter product name..." />
      </label>
      <label class="field">
        <span>Product *</span>
        <select id="po-sp-id">
          ${catalogList.map((p) => `<option value="${p.shop_product_id}" data-cost="${p.purchase_price}" ${Number(defaultSp) === Number(p.shop_product_id) ? "selected" : ""}>${esc(p.product_name)} (${formatQty(p.current_stock ?? p.stock_available, p.unit)} avail · ₹${p.purchase_price})</option>`).join("")}
        </select>
      </label>
      <div class="form-row-2">
        <label class="field">
          <span>Supplier *</span>
          <select id="po-sup-id">
            ${suppliersList.map((s) => `<option value="${s.supplier_id}" data-name="${esc(s.name)}" ${preselectedItem?.best_supplier === s.name ? "selected" : ""}>${esc(s.name)} (${s.lead_time_days}d)</option>`).join("")}
            <option value="">Local Wholesale Distributor</option>
          </select>
        </label>
        <label class="field">
          <span>Order Status</span>
          <select id="po-init-status">
            <option value="confirmed">Confirm Order</option>
            <option value="pending">Mark Pending</option>
            <option value="draft">Save as Draft</option>
          </select>
        </label>
      </div>
      <div class="form-row-2">
        <label class="field"><span>Quantity *</span><input id="po-qty" type="number" min="1" step="1" value="${esc(defaultQty)}" required /></label>
        <label class="field"><span>Unit Price (₹) *</span><input id="po-unit-cost" type="number" min="0" step="0.5" value="${esc(preselectedItem?.unit_price ?? catalogList[0]?.purchase_price ?? 50)}" required /></label>
      </div>
      <div class="form-row-2">
        <label class="field"><span>Delivery Charges (₹)</span><input id="po-del-chg" type="number" min="0" step="1" value="${esc(preselectedItem?.delivery_charge ?? 0)}" /></label>
        <label class="field"><span>Expected Delivery Date *</span><input id="po-expected" type="date" value="${esc(defaultDate)}" required /></label>
      </div>
      <div style="background:var(--surface-soft);padding:10px 12px;border-radius:10px;display:flex;justify-content:space-between;align-items:center">
        <span>Total Purchase Cost:</span>
        <strong id="po-total-cost" style="font-size:17px;color:var(--green-dark)">₹0</strong>
      </div>
      <label class="field"><span>Order Notes (optional)</span><input id="po-notes" type="text" placeholder="e.g. Deliver before 10 AM" maxlength="300" /></label>
      <button type="submit" class="btn">Confirm Purchase Order</button>
    </form>
  `,
    (modal) => {
      const spSel = $("#po-sp-id", modal);
      const unitInp = $("#po-unit-cost", modal);
      const qtyInp = $("#po-qty", modal);
      const delInp = $("#po-del-chg", modal);
      const calcTotal = () => {
        const total = Number(unitInp.value || 0) * Number(qtyInp.value || 0) + Number(delInp.value || 0);
        $("#po-total-cost", modal).textContent = formatINR(total, { isPaise: false, decimals: 0 });
      };
      spSel.addEventListener("change", () => {
        const opt = spSel.options[spSel.selectedIndex];
        if (opt?.dataset.cost) unitInp.value = opt.dataset.cost;
        calcTotal();
      });
      $("#po-prod-search", modal).addEventListener("input", (e) => {
        const q = e.target.value.trim().toLowerCase();
        Array.from(spSel.options).forEach((o) => { o.hidden = Boolean(q && !o.textContent.toLowerCase().includes(q)); });
      });
      [unitInp, qtyInp, delInp].forEach((el) => el.addEventListener("input", calcTotal));
      calcTotal();

      $("#po-create-form", modal).addEventListener("submit", async (event) => {
        event.preventDefault();
        const supSel = $("#po-sup-id", modal);
        const supOpt = supSel.options[supSel.selectedIndex];
        const expectedAt = new Date(`${$("#po-expected", modal).value}T12:00:00+05:30`).toISOString();
        try {
          await apiFetch(`/shops/${state.shop.shop_id}/kirana/purchase-orders`, {
            method: "POST",
            body: JSON.stringify({
              shop_product_id: Number(spSel.value),
              supplier_id: supSel.value ? Number(supSel.value) : null,
              supplier_name: supOpt?.dataset.name || supOpt?.textContent || "Local Wholesale Distributor",
              quantity: Number(qtyInp.value),
              unit_cost: Number(unitInp.value),
              delivery_charge: Number(delInp.value || 0),
              expected_at: expectedAt,
              notes: $("#po-notes", modal).value.trim() || null,
              initial_status: $("#po-init-status", modal).value,
            }),
          });
          state.inventoryCache = null;
          state.overviewCache = null;
          state.buyTab = "orders";
          state.buyStatusFilter = "all";
          closeModal();
          renderBuyStock();
        } catch (err) {
          const msg = $("#po-form-msg", modal);
          msg.textContent = err.message;
          msg.hidden = false;
        }
      });
    }
  );
}

async function renderBuyStock() {
  setLoading("Loading Purchase Recommendations...");
  try {
    await ensureInventoryList();
    const data = await apiFetch(`/shops/${state.shop.shop_id}/kirana/procurement`);
    const suggested = data.suggested_purchases || [];
    const orders = data.purchase_orders || [];
    const counts = data.status_counts || {};
    const savedSuppliers = data.saved_suppliers || [];

    const savingsHtml =
      data.total_estimated_savings_paise > 0
        ? `<div class="savings-banner"><div><div style="font-size:13px;color:var(--green-dark);font-weight:600">Estimated Purchase Cost: <strong>${esc(formatINR(data.total_estimated_cost_paise))}</strong></div><div style="font-size:16px;font-weight:700;color:var(--green-dark)">You could save up to ${esc(formatINR(data.total_estimated_savings_paise))} by choosing recommended suppliers.</div></div><button type="button" class="btn" id="buy-top-btn">Create Order</button></div>`
        : "";

    let bodyHtml = "";
    if (state.buyTab === "suggested") {
      bodyHtml = suggested.length
        ? `<div class="table-wrap"><table><thead><tr><th>Product</th><th>Current Stock</th><th>Lead Demand + Safety</th><th>Incoming Covered</th><th>Recommended Qty</th><th>Best Supplier &amp; Price</th><th>Delivery</th><th>Est. Cost</th><th>Action</th></tr></thead>
            <tbody>
              ${suggested.map((s, idx) => `<tr><td><strong>${esc(s.product_name)}</strong></td><td>${esc(formatQty(s.current_stock, s.unit))}</td><td>${esc(formatQty((s.expected_lead_demand || 0) + (s.safety_stock || 0), s.unit))}</td><td>${esc(formatQty(s.confirmed_incoming || 0, s.unit))}</td><td><strong>${esc(formatQty(s.required_quantity, s.unit))}</strong></td><td><div><strong>${esc(s.best_supplier || "Local Wholesale")}</strong></div><div style="font-size:12px;color:var(--green-dark)">${esc(formatINR(s.unit_price, { isPaise: false, decimals: 0 }))} / ${esc(s.unit)}</div></td><td>${s.lead_time_days <= 1 ? "Same / Next day" : `${s.lead_time_days} days`}</td><td><strong>${esc(formatINR(s.estimated_cost_paise))}</strong></td><td><button type="button" class="btn sm order-suggested-btn" data-idx="${idx}">Order</button></td></tr>`).join("")}
            </tbody>
          </table></div>`
        : `<div style="padding:22px;text-align:center;color:var(--muted)">
            <div style="font-weight:600;color:var(--text);margin-bottom:6px">${esc(data.empty_reason || "No purchase recommendations are available because current stock is sufficient for expected demand.")}</div>
            <div style="display:flex;gap:8px;justify-content:center;flex-wrap:wrap;margin-top:10px">
              <button type="button" class="btn secondary sm" id="buy-view-inv-btn">View Inventory</button>
              <button type="button" class="btn sm" id="buy-manual-po-empty">Create Manual Purchase Order</button>
            </div>
          </div>`;
    } else if (state.buyTab === "suppliers") {
      const compItems = (suggested.length ? suggested : (data.catalog_products || []).slice(0, 6));
      bodyHtml = `
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;flex-wrap:wrap;gap:8px">
          <strong>Saved Shop Suppliers (${savedSuppliers.length})</strong>
          <button type="button" class="btn soft-green sm" id="add-supplier-btn">+ Add Supplier</button>
        </div>
        <div class="list-stack" style="margin-bottom:18px">
          ${savedSuppliers.length ? savedSuppliers.map((sup, i) => `<div class="suggestion-row"><div><strong>${esc(sup.name)}</strong><div style="font-size:12px;color:var(--muted)">${esc(sup.city || "")} ${sup.phone ? `· ${esc(sup.phone)}` : ""} · Lead ${sup.lead_time_days}d${sup.reliability_pct !== null ? ` · Reliability: ${sup.reliability_pct}% (${sup.orders_count} orders)` : ""}</div></div><button type="button" class="btn secondary sm edit-sup-btn" data-idx="${i}">Edit</button></div>`).join("") : `<div style="color:var(--muted);font-size:13px">No custom suppliers saved yet.</div>`}
        </div>
        <div class="list-stack">${compItems.map((s) => `<div class="card" style="padding:14px"><div style="font-weight:700;margin-bottom:8px">${esc(s.product_name)}</div><div class="table-wrap"><table><thead><tr><th>Supplier</th><th>Availability</th><th>Unit Price</th><th>Min Qty</th><th>Delivery Charge</th><th>Lead Time</th><th>Previous Price</th><th>Reliability</th></tr></thead><tbody>${(s.suppliers || []).map((sup, i) => `<tr style="background:${i === 0 ? "var(--green-soft)" : "transparent"}"><td><strong>${esc(sup.supplier_name)}</strong> ${i === 0 ? `<span class="pill green">Best</span>` : ""}</td><td>${esc(sup.availability || "In Stock")}</td><td><strong>${esc(formatINR(sup.unit_price, { isPaise: false, decimals: 0 }))}</strong></td><td>${esc(sup.min_order_qty)}</td><td>${esc(formatINR(sup.delivery_charge || 0, { isPaise: false, decimals: 0 }))}</td><td>${sup.lead_time_days} day(s)</td><td>${sup.previous_purchase_price ? esc(formatINR(sup.previous_purchase_price, { isPaise: false, decimals: 0 })) : "--"}</td><td>${sup.reliability_pct !== null && sup.reliability_pct !== undefined ? `${sup.reliability_pct}%` : "--"}</td></tr>`).join("")}</tbody></table></div></div>`).join("")}</div>`;
    } else {
      const poStatuses = [
        ["all", `All (${counts.total ?? orders.length})`],
        ["draft", `Draft (${counts.draft ?? 0})`],
        ["pending", `Pending (${counts.pending ?? 0})`],
        ["confirmed", `Confirmed (${counts.confirmed ?? 0})`],
        ["dispatched", `Dispatched (${counts.dispatched ?? 0})`],
        ["received", `Received (${counts.received ?? 0})`],
        ["cancelled", `Cancelled (${counts.cancelled ?? 0})`],
      ];
      const filteredOrders = state.buyStatusFilter === "all" ? orders : orders.filter((o) => o.status === state.buyStatusFilter);
      bodyHtml = `
        <div class="tabs" style="margin-bottom:12px" id="po-status-tabs">
          ${poStatuses.map(([k, lbl]) => `<button type="button" class="tab-btn ${state.buyStatusFilter === k ? "active" : ""}" data-status="${k}">${esc(lbl)}</button>`).join("")}
        </div>
        <div class="table-wrap"><table><thead><tr><th>Order #</th><th>Product &amp; Supplier</th><th>Ordered / Received</th><th>Total Cost</th><th>Expected</th><th>Status</th><th>Action</th></tr></thead>
          <tbody>
            ${filteredOrders.length ? filteredOrders.map((o) => {
              const tone = o.status === "received" ? "green" : o.status === "cancelled" ? "red" : o.status === "dispatched" ? "purple" : "orange";
              return `<tr>
                <td><strong>${esc(o.order_number)}</strong></td>
                <td><div><strong>${esc(o.product_name)}</strong></div><div style="font-size:12px;color:var(--muted)">${esc(o.supplier_name)}</div></td>
                <td>${esc(formatQty(o.quantity_ordered, o.unit))} / ${esc(formatQty(o.quantity_received, o.unit))}</td>
                <td>${o.total_cost_paise ? esc(formatINR(o.total_cost_paise)) : "--"}</td>
                <td>${esc(o.expected_at)}</td>
                <td>${statusPill(o.status.replace("_", " ").toUpperCase(), tone)}</td>
                <td>
                  <div style="display:flex;gap:6px;flex-wrap:wrap">
                    ${o.status === "draft" || o.status === "pending" ? `<button type="button" class="btn secondary sm po-stage-btn" data-po-id="${o.purchase_id}" data-next="confirmed">Confirm</button>` : ""}
                    ${o.status === "confirmed" ? `<button type="button" class="btn secondary sm po-stage-btn" data-po-id="${o.purchase_id}" data-next="dispatched">Mark Dispatched</button>` : ""}
                    ${(o.status === "confirmed" || o.status === "dispatched") ? `<button type="button" class="btn soft-green sm po-stage-btn" data-po-id="${o.purchase_id}" data-next="received">Receive Stock</button>` : ""}
                  </div>
                </td>
              </tr>`;
            }).join("") : `<tr><td colspan="7" style="color:var(--muted);text-align:center;padding:24px">No purchase orders in this status.</td></tr>`}
          </tbody>
        </table></div>`;
    }

    $("#view-root").innerHTML = `
      <div class="page-header">
        <div><h1>Buy Stock</h1><div class="page-sub">Calculate lead-time restocks, compare suppliers, and track purchase orders.</div></div>
        <div class="header-actions"><button type="button" class="btn" id="new-po-btn">+ Create Purchase Order</button></div>
      </div>
      ${savingsHtml}
      <section class="card">
        <div class="card-title"><div class="tabs" id="buy-tabs">
          <button type="button" class="tab-btn ${state.buyTab === "suggested" ? "active" : ""}" data-tab="suggested">Suggested Purchases (${suggested.length})</button>
          <button type="button" class="tab-btn ${state.buyTab === "suppliers" ? "active" : ""}" data-tab="suppliers">Suppliers &amp; Prices</button>
          <button type="button" class="tab-btn ${state.buyTab === "orders" ? "active" : ""}" data-tab="orders">Purchase Orders (${counts.total ?? orders.length})</button>
        </div></div>
        ${bodyHtml}
      </section>
    `;

    $("#new-po-btn").addEventListener("click", () => openCreatePurchaseOrderModal(suggested[0] || null, data));
    $("#buy-top-btn")?.addEventListener("click", () => openCreatePurchaseOrderModal(suggested[0] || null, data));
    $("#buy-view-inv-btn")?.addEventListener("click", () => navigate("inventory"));
    $("#buy-manual-po-empty")?.addEventListener("click", () => openCreatePurchaseOrderModal(null, data));
    $("#add-supplier-btn")?.addEventListener("click", () => openSupplierModal(null));
    $$(".edit-sup-btn").forEach((b) => b.addEventListener("click", () => openSupplierModal(savedSuppliers[Number(b.dataset.idx)])));
    $$("#buy-tabs .tab-btn").forEach((b) => b.addEventListener("click", () => { state.buyTab = b.dataset.tab; renderBuyStock(); }));
    $$("#po-status-tabs .tab-btn").forEach((b) => b.addEventListener("click", () => { state.buyStatusFilter = b.dataset.status; renderBuyStock(); }));
    $$(".order-suggested-btn").forEach((b) => b.addEventListener("click", () => openCreatePurchaseOrderModal(suggested[Number(b.dataset.idx)], data)));
    $$(".po-stage-btn").forEach((b) =>
      b.addEventListener("click", async () => {
        b.disabled = true;
        try {
          await apiFetch(`/shops/${state.shop.shop_id}/kirana/purchase-orders/${b.dataset.poId}/status`, {
            method: "POST",
            body: JSON.stringify({ status: b.dataset.next }),
          });
          state.inventoryCache = null;
          state.overviewCache = null;
          renderBuyStock();
        } catch (err) { b.disabled = false; alert(err.message); }
      })
    );
  } catch (err) {
    if (err.message !== "Session expired") renderErrorCard(err.message, renderBuyStock);
  }
}

/* ==================== 5. FIND STOCK NEARBY (MAPLIBRE GL JS) ==================== */

function circlePolygonGeoJSON(centerLng, centerLat, radiusKm, points = 48) {
  const coords = [];
  const dLat = radiusKm / 111.32;
  const dLon = radiusKm / (111.32 * Math.cos((centerLat * Math.PI) / 180));
  for (let i = 0; i <= points; i++) {
    const theta = (i / points) * Math.PI * 2;
    coords.push([centerLng + dLon * Math.cos(theta), centerLat + dLat * Math.sin(theta)]);
  }
  return { type: "FeatureCollection", features: [{ type: "Feature", geometry: { type: "Polygon", coordinates: [coords] } }] };
}

function openRequestStockModal(match, prefill = {}) {
  const maxQty = Number(match.available_quantity || prefill.quantity || 1);
  const defaultQty = prefill.quantity
    ? Math.min(maxQty, Number(prefill.quantity))
    : Math.min(10, Math.floor(maxQty) || 1);
  const defaultPrice = prefill.proposed_price != null ? Number(prefill.proposed_price) : Number(match.indicative_price || 0);
  openModal(
    `Request ${match.product_name}`,
    `
    <form id="nearby-req-form" class="form-stack">
      <div id="nearby-req-msg" class="notice error" hidden></div>
      <div style="background:var(--surface-soft);padding:12px;border-radius:10px;font-size:13px;display:grid;gap:4px">
        <div><strong>From Shop:</strong> ${esc(String(match.donor_shop_name || "").replace("[DEMO DATA] ", ""))} (${esc(match.distance_km ?? "—")} km away)</div>
        <div><strong>Available Extra Stock:</strong> ${esc(formatQty(maxQty, match.unit))}${match.protected_min_stock != null ? ` (keeps ${esc(formatQty(match.protected_min_stock, match.unit))} safe minimum)` : ""}</div>
        <div><strong>Asking Price:</strong> ${esc(formatINR(match.indicative_price, { isPaise: false, decimals: 0 }))} / ${esc(match.unit)}</div>
        ${match.estimated_delivery_charge ? `<div><strong>Estimated Delivery Charge:</strong> ${esc(formatINR(match.estimated_delivery_charge, { isPaise: false, decimals: 0 }))}</div>` : ""}
      </div>
      <div class="form-row">
        <label class="field"><span>Quantity to Request (max ${esc(maxQty)})</span><input id="req-qty" type="number" min="1" max="${esc(maxQty)}" step="1" value="${esc(defaultQty)}" required /></label>
        <label class="field"><span>Proposed Unit Price (₹)</span><input id="req-price" type="number" min="1" step="0.01" value="${esc(defaultPrice)}" required /></label>
      </div>
      <label class="field">
        <span>Delivery Preference</span>
        <select id="req-delivery-pref">
          <option value="standard">Standard Local Delivery</option>
          <option value="express">Express Delivery</option>
          <option value="self_pickup">Self Pickup from Shop</option>
        </select>
      </label>
      <label class="field"><span>Additional Notes (optional)</span><input id="req-notes" type="text" placeholder="e.g., Need before evening rush" /></label>
      <button type="submit" class="btn">Send Stock Request</button>
    </form>
  `,
    (modal) => {
      $("#nearby-req-form", modal).addEventListener("submit", async (event) => {
        event.preventDefault();
        try {
          await apiFetch(`/shops/${state.shop.shop_id}/kirana/nearby/request`, {
            method: "POST",
            body: JSON.stringify({
              donor_shop_id: match.donor_shop_id,
              canonical_product_id: match.canonical_product_id,
              quantity: Number($("#req-qty", modal).value),
              proposed_price: Number($("#req-price", modal).value),
              delivery_preference: $("#req-delivery-pref", modal).value,
              notes: $("#req-notes", modal).value.trim() || null,
            }),
          });
          state.overviewCache = null;
          closeModal();
          state.ordersTab = "outgoing";
          navigate("orders");
        } catch (err) {
          const msg = $("#nearby-req-msg", modal);
          msg.textContent = err.message;
          msg.hidden = false;
        }
      });
    }
  );
}

function openCompareCostsModal(opp) {
  openModal(
    `Cost Comparison — ${opp.product_name}`,
    `
    <div style="display:grid;gap:12px">
      <div style="font-size:13px;color:var(--muted)">
        ${esc(opp.donor_shop_name)} → ${esc(opp.recipient_shop_name)} · <strong>${esc(formatQty(opp.transfer_quantity, opp.unit))}</strong> (${esc(opp.distance_km)} km)
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Cost Breakdown</th><th class="num">Amount</th></tr></thead>
          <tbody>
            <tr><td>Supplier Purchase Alternative (if bought alone)</td><td class="num">${esc(formatINR(opp.supplier_purchase_cost_paise))}</td></tr>
            <tr><td>Proposed Shop Transfer Value (${esc(formatINR(opp.proposed_unit_price, { isPaise: false, decimals: 0 }))}/${esc(opp.unit)})</td><td class="num">${esc(formatINR(opp.proposed_transfer_value_paise))}</td></tr>
            <tr><td>Estimated Delivery Cost</td><td class="num">${esc(formatINR(opp.delivery_cost_paise))}</td></tr>
            <tr><td>Break-Even Delivery Cost (Max Affordable Freight)</td><td class="num">${esc(formatINR(opp.break_even_delivery_paise))}</td></tr>
            <tr><td>Handling &amp; Service Fee</td><td class="num">${esc(formatINR(opp.handling_cost_paise))}</td></tr>
            <tr><td><strong>Classification</strong></td><td class="num">${statusPill(opp.viability_label || "Profitable Transfer", "green")}</td></tr>
            <tr><td><strong>Buyer Total Landed Cost</strong></td><td class="num"><strong>${esc(formatINR(opp.recipient_total_cost_paise))}</strong></td></tr>
            <tr><td><strong>Buyer Net Savings</strong></td><td class="num" style="color:var(--green-dark)"><strong>+${esc(formatINR(opp.recipient_savings_paise))}</strong></td></tr>
            <tr><td><strong>Supplying Shop Gross Margin</strong></td><td class="num" style="color:var(--green-dark)"><strong>+${esc(formatINR(opp.donor_gross_margin_paise))}</strong></td></tr>
            <tr><td><strong>Total Network Savings</strong></td><td class="num" style="color:var(--green-dark)"><strong>+${esc(formatINR(opp.network_benefit_paise))}</strong></td></tr>
          </tbody>
        </table>
      </div>
      <div style="display:flex;justify-content:flex-end;gap:8px">
        <button type="button" class="btn secondary" id="cmp-close-btn">Close</button>
        ${opp.recipient_shop_id === state.shop.shop_id ? `<button type="button" class="btn" id="cmp-req-btn">Request Transfer</button>` : ""}
      </div>
    </div>
  `,
    (modal) => {
      $("#cmp-close-btn", modal).addEventListener("click", closeModal);
      const reqBtn = $("#cmp-req-btn", modal);
      if (reqBtn) {
        reqBtn.addEventListener("click", () => {
          closeModal();
          openRequestStockModal(
            {
              donor_shop_id: opp.donor_shop_id,
              donor_shop_name: opp.donor_shop_name,
              canonical_product_id: opp.canonical_product_id,
              product_name: opp.product_name,
              unit: opp.unit,
              available_quantity: opp.donor_available_stock,
              distance_km: opp.distance_km,
              indicative_price: opp.proposed_unit_price,
              estimated_delivery_charge: Math.round(Number(opp.delivery_cost_paise || 0) / 100),
            },
            { quantity: opp.transfer_quantity, proposed_price: opp.proposed_unit_price }
          );
        });
      }
    }
  );
}

async function renderNearby() {
  setLoading("Finding Nearby Shops With Extra Stock...");
  try {
    const [data, oppData, products] = await Promise.all([
      apiFetch(`/shops/${state.shop.shop_id}/kirana/nearby?radius_km=${state.nearbyRadius}${state.nearbyProductId ? `&product_id=${state.nearbyProductId}` : ""}`),
      apiFetch(`/shops/${state.shop.shop_id}/kirana/opportunities?max_radius_km=${Math.max(35, state.nearbyRadius)}&scope=network`).catch(() => ({ profitable_opportunities: [], rejected_or_unprofitable: [], empty_reason: "Could not load opportunities." })),
      ensureInventoryList().catch(() => []),
    ]);

    const allMatches = data.matches || [];
    const uniqueCanon = new Map();
    products.forEach((p) => uniqueCanon.set(p.canonical_product_id, p.product_name));
    const q = state.nearbySearch.trim().toLowerCase();
    const visibleMatches = q ? allMatches.filter((m) => `${m.product_name} ${m.donor_shop_name} ${m.city}`.toLowerCase().includes(q)) : allMatches;
    const opps = oppData.profitable_opportunities || [];
    const rejectedOpps = oppData.rejected_or_unprofitable || [];

    $("#view-root").innerHTML = `
      <div class="page-header">
        <div><h1>Find Stock Nearby</h1><div class="page-sub">Discover nearby shops with extra stock and compare profitable transfers against supplier prices.</div></div>
        <div class="header-actions">
          <select id="nearby-product-filter" style="width:auto"><option value="">All Available Products</option>${Array.from(uniqueCanon.entries()).map(([cid, name]) => `<option value="${cid}" ${String(state.nearbyProductId) === String(cid) ? "selected" : ""}>${esc(name)}</option>`).join("")}</select>
          <select id="nearby-radius-filter" style="width:auto">${[15, 35, 60].map((r) => `<option value="${r}" ${state.nearbyRadius === r ? "selected" : ""}>Within ${r} km</option>`).join("")}</select>
        </div>
      </div>

      <div class="tabs" id="nearby-tabs">
        <button type="button" class="tab-btn ${state.nearbyTab === "nearby" ? "active" : ""}" data-tab="nearby">Nearby Extra Stock (${visibleMatches.length})</button>
        <button type="button" class="tab-btn ${state.nearbyTab === "opportunities" ? "active" : ""}" data-tab="opportunities">Profitable Stock Opportunities (${opps.length})</button>
      </div>

      ${
        state.nearbyTab === "opportunities"
          ? `
        <section class="card">
          <div class="card-head">
            <div><div class="card-title">Profitable Stock Opportunities</div><div class="card-sub">Ranked by net economic benefit vs buying independently from suppliers (including delivery &amp; handling costs).</div></div>
          </div>
          ${
            opps.length
              ? `<div class="table-wrap"><table>
                  <thead><tr><th>Product</th><th>Donor Shop</th><th>Recipient Shop</th><th class="num">Qty</th><th class="num">Supplier Cost</th><th class="num">Transfer Value</th><th class="num">Delivery</th><th class="num">Break-Even Freight</th><th class="num">Buyer Savings</th><th class="num">Donor Margin</th><th class="num">Network Benefit</th><th>Action</th></tr></thead>
                  <tbody>
                    ${opps
                      .map(
                        (o, idx) => `<tr>
                          <td><strong>${esc(o.product_name)}</strong><div style="font-size:11px;color:var(--muted)">${esc(o.distance_km)} km · ${esc(o.viability_label || "Profitable Transfer")}</div></td>
                          <td>${esc(o.donor_shop_name)}</td>
                          <td>${esc(o.recipient_shop_name)}</td>
                          <td class="num">${esc(formatQty(o.transfer_quantity, o.unit))}</td>
                          <td class="num">${esc(formatINR(o.supplier_purchase_cost_paise))}</td>
                          <td class="num">${esc(formatINR(o.proposed_transfer_value_paise))}</td>
                          <td class="num">${esc(formatINR(o.delivery_cost_paise))}</td>
                          <td class="num">${esc(formatINR(o.break_even_delivery_paise))}</td>
                          <td class="num" style="color:var(--green-dark);font-weight:700">+${esc(formatINR(o.recipient_savings_paise))}</td>
                          <td class="num" style="color:var(--green-dark)">+${esc(formatINR(o.donor_gross_margin_paise))}</td>
                          <td class="num" style="color:var(--green-dark);font-weight:700">+${esc(formatINR(o.network_benefit_paise))}</td>
                          <td>
                            <div style="display:flex;gap:6px;flex-wrap:wrap">
                              <button type="button" class="btn secondary sm opp-compare-btn" data-idx="${idx}">Compare Costs</button>
                              ${o.recipient_shop_id === state.shop.shop_id ? `<button type="button" class="btn sm opp-request-btn" data-idx="${idx}">Request Transfer</button>` : ""}
                              <button type="button" class="btn secondary sm opp-reject-btn" data-idx="${idx}">Reject</button>
                            </div>
                          </td>
                        </tr>`
                      )
                      .join("")}
                  </tbody>
                </table></div>`
              : `<div class="notice">${esc(oppData.empty_reason || "No economically beneficial stock transfers were identified using the current prices and delivery costs.")}</div>`
          }
        </section>

        ${
          rejectedOpps.length
            ? `<section class="card">
                <div class="card-head"><div><div class="card-title">Excluded or Unprofitable Pairs (${rejectedOpps.length})</div><div class="card-sub">Pairs skipped because buying from a supplier is cheaper, distance is too far, or donor minimum stock must be protected.</div></div></div>
                <div class="list-stack" style="gap:8px">
                  ${rejectedOpps
                    .slice(0, 6)
                    .map(
                      (r) => `<div style="padding:10px 12px;border:1px solid var(--border);border-radius:8px;display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;background:#fff">
                        <div><strong>${esc(r.product_name)}</strong> · ${esc(r.donor_shop_name)} → ${esc(r.recipient_shop_name)} ${statusPill(r.viability_label || "Not Economically Viable", r.viability_status === "INSUFFICIENT_DATA" ? "grey" : "orange")}</div>
                        <div style="font-size:13px;color:var(--orange)">${esc((r.reasons || []).join("; "))}</div>
                      </div>`
                    )
                    .join("")}
                </div>
              </section>`
            : ""
        }
      `
          : `
        <section class="card" style="padding:14px"><input id="nearby-search" type="search" placeholder="Search product or nearby shop (e.g., Atta, Sugar, Pune)" value="${esc(state.nearbySearch)}" /></section>

        <section class="nearby-split">
          <div class="nearby-list" id="nearby-list">
            ${
              visibleMatches.length
                ? visibleMatches
                    .map(
                      (m, idx) => `<div class="nearby-card"><div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px"><div><div style="font-weight:700;font-size:15px">${esc(m.donor_shop_name.replace("[DEMO DATA] ", ""))}</div><div style="font-size:12px;color:var(--muted)">${esc(m.distance_km)} km away · ${esc(m.city)}${m.eta_minutes ? ` · ETA ~${esc(m.eta_minutes)} min` : ""}</div></div><span class="pill green">${esc(formatQty(m.available_quantity, m.unit))}</span></div><div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap"><div><div style="font-weight:600;font-size:14px">${esc(m.product_name)}</div><div style="font-size:12px;color:var(--muted)">Asking: ${esc(formatINR(m.indicative_price, { isPaise: false, decimals: 0 }))}/${esc(m.unit)}${m.estimated_delivery_charge ? ` · Delivery ~${esc(formatINR(m.estimated_delivery_charge, { isPaise: false, decimals: 0 }))}` : ""}</div></div><button type="button" class="btn sm req-stock-btn" data-idx="${idx}">Request Stock</button></div></div>`
                    )
                    .join("")
                : `<div class="card" style="color:var(--muted)">No nearby shops currently have extra stock matching this filter within ${state.nearbyRadius} km.</div>`
            }
          </div>
          <div class="card" style="padding:10px">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:0 4px 8px;flex-wrap:wrap">
              <div class="tabs">
                ${[["local", "Vector"], ["street", "Street"], ["satellite", "Satellite"], ["hybrid", "Hybrid"], ["terrain", "Terrain"]]
                  .map(([sm, lbl]) => `<button type="button" class="tab-btn nearby-style-btn ${state.nearbyStyleMode === sm ? "active" : ""}" data-sm="${sm}">${lbl}</button>`)
                  .join("")}
              </div>
              <span style="font-size:12px;color:var(--muted)"><strong style="color:#2563eb">● Your Shop</strong> · <strong style="color:#16a34a">● Surplus Shop</strong></span>
            </div>
            <div id="nearby-tile-fallback" class="notice" hidden></div>
            ${!data.shop?.latitude || !data.shop?.longitude ? `<div class="notice error">Shop coordinates are missing. Please open <button type="button" class="btn secondary sm" id="nearby-go-settings">Settings &amp; Profile</button> to geocode and confirm your shop location.</div>` : ""}
            <div id="kirana-map" aria-label="MapLibre map of nearby shops"></div>
          </div>
        </section>
      `
      }
    `;

    $$("#nearby-tabs .tab-btn").forEach((b) => b.addEventListener("click", () => { state.nearbyTab = b.dataset.tab; renderNearby(); }));
    $("#nearby-product-filter").addEventListener("change", (e) => { state.nearbyProductId = e.target.value; renderNearby(); });
    $("#nearby-radius-filter").addEventListener("change", (e) => { state.nearbyRadius = Number(e.target.value); renderNearby(); });

    if (state.nearbyTab === "opportunities") {
      $$(".opp-compare-btn").forEach((b) => b.addEventListener("click", () => openCompareCostsModal(opps[Number(b.dataset.idx)])));
      $$(".opp-request-btn").forEach((b) => b.addEventListener("click", () => {
        const opp = opps[Number(b.dataset.idx)];
        openRequestStockModal(
          {
            donor_shop_id: opp.donor_shop_id,
            donor_shop_name: opp.donor_shop_name,
            canonical_product_id: opp.canonical_product_id,
            product_name: opp.product_name,
            unit: opp.unit,
            available_quantity: opp.donor_available_stock,
            distance_km: opp.distance_km,
            indicative_price: opp.proposed_unit_price,
            estimated_delivery_charge: Math.round(Number(opp.delivery_cost_paise || 0) / 100),
          },
          { quantity: opp.transfer_quantity, proposed_price: opp.proposed_unit_price }
        );
      }));
      $$(".opp-reject-btn").forEach((b) => b.addEventListener("click", async () => {
        const opp = opps[Number(b.dataset.idx)];
        b.disabled = true;
        try {
          await apiFetch(`/shops/${state.shop.shop_id}/kirana/opportunities/reject`, {
            method: "POST",
            body: JSON.stringify({
              donor_shop_id: opp.donor_shop_id,
              buyer_shop_id: opp.recipient_shop_id,
              canonical_product_id: opp.canonical_product_id,
              reason: "Rejected from Profitable Opportunities",
            }),
          });
          renderNearby();
        } catch (err) {
          b.disabled = false;
          alert(err.message);
        }
      }));
      return;
    }

    $("#nearby-search").addEventListener("input", (e) => { state.nearbySearch = e.target.value; renderNearby(); });
    $("#nearby-go-settings")?.addEventListener("click", () => navigate("settings"));
    $$(".nearby-style-btn").forEach((b) => b.addEventListener("click", () => { state.nearbyStyleMode = b.dataset.sm; renderNearby(); }));
    $$(".req-stock-btn").forEach((btn) => btn.addEventListener("click", () => openRequestStockModal(visibleMatches[Number(btn.dataset.idx)])));

    if (data.shop?.latitude && data.shop?.longitude) {
      const center = [Number(data.shop.longitude), Number(data.shop.latitude)];
      state.mapCtx = await createStockMeshMap($("#kirana-map"), {
        center,
        zoom: 11.5,
        styleMode: state.nearbyStyleMode,
        controls: true,
        onStyleFallback: (failedMode, reason) => {
          const fb = $("#nearby-tile-fallback");
          if (fb) { fb.textContent = `${failedMode.toUpperCase()} unavailable (${reason})`; fb.hidden = false; }
        },
      });
      state.mapCtx.setGeoJSON("nearby-radius", circlePolygonGeoJSON(center[0], center[1], state.nearbyRadius));
      state.mapCtx.map.addLayer({ id: "nearby-radius-fill", type: "fill", source: "nearby-radius", paint: { "fill-color": "#1b5e3f", "fill-opacity": 0.08 } });
      state.mapCtx.map.addLayer({ id: "nearby-radius-ring", type: "line", source: "nearby-radius", paint: { "line-color": "#1b5e3f", "line-width": 1.6 } });

      const meEl = document.createElement("div");
      meEl.className = "ml-shop-pin me";
      meEl.textContent = "Your Shop";
      state.mapCtx.addMarker(center, meEl, `<strong>Your Shop:</strong> ${esc(data.shop.name)}`);

      const seen = new Set();
      const coords = [center];
      visibleMatches.forEach((m) => {
        if (!m.latitude || !m.longitude || seen.has(m.donor_shop_id)) return;
        seen.add(m.donor_shop_id);
        const pt = [Number(m.longitude), Number(m.latitude)];
        coords.push(pt);
        const el = document.createElement("button");
        el.type = "button";
        el.className = "ml-shop-pin surplus";
        el.textContent = m.donor_shop_name.replace("[DEMO DATA] ", "");
        state.mapCtx.addMarker(pt, el, `<strong>${esc(m.donor_shop_name)}</strong><br/>${esc(m.product_name)}: ${esc(formatQty(m.available_quantity, m.unit))}<br/>${esc(m.distance_km)} km away · Est. delivery ₹${esc(m.estimated_delivery_charge ?? 0)}`);
      });
      if (coords.length > 1) state.mapCtx.fitCoordinates(coords);
    }
  } catch (err) {
    if (err.message !== "Session expired") renderErrorCard(err.message, renderNearby);
  }
}

/* ==================== 6. ORDERS & TRANSFERS ==================== */

async function openOrderDetailModal(txId) {
  openModal("Order Details", `<p style="color:var(--muted)">Loading order details...</p>`);
  try {
    const data = await apiFetch(`/shops/${state.shop.shop_id}/kirana/orders/${txId}`);
    const lines = (data.lines || []).map((l) => `<div style="display:flex;justify-content:space-between;padding:8px 0;border-bottom:1px solid #edf2ef"><span><strong>${esc(l.product_name)}</strong></span><span>${esc(formatQty(l.quantity, l.unit))}</span></div>`).join("");
    const history = (data.history || []).map((h) => `<div style="display:flex;justify-content:space-between;font-size:13px;padding:6px 0;border-bottom:1px solid #edf2ef"><span>${esc(h.label)}</span><span style="color:var(--muted)">${esc(String(h.occurred_at || ""))}</span></div>`).join("");
    $("#modal-title").textContent = `Order #${data.transaction_id}`;
    $("#modal-body").innerHTML = `<div style="display:grid;gap:14px"><div style="font-size:13px;color:var(--muted)">Created on ${esc(data.created_at)}</div><div><h4 style="margin-bottom:6px">Items</h4>${lines || `<div style="color:var(--muted);font-size:13px">No line items recorded.</div>`}</div><div><h4 style="margin-bottom:6px">Activity History</h4>${history || `<div style="color:var(--muted);font-size:13px">No activity recorded yet.</div>`}</div></div>`;
  } catch (err) {
    $("#modal-body").innerHTML = `<div class="notice error">${esc(err.message)}</div>`;
  }
}

function openCounterOfferModal(card) {
  openModal(
    `Counter-Offer — Order #${card.transaction_id}`,
    `
    <form id="counter-offer-form" class="form-stack">
      <div id="counter-msg" class="notice error" hidden></div>
      <div style="font-size:13px;color:var(--muted)">Propose a revised quantity or unit price for <strong>${esc(card.product_name)}</strong>.</div>
      <div class="form-row">
        <label class="field"><span>Proposed Quantity (${esc(card.unit)})</span><input id="counter-qty" type="number" min="1" step="0.5" value="${esc(card.quantity)}" required /></label>
        <label class="field"><span>Proposed Unit Price (₹)</span><input id="counter-price" type="number" min="1" step="0.01" value="${esc(card.unit_price || 1)}" required /></label>
      </div>
      <label class="field"><span>Note to ${esc(card.other_shop_name)}</span><input id="counter-note" type="text" placeholder="e.g., Can spare up to this quantity today" /></label>
      <button type="submit" class="btn">Send Counter-Offer</button>
    </form>
  `,
    (modal) => {
      $("#counter-offer-form", modal).addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          await apiFetch(`/shops/${state.shop.shop_id}/kirana/orders/${card.transaction_id}/action`, {
            method: "POST",
            body: JSON.stringify({
              action: "counter",
              version: Number(card.version),
              counter_quantity: Number($("#counter-qty", modal).value),
              counter_price: Number($("#counter-price", modal).value),
              note: $("#counter-note", modal).value.trim() || null,
            }),
          });
          state.overviewCache = null;
          closeModal();
          renderOrders();
        } catch (err) {
          const msg = $("#counter-msg", modal);
          msg.textContent = err.message;
          msg.hidden = false;
        }
      });
    }
  );
}

async function renderOrders() {
  setLoading("Loading Orders & Transfers...");
  try {
    const data = await apiFetch(`/shops/${state.shop.shop_id}/kirana/orders`);
    const inc = data.incoming || [];
    const out = data.outgoing || [];
    const dlv = data.deliveries || [];
    const pay = data.payments || [];
    const allMap = new Map();
    [...inc, ...out, ...dlv, ...pay].forEach((c) => allMap.set(c.transaction_id, c));
    const allOrders = Array.from(allMap.values());
    const awaiting = allOrders.filter((c) => c.state === "awaiting_approval");
    const completed = allOrders.filter((c) => c.state === "completed" || c.state === "delivered");
    const cancelled = allOrders.filter((c) => ["rejected", "cancelled", "expired", "failed"].includes(c.state));
    const buckets = {
      all: allOrders,
      incoming: inc,
      outgoing: out,
      awaiting,
      deliveries: dlv,
      payments: pay,
      completed,
      cancelled,
    };
    const items = buckets[state.ordersTab] || inc;

    const cardsHtml = items.length
      ? items.map((card) => `
      <article class="order-card">
        <div class="order-head">
          <div>
            <div style="font-weight:700;font-size:16px">${esc(card.direction === "incoming" ? `From / Buyer: ${card.other_shop_name}` : `To / Supplier: ${card.other_shop_name}`)}</div>
            <div style="font-size:14px;margin-top:2px"><strong>${esc(card.product_name)}</strong> · ${esc(formatQty(card.quantity, card.unit))}${card.total_paise ? ` · <strong>${esc(formatINR(card.total_paise))}</strong>` : ""}</div>
            <div style="font-size:12px;color:var(--muted);margin-top:3px">Order #${card.transaction_id} · ${esc(card.created_at)}${card.eta ? ` · Estimated delivery: ${esc(card.eta)}` : ""}${card.delivery_preference ? ` · ${esc(card.delivery_preference)}` : ""}</div>
            ${card.expected_earnings_paise != null ? `<div style="font-size:12px;color:var(--green-dark);margin-top:3px">Expected Earnings: <strong>${esc(formatINR(card.expected_earnings_paise))}</strong>${card.remaining_stock_after_transfer != null ? ` · Stock left after transfer: <strong>${esc(formatQty(card.remaining_stock_after_transfer, card.unit))}</strong>` : ""}</div>` : ""}
          </div>
          ${statusPill(card.status_label, card.status_label === "Completed" || card.status_label === "Delivered" ? "green" : card.status_label === "Cancelled" || card.status_label === "Rejected" ? "red" : "orange")}
        </div>
        <div class="timeline">${(card.timeline || []).map((step, idx) => `${idx > 0 ? `<span class="step-line"></span>` : ""}<span class="step-node ${step.done ? "done" : ""}"><span class="step-dot"></span><span>${esc(step.label)}</span></span>`).join("")}</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          ${card.needs_my_approval ? `<button type="button" class="btn sm order-act-btn" data-tx="${card.transaction_id}" data-ver="${card.version}" data-act="accept">Accept &amp; Reserve</button>${card.can_counter ? `<button type="button" class="btn secondary sm order-counter-btn" data-tx="${card.transaction_id}">Counter-Offer</button>` : ""}<button type="button" class="btn danger sm order-act-btn" data-tx="${card.transaction_id}" data-ver="${card.version}" data-act="reject">Reject</button>` : ""}
          ${card.can_prepare ? `<button type="button" class="btn secondary sm order-act-btn" data-tx="${card.transaction_id}" data-ver="${card.version}" data-act="prepare">Mark Preparing</button>` : ""}
          ${card.can_dispatch ? `<button type="button" class="btn sm order-act-btn" data-tx="${card.transaction_id}" data-ver="${card.version}" data-act="dispatch">Dispatch Order</button>` : ""}
          ${card.can_confirm_delivery ? `<button type="button" class="btn soft-green sm order-deliver-btn" data-tx="${card.transaction_id}">Confirm Delivery</button>` : ""}
          ${card.can_record_payment ? `<button type="button" class="btn sm order-pay-btn" data-tx="${card.transaction_id}">Mark Payment Completed (${esc(formatINR(card.outstanding_paise))})</button>` : ""}
          <button type="button" class="btn secondary sm order-detail-btn" data-tx="${card.transaction_id}">View Details</button>
        </div>
      </article>`).join("")
      : `<div class="card" style="color:var(--muted);text-align:center;padding:28px">No orders in this section yet.</div>`;

    $("#view-root").innerHTML = `
      <div class="page-header">
        <div><h1>Orders &amp; Transfers</h1><div class="page-sub">Accept or counter stock requests, reserve inventory, dispatch deliveries, and record payments.</div></div>
        <div class="header-actions"><button type="button" class="btn secondary" id="orders-find-nearby">Request Nearby Stock</button></div>
      </div>
      <div class="tabs" id="orders-tabs">
        <button type="button" class="tab-btn ${state.ordersTab === "all" ? "active" : ""}" data-tab="all">All Orders (${buckets.all.length})</button>
        <button type="button" class="tab-btn ${state.ordersTab === "incoming" ? "active" : ""}" data-tab="incoming">Incoming Requests (${buckets.incoming.length})</button>
        <button type="button" class="tab-btn ${state.ordersTab === "outgoing" ? "active" : ""}" data-tab="outgoing">Outgoing Requests (${buckets.outgoing.length})</button>
        <button type="button" class="tab-btn ${state.ordersTab === "awaiting" ? "active" : ""}" data-tab="awaiting">Awaiting Approval (${buckets.awaiting.length})</button>
        <button type="button" class="tab-btn ${state.ordersTab === "deliveries" ? "active" : ""}" data-tab="deliveries">In Delivery (${buckets.deliveries.length})</button>
        <button type="button" class="tab-btn ${state.ordersTab === "payments" ? "active" : ""}" data-tab="payments">Payments (${buckets.payments.length})</button>
        <button type="button" class="tab-btn ${state.ordersTab === "completed" ? "active" : ""}" data-tab="completed">Completed (${buckets.completed.length})</button>
        <button type="button" class="tab-btn ${state.ordersTab === "cancelled" ? "active" : ""}" data-tab="cancelled">Cancelled (${buckets.cancelled.length})</button>
      </div>
      <section class="list-stack">${cardsHtml}</section>
    `;

    $("#orders-find-nearby").addEventListener("click", () => navigate("nearby"));
    $$("#orders-tabs .tab-btn").forEach((b) => b.addEventListener("click", () => { state.ordersTab = b.dataset.tab; renderOrders(); }));
    $$(".order-detail-btn").forEach((b) => b.addEventListener("click", () => openOrderDetailModal(b.dataset.tx)));
    $$(".order-counter-btn").forEach((b) => b.addEventListener("click", () => {
      const card = items.find((c) => String(c.transaction_id) === String(b.dataset.tx));
      if (card) openCounterOfferModal(card);
    }));
    $$(".order-act-btn").forEach((b) => b.addEventListener("click", async () => {
      b.disabled = true;
      try {
        await apiFetch(`/shops/${state.shop.shop_id}/kirana/orders/${b.dataset.tx}/action`, {
          method: "POST",
          body: JSON.stringify({ action: b.dataset.act, version: Number(b.dataset.ver) }),
        });
        state.overviewCache = null;
        state.inventoryCache = null;
        renderOrders();
      } catch (err) { b.disabled = false; alert(err.message); }
    }));
    $$(".order-deliver-btn").forEach((b) => b.addEventListener("click", async () => {
      b.disabled = true;
      try {
        await apiFetch(`/shops/${state.shop.shop_id}/kirana/orders/${b.dataset.tx}/confirm-delivery`, { method: "POST" });
        state.overviewCache = null; state.inventoryCache = null; renderOrders();
      } catch (err) { b.disabled = false; alert(err.message); }
    }));
    $$(".order-pay-btn").forEach((b) => b.addEventListener("click", async () => {
      b.disabled = true;
      try {
        await apiFetch(`/shops/${state.shop.shop_id}/kirana/orders/${b.dataset.tx}/record-payment`, { method: "POST" });
        state.overviewCache = null; renderOrders();
      } catch (err) { b.disabled = false; alert(err.message); }
    }));
  } catch (err) {
    if (err.message !== "Session expired") renderErrorCard(err.message, renderOrders);
  }
}

/* ==================== 7. TRANSPORT & DELIVERIES ==================== */

async function renderTransport() {
  setLoading("Loading Transport & Deliveries Map...");
  try {
    state.transportHandle = await renderTransportDashboard({
      root: $("#view-root"),
      shopId: state.shop.shop_id,
      apiFetch,
      formatINR,
      formatQty,
      openModal,
      closeModal,
      onNavigate: navigate,
      onAfterAction: () => { state.overviewCache = null; state.inventoryCache = null; },
    });
  } catch (err) {
    if (err.message !== "Session expired") renderErrorCard(err.message, renderTransport);
  }
}

/* ==================== 8. MY FINANCES ==================== */

async function renderFinances() {
  setLoading("Loading My Finances...");
  try {
    const params = new URLSearchParams({ range: state.financeRange });
    if (state.financeRange === "custom" && state.financeStart && state.financeEnd) {
      params.set("start", state.financeStart);
      params.set("end", state.financeEnd);
    }
    const data = await apiFetch(`/shops/${state.shop.shop_id}/kirana/finances?${params.toString()}`);
    const mi = data.money_in || {};
    const mo = data.money_out || {};
    const pm = data.pending_money || {};
    const perf = data.performance || {};

    $("#view-root").innerHTML = `
      <div class="page-header">
        <div><h1>My Finances</h1><div class="page-sub">Your shop's income, expenses, and pending payments (${esc(data.period?.start_date)} to ${esc(data.period?.end_date)}).</div></div>
        <div class="header-actions">
          <div class="tabs" id="fin-range-tabs">${[["today", "Today"], ["7d", "7 Days"], ["30d", "30 Days"], ["custom", "Custom"]].map(([r, lbl]) => `<button type="button" class="tab-btn ${state.financeRange === r ? "active" : ""}" data-range="${r}">${lbl}</button>`).join("")}</div>
          ${state.financeRange === "custom" ? `<input id="fin-start" type="date" value="${esc(state.financeStart || data.period?.start_date || "")}" style="width:auto" /><input id="fin-end" type="date" value="${esc(state.financeEnd || data.period?.end_date || "")}" style="width:auto" /><button type="button" class="btn sm" id="fin-apply-custom">Apply</button>` : ""}
        </div>
      </div>

      <section class="kpi-grid">
        <div class="kpi-card tone-green"><div class="kpi-icon">↑</div><div><div class="kpi-value">${esc(formatINR(mi.total_paise))}</div><div class="kpi-label">Money In</div><div class="kpi-meta">Sales: ${esc(formatINR(mi.sales_received_paise))} · Peers: ${esc(formatINR(mi.money_from_other_shops_paise))}</div></div></div>
        <div class="kpi-card tone-red"><div class="kpi-icon">↓</div><div><div class="kpi-value">${esc(formatINR(mo.total_paise))}</div><div class="kpi-label">Money Out</div><div class="kpi-meta">Purchases: ${esc(formatINR(mo.stock_purchases_paise))} · Delivery: ${esc(formatINR(mo.delivery_expenses_paise))}</div></div></div>
        <div class="kpi-card tone-orange"><div class="kpi-icon">⏱</div><div><div class="kpi-value">${esc(formatINR(pm.total_pending_paise))}</div><div class="kpi-label">Pending Money</div><div class="kpi-meta">Shop-to-shop pending: ${esc(formatINR(pm.pending_shop_to_shop_paise))}</div></div></div>
        <div class="kpi-card tone-green"><div class="kpi-icon">₹</div><div><div class="kpi-value">${esc(formatINR(perf.estimated_gross_profit_paise))}</div><div class="kpi-label">Estimated Gross Profit</div><div class="kpi-meta">Total Sales: ${esc(formatINR(perf.total_sales_paise))}</div></div></div>
      </section>

      <section class="grid-even">
        <div class="card"><div class="card-title"><span>A. Money In</span></div><div class="list-stack" style="font-size:14px"><div style="display:flex;justify-content:space-between"><span>Sales Received</span><strong>${esc(formatINR(mi.sales_received_paise))}</strong></div><div style="display:flex;justify-content:space-between"><span>Money Received from Other Shops</span><strong>${esc(formatINR(mi.money_from_other_shops_paise))}</strong></div><div style="display:flex;justify-content:space-between"><span>Other Income</span><strong>${esc(formatINR(mi.other_income_paise))}</strong></div></div></div>
        <div class="card"><div class="card-title"><span>B. Money Out</span></div><div class="list-stack" style="font-size:14px"><div style="display:flex;justify-content:space-between"><span>Stock Purchases</span><strong>${esc(formatINR(mo.stock_purchases_paise))}</strong></div><div style="display:flex;justify-content:space-between"><span>Payments to Other Shops</span><strong>${esc(formatINR(mo.payments_to_suppliers_and_peers_paise))}</strong></div><div style="display:flex;justify-content:space-between"><span>Delivery &amp; Other Expenses</span><strong>${esc(formatINR((mo.delivery_expenses_paise || 0) + (mo.other_expenses_paise || 0)))}</strong></div></div></div>
      </section>

      <section class="grid-even">
        <div class="card"><div class="card-title"><span>C. Pending Money</span></div><div class="list-stack" style="font-size:14px"><div style="display:flex;justify-content:space-between"><span>Pending Shop-to-Shop Payments</span><strong>${esc(formatINR(pm.pending_shop_to_shop_paise))}</strong></div><div style="display:flex;justify-content:space-between"><span>Customer Dues</span><strong>${pm.customers_owe_note ? esc(pm.customers_owe_note) : esc(formatINR(pm.customers_owe_paise))}</strong></div><div style="display:flex;justify-content:space-between"><span>Refunds / Supplier Dues</span><strong>${esc(formatINR(pm.owed_to_suppliers_paise))}</strong></div></div></div>
        <div class="card"><div class="card-title"><span>D. Business Performance</span></div><div class="list-stack" style="font-size:14px"><div style="display:flex;justify-content:space-between"><span>Total Sales</span><strong>${esc(formatINR(perf.total_sales_paise))}</strong></div><div style="display:flex;justify-content:space-between"><span>Purchase Cost of Goods Sold</span><strong>${esc(formatINR(perf.total_purchase_cost_paise))}</strong></div><div style="display:flex;justify-content:space-between"><span>Estimated Gross Profit</span><strong style="color:var(--green-dark)">${esc(formatINR(perf.estimated_gross_profit_paise))}</strong></div><div style="display:flex;justify-content:space-between"><span>Refunds &amp; Expenses</span><strong>${esc(formatINR((perf.refunds_paise || 0) + (perf.expenses_paise || 0)))}</strong></div></div></div>
      </section>

      <section class="grid-2">
        <div class="card"><div class="card-title"><span>Income vs Expenses</span></div><div class="chart-box"><canvas id="fin-ive-chart"></canvas></div></div>
        <div class="card"><div class="card-title"><span>Expense Breakdown</span></div><div class="chart-box"><canvas id="fin-exp-donut"></canvas></div></div>
      </section>
      <section class="card"><div class="card-title"><span>Daily Sales &amp; Estimated Profit Trend</span></div><div class="chart-box"><canvas id="fin-daily-chart"></canvas></div></section>
    `;

    $$("#fin-range-tabs .tab-btn").forEach((b) => b.addEventListener("click", () => { state.financeRange = b.dataset.range; renderFinances(); }));
    $("#fin-apply-custom")?.addEventListener("click", () => { state.financeStart = $("#fin-start").value; state.financeEnd = $("#fin-end").value; renderFinances(); });

    if (window.Chart) {
      const charts = data.charts || {};
      const ive = charts.income_vs_expenses || [];
      state.charts.finIve = new Chart($("#fin-ive-chart"), {
        type: "bar",
        data: { labels: ive.map((r) => r.label), datasets: [{ label: "Income (₹)", data: ive.map((r) => Math.round((r.income_paise || 0) / 100)), backgroundColor: "#1b5e3f", borderRadius: 4 }, { label: "Expenses (₹)", data: ive.map((r) => Math.round((r.expenses_paise || 0) / 100)), backgroundColor: "#c98a82", borderRadius: 4 }] },
        options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true } } },
      });
      const exp = (charts.expense_breakdown || []).filter((e) => e.amount_paise > 0);
      state.charts.finExp = new Chart($("#fin-exp-donut"), {
        type: "doughnut",
        data: { labels: exp.length ? exp.map((e) => e.label) : ["No expenses recorded"], datasets: [{ data: exp.length ? exp.map((e) => Math.round(e.amount_paise / 100)) : [1], backgroundColor: exp.length ? ["#1b5e3f", "#c27803", "#b42318"] : ["#e5e7e2"] }] },
        options: { responsive: true, maintainAspectRatio: false, cutout: "64%" },
      });
      const daily = charts.daily_sales_and_profit || [];
      state.charts.finDaily = new Chart($("#fin-daily-chart"), {
        type: "line",
        data: { labels: daily.map((d) => d.date.slice(5)), datasets: [{ label: "Daily Sales (₹)", data: daily.map((d) => Math.round((d.sales_paise || 0) / 100)), borderColor: "#1b5e3f", borderWidth: 2, tension: 0.25 }, { label: "Estimated Gross Profit (₹)", data: daily.map((d) => Math.round((d.estimated_profit_paise || 0) / 100)), borderColor: "#52796f", borderWidth: 1.75, tension: 0.25 }] },
        options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true } } },
      });
    }
  } catch (err) {
    if (err.message !== "Session expired") renderErrorCard(err.message, renderFinances);
  }
}

/* ==================== 9. BUSINESS INSIGHTS ==================== */

function renderInsights() {
  destroyViews();
  const id = state.shop.shop_id;
  const reports = [
    ["overview", "Shop Summary CSV"],
    ["inventory", "Full Inventory & Expiry CSV"],
    ["finance", "Income & Expenses CSV"],
    ["slow-moving", "Slow & Dead Stock CSV"],
    ["trends", "Product Demand & Trends CSV"],
    ["settlements", "Orders & Payments CSV"],
  ];

  $("#view-root").innerHTML = `
    <div class="page-header"><div><h1>Business Insights &amp; Downloads</h1><div class="page-sub">Download simple Excel-ready CSV reports or open advanced admin tools.</div></div></div>
    <section class="card"><div class="card-title"><span>Download Shop Reports (CSV)</span></div><div class="grid-3">${reports.map(([slug, title]) => `<a class="btn secondary" href="/shops/${id}/analytics/reports/${slug}.csv" download>${esc(title)}</a>`).join("")}<a class="btn secondary" href="/shops/${id}/exports/analysis?format=csv" download>Complete Shop Export CSV</a></div></section>
    <section class="card"><div class="card-title"><span>Advanced &amp; Administrator Views</span></div><p style="font-size:14px;color:var(--muted);margin-bottom:14px">Optional advanced network views for multi-shop managers and administrators.</p><div style="display:flex;gap:10px;flex-wrap:wrap"><a class="btn soft-green" href="/dashboard/map">Network Map</a><a class="btn soft-green" href="/dashboard/analytics">Detailed Business Analytics</a><a class="btn soft-green" href="/dashboard/simulation">Digital Twin Simulator</a></div></section>
  `;
}

/* ==================== 10. SETTINGS & SHOP PROFILE ==================== */

async function renderSettings() {
  destroyViews();
  const shop = state.shop || {};
  $("#view-root").innerHTML = `
    <div class="page-header"><div><h1>Settings &amp; Shop Profile</h1><div class="page-sub">Manage your shop details, session security, and credentials.</div></div><div class="header-actions"><button type="button" class="btn danger" id="logout-btn">Sign Out</button></div></div>
    <section class="grid-even">
      <div class="card">
        <div class="card-title"><span>Shop Profile</span></div>
        <div id="profile-msg" class="notice" hidden></div>
        <form id="profile-form" class="form-stack">
          <label class="field"><span>Shop ID</span><input type="text" value="${esc(shop.shop_id || "")}" disabled /></label>
          <div class="form-row-2"><label class="field"><span>Shop Name</span><input id="prof-name" type="text" value="${esc(shop.name || "")}" required /></label><label class="field"><span>Category</span><input id="prof-cat" type="text" value="${esc(shop.category || "General Kirana")}" /></label></div>
          <label class="field"><span>Address</span><input id="prof-addr" type="text" value="${esc(shop.address || "")}" /></label>
          <div class="form-row-2"><label class="field"><span>City</span><input id="prof-city" type="text" value="${esc(shop.city || "")}" required /></label><label class="field"><span>PIN Code</span><input id="prof-pin" type="text" value="${esc(shop.pincode || "")}" /></label></div>
          <div class="form-row-2">
            <label class="field"><span>Latitude</span><input id="prof-lat" type="number" step="0.000001" value="${esc(shop.latitude ?? "")}" /></label>
            <label class="field"><span>Longitude</span><input id="prof-lon" type="number" step="0.000001" value="${esc(shop.longitude ?? "")}" /></label>
          </div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
            <button type="button" class="btn secondary sm" id="prof-geocode-btn">Geocode Address (Preview &amp; Confirm)</button>
            <span id="prof-geocode-hint" style="font-size:12px;color:var(--muted)"></span>
          </div>
          <div class="form-row-2"><label class="field"><span>Owner Name</span><input id="prof-owner" type="text" value="${esc(shop.owner_name || "")}" /></label><label class="field"><span>Contact Phone</span><input id="prof-phone" type="tel" value="${esc(shop.contact_phone || "")}" /></label></div>
          <label class="field"><span>Email</span><input id="prof-email" type="email" value="${esc(shop.email || "")}" /></label>
          <button type="submit" class="btn">Save Profile</button>
        </form>
      </div>
      <div class="card">
        <div class="card-title"><span>Authentication &amp; Session</span></div>
        <div class="list-stack" style="font-size:14px;margin-bottom:16px">
          <div style="display:flex;justify-content:space-between"><span>Status</span>${statusPill("Connected (HTTP-only Session)", "green")}</div>
          <div style="display:flex;justify-content:space-between"><span>Store Access Key</span><code>••••••••••••••••••••</code></div>
          <div style="display:flex;justify-content:space-between"><span>Environment</span><strong>${shop.is_synthetic ? "Demo Dataset" : "Live Registered Shop"}</strong></div>
          <div style="display:flex;justify-content:space-between"><span>Session Expires</span><span>${esc(String(state.expiresAt || "").slice(0, 10))}</span></div>
        </div>
        <h4 style="margin-bottom:8px">Switch Shop or Update Access Key</h4>
        <div id="cred-msg" class="notice" hidden></div>
        <form id="cred-form" class="form-stack">
          <label class="field"><span>Shop ID</span><input id="cred-shop-id" type="number" min="1" value="${esc(shop.shop_id || "")}" required /></label>
          <label class="field"><span>Store Access Key</span><input id="cred-api-key" type="password" placeholder="Enter new or current access key" required /></label>
          <button type="submit" class="btn soft-green">Update Credentials</button>
        </form>
      </div>
    </section>
  `;

  $("#prof-geocode-btn").addEventListener("click", async () => {
    const hint = $("#prof-geocode-hint");
    hint.textContent = "Resolving address...";
    try {
      const geo = await apiFetch(`/shops/${state.shop.shop_id}/kirana/geocode-address`, {
        method: "POST",
        body: JSON.stringify({
          address: $("#prof-addr").value.trim() || null,
          city: $("#prof-city").value.trim(),
          pincode: $("#prof-pin").value.trim() || null,
        }),
      });
      if (geo.found) {
        $("#prof-lat").value = geo.latitude;
        $("#prof-lon").value = geo.longitude;
        hint.textContent = `Resolved via ${geo.source}: ${geo.display_name}. Click Save Profile to confirm.`;
      } else {
        hint.textContent = geo.message || "Could not resolve address automatically.";
      }
    } catch (err) {
      hint.textContent = err.message;
    }
  });

  $("#profile-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = $("#profile-msg");
    const latVal = $("#prof-lat").value.trim();
    const lonVal = $("#prof-lon").value.trim();
    try {
      const updated = await apiFetch(`/shops/${state.shop.shop_id}/profile`, {
        method: "PATCH",
        body: JSON.stringify({
          name: $("#prof-name").value.trim(),
          category: $("#prof-cat").value.trim() || null,
          address: $("#prof-addr").value.trim() || null,
          city: $("#prof-city").value.trim(),
          pincode: $("#prof-pin").value.trim() || null,
          latitude: latVal !== "" ? Number(latVal) : null,
          longitude: lonVal !== "" ? Number(lonVal) : null,
          owner_name: $("#prof-owner").value.trim(),
          contact_phone: $("#prof-phone").value.trim(),
          email: $("#prof-email").value.trim() || null,
        }),
      });
      state.shop = { ...state.shop, ...updated };
      showAppShell();
      msg.className = "notice"; msg.textContent = "Shop profile updated."; msg.hidden = false;
    } catch (err) {
      msg.className = "notice error"; msg.textContent = err.message; msg.hidden = false;
    }
  });

  $("#cred-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = $("#cred-msg");
    try {
      const res = await apiFetch("/auth/session", { method: "POST", body: JSON.stringify({ shop_id: Number($("#cred-shop-id").value), api_key: $("#cred-api-key").value.trim() }) });
      state.shop = res.shop; state.expiresAt = res.expires_at; state.inventoryCache = null; state.overviewCache = null;
      showAppShell();
      msg.className = "notice"; msg.textContent = "Credentials updated and active session refreshed."; msg.hidden = false;
    } catch (err) {
      msg.className = "notice error"; msg.textContent = err.message; msg.hidden = false;
    }
  });

  $("#logout-btn").addEventListener("click", async () => {
    await apiFetch("/auth/logout", { method: "POST" }).catch(() => {});
    showSetupScreen("");
  });
}

/* ==================== NOTIFICATIONS & BOOTSTRAP ==================== */

function updateNotificationBell(alerts) {
  const countEl = $("#notif-count");
  const pop = $("#notif-popover");
  if (!alerts.length) {
    countEl.hidden = true;
    pop.innerHTML = `<div style="font-size:13px;color:var(--muted)">No active stock notifications.</div>`;
    return;
  }
  countEl.textContent = String(alerts.length);
  countEl.hidden = false;
  pop.innerHTML = `<div style="font-weight:700;margin-bottom:8px">Shop Notifications (${alerts.length})</div><div class="list-stack">${alerts.slice(0, 5).map((a) => `<div style="font-size:13px;padding:8px;background:var(--orange-soft);border-radius:8px"><strong>${esc(a.product_name || "Stock Alert")}</strong><div style="color:var(--muted)">${esc(a.message)}</div></div>`).join("")}</div>`;
}

async function init() {
  $("#toggle-api-vis").addEventListener("click", () => {
    const inp = $("#setup-api-key");
    const isPw = inp.type === "password";
    inp.type = isPw ? "text" : "password";
    $("#toggle-api-vis").textContent = isPw ? "Hide" : "Show";
  });

  $("#open-register-btn").addEventListener("click", openRegistrationWizard);

  $("#setup-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const errEl = $("#setup-error");
    errEl.hidden = true;
    const btn = $("#setup-submit");
    btn.disabled = true;
    try {
      const session = await apiFetch("/auth/session", {
        method: "POST",
        body: JSON.stringify({
          shop_id: Number($("#setup-shop-id").value),
          api_key: $("#setup-api-key").value.trim(),
        }),
      });
      state.authenticated = true;
      state.expiresAt = session.expires_at;
      state.shop = session.shop;
      $("#setup-api-key").value = "";
      showAppShell();
      navigate("home");
    } catch (err) {
      errEl.className = "notice error";
      errEl.textContent = err.message;
      errEl.hidden = false;
    } finally {
      btn.disabled = false;
    }
  });
  $("#setup-form").dataset.ready = "true";

  $$("#sidebar-nav .nav-item, .sidebar-footer .nav-item, .mobile-nav button").forEach((btn) => {
    btn.addEventListener("click", () => navigate(btn.dataset.view));
  });
  $("#menu-toggle").addEventListener("click", () => $("#sidebar").classList.toggle("open"));
  $("#sidebar-collapse-btn")?.addEventListener("click", () => {
    const collapsed = $("#app-shell").classList.toggle("sidebar-collapsed");
    $("#sidebar-collapse-btn").textContent = collapsed ? "»" : "«";
  });
  $("#avatar-btn").addEventListener("click", () => navigate("settings"));
  $("#notif-btn").addEventListener("click", () => { const pop = $("#notif-popover"); pop.hidden = !pop.hidden; });
  $("#modal-backdrop").addEventListener("click", (e) => { if (e.target === $("#modal-backdrop")) closeModal(); });

  const gsInput = $("#global-search-input");
  const gsResults = $("#global-search-results");
  if (gsInput && gsResults) {
    const pages = [
      { label: "Overview Dashboard", view: "home" },
      { label: "My Inventory & Stock", view: "inventory" },
      { label: "Demand & Forecast Predictions", view: "predictions" },
      { label: "Find Stock Nearby & Profitable Transfers", view: "nearby" },
      { label: "Orders & Transfers", view: "orders" },
      { label: "Buy Stock & Suppliers", view: "buy" },
      { label: "Logistics, Routes & Heatmaps", view: "transport" },
      { label: "Sales & My Finances", view: "finances" },
      { label: "Business Insights & Analytics", view: "insights" },
      { label: "Settings & Shop Profile", view: "settings" },
    ];
    gsInput.addEventListener("input", async () => {
      const q = gsInput.value.trim().toLowerCase();
      if (!q) { gsResults.hidden = true; return; }
      const inv = await ensureInventoryList().catch(() => []);
      const prodHits = inv
        .filter((p) => p.product_name.toLowerCase().includes(q))
        .slice(0, 5)
        .map((p) => `<button type="button" class="btn secondary sm gs-prod" data-sp="${p.shop_product_id}" style="justify-content:space-between;width:100%"><span>${esc(p.product_name)}</span><span style="color:var(--muted)">${esc(formatQty(p.stock_available, p.unit))}</span></button>`);
      const pageHits = pages
        .filter((pg) => pg.label.toLowerCase().includes(q))
        .slice(0, 4)
        .map((pg) => `<button type="button" class="btn secondary sm gs-page" data-view="${pg.view}" style="justify-content:flex-start;width:100%">Go to ${esc(pg.label)}</button>`);
      gsResults.innerHTML = `<div style="display:grid;gap:6px">${[...prodHits, ...pageHits].join("") || `<div style="font-size:13px;color:var(--muted)">No matching items found.</div>`}</div>`;
      gsResults.hidden = false;
      $$(".gs-prod", gsResults).forEach((b) => b.addEventListener("click", () => { gsResults.hidden = true; openProductDetailModal(b.dataset.sp); }));
      $$(".gs-page", gsResults).forEach((b) => b.addEventListener("click", () => { gsResults.hidden = true; navigate(b.dataset.view); }));
    });
    document.addEventListener("click", (e) => {
      if (!gsResults.contains(e.target) && e.target !== gsInput) gsResults.hidden = true;
    });
  }

  try {
    const session = await apiFetch("/auth/session");
    if (session.authenticated && session.shop) {
      state.authenticated = true;
      state.expiresAt = session.expires_at;
      state.shop = session.shop;
      showAppShell();
      await navigate("home");
    } else {
      showSetupScreen("");
    }
  } catch {
    showSetupScreen("");
  }
}

init();

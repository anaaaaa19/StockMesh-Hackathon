import { createStockMeshMap } from "/geo-assets/maplibre_shared.js";
import { createRegistrationWizard } from "/geo-assets/kirana_wizard.js";
import { renderTransportDashboard } from "/geo-assets/kirana_transport.js?v=20261213-25";
import { renderSmartScanDashboard } from "/geo-assets/kirana_smartscan.js?v=20261213-25";
import { renderAdaptionOptimizationPanel } from "/geo-assets/kirana_adaption.js?v=20261213-18";
import {
  animateCounters,
  wireCarousels,
  bindExpandables,
  renderHorizontalCarousel,
  prefersReducedMotion,
} from "/geo-assets/kirana_ui.js?v=20261213-25";

if (window.Chart) {
  window.Chart.defaults.color = "#64734D";
  window.Chart.defaults.borderColor = "rgba(100, 115, 77, 0.14)";
  window.Chart.defaults.font.family = '"Nunito", "Segoe UI", system-ui, -apple-system, sans-serif';
  window.Chart.defaults.font.weight = "600";
  window.Chart.defaults.animation = prefersReducedMotion() ? false : { duration: 460, easing: "easeOutQuart" };
}

function enhanceViewMotion(root = $("#view-root")) {
  if (!root) return;
  if (!prefersReducedMotion()) {
    root.classList.remove("view-enter");
    void root.offsetWidth;
    root.classList.add("view-enter");
  }
  animateCounters(root);
  wireCarousels(root);
  bindExpandables(root);
}

const THEME_DONUT_COLORS = {
  green: "#315B2A",
  orange: "#B88435",
  red: "#B44D44",
  blue: "#64734D",
  grey: "#A7B39A",
};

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
  predictionProductId: "",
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
  smartscanCleanup: null,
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
  if (typeof state.smartscanCleanup === "function" && view !== "smartscan") {
    try { state.smartscanCleanup(); } catch {}
    state.smartscanCleanup = null;
  }
  setActiveNav(view);
  if (view === "home") await renderHome();
  else if (view === "inventory") await renderInventory();
  else if (view === "smartscan") await renderSmartScan();
  else if (view === "predictions") await renderPredictions();
  else if (view === "buy") await renderBuyStock();
  else if (view === "nearby") await renderNearby();
  else if (view === "orders") await renderOrders();
  else if (view === "transport") await renderTransport();
  else if (view === "finances") await renderFinances();
  else if (view === "insights") await renderInsights();
  else if (view === "settings") await renderSettings();
  enhanceViewMotion($("#view-root"));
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
  const titleMap = {
    sale: "Record Sale",
    add: "Add Stock Received",
    purchase: "Add Stock Received",
    reduce: "Reduce Stock",
    set: "Correct Physical Stock Count",
    damaged: "Record Damaged Stock",
    expired: "Record Expired Stock",
    waste: "Record Damaged Stock",
  };
  const normDefault = defaultOp === "purchase" ? "add" : defaultOp === "waste" ? "damaged" : defaultOp;
  const optionsHtml = products
    .map(
      (p) =>
        `<option value="${p.shop_product_id}" data-price="${p.selling_price}" data-avail="${p.stock_available}" data-reserved="${p.stock_kept_for_orders}" data-unit="${esc(p.unit)}" ${Number(preselectedSpId) === Number(p.shop_product_id) ? "selected" : ""}>${esc(p.product_name)} (${formatQty(p.stock_available, p.unit)} avail · ₹${p.selling_price})</option>`
    )
    .join("");

  openModal(
    titleMap[normDefault] || "Adjust Stock",
    `
    <form id="stock-op-form" class="form-stack">
      <div id="stock-op-msg" class="notice error" hidden></div>
      <label class="field">
        <span>Action</span>
        <select id="op-type">
          <option value="sale" ${normDefault === "sale" ? "selected" : ""}>Customer Sale (Stock Out)</option>
          <option value="add" ${normDefault === "add" ? "selected" : ""}>Add Stock Received (Stock In)</option>
          <option value="reduce" ${normDefault === "reduce" ? "selected" : ""}>Reduce Stock (Manual Deduction)</option>
          <option value="set" ${normDefault === "set" ? "selected" : ""}>Correct Total Stock Count</option>
          <option value="damaged" ${normDefault === "damaged" ? "selected" : ""}>Record Damaged Stock</option>
          <option value="expired" ${normDefault === "expired" ? "selected" : ""}>Record Expired Stock</option>
        </select>
      </label>
      <label class="field">
        <span>Product</span>
        <select id="op-product">${optionsHtml}</select>
      </label>
      <div class="form-row-2">
        <label class="field">
          <span id="op-qty-label">Quantity</span>
          <input id="op-qty" type="number" step="0.1" min="0" value="1" required />
        </label>
        <div class="field">
          <span>Preview / Validation</span>
          <div id="op-total-preview" style="padding:9px 12px;border:1px solid var(--border);border-radius:10px;background:var(--surface-soft);color:var(--text);font-weight:700">₹0</div>
        </div>
      </div>
      <label class="field">
        <span id="op-note-label">Adjustment Reason / Note</span>
        <input id="op-note" type="text" placeholder="e.g., Physical count audit, supplier delivery, breakage" maxlength="200" />
      </label>
      <button type="submit" class="btn" id="op-submit-btn">Save Record</button>
    </form>
  `,
    (modal) => {
      const updateTotal = () => {
        const sel = $("#op-product", modal);
        const opt = sel.options[sel.selectedIndex];
        const price = Number(opt?.dataset.price || 0);
        const avail = Number(opt?.dataset.avail || 0);
        const resv = Number(opt?.dataset.reserved || 0);
        const unit = opt?.dataset.unit || "unit";
        const qty = Number($("#op-qty", modal).value || 0);
        const op = $("#op-type", modal).value;
        $("#op-qty-label", modal).textContent = op === "set" ? `New Total Stock (${unit})` : `Quantity (${unit})`;
        const isAdj = op !== "sale";
        $("#op-note", modal).required = isAdj;
        $("#op-note-label", modal).textContent = isAdj ? "Adjustment Reason (required for audit log)" : "Note (optional)";
        if (op === "sale") {
          $("#op-total-preview", modal).textContent = `${formatINR(price * qty, { isPaise: false })} · Avail: ${formatQty(avail, unit)}`;
        } else if (op === "set") {
          $("#op-total-preview", modal).textContent = `Target total: ${formatQty(qty, unit)} (Min reserved: ${formatQty(resv, unit)})`;
        } else {
          $("#op-total-preview", modal).textContent = `${op === "add" ? "+" : "-"}${formatQty(qty, unit)} · Avail now: ${formatQty(avail, unit)}`;
        }
      };
      $("#op-product", modal).addEventListener("change", updateTotal);
      $("#op-qty", modal).addEventListener("input", updateTotal);
      $("#op-type", modal).addEventListener("change", updateTotal);
      updateTotal();

      $("#stock-op-form", modal).addEventListener("submit", async (event) => {
        event.preventDefault();
        const msg = $("#stock-op-msg", modal);
        msg.hidden = true;
        const sel = $("#op-product", modal);
        const opt = sel.options[sel.selectedIndex];
        const avail = Number(opt?.dataset.avail || 0);
        const resv = Number(opt?.dataset.reserved || 0);
        const op = $("#op-type", modal).value;
        const spId = Number(sel.value);
        const qty = Number($("#op-qty", modal).value);
        const note = $("#op-note", modal).value.trim();

        if (op !== "set" && qty <= 0) {
          msg.textContent = "Quantity must be greater than zero.";
          msg.hidden = false;
          return;
        }
        if ((op === "sale" || op === "reduce" || op === "damaged" || op === "expired") && qty > avail) {
          msg.textContent = `Cannot deduct ${qty}; only ${avail} unreserved units are available.`;
          msg.hidden = false;
          return;
        }
        if (op === "set" && qty < resv) {
          msg.textContent = `Stock count cannot be set below reserved stock (${resv}).`;
          msg.hidden = false;
          return;
        }
        if (op !== "sale" && note.length < 2) {
          msg.textContent = "Please provide an adjustment reason for the inventory audit trail.";
          msg.hidden = false;
          return;
        }

        await withBusyButton($("#op-submit-btn", modal), async () => {
          try {
            if (op === "sale") {
              await apiFetch(`/shops/${state.shop.shop_id}/inventory/${spId}/operations`, {
                method: "POST",
                body: JSON.stringify({
                  operation: "sale",
                  quantity: qty,
                  idempotency_key: `kirana-sale-${spId}-${Date.now()}`,
                  note: note || "Counter sale recorded in StockMesh",
                }),
              });
            } else {
              const res = await apiFetch(`/shops/${state.shop.shop_id}/kirana/inventory/bulk`, {
                method: "POST",
                body: JSON.stringify({ updates: [{ shop_product_id: spId, mode: op, quantity: qty, reason: note }] }),
              });
              if ((res.errors || []).length) {
                throw new Error(res.errors[0].error);
              }
            }
            state.inventoryCache = null;
            state.overviewCache = null;
            closeModal();
            showToast("Inventory record saved.");
            navigate(state.view);
          } catch (err) {
            msg.textContent = err.message;
            msg.hidden = false;
          }
        });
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
            const syntheticCount = Number(res.synthetic_rows || 0);
            msg.innerHTML = `<div>Accepted <strong>${esc(res.accepted_rows ?? 0)}</strong> sales rows.${syntheticCount ? ` Includes <strong>${esc(syntheticCount)}</strong> clearly labeled synthetic demo rows; forecasts calculate when opened.` : ""}${res.rejected_rows ? ` Quarantined invalid rows: <strong>${esc(res.rejected_rows)}</strong>.` : ""}</div>`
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
    const data = await apiFetch(`/shops/${state.shop.shop_id}/kirana/overview?days=${state.overviewRange}`);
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
            (sg, idx) => `
        <div class="sm-expand-card ${sg.tone === "orange" ? "suggestion-row orange" : sg.tone === "green" ? "suggestion-row green" : ""}" data-expand-card style="display:grid;gap:8px">
          <div class="sm-expand-head">
            <div>
              <div style="font-weight:700;color:#263D20">${esc(sg.title)}</div>
              <div style="font-size:12.5px;color:var(--muted)">${esc(sg.what_happened || sg.detail)}</div>
            </div>
            <div style="display:inline-flex;gap:6px;align-items:center">
              ${sg.why_it_matters ? `<button type="button" class="sm-expand-btn" data-expand-toggle aria-expanded="false">Details ▾</button>` : ""}
              <button type="button" class="btn soft-green sm home-sg-btn" data-sg-idx="${idx}">${esc(sg.action_label || "Open")}</button>
            </div>
          </div>
          ${
            sg.why_it_matters
              ? `<div class="sm-expand-panel" data-expand-panel hidden>
                  <div>${esc(sg.why_it_matters)}</div>
                  ${sg.expected_benefit_paise ? `<div>Est. financial impact: <strong class="num">${esc(formatINR(sg.expected_benefit_paise))}</strong></div>` : ""}
                </div>`
              : ""
          }
        </div>`
          )
          .join("")
      : `<div style="color:var(--muted);font-size:14px">No urgent suggestions right now.</div>`;

    const topSelling = data.top_selling || [];
    const topSellingCarouselHtml = topSelling.length
      ? renderHorizontalCarousel({
          id: "home-top-carousel",
          title: `Fast-Moving Products (${state.overviewRange}d)`,
          subtitle: "Best-selling items ranked by revenue in the selected period",
          compact: true,
          items: topSelling,
          renderItem: (t, idx) => `
            <div class="sm-carousel-card home-top-card" data-sp-id="${t.shop_product_id || ""}" style="cursor:${t.shop_product_id ? "pointer" : "default"}">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
                <span class="pill green">#${idx + 1}</span>
                <span class="num" style="font-size:12.5px;font-weight:700;color:#64734D">${esc(formatQty(t.quantity_sold ?? 0, t.unit || "u"))} sold</span>
              </div>
              <div style="font-weight:800;font-size:14px;color:#263D20">${esc(t.product_name)}</div>
              <div style="font-size:15px;font-weight:800;color:#315B2A" class="num">${esc(formatINR(t.sales_paise || 0))}</div>
            </div>`,
        })
      : "";
    const activityHtml = (data.recent_activity || []).length
      ? data.recent_activity
          .map(
            (act, idx) => `
        <div class="home-act-row" data-act-idx="${idx}" style="cursor:pointer;display:flex;justify-content:space-between;align-items:center;padding:8px 4px;border-bottom:1px solid var(--border);gap:10px">
          <div>
            <div style="font-weight:600;font-size:13.5px">${esc(act.title || act.product_name)}</div>
            <div style="font-size:12px;color:var(--muted)">${esc(act.action)} · <span class="num">${esc(String(act.occurred_at || "").slice(0, 10))}</span></div>
          </div>
          <span class="pill ${esc(act.tone || "grey")}">${esc(act.badge || `${Number(act.quantity_delta) >= 0 ? "+" : ""}${formatQty(act.quantity_delta, act.unit)}`)}</span>
        </div>`
          )
          .join("")
      : `<div style="color:var(--muted);font-size:14px">No recent business events recorded.</div>`;

    $("#view-root").innerHTML = `
      <div class="page-header">
        <div>
          <h1>${esc(greetingForNow(data.shop?.owner_name))}</h1>
          <div class="page-sub">${esc((data.shop?.name || "Your Shop").replace("[DEMO DATA] ", ""))} · Overview as of ${esc(data.as_of_date || todayLabel())}.</div>
        </div>
        <div class="header-actions">
          <button type="button" class="btn" id="qa-add-sale">+ Add Sale</button>
          <button type="button" class="btn soft-green" id="qa-add-stock">+ Add Stock</button>
          <button type="button" class="btn secondary" id="qa-add-prod">+ Add Product</button>
          <button type="button" class="btn soft-green" data-nav-target="smartscan">SmartScan Product</button>
          <button type="button" class="btn secondary" data-nav-target="nearby">Find Nearby Stock</button>
          <button type="button" class="btn secondary" data-nav-target="buy">Create Purchase Order</button>
        </div>
      </div>

      <section class="kpi-grid">
        <div class="kpi-card clickable home-kpi" data-target="finances" title="View Sales &amp; Money"><div class="kpi-icon">₹</div><div><div class="kpi-value">${esc(formatINR(s.todays_sales_paise))}</div><div class="kpi-label">Today's Sales</div>${changePct !== null && changePct !== undefined ? `<div class="kpi-meta">${changePct >= 0 ? "+" : ""}${changePct}% vs 7-day avg</div>` : ""}</div></div>
        <div class="kpi-card clickable home-kpi" data-target="inventory" data-inv-tab="all" title="View Full Inventory"><div class="kpi-icon">□</div><div><div class="kpi-value">${esc(formatINR(s.total_stock_value_paise))}</div><div class="kpi-label">Total Inventory Value (${esc(s.total_products || 0)} items)</div></div></div>
        <div class="kpi-card clickable tone-orange home-kpi" data-target="inventory" data-inv-tab="low" title="Filter Running Low Inventory"><div class="kpi-icon">!</div><div><div class="kpi-value">${esc(s.products_running_low ?? 0)} / ${esc(s.expected_shortages ?? 0)}</div><div class="kpi-label">Low Stock / Shortages</div></div></div>
        <div class="kpi-card clickable tone-purple home-kpi" data-target="orders" title="Open Orders &amp; Transfers"><div class="kpi-icon">#</div><div><div class="kpi-value">${esc(s.pending_orders ?? 0)}</div><div class="kpi-label">Pending Orders · Dues ${esc(formatINR(s.money_pending_paise))}</div></div></div>
      </section>

      <section class="grid-2">
        <div class="card">
          <div class="card-title">
            <span>Sales Trend (Last ${state.overviewRange} Days)</span>
            <div style="display:flex;gap:8px;align-items:center">
              ${trendBadge}
              <div class="tabs" id="home-range-tabs">${[7, 14, 30].map((d) => `<button type="button" class="tab-btn ${state.overviewRange === d ? "active" : ""}" data-days="${d}">${d}d</button>`).join("")}</div>
            </div>
          </div>
          <div class="chart-box"><canvas id="home-sales-chart"></canvas></div>
        </div>
        <div class="card"><div class="card-title"><span>Inventory Health</span></div><div class="chart-box"><canvas id="home-stock-donut"></canvas></div></div>
      </section>

      <section class="grid-even">
        <div class="card"><div class="card-title"><span>Top-Selling Products (${state.overviewRange}d)</span></div><div class="chart-box"><canvas id="home-top-chart"></canvas></div></div>
        <div class="card"><div class="card-title"><span>Shop Assistant</span><span class="pill green">${(data.suggestions || []).length} actionable</span></div><div class="list-stack">${suggestionsHtml}</div></div>
      </section>

      ${topSellingCarouselHtml}

      <section class="grid-even">
        <div class="card"><div class="card-title"><span>Low-Stock Alerts</span></div><div class="list-stack">${alertsHtml}</div></div>
        <div class="card"><div class="card-title"><span>Recent Business Activity</span></div><div>${activityHtml}</div></div>
      </section>
    `;

    $("#qa-add-sale").addEventListener("click", () => openStockOperationModal("sale"));
    $("#qa-add-stock").addEventListener("click", () => openStockOperationModal("add"));
    $("#qa-add-prod").addEventListener("click", () => openAddProductModal(null));
    $$("[data-nav-target]").forEach((btn) => btn.addEventListener("click", () => navigate(btn.dataset.navTarget)));
    $$(".home-kpi").forEach((card) =>
      card.addEventListener("click", () => {
        if (card.dataset.invTab) state.inventoryTab = card.dataset.invTab;
        navigate(card.dataset.target);
      })
    );
    $$("#home-range-tabs .tab-btn").forEach((b) =>
      b.addEventListener("click", async () => { state.overviewRange = Number(b.dataset.days); await renderHome(); enhanceViewMotion($("#view-root")); })
    );
    $$(".home-top-card").forEach((c) => {
      const spId = Number(c.dataset.spId || 0);
      if (spId) c.addEventListener("click", () => openProductDetailModal(spId));
    });
    $$(".home-sg-btn").forEach((b) =>
      b.addEventListener("click", () => {
        const sg = (data.suggestions || [])[Number(b.dataset.sgIdx)];
        if (!sg) return;
        if (sg.target_view === "buy") {
          navigateWithPrefill("buy", { target: "buy", shop_product_id: sg.shop_product_id, quantity: sg.recommended_qty });
        } else if (sg.target_view === "nearby") {
          navigateWithPrefill("nearby", { target: "nearby", canonical_product_id: sg.canonical_product_id, tab: "nearby" });
        } else if (sg.target_view === "inventory" && sg.shop_product_id) {
          openProductDetailModal(sg.shop_product_id);
        } else {
          navigate(sg.target_view || "inventory");
        }
      })
    );
    $$(".home-act-row").forEach((row) =>
      row.addEventListener("click", () => {
        const act = (data.recent_activity || [])[Number(row.dataset.actIdx)];
        if (!act) return;
        if (act.kind === "movement" && act.target_id) openProductDetailModal(act.target_id);
        else if (act.kind === "transfer" && act.target_id) openOrderDetailModal(act.target_id);
        else navigate(act.target_view || "buy");
      })
    );

    if (window.Chart) {
      const trend = data.sales_trend || [];
      state.charts.sales = new Chart($("#home-sales-chart"), {
        type: "line",
        data: {
          labels: trend.map((r) => r.date.slice(5)),
          datasets: [{ label: "Daily Sales (₹)", data: trend.map((r) => Math.round((r.sales_paise || 0) / 100)), borderColor: "#315B2A", backgroundColor: "rgba(49, 91, 42, 0.12)", borderWidth: 2, fill: true, tension: 0.3 }],
        },
        options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { y: { beginAtZero: true } } },
      });

      const dist = data.stock_distribution || [];
      state.charts.donut = new Chart($("#home-stock-donut"), {
        type: "doughnut",
        data: {
          labels: dist.map((d) => `${d.status} (${d.count})`),
          datasets: [{ data: dist.map((d) => d.count), backgroundColor: dist.map((d) => THEME_DONUT_COLORS[d.tone] || "#315B2A"), borderWidth: 2, borderColor: "#F8F7EF" }],
        },
        options: { responsive: true, maintainAspectRatio: false, cutout: "66%", plugins: { legend: { position: "right" } } },
      });

      state.charts.top = new Chart($("#home-top-chart"), {
        type: "bar",
        data: {
          labels: topSelling.map((t) => t.product_name),
          datasets: [{ label: "Sales Revenue (₹)", data: topSelling.map((t) => Math.round((t.sales_paise || 0) / 100)), backgroundColor: "#315B2A", borderRadius: 4 }],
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
  openModal("Product Details", `<p style="color:var(--muted)">Loading product history...</p>`, null, { wide: true });
  try {
    const data = await apiFetch(`/shops/${state.shop.shop_id}/kirana/products/${shopProductId}`);
    const p = data.product || {};
    const fc = data.forecast_summary || {};
    const movements = (data.movements || [])
      .slice(0, 8)
      .map((m) => `<div style="display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px solid var(--border);font-size:13px"><span>${esc(m.action)} ${m.note ? `· <span style="color:var(--muted)">${esc(m.note)}</span>` : ""} (${esc(String(m.occurred_at || "").slice(0, 10))})</span><strong class="num">${Number(m.quantity_delta) >= 0 ? "+" : ""}${formatQty(m.quantity_delta, p.unit)}</strong></div>`)
      .join("");
    const salesHtml = (data.recent_sales || []).length
      ? data.recent_sales.slice(-6).reverse().map((s) => `<div style="display:flex;justify-content:space-between;padding:5px 0;border-bottom:1px solid var(--border);font-size:13px"><span>${esc(s.sale_date)}</span><span class="num"><strong>${formatQty(s.quantity_sold, p.unit)}</strong> · ${esc(formatINR(s.sales_amount, { isPaise: false, decimals: 0 }))}</span></div>`).join("")
      : `<div style="font-size:13px;color:var(--muted)">No recent sales recorded.</div>`;
    const purchasesHtml = (data.purchases || []).length
      ? data.purchases.slice(0, 6).map((o) => `<div style="display:flex;justify-content:space-between;padding:5px 0;border-bottom:1px solid var(--border);font-size:13px"><span>${esc(o.order_number)} · ${esc(o.supplier_name || "Supplier")} (${esc(o.lifecycle_status || o.status)})</span><span class="num">${formatQty(o.quantity_received, p.unit)} / ${formatQty(o.quantity_ordered, p.unit)}</span></div>`).join("")
      : `<div style="font-size:13px;color:var(--muted)">No purchase orders recorded.</div>`;
    const lotsHtml = (data.lots || []).length
      ? data.lots.map((l) => `<div style="display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px solid var(--border);font-size:13px"><span>Batch ${esc(l.lot_code || l.lot_id)} · Expires ${esc(l.expiry_date || "N/A")}</span><strong class="num">${formatQty(l.remaining_quantity, p.unit)}</strong></div>`).join("")
      : `<div style="font-size:13px;color:var(--muted)">No dated batches recorded for this item.</div>`;

    $("#modal-title").textContent = p.product_name || "Product Details";
    $("#modal-body").innerHTML = `
      <div style="display:grid;gap:14px">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
          ${statusPill(p.status, p.status_tone)}
          <span style="font-size:13px;color:var(--muted)">Category: <strong>${esc(p.category || "General")}</strong> · Unit: <strong>${esc(p.unit)}</strong></span>
        </div>
        <div class="notice" style="margin:0">${esc(data.advice)}</div>
        <div class="grid-even" style="grid-template-columns:repeat(4,minmax(0,1fr));gap:10px">
          <div class="card" style="padding:12px"><div style="font-size:12px;color:var(--muted)">Stock Available</div><div class="kpi-value" style="font-size:18px">${esc(formatQty(p.stock_available, p.unit))}</div></div>
          <div class="card" style="padding:12px"><div style="font-size:12px;color:var(--muted)">Min. Stock Threshold</div><div class="kpi-value" style="font-size:18px">${esc(formatQty(p.min_stock_to_keep, p.unit))}</div></div>
          <div class="card" style="padding:12px"><div style="font-size:12px;color:var(--muted)">Total Stock Value</div><div class="kpi-value" style="font-size:18px">${esc(formatINR(p.stock_value_paise))}</div></div>
          <div class="card" style="padding:12px"><div style="font-size:12px;color:var(--muted)">Profit Margin</div><div class="kpi-value" style="font-size:18px;color:var(--green-dark)">${p.profit_margin_pct != null ? `${p.profit_margin_pct}%` : "--"}</div></div>
        </div>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:8px;font-size:13px;background:var(--surface-soft);padding:12px;border-radius:10px">
          <div>Total Stock: <strong class="num">${esc(formatQty(p.total_stock, p.unit))}</strong></div>
          <div>Kept for Orders: <strong class="num">${esc(formatQty(p.stock_kept_for_orders, p.unit))}</strong></div>
          <div>Extra Stock to Share: <strong class="num">${esc(formatQty(p.extra_stock_to_share, p.unit))}</strong></div>
          <div>Expected ${esc(fc.horizon_days || 7)}d Demand: <strong class="num">${esc(formatQty(fc.predicted_demand ?? 0, p.unit))}</strong></div>
          <div>Selling Price: <strong class="num">${esc(formatINR(p.selling_price, { isPaise: false, decimals: 2 }))}</strong></div>
          <div>Purchase Price: <strong class="num">${esc(formatINR(p.purchase_price, { isPaise: false, decimals: 2 }))}</strong></div>
          <div>Stored For: <strong class="num">${p.days_stored !== null ? `${p.days_stored} days` : "N/A"}</strong></div>
          <div>Wasted Stock: <strong class="num">${esc(formatQty(p.wasted_stock, p.unit))}</strong></div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="button" class="btn sm" id="pd-add-sale">Record Sale</button>
          <button type="button" class="btn soft-green sm" id="pd-add-stock">Adjust / Add Stock</button>
          <button type="button" class="btn secondary sm" id="pd-edit-prod">Edit Product</button>
          <button type="button" class="btn danger sm" id="pd-waste">Record Damaged / Expired</button>
          <button type="button" class="btn danger sm" id="pd-del-prod">Delete Product</button>
        </div>
        <div class="grid-even">
          <div><h4 style="margin-bottom:6px">Recent Sales (Latest Days)</h4>${salesHtml}</div>
          <div><h4 style="margin-bottom:6px">Purchase History</h4>${purchasesHtml}</div>
        </div>
        <div class="grid-even">
          <div><h4 style="margin-bottom:6px">Batches &amp; Expiry</h4>${lotsHtml}</div>
          <div><h4 style="margin-bottom:6px">Stock Movement Audit</h4>${movements || `<div style="font-size:13px;color:var(--muted)">No recent movements recorded.</div>`}</div>
        </div>
      </div>
    `;
    $("#pd-add-sale").addEventListener("click", () => openStockOperationModal("sale", shopProductId));
    $("#pd-add-stock").addEventListener("click", () => openStockOperationModal("add", shopProductId));
    $("#pd-edit-prod").addEventListener("click", () => openAddProductModal(p));
    $("#pd-waste").addEventListener("click", () => openStockOperationModal("damaged", shopProductId));
    $("#pd-del-prod").addEventListener("click", async () => {
      if (!confirm(`Delete ${p.product_name} from your inventory?`)) return;
      try {
        await apiFetch(`/shops/${state.shop.shop_id}/kirana/products/${shopProductId}`, { method: "DELETE" });
        state.inventoryCache = null;
        state.overviewCache = null;
        closeModal();
        showToast(`${p.product_name} removed from inventory.`);
        renderInventory();
      } catch (err) {
        alert(err.message);
      }
    });
  } catch (err) {
    $("#modal-body").innerHTML = `<div class="notice error">${esc(err.message)}</div>`;
  }
}

function openBulkInventoryModal(selectedProducts) {
  if (!selectedProducts.length) return;
  openModal(
    `Bulk Stock Update (${selectedProducts.length} products)`,
    `
    <form id="bulk-inv-form" class="form-stack">
      <div id="bulk-inv-msg" class="notice error" hidden></div>
      <div class="form-row">
        <label class="field">
          <span>Adjustment Type</span>
          <select id="bulk-mode">
            <option value="add">Add Stock (+)</option>
            <option value="reduce">Reduce Stock (-)</option>
            <option value="set">Correct Total Stock (=)</option>
            <option value="damaged">Record Damaged Stock (-)</option>
            <option value="expired">Record Expired Stock (-)</option>
          </select>
        </label>
        <label class="field">
          <span>Quantity per Selected Item</span>
          <input id="bulk-qty" type="number" min="0" step="0.5" value="5" required />
        </label>
      </div>
      <label class="field">
        <span>Audit Reason (required)</span>
        <input id="bulk-reason" type="text" placeholder="e.g., Weekly physical shelf audit" minlength="2" required />
      </label>
      <div style="font-size:12.5px;color:var(--muted);background:var(--surface-soft);padding:10px 12px;border-radius:8px;max-height:130px;overflow-y:auto">
        <strong>Selected:</strong> ${selectedProducts.map((p) => esc(p.product_name)).join(", ")}
      </div>
      <button type="submit" class="btn" id="bulk-submit-btn">Apply Bulk Update</button>
    </form>
  `,
    (modal) => {
      $("#bulk-inv-form", modal).addEventListener("submit", async (e) => {
        e.preventDefault();
        const mode = $("#bulk-mode", modal).value;
        const qty = Number($("#bulk-qty", modal).value);
        const reason = $("#bulk-reason", modal).value.trim();
        const msg = $("#bulk-inv-msg", modal);
        msg.hidden = true;
        if (mode !== "set" && qty <= 0) {
          msg.textContent = "Quantity must be positive.";
          msg.hidden = false;
          return;
        }
        await withBusyButton($("#bulk-submit-btn", modal), async () => {
          try {
            const res = await apiFetch(`/shops/${state.shop.shop_id}/kirana/inventory/bulk`, {
              method: "POST",
              body: JSON.stringify({
                updates: selectedProducts.map((p) => ({ shop_product_id: p.shop_product_id, mode, quantity: qty, reason })),
              }),
            });
            state.inventoryCache = null;
            state.overviewCache = null;
            state.inventorySelected.clear();
            closeModal();
            showToast(`Updated ${res.updated_count} item(s).${(res.errors || []).length ? ` ${(res.errors || []).length} skipped.` : ""}`);
            renderInventory();
          } catch (err) {
            msg.textContent = err.message;
            msg.hidden = false;
          }
        });
      });
    }
  );
}

async function renderInventory() {
  setLoading("Loading My Inventory...");
  try {
    const data = await apiFetch(`/shops/${state.shop.shop_id}/kirana/inventory`);
    state.inventoryCache = data;
    const allProducts = data.products || [];
    const categories = Array.from(new Set(allProducts.map((p) => p.category || "Grocery"))).sort();
    const attentionProducts = allProducts.filter(
      (p) => p.status === "Running Low" || p.status === "Out of Stock" || p.status === "Near Expiry" || p.near_expiry_qty > 0
    );
    const attentionCarouselHtml = attentionProducts.length
      ? renderHorizontalCarousel({
          id: "inv-attention-carousel",
          title: "Stock Needing Attention",
          subtitle: "Low stock and near-expiry products from your live inventory",
          compact: true,
          items: attentionProducts.slice(0, 12),
          renderItem: (p) => {
            const avail = Number(p.stock_available || 0);
            const target = Math.max(1, Number(p.min_stock_to_keep || 10) * 2);
            const pct = Math.min(100, Math.round((avail / target) * 100));
            const meterClass = p.status === "Out of Stock" || pct < 30 ? "low" : p.status === "Running Low" || pct < 65 ? "warn" : "";
            return `
              <div class="sm-carousel-card inv-focus-card" data-sp-id="${p.shop_product_id}" style="cursor:pointer">
                <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:6px">
                  <div style="font-weight:800;color:#263D20;font-size:13.5px">${esc(p.product_name)}</div>
                  ${statusPill(p.status, p.status_tone)}
                </div>
                <div style="display:grid;gap:4px">
                  <div style="display:flex;justify-content:space-between;font-size:12px;color:#64734D">
                    <span>Avail: <strong class="num">${esc(formatQty(avail, p.unit))}</strong></span>
                    <span>Min: <strong class="num">${esc(formatQty(p.min_stock_to_keep, p.unit))}</strong></span>
                  </div>
                  <div class="sm-stock-meter"><div class="sm-stock-fill ${meterClass}" style="width:${pct}%"></div></div>
                </div>
                <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
                  <span style="font-size:12px;font-weight:700;color:#263D20" class="num">${esc(formatINR(p.selling_price, { isPaise: false, decimals: 0 }))}</span>
                  <button type="button" class="btn soft-green sm inv-carousel-adj" data-sp-id="${p.shop_product_id}">+ Restock</button>
                </div>
              </div>`;
          },
        })
      : "";
    const pageSize = 10;

    $("#view-root").innerHTML = `
      <div class="page-header">
        <div>
          <h1>My Inventory</h1>
          <div class="page-sub">Manage products, stock counts, adjustments, prices, and CSV imports.</div>
        </div>
        <div class="header-actions">
          <button type="button" class="btn" id="inv-add-prod">+ Add Product</button>
          <button type="button" class="btn soft-green" id="inv-smartscan">SmartScan Product</button>
          <button type="button" class="btn soft-green" id="inv-add-stock">Adjust Stock</button>
          <button type="button" class="btn secondary" id="inv-add-sale">+ Record Sale</button>
          <button type="button" class="btn secondary" id="inv-bulk-btn" disabled>Bulk Update (<span id="inv-sel-count">0</span>)</button>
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

      ${attentionCarouselHtml}

      <div class="sm-chip-row" id="inv-cat-chips" aria-label="Quick category filter">
        <button type="button" class="sm-chip ${!state.inventoryCategory ? "active" : ""}" data-cat="">All Categories</button>
        ${categories.map((c) => `<button type="button" class="sm-chip ${state.inventoryCategory === c ? "active" : ""}" data-cat="${esc(c)}">${esc(c)}</button>`).join("")}
      </div>

      <section class="card">
        <div class="card-title" style="gap:12px">
          <div class="tabs" id="inv-tabs">
            <button type="button" class="tab-btn ${state.inventoryTab === "all" ? "active" : ""}" data-tab="all">All Products (${allProducts.length})</button>
            <button type="button" class="tab-btn ${state.inventoryTab === "low" ? "active" : ""}" data-tab="low">Running Low (${data.running_low_count})</button>
            <button type="button" class="tab-btn ${state.inventoryTab === "extra" ? "active" : ""}" data-tab="extra">Extra Stock (${data.extra_stock_count})</button>
            <button type="button" class="tab-btn ${state.inventoryTab === "expiry" ? "active" : ""}" data-tab="expiry">Near Expiry (${data.near_expiry_count})</button>
          </div>
          <div class="filter-bar">
            <input id="inv-search" type="search" placeholder="Search product..." value="${esc(state.inventorySearch)}" style="width:180px" />
            <select id="inv-cat-filter" style="width:auto"><option value="">All Categories</option>${categories.map((c) => `<option value="${esc(c)}" ${state.inventoryCategory === c ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>
            <select id="inv-exp-filter" style="width:auto">
              <option value="all" ${state.inventoryExpiryFilter === "all" ? "selected" : ""}>All Expiry</option>
              <option value="near" ${state.inventoryExpiryFilter === "near" ? "selected" : ""}>Near Expiry Only</option>
              <option value="dated" ${state.inventoryExpiryFilter === "dated" ? "selected" : ""}>Has Expiry Date</option>
            </select>
            <input id="inv-price-filter" type="number" min="0" placeholder="Max Price ₹" value="${esc(state.inventoryMaxPrice)}" style="width:110px" />
          </div>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th style="width:30px"><input type="checkbox" id="inv-select-all" aria-label="Select all visible products" /></th>
                <th class="sortable-th" data-sort="name">Product ↕</th>
                <th>Category</th>
                <th class="sortable-th num" data-sort="stock_available">Available ↕</th>
                <th>Unit</th>
                <th class="num">Min. Stock</th>
                <th class="num">Extra Share</th>
                <th>Expiry Date</th>
                <th class="sortable-th num" data-sort="selling_price">Selling ↕</th>
                <th class="num">Purchase</th>
                <th>Status</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody id="inv-table-body"></tbody>
          </table>
        </div>
        <div class="pagination-bar" id="inv-pagination"></div>
      </section>
    `;

    function updateBulkCounter() {
      const n = state.inventorySelected.size;
      const cntEl = $("#inv-sel-count");
      const bulkBtn = $("#inv-bulk-btn");
      if (cntEl) cntEl.textContent = String(n);
      if (bulkBtn) bulkBtn.disabled = n === 0;
    }

    function drawTable() {
      const q = state.inventorySearch.trim().toLowerCase();
      const maxP = state.inventoryMaxPrice ? Number(state.inventoryMaxPrice) : null;
      const filtered = allProducts.filter((p) => {
        if (q && !`${p.product_name} ${p.category}`.toLowerCase().includes(q)) return false;
        if (state.inventoryCategory && (p.category || "Grocery") !== state.inventoryCategory) return false;
        if (state.inventoryTab === "low" && !(p.status === "Running Low" || p.status === "Out of Stock")) return false;
        if (state.inventoryTab === "extra" && !(p.status === "Extra Stock" || p.extra_stock_to_share > 0)) return false;
        if (state.inventoryTab === "expiry" && !(p.status === "Near Expiry" || p.near_expiry_qty > 0)) return false;
        if (state.inventoryExpiryFilter === "near" && !(p.status === "Near Expiry" || p.near_expiry_qty > 0)) return false;
        if (state.inventoryExpiryFilter === "dated" && !p.earliest_expiry_date) return false;
        if (maxP !== null && !Number.isNaN(maxP) && Number(p.selling_price || 0) > maxP) return false;
        return true;
      });

      const key = state.inventorySortBy;
      const mul = state.inventorySortDir === "desc" ? -1 : 1;
      filtered.sort((a, b) => {
        if (key === "stock_available" || key === "selling_price") return (Number(a[key] || 0) - Number(b[key] || 0)) * mul;
        return String(a.product_name || "").localeCompare(String(b.product_name || "")) * mul;
      });

      const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
      if (state.inventoryPage > totalPages) state.inventoryPage = totalPages;
      const startIdx = (state.inventoryPage - 1) * pageSize;
      const pageItems = filtered.slice(startIdx, startIdx + pageSize);

      const tbody = $("#inv-table-body");
      if (!pageItems.length) {
        tbody.innerHTML = `<tr><td colspan="12" style="color:var(--muted);text-align:center;padding:24px">No products match this filter.</td></tr>`;
      } else {
        tbody.innerHTML = pageItems
          .map(
            (p) => `
          <tr class="clickable" data-sp-id="${p.shop_product_id}">
            <td><input type="checkbox" class="inv-row-chk" data-sp-id="${p.shop_product_id}" ${state.inventorySelected.has(p.shop_product_id) ? "checked" : ""} aria-label="Select ${esc(p.product_name)}" /></td>
            <td><div style="font-weight:700">${esc(p.product_name)}</div></td>
            <td style="font-size:12.5px;color:var(--muted)">${esc(p.category || "Grocery")}</td>
            <td class="num"><strong>${esc(formatQty(p.stock_available))}</strong></td>
            <td>${esc(p.unit)}</td>
            <td class="num">${esc(formatQty(p.min_stock_to_keep))}</td>
            <td class="num">${esc(formatQty(p.extra_stock_to_share))}</td>
            <td class="num" style="font-size:12.5px">${esc(p.earliest_expiry_date || "--")}</td>
            <td class="num">${esc(formatINR(p.selling_price, { isPaise: false, decimals: 0 }))}</td>
            <td class="num">${esc(formatINR(p.purchase_price, { isPaise: false, decimals: 0 }))}</td>
            <td>${statusPill(p.status, p.status_tone)}</td>
            <td><button type="button" class="btn secondary sm inv-adjust-btn" data-sp-id="${p.shop_product_id}">Adjust</button></td>
          </tr>`
          )
          .join("");
      }

      $("#inv-pagination").innerHTML = `
        <span>Showing ${filtered.length ? startIdx + 1 : 0}–${Math.min(startIdx + pageSize, filtered.length)} of ${filtered.length} products</span>
        <div style="display:flex;gap:6px;align-items:center">
          <button type="button" class="btn secondary sm" id="inv-prev-page" ${state.inventoryPage <= 1 ? "disabled" : ""}>Previous</button>
          <span class="num">Page ${state.inventoryPage} / ${totalPages}</span>
          <button type="button" class="btn secondary sm" id="inv-next-page" ${state.inventoryPage >= totalPages ? "disabled" : ""}>Next</button>
        </div>
      `;
      $("#inv-prev-page")?.addEventListener("click", () => { state.inventoryPage = Math.max(1, state.inventoryPage - 1); drawTable(); });
      $("#inv-next-page")?.addEventListener("click", () => { state.inventoryPage = Math.min(totalPages, state.inventoryPage + 1); drawTable(); });

      $$("#inv-table-body .inv-row-chk").forEach((chk) =>
        chk.addEventListener("click", (e) => {
          e.stopPropagation();
          const spId = Number(chk.dataset.spId);
          if (chk.checked) state.inventorySelected.add(spId);
          else state.inventorySelected.delete(spId);
          updateBulkCounter();
        })
      );
      $$("#inv-table-body .inv-adjust-btn").forEach((btn) =>
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          openStockOperationModal("add", Number(btn.dataset.spId));
        })
      );
      $$("#inv-table-body tr.clickable").forEach((tr) => tr.addEventListener("click", () => openProductDetailModal(tr.dataset.spId)));
      updateBulkCounter();
    }
    drawTable();

    $("#inv-select-all").addEventListener("change", (e) => {
      const checked = e.target.checked;
      $$("#inv-table-body .inv-row-chk").forEach((chk) => {
        chk.checked = checked;
        const spId = Number(chk.dataset.spId);
        if (checked) state.inventorySelected.add(spId);
        else state.inventorySelected.delete(spId);
      });
      updateBulkCounter();
    });
    $("#inv-bulk-btn").addEventListener("click", () => {
      const selected = allProducts.filter((p) => state.inventorySelected.has(p.shop_product_id));
      openBulkInventoryModal(selected);
    });
    $$(".sortable-th").forEach((th) =>
      th.addEventListener("click", () => {
        const k = th.dataset.sort;
        if (state.inventorySortBy === k) state.inventorySortDir = state.inventorySortDir === "asc" ? "desc" : "asc";
        else { state.inventorySortBy = k; state.inventorySortDir = "asc"; }
        drawTable();
      })
    );

    $("#inv-add-prod").addEventListener("click", () => openAddProductModal(null));
    $("#inv-smartscan")?.addEventListener("click", () => navigate("smartscan"));
    $("#inv-add-stock").addEventListener("click", () => openStockOperationModal("add"));
    $("#inv-add-sale").addEventListener("click", () => openStockOperationModal("sale"));
    $("#inv-import-csv").addEventListener("click", () => openCsvUploadModal("inventory"));
    $("#inv-upload-csv").addEventListener("click", () => openCsvUploadModal("sales"));
    $("#inv-export-csv").addEventListener("click", () => {
      window.location.href = `/shops/${state.shop.shop_id}/kirana/inventory.csv`;
    });
    $("#inv-search").addEventListener("input", (e) => { state.inventorySearch = e.target.value; state.inventoryPage = 1; drawTable(); });
    $("#inv-cat-filter").addEventListener("change", (e) => {
      state.inventoryCategory = e.target.value;
      state.inventoryPage = 1;
      $$("#inv-cat-chips .sm-chip").forEach((ch) => ch.classList.toggle("active", ch.dataset.cat === state.inventoryCategory));
      drawTable();
    });
    $$("#inv-cat-chips .sm-chip").forEach((chip) =>
      chip.addEventListener("click", () => {
        state.inventoryCategory = chip.dataset.cat;
        state.inventoryPage = 1;
        $("#inv-cat-filter").value = state.inventoryCategory;
        $$("#inv-cat-chips .sm-chip").forEach((ch) => ch.classList.toggle("active", ch === chip));
        drawTable();
      })
    );
    $$(".inv-focus-card").forEach((card) =>
      card.addEventListener("click", () => openProductDetailModal(Number(card.dataset.spId)))
    );
    $$(".inv-carousel-adj").forEach((btn) =>
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        openStockOperationModal("add", Number(btn.dataset.spId));
      })
    );
    $("#inv-exp-filter").addEventListener("change", (e) => { state.inventoryExpiryFilter = e.target.value; state.inventoryPage = 1; drawTable(); });
    $("#inv-price-filter").addEventListener("input", (e) => { state.inventoryMaxPrice = e.target.value; state.inventoryPage = 1; drawTable(); });
    $$("#inv-tabs .tab-btn").forEach((btn) =>
      btn.addEventListener("click", () => {
        state.inventoryTab = btn.dataset.tab;
        state.inventoryPage = 1;
        $$("#inv-tabs .tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
        drawTable();
      })
    );

    if (window.Chart) {
      const dist = data.distribution || [];
      state.charts.invDonut = new Chart($("#inv-dist-chart"), {
        type: "doughnut",
        data: { labels: dist.map((d) => `${d.status} (${d.count})`), datasets: [{ data: dist.map((d) => d.count), backgroundColor: dist.map((d) => THEME_DONUT_COLORS[d.tone] || "#315B2A"), borderWidth: 2, borderColor: "#F8F7EF" }] },
        options: { responsive: true, maintainAspectRatio: false, cutout: "64%", plugins: { legend: { position: "right" } } },
      });
      const sample = allProducts.slice(0, 8);
      state.charts.invBar = new Chart($("#inv-bar-chart"), {
        type: "bar",
        data: { labels: sample.map((p) => p.product_name), datasets: [{ label: "Stock Available", data: sample.map((p) => p.stock_available), backgroundColor: "#315B2A", borderRadius: 4 }, { label: "Min. Stock to Keep", data: sample.map((p) => p.min_stock_to_keep), backgroundColor: "#A7B39A", borderRadius: 4 }] },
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
    const productParam = state.predictionProductId
      ? `&shop_product_id=${encodeURIComponent(state.predictionProductId)}`
      : "";
    const data = await apiFetch(
      `/shops/${state.shop.shop_id}/kirana/predictions?horizon_days=${state.predictionHorizon}&grain=${state.predictionGrain}${productParam}`
    );
    const movers = data.top_movers || [];
    const restock = data.restock_recommendations || [];
    const lowDemand = data.low_demand_products || [];
    const allProducts = data.available_products || data.all_products || [];
    const fq = data.forecast_quality || {};
    const forecastCarouselHtml = (restock.length || movers.length)
      ? renderHorizontalCarousel({
          id: "pred-highlights-carousel",
          title: `Expected Demand & Restock Highlights (${state.predictionHorizon}d)`,
          subtitle: "Quick summary of products with upcoming demand changes",
          compact: true,
          items: (restock.length ? restock : movers).slice(0, 10),
          renderItem: (item, idx) => {
            const isRestock = item.recommended_buy != null;
            const cur = Number(item.current_stock ?? 0);
            const expD = Math.max(1, Number(item.expected_demand ?? 1));
            const pct = Math.min(100, Math.round((cur / expD) * 100));
            return `
              <div class="sm-carousel-card">
                <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:6px">
                  <div style="font-weight:800;color:#263D20;font-size:13.5px">${esc(item.product_name)}</div>
                  <span class="pill ${isRestock ? "orange" : item.direction === "up" ? "green" : "red"}">${isRestock ? `Buy ${formatQty(item.recommended_buy, item.unit)}` : `${item.change_pct >= 0 ? "+" : ""}${item.change_pct}%`}</span>
                </div>
                <div style="font-size:12px;color:#64734D">
                  Expected demand: <strong class="num">${esc(formatQty(item.expected_demand, item.unit))}</strong>
                </div>
                ${
                  isRestock
                    ? `<div class="sm-stock-meter"><div class="sm-stock-fill ${pct < 35 ? "low" : "warn"}" style="width:${pct}%"></div></div>
                       <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
                         <span style="font-size:11.5px;color:#64734D">Stock: ${esc(formatQty(cur, item.unit))}</span>
                         <button type="button" class="btn sm go-buy-btn" data-idx="${idx}">Order</button>
                       </div>`
                    : `<div style="font-size:12px;color:#64734D">${item.direction === "up" ? "Rising sales trend" : "Softening demand"}</div>`
                }
              </div>`;
          },
        })
      : "";

    $("#view-root").innerHTML = `
      <div class="page-header">
        <div>
          <h1>Demand Forecast</h1>
          <div class="page-sub">Know what will sell more and when to restock using historical sales and inventory signals.</div>
        </div>
        <div class="header-actions">
          <select id="pred-product-select" class="field-input" aria-label="Select forecast product">
            <option value="">All products</option>
            ${allProducts.map((p) => `<option value="${p.shop_product_id}" ${String(state.predictionProductId) === String(p.shop_product_id) ? "selected" : ""}>${esc(p.product_name)}</option>`).join("")}
          </select>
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
          ${movers.length ? movers.map((m) => `<div class="suggestion-row"><div><div style="font-weight:700">${esc(m.product_name)}</div><div style="font-size:12px;color:var(--muted)">Expected: <span class="num">${formatQty(m.expected_demand, m.unit)}</span></div></div><span class="pill ${m.direction === "up" ? "green" : "red"}">${m.change_pct >= 0 ? "+" : ""}${m.change_pct}%</span></div>`).join("") : `<div style="color:var(--muted);font-size:14px">Add daily sales to unlock demand change comparisons.</div>`}
        </div></div>
      </section>

      <section class="grid-even">
        <div class="card"><div class="card-title"><span>Predicted Stock Shortages (${state.predictionHorizon} Days)</span></div><div class="chart-box"><canvas id="pred-shortage-chart"></canvas></div></div>
        <div class="card">
          <div class="card-title"><span>Forecast Accuracy &amp; Quality</span><span class="pill ${fq.available ? "green" : "grey"}">${fq.available ? `${fq.sample_count} verified windows` : "Collecting history"}</span></div>
          ${
            fq.available
              ? `<div class="grid-3" style="margin-bottom:10px">
                  <div style="background:var(--surface-soft);padding:10px;border-radius:8px"><div style="font-size:11.5px;color:var(--muted)">MAE</div><div class="kpi-value" style="font-size:18px">${esc(fq.mae ?? fq.avg_unit_error)} u</div></div>
                  <div style="background:var(--surface-soft);padding:10px;border-radius:8px"><div style="font-size:11.5px;color:var(--muted)">RMSE</div><div class="kpi-value" style="font-size:18px">${esc(fq.rmse ?? fq.spread_unit_error)} u</div></div>
                  <div style="background:var(--surface-soft);padding:10px;border-radius:8px"><div style="font-size:11.5px;color:var(--muted)">WAPE</div><div class="kpi-value" style="font-size:18px">${esc(fq.wape ?? fq.overall_error_pct)}%</div></div>
                </div>
                <p style="font-size:13px;color:var(--muted)">${esc(fq.summary_text)}</p>`
              : `<p style="font-size:13.5px;color:var(--muted)">${esc(fq.summary_text || "Accuracy metrics appear once historical predictions overlap with completed sales.")}</p>`
          }
        </div>
      </section>

      ${forecastCarouselHtml}

      <section class="card">
        <div class="card-title"><span>Restock Recommendations</span><span class="pill orange">${restock.length} items need attention</span></div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Product</th><th class="num">Current Stock</th><th class="num">Safety Stock</th><th class="num">Expected Demand</th><th>Recommended Qty</th><th>Why We Suggest This</th><th>Actions</th></tr></thead>
            <tbody>
              ${
                restock.length
                  ? restock.map((r, idx) => `<tr><td><strong>${esc(r.product_name)}</strong><div style="font-size:12px;color:var(--muted)">${esc(r.status_label)}</div></td><td class="num">${esc(formatQty(r.current_stock, r.unit))}</td><td class="num">${esc(formatQty(r.safety_stock, r.unit))}</td><td class="num">${esc(formatQty(r.expected_demand, r.unit))}</td><td>${statusPill(`Buy ${formatQty(r.recommended_buy, r.unit)}`, "orange")}</td><td style="font-size:13px;color:var(--muted);max-width:260px">${esc(r.explanation)}</td><td><div style="display:flex;gap:6px;flex-wrap:wrap"><button type="button" class="btn sm go-buy-btn" data-idx="${idx}">Buy Stock</button><button type="button" class="btn secondary sm go-nearby-btn" data-idx="${idx}">Find Nearby</button><button type="button" class="btn secondary sm go-prod-btn" data-sp-id="${r.shop_product_id}">Details</button></div></td></tr>`).join("")
                  : `<tr><td colspan="7" style="color:var(--muted);text-align:center;padding:24px">No stock shortages expected over the next ${state.predictionHorizon} days.</td></tr>`
              }
            </tbody>
          </table>
        </div>
      </section>

      <section class="card">
        <div class="card-title"><span>Products Likely to Have Slow Demand</span></div>
        <div class="list-stack">${lowDemand.length ? lowDemand.map((p) => `<div class="suggestion-row"><div><strong>${esc(p.product_name)}</strong><div style="font-size:13px;color:var(--muted)">${esc(p.explanation)}</div></div><span>Current: <strong class="num">${esc(formatQty(p.current_stock, p.unit))}</strong></span></div>`).join("") : `<div style="color:var(--muted);font-size:14px">No slow-demand items identified.</div>`}</div>
      </section>
    `;

    $$("#pred-horizon-tabs .tab-btn").forEach((b) => b.addEventListener("click", async () => { state.predictionHorizon = Number(b.dataset.horizon); await renderPredictions(); enhanceViewMotion($("#view-root")); }));
    $$("#pred-grain-tabs .tab-btn").forEach((b) => b.addEventListener("click", async () => { state.predictionGrain = b.dataset.grain; await renderPredictions(); enhanceViewMotion($("#view-root")); }));
    $("#pred-product-select")?.addEventListener("change", async (event) => {
      state.predictionProductId = event.target.value;
      await renderPredictions();
      enhanceViewMotion($("#view-root"));
    });
    $$(".go-buy-btn").forEach((b) =>
      b.addEventListener("click", () => {
        const item = restock[Number(b.dataset.idx)];
        navigateWithPrefill("buy", { target: "buy", shop_product_id: item.shop_product_id, quantity: item.recommended_buy });
      })
    );
    $$(".go-nearby-btn").forEach((b) =>
      b.addEventListener("click", () => {
        const item = restock[Number(b.dataset.idx)];
        navigateWithPrefill("nearby", { target: "nearby", canonical_product_id: item.canonical_product_id || "", tab: "nearby" });
      })
    );
    $$(".go-prod-btn").forEach((b) => b.addEventListener("click", () => openProductDetailModal(Number(b.dataset.spId))));

    if (window.Chart) {
      const tl = data.timeline || [];
      const datasets = [
        { label: "Past Sales (units)", data: tl.map((t) => t.past_sales), borderColor: "#64734D", borderWidth: 1.75, tension: 0.25 },
        { label: "Expected Sales (units)", data: tl.map((t) => t.expected_sales), borderColor: "#315B2A", borderWidth: 2, borderDash: [5, 5], backgroundColor: "rgba(49, 91, 42, 0.12)", fill: true, tension: 0.25 },
      ];
      if (tl.some((t) => t.expected_high != null)) {
        datasets.push({ label: "Expected Upper Range", data: tl.map((t) => t.expected_high), borderColor: "rgba(100, 115, 77, 0.42)", borderWidth: 1, borderDash: [2, 3], pointRadius: 0, tension: 0.25 });
        datasets.push({ label: "Expected Lower Range", data: tl.map((t) => t.expected_low), borderColor: "rgba(100, 115, 77, 0.42)", borderWidth: 1, borderDash: [2, 3], pointRadius: 0, tension: 0.25 });
      }
      state.charts.predLine = new Chart($("#pred-timeline-chart"), {
        type: "line",
        data: { labels: tl.map((t) => t.label), datasets },
        options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true } } },
      });
      const comp = (restock.length ? restock : data.all_products || []).slice(0, 8);
      state.charts.predBar = new Chart($("#pred-shortage-chart"), {
        type: "bar",
        data: { labels: comp.map((c) => c.product_name), datasets: [{ label: "Current Stock", data: comp.map((c) => c.current_stock), backgroundColor: "#315B2A", borderRadius: 4 }, { label: `Expected Demand (${state.predictionHorizon}d)`, data: comp.map((c) => c.expected_demand), backgroundColor: "#B88435", borderRadius: 4 }] },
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

function openReceivePurchaseModal(po) {
  const remaining = Math.max(0, Number(po.quantity_ordered) - Number(po.quantity_received));
  openModal(
    `Receive Stock — ${po.order_number}`,
    `
    <form id="po-recv-form" class="form-stack">
      <div id="po-recv-msg" class="notice error" hidden></div>
      <div style="background:var(--surface-soft);padding:10px 12px;border-radius:8px;font-size:13px">
        <strong>${esc(po.product_name)}</strong> · Supplier: ${esc(po.supplier_name)}<br/>
        Ordered: <strong class="num">${esc(formatQty(po.quantity_ordered, po.unit))}</strong> · Already Received: <strong class="num">${esc(formatQty(po.quantity_received, po.unit))}</strong> · Remaining: <strong class="num">${esc(formatQty(remaining, po.unit))}</strong>
      </div>
      <div class="form-row-2">
        <label class="field"><span>Good Quantity Received (${esc(po.unit)}) *</span><input id="recv-qty" type="number" min="0.1" max="${esc(remaining)}" step="0.1" value="${esc(remaining)}" required /></label>
        <label class="field"><span>Damaged Qty (optional)</span><input id="recv-damaged" type="number" min="0" step="0.1" value="0" /></label>
      </div>
      <div class="form-row-2">
        <label class="field"><span>Shortage Qty (optional)</span><input id="recv-shortage" type="number" min="0" step="0.1" value="0" /></label>
        <label class="field"><span>Receipt Status</span><select id="recv-mode"><option value="received">Complete / Finalize</option><option value="partially_received">Partial Receipt (keep PO open)</option></select></label>
      </div>
      <label class="field"><span>Delivery Notes (optional)</span><input id="recv-notes" type="text" placeholder="e.g., 2 packs torn on arrival, rest intact" maxlength="240" /></label>
      <button type="submit" class="btn" id="recv-submit-btn">Record Receipt &amp; Update Inventory</button>
    </form>
  `,
    (modal) => {
      $("#recv-qty", modal).addEventListener("input", () => {
        const val = Number($("#recv-qty", modal).value || 0);
        if (val > 0 && val < remaining) $("#recv-mode", modal).value = "partially_received";
      });
      $("#po-recv-form", modal).addEventListener("submit", async (e) => {
        e.preventDefault();
        const recvQty = Number($("#recv-qty", modal).value);
        const dmg = Number($("#recv-damaged", modal).value || 0);
        const shrt = Number($("#recv-shortage", modal).value || 0);
        const mode = $("#recv-mode", modal).value;
        const notes = $("#recv-notes", modal).value.trim() || null;
        const msg = $("#po-recv-msg", modal);
        msg.hidden = true;
        if (recvQty <= 0 || recvQty > remaining) {
          msg.textContent = `Enter a valid quantity between 0.1 and ${remaining}.`;
          msg.hidden = false;
          return;
        }
        await withBusyButton($("#recv-submit-btn", modal), async () => {
          try {
            await apiFetch(`/shops/${state.shop.shop_id}/kirana/purchase-orders/${po.purchase_id}/status`, {
              method: "POST",
              body: JSON.stringify({
                status: recvQty < remaining ? "partially_received" : mode,
                received_quantity: recvQty,
                damaged_quantity: dmg,
                shortage_quantity: shrt,
                delivery_notes: notes,
                idempotency_key: `kirana-recv-${po.purchase_id}-${po.quantity_received}-${recvQty}-${Date.now()}`,
              }),
            });
            state.inventoryCache = null;
            state.overviewCache = null;
            closeModal();
            showToast(`Received ${formatQty(recvQty, po.unit)} into inventory.`);
            renderBuyStock();
          } catch (err) {
            msg.textContent = err.message;
            msg.hidden = false;
          }
        });
      });
    }
  );
}

async function renderBuyStock() {
  const prefill = consumePrefill("buy");
  setLoading("Loading Purchase Recommendations...");
  try {
    await ensureInventoryList();
    const data = await apiFetch(`/shops/${state.shop.shop_id}/kirana/procurement`);
    const suggested = data.suggested_purchases || [];
    const orders = data.purchase_orders || [];
    const counts = data.status_counts || {};
    const savedSuppliers = data.saved_suppliers || [];
    const pendingCount = (counts.draft ?? 0) + (counts.pending ?? 0);
    const awaitingDelivCount = (counts.confirmed ?? 0) + (counts.dispatched ?? 0) + (counts.partially_received ?? 0);
    const suggestedCarouselHtml = suggested.length
      ? renderHorizontalCarousel({
          id: "buy-suggested-carousel",
          title: "Priority Restock Queue",
          subtitle: "Recommended supplier orders based on lead demand and safety stock",
          compact: true,
          items: suggested.slice(0, 10),
          renderItem: (s, idx) => `
            <div class="sm-carousel-card">
              <div style="font-weight:800;color:#263D20;font-size:13.5px">${esc(s.product_name)}</div>
              <div style="font-size:12px;color:#64734D">${esc(s.best_supplier || "Local Wholesale")} · ${s.lead_time_days <= 1 ? "Same / Next day" : `${s.lead_time_days}d lead`}</div>
              <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
                <span class="pill green">${esc(formatQty(s.required_quantity, s.unit))}</span>
                <strong class="num" style="color:#263D20">${esc(formatINR(s.estimated_cost_paise))}</strong>
              </div>
              <button type="button" class="btn sm order-suggested-btn" data-idx="${idx}" style="width:100%">Create PO</button>
            </div>`,
        })
      : "";

    const savingsHtml =
      data.total_estimated_savings_paise > 0
        ? `<div class="savings-banner"><div><div style="font-size:13px;color:var(--green-dark);font-weight:600">Estimated Purchase Cost: <strong>${esc(formatINR(data.total_estimated_cost_paise))}</strong></div><div style="font-size:16px;font-weight:700;color:var(--green-dark)">You could save up to ${esc(formatINR(data.total_estimated_savings_paise))} by choosing recommended suppliers.</div></div><button type="button" class="btn" id="buy-top-btn">Create Order</button></div>`
        : "";

    let bodyHtml = "";
    if (state.buyTab === "suggested") {
      bodyHtml = suggested.length
        ? `<div class="table-wrap"><table><thead><tr><th>Product</th><th>Current Stock</th><th>Lead Demand + Safety</th><th>Incoming Covered</th><th>Recommended Qty</th><th>Reason</th><th>Best Supplier &amp; Price</th><th>Delivery</th><th>Est. Cost</th><th>Action</th></tr></thead>
            <tbody>
              ${suggested.map((s, idx) => `<tr><td><strong>${esc(s.product_name)}</strong></td><td class="num">${esc(formatQty(s.current_stock, s.unit))}</td><td class="num">${esc(formatQty((s.expected_lead_demand || 0) + (s.safety_stock || 0), s.unit))}</td><td class="num">${esc(formatQty(s.confirmed_incoming || 0, s.unit))}</td><td><strong class="num">${esc(formatQty(s.required_quantity, s.unit))}</strong></td><td style="font-size:12px;color:var(--muted)">Lead demand + safety exceeds stock</td><td><div><strong>${esc(s.best_supplier || "Local Wholesale")}</strong></div><div style="font-size:12px;color:var(--green-dark)">${esc(formatINR(s.unit_price, { isPaise: false, decimals: 0 }))} / ${esc(s.unit)}</div></td><td>${s.lead_time_days <= 1 ? "Same / Next day" : `${s.lead_time_days} days`}</td><td><strong class="num">${esc(formatINR(s.estimated_cost_paise))}</strong></td><td><button type="button" class="btn sm order-suggested-btn" data-idx="${idx}">Order</button></td></tr>`).join("")}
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
        <div class="list-stack">${compItems.map((s) => `<div class="card" style="padding:14px"><div style="font-weight:700;margin-bottom:8px">${esc(s.product_name)}</div><div class="table-wrap"><table><thead><tr><th>Supplier</th><th>Availability</th><th>Unit Price</th><th>Min Qty</th><th>Delivery Charge</th><th>Lead Time</th><th>Previous Price</th><th>Reliability</th></tr></thead><tbody>${(s.suppliers || []).map((sup, i) => `<tr style="background:${i === 0 ? "var(--green-soft)" : "transparent"}"><td><strong>${esc(sup.supplier_name)}</strong> ${i === 0 ? `<span class="pill green">Best</span>` : ""}</td><td>${esc(sup.availability || "In Stock")}</td><td class="num"><strong>${esc(formatINR(sup.unit_price, { isPaise: false, decimals: 0 }))}</strong></td><td class="num">${esc(sup.min_order_qty)}</td><td class="num">${esc(formatINR(sup.delivery_charge || 0, { isPaise: false, decimals: 0 }))}</td><td>${sup.lead_time_days} day(s)</td><td class="num">${sup.previous_purchase_price ? esc(formatINR(sup.previous_purchase_price, { isPaise: false, decimals: 0 })) : "--"}</td><td class="num">${sup.reliability_pct !== null && sup.reliability_pct !== undefined ? `${sup.reliability_pct}%` : "--"}</td></tr>`).join("")}</tbody></table></div></div>`).join("")}</div>`;
    } else {
      const poStatuses = [
        ["all", `All (${counts.total ?? orders.length})`],
        ["draft", `Draft (${counts.draft ?? 0})`],
        ["pending", `Pending (${counts.pending ?? 0})`],
        ["confirmed", `Confirmed (${counts.confirmed ?? 0})`],
        ["dispatched", `Dispatched (${counts.dispatched ?? 0})`],
        ["partially_received", `Partially Received (${counts.partially_received ?? 0})`],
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
                <td class="num">${esc(formatQty(o.quantity_ordered, o.unit))} / ${esc(formatQty(o.quantity_received, o.unit))}</td>
                <td class="num">${o.total_cost_paise ? esc(formatINR(o.total_cost_paise)) : "--"}</td>
                <td class="num">${esc(o.expected_at)}</td>
                <td>${statusPill(o.status.replace("_", " ").toUpperCase(), tone)}</td>
                <td>
                  <div style="display:flex;gap:6px;flex-wrap:wrap">
                    ${o.status === "draft" || o.status === "pending" ? `<button type="button" class="btn secondary sm po-stage-btn" data-po-id="${o.purchase_id}" data-next="confirmed">Confirm</button>` : ""}
                    ${o.status === "confirmed" ? `<button type="button" class="btn secondary sm po-stage-btn" data-po-id="${o.purchase_id}" data-next="dispatched">Mark Dispatched</button>` : ""}
                    ${(o.status === "confirmed" || o.status === "dispatched" || o.status === "partially_received") ? `<button type="button" class="btn soft-green sm po-recv-modal-btn" data-po-id="${o.purchase_id}">Receive Stock</button>` : ""}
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

      <section class="kpi-grid">
        <div class="kpi-card"><div class="kpi-icon">₹</div><div><div class="kpi-value">${esc(formatINR(data.total_estimated_cost_paise))}</div><div class="kpi-label">Estimated Purchase Cost</div></div></div>
        <div class="kpi-card tone-green"><div class="kpi-icon">%</div><div><div class="kpi-value">${esc(formatINR(data.total_estimated_savings_paise))}</div><div class="kpi-label">Potential Supplier Savings</div></div></div>
        <div class="kpi-card tone-orange"><div class="kpi-icon">#</div><div><div class="kpi-value">${esc(pendingCount)}</div><div class="kpi-label">Pending Purchase Orders</div></div></div>
        <div class="kpi-card tone-purple"><div class="kpi-icon">⏱</div><div><div class="kpi-value">${esc(awaitingDelivCount)}</div><div class="kpi-label">Orders Awaiting Delivery</div></div></div>
      </section>

      ${savingsHtml}
      ${suggestedCarouselHtml}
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
    $$("#buy-tabs .tab-btn").forEach((b) => b.addEventListener("click", async () => { state.buyTab = b.dataset.tab; await renderBuyStock(); enhanceViewMotion($("#view-root")); }));
    $$("#po-status-tabs .tab-btn").forEach((b) => b.addEventListener("click", async () => { state.buyStatusFilter = b.dataset.status; await renderBuyStock(); enhanceViewMotion($("#view-root")); }));
    $$(".order-suggested-btn").forEach((b) => b.addEventListener("click", () => openCreatePurchaseOrderModal(suggested[Number(b.dataset.idx)], data)));
    $$(".po-recv-modal-btn").forEach((b) =>
      b.addEventListener("click", () => {
        const po = orders.find((o) => Number(o.purchase_id) === Number(b.dataset.poId));
        if (po) openReceivePurchaseModal(po);
      })
    );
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
          showToast("Purchase order status updated.");
          renderBuyStock();
        } catch (err) { b.disabled = false; alert(err.message); }
      })
    );

    if (prefill?.shop_product_id) {
      const sugMatch = suggested.find((s) => Number(s.shop_product_id) === Number(prefill.shop_product_id));
      const catMatch = (data.catalog_products || []).find((c) => Number(c.shop_product_id) === Number(prefill.shop_product_id));
      const base = sugMatch || (catMatch ? { ...catMatch, required_quantity: prefill.quantity || 10, unit_price: catMatch.purchase_price } : null);
      if (base) openCreatePurchaseOrderModal({ ...base, required_quantity: prefill.quantity || base.required_quantity }, data);
    }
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
  const prefill = consumePrefill("nearby");
  if (prefill?.canonical_product_id) state.nearbyProductId = String(prefill.canonical_product_id);
  if (prefill?.tab) state.nearbyTab = prefill.tab;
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
    const categories = Array.from(new Set(allMatches.map((m) => m.category || "Grocery"))).sort();
    const q = state.nearbySearch.trim().toLowerCase();
    const minQ = state.nearbyMinQty ? Number(state.nearbyMinQty) : null;
    const maxP = state.nearbyMaxPrice ? Number(state.nearbyMaxPrice) : null;
    const visibleMatches = allMatches.filter((m) => {
      if (q && !`${m.product_name} ${m.donor_shop_name} ${m.city} ${m.category || ""}`.toLowerCase().includes(q)) return false;
      if (state.nearbyCategory && (m.category || "Grocery") !== state.nearbyCategory) return false;
      if (minQ !== null && !Number.isNaN(minQ) && Number(m.available_quantity || 0) < minQ) return false;
      if (maxP !== null && !Number.isNaN(maxP) && Number(m.indicative_price || 0) > maxP) return false;
      return true;
    });
    visibleMatches.sort((a, b) => {
      if (state.nearbySort === "price") return Number(a.indicative_price || 0) - Number(b.indicative_price || 0);
      if (state.nearbySort === "quantity") return Number(b.available_quantity || 0) - Number(a.available_quantity || 0);
      return Number(a.distance_km || 0) - Number(b.distance_km || 0);
    });

    // Group nearby listings by shop so donor shop headers aren't duplicated across multiple SKUs
    const groupedShops = [];
    const byDonor = new Map();
    visibleMatches.forEach((m, idx) => {
      const mWithIdx = { ...m, _matchIdx: idx };
      if (!byDonor.has(m.donor_shop_id)) {
        const entry = {
          donor_shop_id: m.donor_shop_id,
          donor_shop_name: String(m.donor_shop_name || "").replace("[DEMO DATA] ", ""),
          city: m.city,
          distance_km: m.distance_km,
          eta_minutes: m.eta_minutes,
          latitude: m.latitude,
          longitude: m.longitude,
          items: [],
        };
        byDonor.set(m.donor_shop_id, entry);
        groupedShops.push(entry);
      }
      byDonor.get(m.donor_shop_id).items.push(mWithIdx);
    });

    const opps = oppData.profitable_opportunities || [];
    const rejectedOpps = oppData.rejected_or_unprofitable || [];

    $("#view-root").innerHTML = `
      <div class="page-header">
        <div><h1>Find Stock Nearby</h1><div class="page-sub">Discover nearby shops with extra stock and compare landed costs vs supplier prices.</div></div>
        <div class="header-actions">
          <select id="nearby-product-filter" style="width:auto"><option value="">All Available Products</option>${Array.from(uniqueCanon.entries()).map(([cid, name]) => `<option value="${cid}" ${String(state.nearbyProductId) === String(cid) ? "selected" : ""}>${esc(name)}</option>`).join("")}</select>
          <select id="nearby-radius-filter" style="width:auto">${[15, 35, 60].map((r) => `<option value="${r}" ${state.nearbyRadius === r ? "selected" : ""}>Within ${r} km</option>`).join("")}</select>
        </div>
      </div>

      <div class="tabs" id="nearby-tabs">
        <button type="button" class="tab-btn ${state.nearbyTab !== "opportunities" ? "active" : ""}" data-tab="nearby">Nearby Extra Stock (${visibleMatches.length} items · ${groupedShops.length} shops)</button>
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
        <section class="card" style="padding:14px">
          <div class="filter-bar">
            <input id="nearby-search" type="search" placeholder="Search product or shop (e.g., Atta, Sugar, Pune)" value="${esc(state.nearbySearch)}" style="flex:1;min-width:190px" />
            <select id="nearby-cat-filter" style="width:auto"><option value="">All Categories</option>${categories.map((c) => `<option value="${esc(c)}" ${state.nearbyCategory === c ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>
            <input id="nearby-min-qty" type="number" min="0" placeholder="Min Qty" value="${esc(state.nearbyMinQty)}" style="width:95px" />
            <input id="nearby-max-price" type="number" min="0" placeholder="Max Price ₹" value="${esc(state.nearbyMaxPrice)}" style="width:110px" />
            <select id="nearby-sort" style="width:auto">
              <option value="distance" ${state.nearbySort === "distance" ? "selected" : ""}>Sort: Nearest First</option>
              <option value="price" ${state.nearbySort === "price" ? "selected" : ""}>Sort: Lowest Price</option>
              <option value="quantity" ${state.nearbySort === "quantity" ? "selected" : ""}>Sort: Highest Qty</option>
            </select>
          </div>
        </section>

        ${
          groupedShops.length
            ? renderHorizontalCarousel({
                id: "nearby-shops-carousel",
                title: "Nearby Shops With Extra Stock",
                subtitle: "Click any shop card to focus it on the map",
                compact: true,
                items: groupedShops,
                renderItem: (sg) => `
                  <div class="sm-carousel-card nearby-quick-shop" data-donor-id="${sg.donor_shop_id}" style="cursor:pointer">
                    <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:6px">
                      <div style="font-weight:800;color:#263D20;font-size:13.5px">${esc(sg.donor_shop_name)}</div>
                      <span class="pill green">${sg.items.length} SKU</span>
                    </div>
                    <div style="font-size:12px;color:#64734D">${esc(sg.distance_km)} km · ${esc(sg.city)}${sg.eta_minutes ? ` · ~${esc(sg.eta_minutes)}m` : ""}</div>
                    <div style="font-size:12px;color:#263D20;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${sg.items.map((it) => esc(it.product_name)).slice(0, 2).join(", ")}</div>
                  </div>`,
              })
            : ""
        }

        <section class="nearby-split">
          <div class="nearby-list" id="nearby-list">
            ${
              groupedShops.length
                ? groupedShops
                    .map(
                      (shopGroup) => `<div class="nearby-card">
                        <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;border-bottom:1px solid var(--border);padding-bottom:8px">
                          <div>
                            <div style="font-weight:700;font-size:15px">${esc(shopGroup.donor_shop_name)}</div>
                            <div style="font-size:12px;color:var(--muted)">${esc(shopGroup.distance_km)} km away · ${esc(shopGroup.city)}${shopGroup.eta_minutes ? ` · ETA ~${esc(shopGroup.eta_minutes)} min` : ""}</div>
                          </div>
                          <span class="pill green">${shopGroup.items.length} item(s)</span>
                        </div>
                        <div style="display:grid;gap:8px;margin-top:8px">
                          ${shopGroup.items
                            .map((m) => {
                              const sampleQty = Math.min(10, Math.max(1, Math.floor(m.available_quantity || 1)));
                              const landed = sampleQty * Number(m.indicative_price || 0) + Number(m.estimated_delivery_charge || 0);
                              const supCost = m.supplier_unit_cost ? sampleQty * Number(m.supplier_unit_cost) : null;
                              const sav = supCost !== null ? Math.round(supCost - landed) : null;
                              return `<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;padding:6px 8px;border-radius:8px;background:var(--surface-soft)">
                                <div>
                                  <div style="font-weight:600;font-size:13.5px">${esc(m.product_name)} · <span class="num">${esc(formatQty(m.available_quantity, m.unit))}</span></div>
                                  <div style="font-size:12px;color:var(--muted)">
                                    Asking: <strong class="num">${esc(formatINR(m.indicative_price, { isPaise: false, decimals: 0 }))}/${esc(m.unit)}</strong>
                                    ${m.estimated_delivery_charge ? ` · Delivery ~${esc(formatINR(m.estimated_delivery_charge, { isPaise: false, decimals: 0 }))}` : ""}
                                    ${sav !== null && sav > 0 ? ` · <span style="color:var(--green-dark);font-weight:600">Save ~₹${sav} on ${sampleQty}${esc(m.unit)}</span>` : ""}
                                    ${m.stock_updated_at ? ` · Updated ${esc(m.stock_updated_at.slice(0, 10))}` : ""}
                                  </div>
                                </div>
                                <button type="button" class="btn sm req-stock-btn" data-idx="${m._matchIdx}">Request Stock</button>
                              </div>`;
                            })
                            .join("")}
                        </div>
                      </div>`
                    )
                    .join("")
                : `<div class="card" style="color:var(--muted)">No nearby shops currently have extra stock matching these filters within ${state.nearbyRadius} km.</div>`
            }
          </div>
          <div class="card" style="padding:10px">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:0 4px 8px;flex-wrap:wrap">
              <div class="tabs">
                ${[["local", "Vector"], ["street", "Street"], ["satellite", "Satellite"], ["hybrid", "Hybrid"], ["terrain", "Terrain"]]
                  .map(([sm, lbl]) => `<button type="button" class="tab-btn nearby-style-btn ${state.nearbyStyleMode === sm ? "active" : ""}" data-sm="${sm}">${lbl}</button>`)
                  .join("")}
              </div>
              <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
                <button type="button" class="btn secondary sm" id="nearby-fit-btn">Fit Shops</button>
                <button type="button" class="btn secondary sm" id="nearby-me-btn">My Shop</button>
                <button type="button" class="btn secondary sm" id="nearby-north-btn">North</button>
                <span style="font-size:12px;color:var(--muted)"><strong style="color:#2563eb">● You</strong> · <strong style="color:#16a34a">● Surplus</strong></span>
              </div>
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
        await withBusyButton(b, async () => {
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
            showToast("Suggestion dismissed.");
            renderNearby();
          } catch (err) {
            alert(err.message);
          }
        });
      }));
      return;
    }

    $("#nearby-search").addEventListener("input", (e) => { state.nearbySearch = e.target.value; renderNearby(); });
    $("#nearby-cat-filter").addEventListener("change", (e) => { state.nearbyCategory = e.target.value; renderNearby(); });
    $("#nearby-min-qty").addEventListener("input", (e) => { state.nearbyMinQty = e.target.value; renderNearby(); });
    $("#nearby-max-price").addEventListener("input", (e) => { state.nearbyMaxPrice = e.target.value; renderNearby(); });
    $("#nearby-sort").addEventListener("change", (e) => { state.nearbySort = e.target.value; renderNearby(); });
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
      state.mapCtx.map.addLayer({ id: "nearby-radius-fill", type: "fill", source: "nearby-radius", paint: { "fill-color": "#287A55", "fill-opacity": 0.08 } });
      state.mapCtx.map.addLayer({ id: "nearby-radius-ring", type: "line", source: "nearby-radius", paint: { "line-color": "#287A55", "line-width": 1.6 } });

      const meEl = document.createElement("div");
      meEl.className = "ml-shop-pin me";
      meEl.textContent = "Your Shop";
      state.mapCtx.addMarker(center, meEl, `<strong>Your Shop:</strong> ${esc(data.shop.name)}`);

      const coords = [center];
      groupedShops.forEach((sg) => {
        if (!sg.latitude || !sg.longitude) return;
        const pt = [Number(sg.longitude), Number(sg.latitude)];
        coords.push(pt);
        const el = document.createElement("button");
        el.type = "button";
        el.className = "ml-shop-pin surplus";
        el.textContent = sg.donor_shop_name;
        const topItem = sg.items[0];
        state.mapCtx.addMarker(
          pt,
          el,
          `<strong>${esc(sg.donor_shop_name)}</strong> (${esc(sg.city)})<br/>${sg.items.map((it) => `• ${esc(it.product_name)}: <strong>${esc(formatQty(it.available_quantity, it.unit))}</strong> @ ₹${esc(it.indicative_price)}`).join("<br/>")}<br/><span style="color:var(--muted)">${esc(sg.distance_km)} km away · Delivery ~₹${esc(topItem?.estimated_delivery_charge ?? 0)}</span>`
        );
      });
      if (coords.length > 1) state.mapCtx.fitCoordinates(coords);
      $("#nearby-fit-btn")?.addEventListener("click", () => state.mapCtx?.fitCoordinates(coords));
      $("#nearby-me-btn")?.addEventListener("click", () => state.mapCtx?.map.easeTo({ center, zoom: 12.6 }));
      $("#nearby-north-btn")?.addEventListener("click", () => state.mapCtx?.resetOrientation());
      $$(".nearby-quick-shop").forEach((c) =>
        c.addEventListener("click", () => {
          $$(".nearby-quick-shop").forEach((x) => x.classList.remove("is-selected"));
          c.classList.add("is-selected");
          const donorId = Number(c.dataset.donorId);
          const sg = groupedShops.find((g) => Number(g.donor_shop_id) === donorId);
          if (sg?.latitude && sg?.longitude) {
            state.mapCtx?.map.easeTo({ center: [Number(sg.longitude), Number(sg.latitude)], zoom: 13.4 });
          }
        })
      );
    }
  } catch (err) {
    if (err.message !== "Session expired") renderErrorCard(err.message, renderNearby);
  }
}

/* ==================== 6. ORDERS & TRANSFERS ==================== */

async function openOrderDetailModal(txId) {
  openModal("Order Details", `<p style="color:var(--muted)">Loading order details...</p>`, null, { wide: true });
  try {
    const data = await apiFetch(`/shops/${state.shop.shop_id}/kirana/orders/${txId}`);
    const parties = data.parties || {};
    const pb = data.pricing_breakdown || {};
    const lines = (data.lines || [])
      .map((l) => `<div style="display:flex;justify-content:space-between;padding:8px 0;border-bottom:1px solid var(--border);font-size:13.5px"><span><strong>${esc(l.product_name)}</strong> (${esc(l.from_shop)} → ${esc(l.to_shop)})</span><span class="num">${esc(formatQty(l.quantity, l.unit))}${l.accepted ? ` · Accepted ${esc(formatQty(l.accepted, l.unit))}` : ""}</span></div>`)
      .join("");
    const history = (data.history || [])
      .map((h) => `<div style="display:flex;justify-content:space-between;gap:12px;font-size:13px;padding:6px 0;border-bottom:1px solid var(--border)"><div><span>${esc(h.label)}</span>${h.note ? `<div style="font-size:12px;color:var(--muted)">Reason/Note: ${esc(h.note)}</div>` : ""}</div><span class="num" style="color:var(--muted);white-space:nowrap">${esc(String(h.occurred_at || ""))}</span></div>`)
      .join("");
    $("#modal-title").textContent = `Order #${data.transaction_id}`;
    $("#modal-body").innerHTML = `
      <div style="display:grid;gap:14px">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
          ${statusPill(String(data.state || "").replace("_", " ").toUpperCase(), data.state === "completed" ? "green" : ["rejected", "cancelled", "expired"].includes(data.state) ? "red" : "orange")}
          <span style="font-size:12.5px;color:var(--muted)">Created on ${esc(data.created_at)} · Delivery: ${esc(data.delivery_preference || "standard")}</span>
        </div>
        <div class="grid-even" style="background:var(--surface-soft);padding:12px;border-radius:10px;font-size:13px">
          <div><div style="color:var(--muted);font-size:12px">Supplying Shop (Seller)</div><strong>${esc(parties.seller_shop_name || "Supplier")}</strong></div>
          <div><div style="color:var(--muted);font-size:12px">Receiving Shop (Buyer)</div><strong>${esc(parties.buyer_shop_name || "Buyer")}</strong></div>
        </div>
        <div><h4 style="margin-bottom:6px">Items</h4>${lines || `<div style="color:var(--muted);font-size:13px">No line items recorded.</div>`}</div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Pricing &amp; Settlement Breakdown</th><th class="num">Amount</th></tr></thead>
            <tbody>
              <tr><td>Product Value</td><td class="num">${esc(formatINR(pb.product_paise))}</td></tr>
              <tr><td>Delivery Charge</td><td class="num">${esc(formatINR(pb.freight_paise))}</td></tr>
              <tr><td>Platform Fee</td><td class="num">${esc(formatINR(pb.platform_paise))}</td></tr>
              <tr><td><strong>Total Payable</strong></td><td class="num"><strong>${esc(formatINR(pb.obligations_paise))}</strong></td></tr>
              <tr><td>Paid / Settled</td><td class="num" style="color:var(--green-dark)">${esc(formatINR(pb.amount_paid_paise))}</td></tr>
              <tr><td>Outstanding Balance</td><td class="num"><strong>${esc(formatINR(pb.outstanding_paise))}</strong></td></tr>
            </tbody>
          </table>
        </div>
        ${data.notes ? `<div style="font-size:13px;background:var(--surface-soft);padding:10px 12px;border-radius:8px"><strong>Notes:</strong> ${esc(data.notes)}</div>` : ""}
        <div><h4 style="margin-bottom:6px">Audit Timeline</h4>${history || `<div style="color:var(--muted);font-size:13px">No activity recorded yet.</div>`}</div>
        ${data.can_cancel ? `<div style="display:flex;justify-content:flex-end"><button type="button" class="btn danger sm" id="od-cancel-btn">Cancel Order</button></div>` : ""}
      </div>
    `;
    $("#od-cancel-btn")?.addEventListener("click", async () => {
      const reason = prompt("Please enter a short reason to cancel this order:")?.trim();
      if (!reason) return;
      try {
        await apiFetch(`/shops/${state.shop.shop_id}/kirana/orders/${data.transaction_id}/action`, {
          method: "POST",
          body: JSON.stringify({ action: "cancel", version: Number(data.version), note: reason }),
        });
        state.overviewCache = null;
        state.inventoryCache = null;
        closeModal();
        showToast("Order cancelled cleanly.");
        renderOrders();
      } catch (err) { alert(err.message); }
    });
  } catch (err) {
    $("#modal-body").innerHTML = `<div class="notice error">${esc(err.message)}</div>`;
  }
}

function openRejectOrderModal(card) {
  openModal(
    `Reject Order #${card.transaction_id}`,
    `
    <form id="reject-order-form" class="form-stack">
      <div id="reject-msg" class="notice error" hidden></div>
      <p style="font-size:13.5px;color:var(--muted)">Declining <strong>${esc(card.product_name)}</strong> (${esc(formatQty(card.quantity, card.unit))}) from <strong>${esc(card.buyer_shop_name || card.other_shop_name)}</strong>.</p>
      <label class="field">
        <span>Rejection Reason (required)</span>
        <input id="reject-reason-input" type="text" placeholder="e.g., Reserved for local weekend rush" minlength="3" required />
      </label>
      <div style="display:flex;gap:8px;justify-content:flex-end">
        <button type="button" class="btn secondary" id="reject-cancel-btn">Back</button>
        <button type="submit" class="btn danger" id="reject-submit-btn">Confirm Reject</button>
      </div>
    </form>
  `,
    (modal) => {
      $("#reject-cancel-btn", modal).addEventListener("click", closeModal);
      $("#reject-order-form", modal).addEventListener("submit", async (e) => {
        e.preventDefault();
        const reason = $("#reject-reason-input", modal).value.trim();
        const msg = $("#reject-msg", modal);
        if (reason.length < 3) {
          msg.textContent = "Please provide a clear rejection reason (at least 3 characters).";
          msg.hidden = false;
          return;
        }
        await withBusyButton($("#reject-submit-btn", modal), async () => {
          try {
            await apiFetch(`/shops/${state.shop.shop_id}/kirana/orders/${card.transaction_id}/action`, {
              method: "POST",
              body: JSON.stringify({ action: "reject", version: Number(card.version), note: reason }),
            });
            state.overviewCache = null;
            state.inventoryCache = null;
            closeModal();
            showToast("Order declined.");
            renderOrders();
          } catch (err) {
            msg.textContent = err.message;
            msg.hidden = false;
          }
        });
      });
    }
  );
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
    const approved = allOrders.filter((c) => c.state === "scheduled");
    const reserved = allOrders.filter((c) => c.state === "reserved");
    const completed = allOrders.filter((c) => c.state === "completed" || c.state === "delivered");
    const cancelled = allOrders.filter((c) => ["rejected", "cancelled", "expired", "failed"].includes(c.state));
    const buckets = {
      all: allOrders,
      incoming: inc,
      outgoing: out,
      awaiting,
      approved,
      reserved,
      deliveries: dlv,
      payments: pay,
      completed,
      cancelled,
    };
    const items = buckets[state.ordersTab] || inc;

    const cardsHtml = items.length
      ? items.map((card) => `
      <article class="order-card sm-expand-card" data-expand-card>
        <div class="order-head">
          <div>
            <div style="font-weight:700;font-size:15.5px">${esc(card.buyer_shop_name || card.other_shop_name)} ← ${esc(card.seller_shop_name || "Supplier")}</div>
            <div style="font-size:13.5px;margin-top:2px"><strong>${esc(card.product_name)}</strong> · Req: <span class="num">${esc(formatQty(card.quantity, card.unit))}</span>${card.approved_quantity ? ` · Approved: <span class="num">${esc(formatQty(card.approved_quantity, card.unit))}</span>` : ""}${card.unit_price ? ` · ₹${esc(card.unit_price)}/${esc(card.unit)}` : ""}${card.total_paise ? ` · Total <strong class="num">${esc(formatINR(card.total_paise))}</strong>` : ""}</div>
            <div style="font-size:12px;color:var(--muted);margin-top:3px">Order #${card.transaction_id} · ${esc(card.created_at)}${card.eta ? ` · ETA: ${esc(card.eta)}` : ""}${card.delivery_preference ? ` · ${esc(card.delivery_preference)}` : ""}</div>
          </div>
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
            ${card.expected_earnings_paise != null ? `<button type="button" class="sm-expand-btn" data-expand-toggle aria-expanded="false">Summary ▾</button>` : ""}
            ${statusPill(card.status_label, card.status_label === "Completed" || card.status_label === "Delivered" ? "green" : card.status_label === "Cancelled" || card.status_label === "Rejected" ? "red" : "orange")}
          </div>
        </div>
        ${
          card.expected_earnings_paise != null
            ? `<div class="sm-expand-panel" data-expand-panel hidden>
                <div>Expected Earnings: <strong class="num">${esc(formatINR(card.expected_earnings_paise))}</strong>${card.remaining_stock_after_transfer != null ? ` · Stock left after transfer: <strong class="num">${esc(formatQty(card.remaining_stock_after_transfer, card.unit))}</strong>` : ""}</div>
              </div>`
            : ""
        }
        <div class="timeline">${(card.timeline || []).map((step, idx) => `${idx > 0 ? `<span class="step-line"></span>` : ""}<span class="step-node ${step.done ? "done" : ""}"><span class="step-dot"></span><span>${esc(step.label)}</span></span>`).join("")}</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          ${card.needs_my_approval ? `<button type="button" class="btn sm order-act-btn" data-tx="${card.transaction_id}" data-ver="${card.version}" data-act="accept">Approve &amp; Reserve</button>${card.can_counter ? `<button type="button" class="btn secondary sm order-counter-btn" data-tx="${card.transaction_id}">Modify / Counter</button>` : ""}<button type="button" class="btn danger sm order-reject-btn" data-tx="${card.transaction_id}">Reject</button>` : ""}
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
        <div><h1>Orders &amp; Transfers</h1><div class="page-sub">Approve or counter stock requests, reserve inventory, dispatch deliveries, and record payments.</div></div>
        <div class="header-actions"><button type="button" class="btn secondary" id="orders-find-nearby">Request Nearby Stock</button></div>
      </div>
      <div class="tabs" id="orders-tabs">
        <button type="button" class="tab-btn ${state.ordersTab === "all" ? "active" : ""}" data-tab="all">All Orders (${buckets.all.length})</button>
        <button type="button" class="tab-btn ${state.ordersTab === "incoming" ? "active" : ""}" data-tab="incoming">Incoming (${buckets.incoming.length})</button>
        <button type="button" class="tab-btn ${state.ordersTab === "outgoing" ? "active" : ""}" data-tab="outgoing">Outgoing (${buckets.outgoing.length})</button>
        <button type="button" class="tab-btn ${state.ordersTab === "awaiting" ? "active" : ""}" data-tab="awaiting">Awaiting Approval (${buckets.awaiting.length})</button>
        <button type="button" class="tab-btn ${state.ordersTab === "reserved" ? "active" : ""}" data-tab="reserved">Stock Reserved (${buckets.reserved.length})</button>
        <button type="button" class="tab-btn ${state.ordersTab === "approved" ? "active" : ""}" data-tab="approved">Scheduled (${buckets.approved.length})</button>
        <button type="button" class="tab-btn ${state.ordersTab === "deliveries" ? "active" : ""}" data-tab="deliveries">In Delivery (${buckets.deliveries.length})</button>
        <button type="button" class="tab-btn ${state.ordersTab === "payments" ? "active" : ""}" data-tab="payments">Payment Pending (${buckets.payments.length})</button>
        <button type="button" class="tab-btn ${state.ordersTab === "completed" ? "active" : ""}" data-tab="completed">Completed (${buckets.completed.length})</button>
        <button type="button" class="tab-btn ${state.ordersTab === "cancelled" ? "active" : ""}" data-tab="cancelled">Cancelled (${buckets.cancelled.length})</button>
      </div>
      <section class="list-stack">${cardsHtml}</section>
    `;

    $("#orders-find-nearby").addEventListener("click", () => navigate("nearby"));
    $$("#orders-tabs .tab-btn").forEach((b) => b.addEventListener("click", async () => { state.ordersTab = b.dataset.tab; await renderOrders(); enhanceViewMotion($("#view-root")); }));
    $$(".order-detail-btn").forEach((b) => b.addEventListener("click", () => openOrderDetailModal(b.dataset.tx)));
    $$(".order-counter-btn").forEach((b) => b.addEventListener("click", () => {
      const card = items.find((c) => String(c.transaction_id) === String(b.dataset.tx));
      if (card) openCounterOfferModal(card);
    }));
    $$(".order-reject-btn").forEach((b) => b.addEventListener("click", () => {
      const card = items.find((c) => String(c.transaction_id) === String(b.dataset.tx));
      if (card) openRejectOrderModal(card);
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
        <div class="card"><div class="card-title"><span>C. Pending Money</span></div><div class="list-stack" style="font-size:14px"><div style="display:flex;justify-content:space-between"><span>Pending Shop-to-Shop Payments</span><strong class="num">${esc(formatINR(pm.pending_shop_to_shop_paise))}</strong></div><div style="display:flex;justify-content:space-between"><span>Customer Dues</span><strong>${pm.customers_owe_note ? esc(pm.customers_owe_note) : esc(formatINR(pm.customers_owe_paise))}</strong></div><div style="display:flex;justify-content:space-between"><span>Refunds / Supplier Dues</span><strong class="num">${esc(formatINR(pm.owed_to_suppliers_paise))}</strong></div></div></div>
        <div class="card">
          <div class="card-title"><span>D. Profitability &amp; Cash Flow</span></div>
          <div class="list-stack" style="font-size:14px">
            <div style="display:flex;justify-content:space-between"><span>Revenue (Total Sales)</span><strong class="num">${esc(formatINR(perf.total_sales_paise))}</strong></div>
            <div style="display:flex;justify-content:space-between"><span>COGS (Cost of Goods Sold)</span><strong class="num">${esc(formatINR(perf.total_purchase_cost_paise))}</strong></div>
            <div style="display:flex;justify-content:space-between"><span>Estimated Gross Profit (Rev - COGS)</span><strong class="num" style="color:var(--green-dark)">${esc(formatINR(perf.estimated_gross_profit_paise))}</strong></div>
            <div style="display:flex;justify-content:space-between"><span>Operating Expenses (Delivery &amp; Fees)</span><strong class="num">${esc(formatINR(perf.operating_expenses_paise ?? perf.expenses_paise))}</strong></div>
            <div style="display:flex;justify-content:space-between"><span>Estimated Net Profit (Gross - OpEx)</span><strong class="num">${esc(formatINR(perf.estimated_net_profit_paise))}</strong></div>
            <div style="display:flex;justify-content:space-between;border-top:1px solid var(--border);padding-top:6px"><span>Net Cash Flow (Money In - Out)</span><strong class="num">${esc(formatINR(perf.net_cash_flow_paise))}</strong></div>
          </div>
          <div style="font-size:12px;color:var(--muted);margin-top:8px">${esc(perf.profit_note || "")}</div>
        </div>
      </section>

      <section class="grid-2">
        <div class="card"><div class="card-title"><span>Income vs Expenses</span></div><div class="chart-box"><canvas id="fin-ive-chart"></canvas></div></div>
        <div class="card"><div class="card-title"><span>Expense Breakdown</span></div><div class="chart-box"><canvas id="fin-exp-donut"></canvas></div></div>
      </section>
      <section class="card"><div class="card-title"><span>Daily Sales &amp; Estimated Profit Trend</span></div><div class="chart-box"><canvas id="fin-daily-chart"></canvas></div></section>

      <section class="card">
        <div class="card-title" style="gap:10px">
          <span>Transactions Ledger (${(data.transactions || []).length})</span>
          <div class="filter-bar">
            <input id="fin-tx-search" type="search" placeholder="Search ID, item, or party..." value="${esc(state.financeTxQuery)}" style="width:200px" />
            <select id="fin-tx-cat" style="width:auto">
              <option value="all" ${state.financeTxCategory === "all" ? "selected" : ""}>All Categories</option>
              <option value="Retail Sales" ${state.financeTxCategory === "Retail Sales" ? "selected" : ""}>Retail Sales</option>
              <option value="Stock Purchase" ${state.financeTxCategory === "Stock Purchase" ? "selected" : ""}>Stock Purchase</option>
              <option value="Shop Transfer" ${state.financeTxCategory === "Shop Transfer" ? "selected" : ""}>Shop Transfer</option>
            </select>
          </div>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Transaction ID</th><th>Date</th><th>Description</th><th>Category</th><th>Payment Method</th><th class="num">Amount</th><th>Status</th></tr></thead>
            <tbody id="fin-tx-tbody"></tbody>
          </table>
        </div>
      </section>
    `;

    function drawTxTable() {
      const q = state.financeTxQuery.trim().toLowerCase();
      const rows = (data.transactions || []).filter((t) => {
        if (state.financeTxCategory !== "all" && t.category !== state.financeTxCategory) return false;
        if (q && !`${t.transaction_id} ${t.description} ${t.category} ${t.status}`.toLowerCase().includes(q)) return false;
        return true;
      });
      const tbody = $("#fin-tx-tbody");
      if (!rows.length) {
        tbody.innerHTML = `<tr><td colspan="7" style="color:var(--muted);text-align:center;padding:20px">No transactions match these filters in this date range.</td></tr>`;
        return;
      }
      tbody.innerHTML = rows
        .slice(0, 40)
        .map(
          (t) => `<tr>
            <td class="num"><strong>${esc(t.transaction_id)}</strong></td>
            <td class="num">${esc(t.date)}</td>
            <td>${esc(t.description)}</td>
            <td>${esc(t.category)}</td>
            <td style="font-size:12.5px;color:var(--muted)">${esc(t.payment_method)}</td>
            <td class="num" style="color:${t.direction === "in" ? "var(--green-dark)" : "var(--red)"};font-weight:700">${t.direction === "in" ? "+" : "-"}${esc(formatINR(t.amount_paise))}</td>
            <td>${statusPill(t.status, t.status === "Received" || t.status === "Completed" || t.status === "Delivered" ? "green" : "orange")}</td>
          </tr>`
        )
        .join("");
    }
    drawTxTable();
    $("#fin-tx-search").addEventListener("input", (e) => { state.financeTxQuery = e.target.value; drawTxTable(); });
    $("#fin-tx-cat").addEventListener("change", (e) => { state.financeTxCategory = e.target.value; drawTxTable(); });

    $$("#fin-range-tabs .tab-btn").forEach((b) => b.addEventListener("click", async () => { state.financeRange = b.dataset.range; await renderFinances(); enhanceViewMotion($("#view-root")); }));
    $("#fin-apply-custom")?.addEventListener("click", async () => { state.financeStart = $("#fin-start").value; state.financeEnd = $("#fin-end").value; await renderFinances(); enhanceViewMotion($("#view-root")); });

    if (window.Chart) {
      const charts = data.charts || {};
      const ive = charts.income_vs_expenses || [];
      state.charts.finIve = new Chart($("#fin-ive-chart"), {
        type: "bar",
        data: { labels: ive.map((r) => r.label), datasets: [{ label: "Income (₹)", data: ive.map((r) => Math.round((r.income_paise || 0) / 100)), backgroundColor: "#315B2A", borderRadius: 4 }, { label: "Expenses (₹)", data: ive.map((r) => Math.round((r.expenses_paise || 0) / 100)), backgroundColor: "#B44D44", borderRadius: 4 }] },
        options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true } } },
      });
      const exp = (charts.expense_breakdown || []).filter((e) => e.amount_paise > 0);
      state.charts.finExp = new Chart($("#fin-exp-donut"), {
        type: "doughnut",
        data: { labels: exp.length ? exp.map((e) => e.label) : ["No expenses recorded"], datasets: [{ data: exp.length ? exp.map((e) => Math.round(e.amount_paise / 100)) : [1], backgroundColor: exp.length ? ["#315B2A", "#64734D", "#B88435", "#B44D44"] : ["#E9E2CF"], borderColor: "#F8F7EF" }] },
        options: { responsive: true, maintainAspectRatio: false, cutout: "64%" },
      });
      const daily = charts.daily_sales_and_profit || [];
      state.charts.finDaily = new Chart($("#fin-daily-chart"), {
        type: "line",
        data: { labels: daily.map((d) => d.date.slice(5)), datasets: [{ label: "Daily Sales (₹)", data: daily.map((d) => Math.round((d.sales_paise || 0) / 100)), borderColor: "#315B2A", borderWidth: 2, tension: 0.25 }, { label: "Estimated Gross Profit (₹)", data: daily.map((d) => Math.round((d.estimated_profit_paise || 0) / 100)), borderColor: "#64734D", borderWidth: 1.75, tension: 0.25 }] },
        options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true } } },
      });
    }
  } catch (err) {
    if (err.message !== "Session expired") renderErrorCard(err.message, renderFinances);
  }
}

/* ==================== 9. BUSINESS INSIGHTS ==================== */

async function renderInsights() {
  setLoading("Loading Business Analytics...");
  try {
    const id = state.shop.shop_id;
    const days = state.analyticsDays || 30;
    const data = await apiFetch(`/shops/${id}/kirana/analytics?days=${days}`);
    const inv = data.inventory || {};
    const prod = data.products || {};
    const dem = data.demand || {};
    const sup = data.suppliers || {};
    const xfer = data.transfers || {};
    const logi = data.logistics || {};
    const fin = data.financial || {};
    const exp = data.expiry_and_wastage || {};
    const period = data.period || {};
    const genTime = new Date().toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" });
    const exportQs = period.start_date && period.end_date ? `?start=${encodeURIComponent(period.start_date)}&end=${encodeURIComponent(period.end_date)}` : "";

    const reports = [
      ["overview", "Shop Summary CSV"],
      ["inventory", "Full Inventory & Expiry CSV"],
      ["finance", "Income & Expenses CSV"],
      ["slow-moving", "Slow & Dead Stock CSV"],
      ["trends", "Product Demand & Trends CSV"],
      ["settlements", "Orders & Payments CSV"],
    ];

    const sections = [
      ["overview", "All Sections"],
      ["inventory", "Inventory & Expiry"],
      ["products", "Product Performance"],
      ["demand", "Demand & Forecast"],
      ["supply", "Suppliers, Transfers & Logistics"],
      ["financial", "Financials"],
      ["exports", "CSV Exports & Tools"],
    ];
    const tab = state.analyticsTab || "overview";

    $("#view-root").innerHTML = `
      <div class="page-header">
        <div>
          <h1>Business Analytics</h1>
          <div class="page-sub">Shop intelligence across inventory, products, demand, suppliers, transfers, logistics, and finances (${esc(period.start_date)} to ${esc(period.end_date)}).</div>
        </div>
        <div class="header-actions">
          <div class="tabs" id="an-days-tabs">
            ${[7, 14, 30].map((d) => `<button type="button" class="tab-btn ${days === d ? "active" : ""}" data-days="${d}">${d} Days</button>`).join("")}
          </div>
        </div>
      </div>

      <section class="kpi-grid">
        <div class="kpi-card tone-green"><div class="kpi-icon">↻</div><div><div class="kpi-value">${esc(inv.inventory_turnover ?? 0)}x</div><div class="kpi-label">Inventory Turnover · ${inv.days_of_inventory_remaining != null ? `${inv.days_of_inventory_remaining}d stock cover` : "Balanced"}</div></div></div>
        <div class="kpi-card tone-green"><div class="kpi-icon">₹</div><div><div class="kpi-value">${esc(formatINR(fin.total_sales_paise))}</div><div class="kpi-label">Period Revenue · ${fin.gross_margin_pct != null ? `${fin.gross_margin_pct}% gross margin` : "Margin pending"}</div></div></div>
        <div class="kpi-card tone-orange"><div class="kpi-icon">⏱</div><div><div class="kpi-value">${esc(formatINR(exp.expiry_exposure_value_paise))}</div><div class="kpi-label">Expiry Exposure (${esc(exp.near_expiry_count ?? 0)} items) · Waste ${esc(formatQty(exp.wasted_units ?? 0))}u</div></div></div>
        <div class="kpi-card tone-blue"><div class="kpi-icon">🚚</div><div><div class="kpi-value">${esc(logi.avg_vehicle_utilization_pct ?? 0)}%</div><div class="kpi-label">Avg Vehicle Utilization · ${esc(logi.total_distance_km ?? 0)} km routed</div></div></div>
      </section>

      <div class="tabs" id="an-sec-tabs">
        ${sections.map(([k, lbl]) => `<button type="button" class="tab-btn ${tab === k ? "active" : ""}" data-sec="${k}">${esc(lbl)}</button>`).join("")}
      </div>

      ${tab === "overview" || tab === "inventory" ? `
      <section class="grid-even">
        <div class="card">
          <div class="card-title"><span>1. Inventory Analytics</span><span class="pill green">${esc(inv.total_products ?? 0)} SKUs</span></div>
          <div class="list-stack" style="font-size:13.5px">
            <div style="display:flex;justify-content:space-between"><span>Stock Value at Cost</span><strong class="num">${esc(formatINR(inv.stock_value_paise))}</strong></div>
            <div style="display:flex;justify-content:space-between"><span>Excess Inventory Value</span><strong class="num">${esc(formatINR(inv.excess_inventory_value_paise))}</strong></div>
            <div style="display:flex;justify-content:space-between"><span>Slow-Moving Products</span><strong class="num">${esc(inv.slow_moving_count ?? 0)} items</strong></div>
            <div style="display:flex;justify-content:space-between"><span>Avg Days of Stock Remaining</span><strong class="num">${inv.days_of_inventory_remaining != null ? `${inv.days_of_inventory_remaining} days` : "N/A"}</strong></div>
          </div>
        </div>
        <div class="card">
          <div class="card-title"><span>8. Expiry &amp; Wastage Analytics</span><span class="pill ${exp.near_expiry_count ? "orange" : "green"}">${esc(exp.near_expiry_count ?? 0)} near expiry</span></div>
          <div class="list-stack" style="font-size:13.5px">
            <div style="display:flex;justify-content:space-between"><span>Stock at Expiry Risk</span><strong class="num">${esc(formatINR(exp.expiry_exposure_value_paise))}</strong></div>
            <div style="display:flex;justify-content:space-between"><span>Recorded Wasted Units (30d)</span><strong class="num">${esc(exp.wasted_units ?? 0)} units (${esc(formatINR(exp.wasted_value_paise))})</strong></div>
            ${(exp.items || []).slice(0, 3).map((it) => `<div style="font-size:12.5px;color:var(--muted)">• ${esc(it.product_name)}: ${esc(formatQty(it.near_expiry_qty, it.unit))} expires ${esc(it.earliest_expiry_date || "soon")}</div>`).join("")}
          </div>
        </div>
      </section>` : ""}

      ${tab === "overview" || tab === "products" ? `
      <section class="grid-2">
        <div class="card"><div class="card-title"><span>2. Product Revenue &amp; Gross Profit</span></div><div class="chart-box"><canvas id="an-prod-chart"></canvas></div></div>
        <div class="card">
          <div class="card-title"><span>Top &amp; Slowest SKUs (${days}d)</span></div>
          <div class="table-wrap"><table><thead><tr><th>Top-Selling</th><th class="num">Qty</th><th class="num">Revenue</th><th class="num">Margin</th></tr></thead><tbody>
            ${(prod.top_selling || []).map((p) => `<tr><td><strong>${esc(p.product_name)}</strong></td><td class="num">${esc(formatQty(p.quantity_sold, p.unit))}</td><td class="num">${esc(formatINR(p.revenue_paise))}</td><td class="num">${p.margin_pct != null ? `${p.margin_pct}%` : "--"}</td></tr>`).join("") || `<tr><td colspan="4" style="color:var(--muted)">No sales recorded.</td></tr>`}
          </tbody></table></div>
          ${(prod.lowest_selling || []).length ? `<div style="margin-top:10px;font-size:12px;color:var(--muted)"><strong>Slowest movers:</strong> ${prod.lowest_selling.map((p) => `${esc(p.product_name)} (${p.quantity_sold})`).join(", ")}</div>` : ""}
        </div>
      </section>
      ${
        (prod.top_selling || []).length
          ? renderHorizontalCarousel({
              id: "an-top-carousel",
              title: "Top Performing Product Highlights",
              subtitle: `Revenue and margin summary over the last ${days} days`,
              compact: true,
              items: prod.top_selling,
              renderItem: (p, i) => `
                <div class="sm-carousel-card">
                  <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
                    <span class="pill green">#${i + 1}</span>
                    ${p.margin_pct != null ? `<span class="num" style="font-size:12px;font-weight:700;color:#64734D">${p.margin_pct}% margin</span>` : ""}
                  </div>
                  <div style="font-weight:800;color:#263D20;font-size:14px">${esc(p.product_name)}</div>
                  <div style="display:flex;justify-content:space-between;font-size:12.5px">
                    <span style="color:#64734D">${esc(formatQty(p.quantity_sold, p.unit))}</span>
                    <strong class="num" style="color:#315B2A">${esc(formatINR(p.revenue_paise))}</strong>
                  </div>
                </div>`,
            })
          : ""
      }` : ""}

      ${tab === "overview" || tab === "demand" || tab === "supply" ? `
      <section class="grid-even">
        <div class="card">
          <div class="card-title"><span>3. Demand &amp; Forecast Accuracy</span></div>
          <div class="list-stack" style="font-size:13.5px">
            <div style="display:flex;justify-content:space-between"><span>Expected 14-Day Total Demand</span><strong class="num">${esc(dem.expected_demand_14d_units ?? 0)} units</strong></div>
            <div style="display:flex;justify-content:space-between"><span>Products with Stockout Risk</span><strong class="num">${esc(dem.stockout_risk_count ?? 0)} SKUs</strong></div>
            <div style="display:flex;justify-content:space-between"><span>Prediction Variance</span><strong class="num">${dem.forecast_accuracy?.available ? `${dem.forecast_accuracy.overall_error_pct}% (${dem.forecast_accuracy.avg_unit_error}u)` : "Collecting baseline"}</strong></div>
          </div>
        </div>
        <div class="card">
          <div class="card-title"><span>4. Suppliers, 5. Transfers &amp; 6. Logistics</span></div>
          <div class="list-stack" style="font-size:13.5px">
            <div style="display:flex;justify-content:space-between"><span>Registered Suppliers · Avg Lead Time</span><strong class="num">${esc(sup.registered_count ?? 0)} · ${esc(sup.avg_lead_time_days ?? 2)} days</strong></div>
            <div style="display:flex;justify-content:space-between"><span>Transfers Completed / Active</span><strong class="num">${esc(xfer.successful_transfers ?? 0)} done · ${esc(xfer.active_transfers ?? 0)} active</strong></div>
            <div style="display:flex;justify-content:space-between"><span>Completed Transfer Volume</span><strong class="num">${esc(formatINR(xfer.completed_transfer_value_paise))}</strong></div>
            <div style="display:flex;justify-content:space-between"><span>Cost per Delivery</span><strong class="num">${logi.cost_per_delivery_inr != null ? `₹${logi.cost_per_delivery_inr}` : "Run route plan"}</strong></div>
          </div>
        </div>
      </section>` : ""}

      ${tab === "overview" || tab === "financial" ? `
      <section class="card">
        <div class="card-title"><span>7. Financial Analytics Summary (${esc(period.start_date)} to ${esc(period.end_date)})</span></div>
        <div class="grid-even" style="grid-template-columns:repeat(auto-fit,minmax(170px,1fr));font-size:13.5px">
          <div><div style="color:var(--muted);font-size:12px">Revenue</div><strong class="num" style="font-size:17px">${esc(formatINR(fin.total_sales_paise))}</strong></div>
          <div><div style="color:var(--muted);font-size:12px">COGS</div><strong class="num" style="font-size:17px">${esc(formatINR(fin.total_purchase_cost_paise))}</strong></div>
          <div><div style="color:var(--muted);font-size:12px">Gross Profit</div><strong class="num" style="font-size:17px;color:var(--green-dark)">${esc(formatINR(fin.estimated_gross_profit_paise))}</strong></div>
          <div><div style="color:var(--muted);font-size:12px">Net Profit (after OpEx)</div><strong class="num" style="font-size:17px">${esc(formatINR(fin.estimated_net_profit_paise))}</strong></div>
          <div><div style="color:var(--muted);font-size:12px">Net Cash Flow</div><strong class="num" style="font-size:17px">${esc(formatINR(fin.net_cash_flow_paise))}</strong></div>
        </div>
      </section>` : ""}

      ${tab === "overview" || tab === "exports" ? `
      <section class="card">
        <div class="card-title">
          <span>Filtered CSV Report Downloads</span>
          <span style="font-size:12px;color:var(--muted)">Filter: ${esc(period.start_date)} to ${esc(period.end_date)} · Generated ${esc(genTime)}</span>
        </div>
        <div class="grid-3">
          ${reports.map(([slug, title]) => `<a class="btn secondary" href="/shops/${id}/analytics/reports/${slug}.csv${exportQs}" download>${esc(title)}</a>`).join("")}
          <a class="btn secondary" href="/shops/${id}/kirana/inventory.csv" download>Current Stock Snapshot CSV</a>
          <a class="btn secondary" href="/shops/${id}/exports/analysis?format=csv" download>Complete Shop Analysis CSV</a>
        </div>
      </section>
      <section class="card">
        <div class="card-title"><span>Advanced &amp; Administrator Tools</span></div>
        <p style="font-size:13.5px;color:var(--muted);margin-bottom:12px">Network-wide geospatial monitoring, raw executive reporting, and isolated digital-twin simulations.</p>
        <div style="display:flex;gap:10px;flex-wrap:wrap">
          <a class="btn soft-green" href="/dashboard/map">Network Map</a>
          <a class="btn soft-green" href="/dashboard/analytics">Detailed Business Analytics</a>
          <a class="btn soft-green" href="/dashboard/simulation">Digital Twin Simulator</a>
        </div>
      </section>
      <div id="an-adaption-panel"></div>` : ""}
    `;

    $$("#an-days-tabs .tab-btn").forEach((b) =>
      b.addEventListener("click", async () => { state.analyticsDays = Number(b.dataset.days); await renderInsights(); enhanceViewMotion($("#view-root")); })
    );
    $$("#an-sec-tabs .tab-btn").forEach((b) =>
      b.addEventListener("click", async () => { state.analyticsTab = b.dataset.sec; await renderInsights(); enhanceViewMotion($("#view-root")); })
    );

    if (window.Chart && $("#an-prod-chart")) {
      const top = prod.top_selling || [];
      state.charts.anProd = new Chart($("#an-prod-chart"), {
        type: "bar",
        data: {
          labels: top.map((p) => p.product_name),
          datasets: [
            { label: "Revenue (₹)", data: top.map((p) => Math.round((p.revenue_paise || 0) / 100)), backgroundColor: "#315B2A", borderRadius: 4 },
            { label: "Gross Profit (₹)", data: top.map((p) => Math.round((p.gross_profit_paise || 0) / 100)), backgroundColor: "#A7B39A", borderRadius: 4 },
          ],
        },
        options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true } } },
      });
    }
    const adpRoot = $("#an-adaption-panel");
    if (adpRoot) {
      renderAdaptionOptimizationPanel({ container: adpRoot, shopId: id, apiFetch, showToast });
    }
  } catch (err) {
    if (err.message !== "Session expired") renderErrorCard(err.message, renderInsights);
  }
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

let introControlsBound = false;

function playPostLoginIntro() {
  const overlay = $("#intro-overlay");
  const video = $("#intro-video");
  const skipBtn = $("#intro-skip-btn");
  const playBtn = $("#intro-play-btn");
  const continueBtn = $("#intro-continue-btn");
  const fallback = $("#intro-fallback");
  const fallbackMsg = $("#intro-fallback-msg");
  if (!overlay) return;

  if (!video) {
    overlay.hidden = true;
    return;
  }

  let dismissed = false;
  let maxTimer = null;

  const dismissIntro = (immediate = false) => {
    if (dismissed) return;
    dismissed = true;
    if (maxTimer) {
      clearTimeout(maxTimer);
      maxTimer = null;
    }
    const finishHide = () => {
      try { video.pause(); } catch {}
      overlay.hidden = true;
      overlay.classList.remove("is-fading");
    };
    if (immediate) {
      finishHide();
      return;
    }
    overlay.classList.add("is-fading");
    setTimeout(finishHide, 520);
  };

  if (!introControlsBound) {
    introControlsBound = true;
    skipBtn?.addEventListener("click", () => overlay._dismissIntro?.(false));
    continueBtn?.addEventListener("click", () => overlay._dismissIntro?.(false));
    playBtn?.addEventListener("click", async () => {
      if (fallback) fallback.hidden = true;
      try {
        video.muted = true;
        await video.play();
      } catch {
        overlay._dismissIntro?.(false);
      }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !overlay.hidden) overlay._dismissIntro?.(false);
    });
  }

  overlay._dismissIntro = dismissIntro;
  if (fallback) fallback.hidden = true;
  overlay.classList.remove("is-fading");
  overlay.hidden = false;

  video.muted = true;
  video.controls = false;
  try { video.currentTime = 0; } catch {}

  video.onended = () => dismissIntro(false);
  video.onerror = () => {
    if (dismissed) return;
    if (fallback) fallback.hidden = false;
    if (fallbackMsg) fallbackMsg.textContent = "Intro video unavailable — continuing to StockMesh.";
    setTimeout(() => dismissIntro(false), 650);
  };

  // Failsafe timeout so users can never be trapped on the intro screen
  maxTimer = setTimeout(() => dismissIntro(false), 8500);

  try {
    const playPromise = video.play();
    if (playPromise && typeof playPromise.catch === "function") {
      playPromise.catch(() => {
        if (dismissed) return;
        if (fallback) fallback.hidden = false;
        if (fallbackMsg) fallbackMsg.textContent = "Click Play Intro or continue directly to your dashboard.";
      });
    }
  } catch {
    if (fallback) fallback.hidden = false;
  }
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
      playPostLoginIntro();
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
      { label: "SmartScan Camera & Barcode Entry", view: "smartscan" },
      { label: "Demand Forecast", view: "predictions" },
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

async function renderSmartScan() {
  if (typeof state.smartscanCleanup === "function") {
    try { state.smartscanCleanup(); } catch {}
    state.smartscanCleanup = null;
  }
  setLoading("Opening SmartScan...");
  state.smartscanCleanup = await renderSmartScanDashboard({
    root: $("#view-root"),
    shopId: state.shop.shop_id,
    apiFetch,
    formatINR,
    formatQty,
    onNavigate: navigate,
    onAfterAction: () => {
      state.inventoryCache = null;
      state.overviewCache = null;
    },
    showToast,
  });
}

init();

import { createStockMeshMap } from "/geo-assets/maplibre_shared.js";

function esc(v) {
  return String(v ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

const CITY_CENTERS = {
  pune: [73.8567, 18.5204],
  mumbai: [72.8777, 19.076],
  nashik: [73.7898, 19.9975],
  nagpur: [79.0882, 21.1458],
  bengaluru: [77.5946, 12.9716],
  delhi: [77.209, 28.6139],
};

export function createRegistrationWizard({ container, onBackToLogin, onRegisteredLoginPrefill }) {
  const draft = {
    step: 1,
    owner_name: "",
    contact_phone: "",
    email: "",
    shop_name: "",
    address: "",
    city: "Pune",
    state: "Maharashtra",
    pincode: "",
    category: "General Kirana",
    latitude: 18.5204,
    longitude: 73.8567,
    setup_mode: "sample",
    products: [],
    result: null,
  };
  let pickerCtx = null;

  function destroyPicker() {
    if (pickerCtx) {
      pickerCtx.destroy();
      pickerCtx = null;
    }
  }

  async function ensureSampleLoaded() {
    if (draft.products.length) return;
    const res = await fetch("/auth/sample-catalog");
    if (res.ok) {
      const data = await res.json();
      draft.products = (data.products || []).map((p) => ({ ...p }));
    }
  }

  function renderStepper() {
    const names = ["Owner Details", "Shop Details", "Add Products", "Initial Stock", "Complete"];
    return `
      <div class="stepper" role="list" aria-label="Registration steps">
        ${names
          .map((label, idx) => {
            const n = idx + 1;
            const cls = n === draft.step ? "active" : n < draft.step ? "done" : "";
            return `<div class="step-item ${cls}" role="listitem"><span class="step-num">${n < draft.step ? "✓" : n}</span><span>${esc(label)}</span></div>`;
          })
          .join("")}
      </div>`;
  }

  async function render() {
    destroyPicker();
    let body = "";

    if (draft.step === 1) {
      body = `
        <form id="reg-s1-form" class="form-stack">
          <h3>Step 1: Owner Details</h3>
          <div class="form-row-2">
            <label class="field"><span>Owner Name *</span><input id="r-owner" type="text" value="${esc(draft.owner_name)}" placeholder="e.g. Rajesh Sharma" required /></label>
            <label class="field"><span>Mobile Number *</span><input id="r-phone" type="tel" value="${esc(draft.contact_phone)}" placeholder="e.g. 9876543210" required minlength="6" /></label>
          </div>
          <label class="field"><span>Email Address (optional)</span><input id="r-email" type="email" value="${esc(draft.email)}" placeholder="owner@shop.in" /></label>
          <div style="display:flex;justify-content:space-between;gap:10px;margin-top:6px">
            <button type="button" class="btn secondary" id="reg-cancel-btn">&larr; Back to Login</button>
            <button type="submit" class="btn">Next &rarr;</button>
          </div>
        </form>`;
    } else if (draft.step === 2) {
      body = `
        <form id="reg-s2-form" class="form-stack">
          <h3>Step 2: Shop Details &amp; Location</h3>
          <div class="form-row-2">
            <label class="field"><span>Shop Name *</span><input id="r-shop-name" type="text" value="${esc(draft.shop_name)}" placeholder="e.g. Rajesh Kirana Store" required /></label>
            <label class="field"><span>Shop Category</span>
              <select id="r-cat">
                ${["General Kirana", "Supermarket & Grocery", "Dairy & Daily Needs", "Provisions & Staples"].map((c) => `<option ${draft.category === c ? "selected" : ""}>${esc(c)}</option>`).join("")}
              </select>
            </label>
          </div>
          <label class="field"><span>Street Address</span><input id="r-addr" type="text" value="${esc(draft.address)}" placeholder="Shop No., Main Road, Locality" /></label>
          <div class="form-row-2">
            <label class="field"><span>City *</span><input id="r-city" type="text" value="${esc(draft.city)}" required /></label>
            <label class="field"><span>State</span><input id="r-state" type="text" value="${esc(draft.state)}" /></label>
          </div>
          <div class="form-row-2">
            <label class="field"><span>PIN Code</span><input id="r-pin" type="text" value="${esc(draft.pincode)}" placeholder="e.g. 411004" /></label>
            <div class="form-row-2">
              <label class="field"><span>Latitude</span><input id="r-lat" type="number" step="0.0001" value="${esc(draft.latitude)}" /></label>
              <label class="field"><span>Longitude</span><input id="r-lon" type="number" step="0.0001" value="${esc(draft.longitude)}" /></label>
            </div>
          </div>
          <div class="field">
            <span>Click anywhere on the map to pin your shop's exact location</span>
            <div id="reg-picker-map"></div>
          </div>
          <div style="display:flex;justify-content:space-between;gap:10px">
            <button type="button" class="btn secondary" id="reg-back-btn">&larr; Back</button>
            <button type="submit" class="btn">Next &rarr;</button>
          </div>
        </form>`;
    } else if (draft.step === 3) {
      await ensureSampleLoaded();
      body = `
        <div class="form-stack">
          <h3>Step 3: Inventory Setup</h3>
          <div class="mode-cards">
            <button type="button" class="mode-card ${draft.setup_mode === "sample" ? "active" : ""}" data-mode="sample">
              <strong>Start with Sample Catalogue</strong>
              <span style="font-size:12px;color:var(--muted)">10 common kirana products ready to adjust</span>
            </button>
            <button type="button" class="mode-card ${draft.setup_mode === "manual" ? "active" : ""}" data-mode="manual">
              <strong>Add Products Manually</strong>
              <span style="font-size:12px;color:var(--muted)">Enter your own items &amp; prices one by one</span>
            </button>
            <button type="button" class="mode-card ${draft.setup_mode === "csv" ? "active" : ""}" data-mode="csv">
              <strong>Upload Product CSV</strong>
              <span style="font-size:12px;color:var(--muted)">Import your existing spreadsheet list</span>
            </button>
          </div>

          ${
            draft.setup_mode === "csv"
              ? `<div class="card" style="padding:14px">
                  <div style="font-size:13px;color:var(--muted);margin-bottom:8px">Columns: product_name, category, unit, opening_stock, purchase_price, selling_price, reorder_point, expiry_date</div>
                  <input id="r-csv-file" type="file" accept=".csv,text/csv" />
                </div>`
              : draft.setup_mode === "manual"
                ? `<form id="r-manual-add" class="card form-stack" style="padding:14px">
                    <div class="form-row-2">
                      <label class="field"><span>Product Name</span><input id="m-name" type="text" placeholder="e.g. Basmati Rice 1 kg" required /></label>
                      <label class="field"><span>Category</span><input id="m-cat" type="text" value="staples" /></label>
                    </div>
                    <div class="form-row-2">
                      <label class="field"><span>Unit</span><input id="m-unit" type="text" value="packet" /></label>
                      <label class="field"><span>Opening Stock</span><input id="m-stock" type="number" min="0" step="1" value="25" required /></label>
                    </div>
                    <div class="form-row-2">
                      <label class="field"><span>Purchase Price (₹)</span><input id="m-cost" type="number" min="0" step="0.5" value="60" required /></label>
                      <label class="field"><span>Selling Price (₹)</span><input id="m-price" type="number" min="0" step="0.5" value="75" required /></label>
                    </div>
                    <div class="form-row-2">
                      <label class="field"><span>Min. Stock to Keep</span><input id="m-min" type="number" min="0" step="1" value="8" /></label>
                      <label class="field"><span>Expiry Date (optional)</span><input id="m-exp" type="date" /></label>
                    </div>
                    <button type="submit" class="btn soft-green sm">+ Add Item to Catalogue</button>
                  </form>`
                : `<div class="notice" style="margin:0">Using ${draft.products.length} starter kirana products. You can adjust stock quantities in the next step.</div>`
          }

          <div style="font-size:13px;font-weight:700">Products queued: ${draft.products.length}</div>
          <div style="display:flex;justify-content:space-between;gap:10px">
            <button type="button" class="btn secondary" id="reg-back-btn">&larr; Back</button>
            <button type="button" class="btn" id="reg-s3-next">Review Initial Stock &rarr;</button>
          </div>
        </div>`;
    } else if (draft.step === 4) {
      const rows = draft.products
        .map(
          (p, i) => `
        <tr>
          <td><strong>${esc(p.product_name)}</strong><div style="font-size:12px;color:var(--muted)">${esc(p.category)} · ${esc(p.unit)}</div></td>
          <td><input class="r-stock-input" data-idx="${i}" type="number" min="0" step="1" value="${esc(p.opening_stock)}" style="width:90px" /></td>
          <td>₹${esc(p.purchase_price)}</td>
          <td>₹${esc(p.selling_price)}</td>
          <td><button type="button" class="btn danger sm r-rm-item" data-idx="${i}">Remove</button></td>
        </tr>`
        )
        .join("");

      body = `
        <div class="form-stack">
          <h3>Step 4: Confirm Initial Stock &amp; Shop Summary</h3>
          <div style="background:var(--surface-soft);padding:12px;border-radius:10px;font-size:13px">
            <strong>${esc(draft.shop_name)}</strong> (${esc(draft.city)}) · Owner: ${esc(draft.owner_name)} (${esc(draft.contact_phone)})
          </div>
          <div class="table-wrap" style="max-height:250px;overflow-y:auto">
            <table>
              <thead><tr><th>Product</th><th>Opening Stock</th><th>Purchase Price</th><th>Selling Price</th><th></th></tr></thead>
              <tbody>${rows || `<tr><td colspan="5" style="color:var(--muted);text-align:center">No products added (you can add products anytime after registration).</td></tr>`}</tbody>
            </table>
          </div>
          <div style="display:flex;justify-content:space-between;gap:10px">
            <button type="button" class="btn secondary" id="reg-back-btn">&larr; Back</button>
            <button type="button" class="btn" id="reg-submit-btn">Complete Shop Registration</button>
          </div>
        </div>`;
    } else if (draft.step === 5 && draft.result) {
      const r = draft.result;
      body = `
        <div class="form-stack">
          <div style="text-align:center">
            <span class="pill green" style="font-size:13px;padding:6px 14px">Registration Complete</span>
            <h2 style="margin-top:10px;font-size:24px">Your Shop is Registered!</h2>
            <p style="color:var(--muted);font-size:14px;margin-top:4px">Save your Shop ID and API Key below before continuing. Keep your API Key private.</p>
          </div>
          <div class="cred-box">
            <div class="cred-row">
              <div><div style="font-size:11px;color:var(--muted)">Shop ID</div><strong id="reg-issued-id" style="font-size:18px">${esc(r.shop_id)}</strong></div>
              <button type="button" class="btn secondary sm" id="copy-id-btn">Copy ID</button>
            </div>
            <div class="cred-row">
              <div style="min-width:0;overflow:hidden"><div style="font-size:11px;color:var(--muted)">API Key (shown once)</div><code id="reg-issued-key" style="word-break:break-all;font-size:13px">${esc(r.api_key)}</code></div>
              <button type="button" class="btn secondary sm" id="copy-key-btn">Copy Key</button>
            </div>
          </div>
          <div style="display:flex;gap:10px;flex-wrap:wrap;justify-content:center">
            <button type="button" class="btn secondary" id="download-creds-btn">Download Credentials</button>
            <button type="button" class="btn" id="goto-login-btn">Continue to Login &rarr;</button>
          </div>
        </div>`;
    }

    container.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
        <div>
          <h2 style="font-size:20px">New Shop Registration</h2>
          <div style="font-size:12px;color:var(--muted)">Step ${draft.step} of 5</div>
        </div>
        ${draft.step < 5 ? `<button type="button" class="btn secondary sm" id="reg-exit-btn">Existing Shop Login</button>` : ""}
      </div>
      ${renderStepper()}
      <div id="reg-error" class="notice error" hidden></div>
      ${body}
    `;

    container.querySelector("#reg-exit-btn")?.addEventListener("click", () => { destroyPicker(); onBackToLogin(); });
    container.querySelector("#reg-cancel-btn")?.addEventListener("click", () => { destroyPicker(); onBackToLogin(); });
    container.querySelector("#reg-back-btn")?.addEventListener("click", () => { draft.step -= 1; render(); });

    if (draft.step === 1) {
      container.querySelector("#reg-s1-form").addEventListener("submit", (e) => {
        e.preventDefault();
        draft.owner_name = container.querySelector("#r-owner").value.trim();
        draft.contact_phone = container.querySelector("#r-phone").value.trim();
        draft.email = container.querySelector("#r-email").value.trim();
        draft.step = 2;
        render();
      });
    } else if (draft.step === 2) {
      const pickerEl = container.querySelector("#reg-picker-map");
      const latInput = container.querySelector("#r-lat");
      const lonInput = container.querySelector("#r-lon");
      const cityInput = container.querySelector("#r-city");

      createStockMeshMap(pickerEl, { center: [draft.longitude, draft.latitude], zoom: 12 }).then((ctx) => {
        pickerCtx = ctx;
        const pin = document.createElement("div");
        pin.className = "ml-shop-pin me";
        pin.textContent = "Your Shop Pin";
        const marker = new globalThis.maplibregl.Marker({ element: pin, draggable: true })
          .setLngLat([draft.longitude, draft.latitude])
          .addTo(ctx.map);

        const updateCoords = (lng, lat) => {
          draft.longitude = Number(lng.toFixed(5));
          draft.latitude = Number(lat.toFixed(5));
          latInput.value = draft.latitude;
          lonInput.value = draft.longitude;
          marker.setLngLat([draft.longitude, draft.latitude]);
        };
        marker.on("dragend", () => {
          const p = marker.getLngLat();
          updateCoords(p.lng, p.lat);
        });
        ctx.map.on("click", (ev) => updateCoords(ev.lngLat.lng, ev.lngLat.lat));
        cityInput.addEventListener("change", () => {
          const hit = CITY_CENTERS[cityInput.value.trim().toLowerCase()];
          if (hit) {
            updateCoords(hit[0], hit[1]);
            ctx.map.easeTo({ center: hit, zoom: 12 });
          }
        });
      }).catch(() => {});

      container.querySelector("#reg-s2-form").addEventListener("submit", (e) => {
        e.preventDefault();
        draft.shop_name = container.querySelector("#r-shop-name").value.trim();
        draft.category = container.querySelector("#r-cat").value;
        draft.address = container.querySelector("#r-addr").value.trim();
        draft.city = container.querySelector("#r-city").value.trim();
        draft.state = container.querySelector("#r-state").value.trim();
        draft.pincode = container.querySelector("#r-pin").value.trim();
        draft.latitude = Number(latInput.value) || 18.5204;
        draft.longitude = Number(lonInput.value) || 73.8567;
        draft.step = 3;
        render();
      });
    } else if (draft.step === 3) {
      container.querySelectorAll(".mode-card").forEach((btn) =>
        btn.addEventListener("click", async () => {
          draft.setup_mode = btn.dataset.mode;
          if (draft.setup_mode === "manual") draft.products = [];
          if (draft.setup_mode === "sample") {
            draft.products = [];
            await ensureSampleLoaded();
          }
          render();
        })
      );
      container.querySelector("#r-csv-file")?.addEventListener("change", async (e) => {
        const file = e.target.files?.[0];
        if (!file) return;
        const fd = new FormData();
        fd.append("file", file);
        const res = await fetch("/auth/parse-catalog-csv", { method: "POST", body: fd });
        const data = await res.json();
        if (res.ok) {
          draft.products = data.products || [];
          render();
        }
      });
      container.querySelector("#r-manual-add")?.addEventListener("submit", (e) => {
        e.preventDefault();
        draft.products.push({
          product_name: container.querySelector("#m-name").value.trim(),
          category: container.querySelector("#m-cat").value.trim() || "general",
          unit: container.querySelector("#m-unit").value.trim() || "packet",
          opening_stock: Number(container.querySelector("#m-stock").value || 0),
          purchase_price: Number(container.querySelector("#m-cost").value || 0),
          selling_price: Number(container.querySelector("#m-price").value || 0),
          reorder_point: Number(container.querySelector("#m-min").value || 5),
          expiry_date: container.querySelector("#m-exp").value || null,
        });
        render();
      });
      container.querySelector("#reg-s3-next").addEventListener("click", () => {
        draft.step = 4;
        render();
      });
    } else if (draft.step === 4) {
      container.querySelectorAll(".r-stock-input").forEach((inp) =>
        inp.addEventListener("change", () => {
          draft.products[Number(inp.dataset.idx)].opening_stock = Math.max(0, Number(inp.value || 0));
        })
      );
      container.querySelectorAll(".r-rm-item").forEach((btn) =>
        btn.addEventListener("click", () => {
          draft.products.splice(Number(btn.dataset.idx), 1);
          render();
        })
      );
      container.querySelector("#reg-submit-btn").addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        const err = container.querySelector("#reg-error");
        err.hidden = true;
        btn.disabled = true;
        try {
          const res = await fetch("/auth/register-shop", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              owner_name: draft.owner_name,
              contact_phone: draft.contact_phone,
              email: draft.email || null,
              shop_name: draft.shop_name,
              address: draft.address || null,
              city: draft.city,
              state: draft.state || null,
              pincode: draft.pincode || null,
              category: draft.category,
              latitude: draft.latitude,
              longitude: draft.longitude,
              setup_mode: draft.setup_mode,
              products: draft.products,
            }),
          });
          const data = await res.json();
          if (!res.ok) throw new Error(data.detail || "Registration failed");
          draft.result = data;
          draft.step = 5;
          render();
        } catch (ex) {
          err.textContent = ex.message;
          err.hidden = false;
        } finally {
          btn.disabled = false;
        }
      });
    } else if (draft.step === 5 && draft.result) {
      const r = draft.result;
      container.querySelector("#copy-id-btn").addEventListener("click", () =>
        navigator.clipboard?.writeText(String(r.shop_id))
      );
      container.querySelector("#copy-key-btn").addEventListener("click", () =>
        navigator.clipboard?.writeText(r.api_key)
      );
      container.querySelector("#download-creds-btn").addEventListener("click", () => {
        const txt = `StockMesh Shop Credentials\nShop Name: ${draft.shop_name}\nShop ID: ${r.shop_id}\nAPI Key: ${r.api_key}\nKeep your API key private.\n`;
        const blob = new Blob([txt], { type: "text/plain;charset=utf-8" });
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = `stockmesh-shop-${r.shop_id}-credentials.txt`;
        a.click();
      });
      container.querySelector("#goto-login-btn").addEventListener("click", () => {
        onRegisteredLoginPrefill(r.shop_id, r.api_key);
      });
    }
  }

  render();
  return { destroy: destroyPicker };
}

function esc(text) {
  return String(text ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

const offlinePendingQueue = [];
const batchScanQueue = [];

export function getSmartScanMemoryQueues() {
  return {
    batchCount: batchScanQueue.length,
    offlineCount: offlinePendingQueue.length,
  };
}

export async function renderSmartScanDashboard({
  root,
  shopId,
  apiFetch,
  formatINR,
  formatQty,
  onNavigate,
  onAfterAction,
  showToast,
}) {
  let activeStream = null;
  let facingMode = "environment";
  let lastBlob = null;
  let lastPreviewUrl = null;
  let lastAnalysis = null;
  let selectedDetectionIdx = 0;
  let voiceLang = "en";
  let runtimeStatus = null;

  const stopCamera = () => {
    if (activeStream) {
      activeStream.getTracks().forEach((t) => {
        try { t.stop(); } catch {}
      });
      activeStream = null;
    }
    const video = root.querySelector("#ss-video");
    if (video) {
      video.srcObject = null;
      video.hidden = true;
    }
    const camEmpty = root.querySelector("#ss-cam-placeholder");
    if (camEmpty) camEmpty.hidden = false;
    const stopBtn = root.querySelector("#ss-stop-cam");
    const capBtn = root.querySelector("#ss-capture-cam");
    const switchBtn = root.querySelector("#ss-switch-cam");
    if (stopBtn) stopBtn.disabled = true;
    if (capBtn) capBtn.disabled = true;
    if (switchBtn) switchBtn.disabled = true;
  };

  try {
    runtimeStatus = await apiFetch(`/shops/${shopId}/kirana/smartscan/status`);
  } catch {
    runtimeStatus = null;
  }

  root.innerHTML = `
    <div class="page-header">
      <div>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <h1>SmartScan</h1>
          <span class="pill green">Camera &amp; Label Entry</span>
        </div>
        <div class="page-sub">Scan a packet, read its barcode or packaging label, confirm price &amp; quantity, and add straight to My Inventory.</div>
      </div>
      <div class="header-actions">
        <button type="button" class="btn secondary" id="ss-back-inv">Back to My Inventory</button>
        <button type="button" class="btn soft-green" id="ss-scan-another">Scan Another Product</button>
      </div>
    </div>

    <div class="notice" id="ss-runtime-note" style="margin-bottom:14px">
      <strong>Scanner Status:</strong> ${esc(runtimeStatus?.vision_runtime?.message || "Ready to inspect photos, barcodes, and packaging text.")}
    </div>

    <section class="grid-2" style="align-items:start">
      <div class="card">
        <div class="card-title">
          <span>1. Capture or Upload Product Photo</span>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            <button type="button" class="btn sm" id="ss-start-cam">Start Camera</button>
            <button type="button" class="btn secondary sm" id="ss-switch-cam" disabled>Switch Camera</button>
            <button type="button" class="btn secondary sm" id="ss-stop-cam" disabled>Stop Camera</button>
          </div>
        </div>

        <div id="ss-cam-msg" class="notice" hidden style="margin-bottom:10px"></div>

        <div class="smartscan-stage" id="ss-stage">
          <div id="ss-cam-placeholder" class="smartscan-placeholder">
            <div style="font-weight:700;font-size:15px">Point camera at product packet or upload a photo</div>
            <div style="font-size:12.5px;color:var(--muted);max-width:340px">
              Tip: Place packet flat in bright light so packaging text, MRP, weight, or barcode is visible.
            </div>
          </div>
          <video id="ss-video" autoplay playsinline muted hidden></video>
          <canvas id="ss-preview-canvas" hidden></canvas>
        </div>

        <div class="smartscan-cam-actions">
          <button type="button" class="btn" id="ss-capture-cam" disabled>Capture Photo</button>
          <label class="btn secondary" for="ss-file-input" style="cursor:pointer">Upload Photo</label>
          <input id="ss-file-input" type="file" accept="image/png,image/jpeg,image/webp" hidden />
          <button type="button" class="btn secondary" id="ss-retake" disabled>Retake</button>
        </div>

        <div class="form-stack" style="margin-top:12px;border-top:1px solid var(--border);padding-top:12px">
          <div class="form-row-2">
            <label class="field">
              <span>Barcode (auto-detected or typed)</span>
              <input id="ss-input-barcode" type="text" placeholder="e.g., 8901063152106" maxlength="64" />
            </label>
            <label class="field">
              <span>Packaging Text Clues (optional)</span>
              <input id="ss-input-ocr" type="text" placeholder="e.g., Parle-G Gold Biscuits 250g MRP Rs. 25" maxlength="400" />
            </label>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
            <button type="button" class="btn" id="ss-analyze-btn">Identify Product Details</button>
            <span id="ss-analyze-busy" style="font-size:12.5px;color:var(--muted)" hidden>Inspecting packaging &amp; catalog...</span>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-title">
          <span>2. Review &amp; Confirm Before Saving</span>
          <span id="ss-tier-pill" class="pill grey">Waiting for Scan</span>
        </div>

        <div id="ss-multi-wrap" hidden style="margin-bottom:10px"></div>
        <div id="ss-guidance-box" class="notice" style="margin-bottom:10px">
          Take a photo, upload an image, or enter a barcode/label clue on the left to inspect product details. You can also fill in fields manually anytime.
        </div>

        <div id="ss-duplicate-card" class="smartscan-dup-card" hidden></div>

        <div id="ss-clues-row" style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px" hidden></div>

        <form id="ss-confirm-form" class="form-stack">
          <div id="ss-confirm-msg" class="notice error" hidden></div>
          <input id="ss-f-existing-id" type="hidden" />

          <div class="form-row-2">
            <label class="field">
              <span>Product Name *</span>
              <input id="ss-f-name" type="text" placeholder="e.g., Parle-G Biscuits" required maxlength="200" />
            </label>
            <label class="field">
              <span>Category</span>
              <select id="ss-f-category">
                <option value="biscuits">Biscuits</option>
                <option value="dairy">Dairy</option>
                <option value="oil">Cooking Oil</option>
                <option value="staples">Staples &amp; Grains</option>
                <option value="beverages">Beverages</option>
                <option value="snacks">Snacks &amp; Namkeen</option>
                <option value="instant_food">Instant Food</option>
                <option value="spices">Spices &amp; Masala</option>
                <option value="personal_care">Personal Care</option>
                <option value="household">Household &amp; Cleaning</option>
                <option value="chocolates">Chocolates &amp; Candy</option>
                <option value="general" selected>General Kirana</option>
              </select>
            </label>
          </div>

          <div class="form-row-2">
            <label class="field">
              <span>Brand (optional / awaiting confirmation)</span>
              <input id="ss-f-brand" type="text" placeholder="Awaiting confirmation or Unbranded" maxlength="80" />
            </label>
            <label class="field">
              <span>Variant / Pack Detail</span>
              <input id="ss-f-variant" type="text" placeholder="e.g., Gold, Masala, Full Cream" maxlength="80" />
            </label>
          </div>

          <div class="form-row-3">
            <label class="field">
              <span>Pack Size</span>
              <input id="ss-f-size" type="number" step="0.01" min="0" placeholder="250" />
            </label>
            <label class="field">
              <span>Unit *</span>
              <select id="ss-f-unit">
                <option value="packet">packet</option>
                <option value="kg">kg</option>
                <option value="g">g</option>
                <option value="l">l</option>
                <option value="ml">ml</option>
                <option value="pcs">pcs</option>
                <option value="bottle">bottle</option>
                <option value="pouch">pouch</option>
                <option value="box">box</option>
                <option value="jar">jar</option>
              </select>
            </label>
            <label class="field">
              <span>Barcode</span>
              <input id="ss-f-barcode" type="text" placeholder="Optional barcode" maxlength="64" />
            </label>
          </div>

          <div class="form-row-3">
            <label class="field">
              <span>Purchase Price (₹)</span>
              <input id="ss-f-cost" type="number" step="0.5" min="0" value="0" />
            </label>
            <label class="field">
              <span>Selling Price / MRP (₹)</span>
              <input id="ss-f-price" type="number" step="0.5" min="0" value="0" />
            </label>
            <label class="field">
              <span>Quantity to Add *</span>
              <input id="ss-f-qty" type="number" step="0.5" min="0" value="1" required />
            </label>
          </div>

          <div class="form-row-2">
            <label class="field">
              <span>Min. Stock to Keep</span>
              <input id="ss-f-min" type="number" step="1" min="0" value="5" />
            </label>
            <label class="field">
              <span>Expiry Date (optional)</span>
              <input id="ss-f-expiry" type="date" />
            </label>
          </div>

          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
            <button type="submit" class="btn" id="ss-save-btn">Confirm &amp; Save to Inventory</button>
            <button type="button" class="btn soft-green" id="ss-add-batch-btn">Add to Batch List</button>
          </div>
        </form>

        <div class="smartscan-voice-box" id="ss-voice-box" style="margin-top:14px">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
            <strong style="font-size:13px">Voice Readout</strong>
            <div style="display:flex;gap:6px;align-items:center">
              <select id="ss-voice-lang" class="btn secondary sm" style="padding:4px 8px">
                <option value="en">English (IN)</option>
                <option value="hi">Hindi</option>
              </select>
              <button type="button" class="btn secondary sm" id="ss-speak-btn">Read Aloud</button>
              <button type="button" class="btn secondary sm" id="ss-stop-speak-btn">Stop</button>
            </div>
          </div>
          <div id="ss-spoken-caption" style="font-size:12.5px;color:var(--muted);margin-top:6px">
            Scan summary readout will appear here after inspection or entry.
          </div>
        </div>

        <div id="ss-feedback-box" hidden style="margin-top:12px;padding-top:10px;border-top:1px solid var(--border);display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <span style="font-size:12.5px;color:var(--muted)">Was this identification helpful &amp; accurate?</span>
          <div style="display:flex;gap:6px">
            <button type="button" class="btn secondary sm" id="ss-fb-yes">Yes, Accurate</button>
            <button type="button" class="btn secondary sm" id="ss-fb-no">Needs Correction</button>
          </div>
        </div>
      </div>
    </section>

    <section class="grid-even" style="margin-top:16px">
      <div class="card">
        <div class="card-title">
          <span>Batch Scan Queue (<span id="ss-batch-count">0</span>)</span>
          <div style="display:flex;gap:6px">
            <button type="button" class="btn secondary sm" id="ss-clear-batch">Clear</button>
            <button type="button" class="btn sm" id="ss-save-batch" disabled>Save All to Inventory</button>
          </div>
        </div>
        <div id="ss-batch-list" style="font-size:13px;color:var(--muted)">No items queued yet. Use "Add to Batch List" for fast shelf scanning.</div>
      </div>

      <div class="card">
        <div class="card-title">
          <span>Offline Pending Queue (<span id="ss-offline-count">0</span>)</span>
          <button type="button" class="btn soft-green sm" id="ss-retry-offline" disabled>Retry Pending Saves</button>
        </div>
        <div id="ss-offline-list" style="font-size:13px;color:var(--muted)">All scanned items are synced. Any scan captured offline will wait here safely until connection returns.</div>
      </div>
    </section>
  `;

  const videoEl = root.querySelector("#ss-video");
  const canvasEl = root.querySelector("#ss-preview-canvas");
  const camMsg = root.querySelector("#ss-cam-msg");
  const placeholderEl = root.querySelector("#ss-cam-placeholder");

  const showCamMsg = (text, tone = "") => {
    camMsg.className = tone === "error" ? "notice error" : "notice";
    camMsg.textContent = text;
    camMsg.hidden = false;
  };

  const tryDetectBrowserBarcode = async (source) => {
    if (!("BarcodeDetector" in window)) return null;
    try {
      const detector = new window.BarcodeDetector({
        formats: ["ean_13", "ean_8", "upc_a", "upc_e", "code_128", "qr_code"],
      });
      const hits = await detector.detect(source);
      if (hits && hits.length && hits[0].rawValue) {
        return String(hits[0].rawValue).trim();
      }
    } catch {
      return null;
    }
    return null;
  };

  const drawPreviewWithBoxes = async (blobOrFile, detections = []) => {
    if (!blobOrFile) return;
    if (lastPreviewUrl) {
      try { URL.revokeObjectURL(lastPreviewUrl); } catch {}
    }
    lastPreviewUrl = URL.createObjectURL(blobOrFile);
    const img = new Image();
    await new Promise((resolve, reject) => {
      img.onload = resolve;
      img.onerror = reject;
      img.src = lastPreviewUrl;
    });
    const maxW = 540;
    const scale = Math.min(1, maxW / Math.max(1, img.width));
    const w = Math.max(160, Math.round(img.width * scale));
    const h = Math.max(120, Math.round(img.height * scale));
    canvasEl.width = w;
    canvasEl.height = h;
    const ctx = canvasEl.getContext("2d");
    ctx.drawImage(img, 0, 0, w, h);

    (detections || []).forEach((det, idx) => {
      const box = det.bbox_norm || [];
      if (box.length !== 4) return;
      const [x1, y1, x2, y2] = box;
      const rx = x1 * w;
      const ry = y1 * h;
      const rw = (x2 - x1) * w;
      const rh = (y2 - y1) * h;
      const isSelected = idx === selectedDetectionIdx;
      ctx.strokeStyle = isSelected ? "#287A55" : "#D99A36";
      ctx.lineWidth = isSelected ? 3 : 2;
      ctx.strokeRect(rx, ry, rw, rh);
      ctx.fillStyle = isSelected ? "#287A55" : "#D99A36";
      const label = `${det.category || det.label || "Item"} (${Math.round((det.confidence || 0) * 100)}%)`;
      ctx.fillRect(rx, Math.max(0, ry - 20), Math.min(w - rx, ctx.measureText(label).width + 14), 20);
      ctx.fillStyle = "#ffffff";
      ctx.font = "12px Inter, sans-serif";
      ctx.fillText(label, rx + 6, Math.max(14, ry - 6));
    });

    placeholderEl.hidden = true;
    videoEl.hidden = true;
    canvasEl.hidden = false;
    root.querySelector("#ss-retake").disabled = false;
  };

  const renderQueues = () => {
    const batchCountEl = root.querySelector("#ss-batch-count");
    const batchListEl = root.querySelector("#ss-batch-list");
    const saveBatchBtn = root.querySelector("#ss-save-batch");
    batchCountEl.textContent = String(batchScanQueue.length);
    saveBatchBtn.disabled = batchScanQueue.length === 0;
    batchListEl.innerHTML = batchScanQueue.length
      ? `<div class="list-stack">${batchScanQueue
          .map(
            (item, idx) => `
          <div class="suggestion-row">
            <div>
              <div style="font-weight:700">${esc(item.product_name)} (${esc(item.unit)})</div>
              <div style="font-size:12px;color:var(--muted)">Qty: ${esc(item.quantity)} · Sell: ₹${esc(item.selling_price)} ${item.barcode ? `· Barcode: ${esc(item.barcode)}` : ""}</div>
            </div>
            <button type="button" class="btn secondary sm ss-rm-batch" data-idx="${idx}">Remove</button>
          </div>`
          )
          .join("")}</div>`
      : `No items queued yet. Use "Add to Batch List" for fast shelf scanning.`;

    root.querySelectorAll(".ss-rm-batch").forEach((btn) =>
      btn.addEventListener("click", () => {
        batchScanQueue.splice(Number(btn.dataset.idx), 1);
        renderQueues();
      })
    );

    const offCountEl = root.querySelector("#ss-offline-count");
    const offListEl = root.querySelector("#ss-offline-list");
    const retryBtn = root.querySelector("#ss-retry-offline");
    offCountEl.textContent = String(offlinePendingQueue.length);
    retryBtn.disabled = offlinePendingQueue.length === 0;
    offListEl.innerHTML = offlinePendingQueue.length
      ? `<div class="list-stack">${offlinePendingQueue
          .map(
            (item) => `
          <div class="suggestion-row orange">
            <div>
              <div style="font-weight:700">${esc(item.product_name)}</div>
              <div style="font-size:12px;color:var(--muted)">Waiting to sync · Qty ${esc(item.quantity)} ${esc(item.unit)}</div>
            </div>
            <span class="pill orange">Pending</span>
          </div>`
          )
          .join("")}</div>`
      : `All scanned items are synced. Any scan captured offline will wait here safely until connection returns.`;
  };

  const applyAnalysisToForm = async (res) => {
    lastAnalysis = res;
    const tierPill = root.querySelector("#ss-tier-pill");
    const guidance = root.querySelector("#ss-guidance-box");
    const dupCard = root.querySelector("#ss-duplicate-card");
    const cluesRow = root.querySelector("#ss-clues-row");
    const multiWrap = root.querySelector("#ss-multi-wrap");
    const fbBox = root.querySelector("#ss-feedback-box");

    const td = res.tier_display || { label: res.confidence_tier, tone: "grey", guidance: "" };
    tierPill.className = `pill ${td.tone || "grey"}`;
    tierPill.textContent = td.label || res.confidence_tier;
    const warnNotes = (res.image_info?.warnings || []).join(" ");
    guidance.textContent = [td.guidance, warnNotes].filter(Boolean).join(" ");
    guidance.className = td.tone === "red" ? "notice warn" : "notice";

    const detections = res.vision?.detections || [];
    if (detections.length > 1) {
      multiWrap.hidden = false;
      multiWrap.innerHTML = `
        <div style="font-size:12.5px;font-weight:600;margin-bottom:6px">Detected ${detections.length} items in photo — choose one:</div>
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          ${detections
            .map(
              (det, idx) => `<button type="button" class="btn sm ${idx === selectedDetectionIdx ? "" : "secondary"} ss-det-pick" data-idx="${idx}">#${idx + 1} ${esc(det.category || det.label)} (${Math.round((det.confidence || 0) * 100)}%)</button>`
            )
            .join("")}
        </div>
      `;
      multiWrap.querySelectorAll(".ss-det-pick").forEach((btn) =>
        btn.addEventListener("click", () => {
          selectedDetectionIdx = Number(btn.dataset.idx);
          const det = detections[selectedDetectionIdx];
          if (det?.category) {
            const catEl = root.querySelector("#ss-f-category");
            const normCat = det.category.replace(/\s+/g, "_").toLowerCase();
            if ([...catEl.options].some((o) => o.value === normCat)) catEl.value = normCat;
          }
          if (lastBlob) drawPreviewWithBoxes(lastBlob, detections);
          applyAnalysisToForm(lastAnalysis);
        })
      );
    } else {
      multiWrap.hidden = true;
      multiWrap.innerHTML = "";
    }

    if (lastBlob) {
      await drawPreviewWithBoxes(lastBlob, detections);
    }

    const clues = res.extracted?.extracted_summary || [];
    if (clues.length) {
      cluesRow.hidden = false;
      cluesRow.innerHTML = clues.map((c) => `<span class="pill blue">${esc(c)}</span>`).join("");
    } else {
      cluesRow.hidden = true;
      cluesRow.innerHTML = "";
    }

    if (res.duplicate_found && res.existing_product) {
      const ep = res.existing_product;
      dupCard.hidden = false;
      dupCard.innerHTML = `
        <div>
          <div style="font-weight:700;color:var(--green-dark)">Already in Your Inventory</div>
          <div style="font-size:12.5px;color:var(--text);margin-top:2px">
            <strong>${esc(ep.product_name)}</strong> · Available: <span class="num">${esc(formatQty(ep.available_stock, ep.unit))}</span> · Price: <span class="num">${esc(formatINR(ep.selling_price, { isPaise: false, decimals: 0 }))}</span>
          </div>
        </div>
        <button type="button" class="btn sm" id="ss-quick-add-existing">Add +1 ${esc(ep.unit)} Now</button>
      `;
      root.querySelector("#ss-f-existing-id").value = String(ep.shop_product_id);
      root.querySelector("#ss-save-btn").textContent = "Add Stock to Existing Product";
      root.querySelector("#ss-quick-add-existing")?.addEventListener("click", async () => {
        const qty = Number(root.querySelector("#ss-f-qty").value || 1) || 1;
        await submitConfirm("add_to_existing", qty);
      });
    } else {
      dupCard.hidden = true;
      dupCard.innerHTML = "";
      root.querySelector("#ss-f-existing-id").value = "";
      root.querySelector("#ss-save-btn").textContent = "Confirm & Save to Inventory";
    }

    const sp = res.suggested_product || {};
    root.querySelector("#ss-f-name").value = sp.product_name || "";
    const catSelect = root.querySelector("#ss-f-category");
    const catVal = (sp.category || "general").toLowerCase().replace(/\s+/g, "_");
    catSelect.value = [...catSelect.options].some((o) => o.value === catVal) ? catVal : "general";
    root.querySelector("#ss-f-brand").value = sp.brand || "";
    root.querySelector("#ss-f-variant").value = sp.variant || "";
    root.querySelector("#ss-f-size").value = sp.package_size ?? "";
    const unitSelect = root.querySelector("#ss-f-unit");
    unitSelect.value = [...unitSelect.options].some((o) => o.value === (sp.unit || "packet")) ? (sp.unit || "packet") : "packet";
    root.querySelector("#ss-f-barcode").value = sp.barcode || root.querySelector("#ss-input-barcode").value || "";
    if (sp.purchase_price !== null && sp.purchase_price !== undefined) root.querySelector("#ss-f-cost").value = sp.purchase_price;
    if (sp.selling_price !== null && sp.selling_price !== undefined) root.querySelector("#ss-f-price").value = sp.selling_price;
    if (sp.reorder_point !== null && sp.reorder_point !== undefined) root.querySelector("#ss-f-min").value = sp.reorder_point;
    if (sp.expiry_date) root.querySelector("#ss-f-expiry").value = sp.expiry_date;

    const spokenText = (res.spoken_summary && res.spoken_summary[voiceLang]) || res.spoken_summary?.en || "";
    root.querySelector("#ss-spoken-caption").textContent = spokenText;

    fbBox.hidden = false;
  };

  const runAnalyze = async () => {
    const busy = root.querySelector("#ss-analyze-busy");
    const btn = root.querySelector("#ss-analyze-btn");
    const barcodeVal = root.querySelector("#ss-input-barcode").value.trim();
    const ocrVal = root.querySelector("#ss-input-ocr").value.trim();
    if (!lastBlob && !barcodeVal && !ocrVal) {
      showCamMsg("Please capture a photo, upload an image, or enter a barcode/label clue first.", "error");
      return;
    }
    busy.hidden = false;
    btn.disabled = true;
    try {
      const fd = new FormData();
      if (lastBlob) {
        fd.append("file", lastBlob, lastBlob.name || "smartscan.png");
      }
      if (barcodeVal) fd.append("barcode", barcodeVal);
      if (ocrVal) fd.append("ocr_text_hint", ocrVal);
      const res = await apiFetch(`/shops/${shopId}/kirana/smartscan/analyze`, {
        method: "POST",
        body: fd,
      });
      camMsg.hidden = true;
      selectedDetectionIdx = 0;
      await applyAnalysisToForm(res);
    } catch (err) {
      showCamMsg(err.message || "Could not inspect product image.", "error");
    } finally {
      busy.hidden = true;
      btn.disabled = false;
    }
  };

  const collectFormPayload = (overrideMode = null, overrideQty = null) => {
    const existingIdRaw = root.querySelector("#ss-f-existing-id").value.trim();
    const qty = overrideQty !== null ? Number(overrideQty) : Number(root.querySelector("#ss-f-qty").value || 0);
    return {
      mode: overrideMode || (existingIdRaw ? "add_to_existing" : "auto"),
      existing_shop_product_id: existingIdRaw ? Number(existingIdRaw) : null,
      product_name: root.querySelector("#ss-f-name").value.trim(),
      category: root.querySelector("#ss-f-category").value || "general",
      brand: root.querySelector("#ss-f-brand").value.trim() || null,
      variant: root.querySelector("#ss-f-variant").value.trim() || null,
      package_size: root.querySelector("#ss-f-size").value ? Number(root.querySelector("#ss-f-size").value) : null,
      package_unit: root.querySelector("#ss-f-size").value ? root.querySelector("#ss-f-unit").value : null,
      unit: root.querySelector("#ss-f-unit").value || "packet",
      barcode: root.querySelector("#ss-f-barcode").value.trim() || null,
      purchase_price: Number(root.querySelector("#ss-f-cost").value || 0),
      selling_price: Number(root.querySelector("#ss-f-price").value || 0),
      quantity: qty,
      reorder_point: Number(root.querySelector("#ss-f-min").value || 5),
      expiry_date: root.querySelector("#ss-f-expiry").value || null,
      idempotency_key: `ss-${shopId}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
    };
  };

  const submitConfirm = async (overrideMode = null, overrideQty = null) => {
    const msgEl = root.querySelector("#ss-confirm-msg");
    msgEl.hidden = true;
    const payload = collectFormPayload(overrideMode, overrideQty);
    if (!payload.product_name && !payload.existing_shop_product_id) {
      msgEl.textContent = "Please enter the Product Name before saving.";
      msgEl.hidden = false;
      return;
    }
    const saveBtn = root.querySelector("#ss-save-btn");
    saveBtn.disabled = true;
    try {
      const saved = await apiFetch(`/shops/${shopId}/kirana/smartscan/confirm`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      const warn = saved.expiry_warning ? ` (${saved.expiry_warning})` : "";
      showToast(`${saved.product_name} ${saved.action === "updated_existing" ? "stock updated" : "added to My Inventory"}${warn}`);
      onAfterAction?.();
      // Reset for quick next scan
      root.querySelector("#ss-f-existing-id").value = String(saved.shop_product_id);
    } catch (err) {
      if (navigator.onLine === false || /failed to fetch|network/i.test(String(err.message || ""))) {
        offlinePendingQueue.push(payload);
        renderQueues();
        showToast("Connection unavailable — saved to Offline Pending Queue.");
      } else {
        msgEl.textContent = err.message || "Could not save scanned product.";
        msgEl.hidden = false;
      }
    } finally {
      saveBtn.disabled = false;
    }
  };

  // Camera buttons
  const startCamera = async () => {
    camMsg.hidden = true;
    if (!navigator.mediaDevices?.getUserMedia) {
      showCamMsg("Live camera access is unavailable in this browser. Use Upload Photo or type barcode/label below.", "error");
      return;
    }
    stopCamera();
    try {
      activeStream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: facingMode }, width: { ideal: 1280 }, height: { ideal: 720 } },
        audio: false,
      });
      videoEl.srcObject = activeStream;
      videoEl.hidden = false;
      canvasEl.hidden = true;
      placeholderEl.hidden = true;
      root.querySelector("#ss-stop-cam").disabled = false;
      root.querySelector("#ss-capture-cam").disabled = false;
      root.querySelector("#ss-switch-cam").disabled = false;
    } catch {
      showCamMsg("Camera permission was denied or no camera was detected. Please use Upload Photo instead.", "error");
    }
  };

  root.querySelector("#ss-start-cam").addEventListener("click", startCamera);
  root.querySelector("#ss-stop-cam").addEventListener("click", stopCamera);
  root.querySelector("#ss-switch-cam").addEventListener("click", () => {
    facingMode = facingMode === "environment" ? "user" : "environment";
    startCamera();
  });
  root.querySelector("#ss-capture-cam").addEventListener("click", async () => {
    if (!videoEl.videoWidth || !videoEl.videoHeight) return;
    const off = document.createElement("canvas");
    off.width = videoEl.videoWidth;
    off.height = videoEl.videoHeight;
    off.getContext("2d").drawImage(videoEl, 0, 0);
    const liveBarcode = await tryDetectBrowserBarcode(off);
    if (liveBarcode) root.querySelector("#ss-input-barcode").value = liveBarcode;
    off.toBlob(async (blob) => {
      if (!blob) return;
      lastBlob = blob;
      stopCamera();
      await drawPreviewWithBoxes(blob, []);
      await runAnalyze();
    }, "image/png");
  });

  root.querySelector("#ss-file-input").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    stopCamera();
    lastBlob = file;
    await drawPreviewWithBoxes(file, []);
    const imgEl = new Image();
    imgEl.onload = async () => {
      const bc = await tryDetectBrowserBarcode(imgEl);
      if (bc) root.querySelector("#ss-input-barcode").value = bc;
      await runAnalyze();
    };
    imgEl.src = lastPreviewUrl;
  });

  root.querySelector("#ss-retake").addEventListener("click", () => {
    lastBlob = null;
    canvasEl.hidden = true;
    placeholderEl.hidden = false;
    root.querySelector("#ss-retake").disabled = true;
    root.querySelector("#ss-file-input").value = "";
  });

  root.querySelector("#ss-scan-another").addEventListener("click", () => {
    stopCamera();
    lastBlob = null;
    lastAnalysis = null;
    canvasEl.hidden = true;
    placeholderEl.hidden = false;
    root.querySelector("#ss-input-barcode").value = "";
    root.querySelector("#ss-input-ocr").value = "";
    root.querySelector("#ss-confirm-form").reset();
    root.querySelector("#ss-f-qty").value = "1";
    root.querySelector("#ss-f-existing-id").value = "";
    root.querySelector("#ss-duplicate-card").hidden = true;
    root.querySelector("#ss-clues-row").hidden = true;
    root.querySelector("#ss-feedback-box").hidden = true;
    root.querySelector("#ss-tier-pill").className = "pill grey";
    root.querySelector("#ss-tier-pill").textContent = "Waiting for Scan";
    root.querySelector("#ss-save-btn").textContent = "Confirm & Save to Inventory";
  });

  root.querySelector("#ss-analyze-btn").addEventListener("click", runAnalyze);
  root.querySelector("#ss-back-inv").addEventListener("click", () => {
    stopCamera();
    onNavigate("inventory");
  });

  root.querySelector("#ss-confirm-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    await submitConfirm();
  });

  root.querySelector("#ss-add-batch-btn").addEventListener("click", () => {
    const payload = collectFormPayload();
    if (!payload.product_name) {
      showToast("Enter a Product Name first.");
      return;
    }
    const duplicateInBatch = batchScanQueue.find(
      (x) =>
        (payload.barcode && x.barcode && x.barcode === payload.barcode) ||
        x.product_name.toLowerCase() === payload.product_name.toLowerCase()
    );
    if (duplicateInBatch) {
      duplicateInBatch.quantity = Number(duplicateInBatch.quantity || 0) + Number(payload.quantity || 0);
      showToast(`Merged into existing batch row for ${duplicateInBatch.product_name}.`);
    } else {
      batchScanQueue.push(payload);
      showToast(`${payload.product_name} added to Batch Scan Queue.`);
    }
    renderQueues();
  });

  root.querySelector("#ss-clear-batch").addEventListener("click", () => {
    batchScanQueue.length = 0;
    renderQueues();
  });

  root.querySelector("#ss-save-batch").addEventListener("click", async () => {
    if (!batchScanQueue.length) return;
    const btn = root.querySelector("#ss-save-batch");
    btn.disabled = true;
    let savedCount = 0;
    const remaining = [];
    for (const item of batchScanQueue) {
      try {
        await apiFetch(`/shops/${shopId}/kirana/smartscan/confirm`, {
          method: "POST",
          body: JSON.stringify(item),
        });
        savedCount += 1;
      } catch {
        remaining.push(item);
      }
    }
    batchScanQueue.length = 0;
    remaining.forEach((item) => batchScanQueue.push(item));
    renderQueues();
    onAfterAction?.();
    showToast(`Saved ${savedCount} batch item(s).${remaining.length ? ` ${remaining.length} failed.` : ""}`);
  });

  root.querySelector("#ss-retry-offline").addEventListener("click", async () => {
    const retry = [...offlinePendingQueue];
    offlinePendingQueue.length = 0;
    let synced = 0;
    for (const item of retry) {
      try {
        await apiFetch(`/shops/${shopId}/kirana/smartscan/confirm`, {
          method: "POST",
          body: JSON.stringify(item),
        });
        synced += 1;
      } catch {
        offlinePendingQueue.push(item);
      }
    }
    renderQueues();
    onAfterAction?.();
    showToast(`Synced ${synced} offline scan(s).`);
  });

  // Read Aloud Web Speech API
  const updateCaptionAndSpeak = (speakNow = false) => {
    const fallbackEn = root.querySelector("#ss-f-name").value.trim()
      ? `Product ${root.querySelector("#ss-f-name").value.trim()}, quantity ${root.querySelector("#ss-f-qty").value}, selling price ${root.querySelector("#ss-f-price").value} rupees.`
      : "No product scanned yet. Capture or upload a photo to begin.";
    const caption =
      (lastAnalysis?.spoken_summary && lastAnalysis.spoken_summary[voiceLang]) ||
      lastAnalysis?.spoken_summary?.en ||
      fallbackEn;
    root.querySelector("#ss-spoken-caption").textContent = caption;
    if (speakNow && "speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
        const utter = new SpeechSynthesisUtterance(caption);
        utter.lang = voiceLang === "hi" ? "hi-IN" : "en-IN";
        window.speechSynthesis.speak(utter);
      } catch {}
    }
  };

  root.querySelector("#ss-voice-lang").addEventListener("change", (e) => {
    voiceLang = e.target.value;
    updateCaptionAndSpeak(false);
  });
  root.querySelector("#ss-speak-btn").addEventListener("click", () => updateCaptionAndSpeak(true));
  root.querySelector("#ss-stop-speak-btn").addEventListener("click", () => {
    if ("speechSynthesis" in window) {
      try { window.speechSynthesis.cancel(); } catch {}
    }
  });

  const sendFeedback = async (isCorrect) => {
    try {
      await apiFetch(`/shops/${shopId}/kirana/smartscan/feedback`, {
        method: "POST",
        body: JSON.stringify({
          barcode: root.querySelector("#ss-f-barcode").value.trim() || null,
          ocr_text_snippet: (lastAnalysis?.extracted?.raw_text || root.querySelector("#ss-input-ocr").value || "").slice(0, 280),
          suggested_category: lastAnalysis?.suggested_product?.category || null,
          suggested_brand: lastAnalysis?.suggested_product?.brand || null,
          suggested_product: lastAnalysis?.suggested_product?.product_name || null,
          corrected_category: root.querySelector("#ss-f-category").value || null,
          corrected_brand: root.querySelector("#ss-f-brand").value.trim() || null,
          corrected_product: root.querySelector("#ss-f-name").value.trim() || null,
          is_correct: isCorrect,
          confidence_tier: lastAnalysis?.confidence_tier || "LOW",
          detection_method: lastAnalysis?.detection_method || "manual_input_required",
        }),
      });
      showToast("Thank you! Feedback saved.");
      root.querySelector("#ss-feedback-box").hidden = true;
    } catch (err) {
      showToast(err.message || "Could not save feedback.");
    }
  };

  root.querySelector("#ss-fb-yes").addEventListener("click", () => sendFeedback(true));
  root.querySelector("#ss-fb-no").addEventListener("click", () => sendFeedback(false));

  renderQueues();
  return () => stopCamera();
}

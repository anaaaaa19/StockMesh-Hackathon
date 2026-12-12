import {
  renderWorkflowStepper,
  updateWorkflowStepper,
  renderHorizontalCarousel,
  wireCarousels,
  pushRecentScan,
  getRecentScans,
} from "./kirana_ui.js?v=20261213-25";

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
  let lastThumbDataUrl = null;
  let lastAnalysis = null;
  let selectedDetectionIdx = 0;
  let voiceLang = "en";
  let runtimeStatus = null;
  let cameraUnavailable = false;
  let isSaving = false;

  const setScanState = (label, tone = "grey") => {
    const pill = root.querySelector("#ss-tier-pill");
    if (pill) {
      pill.className = `pill ${tone}`;
      pill.textContent = label;
    }
    const stepperEl = root.querySelector("#ss-stepper");
    if (stepperEl) {
      let stepIdx = 0;
      if (label === "Image Captured") stepIdx = 1;
      else if (label === "Identifying Product") stepIdx = 1;
      else if (label === "Details Ready" || label === "Confirmation Required" || label === "Identification Failed") stepIdx = 2;
      else if (label === "Saved Successfully") stepIdx = 4;
      updateWorkflowStepper(stepperEl, stepIdx);
    }
  };

  const stopCamera = () => {
    if (activeStream) {
      activeStream.getTracks().forEach((t) => {
        try { t.stop(); } catch {}
      });
      activeStream = null;
    }
    const video = root.querySelector("#ss-video");
    const stage = root.querySelector("#ss-stage");
    const liveBadge = root.querySelector("#ss-live-badge");
    if (video) {
      video.srcObject = null;
      video.hidden = true;
    }
    stage?.classList.remove("is-live");
    if (liveBadge) liveBadge.hidden = true;
    const camEmpty = root.querySelector("#ss-cam-placeholder");
    if (camEmpty && root.querySelector("#ss-preview-canvas")?.hidden) {
      camEmpty.hidden = false;
    }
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

  const scannerReady = Boolean(runtimeStatus?.visual_ai_available);
  const scannerBadgeText = scannerReady
    ? "Scanner Ready"
    : (runtimeStatus ? "Barcode & Label Entry Ready" : "Checking Scanner Status...");
  const scannerTooltip = scannerReady
    ? `Camera recognition active (${runtimeStatus.vision_runtime?.classifier?.num_classes || 0} categories), label reading, and barcode scanning ready.`
    : (runtimeStatus?.vision_runtime?.message
      ? String(runtimeStatus.vision_runtime.message).replace(/\bVisual AI\b/gi, "Product Recognition")
      : "Barcode scanning and manual entry remain available.");

  root.innerHTML = `
    <header class="ss-header">
      <div>
        <div class="ss-title-row">
          <h1>SmartScan</h1>
          <span class="ss-status-pill ${scannerReady ? "" : "warn"}" id="ss-runtime-note" title="${esc(scannerTooltip)}">
            <span class="ss-status-dot" aria-hidden="true"></span>
            <span>${esc(scannerBadgeText)}</span>
          </span>
        </div>
        <div class="ss-subtitle">Scan, identify and register products directly into your inventory.</div>
      </div>
      <div class="header-actions">
        <button type="button" class="btn secondary ss-btn-glass" id="ss-back-inv">Back to My Inventory</button>
        <button type="button" class="btn secondary ss-btn-glass" id="ss-scan-another">Scan Another Product</button>
      </div>
    </header>

    ${renderWorkflowStepper(["Capture", "Identify", "Review", "Save"], 0, "ss-stepper")}

    <div class="ss-workspace-grid">
      <!-- LEFT COLUMN (56%): PRODUCT SCANNING WORKSPACE -->
      <section class="ss-card" aria-label="Product scanning workspace">
        <div class="ss-card-head">
          <div>
            <div class="ss-card-title">Product Scanning Workspace</div>
            <div class="ss-card-sub">Capture a live photo or upload packaging to auto-fill details.</div>
          </div>
        </div>

        <div id="ss-cam-msg" class="notice" hidden style="margin-bottom:10px"></div>

        <div class="smartscan-stage" id="ss-stage">
          <div id="ss-live-badge" class="ss-live-badge" hidden>
            <span class="ss-live-dot" aria-hidden="true"></span>
            <span>LIVE CAMERA</span>
          </div>
          <div class="ss-scan-frame" aria-hidden="true">
            <span class="ss-scan-beam"></span>
            <span class="ss-scan-corner tl"></span>
            <span class="ss-scan-corner tr"></span>
            <span class="ss-scan-corner bl"></span>
            <span class="ss-scan-corner br"></span>
          </div>
          <div id="ss-cam-placeholder" class="smartscan-placeholder">
            <div class="ss-placeholder-icon" aria-hidden="true">
              <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"/>
                <circle cx="12" cy="13" r="4"/>
              </svg>
            </div>
            <div style="font-weight:700;font-size:15.5px;color:#263D20">Ready to scan your product</div>
            <div style="font-size:13px;color:#727969;max-width:340px">
              Position the product packaging inside the frame or upload an image.
            </div>
          </div>
          <video id="ss-video" autoplay playsinline muted hidden></video>
          <canvas id="ss-preview-canvas" hidden></canvas>
        </div>

        <div class="smartscan-cam-actions">
          <button type="button" class="btn ss-btn-primary" id="ss-start-cam">Start Camera</button>
          <button type="button" class="btn ss-btn-primary" id="ss-capture-cam" disabled>Capture Photo</button>
          <button type="button" class="btn secondary ss-btn-glass" id="ss-switch-cam" disabled>Switch Camera</button>
          <button type="button" class="btn secondary ss-btn-glass" id="ss-stop-cam" disabled>Stop Camera</button>
          <label class="btn secondary ss-btn-glass" id="ss-upload-label" for="ss-file-input" style="cursor:pointer">Upload Photo</label>
          <input id="ss-file-input" type="file" accept="image/png,image/jpeg,image/webp" hidden />
          <button type="button" class="btn secondary ss-btn-glass" id="ss-retake" disabled>Retake</button>
        </div>

        <div class="ss-alt-box">
          <div class="ss-alt-title">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 5v14"/><path d="M8 5v14"/><path d="M12 5v14"/><path d="M17 5v14"/><path d="M21 5v14"/></svg>
            <span>Alternative Product Identification</span>
          </div>
          <div class="form-row-2">
            <label class="field">
              <span class="ss-field-icon-label">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 8v8M11 8v8M15 8v8M18 8v8"/></svg>
                Barcode (auto-detected or typed)
              </span>
              <input id="ss-input-barcode" type="text" placeholder="e.g., 8901063152106" maxlength="64" />
            </label>
            <label class="field">
              <span class="ss-field-icon-label">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/></svg>
                Packaging Text Clues (optional)
              </span>
              <input id="ss-input-ocr" type="text" placeholder="e.g., Parle-G Gold Biscuits 250g MRP Rs. 25" maxlength="400" />
            </label>
          </div>
          <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center">
            <button type="button" class="btn ss-btn-primary" id="ss-analyze-btn">Identify Product Details</button>
            <span id="ss-analyze-busy" style="font-size:12.5px;color:#727969" hidden>Inspecting packaging &amp; matching catalog...</span>
          </div>
        </div>
      </section>

      <!-- RIGHT COLUMN (44%): PRODUCT REVIEW AND CONFIRMATION -->
      <section class="ss-card" aria-label="Product review and confirmation">
        <div class="ss-card-head">
          <div>
            <div class="ss-card-title">Review &amp; Confirm</div>
            <div class="ss-card-sub">Verify the identified product information before adding it to your inventory.</div>
          </div>
          <span id="ss-tier-pill" class="pill grey">Waiting for Scan</span>
        </div>

        <div id="ss-result-card" class="ss-result-card" hidden></div>
        <div id="ss-multi-wrap" hidden style="margin-bottom:10px"></div>
        <div id="ss-guidance-box" class="notice" style="margin-bottom:10px">
          Capture a photo, upload an image, or enter a barcode/label clue to inspect product details. You can also enter details manually anytime.
        </div>
        <div id="ss-duplicate-card" class="smartscan-dup-card" hidden></div>
        <div id="ss-clues-row" style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px" hidden></div>

        <form id="ss-confirm-form" class="form-stack">
          <div id="ss-confirm-msg" class="notice error" hidden></div>
          <div id="ss-confirm-success" class="notice" hidden></div>
          <input id="ss-f-existing-id" type="hidden" />

          <div class="ss-form-group">
            <div class="ss-group-title">Product Information</div>
            <label class="field">
              <span>Product Name *</span>
              <input id="ss-f-name" type="text" placeholder="e.g., Parle-G Biscuits" required maxlength="200" style="font-weight:700;font-size:14.5px" />
            </label>
            <div class="form-row-2">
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
                  <option value="produce">Fresh Produce &amp; Vegetables</option>
                  <option value="general" selected>General Kirana</option>
                </select>
              </label>
              <label class="field">
                <span>Brand (Verify if unconfirmed)</span>
                <input id="ss-f-brand" type="text" placeholder="Not confirmed — enter brand or Unbranded" maxlength="80" />
              </label>
            </div>
            <div class="form-row-2">
              <label class="field">
                <span>Variant / Pack Detail</span>
                <input id="ss-f-variant" type="text" placeholder="Not confirmed — e.g., Gold, Masala, Full Cream" maxlength="80" />
              </label>
              <label class="field">
                <span>Barcode</span>
                <input id="ss-f-barcode" type="text" placeholder="Optional barcode" maxlength="64" />
              </label>
            </div>
            <div class="form-row-2">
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
            </div>
          </div>

          <div class="ss-form-group">
            <div class="ss-group-title">Pricing &amp; Stock Details</div>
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
                <input id="ss-f-qty" type="number" step="0.5" min="0.01" value="1" required />
              </label>
            </div>
            <div class="form-row-2">
              <label class="field">
                <span>Minimum Stock to Keep</span>
                <input id="ss-f-min" type="number" step="1" min="0" value="5" />
              </label>
              <label class="field">
                <span>Expiry Date (optional)</span>
                <input id="ss-f-expiry" type="date" />
              </label>
            </div>
          </div>

          <div class="ss-confirm-actions">
            <button type="submit" class="btn ss-btn-primary" id="ss-save-btn">Confirm &amp; Save to Inventory</button>
            <button type="button" class="btn soft-green ss-btn-glass" id="ss-add-batch-btn">Add to Batch List</button>
          </div>
        </form>

        <details class="ss-voice-details" id="ss-voice-box">
          <summary class="ss-voice-summary">
            <span class="ss-voice-left">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/></svg>
              <span>Voice Assistant</span>
            </span>
            <span style="display:inline-flex;gap:6px;align-items:center" onclick="event.stopPropagation()">
              <button type="button" class="btn secondary sm ss-btn-glass" id="ss-speak-btn">Read Aloud</button>
              <button type="button" class="btn secondary sm ss-btn-glass" id="ss-stop-speak-btn">Stop</button>
            </span>
          </summary>
          <div style="margin-top:10px;padding-top:10px;border-top:1px solid #DCE1D3;display:grid;gap:8px">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
              <span style="font-size:12px;color:#727969;font-weight:600">Language</span>
              <select id="ss-voice-lang" style="width:auto;padding:4px 10px;font-size:12.5px">
                <option value="en">English (IN)</option>
                <option value="hi">Hindi</option>
              </select>
            </div>
            <div id="ss-spoken-caption" style="font-size:12.5px;color:#293326">
              Capture or inspect a product to generate a spoken summary.
            </div>
          </div>
        </details>

        <div id="ss-feedback-box" hidden style="margin-top:10px;padding-top:10px;border-top:1px solid #DCE1D3;display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <span style="font-size:12.5px;color:#727969">Was this identification accurate?</span>
          <div style="display:flex;gap:6px">
            <button type="button" class="btn secondary sm ss-btn-glass" id="ss-fb-yes">Yes, Accurate</button>
            <button type="button" class="btn secondary sm ss-btn-glass" id="ss-fb-no">Needs Correction</button>
          </div>
        </div>
      </section>
    </div>

    <!-- BOTTOM QUEUE CARDS -->
    <div class="ss-queue-grid">
      <section class="ss-card" aria-label="Batch Scan Queue">
        <div class="ss-card-head">
          <div>
            <div class="ss-card-title">Batch Scan Queue (<span id="ss-batch-count">0</span>)</div>
            <div class="ss-card-sub">Stage multiple scanned items and register them together.</div>
          </div>
          <div style="display:flex;gap:6px">
            <button type="button" class="btn secondary sm ss-btn-glass" id="ss-clear-batch">Clear</button>
            <button type="button" class="btn sm ss-btn-primary" id="ss-save-batch" disabled>Save All to Inventory</button>
          </div>
        </div>
        <div id="ss-batch-list"></div>
      </section>

      <section class="ss-card" aria-label="Offline Pending Queue">
        <div class="ss-card-head">
          <div>
            <div class="ss-card-title">Offline Pending Queue (<span id="ss-offline-count">0</span>)</div>
            <div class="ss-card-sub" id="ss-offline-sync-label">All changes synchronised</div>
          </div>
          <button type="button" class="btn soft-green sm ss-btn-glass" id="ss-retry-offline" disabled>Retry Pending Saves</button>
        </div>
        <div id="ss-offline-list"></div>
      </section>
    </div>

    <div id="ss-recent-carousel-host"></div>
  `;

  const videoEl = root.querySelector("#ss-video");
  const canvasEl = root.querySelector("#ss-preview-canvas");
  const stageEl = root.querySelector("#ss-stage");
  const liveBadgeEl = root.querySelector("#ss-live-badge");
  const camMsg = root.querySelector("#ss-cam-msg");
  const placeholderEl = root.querySelector("#ss-cam-placeholder");
  const uploadLabelEl = root.querySelector("#ss-upload-label");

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
    const maxW = 600;
    const scale = Math.min(1, maxW / Math.max(1, img.width));
    const w = Math.max(160, Math.round(img.width * scale));
    const h = Math.max(120, Math.round(img.height * scale));
    canvasEl.width = w;
    canvasEl.height = h;
    const ctx = canvasEl.getContext("2d");
    ctx.drawImage(img, 0, 0, w, h);

    // Generate compact thumbnail data URL for result summary & batch queue before drawing overlay boxes
    try {
      const tw = 96;
      const th = 96;
      const tCanvas = document.createElement("canvas");
      tCanvas.width = tw;
      tCanvas.height = th;
      const tCtx = tCanvas.getContext("2d");
      tCtx.drawImage(img, 0, 0, tw, th);
      lastThumbDataUrl = tCanvas.toDataURL("image/jpeg", 0.75);
    } catch {
      lastThumbDataUrl = null;
    }

    (detections || []).forEach((det, idx) => {
      const box = det.bbox_norm || [];
      if (box.length !== 4) return;
      const [x1, y1, x2, y2] = box;
      const rx = x1 * w;
      const ry = y1 * h;
      const rw = (x2 - x1) * w;
      const rh = (y2 - y1) * h;
      const isSelected = idx === selectedDetectionIdx;
      ctx.strokeStyle = isSelected ? "#263D20" : "#B88435";
      ctx.lineWidth = isSelected ? 3 : 2;
      ctx.strokeRect(rx, ry, rw, rh);
      ctx.fillStyle = isSelected ? "#263D20" : "#B88435";
      const conf = det.classification_confidence ?? det.confidence;
      const confStr = conf != null ? ` (${Math.round(conf * 100)}%)` : "";
      const label = `${det.display_label || det.category || det.label || "Item"}${confStr}`;
      ctx.font = "600 12px Nunito, sans-serif";
      ctx.fillRect(rx, Math.max(0, ry - 20), Math.min(w - rx, ctx.measureText(label).width + 14), 20);
      ctx.fillStyle = "#FAFAF5";
      ctx.fillText(label, rx + 6, Math.max(14, ry - 6));
    });

    placeholderEl.hidden = true;
    videoEl.hidden = true;
    stageEl?.classList.remove("is-live");
    if (liveBadgeEl) liveBadgeEl.hidden = true;
    canvasEl.hidden = false;
    root.querySelector("#ss-retake").disabled = false;
    if (uploadLabelEl) uploadLabelEl.textContent = "Upload Another";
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
          <div class="ss-queue-item">
            <div class="ss-queue-item-left">
              <div class="ss-queue-thumb">
                ${item._thumb ? `<img src="${esc(item._thumb)}" alt="${esc(item.product_name)}" />` : esc((item.product_name || "?").charAt(0).toUpperCase())}
              </div>
              <div style="min-width:0">
                <div style="font-weight:700;color:#263D20;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(item.product_name)}</div>
                <div style="font-size:12px;color:#727969">Qty: <span class="num">${esc(item.quantity)} ${esc(item.unit)}</span> · MRP: <span class="num">₹${esc(item.selling_price)}</span>${item.barcode ? ` · ${esc(item.barcode)}` : ""}</div>
              </div>
            </div>
            <button type="button" class="btn secondary sm ss-btn-glass ss-rm-batch" data-idx="${idx}">Remove</button>
          </div>`
          )
          .join("")}</div>`
      : `<div class="ss-empty-state"><div class="ss-empty-title">No products added yet</div><div class="ss-empty-sub">Add identified products to your batch for faster inventory registration.</div></div>`;

    root.querySelectorAll(".ss-rm-batch").forEach((btn) =>
      btn.addEventListener("click", () => {
        batchScanQueue.splice(Number(btn.dataset.idx), 1);
        renderQueues();
      })
    );

    const offCountEl = root.querySelector("#ss-offline-count");
    const offListEl = root.querySelector("#ss-offline-list");
    const offSyncLabel = root.querySelector("#ss-offline-sync-label");
    const retryBtn = root.querySelector("#ss-retry-offline");
    offCountEl.textContent = String(offlinePendingQueue.length);
    retryBtn.disabled = offlinePendingQueue.length === 0;
    if (offSyncLabel) {
      offSyncLabel.textContent = offlinePendingQueue.length
        ? `${offlinePendingQueue.length} item(s) waiting to sync`
        : "All changes synchronised";
    }
    offListEl.innerHTML = offlinePendingQueue.length
      ? `<div class="list-stack">${offlinePendingQueue
          .map(
            (item) => `
          <div class="ss-queue-item" style="background:#E9E2CF;border-color:#DACBA8">
            <div class="ss-queue-item-left">
              <div class="ss-queue-thumb">${item._thumb ? `<img src="${esc(item._thumb)}" alt="${esc(item.product_name)}" />` : "!"}</div>
              <div>
                <div style="font-weight:700;color:#263D20">${esc(item.product_name)}</div>
                <div style="font-size:12px;color:#727969">${esc(item._lastError || "Waiting for network")} · Qty ${esc(item.quantity)} ${esc(item.unit)}</div>
              </div>
            </div>
            <span class="pill orange">Needs Sync</span>
          </div>`
          )
          .join("")}</div>`
      : `<div class="ss-empty-state"><div class="ss-empty-title">You're all synced</div><div class="ss-empty-sub">Products captured offline will appear here when they are waiting to be synchronised.</div></div>`;

    const recentHost = root.querySelector("#ss-recent-carousel-host");
    if (recentHost) {
      const recent = getRecentScans();
      if (!recent.length) {
        recentHost.innerHTML = "";
      } else {
        recentHost.innerHTML = renderHorizontalCarousel({
          id: "ss-recent-carousel",
          title: "Recently Scanned",
          subtitle: "Products confirmed and saved during this session",
          compact: true,
          items: recent,
          renderItem: (it) => `
            <div class="sm-carousel-card">
              <div style="display:flex;align-items:center;gap:10px">
                ${
                  it.thumb
                    ? `<img class="sm-scan-thumb" src="${esc(it.thumb)}" alt="${esc(it.product_name)}" />`
                    : `<div class="sm-scan-thumb" style="display:grid;place-items:center;font-weight:800;color:#263D20">${esc(String(it.product_name || "P").charAt(0).toUpperCase())}</div>`
                }
                <div style="min-width:0">
                  <div style="font-weight:800;color:#263D20;font-size:13.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(it.product_name)}</div>
                  <div style="font-size:12px;color:#64734D">${esc((it.category || "general").replace(/_/g, " "))}</div>
                </div>
              </div>
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
                <span class="pill green">+${esc(it.quantity)} ${esc(it.unit)}</span>
                <span style="font-size:12px;font-weight:700;color:#263D20">${it.selling_price ? formatINR(it.selling_price) : ""}</span>
              </div>
            </div>`,
        });
        wireCarousels(recentHost);
      }
    }
  };

  const applyAnalysisToForm = async (res) => {
    lastAnalysis = res;
    const guidance = root.querySelector("#ss-guidance-box");
    const dupCard = root.querySelector("#ss-duplicate-card");
    const cluesRow = root.querySelector("#ss-clues-row");
    const multiWrap = root.querySelector("#ss-multi-wrap");
    const resultCard = root.querySelector("#ss-result-card");
    const fbBox = root.querySelector("#ss-feedback-box");

    const sp = res.suggested_product || {};
    const tier = String(res.confidence_tier || "").toUpperCase();
    const needsConfirm = tier === "LOW" || !sp.brand || !sp.product_name;
    setScanState(needsConfirm ? "Confirmation Required" : "Details Ready", needsConfirm ? "orange" : "green");

    const td = res.tier_display || { tone: "grey", guidance: "" };
    const warnNotes = (res.image_info?.warnings || []).join(" ");
    guidance.textContent = [td.guidance, warnNotes].filter(Boolean).join(" ") || "Review the fields below and confirm before saving.";
    guidance.className = td.tone === "red" ? "notice warn" : "notice";

    // Compact Recognition Result Experience Card
    const hasConfidence = typeof res.confidence_score === "number" && res.confidence_score > 0;
    const confPct = hasConfidence ? Math.round(res.confidence_score * 100) : null;
    const catLabel = (sp.category || "general").replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
    const resultStatusTag = sp.product_name && sp.brand ? "Detected" : (sp.category ? "Suggested" : "Needs Confirmation");
    const detectedPack = sp.package_size != null ? `${sp.package_size} ${sp.package_unit || sp.unit || ""}`.trim() : null;
    const detectedBarcode = res.barcode?.status === "Detected" && res.barcode?.value ? res.barcode.value : (sp.barcode || null);

    resultCard.hidden = false;
    resultCard.innerHTML = `
      <div class="ss-result-thumb">
        ${
          lastThumbDataUrl
            ? `<img src="${esc(lastThumbDataUrl)}" alt="Scanned product thumbnail" />`
            : `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg>`
        }
      </div>
      <div style="flex:1;min-width:0">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap">
          <strong style="font-size:14px;color:#263D20">${esc(sp.product_name || "Unconfirmed Product")}</strong>
          <div style="display:flex;gap:5px;align-items:center;flex-wrap:wrap">
            <span class="pill ${resultStatusTag === "Detected" ? "green" : "orange"}">${esc(resultStatusTag)}</span>
            ${confPct != null ? `<span class="pill green">${confPct}% confidence</span>` : ""}
          </div>
        </div>
        <div style="font-size:12px;color:#293326;margin-top:4px;display:flex;gap:10px;flex-wrap:wrap">
          <span>Category: <strong>${esc(catLabel)}</strong></span>
          <span>Brand: <strong>${esc(sp.brand || "Needs confirmation")}</strong></span>
          ${detectedPack ? `<span>Pack: <strong>${esc(detectedPack)}</strong></span>` : ""}
          ${detectedBarcode ? `<span>Barcode: <strong class="num">${esc(detectedBarcode)}</strong></span>` : ""}
        </div>
      </div>
    `;

    const detections = res.vision?.detections || [];
    if (detections.length > 1) {
      multiWrap.hidden = false;
      multiWrap.innerHTML = `
        <div style="font-size:12.5px;font-weight:600;margin-bottom:6px;color:#263D20">Detected ${detections.length} items in photo — choose one:</div>
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          ${detections
            .map((det, idx) => {
              const c = det.classification_confidence ?? det.confidence;
              const pctTxt = c != null ? ` (${Math.round(c * 100)}%)` : "";
              return `<button type="button" class="btn sm ${idx === selectedDetectionIdx ? "ss-btn-primary" : "secondary ss-btn-glass"} ss-det-pick" data-idx="${idx}">#${idx + 1} ${esc(det.display_label || det.category || det.label)}${pctTxt}</button>`;
            })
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

    const clues = [...(res.extracted?.extracted_summary || [])];
    if (res.barcode?.status === "Detected" && res.barcode?.value) {
      clues.unshift(`Barcode: ${res.barcode.value}`);
    } else {
      clues.push("Barcode: Unavailable");
    }
    const ocrLines = (res.ocr?.lines || []).slice(0, 4).map((l) => l.text);
    if (ocrLines.length) {
      clues.push(`Label Text: ${ocrLines.join(" | ")}`);
    }
    const topVisual = (res.vision?.top5_predictions || []).slice(0, 3).filter((p) => (p.confidence || 0) >= 0.15);
    const visualPills = topVisual.map(
      (p) => `<button type="button" class="pill green ss-cat-pick" data-cat="${esc(p.kirana_category)}" style="border:0;cursor:pointer" title="Use category ${esc(p.display_label)}">${esc(p.display_label)} (${Math.round((p.confidence || 0) * 100)}%)</button>`
    );
    if (clues.length || visualPills.length) {
      cluesRow.hidden = false;
      cluesRow.innerHTML = [
        ...visualPills,
        ...clues.map((c) => `<span class="pill blue">${esc(c)}</span>`),
      ].join("");
      cluesRow.querySelectorAll(".ss-cat-pick").forEach((btn) =>
        btn.addEventListener("click", () => {
          const catEl = root.querySelector("#ss-f-category");
          if ([...catEl.options].some((o) => o.value === btn.dataset.cat)) {
            catEl.value = btn.dataset.cat;
          }
        })
      );
    } else {
      cluesRow.hidden = true;
      cluesRow.innerHTML = "";
    }

    if (res.duplicate_found && res.existing_product) {
      const ep = res.existing_product;
      dupCard.hidden = false;
      dupCard.innerHTML = `
        <div>
          <div style="font-weight:700;color:#263D20">Already in Your Inventory</div>
          <div style="font-size:12.5px;color:#293326;margin-top:2px">
            <strong>${esc(ep.product_name)}</strong> · Available: <span class="num">${esc(formatQty(ep.available_stock, ep.unit))}</span> · Price: <span class="num">${esc(formatINR(ep.selling_price, { isPaise: false, decimals: 0 }))}</span>
          </div>
        </div>
        <button type="button" class="btn sm ss-btn-primary" id="ss-quick-add-existing">Add +1 ${esc(ep.unit)} Now</button>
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

    root.querySelector("#ss-f-name").value = sp.product_name || "";
    const catSelect = root.querySelector("#ss-f-category");
    const catVal = (sp.category || "general").toLowerCase().replace(/\s+/g, "_");
    catSelect.value = [...catSelect.options].some((o) => o.value === catVal) ? catVal : "general";
    root.querySelector("#ss-f-brand").value = sp.brand || "";
    root.querySelector("#ss-f-brand").placeholder = sp.brand_display || "Not confirmed — enter brand or Unbranded";
    root.querySelector("#ss-f-variant").value = sp.variant || "";
    root.querySelector("#ss-f-variant").placeholder = sp.variant_display || "Not confirmed — optional variant";
    root.querySelector("#ss-f-size").value = sp.package_size ?? "";
    const unitSelect = root.querySelector("#ss-f-unit");
    unitSelect.value = [...unitSelect.options].some((o) => o.value === (sp.unit || "packet")) ? (sp.unit || "packet") : "packet";
    root.querySelector("#ss-f-barcode").value = sp.barcode || root.querySelector("#ss-input-barcode").value || "";
    if (sp.purchase_price !== null && sp.purchase_price !== undefined) root.querySelector("#ss-f-cost").value = sp.purchase_price;
    if (sp.selling_price !== null && sp.selling_price !== undefined) root.querySelector("#ss-f-price").value = sp.selling_price;
    if (sp.reorder_point !== null && sp.reorder_point !== undefined) root.querySelector("#ss-f-min").value = sp.reorder_point;
    if (sp.expiry_date) root.querySelector("#ss-f-expiry").value = sp.expiry_date;

    const spokenText = (res.spoken_summary && res.spoken_summary[voiceLang]) || res.spoken_summary?.en || "";
    root.querySelector("#ss-spoken-caption").textContent = spokenText || "Ready for manual review.";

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
    setScanState("Identifying Product", "blue");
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
      setScanState("Identification Failed", "red");
      const guidance = root.querySelector("#ss-guidance-box");
      if (guidance) {
        guidance.className = "notice warn";
        guidance.textContent = `${err.message || "Could not inspect product automatically."} Your image is preserved — fill in details manually or retry identification.`;
      }
      showCamMsg(err.message || "Could not identify product details. You can still enter fields manually below.", "error");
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

  const stripClientFields = (item) => {
    const clean = { ...item };
    delete clean._thumb;
    delete clean._lastError;
    return clean;
  };

  const submitConfirm = async (overrideMode = null, overrideQty = null) => {
    if (isSaving) return;
    const msgEl = root.querySelector("#ss-confirm-msg");
    const okEl = root.querySelector("#ss-confirm-success");
    msgEl.hidden = true;
    okEl.hidden = true;
    const payload = collectFormPayload(overrideMode, overrideQty);
    if (!payload.product_name && !payload.existing_shop_product_id) {
      msgEl.textContent = "Please enter the Product Name before saving.";
      msgEl.hidden = false;
      return;
    }
    if (!Number.isFinite(payload.quantity) || payload.quantity <= 0) {
      msgEl.textContent = "Quantity to Add must be greater than zero.";
      msgEl.hidden = false;
      return;
    }
    if (payload.purchase_price < 0 || payload.selling_price < 0) {
      msgEl.textContent = "Prices cannot be negative.";
      msgEl.hidden = false;
      return;
    }
    isSaving = true;
    const saveBtn = root.querySelector("#ss-save-btn");
    saveBtn.disabled = true;
    try {
      const saved = await apiFetch(`/shops/${shopId}/kirana/smartscan/confirm`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      const warn = saved.expiry_warning ? ` (${saved.expiry_warning})` : "";
      const summaryTxt = `${saved.product_name} ${saved.action === "updated_existing" ? "stock updated" : "added to My Inventory"}${warn}.`;
      okEl.textContent = summaryTxt;
      okEl.hidden = false;
      setScanState("Saved Successfully", "green");
      pushRecentScan({
        product_name: saved.product_name || payload.product_name,
        category: payload.category,
        barcode: payload.barcode,
        quantity: payload.quantity,
        unit: payload.unit,
        selling_price: payload.selling_price,
        thumb: lastThumbDataUrl,
        action: saved.action,
      });
      renderQueues();
      showToast(summaryTxt);
      onAfterAction?.();
      root.querySelector("#ss-f-existing-id").value = String(saved.shop_product_id);
    } catch (err) {
      if (navigator.onLine === false || /failed to fetch|network/i.test(String(err.message || ""))) {
        offlinePendingQueue.push({ ...payload, _thumb: lastThumbDataUrl, _lastError: "Offline capture" });
        renderQueues();
        showToast("Connection unavailable — saved to Offline Pending Queue.");
      } else {
        msgEl.textContent = err.message || "Could not save scanned product.";
        msgEl.hidden = false;
      }
    } finally {
      isSaving = false;
      saveBtn.disabled = false;
    }
  };

  // Camera buttons (explicit availability & permission gating)
  const disableCameraControls = () => {
    cameraUnavailable = true;
    root.querySelector("#ss-start-cam").disabled = true;
    root.querySelector("#ss-capture-cam").disabled = true;
    root.querySelector("#ss-switch-cam").disabled = true;
    root.querySelector("#ss-stop-cam").disabled = true;
  };

  const startCamera = async () => {
    camMsg.hidden = true;
    if (cameraUnavailable || !navigator.mediaDevices?.getUserMedia) {
      disableCameraControls();
      showCamMsg("Live camera access is unavailable in this browser. Use Upload Photo or enter barcode/label details.", "error");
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
      stageEl?.classList.add("is-live");
      if (liveBadgeEl) liveBadgeEl.hidden = false;
      root.querySelector("#ss-stop-cam").disabled = false;
      root.querySelector("#ss-capture-cam").disabled = false;
      root.querySelector("#ss-switch-cam").disabled = false;
    } catch {
      disableCameraControls();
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
      setScanState("Image Captured", "blue");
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
    setScanState("Image Captured", "blue");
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
    lastThumbDataUrl = null;
    canvasEl.hidden = true;
    placeholderEl.hidden = false;
    root.querySelector("#ss-retake").disabled = true;
    root.querySelector("#ss-file-input").value = "";
    if (uploadLabelEl) uploadLabelEl.textContent = "Upload Photo";
    setScanState("Waiting for Scan", "grey");
  });

  root.querySelector("#ss-scan-another").addEventListener("click", () => {
    stopCamera();
    lastBlob = null;
    lastThumbDataUrl = null;
    lastAnalysis = null;
    canvasEl.hidden = true;
    placeholderEl.hidden = false;
    camMsg.hidden = true;
    if (uploadLabelEl) uploadLabelEl.textContent = "Upload Photo";
    root.querySelector("#ss-input-barcode").value = "";
    root.querySelector("#ss-input-ocr").value = "";
    root.querySelector("#ss-confirm-form").reset();
    root.querySelector("#ss-f-qty").value = "1";
    root.querySelector("#ss-f-existing-id").value = "";
    root.querySelector("#ss-result-card").hidden = true;
    root.querySelector("#ss-duplicate-card").hidden = true;
    root.querySelector("#ss-clues-row").hidden = true;
    root.querySelector("#ss-feedback-box").hidden = true;
    root.querySelector("#ss-confirm-msg").hidden = true;
    root.querySelector("#ss-confirm-success").hidden = true;
    setScanState("Waiting for Scan", "grey");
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
      batchScanQueue.push({ ...payload, _thumb: lastThumbDataUrl });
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
          body: JSON.stringify(stripClientFields(item)),
        });
        savedCount += 1;
        pushRecentScan({
          product_name: item.product_name,
          category: item.category,
          barcode: item.barcode,
          quantity: item.quantity,
          unit: item.unit,
          selling_price: item.selling_price,
          thumb: item._thumb,
          action: "batch_saved",
        });
      } catch (err) {
        remaining.push({ ...item, _lastError: err.message || "Save failed" });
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
    const stillFailed = [];
    for (const item of retry) {
      try {
        await apiFetch(`/shops/${shopId}/kirana/smartscan/confirm`, {
          method: "POST",
          body: JSON.stringify(stripClientFields(item)),
        });
        synced += 1;
      } catch (err) {
        stillFailed.push({ ...item, _lastError: err.message || "Sync failed" });
      }
    }
    stillFailed.forEach((item) => offlinePendingQueue.push(item));
    renderQueues();
    onAfterAction?.();
    showToast(`Synced ${synced} offline scan(s).${stillFailed.length ? ` ${stillFailed.length} remaining.` : ""}`);
  });

  // Compact Voice Assistant (Web Speech API)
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

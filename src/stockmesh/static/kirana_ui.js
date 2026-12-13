const recentScannedInSession = [];

export function prefersReducedMotion() {
  return Boolean(
    typeof window !== "undefined" &&
      window.matchMedia &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

export function escUi(text) {
  return String(text ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

export function pushRecentScan(item) {
  if (!item || !item.product_name) return;
  const idx = recentScannedInSession.findIndex(
    (x) =>
      (item.barcode && x.barcode && x.barcode === item.barcode) ||
      String(x.product_name).toLowerCase() === String(item.product_name).toLowerCase()
  );
  if (idx >= 0) recentScannedInSession.splice(idx, 1);
  recentScannedInSession.unshift({
    product_name: item.product_name,
    category: item.category || "general",
    quantity: item.quantity,
    unit: item.unit || "pcs",
    selling_price: item.selling_price,
    thumb: item.thumb || null,
    action: item.action || "saved",
    savedAt: item.savedAt || "Just now",
  });
  if (recentScannedInSession.length > 10) recentScannedInSession.length = 10;
}

export function getRecentScans() {
  return [...recentScannedInSession];
}

export function renderWorkflowStepper(steps, activeIndex = 0, id = "") {
  const safeIdx = Math.max(0, Math.min(steps.length - 1, Number(activeIndex) || 0));
  return `
    <div class="sm-stepper" ${id ? `id="${escUi(id)}"` : ""} role="list" aria-label="Workflow progress">
      ${steps
        .map((step, i) => {
          const state = i < safeIdx ? "is-done" : i === safeIdx ? "is-active" : "";
          return `
            <div class="sm-step ${state}" role="listitem" data-step-idx="${i}">
              <span class="sm-step-dot" aria-hidden="true">${i < safeIdx ? "&#10003;" : i + 1}</span>
              <span class="sm-step-label">${escUi(step)}</span>
            </div>
            ${i < steps.length - 1 ? `<span class="sm-step-line ${i < safeIdx ? "is-done" : ""}" aria-hidden="true"></span>` : ""}
          `;
        })
        .join("")}
    </div>
  `;
}

export function updateWorkflowStepper(stepperEl, activeIndex) {
  if (!stepperEl) return;
  const steps = stepperEl.querySelectorAll(".sm-step");
  const lines = stepperEl.querySelectorAll(".sm-step-line");
  steps.forEach((stepEl, i) => {
    stepEl.classList.toggle("is-done", i < activeIndex);
    stepEl.classList.toggle("is-active", i === activeIndex);
    const dot = stepEl.querySelector(".sm-step-dot");
    if (dot) dot.innerHTML = i < activeIndex ? "&#10003;" : String(i + 1);
  });
  lines.forEach((lineEl, i) => {
    lineEl.classList.toggle("is-done", i < activeIndex);
  });
}

export function renderHorizontalCarousel({
  id = "",
  title = "",
  subtitle = "",
  items = [],
  renderItem,
  emptyHtml = "",
  headerRight = "",
  compact = false,
}) {
  const hasItems = Array.isArray(items) && items.length > 0;
  return `
    <section class="sm-carousel-shell ${compact ? "is-compact" : ""}" ${id ? `id="${escUi(id)}"` : ""}>
      ${
        title || headerRight
          ? `
        <div class="sm-carousel-head">
          <div>
            ${title ? `<div class="sm-carousel-title">${escUi(title)}</div>` : ""}
            ${subtitle ? `<div class="sm-carousel-sub">${escUi(subtitle)}</div>` : ""}
          </div>
          <div class="sm-carousel-controls">
            ${headerRight || ""}
            ${
              hasItems
                ? `
              <div class="sm-carousel-arrows" role="group" aria-label="Scroll cards">
                <button type="button" class="sm-arrow-btn" data-carousel-prev aria-label="Scroll left">&#8249;</button>
                <button type="button" class="sm-arrow-btn" data-carousel-next aria-label="Scroll right">&#8250;</button>
              </div>
            `
                : ""
            }
          </div>
        </div>
      `
          : ""
      }
      ${
        hasItems
          ? `<div class="sm-carousel-track" tabindex="0" data-carousel-track>${items.map((item, idx) => renderItem(item, idx)).join("")}</div>`
          : `<div class="sm-carousel-empty">${emptyHtml || "No items to show yet."}</div>`
      }
    </section>
  `;
}

export function wireCarousels(root) {
  if (!root) return;
  root.querySelectorAll(".sm-carousel-shell").forEach((shell) => {
    const track = shell.querySelector("[data-carousel-track]");
    const prev = shell.querySelector("[data-carousel-prev]");
    const next = shell.querySelector("[data-carousel-next]");
    if (!track || !prev || !next || track.dataset.carouselWired === "1") return;
    track.dataset.carouselWired = "1";

    const updateBtns = () => {
      const maxScroll = Math.max(0, track.scrollWidth - track.clientWidth - 2);
      prev.disabled = track.scrollLeft <= 2;
      next.disabled = track.scrollLeft >= maxScroll;
    };

    const scrollByStep = (dir) => {
      const card = track.firstElementChild;
      const step = card ? Math.max(240, card.getBoundingClientRect().width + 12) : 280;
      track.scrollBy({
        left: dir * step,
        behavior: prefersReducedMotion() ? "auto" : "smooth",
      });
    };

    prev.addEventListener("click", () => scrollByStep(-1));
    next.addEventListener("click", () => scrollByStep(1));
    track.addEventListener("scroll", updateBtns, { passive: true });
    track.addEventListener("keydown", (e) => {
      if (e.key === "ArrowRight") {
        e.preventDefault();
        scrollByStep(1);
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        scrollByStep(-1);
      }
    });
    if (typeof ResizeObserver !== "undefined") {
      new ResizeObserver(updateBtns).observe(track);
    }
    requestAnimationFrame(updateBtns);
  });
}

export function bindExpandables(root) {
  if (!root) return;
  root.querySelectorAll("[data-expand-toggle]").forEach((btn) => {
    if (btn.dataset.expandWired === "1") return;
    btn.dataset.expandWired = "1";
    btn.addEventListener("click", () => {
      const card = btn.closest("[data-expand-card]") || btn.parentElement;
      const panel = card?.querySelector("[data-expand-panel]");
      if (!panel) return;
      const opening = panel.hidden;
      panel.hidden = !opening;
      card?.classList.toggle("is-expanded", opening);
      btn.setAttribute("aria-expanded", opening ? "true" : "false");
    });
  });
}

function formatSamePattern(rawText, numVal) {
  const hasRupee = rawText.includes("₹");
  const isPercent = rawText.trim().endsWith("%");
  const decMatch = rawText.match(/\.(\d+)/);
  const decimals = decMatch ? Math.min(2, decMatch[1].length) : 0;
  const prefix = rawText.trim().startsWith("+") ? "+" : rawText.trim().startsWith("-") && numVal >= 0 ? "" : "";
  if (hasRupee) {
    const formatted = Math.round(numVal).toLocaleString("en-IN");
    return `${prefix}₹${formatted}`;
  }
  const formatted = decimals
    ? numVal.toLocaleString("en-IN", { minimumFractionDigits: decimals, maximumFractionDigits: decimals })
    : Math.round(numVal).toLocaleString("en-IN");
  return isPercent ? `${prefix}${formatted}%` : `${prefix}${formatted}`;
}

export function animateCounters(root) {
  if (!root) return;
  const els = root.querySelectorAll(".kpi-value");
  if (prefersReducedMotion()) return;
  els.forEach((el) => {
    if (el.dataset.counted === "1") return;
    const raw = (el.textContent || "").trim();
    if (!raw || raw.includes("/") || raw.includes("–") || raw.includes("Unavailable") || /[A-Za-z]{2,}/.test(raw.replace(/₹/g, ""))) {
      return;
    }
    const clean = raw.replace(/[₹,\s%+]/g, "");
    const target = Number(clean);
    if (!Number.isFinite(target) || target === 0) return;
    el.dataset.counted = "1";
    const start = performance.now();
    const duration = 420;
    const step = (now) => {
      const p = Math.min(1, (now - start) / duration);
      const eased = 1 - Math.pow(1 - p, 3);
      if (p >= 1) {
        el.textContent = raw;
        return;
      }
      el.textContent = formatSamePattern(raw, target * eased);
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  });
}

export function applyEarthyChartDefaults(ChartLib) {
  if (!ChartLib?.defaults) return;
  ChartLib.defaults.color = "#64734D";
  ChartLib.defaults.borderColor = "rgba(100, 115, 77, 0.14)";
  ChartLib.defaults.font.family = '"Nunito", "Segoe UI", system-ui, -apple-system, sans-serif';
  ChartLib.defaults.font.weight = "600";
  ChartLib.defaults.animation = prefersReducedMotion() ? false : { duration: 420, easing: "easeOutQuart" };
  ChartLib.defaults.events = ["mousemove", "mouseout", "click", "touchstart", "touchmove"];

  const tt = ChartLib.defaults.plugins?.tooltip;
  if (tt) {
    tt.enabled = true;
    tt.animation = false;
    tt.backgroundColor = "rgba(250, 250, 245, 0.97)";
    tt.titleColor = "#263D20";
    tt.bodyColor = "#343A30";
    tt.footerColor = "#64734D";
    tt.borderColor = "#A7B39A";
    tt.borderWidth = 1;
    tt.cornerRadius = 10;
    tt.padding = 10;
    tt.boxPadding = 5;
    tt.usePointStyle = true;
    tt.titleFont = { family: '"Nunito", sans-serif', size: 12.5, weight: "800" };
    tt.bodyFont = { family: '"Nunito", sans-serif', size: 12, weight: "600" };
    tt.footerFont = { family: '"Nunito", sans-serif', size: 11, weight: "700" };
  }
}

export const STOCKMESH_CROSSHAIR_PLUGIN = {
  id: "stockmeshCrosshair",
  afterDatasetsDraw(chart) {
    if (chart.config.type !== "line") return;
    const active = chart.tooltip?.getActiveElements?.() || chart.getActiveElements?.() || [];
    if (!active.length || !chart.chartArea) return;
    const pt = active[0].element;
    if (!pt || typeof pt.x !== "number") return;
    const { ctx, chartArea } = chart;
    ctx.save();
    ctx.beginPath();
    ctx.moveTo(pt.x, chartArea.top);
    ctx.lineTo(pt.x, chartArea.bottom);
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = "rgba(100, 115, 77, 0.55)";
    ctx.stroke();
    ctx.restore();
  },
};

export function chartHoverCursor(event, elements, chart) {
  const target = event?.native?.target || chart?.canvas;
  if (target) target.style.cursor = elements?.length ? "pointer" : "default";
}

export function legendHoverCursor(event) {
  const target = event?.chart?.canvas || event?.native?.target;
  if (target) target.style.cursor = "pointer";
}

export function legendLeaveCursor(event) {
  const target = event?.chart?.canvas || event?.native?.target;
  if (target) target.style.cursor = "default";
}

export function buildLineChartOptions({ showLegend = true, onPointClick = null, valueFormatter = null } = {}) {
  return {
    responsive: true,
    maintainAspectRatio: false,
    layout: { padding: { top: 8, right: 8, bottom: 2, left: 2 } },
    interaction: { mode: "index", intersect: false },
    hover: { mode: "index", intersect: false },
    onHover: chartHoverCursor,
    onClick: onPointClick
      ? (evt, els, chart) => {
          const pts = chart.getElementsAtEventForMode(evt.native || evt, "index", { intersect: false }, true);
          if (pts.length) onPointClick(pts[0].index, pts[0].datasetIndex, chart);
        }
      : undefined,
    elements: {
      point: { radius: 3, hoverRadius: 6, hitRadius: 16, hoverBorderWidth: 2, hoverBorderColor: "#FAFAF5" },
    },
    plugins: {
      legend: {
        display: showLegend,
        labels: { usePointStyle: true, padding: 12 },
        onHover: legendHoverCursor,
        onLeave: legendLeaveCursor,
      },
      tooltip: {
        callbacks: valueFormatter
          ? {
              label: (ctx) => `${ctx.dataset?.label || "Value"}: ${valueFormatter(ctx.parsed?.y ?? ctx.raw, ctx)}`,
            }
          : {},
      },
    },
    scales: { y: { beginAtZero: true } },
  };
}

export function buildBarChartOptions({ indexAxis = "x", showLegend = true, onBarClick = null, valueFormatter = null } = {}) {
  const modeAxis = indexAxis === "y" ? "y" : "x";
  return {
    indexAxis,
    responsive: true,
    maintainAspectRatio: false,
    layout: { padding: { top: 8, right: 8, bottom: 2, left: 2 } },
    interaction: { mode: "index", axis: modeAxis, intersect: false },
    hover: { mode: "index", axis: modeAxis, intersect: false },
    onHover: chartHoverCursor,
    onClick: onBarClick
      ? (evt, els, chart) => {
          const pts = chart.getElementsAtEventForMode(evt.native || evt, "index", { axis: modeAxis, intersect: false }, true);
          if (pts.length) onBarClick(pts[0].index, pts[0].datasetIndex, chart);
        }
      : undefined,
    plugins: {
      legend: {
        display: showLegend,
        labels: { usePointStyle: true, padding: 12 },
        onHover: legendHoverCursor,
        onLeave: legendLeaveCursor,
      },
      tooltip: {
        callbacks: valueFormatter
          ? {
              label: (ctx) => {
                const rawVal = indexAxis === "y" ? (ctx.parsed?.x ?? ctx.raw) : (ctx.parsed?.y ?? ctx.raw);
                return `${ctx.dataset?.label || "Value"}: ${valueFormatter(rawVal, ctx)}`;
              },
            }
          : {},
      },
    },
    scales: indexAxis === "y" ? { x: { beginAtZero: true } } : { y: { beginAtZero: true } },
  };
}

export function buildDonutChartOptions({ cutout = "65%", legendPos = "right", onSliceClick = null, unitLabel = "items", valueFormatter = null } = {}) {
  return {
    responsive: true,
    maintainAspectRatio: false,
    cutout,
    layout: { padding: { top: 6, right: 8, bottom: 6, left: 6 } },
    interaction: { mode: "nearest", intersect: true },
    onHover: chartHoverCursor,
    onClick: onSliceClick
      ? (evt, els, chart) => {
          const pts = chart.getElementsAtEventForMode(evt.native || evt, "nearest", { intersect: true }, true);
          if (pts.length) onSliceClick(pts[0].index, chart);
        }
      : undefined,
    plugins: {
      legend: {
        position: legendPos,
        labels: { usePointStyle: true, padding: 12 },
        onHover: legendHoverCursor,
        onLeave: legendLeaveCursor,
      },
      tooltip: {
        callbacks: {
          label: (ctx) => {
            const ds = ctx.dataset?.data || [];
            const val = Number(ctx.parsed ?? ctx.raw ?? 0);
            const chart = ctx.chart;
            const total = ds.reduce((acc, n, i) => {
              const vis = chart && typeof chart.getDataVisibility === "function" ? chart.getDataVisibility(i) : true;
              return vis ? acc + Number(n || 0) : acc;
            }, 0);
            const pct = total > 0 ? Math.round((val / total) * 100) : 0;
            const valStr = valueFormatter ? valueFormatter(val, ctx) : `${val} ${unitLabel}`;
            return ` ${ctx.label}: ${valStr} (${pct}% of ${valueFormatter ? valueFormatter(total, ctx) : `${total} ${unitLabel}`})`;
          },
          footer: onSliceClick ? () => "Click slice to filter or inspect" : undefined,
        },
      },
    },
  };
}

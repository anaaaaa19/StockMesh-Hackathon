function esc(text) {
  return String(text ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

export async function renderAdaptionOptimizationPanel({ container, shopId, apiFetch, showToast }) {
  if (!container) return;

  const formatForecasterLabel = (raw) => {
    const val = String(raw || "").trim().toLowerCase();
    if (!val) return "Unavailable";
    if (val === "xgboost" || val === "random_forest" || val === "moving_average") return "Standard Forecaster";
    return "Custom Forecaster";
  };

  const draw = async (syncRemote = false) => {
    container.innerHTML = `<section class="card"><div class="card-title"><span>Forecast Optimization</span><span class="pill grey">Loading...</span></div><div style="font-size:13px;color:var(--muted)">Fetching service status, datasets, benchmarks, and forecast performance...</div></section>`;

    let statusData = null;
    let datasets = [];
    let experiments = [];
    let modelsData = null;
    let metricsData = null;
    let loadErr = null;

    try {
      const qs = syncRemote ? "?sync=true" : "";
      [statusData, { datasets =[] }, { experiments =[] }, modelsData, metricsData] = await Promise.all([
        apiFetch("/api/adaption/status"),
        apiFetch(`/api/adaption/datasets${qs}`),
        apiFetch(`/api/adaption/experiments${qs}`),
        apiFetch("/api/adaption/models"),
        apiFetch("/api/adaption/metrics"),
      ]);
    } catch (err) {
      loadErr = err.message || "Could not load Forecast Optimization panel.";
    }

    if (loadErr) {
      container.innerHTML = `<section class="card"><div class="card-title"><span>Forecast Optimization</span><span class="pill red">Unavailable</span></div><div class="notice error">${esc(loadErr)}</div></section>`;
      return;
    }

    const st = statusData || {};
    const statusTone = st.authenticated ? "green" : st.key_configured ? "orange" : "grey";
    const statusLabel = st.authenticated ? "Connected" : st.key_configured ? "Credentials Pending" : "Not Configured";
    const prod = modelsData?.active_production_model || {};
    const baseline = prod.horizon_7d_metrics || {};
    const latestDs = datasets[0] || null;
    const uploadedDs = datasets.find((d) => Boolean(d.adaption_dataset_id)) || null;
    const statusNote = st.authenticated
      ? "Forecast optimization service is connected and ready."
      : (st.key_configured ? "Service credentials are configured. Click Test Connection to verify." : "Configure credentials in your environment to enable optional forecast optimization.");

    container.innerHTML = `
      <section class="card" id="adaption-ai-panel">
        <div class="card-title">
          <div>
            <span>Forecast Optimization</span>
            <div style="font-size:12px;font-weight:400;color:var(--muted);margin-top:2px">
              Optional demand dataset preparation and forecast benchmarking. Active shop predictions remain unchanged unless updated.
            </div>
          </div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
            <span class="pill ${statusTone}" id="adp-auth-pill">${esc(statusLabel)}</span>
            <button type="button" class="btn secondary sm" id="adp-test-conn">Test Connection</button>
            <button type="button" class="btn secondary sm" id="adp-sync-btn">Sync Status</button>
          </div>
        </div>

        <div id="adp-feedback-msg" class="notice ${st.authenticated ? "" : "warn"}" style="margin-bottom:12px">
          <strong>Service Status:</strong> ${esc(statusNote)}
          <span style="font-size:12px;color:var(--muted);margin-left:6px">
            Last verified: ${esc(st.last_connected_at ? String(st.last_connected_at).slice(0, 19).replace("T", " ") : "Never")}
          </span>
        </div>

        <div class="grid-even" style="margin-bottom:14px">
          <div style="border:1px solid var(--border);border-radius:10px;padding:12px;background:var(--surface-soft)">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
              <strong style="font-size:13.5px">1. Demand Dataset Preparation</strong>
              <button type="button" class="btn sm" id="adp-prepare-btn">Prepare Dataset</button>
            </div>
            <div style="font-size:12.5px;color:var(--muted);margin-bottom:10px">
              Packages anonymized, unit-normalized historical sales and stockout records from your shop history.
            </div>
            <div style="display:flex;gap:6px;flex-wrap:wrap">
              <button type="button" class="btn secondary sm" id="adp-upload-btn" ${latestDs ? "" : "disabled"}>Upload Latest (${latestDs ? `#${latestDs.local_dataset_id}` : "--"})</button>
              <button type="button" class="btn secondary sm" id="adp-estimate-btn" ${uploadedDs ? "" : "disabled"}>Estimate Credits</button>
              <button type="button" class="btn soft-green sm" id="adp-run-adapt-btn" ${uploadedDs ? "" : "disabled"}>Run Tuning</button>
            </div>
          </div>

          <div style="border:1px solid var(--border);border-radius:10px;padding:12px;background:var(--surface-soft)">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
              <strong style="font-size:13.5px">2. Forecast Benchmarking</strong>
              <button type="button" class="btn sm" id="adp-run-exp-btn" ${uploadedDs ? "" : "disabled"}>Run Benchmark</button>
            </div>
            <div style="font-size:12.5px;color:var(--muted);margin-bottom:8px">
              Evaluates prepared demand history traces offline so active shop forecasts stay consistent and reliable.
            </div>
            <div style="font-size:12px;color:var(--text)">
              Target dataset: <strong>${uploadedDs ? esc(`${uploadedDs.dataset_name} (${uploadedDs.adaption_dataset_id})`) : "Upload a prepared dataset first"}</strong>
            </div>
          </div>
        </div>

        <div class="grid-even" style="margin-bottom:14px">
          <div style="border:1px solid var(--border);border-radius:10px;padding:12px">
            <div style="font-weight:700;font-size:13.5px;margin-bottom:8px">Forecast Performance Overview</div>
            <div class="grid-3" style="gap:8px;margin-bottom:8px">
              <div style="background:var(--surface-soft);padding:8px;border-radius:8px">
                <div style="font-size:11px;color:var(--muted)">Forecast Status</div>
                <div style="font-weight:700;font-size:13px">${esc(formatForecasterLabel(prod.model_name))}</div>
              </div>
              <div style="background:var(--surface-soft);padding:8px;border-radius:8px">
                <div style="font-size:11px;color:var(--muted)">7d Avg Error / Spread</div>
                <div class="num" style="font-weight:700;font-size:13px">${baseline.mae ?? "--"} / ${baseline.rmse ?? "--"}</div>
              </div>
              <div style="background:var(--surface-soft);padding:8px;border-radius:8px">
                <div style="font-size:11px;color:var(--muted)">7d Variance</div>
                <div class="num" style="font-weight:700;font-size:13px">${baseline.wape != null ? `${(Number(baseline.wape) * 100).toFixed(1)}%` : "--"}</div>
              </div>
            </div>
            <div style="font-size:12px;color:var(--muted)">
              Last updated: <span class="num">${esc(prod.training_date ? String(prod.training_date).slice(0, 10) : "--")}</span> · Auto-update: <strong>Disabled</strong>
            </div>
          </div>

          <div style="border:1px solid var(--border);border-radius:10px;padding:12px">
            <div style="font-weight:700;font-size:13.5px;margin-bottom:8px">Benchmark Runs (${experiments.length})</div>
            ${experiments.length
        ? `<div class="table-wrap"><table><thead><tr><th>Benchmark</th><th>Ref</th><th>Status</th><th class="num">Score</th></tr></thead><tbody>${experiments.slice(0, 4).map((e) => `<tr><td><strong>${esc(e.experiment_name)}</strong></td><td class="num" style="font-size:11.5px">${esc(e.experiment_id || "--")}</td><td><span class="pill ${e.status === "succeeded" ? "green" : e.status === "failed" ? "red" : "orange"}">${esc(e.status)}</span></td><td class="num">${e.best_win_rate != null ? `${(Number(e.best_win_rate) * 100).toFixed(1)}%` : "--"}</td></tr>`).join("")}</tbody></table></div>`
        : `<div style="font-size:12.5px;color:var(--muted)">No benchmark runs started yet.</div>`
      }
          </div>
        </div>

        <div>
          <div style="font-weight:700;font-size:13.5px;margin-bottom:8px">Prepared &amp; Tuned Datasets (${datasets.length})</div>
          ${datasets.length
        ? `<div class="table-wrap"><table><thead><tr><th>Name</th><th class="num">Rows</th><th>Upload</th><th>Tuning</th><th class="num">Est. Credits</th><th>Batch Ref</th></tr></thead><tbody>${datasets.slice(0, 5).map((d) => `<tr><td><strong>${esc(d.dataset_name)}</strong><div style="font-size:11px;color:var(--muted)">${esc(d.version_tag)}</div></td><td class="num">${esc(d.row_count)}</td><td><span class="pill ${d.upload_status === "ready" ? "green" : d.upload_status === "failed" ? "red" : "grey"}">${esc(d.upload_status)}</span></td><td><span class="pill ${d.adapt_status === "succeeded" ? "green" : d.adapt_status === "failed" ? "red" : "grey"}">${esc(d.adapt_status)}</span></td><td class="num">${d.estimated_credits != null ? esc(d.estimated_credits) : "--"}</td><td class="num" style="font-size:11.5px">${esc(d.adaption_dataset_id || "--")}</td></tr>`).join("")}</tbody></table></div>`
        : `<div style="font-size:12.5px;color:var(--muted)">No datasets prepared yet. Click "Prepare Dataset" to clean &amp; package shop demand history.</div>`
      }
        </div>
      </section>
    `;

    const setMsg = (txt, tone = "") => {
      const box = container.querySelector("#adp-feedback-msg");
      if (!box) return;
      box.className = `notice ${tone}`.trim();
      box.textContent = txt;
    };

    container.querySelector("#adp-test-conn")?.addEventListener("click", async () => {
      try {
        const res = await apiFetch("/api/adaption/connect", { method: "POST" });
        showToast(res.message || "Connection verified.");
        draw(false);
      } catch (err) {
        setMsg(err.message, "error");
      }
    });

    container.querySelector("#adp-sync-btn")?.addEventListener("click", () => draw(true));

    container.querySelector("#adp-prepare-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiFetch("/api/adaption/datasets/prepare", {
          method: "POST",
          body: JSON.stringify({ shop_id: shopId, max_rows: 2500 }),
        });
        showToast(`Prepared ${res.row_count} cleaned rows (${res.dataset_name}).`);
        draw(false);
      } catch (err) {
        setMsg(err.message, "error");
      }
    });

    container.querySelector("#adp-upload-btn")?.addEventListener("click", async () => {
      if (!latestDs) return;
      try {
        const res = await apiFetch("/api/adaption/datasets/upload", {
          method: "POST",
          body: JSON.stringify({ local_dataset_id: latestDs.local_dataset_id }),
        });
        showToast(`Dataset uploaded (${res.adaption_dataset_id}).`);
        draw(false);
      } catch (err) {
        setMsg(err.message, "error");
      }
    });

    container.querySelector("#adp-estimate-btn")?.addEventListener("click", async () => {
      if (!uploadedDs) return;
      try {
        const res = await apiFetch("/api/adaption/datasets/adapt", {
          method: "POST",
          body: JSON.stringify({ local_dataset_id: uploadedDs.local_dataset_id, execute: false }),
        });
        showToast(`Estimated credits: ${res.estimated_credits ?? "--"}`);
        draw(false);
      } catch (err) {
        setMsg(err.message, "error");
      }
    });

    container.querySelector("#adp-run-adapt-btn")?.addEventListener("click", async () => {
      if (!uploadedDs) return;
      try {
        const res = await apiFetch("/api/adaption/datasets/adapt", {
          method: "POST",
          body: JSON.stringify({ local_dataset_id: uploadedDs.local_dataset_id, execute: true }),
        });
        showToast(`Dataset tuning status: ${res.adapt_status}`);
        draw(false);
      } catch (err) {
        setMsg(err.message, "error");
      }
    });

    container.querySelector("#adp-run-exp-btn")?.addEventListener("click", async () => {
      if (!uploadedDs) return;
      try {
        const res = await apiFetch("/api/adaption/experiments/run", {
          method: "POST",
          body: JSON.stringify({ local_dataset_id: uploadedDs.local_dataset_id, allow_augmentation: true }),
        });
        showToast(`Benchmark run ${res.experiment_id || res.local_experiment_id}: ${res.status}`);
        draw(false);
      } catch (err) {
        setMsg(err.message, "error");
      }
    });
  };

  await draw(false);
}

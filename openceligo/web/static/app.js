/* OpenCeligo — Complete Interactive Workbench Client */

const S = {
  state: null,
  activeTab: "HOME",
  scanMode: "Navigation", // "Navigation" | "Selection"
  liveTimer: null,
  scanPollTimer: null,
  analyzePollTimer: null,
  selectedProfileName: "96-Well Nexcelom3D ULA-96U Plate",
  selectedScanIdView: null,
  selectedResultIdView: null,
  channelPrefs: {},
  anOverlayOn: true,
  anWellMaskOn: false,
  anSelectedOid: null,
  gateView: "plots",
  gateGridCols: 1,
  selectedPlotId: null,
  gateData: null,
  resultsMode: "Image",
  resultsInfoTab: "Well",
  resultsSummary: null,
  resultsMeasurementsOn: true,
  batchQueue: [],
  viewTransforms: {
    scan: { scale: 0.45, tx: 0, ty: 0 },
    analyze: { scale: 0.55, tx: 0, ty: 0 },
    gate: { scale: 0.48, tx: 0, ty: 0 },
    detail: { scale: 0.65, tx: 0, ty: 0 },
  },
};

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function toast(msg, isError = false) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.style.borderLeftColor = isError ? "#e84a27" : "#2d5a3c";
  el.classList.add("show");
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove("show"), 3600);
}

function openModal(title, bodyHtml, footerButtons = []) {
  document.getElementById("modalTitle").textContent = title;
  document.getElementById("modalBody").innerHTML = bodyHtml;
  const foot = document.getElementById("modalFoot");
  foot.innerHTML = "";
  footerButtons.forEach((b) => {
    const btn = document.createElement("button");
    btn.className = `btn ${b.cls || ""}`;
    btn.textContent = b.label;
    btn.onclick = () => b.onClick && b.onClick();
    foot.appendChild(btn);
  });
  document.getElementById("modalBackdrop").classList.add("open");
}

function closeModal() {
  document.getElementById("modalBackdrop").classList.remove("open");
}

function wellName(rows, cols, r, c) {
  const rowChar = r < 26 ? String.fromCharCode(65 + r) : String.fromCharCode(64 + Math.floor(r / 26)) + String.fromCharCode(65 + (r % 26));
  return `${rowChar}${c + 1}`;
}

async function refreshState() {
  S.state = await api("/api/state");
  renderHeader();
  renderHomeHardware();
  populateSetupSelectors();
  populateScanControls();
  populateAnalyzeControls();
  renderAllPlateGrids();
}

function switchTab(tabName) {
  S.activeTab = tabName;
  document.querySelectorAll(".wf-tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
  document.querySelectorAll(".tab-page").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
  if (tabName === "SETUP") refreshSetupTables();
  if (tabName === "SCAN") renderScanFovGrid();
  if (tabName === "ANALYZE") refreshAnalyzeImage();
  if (tabName === "GATE") refreshGateEvaluation();
  if (tabName === "RESULTS") refreshResultsTab();
}

function renderHeader() {
  const st = S.state;
  if (!st) return;
  document.getElementById("instrumentStatusText").textContent = `${st.instrument.mode} · Ready`;
  document.getElementById("hdrApp").textContent = st.scan_settings.application_name;
  document.getElementById("hdrExp").textContent = st.active.experiment_name || "Untitled";
  document.getElementById("hdrPlate").textContent = st.active.plate_id || "None";
  document.getElementById("hdrScan").textContent = st.active.scan_id ? st.active.scan_id.slice(0, 8) : "None";
  document.getElementById("hdrResult").textContent = st.active.result_id ? st.active.result_id.slice(0, 8) : "None";
  document.getElementById("hdrUser").textContent = st.user ? st.user.display_name : "Signed Out";
  document.getElementById("hdrStagePos").textContent = `X:${st.instrument.x_mm} Y:${st.instrument.y_mm} Z:${st.instrument.z_mm}`;
  document.getElementById("lblCurrentZ").textContent = st.instrument.z_mm.toFixed(4);
}

function renderHomeHardware() {
  const inst = S.state.instrument;
  document.getElementById("homeHwSummary").innerHTML = `
    <div>Mode: <strong>${inst.mode}</strong></div>
    <div>Camera: <strong>${inst.camera}</strong></div>
    <div>Registered Z: <span class="mono">${inst.registered_z_mm} mm</span></div>
    <div>Flat-Field Channels: <span class="mono">${inst.has_flat_field.length ? inst.has_flat_field.join(", ") : "Uncalibrated"}</span></div>
  `;
  const autoOn = Boolean(S.state.automation_active);
  document.getElementById("lblAutomationState").textContent = autoOn ? "Automation Active (Client Listening)" : "Inactive";
  document.getElementById("btnToggleAutomation").textContent = autoOn ? "Exit Automation Mode" : "Start Automation";
  document.getElementById("btnToggleAutomation").classList.toggle("btn-danger", autoOn);

  const pSel = document.getElementById("homePresetSelect");
  const presets = S.state.assay_presets || {};
  if (!pSel.options.length && Object.keys(presets).length) {
    Object.keys(presets).forEach((k) => pSel.add(new Option(k, k)));
    document.getElementById("homePresetDesc").textContent = presets[pSel.value]?.description || "";
  }
}

/* ==================== VIEWPORT ZOOM / PAN / DRAGGABLE SCALE BAR ==================== */

function setupViewport(viewportId, imgId, key) {
  const vp = document.getElementById(viewportId);
  const img = document.getElementById(imgId);
  if (!vp || !img) return;
  let dragging = false, sx = 0, sy = 0;

  function apply() {
    const t = S.viewTransforms[key];
    img.style.transform = `translate(${t.tx}px, ${t.ty}px) scale(${t.scale})`;
  }
  vp._applyTransform = apply;
  img.addEventListener("load", () => {
    if (!img._userZoomed && img.naturalWidth > 0 && vp.clientWidth > 0) {
      const fit = Math.min(vp.clientWidth / img.naturalWidth, vp.clientHeight / img.naturalHeight) * 0.88;
      S.viewTransforms[key].scale = Math.max(0.25, Math.min(2.5, fit));
      S.viewTransforms[key].tx = 0;
      S.viewTransforms[key].ty = 0;
      apply();
    }
  });

  vp.addEventListener("wheel", (e) => {
    e.preventDefault();
    img._userZoomed = true;
    const t = S.viewTransforms[key];
    t.scale = Math.max(0.15, Math.min(5.0, t.scale * (e.deltaY < 0 ? 1.12 : 0.89)));
    apply();
    if (key === "scan") {
      document.getElementById("scanZoomSlider").value = t.scale.toFixed(2);
      document.getElementById("scanZoomVal").textContent = `${(1.054 / t.scale).toFixed(2)} µm/px`;
    }
  }, { passive: false });

  let didDrag = false;
  vp.addEventListener("mousedown", (e) => {
    if (e.target.closest(".scale-bar-widget") || e.target.closest(".floating-results-preview")) return;
    dragging = true;
    didDrag = false;
    sx = e.clientX - S.viewTransforms[key].tx;
    sy = e.clientY - S.viewTransforms[key].ty;
  });
  window.addEventListener("mousemove", (e) => {
    if (!dragging) return;
    if (Math.abs(e.clientX - sx - S.viewTransforms[key].tx) > 3 || Math.abs(e.clientY - sy - S.viewTransforms[key].ty) > 3) didDrag = true;
    S.viewTransforms[key].tx = e.clientX - sx;
    S.viewTransforms[key].ty = e.clientY - sy;
    apply();
  });
  window.addEventListener("mouseup", async (e) => {
    if (!dragging) return;
    dragging = false;
    // Bidirectional click-on-organoid picker in ANALYZE / GATE
    if (!didDrag && (key === "gate" || key === "analyze") && S.state?.active.scan_id && img.naturalWidth > 0) {
      const rect = img.getBoundingClientRect();
      if (e.clientX >= rect.left && e.clientX <= rect.right && e.clientY >= rect.top && e.clientY <= rect.bottom) {
        const xf = (e.clientX - rect.left) / rect.width;
        const yf = (e.clientY - rect.top) / rect.height;
        try {
          const picked = await api("/api/analyze/pick_object", {
            method: "POST",
            body: JSON.stringify({ well: S.state.active.well, x_frac: xf, y_frac: yf }),
          });
          if (picked.object_id) {
            S.anSelectedOid = picked.object_id;
            if (key === "gate") await refreshGateEvaluation();
            else await refreshAnalyzeImage();
            toast(`Selected Object #${picked.object_id}`);
          }
        } catch (_) {}
      }
    }
  });

  vp.addEventListener("dblclick", () => {
    const t = S.viewTransforms[key];
    t.scale = t.scale < 0.9 ? 1.25 : 0.5;
    t.tx = 0; t.ty = 0;
    apply();
  });
  apply();
}

function setupDraggableScaleBar() {
  const sb = document.getElementById("scanScaleBar");
  let drag = false, ox = 0, oy = 0;
  sb.addEventListener("mousedown", (e) => {
    drag = true;
    ox = e.clientX - sb.offsetLeft;
    oy = e.clientY - sb.offsetTop;
    e.stopPropagation();
  });
  window.addEventListener("mousemove", (e) => {
    if (!drag) return;
    sb.style.left = `${Math.max(4, e.clientX - ox)}px`;
    sb.style.top = `${Math.max(4, e.clientY - oy)}px`;
  });
  window.addEventListener("mouseup", () => { drag = false; });
}

/* ==================== PLATE GRIDS ==================== */

function renderPlateGrid(containerId, mode, opts = {}) {
  const wrap = document.getElementById(containerId);
  if (!wrap || !S.state) return;
  const prof = S.state.active.plate_profile;
  const { rows, cols, well_shape } = prof;
  wrap.innerHTML = "";
  const grid = document.createElement("div");
  grid.className = "plate-grid-table";
  grid.style.gridTemplateColumns = `20px repeat(${cols}, minmax(16px, 1fr))`;

  // Top-left select all corner
  const corner = document.createElement("button");
  corner.className = "plate-hdr-cell";
  corner.style.border = "none";
  corner.style.background = "transparent";
  corner.style.cursor = "pointer";
  corner.textContent = "All";
  corner.onclick = () => opts.onSelectAll && opts.onSelectAll();
  grid.appendChild(corner);

  for (let c = 0; c < cols; c++) {
    const hdr = document.createElement("div");
    hdr.className = "plate-hdr-cell";
    hdr.textContent = String(c + 1);
    grid.appendChild(hdr);
  }

  const selSet = new Set(S.state.scan_settings.selected_wells || []);
  const activeWell = S.state.active.well;
  const scannedSet = new Set(opts.scannedWells || []);
  const resultsMap = opts.wellResults || {};

  for (let r = 0; r < rows; r++) {
    const rHdr = document.createElement("div");
    rHdr.className = "plate-hdr-cell";
    rHdr.textContent = r < 26 ? String.fromCharCode(65 + r) : String(r + 1);
    grid.appendChild(rHdr);

    for (let c = 0; c < cols; c++) {
      const w = wellName(rows, cols, r, c);
      const btn = document.createElement("button");
      btn.className = "well-btn";
      if (well_shape === "square") btn.classList.add("square");
      if (w === activeWell) btn.classList.add("active-well");

      if (mode === "scan") {
        if (selSet.has(w)) btn.classList.add("selected-scan");
      } else if (mode === "analyze" || mode === "gate") {
        if (resultsMap[w] || S.state.active.result_id && scannedSet.has(w)) btn.classList.add("analyzed-done");
        else if (scannedSet.has(w)) btn.classList.add("scanned-raw");
      } else if (mode === "results") {
        if (S.resultsMode === "Heatmap" && resultsMap[w]) {
          const val = Number(resultsMap[w][opts.metricKey] ?? 0);
          btn.style.background = computeHeatmapColor(val);
        } else if (S.resultsMode === "Fill" && scannedSet.has(w)) {
          btn.style.background = "#cce6d5";
        } else if (S.resultsMode === "Image" && scannedSet.has(w) && S.state.active.scan_id && cols <= 12) {
          const img = document.createElement("img");
          img.className = "well-thumb-img";
          img.loading = "lazy";
          img.src = `/api/image/well.png?scan_id=${encodeURIComponent(S.state.active.scan_id)}&well=${encodeURIComponent(w)}&max_dim=96&show_objects=0`;
          btn.appendChild(img);
        } else if (scannedSet.has(w)) {
          btn.classList.add("analyzed-done");
        }
        if (S.resultsMeasurementsOn && resultsMap[w] && opts.metricKey) {
          const b = document.createElement("span");
          b.className = "well-metric-badge";
          const v = resultsMap[w][opts.metricKey];
          b.textContent = typeof v === "number" ? (v > 999 ? Math.round(v) : v.toFixed(1)) : String(v ?? "");
          btn.appendChild(b);
        }
      }

      if (!btn.querySelector("img") && cols <= 12 && mode !== "results") {
        btn.title = w;
      } else {
        btn.title = w;
      }

      btn.onclick = () => opts.onWellClick && opts.onWellClick(w);
      btn.ondblclick = () => opts.onWellDblClick && opts.onWellDblClick(w);
      grid.appendChild(btn);
    }
  }
  wrap.appendChild(grid);
}

function computeHeatmapColor(val) {
  const minV = Number(document.getElementById("hmMin")?.value || 0);
  const maxV = Number(document.getElementById("hmMax")?.value || 100);
  const mode = document.getElementById("hmMode")?.value || "Gradient";
  if (mode === "Solid") {
    if (val < minV) return "#93c5fd";
    if (val > maxV) return "#fca5a5";
    return "#86efac";
  }
  const t = Math.max(0, Math.min(1, (val - minV) / Math.max(1e-6, maxV - minV)));
  // Smooth Matcha -> Amber -> Persimmon light-mode heatmap ramp
  const r = Math.round(220 * t + 232 * (1 - t) * 0.6 + 45 * (1 - t));
  const g = Math.round(240 * (1 - t * 0.65));
  const b = Math.round(230 * (1 - t * 0.7));
  return `rgb(${Math.min(255, r)}, ${Math.min(255, g)}, ${Math.min(255, b)})`;
}

function renderAllPlateGrids() {
  renderPlateGrid("scanPlateGrid", "scan", {
    onSelectAll: async () => {
      const all = [];
      const prof = S.state.active.plate_profile;
      const cur = S.state.scan_settings.selected_wells || [];
      if (cur.length < prof.wells) {
        for (let r = 0; r < prof.rows; r++) for (let c = 0; c < prof.cols; c++) all.push(wellName(prof.rows, prof.cols, r, c));
      }
      S.state.scan_settings.selected_wells = all;
      await api("/api/scan/settings", { method: "POST", body: JSON.stringify(S.state.scan_settings) });
      renderAllPlateGrids();
    },
    onWellClick: async (w) => {
      if (S.scanMode === "Navigation") {
        S.state.active.well = w;
        await snapScanView(w);
      } else {
        const list = new Set(S.state.scan_settings.selected_wells || []);
        if (list.has(w)) list.delete(w); else list.add(w);
        S.state.scan_settings.selected_wells = Array.from(list);
        await api("/api/scan/settings", { method: "POST", body: JSON.stringify(S.state.scan_settings) });
      }
      renderAllPlateGrids();
    },
  });
  document.getElementById("lblSelectedWellCount").textContent = `${(S.state.scan_settings.selected_wells || []).length} selected`;

  const scanned = (S.resultsSummary && S.resultsSummary.wells_scanned) || [];
  const wr = (S.resultsSummary && S.resultsSummary.well_results) || {};

  renderPlateGrid("analyzePlateGrid", "analyze", {
    scannedWells: scanned,
    wellResults: wr,
    onWellClick: async (w) => {
      S.state.active.well = w;
      await refreshAnalyzeImage();
      if (document.getElementById("anAutoAnalyze").checked) await runPreviewAnalyze();
      renderAllPlateGrids();
    },
  });

  renderPlateGrid("gatePlateGrid", "gate", {
    scannedWells: scanned,
    wellResults: wr,
    onWellClick: async (w) => {
      S.state.active.well = w;
      await refreshGateEvaluation();
      renderAllPlateGrids();
    },
  });
}

/* ==================== SETUP TAB ==================== */

function populateSetupSelectors() {
  const catSel = document.getElementById("setupCategory");
  if (!catSel.options.length) {
    S.state.plate_categories.forEach((c) => catSel.add(new Option(c, c)));
    catSel.value = "96-Well";
  }
  const fldSel = document.getElementById("setupFolder");
  fldSel.innerHTML = "";
  S.state.folders.forEach((f) => fldSel.add(new Option(f, f)));
  renderPlateProfilesTable();
}

function renderPlateProfilesTable() {
  const cat = document.getElementById("setupCategory").value;
  const tbody = document.querySelector("#plateProfilesTable tbody");
  tbody.innerHTML = "";
  S.state.plate_profiles.filter((p) => p.category === cat).forEach((p) => {
    const tr = document.createElement("tr");
    if (p.name === S.selectedProfileName) tr.classList.add("selected-row");
    tr.innerHTML = `<td>${p.name}</td><td>${p.manufacturer}</td><td>${p.wells}</td><td>${p.well_type}</td><td>${p.support_status}</td><td>${(p.compatibles || []).join(", ")}</td>`;
    tr.onclick = () => {
      S.selectedProfileName = p.name;
      renderPlateProfilesTable();
    };
    tbody.appendChild(tr);
  });
}

async function refreshSetupTables() {
  const exps = await api("/api/db/experiments");
  const expSel = document.getElementById("setupExperiment");
  expSel.innerHTML = `<option value="">(None)</option>`;
  exps.experiments.forEach((e) => expSel.add(new Option(`${e.name} (${e.plate_profile_name})`, e.name)));

  const plates = await api("/api/db/plates");
  const pSel = document.getElementById("viewPlateSelect");
  pSel.innerHTML = "";
  plates.plates.forEach((p) => pSel.add(new Option(`${p.plate_id} (${p.plate_profile_name})`, p.id)));
  if (plates.plates.length) await refreshViewScansForPlate(plates.plates[0].id);

  const allScans = await api("/api/db/scans");
  const bBody = document.querySelector("#batchScanListTable tbody");
  const mBody = document.querySelector("#manageScansTable tbody");
  bBody.innerHTML = "";
  mBody.innerHTML = "";
  allScans.scans.forEach((sc) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${sc.plate_id}</td><td>${sc.scan_time}</td><td>${sc.application_name}</td><td><button class="btn btn-sm">+ Queue</button></td>`;
    tr.querySelector("button").onclick = () => {
      S.batchQueue.push({ scan_id: sc.id, plate_id: sc.plate_id, scan_time: sc.scan_time, result_id: null });
      renderBatchQueue();
    };
    bBody.appendChild(tr);

    const mtr = document.createElement("tr");
    mtr.innerHTML = `<td>${sc.plate_id}</td><td>${sc.plate_profile_name}</td><td>${sc.scan_time}</td><td>${sc.application_name}</td><td>${sc.result_count}</td><td><button class="btn btn-sm btn-danger">Delete</button></td>`;
    mtr.querySelector("button").onclick = async () => {
      await api("/api/db/delete_scan", { method: "POST", body: JSON.stringify({ scan_id: sc.id }) });
      await refreshSetupTables();
      toast("Scan deleted");
    };
    mBody.appendChild(mtr);
  });

  // Appendix D Plate Profiles table
  const mpBody = document.querySelector("#manageProfilesTable tbody");
  if (mpBody) {
    mpBody.innerHTML = "";
    S.state.plate_profiles.forEach((p) => {
      const tr = document.createElement("tr");
      if (p.name === S.selectedProfileName) tr.classList.add("selected-row");
      tr.innerHTML = `<td>${p.name}</td><td>${p.category}</td><td>${p.wells}</td><td class="mono">${p.pitch_x_mm}x${p.pitch_y_mm}</td><td class="mono">${p.well_diameter_mm}</td><td class="mono">${p.load_z_mm ?? "-"}</td><td class="mono">${p.hwaf_z_mm ?? "-"}</td>`;
      tr.onclick = () => {
        S.selectedProfileName = p.name;
        mpBody.querySelectorAll("tr").forEach((r) => r.classList.remove("selected-row"));
        tr.classList.add("selected-row");
      };
      mpBody.appendChild(tr);
    });
  }

  const projs = await api("/api/db/projects");
  const prBody = document.querySelector("#projectsTable tbody");
  prBody.innerHTML = "";
  projs.projects.forEach((pr) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${pr.name}</td><td>${pr.plate_profile_name}</td><td>${pr.experiment_name}</td><td>${pr.description}</td><td><button class="btn btn-sm btn-primary">Load Project</button></td>`;
    tr.querySelector("button").onclick = async () => {
      const pid = prompt("Enter unique Plate ID for this Project Run:", `${pr.name}_Run`);
      if (!pid) return;
      await api("/api/plate/load", {
        method: "POST",
        body: JSON.stringify({ plate_id: pid, plate_profile_name: pr.plate_profile_name, experiment_name: pr.experiment_name }),
      });
      await refreshState();
      switchTab("SCAN");
      toast(`Loaded project ${pr.name}`);
    };
    prBody.appendChild(tr);
  });
}

function renderBatchQueue() {
  const tb = document.querySelector("#batchQueueTable tbody");
  tb.innerHTML = "";
  S.batchQueue.forEach((item, idx) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${item.plate_id}</td><td>${item.scan_time}</td><td><button class="btn btn-sm btn-danger">Remove</button></td>`;
    tr.querySelector("button").onclick = () => { S.batchQueue.splice(idx, 1); renderBatchQueue(); };
    tb.appendChild(tr);
  });
}

async function refreshViewScansForPlate(plateDbId) {
  const scRes = await api(`/api/db/scans?plate_db_id=${encodeURIComponent(plateDbId)}`);
  const tb = document.querySelector("#viewScansTable tbody");
  tb.innerHTML = "";
  S.selectedScanIdView = null;
  S.selectedResultIdView = null;
  scRes.scans.forEach((sc, idx) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${sc.scan_time}</td><td>${sc.channel_count}</td><td>${sc.application_name}</td><td>${sc.description}</td>`;
    tr.onclick = async () => {
      tb.querySelectorAll("tr").forEach((r) => r.classList.remove("selected-row"));
      tr.classList.add("selected-row");
      S.selectedScanIdView = sc.id;
      await refreshViewResultsForScan(sc.id);
    };
    tb.appendChild(tr);
    if (idx === scRes.scans.length - 1) tr.click();
  });
}

async function refreshViewResultsForScan(scanId) {
  const rr = await api(`/api/db/scan_results?scan_id=${encodeURIComponent(scanId)}`);
  const tb = document.querySelector("#viewResultsTable tbody");
  tb.innerHTML = "";
  S.selectedResultIdView = null;
  rr.results.forEach((r, idx) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${r.result_time}</td><td>${r.application_name}</td><td>${r.description}</td>`;
    tr.onclick = () => {
      tb.querySelectorAll("tr").forEach((row) => row.classList.remove("selected-row"));
      tr.classList.add("selected-row");
      S.selectedResultIdView = r.id;
    };
    tb.appendChild(tr);
    if (idx === 0) tr.click();
  });
}

/* ==================== SCAN TAB ==================== */

function populateScanControls() {
  const ss = S.state.scan_settings;
  const suiteSel = document.getElementById("scanAppSuite");
  const appSel = document.getElementById("scanAppName");
  const chSel = document.getElementById("scanChannelIdx");

  if (!suiteSel.options.length) {
    Object.keys(S.state.applications).forEach((s) => suiteSel.add(new Option(s, s)));
  }
  suiteSel.value = ss.application_suite;
  appSel.innerHTML = "";
  (S.state.applications[ss.application_suite] || []).forEach((a) => appSel.add(new Option(a, a)));
  appSel.value = ss.application_name;

  const curIdx = Number(chSel.value || 0);
  chSel.innerHTML = "";
  ss.channels.forEach((c, idx) => chSel.add(new Option(c.channel_name, String(idx))));
  chSel.value = String(Math.min(curIdx, Math.max(0, ss.channels.length - 1)));
  syncChannelFormFields();
}

function syncChannelFormFields() {
  const idx = Number(document.getElementById("scanChannelIdx").value || 0);
  const ch = S.state.scan_settings.channels[idx];
  if (!ch) return;
  document.getElementById("acqChannelType").value = ch.channel_type;
  document.getElementById("aeagOptions").style.display = ch.channel_type === "Auto Exposure/Gain Channel" ? "block" : "none";
  document.getElementById("acqIllumination").value = ch.illumination;
  document.getElementById("acqResolution").value = String(ch.acquisition_resolution_um);
  document.getElementById("acqFocusOffset").value = ch.focus_offset_um;
  document.getElementById("acqExposureUs").value = ch.exposure_us;
  document.getElementById("acqGain").value = ch.gain;
  document.getElementById("acqAeagPriority").value = ch.aeag_priority;
  document.getElementById("acqAeagFreq").value = ch.aeag_frequency;
  document.getElementById("chkOffAxis").checked = Boolean(S.state.scan_settings.off_axis);
}

async function pushScanSettings(resetChannels = false) {
  const idx = Number(document.getElementById("scanChannelIdx").value || 0);
  const ss = S.state.scan_settings;
  ss.application_suite = document.getElementById("scanAppSuite").value;
  ss.application_name = document.getElementById("scanAppName").value;
  if (ss.channels[idx]) {
    const ch = ss.channels[idx];
    ch.channel_type = document.getElementById("acqChannelType").value;
    ch.illumination = document.getElementById("acqIllumination").value;
    ch.acquisition_resolution_um = Number(document.getElementById("acqResolution").value);
    ch.focus_offset_um = Number(document.getElementById("acqFocusOffset").value);
    ch.exposure_us = Number(document.getElementById("acqExposureUs").value);
    ch.gain = Number(document.getElementById("acqGain").value);
    ch.aeag_priority = document.getElementById("acqAeagPriority").value;
    ch.aeag_frequency = document.getElementById("acqAeagFreq").value;
  }
  ss.off_axis = document.getElementById("chkOffAxis").checked;
  const payload = { ...ss, reset_channels_for_app: resetChannels };
  const res = await api("/api/scan/settings", { method: "POST", body: JSON.stringify(payload) });
  S.state.scan_settings = res.scan_settings;
  populateScanControls();
  renderScanFovGrid();
}

function renderScanFovGrid() {
  const wrap = document.getElementById("scanWellFovGrid");
  const prof = S.state.active.plate_profile;
  const maxC = prof.default_fov_grid[0], maxR = prof.default_fov_grid[1];
  const totalMax = maxC * maxR;
  const slider = document.getElementById("samplingSlider");
  slider.max = String(totalMax);
  const sFovs = S.state.scan_settings.sampling_fovs;
  slider.value = String(sFovs || totalMax);
  document.getElementById("lblSamplingCount").textContent = !sFovs || sFovs >= totalMax ? `Full (${totalMax})` : `${sFovs} FOVs`;

  const gridCols = Math.min(4, maxC);
  const gridRows = Math.min(4, maxR);
  wrap.innerHTML = "";
  wrap.style.gridTemplateColumns = `repeat(${gridCols}, 1fr)`;
  for (let r = 0; r < gridRows; r++) {
    for (let c = 0; c < gridCols; c++) {
      const fIdx = r * gridCols + c;
      const tile = document.createElement("div");
      tile.className = "fov-tile";
      if (!sFovs || fIdx < sFovs) tile.classList.add("selected");
      tile.textContent = String(fIdx + 1);
      tile.onclick = () => snapScanView(S.state.active.well, fIdx);
      wrap.appendChild(tile);
    }
  }
}

async function snapScanView(well, fovIdx = null) {
  const chIdx = Number(document.getElementById("scanChannelIdx").value || 0);
  const res = await api("/api/scan/snap", {
    method: "POST",
    body: JSON.stringify({ well: well || S.state.active.well, channel_index: chIdx, fov_index: fovIdx }),
  });
  const img = document.getElementById("scanImage");
  img.src = `data:image/png;base64,${res.image_b64}`;
  document.getElementById("scanImgStats").textContent = `${res.width}x${res.height} · Mean:${res.mean_intensity} Max:${res.max_intensity}`;
  document.getElementById("lblCurrentZ").textContent = res.z_mm.toFixed(4);
  document.getElementById("scanCursorReadout").textContent = `Well ${well || S.state.active.well} · Z=${res.z_mm.toFixed(4)} mm · Mean=${res.mean_intensity}`;
}

/* ==================== ANALYZE TAB ==================== */

function populateAnalyzeControls() {
  const aset = S.state.analysis_settings;
  const chSel = document.getElementById("anChannelSelect");
  const channels = S.state.scan_settings.channels || [];
  chSel.innerHTML = "";
  channels.forEach((c) => chSel.add(new Option(c.channel_name, c.channel_name)));
  if (!chSel.value && channels.length) chSel.value = channels[0].channel_name;

  document.getElementById("anWellMask").checked = aset.well_mask_enabled;
  document.getElementById("anMaskMode").value = aset.well_mask_mode;
  document.getElementById("anMaskPct").value = aset.well_mask_percent;
  document.getElementById("anComputeConc").checked = aset.compute_concentration;
  document.getElementById("anVolumeUl").value = aset.sample_volume_ul;

  const chName = chSel.value || "Brightfield";
  const idCfg = aset.identification_by_channel[chName] || Object.values(aset.identification_by_channel)[0];
  if (idCfg) {
    document.getElementById("anAlgorithm").value = idCfg.algorithm;
    document.getElementById("anThresh").value = idCfg.intensity_threshold;
    document.getElementById("anPrecision").value = idCfg.precision;
    document.getElementById("anDiameter").value = idCfg.cell_diameter_px;
    document.getElementById("anDilation").value = idCfg.dilation_radius_um;
    document.getElementById("anBgCorr").checked = idCfg.background_correction;
    document.getElementById("anWatershed").checked = idCfg.separate_touching_objects;
  }
  const pfCfg = aset.prefiltering_by_feature[chName] || Object.values(aset.prefiltering_by_feature)[0];
  if (pfCfg) {
    document.getElementById("anMinArea").value = pfCfg.min_area_um2;
    document.getElementById("anMaxArea").value = pfCfg.max_area_um2;
    document.getElementById("anMinInt").value = pfCfg.min_intensity;
    document.getElementById("anMaxInt").value = pfCfg.max_intensity;
    document.getElementById("anMinAspect").value = pfCfg.min_aspect_ratio;
    document.getElementById("anMinSmooth").value = pfCfg.min_smoothness;
  }

  // Channel Image Display toggle pills
  const strip = document.getElementById("anChannelButtons");
  strip.innerHTML = "";
  channels.forEach((c) => {
    const pref = S.channelPrefs[c.channel_name] || { visible: true };
    S.channelPrefs[c.channel_name] = pref;
    const btn = document.createElement("button");
    btn.className = `ch-pill ${pref.visible ? "on" : ""}`;
    btn.textContent = c.channel_name;
    btn.onclick = () => {
      pref.visible = !pref.visible;
      btn.classList.toggle("on", pref.visible);
      refreshAnalyzeImage();
    };
    strip.appendChild(btn);
  });
}

async function pushAnalysisSettings() {
  const aset = S.state.analysis_settings;
  const chName = document.getElementById("anChannelSelect").value || "Brightfield";
  aset.well_mask_enabled = document.getElementById("anWellMask").checked;
  aset.well_mask_mode = document.getElementById("anMaskMode").value;
  aset.well_mask_percent = Number(document.getElementById("anMaskPct").value);
  aset.compute_concentration = document.getElementById("anComputeConc").checked;
  aset.sample_volume_ul = Number(document.getElementById("anVolumeUl").value);
  aset.identification_by_channel[chName] = {
    channel_name: chName,
    algorithm: document.getElementById("anAlgorithm").value,
    intensity_threshold: Number(document.getElementById("anThresh").value),
    precision: document.getElementById("anPrecision").value,
    cell_diameter_px: Number(document.getElementById("anDiameter").value),
    dilation_radius_um: Number(document.getElementById("anDilation").value),
    background_correction: document.getElementById("anBgCorr").checked,
    separate_touching_objects: document.getElementById("anWatershed").checked,
    min_cluster_size_px: 50,
  };
  aset.prefiltering_by_feature[chName] = {
    feature_type: chName,
    min_area_um2: Number(document.getElementById("anMinArea").value),
    max_area_um2: Number(document.getElementById("anMaxArea").value),
    min_intensity: Number(document.getElementById("anMinInt").value),
    max_intensity: Number(document.getElementById("anMaxInt").value),
    min_aspect_ratio: Number(document.getElementById("anMinAspect").value),
    min_form_factor: 0,
    min_smoothness: Number(document.getElementById("anMinSmooth").value),
  };
  await api("/api/analyze/settings", { method: "POST", body: JSON.stringify(aset) });
}

async function refreshAnalyzeImage() {
  if (!S.state?.active.scan_id) return;
  const mode = encodeURIComponent(document.getElementById("anImageModeSelect").value);
  const dmode = encodeURIComponent(document.getElementById("anOverlayShapeSelect").value);
  const prefs = encodeURIComponent(JSON.stringify(S.channelPrefs));
  const oid = S.anSelectedOid ? `&selected_object_id=${S.anSelectedOid}` : "";
  document.getElementById("analyzeImage").src =
    `/api/image/well.png?scan_id=${encodeURIComponent(S.state.active.scan_id)}&well=${encodeURIComponent(S.state.active.well)}&image_mode=${mode}&display_mode=${dmode}&show_objects=${S.anOverlayOn ? 1 : 0}&show_well_mask=${S.anWellMaskOn ? 1 : 0}&channel_prefs=${prefs}${oid}&t=${Date.now()}`;
}

async function runPreviewAnalyze() {
  await pushAnalysisSettings();
  const res = await api("/api/analyze/preview", { method: "POST", body: JSON.stringify({ well: S.state.active.well }) });
  const card = document.getElementById("floatingPreviewCard");
  const rows = Object.entries(res.metrics || {}).map(([k, v]) => `<div style="display:flex;justify-content:space-between;padding:2px 0;"><span>${k}</span><strong class="mono">${v}</strong></div>`).join("");
  card.innerHTML = `<div class="section-label">Results Preview (${res.well})</div>${rows}`;
  await refreshAnalyzeImage();
}

/* ==================== GATE TAB ==================== */

async function refreshGateEvaluation() {
  if (!S.state?.active.scan_id) return;
  const ev = await api(`/api/gate/evaluate?well=${encodeURIComponent(S.state.active.well)}`);
  S.gateData = ev;
  document.getElementById("gateWellTitle").textContent = `Well ${ev.well} (${ev.objects.length} objects)`;
  document.getElementById("gateObjCount").textContent = `${ev.objects.length} objects`;

  document.getElementById("gateImage").src =
    `/api/image/well.png?scan_id=${encodeURIComponent(S.state.active.scan_id)}&well=${encodeURIComponent(ev.well)}&show_objects=${document.getElementById("btnGateOverlayToggle").classList.contains("active") ? 1 : 0}${S.anSelectedOid ? `&selected_object_id=${S.anSelectedOid}` : ""}&t=${Date.now()}`;

  renderGateLeftPane();
  renderGatePlots();
  renderGateObjectTable();
}

function renderGateLeftPane() {
  const pane = document.getElementById("gateLeftPane");
  const title = document.getElementById("gateLeftTitle");
  const ev = S.gateData;
  const cs = S.state.classification_settings;
  if (!ev) return;
  pane.innerHTML = "";

  if (S.gateView === "plots" || S.gateView === "populations") {
    title.textContent = S.gateView === "plots" ? "Plot Populations" : "All Populations";
    Object.values(ev.populations).forEach((pop) => {
      const box = document.createElement("div");
      box.style.cssText = "border:1px solid var(--line-rule);border-radius:6px;padding:8px;margin-bottom:8px;background:var(--bg-ivory);";
      const clsChecks = Object.keys(cs.class_colors).map((cname) => {
        const chk = (pop.assigned_classes || []).includes(cname) ? "checked" : "";
        return `<label style="display:block;font-size:11px;"><input type="checkbox" data-pop="${pop.pop_id}" data-cls="${cname}" ${chk}/> ${cname}</label>`;
      }).join("");
      box.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">
          <strong style="color:${pop.color}">${pop.name}</strong>
          <span class="mono" style="font-size:11px;">n=${pop.count}</span>
        </div>
        <div style="font-size:10px;color:var(--ink-muted);margin-bottom:4px;">Source: ${pop.is_logical ? pop.logical_expression : pop.source_label}</div>
        <div>${clsChecks}</div>
      `;
      box.querySelectorAll("input[type=checkbox]").forEach((inp) => {
        inp.onchange = async () => {
          const p = cs.populations[inp.dataset.pop];
          if (!p) return;
          if (inp.checked) {
            if (!p.assigned_classes.includes(inp.dataset.cls)) p.assigned_classes.push(inp.dataset.cls);
          } else {
            p.assigned_classes = p.assigned_classes.filter((x) => x !== inp.dataset.cls);
          }
          await api("/api/gate/settings", { method: "POST", body: JSON.stringify(cs) });
          await refreshGateEvaluation();
        };
      });
      pane.appendChild(box);
    });
  } else if (S.gateView === "classes") {
    title.textContent = "All Classes";
    Object.values(ev.classes).forEach((cl) => {
      const div = document.createElement("div");
      div.style.cssText = "border:1px solid var(--line-rule);border-radius:6px;padding:8px;margin-bottom:8px;background:var(--bg-ivory);";
      div.innerHTML = `<strong style="color:${cl.color}">${cl.name}</strong> <span class="mono" style="float:right">n=${cl.count}</span>`;
      pane.appendChild(div);
    });
  } else {
    title.textContent = "Scan Area Results";
    Object.entries(ev.class_metrics).forEach(([k, v]) => {
      const row = document.createElement("div");
      row.style.cssText = "display:flex;justify-content:space-between;padding:5px 0;border-bottom:1px solid var(--line-rule);";
      row.innerHTML = `<span>${k}</span><strong class="mono">${v}</strong>`;
      pane.appendChild(row);
    });
  }
}

function renderGatePlots() {
  const cont = document.getElementById("gatePlotsContainer");
  cont.className = S.gateGridCols === 4 ? "plot-grid-4" : "plot-grid-1";
  cont.innerHTML = "";
  const cs = S.state.classification_settings;
  const ev = S.gateData;
  if (!cs.plots.length) {
    cont.innerHTML = `<div class="card"><div class="card-body" style="color:var(--ink-muted)">Click <strong>+ Add Plot</strong> above to create a Histogram or 2D Scatter plot (e.g., Area vs Smoothness or Green vs Red intensity).</div></div>`;
    return;
  }

  const visiblePlots = S.gateGridCols === 1
    ? [cs.plots.find((p) => p.plot_id === S.selectedPlotId) || cs.plots[0]]
    : cs.plots.slice(0, 4);

  visiblePlots.forEach((plot) => {
    const box = document.createElement("div");
    box.className = `plot-box ${plot.plot_id === S.selectedPlotId ? "selected-plot" : ""}`;
    box.onclick = () => { S.selectedPlotId = plot.plot_id; };
    const canvas = document.createElement("canvas");
    box.appendChild(canvas);
    cont.appendChild(box);
    window.OpenCeligoPlots.renderPlotCanvas(
      canvas,
      plot,
      ev.objects,
      cs.gates,
      ev.populations,
      cs.populations,
      async (targetPlot, gateType, params) => {
        await createGateFromDraw(targetPlot, gateType, params);
      },
      (gate) => openEditGateBoundsModal(gate)
    );
  });
}

async function createGateFromDraw(plot, gateType, params) {
  const cs = S.state.classification_settings;
  const palette = ["#2d5a3c", "#e84a27", "#b45309", "#7c3aed", "#0d9488"];
  const popNums = Object.keys(cs.populations).length;
  const outIds = [];
  if (gateType === "quadrant") {
    ["UL", "UR", "LL", "LR"].forEach((q, qi) => {
      const pid = `Pop ${popNums + qi}`;
      cs.populations[pid] = {
        pop_id: pid,
        name: `${pid} ${q}`,
        source_label: `Plot ${plot.plot_id}`,
        color: palette[(popNums + qi) % palette.length],
        is_logical: false,
        logical_expression: "",
        assigned_classes: [],
      };
      outIds.push(pid);
    });
  } else if (gateType === "splitter") {
    const existing = cs.gates.find((g) => g.plot_id === plot.plot_id && g.gate_type === "splitter");
    if (existing) {
      existing.params.splitters.push(...params.splitters);
      const pid = `Pop ${popNums}`;
      cs.populations[pid] = {
        pop_id: pid,
        name: pid,
        source_label: `Plot ${plot.plot_id}`,
        color: palette[popNums % palette.length],
        is_logical: false,
        logical_expression: "",
        assigned_classes: [],
      };
      existing.output_population_ids.push(pid);
      await api("/api/gate/settings", { method: "POST", body: JSON.stringify(cs) });
      await refreshGateEvaluation();
      return;
    }
    for (let i = 0; i < 2; i++) {
      const pid = `Pop ${popNums + i}`;
      cs.populations[pid] = {
        pop_id: pid,
        name: pid,
        source_label: `Plot ${plot.plot_id}`,
        color: palette[(popNums + i) % palette.length],
        is_logical: false,
        logical_expression: "",
        assigned_classes: [],
      };
      outIds.push(pid);
    }
  } else {
    const pid = `Pop ${popNums}`;
    cs.populations[pid] = {
      pop_id: pid,
      name: pid,
      source_label: `Plot ${plot.plot_id}`,
      color: palette[popNums % palette.length],
      is_logical: false,
      logical_expression: "",
      assigned_classes: [],
    };
    outIds.push(pid);
  }
  cs.gates.push({
    gate_id: `gate_${Date.now()}`,
    plot_id: plot.plot_id,
    gate_type: gateType,
    params,
    output_population_ids: outIds,
  });
  await api("/api/gate/settings", { method: "POST", body: JSON.stringify(cs) });
  await refreshGateEvaluation();
}

function openEditGateBoundsModal(gate) {
  const p = gate.params;
  const fields = Object.entries(p)
    .filter(([_, v]) => typeof v === "number")
    .map(([k, v]) => `<div class="field-row"><label>${k}</label><input type="number" id="eg_${k}" value="${v.toFixed(3)}" step="any"/></div>`)
    .join("");
  if (!fields) return;
  openModal("Edit Gate Bounds", fields, [
    { label: "Cancel", onClick: closeModal },
    {
      label: "Apply Bounds",
      cls: "btn-primary",
      onClick: async () => {
        Object.keys(p).forEach((k) => {
          const inp = document.getElementById(`eg_${k}`);
          if (inp) p[k] = Number(inp.value);
        });
        await api("/api/gate/settings", { method: "POST", body: JSON.stringify(S.state.classification_settings) });
        closeModal();
        await refreshGateEvaluation();
      },
    },
  ]);
}

function renderGateObjectTable() {
  const tbl = document.getElementById("gateObjectTable");
  const objs = (S.gateData && S.gateData.objects) || [];
  if (!objs.length) {
    tbl.querySelector("thead").innerHTML = "";
    tbl.querySelector("tbody").innerHTML = "";
    return;
  }
  const cols = Object.keys(objs[0]).slice(0, 9);
  tbl.querySelector("thead").innerHTML = `<tr>${cols.map((c) => `<th>${c}</th>`).join("")}</tr>`;
  const tb = tbl.querySelector("tbody");
  tb.innerHTML = "";
  objs.slice(0, 200).forEach((o) => {
    const tr = document.createElement("tr");
    if (o["Object ID"] === S.anSelectedOid) tr.classList.add("selected-row");
    tr.innerHTML = cols.map((c) => `<td class="mono">${o[c]}</td>`).join("");
    tr.onclick = () => {
      S.anSelectedOid = o["Object ID"];
      refreshGateEvaluation();
    };
    tb.appendChild(tr);
  });
}

/* ==================== RESULTS TAB ==================== */

async function refreshResultsTab() {
  if (!S.state?.active.scan_id) return;
  const sum = await api(`/api/results/summary?scan_id=${encodeURIComponent(S.state.active.scan_id)}&result_id=${encodeURIComponent(S.state.active.result_id || "")}`);
  S.resultsSummary = sum;

  // Populate scan & result selectors for current plate
  if (S.state.active.plate_db_id) {
    const scList = await api(`/api/db/scans?plate_db_id=${encodeURIComponent(S.state.active.plate_db_id)}`);
    const sSel = document.getElementById("resScanSelect");
    sSel.innerHTML = "";
    scList.scans.forEach((sc) => sSel.add(new Option(`${sc.scan_time} (${sc.description || sc.application_name})`, sc.id)));
    sSel.value = S.state.active.scan_id;
  }
  const rList = await api(`/api/db/scan_results?scan_id=${encodeURIComponent(S.state.active.scan_id)}`);
  const rSel = document.getElementById("resResultSelect");
  rSel.innerHTML = "";
  rList.results.forEach((r) => rSel.add(new Option(`${r.result_time} (${r.description})`, r.id)));
  if (S.state.active.result_id) rSel.value = S.state.active.result_id;

  // Populate measurements list
  const mSel = document.getElementById("resMetricList");
  const curMetric = mSel.value || "Mean Area (um^2)";
  const sampleWell = Object.values(sum.well_results || {})[0] || {};
  const keys = Object.keys(sampleWell).filter((k) => k !== "Well Location");
  mSel.innerHTML = "";
  (keys.length ? keys : ["Mean Area (um^2)", "Confluence (%)", "Total Count"]).forEach((k) => mSel.add(new Option(k, k)));
  mSel.value = keys.includes(curMetric) ? curMetric : mSel.options[0]?.value || "";
  autoRangeHeatmapForMetric();

  renderResultsPlateGrid();
  renderResultsInfoBox();
}

function autoRangeHeatmapForMetric() {
  const sum = S.resultsSummary || {};
  const metricKey = document.getElementById("resMetricList").value;
  const vals = Object.values(sum.well_results || {}).map((m) => Number(m[metricKey])).filter((v) => Number.isFinite(v));
  if (vals.length) {
    document.getElementById("hmMin").value = String(Math.floor(Math.min(...vals)));
    document.getElementById("hmMax").value = String(Math.ceil(Math.max(...vals)));
  }
}

function renderResultsPlateGrid() {
  const sum = S.resultsSummary || {};
  const metricKey = document.getElementById("resMetricList").value;
  renderPlateGrid("resultsPlateGrid", "results", {
    scannedWells: sum.wells_scanned || [],
    wellResults: sum.well_results || {},
    metricKey,
    onWellClick: (w) => {
      S.state.active.well = w;
      renderResultsPlateGrid();
      renderResultsInfoBox();
    },
    onWellDblClick: (w) => openWellDetailView(w),
  });
}

function renderResultsInfoBox() {
  const box = document.getElementById("resInfoBody");
  const sum = S.resultsSummary || {};
  const t = S.resultsInfoTab;
  if (t === "Well") {
    const m = (sum.well_results || {})[S.state.active.well];
    if (!m) { box.innerHTML = `<span style="color:var(--ink-muted)">No Scan Area Result Available for ${S.state.active.well}</span>`; return; }
    box.innerHTML = Object.entries(m).map(([k, v]) => `<div style="display:flex;justify-content:space-between;padding:3px 0;border-bottom:1px solid var(--line-rule)"><span>${k}</span><strong class="mono">${v}</strong></div>`).join("");
  } else if (t === "Scan" && sum.scan) {
    box.innerHTML = `<div><strong>Time:</strong> ${sum.scan.scan_time}</div><div><strong>Application:</strong> ${sum.scan.application_name}</div><div><strong>Channels:</strong> ${sum.scan.channel_count}</div><div><strong>Format:</strong> ${sum.scan.image_format}</div><div><strong>Desc:</strong> ${sum.scan.description}</div>`;
  } else if (t === "Result" && sum.result) {
    box.innerHTML = `<div><strong>Result Time:</strong> ${sum.result.result_time}</div><div><strong>Analyzed By:</strong> ${sum.result.analyzed_by}</div><div><strong>Desc:</strong> ${sum.result.description}</div>`;
  } else if (t === "Plate" && sum.scan) {
    box.innerHTML = `<div><strong>Plate ID:</strong> ${sum.scan.plate_id}</div><div><strong>Profile:</strong> ${sum.scan.plate_profile_name}</div><div><strong>Desc:</strong> ${sum.scan.plate_description}</div>`;
  }
}

function openWellDetailView(w) {
  S.state.active.well = w;
  document.getElementById("resultsPlateView").style.display = "none";
  document.getElementById("resultsWellDetailView").style.display = "block";
  document.getElementById("wellDetailTitle").textContent = `Well ${w} — Full Stitched Resolution`;
  const ov = document.getElementById("btnDetailOverlayToggle").classList.contains("active") ? 1 : 0;
  document.getElementById("detailImage").src = `/api/image/well.png?scan_id=${encodeURIComponent(S.state.active.scan_id)}&well=${encodeURIComponent(w)}&show_objects=${ov}&max_dim=1400&t=${Date.now()}`;
}

/* ==================== CALIBRATION WIZARD MODAL (NO-PC RECOVERY) ==================== */

async function openCalibrationModal() {
  const disc = await api("/api/calibration/discover");
  const ftdiTxt = disc.ftdi_devices.length ? disc.ftdi_devices.map((d) => `${d.description} (${d.serial || "no serial"})`).join("<br>") : "None detected (Simulator active)";
  const camTxt = disc.cameras.map((c) => `<div>${c.available ? "✓" : "○"} <strong>${c.name}</strong> — <span style="color:var(--ink-muted)">${c.details}</span></div>`).join("");
  openModal("Hardware Discovery & Self-Calibration (No Vendor PC Needed)", `
    <div style="display:grid;gap:12px;">
      <div class="card-linen" style="padding:12px;">
        <div class="section-label">1. Attached Hardware Discovery</div>
        <div><strong>FTDI USB-IO:</strong> ${ftdiTxt}</div>
        <div style="margin-top:6px;">${camTxt}</div>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;">
        <button class="btn btn-primary" onclick="runCalStep('plate_alignment')">1. Calibrate Plate Corner &amp; Skew</button>
        <button class="btn btn-primary" onclick="runCalStep('flat_field')">2. Calibrate Flat-Field Shading</button>
        <button class="btn btn-primary" onclick="runCalStep('galvo_polynomial')">3. Calibrate Galvo 2D Cubic Warp</button>
        <button class="btn btn-primary" onclick="runCalStep('plate_focus_map')">4. Calibrate 5-Point Plate Focus Map</button>
      </div>
      <div class="section-block">
        <div class="section-label">Optional: Import Original Vendor ConfigFiles Folder</div>
        <div style="display:flex;gap:8px;">
          <input type="text" id="calXmlPath" placeholder="/path/to/Celigo/ConfigFiles" style="flex:1;" />
          <button class="btn" onclick="runCalStep('load_vendor_xml')">Import XML</button>
        </div>
      </div>
      <div class="mono" id="calLogOut" style="font-size:11px;background:var(--bg-ivory);border:1px solid var(--line-rule);padding:8px;border-radius:4px;">Ready to calibrate.</div>
    </div>
  `, [{ label: "Close", onClick: closeModal }]);
}

window.runCalStep = async function (step) {
  const log = document.getElementById("calLogOut");
  log.textContent = `Running ${step}...`;
  try {
    const payload = { step };
    if (step === "load_vendor_xml") payload.config_root = document.getElementById("calXmlPath").value;
    const res = await api("/api/calibration/run", { method: "POST", body: JSON.stringify(payload) });
    log.textContent = `${step} complete: ${JSON.stringify(res)}`;
    await refreshState();
    toast(`Calibration step ${step} saved!`);
  } catch (e) {
    log.textContent = `Error: ${e.message}`;
    toast(e.message, true);
  }
};

/* ==================== EVENT WIRING ==================== */

document.addEventListener("DOMContentLoaded", async () => {
  setupViewport("scanViewport", "scanImage", "scan");
  setupViewport("analyzeViewport", "analyzeImage", "analyze");
  setupViewport("gateViewport", "gateImage", "gate");
  setupViewport("detailViewport", "detailImage", "detail");
  setupDraggableScaleBar();

  document.querySelectorAll(".wf-tab").forEach((b) => b.onclick = () => switchTab(b.dataset.tab));
  document.getElementById("btnModalClose").onclick = closeModal;

  document.getElementById("btnLogin").onclick = async () => {
    try {
      await api("/api/login", { method: "POST", body: JSON.stringify({ login_id: document.getElementById("loginIdInput").value, password: document.getElementById("loginPwdInput").value }) });
      await refreshState();
      toast("Logged in");
    } catch (e) { toast(e.message, true); }
  };

  document.getElementById("btnDemoLogin").onclick = async () => {
    document.getElementById("loginIdInput").value = "Demo";
    document.getElementById("loginPwdInput").value = "";
    document.getElementById("btnLogin").click();
  };

  document.querySelectorAll("[data-setup-mode]").forEach((btn) => {
    btn.onclick = () => {
      switchTab("SETUP");
      document.querySelectorAll("[data-setup-panel]").forEach((t) => {
        const match = t.dataset.setupPanel === btn.dataset.setupMode;
        t.classList.toggle("active", match);
        document.getElementById(`setup-panel-${t.dataset.setupPanel}`).style.display = match ? "block" : "none";
      });
    };
  });

  document.querySelectorAll("[data-setup-panel]").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll("[data-setup-panel]").forEach((t) => {
        const match = t === btn;
        t.classList.toggle("active", match);
        document.getElementById(`setup-panel-${t.dataset.setupPanel}`).style.display = match ? "block" : "none";
      });
    };
  });

  document.getElementById("setupCategory").onchange = renderPlateProfilesTable;

  document.getElementById("btnLoadPlate").onclick = async () => {
    try {
      await api("/api/plate/load", {
        method: "POST",
        body: JSON.stringify({
          plate_id: document.getElementById("setupPlateId").value,
          plate_profile_name: S.selectedProfileName,
          folder: document.getElementById("setupFolder").value,
          plate_description: document.getElementById("setupPlateDesc").value,
          scan_description: document.getElementById("setupScanDesc").value,
          experiment_name: document.getElementById("setupExperiment").value || null,
        }),
      });
      await refreshState();
      switchTab("SCAN");
      await snapScanView(S.state.active.well);
      toast("Plate loaded into stage");
    } catch (e) { toast(e.message, true); }
  };

  document.getElementById("viewPlateSelect").onchange = (e) => refreshViewScansForPlate(e.target.value);

  document.getElementById("btnOpenAnalyzeScan").onclick = async () => {
    if (!S.selectedScanIdView) return;
    await api("/api/scan/load_existing", { method: "POST", body: JSON.stringify({ scan_id: S.selectedScanIdView, result_id: S.selectedResultIdView }) });
    await refreshState();
    switchTab("ANALYZE");
  };

  document.getElementById("btnOpenViewResult").onclick = async () => {
    if (!S.selectedScanIdView) return;
    await api("/api/scan/load_existing", { method: "POST", body: JSON.stringify({ scan_id: S.selectedScanIdView, result_id: S.selectedResultIdView }) });
    await refreshState();
    switchTab("RESULTS");
  };

  document.getElementById("btnRunBatch").onclick = async () => {
    if (!S.batchQueue.length) { toast("Queue is empty", true); return; }
    const res = await api("/api/batch/run", {
      method: "POST",
      body: JSON.stringify({
        mode: "analysis",
        items: S.batchQueue.map((q) => ({
          scan_id: q.scan_id,
          well_export: document.getElementById("batchOptWell").checked,
          object_export: document.getElementById("batchOptObj").checked,
          image_export: document.getElementById("batchOptImg").checked,
        })),
        object_format: document.getElementById("batchObjFmt").value,
      }),
    });
    toast(`Batch complete: ${res.files.length} file(s) exported`);
  };

  // Topbar quick actions
  document.getElementById("btnSeedDemo").onclick = async () => {
    toast("Generating 4-day 96-well organoid dataset...");
    await api("/api/demo/seed", { method: "POST", body: "{}" });
    await refreshState();
    switchTab("RESULTS");
    toast("4-day organoid drug-response screen ready!");
  };
  document.getElementById("btnUnloadPlate").onclick = async () => {
    await api("/api/plate/unload", { method: "POST", body: "{}" });
    toast("Carrier ejected — remove plate safely");
  };
  document.getElementById("btnAcquireNextPlate").onclick = () => switchTab("SETUP");
  document.getElementById("btnOpenCalibration").onclick = openCalibrationModal;
  document.getElementById("btnHomeDiscover").onclick = openCalibrationModal;
  document.getElementById("btnDiagnostics").onclick = async () => {
    const res = await api("/api/help/diagnostics", { method: "POST", body: "{}" });
    window.open(`/api/export/download?path=${encodeURIComponent(res.path)}`, "_blank");
    toast("Diagnostic file generated & downloaded");
  };
  document.getElementById("btnToggleAutomation").onclick = async () => {
    await api("/api/automation/toggle", { method: "POST", body: "{}" });
    await refreshState();
  };
  document.getElementById("homePresetSelect").onchange = (e) => {
    document.getElementById("homePresetDesc").textContent = (S.state.assay_presets[e.target.value] || {}).description || "";
  };
  document.getElementById("btnApplyPreset").onclick = async () => {
    const name = document.getElementById("homePresetSelect").value;
    if (!name) return;
    await api("/api/presets/apply", { method: "POST", body: JSON.stringify({ name }) });
    await refreshState();
    switchTab("SCAN");
    toast(`Applied preset: ${name}`);
  };
  document.getElementById("btnScanSaveImg").onclick = () => {
    const src = document.getElementById("scanImage").src;
    if (!src) return;
    const a = document.createElement("a");
    a.href = src;
    a.download = `celigo_scan_${S.state.active.well}.png`;
    a.click();
  };
  document.getElementById("btnNewPlateProfile").onclick = () => openPlateProfileModal(null);
  document.getElementById("btnCopyPlateProfile").onclick = () => {
    const src = S.state.plate_profiles.find((p) => p.name === S.selectedProfileName);
    openPlateProfileModal(src ? { ...src, name: `${src.name} (Copy)` } : null);
  };
  document.getElementById("btnSetupFocusPlate").onclick = async () => {
    toast(`Running Appendix D Setup Focus for ${S.selectedProfileName}...`);
    const res = await api("/api/plate_profiles/setup_focus", { method: "POST", body: JSON.stringify({ name: S.selectedProfileName }) });
    await refreshState();
    await refreshSetupTables();
    toast(`Focus Calibrated: Load Z=${res.load_z_mm} mm, HWAF Z=${res.hwaf_z_mm} mm`);
  };
  document.getElementById("btnOpenPreferences").onclick = async () => {
    const prefs = await api("/api/preferences");
    openModal("Celigo Preferences", `
      <div class="field-row"><label>Acquisition Mode</label>
        <select id="prefAcqMode"><option ${prefs.acquisition_mode === "Compact" ? "selected" : ""}>Compact</option><option ${prefs.acquisition_mode === "Raw" ? "selected" : ""}>Raw</option></select>
      </div>
      <div class="field-row"><label>Export Folder</label><input type="text" id="prefExportDir" value="${prefs.default_export_folder || ""}" style="width:280px;"/></div>
    `, [
      { label: "Cancel", onClick: closeModal },
      {
        label: "Save",
        cls: "btn-primary",
        onClick: async () => {
          await api("/api/preferences", {
            method: "POST",
            body: JSON.stringify({
              acquisition_mode: document.getElementById("prefAcqMode").value,
              default_export_folder: document.getElementById("prefExportDir").value,
            }),
          });
          closeModal();
          toast("Preferences saved");
        },
      },
    ]);
  };

  // SCAN tab controls
  document.getElementById("scanAppSuite").onchange = () => {
    const suite = document.getElementById("scanAppSuite").value;
    const appSel = document.getElementById("scanAppName");
    appSel.innerHTML = "";
    (S.state.applications[suite] || []).forEach((a) => appSel.add(new Option(a, a)));
    pushScanSettings(true);
  };
  document.getElementById("scanAppName").onchange = () => pushScanSettings(true);
  document.getElementById("scanChannelIdx").onchange = syncChannelFormFields;
  ["acqChannelType", "acqIllumination", "acqResolution", "acqFocusOffset", "acqExposureUs", "acqGain", "acqAeagPriority", "acqAeagFreq", "chkOffAxis"].forEach((id) => {
    document.getElementById(id).onchange = () => pushScanSettings(false);
  });

  document.getElementById("btnCustomizeApp").onclick = () => {
    const ss = S.state.scan_settings;
    const chInputs = ss.channels.map((c, i) => `<div class="field-row"><label>Channel ${i + 1}</label><input id="cust_ch_${i}" value="${c.channel_name}"/></div>`).join("");
    const clInputs = ss.custom_class_names.map((c, i) => `<div class="field-row"><label>Class ${i + 1}</label><input id="cust_cl_${i}" value="${c}"/></div>`).join("");
    openModal("Customize Application Names", chInputs + clInputs, [
      { label: "Cancel", onClick: closeModal },
      {
        label: "Apply",
        cls: "btn-primary",
        onClick: async () => {
          ss.channels.forEach((c, i) => { c.channel_name = document.getElementById(`cust_ch_${i}`).value; });
          ss.custom_class_names = ss.custom_class_names.map((_, i) => document.getElementById(`cust_cl_${i}`).value);
          await api("/api/scan/settings", { method: "POST", body: JSON.stringify(ss) });
          closeModal();
          await refreshState();
        },
      },
    ]);
  };

  document.getElementById("btnFocusSetup").onclick = () => {
    const f = S.state.scan_settings.focus;
    openModal("Focus Setup", `
      <div class="field-row"><label>Focus Type</label><select id="fsType"><option>Image Based Auto Focus</option><option>Hardware Auto Focus</option><option>Plate Map</option><option>None</option></select></div>
      <div class="field-row"><label>Focus Mode</label><select id="fsMode"><option>Fine</option><option>CoarseAndFine</option><option>BF-Mode1</option><option>BF-Mode2</option><option>BF-Mode3</option><option>BF-Mode4</option><option>BF-Mode5</option><option>BF-Mode6</option></select></div>
      <div class="field-row"><label>Target Focal Plane</label><select id="fsTarget"><option>Bright Focus</option><option>Dark Focus</option><option>Best Contrast</option></select></div>
      <div class="field-row"><label>Separate Focus Ch</label><input type="checkbox" id="fsSep" ${f.separate_focus_channel ? "checked" : ""}/></div>
    `, [
      { label: "Register Manual", onClick: async () => { await api("/api/scan/z", { method: "POST", body: JSON.stringify({ delta_mm: 0 }) }); closeModal(); toast("Registered manual Z"); } },
      {
        label: "Register Auto",
        cls: "btn-primary",
        onClick: async () => {
          f.focus_type = document.getElementById("fsType").value;
          f.focus_mode = document.getElementById("fsMode").value;
          f.target_focal_plane = document.getElementById("fsTarget").value;
          f.separate_focus_channel = document.getElementById("fsSep").checked;
          await api("/api/scan/settings", { method: "POST", body: JSON.stringify(S.state.scan_settings) });
          closeModal();
          const res = await api("/api/scan/autofocus", { method: "POST", body: JSON.stringify({ channel_index: Number(document.getElementById("scanChannelIdx").value || 0), register: true }) });
          document.getElementById("scanImage").src = `data:image/png;base64,${res.image_b64}`;
          document.getElementById("lblCurrentZ").textContent = res.focus_z_mm.toFixed(4);
          toast(`Registered Auto Z = ${res.focus_z_mm} mm`);
        },
      },
    ]);
    document.getElementById("fsType").value = f.focus_type;
    document.getElementById("fsMode").value = f.focus_mode;
    document.getElementById("fsTarget").value = f.target_focal_plane;
  };

  document.getElementById("btnAdvancedMotion").onclick = () => {
    const m = S.state.scan_settings.motion;
    openModal("Advanced Motion Control Settings", `
      <div class="field-row"><label>Settling Time (min)</label><input type="number" id="motSettle" step="0.1" min="0" value="${m.settling_time_minutes}"/></div>
      <div class="field-row"><label>Stage Motion</label><select id="motMode"><option ${m.stage_motion === "Smooth" ? "selected" : ""}>Smooth</option><option ${m.stage_motion === "Fast" ? "selected" : ""}>Fast</option></select></div>
    `, [
      { label: "Cancel", onClick: closeModal },
      {
        label: "OK",
        cls: "btn-primary",
        onClick: async () => {
          m.settling_time_minutes = Number(document.getElementById("motSettle").value);
          m.stage_motion = document.getElementById("motMode").value;
          await api("/api/scan/settings", { method: "POST", body: JSON.stringify(S.state.scan_settings) });
          closeModal();
        },
      },
    ]);
  };

  document.getElementById("btnAlignmentSetup").onclick = () => {
    openModal("Plate Alignment Setup", `
      <div class="field-row"><label>Alignment Type</label><select id="alType"><option>None</option><option>Single Well</option><option>Four Wells</option></select></div>
    `, [
      { label: "Cancel", onClick: closeModal },
      {
        label: "Align Plate",
        cls: "btn-primary",
        onClick: async () => {
          const mode = document.getElementById("alType").value;
          S.state.scan_settings.motion.plate_alignment_type = mode;
          await api("/api/scan/settings", { method: "POST", body: JSON.stringify(S.state.scan_settings) });
          const res = await api("/api/scan/alignment", { method: "POST", body: JSON.stringify({ mode, well: S.state.active.well }) });
          closeModal();
          toast(`Aligned (${mode}): offset=${res.offset_mm.map((v) => v.toFixed(3)).join(",")} mm`);
        },
      },
    ]);
  };

  document.getElementById("btnZUp").onclick = async () => {
    const step = Number(document.getElementById("zStepSlider").value) * 0.005;
    const res = await api("/api/scan/z", { method: "POST", body: JSON.stringify({ delta_mm: step, channel_index: Number(document.getElementById("scanChannelIdx").value || 0) }) });
    document.getElementById("scanImage").src = `data:image/png;base64,${res.image_b64}`;
    document.getElementById("lblCurrentZ").textContent = res.z_mm.toFixed(4);
  };
  document.getElementById("btnZDown").onclick = async () => {
    const step = Number(document.getElementById("zStepSlider").value) * -0.005;
    const res = await api("/api/scan/z", { method: "POST", body: JSON.stringify({ delta_mm: step, channel_index: Number(document.getElementById("scanChannelIdx").value || 0) }) });
    document.getElementById("scanImage").src = `data:image/png;base64,${res.image_b64}`;
    document.getElementById("lblCurrentZ").textContent = res.z_mm.toFixed(4);
  };
  document.getElementById("btnAutoFocus").onclick = async () => {
    const res = await api("/api/scan/autofocus", { method: "POST", body: JSON.stringify({ channel_index: Number(document.getElementById("scanChannelIdx").value || 0), register: true }) });
    document.getElementById("scanImage").src = `data:image/png;base64,${res.image_b64}`;
    document.getElementById("lblCurrentZ").textContent = res.focus_z_mm.toFixed(4);
    toast(`Autofocus Z=${res.focus_z_mm} mm`);
  };
  document.getElementById("btnFindFocus").onclick = () => document.getElementById("btnAutoFocus").click();
  document.getElementById("btnSetOffset").onclick = async () => {
    const res = await api("/api/scan/autofocus", { method: "POST", body: JSON.stringify({ channel_index: Number(document.getElementById("scanChannelIdx").value || 0), register: false }) });
    await refreshState();
    toast("Channel focus offset updated");
  };
  document.getElementById("btnAutoCalc").onclick = async () => {
    const res = await api("/api/scan/autocalc", { method: "POST", body: JSON.stringify({ channel_index: Number(document.getElementById("scanChannelIdx").value || 0) }) });
    document.getElementById("scanImage").src = `data:image/png;base64,${res.image_b64}`;
    await refreshState();
    toast(`Auto Calc: ${res.exposure_us} µs, Gain ${res.gain}`);
  };

  document.getElementById("btnSnapCam").onclick = () => snapScanView(S.state.active.well);
  document.getElementById("btnLiveCam").onclick = () => {
    const btn = document.getElementById("btnLiveCam");
    if (S.liveTimer) {
      clearInterval(S.liveTimer);
      S.liveTimer = null;
      btn.classList.remove("active");
    } else {
      btn.classList.add("active");
      snapScanView(S.state.active.well);
      S.liveTimer = setInterval(() => snapScanView(S.state.active.well), 800);
    }
  };
  document.getElementById("btnScaleBarToggle").onclick = () => {
    const sb = document.getElementById("scanScaleBar");
    sb.style.display = sb.style.display === "none" ? "block" : "none";
  };
  document.getElementById("btnScanCenterImg").onclick = () => {
    S.viewTransforms.scan = { scale: 0.45, tx: 0, ty: 0 };
    document.getElementById("scanViewport")._applyTransform();
  };
  document.getElementById("scanZoomSlider").oninput = (e) => {
    S.viewTransforms.scan.scale = Number(e.target.value);
    document.getElementById("scanViewport")._applyTransform();
    document.getElementById("scanZoomVal").textContent = `${(1.054 / S.viewTransforms.scan.scale).toFixed(2)} µm/px`;
  };

  document.getElementById("btnScanModeNav").onclick = () => {
    S.scanMode = "Navigation";
    document.getElementById("btnScanModeNav").classList.add("active");
    document.getElementById("btnScanModeSel").classList.remove("active");
  };
  document.getElementById("btnScanModeSel").onclick = () => {
    S.scanMode = "Selection";
    document.getElementById("btnScanModeSel").classList.add("active");
    document.getElementById("btnScanModeNav").classList.remove("active");
  };
  document.getElementById("samplingSlider").onchange = async (e) => {
    const val = Number(e.target.value);
    const maxV = Number(e.target.max);
    S.state.scan_settings.sampling_fovs = val >= maxV ? null : val;
    await api("/api/scan/settings", { method: "POST", body: JSON.stringify(S.state.scan_settings) });
    renderScanFovGrid();
  };

  document.getElementById("btnStartScan").onclick = async () => {
    if (S.liveTimer) document.getElementById("btnLiveCam").click();
    await api("/api/scan/start", { method: "POST", body: JSON.stringify({ description: document.getElementById("setupScanDesc").value }) });
    switchTab("ANALYZE");
    clearInterval(S.scanPollTimer);
    S.scanPollTimer = setInterval(async () => {
      const st = await api("/api/state");
      S.state = st;
      const p = st.scan_progress;
      document.getElementById("scanProgressText").textContent = `Scan: ${p.percent}% (${p.message})`;
      document.getElementById("scanProgressBar").style.width = `${p.percent}%`;
      if (!p.running) {
        clearInterval(S.scanPollTimer);
        await refreshState();
        await refreshAnalyzeImage();
        toast("Scan finished!");
      }
    }, 350);
  };
  document.getElementById("btnStopScan").onclick = () => api("/api/scan/stop", { method: "POST", body: "{}" });

  // Save/Load Experiment & Create Project
  function openSaveExperiment() {
    openModal("Specify Experiment Name", `<div class="field-row"><label>Experiment Name</label><input id="expNameIn" value="Organoid_Experiment_1" style="width:240px"/></div>`, [
      { label: "Cancel", onClick: closeModal },
      {
        label: "Save",
        cls: "btn-primary",
        onClick: async () => {
          await api("/api/db/save_experiment", { method: "POST", body: JSON.stringify({ name: document.getElementById("expNameIn").value }) });
          closeModal();
          await refreshState();
          toast("Experiment saved");
        },
      },
    ]);
  }
  document.getElementById("btnSaveExpScan").onclick = openSaveExperiment;
  document.getElementById("btnSaveExpAnalyze").onclick = openSaveExperiment;

  document.getElementById("btnLoadExpScan").onclick = async () => {
    const exps = await api("/api/db/experiments");
    const opts = exps.experiments.map((e) => `<option value="${e.name}">${e.name}</option>`).join("");
    openModal("Select Experiment to Load", `<div class="field-row"><label>Experiment</label><select id="loadExpSel" style="width:260px">${opts}</select></div>`, [
      { label: "Cancel", onClick: closeModal },
      {
        label: "Load",
        cls: "btn-primary",
        onClick: async () => {
          await api("/api/db/load_experiment", { method: "POST", body: JSON.stringify({ name: document.getElementById("loadExpSel").value }) });
          closeModal();
          await refreshState();
          toast("Experiment loaded");
        },
      },
    ]);
  };

  function openCreateProject() {
    openModal("Create Project", `
      <div class="field-row"><label>Project Name</label><input id="projNameIn" value="Organoid_Screening_Project" style="width:240px"/></div>
      <div class="field-row"><label>Description</label><input id="projDescIn" value="96-well ULA organoid screen" style="width:240px"/></div>
    `, [
      { label: "Cancel", onClick: closeModal },
      {
        label: "Save Project",
        cls: "btn-primary",
        onClick: async () => {
          await api("/api/db/save_project", { method: "POST", body: JSON.stringify({ name: document.getElementById("projNameIn").value, description: document.getElementById("projDescIn").value }) });
          closeModal();
          toast("Project saved to database");
        },
      },
    ]);
  }
  document.getElementById("btnCreateProjScan").onclick = openCreateProject;
  document.getElementById("btnCreateProjAnalyze").onclick = openCreateProject;

  // ANALYZE tab controls
  document.getElementById("btnRunPreviewAnalyze").onclick = runPreviewAnalyze;
  document.getElementById("btnExportCasXml").onclick = async () => {
    await pushAnalysisSettings();
    const res = await api("/api/analyze/export_xml", { method: "POST", body: "{}" });
    window.open(`/api/export/download?path=${encodeURIComponent(res.path)}`, "_blank");
    toast("Exported Analysis Settings XML (.cas)");
  };
  document.getElementById("btnTogglePreviewBox").onclick = () => {
    const c = document.getElementById("floatingPreviewCard");
    c.style.display = c.style.display === "none" ? "block" : "none";
    if (c.style.display === "block") runPreviewAnalyze();
  };
  document.getElementById("anImageModeSelect").onchange = refreshAnalyzeImage;
  document.getElementById("anOverlayShapeSelect").onchange = refreshAnalyzeImage;
  document.getElementById("btnAnOverlayToggle").onclick = (e) => {
    S.anOverlayOn = !S.anOverlayOn;
    e.target.classList.toggle("active", S.anOverlayOn);
    e.target.textContent = S.anOverlayOn ? "Overlay On" : "Overlay Off";
    refreshAnalyzeImage();
  };
  document.getElementById("btnAnWellMaskToggle").onclick = (e) => {
    S.anWellMaskOn = !S.anWellMaskOn;
    e.target.classList.toggle("active", S.anWellMaskOn);
    refreshAnalyzeImage();
  };
  document.getElementById("btnAnCenter").onclick = () => {
    S.viewTransforms.analyze = { scale: 0.55, tx: 0, ty: 0 };
    document.getElementById("analyzeViewport")._applyTransform();
  };
  document.getElementById("anZoomSlider").oninput = (e) => {
    S.viewTransforms.analyze.scale = Number(e.target.value);
    document.getElementById("analyzeViewport")._applyTransform();
  };
  document.getElementById("btnStartFullAnalysis").onclick = async () => {
    await pushAnalysisSettings();
    await api("/api/analyze/start", { method: "POST", body: JSON.stringify({ description: S.state.analysis_settings.name }) });
    clearInterval(S.analyzePollTimer);
    S.analyzePollTimer = setInterval(async () => {
      const st = await api("/api/state");
      S.state = st;
      const p = st.analysis_progress;
      document.getElementById("analyzeProgressText").textContent = `Analysis: ${p.percent}% (${p.message})`;
      document.getElementById("analyzeProgressBar").style.width = `${p.percent}%`;
      if (!p.running) {
        clearInterval(S.analyzePollTimer);
        await refreshState();
        switchTab("RESULTS");
        toast("Plate analysis complete!");
      }
    }, 300);
  };

  // GATE tab controls
  document.querySelectorAll("[data-gate-view]").forEach((b) => {
    b.onclick = () => {
      S.gateView = b.dataset.gateView;
      document.querySelectorAll("[data-gate-view]").forEach((x) => x.classList.toggle("active", x === b));
      renderGateLeftPane();
    };
  });
  document.querySelectorAll("[data-gate-tool]").forEach((b) => {
    b.onclick = () => {
      window.OPENCELIGO_GATE_TOOL = b.dataset.gateTool;
      document.querySelectorAll("[data-gate-tool]").forEach((x) => x.classList.toggle("active", x === b));
    };
  });
  document.getElementById("btnPlotGrid1").onclick = () => {
    S.gateGridCols = 1;
    document.getElementById("btnPlotGrid1").classList.add("active");
    document.getElementById("btnPlotGrid4").classList.remove("active");
    renderGatePlots();
  };
  document.getElementById("btnPlotGrid4").onclick = () => {
    S.gateGridCols = 4;
    document.getElementById("btnPlotGrid4").classList.add("active");
    document.getElementById("btnPlotGrid1").classList.remove("active");
    renderGatePlots();
  };
  document.getElementById("btnAddPlot").onclick = () => {
    const cs = S.state.classification_settings;
    const objs = (S.gateData && S.gateData.objects) || [];
    const params = objs.length ? Object.keys(objs[0]).filter((k) => typeof objs[0][k] === "number" && k !== "Object ID") : ["Area (um^2)", "Diameter (um)", "Form Factor", "Smoothness", "Mean Intensity"];
    const popOpts = Object.keys(cs.populations).map((p) => `<option value="${p}">${p}</option>`).join("");
    const paramOpts = params.map((p) => `<option value="${p}">${p}</option>`).join("");
    openModal("Add Plot", `
      <div class="field-row"><label>Source Population</label><select id="apPop">${popOpts}</select></div>
      <div class="field-row"><label>Plot Type</label><select id="apType"><option>Scatter Plot</option><option>Histogram Plot</option></select></div>
      <div class="field-row"><label>Parameter 1 (X)</label><select id="apX">${paramOpts}</select></div>
      <div class="field-row"><label>Parameter 2 (Y)</label><select id="apY">${paramOpts}</select></div>
    `, [
      { label: "Cancel", onClick: closeModal },
      {
        label: "OK",
        cls: "btn-primary",
        onClick: async () => {
          const pid = `plot_${Date.now()}`;
          const ptype = document.getElementById("apType").value;
          cs.plots.push({
            plot_id: pid,
            source_population_id: document.getElementById("apPop").value,
            plot_type: ptype,
            x_param: document.getElementById("apX").value,
            y_param: ptype === "Scatter Plot" ? document.getElementById("apY").value : null,
            x_auto: true, y_auto: true, x_min: 0, x_max: 1000, y_min: 0, y_max: 1000,
            x_log: false, y_log: false, x_log_base: 10, y_log_base: 10,
            point_shape: "Ellipse", point_size: 4, point_color: "#1d4ed8",
          });
          S.selectedPlotId = pid;
          await api("/api/gate/settings", { method: "POST", body: JSON.stringify(cs) });
          closeModal();
          await refreshGateEvaluation();
        },
      },
    ]);
    if (params.includes("Area (um^2)")) document.getElementById("apX").value = "Area (um^2)";
    if (params.includes("Smoothness")) document.getElementById("apY").value = "Smoothness";
    else if (params.length > 1) document.getElementById("apY").value = params[1];
  };
  document.getElementById("btnAddLogicalPop").onclick = () => {
    const cs = S.state.classification_settings;
    const popList = Object.keys(cs.populations).join(", ");
    openModal("New Logical Population", `
      <div class="field-row"><label>Name</label><input id="lpName" value="LargeSmooth"/></div>
      <div class="field-row"><label>Expression</label><input id="lpExpr" placeholder="Pop 1 AND Pop 2" style="width:240px"/></div>
      <div style="font-size:11px;color:var(--ink-muted);">Available: ${popList} · Operators: AND, OR, XOR, NOT, ( )</div>
    `, [
      { label: "Cancel", onClick: closeModal },
      {
        label: "OK",
        cls: "btn-primary",
        onClick: async () => {
          const name = document.getElementById("lpName").value.trim();
          cs.populations[name] = {
            pop_id: name, name, source_label: document.getElementById("lpExpr").value,
            color: "#7c3aed", is_logical: true, logical_expression: document.getElementById("lpExpr").value, assigned_classes: [],
          };
          await api("/api/gate/settings", { method: "POST", body: JSON.stringify(cs) });
          closeModal();
          await refreshGateEvaluation();
        },
      },
    ]);
  };
  document.getElementById("btnDeleteGate").onclick = async () => {
    const cs = S.state.classification_settings;
    cs.gates = cs.gates.filter((g) => g.plot_id !== S.selectedPlotId);
    await api("/api/gate/settings", { method: "POST", body: JSON.stringify(cs) });
    await refreshGateEvaluation();
  };
  document.getElementById("btnDeletePlot").onclick = async () => {
    const cs = S.state.classification_settings;
    cs.plots = cs.plots.filter((p) => p.plot_id !== S.selectedPlotId);
    cs.gates = cs.gates.filter((g) => g.plot_id !== S.selectedPlotId);
    S.selectedPlotId = cs.plots[0]?.plot_id || null;
    await api("/api/gate/settings", { method: "POST", body: JSON.stringify(cs) });
    await refreshGateEvaluation();
  };
  document.getElementById("btnModifyPlotSettings").onclick = () => {
    const cs = S.state.classification_settings;
    const plot = cs.plots.find((p) => p.plot_id === S.selectedPlotId) || cs.plots[0];
    if (!plot) return;
    openModal("Plot Settings (Section 8.4.2)", `
      <div class="field-row"><label>X Logarithmic</label><input type="checkbox" id="psXLog" ${plot.x_log ? "checked" : ""}/></div>
      <div class="field-row"><label>Y Logarithmic</label><input type="checkbox" id="psYLog" ${plot.y_log ? "checked" : ""}/></div>
      <div class="field-row"><label>X Auto Bounds</label><input type="checkbox" id="psXAuto" ${plot.x_auto ? "checked" : ""}/></div>
      <div class="field-row"><label>X Min / Max</label><div style="display:flex;gap:4px;"><input type="number" id="psXMin" value="${plot.x_min}" style="width:74px"/><input type="number" id="psXMax" value="${plot.x_max}" style="width:74px"/></div></div>
      <div class="field-row"><label>Point Shape</label><select id="psShape"><option ${plot.point_shape === "Ellipse" ? "selected" : ""}>Ellipse</option><option ${plot.point_shape === "Rectangle" ? "selected" : ""}>Rectangle</option></select></div>
      <div class="field-row"><label>Point Size</label><input type="number" id="psSize" min="2" max="12" value="${plot.point_size || 4}"/></div>
      <div class="field-row"><label>Point Color</label><input type="color" id="psColor" value="${plot.point_color || "#1d4ed8"}"/></div>
    `, [
      { label: "Cancel", onClick: closeModal },
      {
        label: "Apply",
        cls: "btn-primary",
        onClick: async () => {
          plot.x_log = document.getElementById("psXLog").checked;
          plot.y_log = document.getElementById("psYLog").checked;
          plot.x_auto = document.getElementById("psXAuto").checked;
          plot.x_min = Number(document.getElementById("psXMin").value);
          plot.x_max = Number(document.getElementById("psXMax").value);
          plot.point_shape = document.getElementById("psShape").value;
          plot.point_size = Number(document.getElementById("psSize").value);
          plot.point_color = document.getElementById("psColor").value;
          await api("/api/gate/settings", { method: "POST", body: JSON.stringify(cs) });
          closeModal();
          await refreshGateEvaluation();
        },
      },
    ]);
  };
  document.getElementById("btnCopyPlotPng").onclick = () => {
    const c = document.querySelector("#gatePlotsContainer canvas");
    if (!c) return;
    const a = document.createElement("a");
    a.href = c.toDataURL("image/png");
    a.download = `celigo_gate_plot_${S.state.active.well}.png`;
    a.click();
    toast("Plot PNG downloaded");
  };
  document.getElementById("btnExportCcsXml").onclick = async () => {
    const res = await api("/api/gate/export_xml", { method: "POST", body: "{}" });
    window.open(`/api/export/download?path=${encodeURIComponent(res.path)}`, "_blank");
    toast("Exported Classification Settings XML (.ccs)");
  };
  document.getElementById("btnGateOverlayToggle").onclick = (e) => {
    e.target.classList.toggle("active");
    refreshGateEvaluation();
  };
  document.getElementById("btnStartAnalysisFromGate").onclick = () => document.getElementById("btnStartFullAnalysis").click();

  // RESULTS tab controls
  document.querySelectorAll("[data-res-mode]").forEach((b) => {
    b.onclick = () => {
      S.resultsMode = b.dataset.resMode;
      document.querySelectorAll("[data-res-mode]").forEach((x) => x.classList.toggle("active", x === b));
      document.getElementById("resHeatmapControls").style.display = S.resultsMode === "Heatmap" ? "block" : "none";
      renderResultsPlateGrid();
    };
  });
  ["hmMode", "hmMin", "hmMax"].forEach((id) => {
    document.getElementById(id).onchange = renderResultsPlateGrid;
  });
  document.getElementById("resMetricList").onchange = () => {
    autoRangeHeatmapForMetric();
    renderResultsPlateGrid();
  };
  document.getElementById("btnResMeasToggle").onclick = (e) => {
    S.resultsMeasurementsOn = !S.resultsMeasurementsOn;
    e.target.classList.toggle("active", S.resultsMeasurementsOn);
    e.target.textContent = S.resultsMeasurementsOn ? "On" : "Off";
    renderResultsPlateGrid();
  };
  document.querySelectorAll("[data-info-tab]").forEach((b) => {
    b.onclick = () => {
      S.resultsInfoTab = b.dataset.infoTab;
      document.querySelectorAll("[data-info-tab]").forEach((x) => x.classList.toggle("active", x === b));
      renderResultsInfoBox();
    };
  });
  document.getElementById("resScanSelect").onchange = async (e) => {
    await api("/api/scan/load_existing", { method: "POST", body: JSON.stringify({ scan_id: e.target.value }) });
    await refreshState();
    await refreshResultsTab();
  };
  document.getElementById("resResultSelect").onchange = async (e) => {
    await api("/api/scan/load_existing", { method: "POST", body: JSON.stringify({ scan_id: S.state.active.scan_id, result_id: e.target.value }) });
    await refreshState();
    await refreshResultsTab();
  };
  document.getElementById("btnDeleteScanRes").onclick = async () => {
    if (!S.state.active.scan_id || !confirm("Delete this scan and all its results?")) return;
    await api("/api/db/delete_scan", { method: "POST", body: JSON.stringify({ scan_id: S.state.active.scan_id }) });
    await refreshState();
    await refreshResultsTab();
    toast("Scan deleted");
  };
  document.getElementById("btnDeleteResultRes").onclick = async () => {
    if (!S.state.active.result_id || !confirm("Delete this scan result?")) return;
    await api("/api/db/delete_result", { method: "POST", body: JSON.stringify({ result_id: S.state.active.result_id }) });
    await refreshState();
    await refreshResultsTab();
    toast("Scan result deleted");
  };
  document.getElementById("btnBackToScan").onclick = () => {
    document.getElementById("resultsWellDetailView").style.display = "none";
    document.getElementById("resultsPlateView").style.display = "block";
  };
  document.getElementById("btnDetailOverlayToggle").onclick = (e) => {
    e.target.classList.toggle("active");
    openWellDetailView(S.state.active.well);
  };

  // Exports
  document.getElementById("btnExportWellCsv").onclick = () => {
    openModal("Export Well-Level Data", `
      <div class="field-row"><label>CSV Layout</label><select id="expCsvLayout"><option>Tabular (*.csv)</option><option>Plate based (*.csv)</option></select></div>
    `, [
      { label: "Cancel", onClick: closeModal },
      {
        label: "Export & Download",
        cls: "btn-primary",
        onClick: async () => {
          const res = await api("/api/export/bundle", { method: "POST", body: JSON.stringify({ export_well: true, well_format: document.getElementById("expCsvLayout").value }) });
          closeModal();
          res.files.forEach((f) => window.open(`/api/export/download?path=${encodeURIComponent(f)}`, "_blank"));
          toast("Well-level CSV exported");
        },
      },
    ]);
  };
  document.getElementById("btnExportObjectData").onclick = () => {
    openModal("Export Object-Level Data", `
      <div class="field-row"><label>Format</label><select id="expObjFmt"><option>CSV</option><option>FCS</option><option>Multiple FCS</option><option>ICE (with images)</option><option>ACS</option></select></div>
    `, [
      { label: "Cancel", onClick: closeModal },
      {
        label: "Export & Download",
        cls: "btn-primary",
        onClick: async () => {
          const res = await api("/api/export/bundle", { method: "POST", body: JSON.stringify({ export_well: false, export_object: true, object_format: document.getElementById("expObjFmt").value }) });
          closeModal();
          res.files.forEach((f) => window.open(`/api/export/download?path=${encodeURIComponent(f)}`, "_blank"));
          toast("Object-level bundle exported");
        },
      },
    ]);
  };
  document.getElementById("btnExportImages").onclick = () => {
    openModal("Export Plate Images", `
      <div class="field-row"><label>Image Format</label><select id="expImgFmt"><option>TIFF</option><option>PNG</option><option>JPEG</option><option>BMP</option></select></div>
    `, [
      { label: "Cancel", onClick: closeModal },
      {
        label: "Export",
        cls: "btn-primary",
        onClick: async () => {
          const res = await api("/api/export/bundle", { method: "POST", body: JSON.stringify({ export_well: false, export_images: true, image_format: document.getElementById("expImgFmt").value }) });
          closeModal();
          toast(`Exported ${res.files.length} stitched well images`);
        },
      },
    ]);
  };

  // Growth Tracking 4PL Report
  document.getElementById("btnOpenReports").onclick = () => {
    document.getElementById("resultsPlateView").style.display = "none";
    document.getElementById("resultsReportsView").style.display = "block";
    document.getElementById("btnGenerateGrowthReport").click();
  };
  document.getElementById("btnBackFromReports").onclick = () => {
    document.getElementById("resultsReportsView").style.display = "none";
    document.getElementById("resultsPlateView").style.display = "block";
  };
  document.getElementById("btnGenerateGrowthReport").onclick = async () => {
    if (!S.state.active.plate_db_id) return;
    const scList = await api(`/api/db/scans?plate_db_id=${encodeURIComponent(S.state.active.plate_db_id)}`);
    const resultIds = [];
    for (const sc of scList.scans) {
      const rr = await api(`/api/db/scan_results?scan_id=${encodeURIComponent(sc.id)}`);
      if (rr.results.length) resultIds.push(rr.results[0].id);
    }
    if (!resultIds.length) { toast("Analyze at least one scan first", true); return; }
    const rep = await api("/api/results/report_growth", {
      method: "POST",
      body: JSON.stringify({ result_ids: resultIds, metric: document.getElementById("reportMetricSelect").value }),
    });
    if (rep.error) { toast(rep.error, true); return; }
    const c = rep.combined;
    document.getElementById("growthFitEquation").textContent =
      `Y = (${c.a.toFixed(1)} - ${c.d.toFixed(1)}) / (1 + (X/${c.c.toFixed(1)})^${c.b.toFixed(2)}) + ${c.d.toFixed(1)} · R² = ${c.r_squared}`;
    window.OpenCeligoPlots.renderGrowthChart(document.getElementById("growthChartCanvas"), rep);
    const mini = document.getElementById("reportMiniPlate");
    mini.innerHTML = "";
    const prof = S.state.active.plate_profile;
    mini.style.gridTemplateColumns = `repeat(${Math.min(12, prof.cols)}, minmax(32px, 1fr))`;
    const allVals = Object.values(rep.per_well || {}).flatMap((w) => w.values || []);
    const gMax = Math.max(1, ...allVals);
    for (let r = 0; r < prof.rows; r++) {
      for (let c_i = 0; c_i < prof.cols; c_i++) {
        const wname = wellName(prof.rows, prof.cols, r, c_i);
        const wfit = (rep.per_well || {})[wname];
        const cell = document.createElement("div");
        cell.style.cssText = "border:1px solid var(--line-rule);border-radius:3px;padding:2px;background:var(--bg-white);text-align:center;";
        if (wfit && wfit.values.length) {
          const pts = wfit.values.map((v, idx) => {
            const x = (idx / Math.max(1, wfit.values.length - 1)) * 34 + 2;
            const y = 20 - (v / gMax) * 16;
            return `${x.toFixed(1)},${y.toFixed(1)}`;
          }).join(" ");
          cell.innerHTML = `<div style="font-size:8px;color:var(--ink-muted)">${wname}</div><svg width="38" height="22"><polyline fill="none" stroke="#2d5a3c" stroke-width="1.5" points="${pts}"/></svg>`;
          cell.style.cursor = "pointer";
          cell.onclick = async () => {
            const wrep = await api("/api/results/report_growth", {
              method: "POST",
              body: JSON.stringify({ result_ids: resultIds, metric: document.getElementById("reportMetricSelect").value, well_name: wname }),
            });
            window.OpenCeligoPlots.renderGrowthChart(document.getElementById("growthChartCanvas"), wrep);
          };
        } else {
          cell.innerHTML = `<div style="font-size:8px;color:#ccc">${wname}</div>`;
        }
        mini.appendChild(cell);
      }
    }
    // Also render Object-Level Data Report histogram for active well
    try {
      const ev = await api(`/api/gate/evaluate?well=${encodeURIComponent(S.state.active.well)}`);
      window.OpenCeligoPlots.renderObjectReportChart(
        document.getElementById("objectReportCanvas"),
        ev.objects || [],
        document.getElementById("objReportParamSelect").value
      );
    } catch (_) {}
  };
  document.getElementById("objReportParamSelect").onchange = () => document.getElementById("btnGenerateGrowthReport").click();

  await refreshState();
});

function openPlateProfileModal(template) {
  const t = template || {
    name: "Custom 96-Well Plate",
    category: "96-Well",
    manufacturer: "Custom",
    wells: 96,
    rows: 8,
    cols: 12,
    well_type: "Clear",
    support_status: "Supported",
    a1_x_mm: 14.38,
    a1_y_mm: 11.24,
    pitch_x_mm: 9.0,
    pitch_y_mm: 9.0,
    well_diameter_mm: 6.86,
    bottom_type: "flat",
    well_shape: "circle",
  };
  openModal("Plate Profile Wizard (Appendix D)", `
    <div class="field-row"><label>Profile Name</label><input id="ppName" value="${t.name}" style="width:260px"/></div>
    <div class="field-row"><label>Category</label><select id="ppCat">${S.state.plate_categories.map((c) => `<option ${c === t.category ? "selected" : ""}>${c}</option>`).join("")}</select></div>
    <div class="field-row"><label>Manufacturer</label><input id="ppMfr" value="${t.manufacturer}"/></div>
    <div class="field-row"><label>Rows / Cols</label><div style="display:flex;gap:4px;"><input type="number" id="ppRows" value="${t.rows}" style="width:74px"/><input type="number" id="ppCols" value="${t.cols}" style="width:74px"/></div></div>
    <div class="field-row"><label>A1 X / Y (mm)</label><div style="display:flex;gap:4px;"><input type="number" step="0.01" id="ppA1X" value="${t.a1_x_mm}" style="width:74px"/><input type="number" step="0.01" id="ppA1Y" value="${t.a1_y_mm}" style="width:74px"/></div></div>
    <div class="field-row"><label>Pitch X / Y (mm)</label><div style="display:flex;gap:4px;"><input type="number" step="0.01" id="ppPX" value="${t.pitch_x_mm}" style="width:74px"/><input type="number" step="0.01" id="ppPY" value="${t.pitch_y_mm}" style="width:74px"/></div></div>
    <div class="field-row"><label>Well Dia (mm)</label><input type="number" step="0.01" id="ppDia" value="${t.well_diameter_mm}"/></div>
  `, [
    { label: "Cancel", onClick: closeModal },
    {
      label: "Save Profile",
      cls: "btn-primary",
      onClick: async () => {
        const rows = Number(document.getElementById("ppRows").value);
        const cols = Number(document.getElementById("ppCols").value);
        const payload = {
          ...t,
          name: document.getElementById("ppName").value,
          category: document.getElementById("ppCat").value,
          manufacturer: document.getElementById("ppMfr").value,
          rows,
          cols,
          wells: rows * cols,
          a1_x_mm: Number(document.getElementById("ppA1X").value),
          a1_y_mm: Number(document.getElementById("ppA1Y").value),
          pitch_x_mm: Number(document.getElementById("ppPX").value),
          pitch_y_mm: Number(document.getElementById("ppPY").value),
          well_diameter_mm: Number(document.getElementById("ppDia").value),
        };
        await api("/api/plate_profiles/save", { method: "POST", body: JSON.stringify(payload) });
        S.selectedProfileName = payload.name;
        closeModal();
        await refreshState();
        await refreshSetupTables();
        toast(`Saved custom plate profile ${payload.name}`);
      },
    },
  ]);
}

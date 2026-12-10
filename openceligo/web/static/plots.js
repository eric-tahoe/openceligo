/* OpenCeligo — Light-Mode Cytometry Gating Plots & 4PL Growth Tracking Renderer */

(function (global) {
  function getAxisBounds(values, isLog, auto, fixedMin, fixedMax) {
    if (!values.length) return { min: 0, max: 100 };
    if (!auto) return { min: fixedMin, max: fixedMax };
    let lo = Math.min(...values);
    let hi = Math.max(...values);
    if (isLog) {
      lo = Math.max(0.1, lo);
      hi = Math.max(lo * 2, hi);
    }
    if (Math.abs(hi - lo) < 1e-6) {
      lo -= 1;
      hi += 1;
    }
    const pad = (hi - lo) * 0.08;
    return { min: isLog ? lo : lo - pad, max: hi + pad };
  }

  function renderPlotCanvas(canvas, plot, objects, gates, popSets, populations, onGateDrawn, onGateDoubleClick) {
    const ctx = canvas.getContext("2d");
    const rect = canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const W = Math.max(300, Math.round((rect.width || 420) * dpr));
    const H = Math.max(200, Math.round((rect.height || 240) * dpr));
    canvas.width = W;
    canvas.height = H;
    ctx.save();
    ctx.scale(dpr, dpr);
    const w = W / dpr;
    const h = H / dpr;

    const padL = 52, padR = 16, padT = 26, padB = 34;
    const pw = w - padL - padR;
    const ph = h - padT - padB;

    // Light crisp gallery card background
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, w, h);

    const txVal = (v, isLog, base) => {
      if (!isLog) return v;
      const b = Math.max(2, base || 10);
      return Math.log(Math.max(1e-3, v)) / Math.log(b);
    };
    const invVal = (lv, isLog, base) => {
      if (!isLog) return lv;
      const b = Math.max(2, base || 10);
      return Math.pow(b, lv);
    };

    const srcIndices = (popSets[plot.source_population_id] && popSets[plot.source_population_id].indices) || objects.map((_, i) => i);
    const xsRaw = srcIndices.map((i) => Number(objects[i]?.[plot.x_param] ?? 0));
    const ysRaw = plot.y_param ? srcIndices.map((i) => Number(objects[i]?.[plot.y_param] ?? 0)) : [];
    const xs = xsRaw.map((v) => txVal(v, plot.x_log, plot.x_log_base));
    const ys = ysRaw.map((v) => txVal(v, plot.y_log, plot.y_log_base));

    const xb = getAxisBounds(xs, false, plot.x_auto, txVal(plot.x_min, plot.x_log, plot.x_log_base), txVal(plot.x_max, plot.x_log, plot.x_log_base));
    const mapX = (v) => padL + ((txVal(v, plot.x_log, plot.x_log_base) - xb.min) / Math.max(1e-9, xb.max - xb.min)) * pw;
    const unmapX = (px) => invVal(xb.min + ((px - padL) / Math.max(1, pw)) * (xb.max - xb.min), plot.x_log, plot.x_log_base);

    // Title
    ctx.fillStyle = "#141212";
    ctx.font = "600 11px sans-serif";
    ctx.textAlign = "center";
    const title = plot.plot_type === "Histogram Plot"
      ? `${plot.x_param} Histogram (${plot.source_population_id})`
      : `${plot.y_param} vs ${plot.x_param} (${plot.source_population_id})`;
    ctx.fillText(title, padL + pw / 2, 16);

    // Gridlines
    ctx.strokeStyle = "#ebe8e0";
    ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
      const gx = padL + (pw * i) / 4;
      const gy = padT + (ph * i) / 4;
      ctx.beginPath(); ctx.moveTo(gx, padT); ctx.lineTo(gx, padT + ph); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(padL, gy); ctx.lineTo(padL + pw, gy); ctx.stroke();
    }

    let yb = { min: 0, max: 10 };
    if (plot.plot_type === "Histogram Plot") {
      const nBins = 28;
      const bins = new Array(nBins).fill(0);
      xs.forEach((v) => {
        const b = Math.min(nBins - 1, Math.max(0, Math.floor(((v - xb.min) / Math.max(1e-9, xb.max - xb.min)) * nBins)));
        bins[b]++;
      });
      const maxC = Math.max(1, ...bins);
      yb = { min: 0, max: maxC * 1.15 };
      const barW = pw / nBins;
      ctx.fillStyle = "rgba(29, 78, 216, 0.28)";
      ctx.strokeStyle = "#1d4ed8";
      ctx.lineWidth = 1;
      bins.forEach((cnt, i) => {
        const bh = (cnt / yb.max) * ph;
        ctx.fillRect(padL + i * barW, padT + ph - bh, Math.max(1, barW - 1), bh);
      });
    } else {
      yb = getAxisBounds(ys, false, plot.y_auto, txVal(plot.y_min, plot.y_log, plot.y_log_base), txVal(plot.y_max, plot.y_log, plot.y_log_base));
    }

    const mapY = (v) => padT + ph - ((txVal(v, plot.y_log, plot.y_log_base) - yb.min) / Math.max(1e-9, yb.max - yb.min)) * ph;
    const unmapY = (py) => invVal(yb.min + ((padT + ph - py) / Math.max(1, ph)) * (yb.max - yb.min), plot.y_log, plot.y_log_base);

    if (plot.plot_type === "Scatter Plot") {
      const sz = Math.max(2, plot.point_size || 4);
      srcIndices.forEach((objIdx, k) => {
        const px = mapX(xsRaw[k]);
        const py = mapY(ysRaw[k]);
        if (px < padL || px > padL + pw || py < padT || py > padT + ph) return;
        ctx.fillStyle = plot.point_color || "#1d4ed8";
        if (plot.point_shape === "Rectangle") {
          ctx.fillRect(px - sz * 0.65, py - sz * 0.65, sz * 1.3, sz * 1.3);
        } else {
          ctx.beginPath();
          ctx.arc(px, py, sz * 0.65, 0, Math.PI * 2);
          ctx.fill();
        }
      });
    }

    // Draw Gates
    const plotGates = gates.filter((g) => g.plot_id === plot.plot_id);
    plotGates.forEach((g) => {
      const pop = populations[g.output_population_ids[0]];
      const col = (pop && pop.color) || "#e84a27";
      ctx.save();
      ctx.strokeStyle = col;
      ctx.fillStyle = col + "22";
      ctx.lineWidth = 1.6;
      const p = g.params || {};
      if (g.gate_type === "range") {
        const x0 = Math.max(padL, mapX(p.x_min));
        const x1 = Math.min(padL + pw, mapX(p.x_max));
        ctx.fillRect(x0, padT, x1 - x0, ph);
        ctx.strokeRect(x0, padT, x1 - x0, ph);
      } else if (g.gate_type === "splitter") {
        (p.splitters || []).forEach((sv) => {
          const sx = mapX(sv);
          ctx.beginPath(); ctx.moveTo(sx, padT); ctx.lineTo(sx, padT + ph); ctx.stroke();
        });
      } else if (g.gate_type === "quadrant") {
        const qx = mapX(p.x), qy = mapY(p.y);
        ctx.beginPath(); ctx.moveTo(qx, padT); ctx.lineTo(qx, padT + ph); ctx.stroke();
        ctx.beginPath(); ctx.moveTo(padL, qy); ctx.lineTo(padL + pw, qy); ctx.stroke();
      } else if (g.gate_type === "rectangle") {
        const x0 = mapX(Math.min(p.x_min, p.x_max)), x1 = mapX(Math.max(p.x_min, p.x_max));
        const y0 = mapY(Math.max(p.y_min, p.y_max)), y1 = mapY(Math.min(p.y_min, p.y_max));
        ctx.fillRect(x0, y0, x1 - x0, y1 - y0);
        ctx.strokeRect(x0, y0, x1 - x0, y1 - y0);
      } else if (g.gate_type === "ellipse") {
        const x0 = mapX(Math.min(p.x_min, p.x_max)), x1 = mapX(Math.max(p.x_min, p.x_max));
        const y0 = mapY(Math.max(p.y_min, p.y_max)), y1 = mapY(Math.min(p.y_min, p.y_max));
        ctx.beginPath();
        ctx.ellipse((x0 + x1) / 2, (y0 + y1) / 2, Math.abs(x1 - x0) / 2, Math.abs(y1 - y0) / 2, 0, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
      } else if (g.gate_type === "polygon" && (p.vertices || []).length >= 2) {
        ctx.beginPath();
        p.vertices.forEach(([vx, vy], idx) => {
          const px = mapX(vx), py = mapY(vy);
          if (idx === 0) ctx.moveTo(px, py);
          else ctx.lineTo(px, py);
        });
        ctx.closePath();
        ctx.fill();
        ctx.stroke();
      }
      ctx.restore();
    });

    // Axes Box & Ticks
    ctx.strokeStyle = "#3c3934";
    ctx.lineWidth = 1;
    ctx.strokeRect(padL, padT, pw, ph);
    ctx.fillStyle = "#7c7870";
    ctx.font = "10px monospace";
    ctx.textAlign = "center";
    for (let i = 0; i <= 4; i++) {
      const val = invVal(xb.min + ((xb.max - xb.min) * i) / 4, plot.x_log, plot.x_log_base);
      ctx.fillText(val >= 1000 ? `${(val / 1000).toFixed(1)}k` : val.toFixed(1), padL + (pw * i) / 4, padT + ph + 13);
    }
    ctx.textAlign = "right";
    for (let i = 0; i <= 4; i++) {
      const val = invVal(yb.min + ((yb.max - yb.min) * i) / 4, plot.y_log && plot.plot_type === "Scatter Plot", plot.y_log_base);
      ctx.fillText(val >= 1000 ? `${(val / 1000).toFixed(1)}k` : val.toFixed(1), padL - 5, padT + ph - (ph * i) / 4 + 3);
    }

    // X / Y Axis Labels
    ctx.fillStyle = "#3c3934";
    ctx.font = "10px sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(plot.x_param, padL + pw / 2, h - 4);
    ctx.restore();

    // Pointer Interaction for drawing gates
    let dragStart = null;
    let polyVerts = [];
    canvas.onmousedown = (ev) => {
      const r = canvas.getBoundingClientRect();
      const px = ev.clientX - r.left;
      const py = ev.clientY - r.top;
      const tool = global.OPENCELIGO_GATE_TOOL || "arrow";
      if (tool === "arrow") return;
      if (tool === "splitter") {
        onGateDrawn(plot, "splitter", { splitters: [unmapX(px)] });
        return;
      }
      if (tool === "quadrant") {
        onGateDrawn(plot, "quadrant", { x: unmapX(px), y: unmapY(py) });
        return;
      }
      if (tool === "polygon") {
        polyVerts.push([unmapX(px), unmapY(py)]);
        if (polyVerts.length >= 4) {
          onGateDrawn(plot, "polygon", { vertices: polyVerts.slice() });
          polyVerts = [];
        }
        return;
      }
      dragStart = { px, py };
    };

    canvas.onmouseup = (ev) => {
      if (!dragStart) return;
      const r = canvas.getBoundingClientRect();
      const px = ev.clientX - r.left;
      const py = ev.clientY - r.top;
      const tool = global.OPENCELIGO_GATE_TOOL || "arrow";
      const x0 = unmapX(Math.min(dragStart.px, px));
      const x1 = unmapX(Math.max(dragStart.px, px));
      const y0 = unmapY(Math.max(dragStart.py, py));
      const y1 = unmapY(Math.min(dragStart.py, py));
      dragStart = null;
      if (Math.abs(x1 - x0) < 1e-6) return;
      if (tool === "range") {
        onGateDrawn(plot, "range", { x_min: x0, x_max: x1 });
      } else if (tool === "rectangle" || tool === "ellipse") {
        onGateDrawn(plot, tool, { x_min: x0, x_max: x1, y_min: y0, y_max: y1 });
      }
    };

    canvas.ondblclick = () => {
      if (plotGates.length && onGateDoubleClick) {
        onGateDoubleClick(plotGates[0]);
      }
    };
  }

  function renderGrowthChart(canvas, report) {
    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const h = canvas.height;
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, w, h);

    const comb = report.combined;
    if (!comb || !comb.times_hr.length) return;
    const padL = 62, padR = 20, padT = 28, padB = 42;
    const pw = w - padL - padR;
    const ph = h - padT - padB;

    const maxT = Math.max(24, ...comb.times_hr, ...comb.fitted_x);
    const allY = [...comb.values, ...comb.fitted_y];
    const minY = Math.min(0, ...allY);
    const maxY = Math.max(1, ...allY) * 1.12;

    const mapX = (t) => padL + (t / maxT) * pw;
    const mapY = (v) => padT + ph - ((v - minY) / Math.max(1e-6, maxY - minY)) * ph;

    // Grid
    ctx.strokeStyle = "#ebe8e0";
    ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
      const y = padT + (ph * i) / 4;
      const x = padL + (pw * i) / 4;
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(padL + pw, y); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(x, padT); ctx.lineTo(x, padT + ph); ctx.stroke();
    }

    // 4PL Fitted curve (Persimmon line matching Celigo Fig. 222)
    ctx.strokeStyle = "#e84a27";
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    comb.fitted_x.forEach((tx, idx) => {
      const px = mapX(tx), py = mapY(comb.fitted_y[idx]);
      if (idx === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    ctx.stroke();

    // Observed data points & line (Uji Matcha)
    ctx.strokeStyle = "#2d5a3c";
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    comb.times_hr.forEach((tx, idx) => {
      const px = mapX(tx), py = mapY(comb.values[idx]);
      if (idx === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    ctx.stroke();
    ctx.fillStyle = "#2d5a3c";
    comb.times_hr.forEach((tx, idx) => {
      ctx.beginPath();
      ctx.arc(mapX(tx), mapY(comb.values[idx]), 4, 0, Math.PI * 2);
      ctx.fill();
    });

    // Axes & labels
    ctx.strokeStyle = "#3c3934";
    ctx.strokeRect(padL, padT, pw, ph);
    ctx.fillStyle = "#7c7870";
    ctx.font = "11px monospace";
    ctx.textAlign = "center";
    for (let i = 0; i <= 4; i++) {
      const t = (maxT * i) / 4;
      ctx.fillText(`${Math.round(t)}h`, padL + (pw * i) / 4, padT + ph + 16);
    }
    ctx.textAlign = "right";
    for (let i = 0; i <= 4; i++) {
      const v = minY + ((maxY - minY) * i) / 4;
      ctx.fillText(v >= 1000 ? `${(v / 1000).toFixed(1)}k` : v.toFixed(1), padL - 6, padT + ph - (ph * i) / 4 + 4);
    }
    ctx.fillStyle = "#141212";
    ctx.font = "600 12px sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(`${report.metric} vs Elapsed Time (hrs)`, padL + pw / 2, 18);
    ctx.fillText("Elapsed Time (hrs)", padL + pw / 2, h - 8);
  }

  function renderObjectReportChart(canvas, objects, paramX, paramY = null) {
    const plot = {
      plot_id: "report",
      source_population_id: "ALL",
      plot_type: paramY ? "Scatter Plot" : "Histogram Plot",
      x_param: paramX,
      y_param: paramY,
      x_auto: true, y_auto: true, x_min: 0, x_max: 1000, y_min: 0, y_max: 1000,
      x_log: false, y_log: false, x_log_base: 10, y_log_base: 10,
      point_shape: "Ellipse", point_size: 4, point_color: "#e84a27",
    };
    renderPlotCanvas(canvas, plot, objects, [], { ALL: { indices: objects.map((_, i) => i) } }, {}, () => {}, null);
  }

  global.OpenCeligoPlots = { renderPlotCanvas, renderGrowthChart, renderObjectReportChart };
})(window);

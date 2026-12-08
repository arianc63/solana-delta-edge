let state = {
  overview: null,
  filter: "active",
  selectedPubkey: null,
  labData: null,
  lastSim: null,
};

const $ = (id) => document.getElementById(id);

function fmtUsd(v, digits = 2) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  return "$" + Number(v).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function fmtCompact(v) {
  const n = Number(v || 0);
  if (n >= 1e9) return "$" + (n / 1e9).toFixed(2) + "B";
  if (n >= 1e6) return "$" + (n / 1e6).toFixed(2) + "M";
  if (n >= 1e3) return "$" + (n / 1e3).toFixed(1) + "K";
  return fmtUsd(n, 2);
}

function signalBadge(sig) {
  if (sig === "BUY YES") return `<span class="sig sig-buy">BUY YES</span>`;
  if (sig === "BUY NO") return `<span class="sig sig-sell">BUY NO</span>`;
  return `<span class="sig sig-fair">${sig || "N/A"}</span>`;
}

async function fetchOverview() {
  const vol = Number($("volSlider").value || 0);
  $("volLabel").textContent = vol > 0 ? `${vol}% (Manual)` : "Auto (14d RV)";
  $("rpcBadge").textContent = "SYNCING MAINNET…";
  const url = vol > 0 ? `/api/overview?vol=${vol}` : "/api/overview";
  const res = await fetch(url);
  if (!res.ok) throw new Error("Failed to load overview");
  state.overview = await res.json();
  renderAll();
}

function renderAll() {
  const ov = state.overview.overview;
  const perps = state.overview.perps;

  $("rpcBadge").textContent = `MAINNET LIVE · ${ov.rpc_latency_ms}ms`;
  $("kpiPools").textContent = `${ov.active_count} / ${ov.total_decoded}`;
  $("kpiPoolsNote").textContent = `Active liquid pools / total decoded accounts`;

  $("kpiPerpOi").textContent = fmtCompact(perps.gmx_total_oi_usd);
  $("kpiPerpVol").textContent = `24h Vol: ${fmtCompact(perps.gmx_total_vol_24h_usd)} (${perps.gmx_solana.length} pairs)`;

  const top = ov.top_edges[0];
  if (top && top.perp_analysis) {
    const bps = top.perp_analysis.edge_bps;
    $("kpiTopEdge").textContent = `${bps > 0 ? "+" : ""}${bps} bps (${top.perp_analysis.signal})`;
    $("kpiTopEdgeName").textContent = top.name;
  } else {
    $("kpiTopEdge").textContent = "—";
    $("kpiTopEdgeName").textContent = "No crypto strike pools active";
  }

  const solPx = perps.spot_prices.SOL || 0;
  const solVol = ((perps.realized_vols.SOL || 0.7) * 100).toFixed(1);
  $("kpiSpot").textContent = `${fmtUsd(solPx)} · ${solVol}% RV`;
  $("kpiVol").textContent = `ETH ${fmtUsd(perps.spot_prices.ETH, 0)} (${((perps.realized_vols.ETH || 0.58) * 100).toFixed(0)}%) · BTC ${fmtUsd(perps.spot_prices.BTC, 0)} (${((perps.realized_vols.BTC || 0.48) * 100).toFixed(0)}%)`;

  renderLadderChart(ov.strike_ladders);
  renderTopEdges(ov.top_edges);
  renderMarketsTable(ov.markets);
  populateMarketSelects(ov.markets);
  renderPerpsAndPoly(perps, state.overview.polymarket);

  if (!state.selectedPubkey && ov.markets.length) {
    const preferred = ov.top_edges[0] || ov.markets[0];
    state.selectedPubkey = preferred.pubkey;
  }
  if (state.selectedPubkey) {
    $("labMarketSelect").value = state.selectedPubkey;
    $("hedgeMarketSelect").value = state.selectedPubkey;
    loadMarketLab(state.selectedPubkey);
  }
}

function renderLadderChart(ladders) {
  const canvas = $("ladderCanvas");
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  ctx.clearRect(0, 0, w, h);

  const ladder = ladders[0];
  if (!ladder || !ladder.legs.length) {
    $("ladderStatusPill").textContent = "No multi-strike ladder";
    ctx.fillStyle = "#8fa3bf";
    ctx.font = "14px Inter, sans-serif";
    ctx.fillText("No active multi-strike ladder found on Mainnet.", 24, 60);
    return;
  }

  const pill = $("ladderStatusPill");
  if (ladder.monotonic_ok) {
    pill.textContent = `${ladder.asset} Ladder (${ladder.legs.length} Strikes) · Monotonic ✓`;
    pill.className = "pill";
  } else {
    pill.textContent = `${ladder.asset} Ladder · ${ladder.violations.length} Arb Violation(s)!`;
    pill.className = "pill warn";
  }

  const pad = { l: 52, r: 24, t: 30, b: 44 };
  const cw = w - pad.l - pad.r;
  const ch = h - pad.t - pad.b;

  // Grid lines
  ctx.strokeStyle = "rgba(148,163,184,0.14)";
  ctx.lineWidth = 1;
  ctx.fillStyle = "#8fa3bf";
  ctx.font = "11px Inter, sans-serif";
  for (let p = 0; p <= 100; p += 25) {
    const y = pad.t + ch * (1 - p / 100);
    ctx.beginPath();
    ctx.moveTo(pad.l, y);
    ctx.lineTo(w - pad.r, y);
    ctx.stroke();
    ctx.fillText(`${p}%`, 12, y + 4);
  }

  const legs = ladder.legs;
  const step = cw / legs.length;
  const barW = Math.min(34, step * 0.28);

  legs.forEach((leg, i) => {
    const cx = pad.l + step * (i + 0.5);
    const hAmm = (leg.pm_amm_prob_pct / 100) * ch;
    const hFair = (leg.perp_fair_prob_pct / 100) * ch;

    // pm-AMM bar
    ctx.fillStyle = "#14f195";
    ctx.fillRect(cx - barW - 3, pad.t + ch - hAmm, barW, hAmm);

    // Perp N(d2) bar
    ctx.fillStyle = "#9945ff";
    ctx.fillRect(cx + 3, pad.t + ch - hFair, barW, hFair);

    // Labels
    ctx.fillStyle = "#e6edf7";
    ctx.textAlign = "center";
    ctx.font = "bold 12px Inter, sans-serif";
    ctx.fillText(`$${leg.strike_usd}`, cx, h - 22);
    ctx.fillStyle = "#f59e0b";
    ctx.font = "11px Inter, sans-serif";
    const sign = leg.edge_bps > 0 ? "+" : "";
    ctx.fillText(`${sign}${leg.edge_bps}bps`, cx, h - 7);

    ctx.fillStyle = "#e6edf7";
    ctx.font = "10px Inter, sans-serif";
    ctx.fillText(`${leg.pm_amm_prob_pct.toFixed(0)}%`, cx - barW / 2 - 3, pad.t + ch - hAmm - 5);
    ctx.fillText(`${leg.perp_fair_prob_pct.toFixed(0)}%`, cx + barW / 2 + 3, pad.t + ch - hFair - 5);
  });
  ctx.textAlign = "left";
}

function renderTopEdges(edges) {
  const box = $("topEdgesList");
  if (!edges.length) {
    box.innerHTML = `<div class="muted">No active strike-matched edges found.</div>`;
    return;
  }
  box.innerHTML = edges
    .slice(0, 6)
    .map((m) => {
      const pa = m.perp_analysis;
      const sign = pa.edge_bps > 0 ? "+" : "";
      return `
        <div class="edge-item" onclick="openMarketInLab('${m.pubkey}')">
          <div>
            <div class="edge-title">${m.name}</div>
            <div class="edge-sub">pm-AMM <strong>${m.price_yes_pct}%</strong> vs Perp Fair <strong>${pa.fair_prob_pct}%</strong> · Pool ${fmtUsd(m.pool_value_usdc)}</div>
          </div>
          <div style="text-align:right">
            ${signalBadge(pa.signal)}
            <div class="edge-sub" style="margin-top:4px">${sign}${pa.edge_bps} bps</div>
          </div>
        </div>
      `;
    })
    .join("");
}

function renderMarketsTable(markets) {
  const filtered = markets.filter((m) => {
    if (state.filter === "active") return !m.resolved && !m.is_expired && (m.reserve_yes > 0 || m.reserve_no > 0);
    if (state.filter === "crypto") return Boolean(m.strike_info) && !m.resolved;
    return true;
  });

  $("marketsTableBody").innerHTML = filtered
    .slice(0, 40)
    .map((m) => {
      const pa = m.perp_analysis;
      const fair = pa ? `${pa.fair_prob_pct}%` : "—";
      const edge = pa ? `${pa.edge_bps > 0 ? "+" : ""}${pa.edge_bps} bps` : "—";
      const sig = pa ? signalBadge(pa.signal) : m.resolved ? `<span class="sig sig-fair">RESOLVED</span>` : "—";
      return `
        <tr>
          <td>
            <div style="font-weight:600">${m.name}</div>
            <div class="muted small"><a href="${m.solscan_url}" target="_blank" style="color:var(--cyan)">${m.pubkey.slice(0, 12)}…</a></div>
          </td>
          <td><strong>${m.price_yes_pct}%</strong></td>
          <td>${fair}</td>
          <td>${edge}</td>
          <td>${sig}</td>
          <td>${fmtUsd(m.pool_value_usdc)}</td>
          <td>${fmtUsd(m.lvr_day_usdc, 3)}</td>
          <td>${m.days_remaining}d</td>
          <td><button class="btn btn-sm" onclick="openMarketInLab('${m.pubkey}')">Inspect</button></td>
        </tr>
      `;
    })
    .join("");
}

function populateMarketSelects(markets) {
  const active = markets.filter((m) => !m.resolved && !m.is_expired);
  const list = active.length ? active : markets.slice(0, 20);
  const html = list
    .map((m) => `<option value="${m.pubkey}">${m.name} (${m.price_yes_pct}%)</option>`)
    .join("");
  $("labMarketSelect").innerHTML = html;
  $("hedgeMarketSelect").innerHTML = html;
}

function openMarketInLab(pubkey) {
  state.selectedPubkey = pubkey;
  $("labMarketSelect").value = pubkey;
  $("hedgeMarketSelect").value = pubkey;
  switchTab("tab-lab");
  loadMarketLab(pubkey);
}

async function loadMarketLab(pubkey) {
  const vol = Number($("volSlider").value || 0);
  const url = `/api/market?pubkey=${encodeURIComponent(pubkey)}${vol > 0 ? `&vol=${vol}` : ""}`;
  const res = await fetch(url);
  if (!res.ok) return;
  const data = await res.json();
  state.labData = data;
  state.lastSim = null;
  renderLab();
}

function renderLab() {
  const { market, curves, vol_sensitivity } = state.labData;
  $("labMarketTitle").textContent = market.name;
  const pa = market.perp_analysis;
  $("labMarketMeta").textContent = `YES ${market.price_yes_pct}% · Reserves: ${market.reserve_yes} YES / ${market.reserve_no} NO · L_eff=${market.l_eff} · V(P)=${fmtUsd(market.pool_value_usdc)} · LVR=${fmtUsd(market.lvr_day_usdc, 3)}/day` + (pa ? ` · Perp N(d2)=${pa.fair_prob_pct}% (${pa.edge_bps} bps)` : "");

  drawInvariantChart(curves);
  drawValueChart(curves);
  drawDecayChart(curves);

  const vg = $("volGridBox");
  if (vol_sensitivity && vol_sensitivity.length) {
    vg.innerHTML = vol_sensitivity
      .map(
        (v) => `
      <div class="res-tile">
        <span>Vol ${v.vol_pct}%</span>
        <strong>${v.fair_prob_pct}% (${v.edge_bps > 0 ? "+" : ""}${v.edge_bps}bps)</strong>
      </div>`
      )
      .join("");
  } else {
    vg.innerHTML = `<div class="muted small">Non-strike market (no spot Black-Scholes strike attached).</div>`;
  }
}

function drawInvariantChart(curves) {
  const c = $("invariantCanvas");
  const ctx = c.getContext("2d");
  const w = c.width, h = c.height;
  ctx.clearRect(0, 0, w, h);
  const pts = curves.invariant_curve;
  if (!pts.length) return;
  const maxV = Math.max(...pts.map((p) => Math.max(p.x, p.y)), curves.current_point.x, curves.current_point.y, 1) * 1.08;
  const pad = 34;
  const cw = w - pad * 2, ch = h - pad * 2;
  const sx = (v) => pad + (v / maxV) * cw;
  const sy = (v) => h - pad - (v / maxV) * ch;

  ctx.strokeStyle = "rgba(148,163,184,0.18)";
  ctx.strokeRect(pad, pad, cw, ch);

  ctx.strokeStyle = "#14f195";
  ctx.lineWidth = 2.2;
  ctx.beginPath();
  pts.forEach((p, idx) => {
    const px = sx(p.x), py = sy(p.y);
    if (idx === 0) ctx.moveTo(px, py);
    else ctx.lineTo(px, py);
  });
  ctx.stroke();

  // Current dot
  const cp = curves.current_point;
  ctx.fillStyle = "#f59e0b";
  ctx.beginPath();
  ctx.arc(sx(cp.x), sy(cp.y), 5.5, 0, Math.PI * 2);
  ctx.fill();

  if (state.lastSim) {
    ctx.fillStyle = "#9945ff";
    ctx.beginPath();
    ctx.arc(sx(state.lastSim.x_new), sy(state.lastSim.y_new), 5.5, 0, Math.PI * 2);
    ctx.fill();
  }

  ctx.fillStyle = "#8fa3bf";
  ctx.font = "11px Inter, sans-serif";
  ctx.fillText("x (YES reserve)", w / 2 - 36, h - 10);
  ctx.fillText("y (NO)", 6, 20);
}

function drawValueChart(curves) {
  const c = $("valueCanvas");
  const ctx = c.getContext("2d");
  const w = c.width, h = c.height;
  ctx.clearRect(0, 0, w, h);
  const pts = curves.value_curve;
  if (!pts.length) return;
  const maxV = Math.max(...pts.map((p) => Math.max(p.v_pm_amm, p.v_cpmm)), 0.01) * 1.1;
  const pad = 34;
  const cw = w - pad * 2, ch = h - pad * 2;
  const sx = (p) => pad + p * cw;
  const sy = (v) => h - pad - (v / maxV) * ch;

  ctx.strokeStyle = "rgba(148,163,184,0.18)";
  ctx.strokeRect(pad, pad, cw, ch);

  // CPMM dashed
  ctx.setLineDash([4, 4]);
  ctx.strokeStyle = "#8fa3bf";
  ctx.lineWidth = 1.6;
  ctx.beginPath();
  pts.forEach((pt, idx) => {
    if (idx === 0) ctx.moveTo(sx(pt.p), sy(pt.v_cpmm));
    else ctx.lineTo(sx(pt.p), sy(pt.v_cpmm));
  });
  ctx.stroke();
  ctx.setLineDash([]);

  // pm-AMM solid
  ctx.strokeStyle = "#9945ff";
  ctx.lineWidth = 2.4;
  ctx.beginPath();
  pts.forEach((pt, idx) => {
    if (idx === 0) ctx.moveTo(sx(pt.p), sy(pt.v_pm_amm));
    else ctx.lineTo(sx(pt.p), sy(pt.v_pm_amm));
  });
  ctx.stroke();

  const cp = curves.current_point;
  ctx.fillStyle = "#14f195";
  ctx.beginPath();
  ctx.arc(sx(cp.p), sy(cp.v), 5.5, 0, Math.PI * 2);
  ctx.fill();

  ctx.fillStyle = "#8fa3bf";
  ctx.font = "11px Inter, sans-serif";
  ctx.fillText("Price P (0 → 1)", w / 2 - 36, h - 10);
  ctx.fillText("V(P)", 6, 20);
}

function drawDecayChart(curves) {
  const c = $("decayCanvas");
  const ctx = c.getContext("2d");
  const w = c.width, h = c.height;
  ctx.clearRect(0, 0, w, h);
  const pts = curves.dynamic_decay;
  const pad = 34;
  const cw = w - pad * 2, ch = h - pad * 2;
  const sx = (t) => pad + t * cw;
  const sy = (v) => h - pad - v * ch;

  ctx.strokeStyle = "rgba(148,163,184,0.18)";
  ctx.strokeRect(pad, pad, cw, ch);

  // Linear E[Vt]/V0
  ctx.setLineDash([4, 4]);
  ctx.strokeStyle = "#f59e0b";
  ctx.lineWidth = 1.8;
  ctx.beginPath();
  pts.forEach((pt, idx) => {
    if (idx === 0) ctx.moveTo(sx(pt.t_frac), sy(pt.ev_ratio));
    else ctx.lineTo(sx(pt.t_frac), sy(pt.ev_ratio));
  });
  ctx.stroke();
  ctx.setLineDash([]);

  // Sqrt L_t / L_0
  ctx.strokeStyle = "#14f195";
  ctx.lineWidth = 2.4;
  ctx.beginPath();
  pts.forEach((pt, idx) => {
    if (idx === 0) ctx.moveTo(sx(pt.t_frac), sy(pt.l_ratio));
    else ctx.lineTo(sx(pt.t_frac), sy(pt.l_ratio));
  });
  ctx.stroke();

  ctx.fillStyle = "#8fa3bf";
  ctx.font = "11px Inter, sans-serif";
  ctx.fillText("Time t / T (0 → Expiry)", w / 2 - 54, h - 10);
  ctx.fillText("L_t/L_0", 4, 20);
}

async function runSwapSimulation() {
  const [side_in, side_out] = $("swapPair").value.split(":");
  const amount = Number($("swapAmount").value || 25);
  const res = await fetch("/api/simulate-swap", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ pubkey: $("labMarketSelect").value, side_in, side_out, amount }),
  });
  const data = await res.json();
  if (!res.ok) {
    $("swapResultBox").innerHTML = `<div class="muted">${data.error}</div>`;
    return;
  }
  const s = data.simulation;
  state.lastSim = s;
  if (state.labData) drawInvariantChart(state.labData.curves);
  $("swapResultBox").innerHTML = `
    <div class="res-tile"><span>Output Received</span><strong>${s.output.toFixed(4)} ${side_out.toUpperCase()}</strong></div>
    <div class="res-tile"><span>Price Before → After</span><strong>${(s.price_before * 100).toFixed(2)}% → ${(s.price_after * 100).toFixed(2)}%</strong></div>
    <div class="res-tile"><span>Effective Avg Price</span><strong>${s.avg_exec_price.toFixed(4)}</strong></div>
    <div class="res-tile"><span>Protocol Fee (2%)</span><strong>${fmtUsd(s.fee_usdc, 4)}</strong></div>
    <div class="res-tile"><span>Slippage vs Spot</span><strong>${s.slippage_pct}%</strong></div>
    <div class="res-tile"><span>Invariant Residual</span><strong>${s.invariant_residual}</strong></div>
  `;
}

async function buildBlink() {
  const wallet = $("blinkWallet").value.trim();
  const pubkey = $("labMarketSelect").value;
  const res = await fetch(`/api/actions/pm-amm?pubkey=${encodeURIComponent(pubkey)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ account: wallet }),
  });
  const data = await res.json();
  $("blinkOutput").textContent = JSON.stringify(data, null, 2);
}

async function calcHedge() {
  const res = await fetch("/api/portfolio-hedge", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      pubkey: $("hedgeMarketSelect").value,
      lp_usdc: Number($("hedgeDeposit").value || 500),
      vol_pct: Number($("hedgeVol").value || 72),
      daily_volume_usdc: Number($("hedgeVolume").value || 400),
    }),
  });
  const data = await res.json();
  if (!res.ok) return;
  const h = data.hedge;
  $("hedgeOutputBox").innerHTML = `
    <div class="res-tile"><span>Recommended Hedge</span><strong>${h.perp_hedge_side} ${fmtUsd(h.perp_hedge_notional_usd)}</strong></div>
    <div class="res-tile"><span>${data.asset}-PERP Size</span><strong>${h.perp_hedge_asset_qty} ${data.asset}</strong></div>
    <div class="res-tile"><span>LVR Drain / Day</span><strong>${fmtUsd(h.lvr_per_day_usdc, 3)} (${h.lvr_apr_pct}% APR)</strong></div>
    <div class="res-tile"><span>Est. Fee APR</span><strong>${h.fee_apr_pct}%</strong></div>
    <div class="res-tile"><span>Hedge Funding Carry</span><strong>${h.hedge_funding_carry_apr_pct}% APR</strong></div>
    <div class="res-tile"><span>Net Hedged LP APR</span><strong style="color:${h.net_apr_pct >= 0 ? "var(--green)" : "#f87171"}">${h.net_apr_pct}%</strong></div>
  `;
}

function renderPerpsAndPoly(perps, poly) {
  const rows = [];
  (perps.hyperliquid || []).slice(0, 6).forEach((h) => {
    rows.push(`
      <tr>
        <td>Hyperliquid</td>
        <td><strong>${h.base}-PERP</strong></td>
        <td>${fmtUsd(h.mark_px, h.mark_px < 10 ? 4 : 2)}</td>
        <td>${fmtUsd(h.oracle_px, h.oracle_px < 10 ? 4 : 2)}</td>
        <td>${h.funding_8h_pct}% / 8h (${h.funding_apr_pct}% APR)</td>
        <td>${fmtCompact(h.open_interest_usd)}</td>
        <td>${fmtCompact(h.day_volume_usd)}</td>
      </tr>
    `);
  });
  (perps.gmx_solana || []).slice(0, 12).forEach((g) => {
    rows.push(`
      <tr>
        <td>GMX V2 (Solana)</td>
        <td><strong>${g.symbol}</strong></td>
        <td>${fmtUsd(g.last, g.last < 10 ? 4 : 2)}</td>
        <td>${fmtUsd(g.index, g.index < 10 ? 4 : 2)}</td>
        <td>${g.funding_rate_pct}%</td>
        <td>${fmtCompact(g.open_interest_usd)}</td>
        <td>${fmtCompact(g.volume_24h_usd)}</td>
      </tr>
    `);
  });
  $("perpsTableBody").innerHTML = rows.join("");

  $("polyTableBody").innerHTML = (poly || [])
    .map(
      (p) => `
      <tr>
        <td><a href="${p.url}" target="_blank" style="color:var(--text)">${p.question}</a></td>
        <td><strong>${p.p_yes_pct}%</strong></td>
        <td>${fmtCompact(p.volume_24h)}</td>
        <td>${p.end_date || "—"}</td>
      </tr>`
    )
    .join("");
}

function switchTab(tabId) {
  document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabId));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === tabId));
}

document.querySelectorAll(".tab").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));
document.querySelectorAll(".chip").forEach((btn) =>
  btn.addEventListener("click", () => {
    document.querySelectorAll(".chip").forEach((c) => c.classList.remove("active"));
    btn.classList.add("active");
    state.filter = btn.dataset.filter;
    if (state.overview) renderMarketsTable(state.overview.overview.markets);
  })
);
$("refreshBtn").addEventListener("click", fetchOverview);
$("volSlider").addEventListener("input", () => {
  const v = Number($("volSlider").value || 0);
  $("volLabel").textContent = v > 0 ? `${v}% (Manual)` : "Auto (14d RV)";
});
$("volSlider").addEventListener("change", fetchOverview);
$("labMarketSelect").addEventListener("change", (e) => loadMarketLab(e.target.value));
$("runSwapBtn").addEventListener("click", runSwapSimulation);
$("buildBlinkBtn").addEventListener("click", buildBlink);
$("calcHedgeBtn").addEventListener("click", calcHedge);

fetchOverview().catch((err) => {
  $("rpcBadge").textContent = "RPC ERROR";
  console.error(err);
});

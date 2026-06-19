/**
 * shared_header.js
 * Injects the full Dragon Command Center header + TF strip into any page.
 * Include via: <script src="/shared_header.js"></script> at end of <head>.
 * Active nav link is auto-detected from window.location.pathname.
 */
(function () {
  // ── CSS ──────────────────────────────────────────────────────────────────
  const css = `
:root {
  --bg: #0d1117; --bg2: #161b22; --bg3: #21262d; --border: #30363d;
  --text: #e6edf3; --muted: #8b949e;
  --green: #00e676; --red: #ff4444; --yellow: #ffd700; --blue: #58a6ff;
  --heat-amber: #ff8c00;
}
body { margin: 0; font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; background: var(--bg); color: var(--text); }
#sharedHeader {
  display: flex; align-items: center; justify-content: space-between;
  padding: 10px 20px; background: var(--bg2);
  border-bottom: 2px solid var(--border);
  position: sticky; top: 0; z-index: 200;
}
#sharedHeader .sh-left  { display: flex; align-items: center; gap: 14px; }
#sharedHeader .sh-logo  { font-size: 1.05rem; font-weight: 700; letter-spacing: -.02em; }
#sharedHeader .sh-conn  { display: flex; align-items: center; gap: 5px; }
#sharedHeader .sh-dot   { width: 8px; height: 8px; border-radius: 50%; background: #555; transition: all .3s; }
#sharedHeader .sh-dot.live { background: var(--green); box-shadow: 0 0 7px var(--green); }
#sharedHeader .sh-conn-lbl { font-size: .7rem; color: var(--muted); }
#sharedHeader .sh-price { text-align: center; }
#sharedHeader .sh-price-main { font-size: 1.7rem; font-weight: 700; font-variant-numeric: tabular-nums; transition: color .3s; color: var(--text); }
#sharedHeader .sh-price-up   { color: var(--green) !important; }
#sharedHeader .sh-price-dn   { color: var(--red)   !important; }
#sharedHeader .sh-price-sub  { font-size: .68rem; color: var(--muted); margin-top: 1px; }
#sharedHeader .sh-right { display: flex; align-items: center; gap: 12px; }
#sharedHeader .sh-nav-btn {
  padding: 6px 12px; border-radius: 4px; background: var(--bg3);
  color: var(--text); text-decoration: none; font-size: .8rem; font-weight: 500;
  border: 1px solid var(--border); transition: all .2s; white-space: nowrap;
}
#sharedHeader .sh-nav-btn:hover        { background: var(--border); color: var(--blue); border-color: var(--blue); }
#sharedHeader .sh-nav-btn.sh-active    { background: var(--bg3); color: var(--blue); border-color: var(--blue); }
#sharedHeader .sh-nav-btn.sh-chart:hover     { color: var(--green); border-color: var(--green); }
#sharedHeader .sh-nav-btn.sh-analytics:hover { color: var(--yellow); border-color: var(--yellow); }
#sharedHeader .sh-nav-btn.sh-signals         { color: #69ff47; border-color: rgba(105,255,71,.3); }
#sharedHeader .sh-nav-btn.sh-signals:hover   { border-color: #69ff47; }
#sharedHeader .sh-nav-btn.sh-pm             { color: #a78bfa; border-color: rgba(167,139,250,.3); }
#sharedHeader .sh-nav-btn.sh-pm:hover       { border-color: #a78bfa; }
#sharedHeader .sh-nav-btn.sh-momentum       { color: #00e676; border-color: rgba(0,230,118,.3); }
#sharedHeader .sh-nav-btn.sh-momentum:hover { border-color: #00e676; }
#sharedHeader .sh-vol-wrap  { display: flex; flex-direction: column; align-items: flex-end; gap: 2px; }
#sharedHeader .sh-vol-lbl   { font-size: .6rem; color: var(--muted); text-transform: uppercase; letter-spacing: .06em; }
#sharedHeader .sh-vol-chip  {
  display: flex; align-items: center; gap: 5px; padding: 3px 9px; border-radius: 8px;
  background: var(--bg3); border: 1px solid var(--border); font-size: .78rem; font-weight: 700;
  transition: background .3s, border-color .3s, color .3s;
}
#sharedHeader .sh-vol-chip.vol-hot  { background: rgba(0,230,118,.1);  border-color: var(--green);       color: var(--green); }
#sharedHeader .sh-vol-chip.vol-warm { background: rgba(255,140,0,.1);  border-color: var(--heat-amber);  color: var(--heat-amber); }
#sharedHeader .sh-vol-chip.vol-norm { background: var(--bg3);          border-color: var(--border);      color: var(--muted); }
#sharedHeader .sh-vol-bar-wrap { width: 60px; height: 3px; background: var(--bg3); border-radius: 2px; overflow: hidden; }
#sharedHeader .sh-vol-bar     { height: 100%; border-radius: 2px; transition: width .4s, background .4s; }
#sharedHeader .sh-session { display: inline-block; font-size: .68rem; font-weight: 700; padding: 2px 8px; border-radius: 10px; background: rgba(88,166,255,.15); color: var(--blue); text-transform: uppercase; letter-spacing: .05em; }
#sharedHeader .sh-time    { font-size: .68rem; color: var(--muted); }

#sharedStrip {
  display: flex; gap: 8px; padding: 8px 20px;
  background: var(--bg2); border-bottom: 1px solid var(--border);
  overflow-x: auto; scrollbar-width: none;
}
#sharedStrip::-webkit-scrollbar { display: none; }
#sharedStrip .sh-tf-box {
  display: flex; align-items: center; gap: 10px;
  background: var(--bg3); border-radius: 7px; padding: 6px 12px;
  white-space: nowrap; flex-shrink: 0; border: 1px solid var(--border);
}
#sharedStrip .sh-tf-lbl { font-size: .65rem; font-weight: 700; padding: 2px 6px; border-radius: 4px; background: var(--border); color: var(--text); }
#sharedStrip .sh-tf-stat { font-size: .72rem; color: var(--muted); }
#sharedStrip .sh-tf-stat b { color: var(--text); }
.sh-streak-up { color: var(--green) !important; }
.sh-streak-dn { color: var(--red)   !important; }
.sh-pips { display: inline-flex; gap: 2px; align-items: center; margin: 0 2px; }
.sh-pip  { width: 5px; height: 5px; border-radius: 1px; background: var(--muted); }
.sh-pip.up { background: var(--green); }
.sh-pip.dn { background: var(--red); }
.sh-chip { font-size: .65rem; font-weight: 700; padding: 1px 5px; border-radius: 3px; border: 1px solid; }
.sh-chip.rv-low  { color: var(--blue);   border-color: rgba(88,166,255,.4); background: rgba(88,166,255,.1); }
.sh-chip.rv-elev { color: var(--yellow); border-color: rgba(255,215,0,.4);  background: rgba(255,215,0,.1); }
.sh-chip.rv-high { color: var(--red);    border-color: rgba(255,68,68,.4);  background: rgba(255,68,68,.1); }
.sh-chip.sqz     { color: #a5d6a7;       border-color: rgba(165,214,167,.4);background: rgba(165,214,167,.1); }
.sh-spark { display: inline-block; vertical-align: middle; margin: 0 4px; }
`;

  const style = document.createElement('style');
  style.textContent = css;
  document.head.appendChild(style);

  // ── HTML ─────────────────────────────────────────────────────────────────
  const path = window.location.pathname;
  function navLink(href, cls, label) {
    const active = path === href ? ' sh-active' : '';
    return `<a href="${href}" class="sh-nav-btn ${cls}${active}">${label}</a>`;
  }

  const html = `
<div id="sharedHeader">
  <div class="sh-left">
    <div class="sh-logo">🐉 Dragon Command Center</div>
    <div class="sh-conn">
      <div class="sh-dot" id="shDot"></div>
      <span class="sh-conn-lbl" id="shConnLbl">Connecting…</span>
    </div>
  </div>
  <div class="sh-price">
    <div class="sh-price-main" id="shPriceMain">—</div>
    <div class="sh-price-sub"  id="shPriceSub">BTC / USDT</div>
  </div>
  <div class="sh-right">
    ${navLink('/', 'sh-dash', '⚡ Dashboard')}
    ${navLink('/chart', 'sh-chart', '📈 Chart')}
    ${navLink('/analytics', 'sh-analytics', '📊 Analytics')}
    ${navLink('/signals', 'sh-signals', '📋 Signals')}
    ${navLink('/polymarket', 'sh-pm', '🎰 Polymarket')}
    ${navLink('/momentum', 'sh-momentum', '⚡ Momentum')}
    <div class="sh-vol-wrap" title="Live volume of forming candle vs 20-bar average">
      <span class="sh-vol-lbl">LIVE VOL</span>
      <div class="sh-vol-chip vol-norm" id="shVolChip">
        <span id="shVolText">—</span>
        <div class="sh-vol-bar-wrap"><div class="sh-vol-bar" id="shVolBar" style="width:0%"></div></div>
      </div>
    </div>
    <div class="sh-session" id="shSession">—</div>
    <div class="sh-time" id="shTime">—</div>
  </div>
</div>
<div id="sharedStrip">
  <div class="sh-tf-box"><span class="sh-tf-lbl">5m</span><span class="sh-spark" id="shSpark5m"></span><span class="sh-tf-stat" id="shS5m">loading…</span></div>
  <div class="sh-tf-box"><span class="sh-tf-lbl">15m</span><span class="sh-spark" id="shSpark15m"></span><span class="sh-tf-stat" id="shS15m">loading…</span></div>
  <div class="sh-tf-box"><span class="sh-tf-lbl">1h</span><span class="sh-spark" id="shSpark1h"></span><span class="sh-tf-stat" id="shS1h">loading…</span></div>
</div>`;

  function _inject() { document.body.insertAdjacentHTML('afterbegin', html); }
  if (document.body) { _inject(); } else { document.addEventListener('DOMContentLoaded', _inject); }

  // ── State ─────────────────────────────────────────────────────────────────
  const SESSIONS = { asian:'ASIAN', lon_open:'LON OPEN', london:'LONDON', ny_open:'NY OPEN', ny:'NEW YORK', ny_aft:'NY AFT', dead:'DEAD' };
  const DAYS = ['Mon','Tue','Wed','Thu','Fri','Sat','Sun'];
  let prevPrice = 0, sessionHigh = 0, sessionLow = Infinity;
  const sparkData = { '5m':[], '15m':[], '1h':[] };
  let _lastVratio = null;

  // ── Helpers ───────────────────────────────────────────────────────────────
  function pips(sk) {
    const n = Math.min(Math.abs(sk), 6), cls = sk > 0 ? 'up' : sk < 0 ? 'dn' : '';
    let h = '';
    for (let i = 0; i < n; i++) h += `<span class="sh-pip ${cls}"></span>`;
    return `<span class="sh-pips">${h || '<span class="sh-pip"></span>'}</span>`;
  }

  function rvChip(rv) {
    if (rv == null) return '';
    const cls = rv < 40 ? 'rv-low' : rv <= 85 ? 'rv-elev' : 'rv-high';
    const lbl = rv < 40 ? 'CALM' : rv <= 85 ? 'ELEV' : 'PANIC';
    return `<span class="sh-chip ${cls}">${lbl} ${Math.round(rv)}</span>`;
  }

  function renderSpark(tf, price) {
    const ids = {'5m':'shSpark5m','15m':'shSpark15m','1h':'shSpark1h'};
    const el = document.getElementById(ids[tf]); if (!el) return;
    const arr = sparkData[tf];
    if (price != null && (arr.length === 0 || arr[arr.length-1] !== price)) arr.push(price);
    if (arr.length > 40) arr.splice(0, arr.length - 40);
    if (arr.length < 2) return;
    const mn = Math.min(...arr), mx = Math.max(...arr), rng = (mx-mn)||1;
    const W = 56, H = 16;
    const pts = arr.map((v,i)=>`${(i/(arr.length-1)*W).toFixed(1)},${(H-(v-mn)/rng*(H-2)-1).toFixed(1)}`).join(' ');
    const up = arr[arr.length-1] >= arr[0];
    el.innerHTML = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}"><polyline points="${pts}" fill="none" stroke="${up?'var(--green)':'var(--red)'}" stroke-width="1.2"/></svg>`;
  }

  function updateStrip(tf, c) {
    const ids = {'5m':'shS5m','15m':'shS15m','1h':'shS1h'};
    const el = document.getElementById(ids[tf]); if (!el) return;
    const sk = c.streak ?? 0;
    const sc = sk > 0 ? 'sh-streak-up' : sk < 0 ? 'sh-streak-dn' : '';
    const ss = sk > 0 ? `+${sk}` : `${sk}`;
    const reg = c.bull ? '<b style="color:var(--green)">BULL</b>' : '<b style="color:var(--red)">BEAR</b>';
    const vd  = c.vwapd_pct ?? 0;
    const vds = (vd >= 0 ? '+' : '') + vd.toFixed(2) + '%';
    const vdc = vd >= 0 ? 'var(--green)' : 'var(--red)';
    const sqz = (c.bw != null && c.bwmin != null && c.bw <= c.bwmin)
      ? ' <span class="sh-chip sqz">🔇 SQZ</span>' : '';
    el.innerHTML =
      `streak ${pips(sk)}<b class="${sc}">${ss}</b> &nbsp;` +
      `RSI <b>${c.rsi14}</b> &nbsp;` +
      `vol <b>${c.vratio}×</b> &nbsp;` +
      `VWAP <b style="color:${vdc}">${vds}</b> &nbsp;` +
      `${reg} &nbsp;${rvChip(c.rv_pct)}${sqz} ` +
      `<span style="color:var(--muted)">${c.session} ${DAYS[c.dow]??''}</span>`;
    renderSpark(tf, c.price);
    if (tf === '15m') {
      const sb = document.getElementById('shSession');
      if (sb) sb.textContent = SESSIONS[c.session] || c.session;
    }
  }

  function setPrice(p) {
    const el = document.getElementById('shPriceMain'); if (!el) return;
    el.textContent = '$' + p.toLocaleString('en-US', {minimumFractionDigits:2, maximumFractionDigits:2});
    el.className = 'sh-price-main' + (p > prevPrice ? ' sh-price-up' : p < prevPrice ? ' sh-price-dn' : '');
    sessionHigh = Math.max(sessionHigh, p);
    sessionLow  = Math.min(sessionLow, p);
    const sub = document.getElementById('shPriceSub');
    if (sub) {
      const h = sessionHigh > 0        ? '$' + Math.round(sessionHigh).toLocaleString() : '—';
      const l = sessionLow < Infinity  ? '$' + Math.round(sessionLow).toLocaleString()  : '—';
      sub.textContent = `BTC / USDT   H: ${h}   L: ${l}`;
    }
    prevPrice = p;
  }

  function updateVol(vratio) {
    if (vratio == null) return;
    if (_lastVratio !== null && Math.abs(vratio - _lastVratio) < 0.01) return;
    _lastVratio = vratio;
    const chip = document.getElementById('shVolChip');
    const text = document.getElementById('shVolText');
    const bar  = document.getElementById('shVolBar');
    if (!chip) return;
    text.textContent = vratio.toFixed(2) + '×';
    chip.classList.remove('vol-hot','vol-warm','vol-norm');
    const w = Math.min(100, vratio/4*100).toFixed(1) + '%';
    if      (vratio >= 2.0) { chip.classList.add('vol-hot');  bar.style.background='var(--green)'; }
    else if (vratio >= 1.5) { chip.classList.add('vol-warm'); bar.style.background='var(--heat-amber)'; }
    else                    { chip.classList.add('vol-norm'); bar.style.background='var(--muted)'; }
    bar.style.width = w;
  }

  // Clock
  setInterval(() => {
    const el = document.getElementById('shTime');
    if (el) el.textContent = new Date().toISOString().slice(11,19) + ' UTC';
  }, 1000);

  // Seed sparklines from REST on load
  async function seedSparks() {
    for (const tf of ['5m','15m','1h']) {
      try {
        const r = await fetch(`/api/candles/${tf}?limit=40`);
        const rows = await r.json();
        if (Array.isArray(rows)) {
          sparkData[tf] = rows.map(r => +(r.close ?? r.c)).filter(Number.isFinite).slice(-40);
          renderSpark(tf, null);
        }
      } catch(e) {}
    }
  }
  seedSparks();

  // ── WebSocket ─────────────────────────────────────────────────────────────
  function connect() {
    const ws = new WebSocket(`ws://${location.host}/ws`);
    ws.onopen = () => {
      const dot = document.getElementById('shDot'), lbl = document.getElementById('shConnLbl');
      if (dot) dot.classList.add('live');
      if (lbl) lbl.textContent = 'Live';
    };
    ws.onclose = () => {
      const dot = document.getElementById('shDot'), lbl = document.getElementById('shConnLbl');
      if (dot) dot.classList.remove('live');
      if (lbl) lbl.textContent = 'Reconnecting…';
      setTimeout(connect, 3000);
    };
    ws.onmessage = e => {
      try {
        const msg = JSON.parse(e.data);
        if (msg.type === 'tick') {
          setPrice(msg.price);
          if (msg.live_vratio != null) updateVol(msg.live_vratio);
        } else if (msg.type === 'dragon_status' || msg.type === 'sniper_status') {
          if (msg.candle && ['5m','15m','1h'].includes(msg.tf)) updateStrip(msg.tf, msg.candle);
        } else if (msg.type === 'init') {
          if (msg.candles) {
            for (const tf of ['5m','15m','1h']) {
              if (msg.candles[tf]) updateStrip(tf, msg.candles[tf]);
            }
          }
        }
      } catch(err) {}
    };
    return ws;
  }
  window._sharedHeaderWS = connect();
})();

/* ══ EKART SMART ══ app logic (vanilla JS, no framework) */
'use strict';

const S = {
  view: 'dashboard',
  q: '',
  filters: { group: '', hub: '', tier: '', type: '', delivered: '',
             promise: '', days: '' },
  sort: 'shipment_id', order: 'asc',
  page: 1, perPage: 50,
  overview: null, facets: null,
  prefixes: [], pos4: [],
  shipCols: [
    ['shipment_id', 'Shipment', 'mono'],
    // ⚠️ (10-Dec round-13) ITEM NAME column - user ne isko maanga tha
    //    (list me item name nahi dikh raha tha).
    ['item_names', 'Item name', 'wrap'],
    ['status', 'Status', ''],
    ['delivery_hub', 'Hub', ''],
    ['current_hub', 'Current hub', ''],
    ['delivery_pincode', 'Pin', ''],
    ['total_price', 'COD', 'num'],
    ['number_of_attempts', 'Att', 'num'],
    ['bag_id', 'Bag', 'mono'],
    ['items_count', 'Items', 'num'],
    ['customer_promise_date', 'Promise', ''],
    ['promise_met', 'P-met', ''],
    ['days_in_transit', 'Days', 'num'],
    ['latest_update_time', 'Updated', ''],
  ],
};

const COLORS = ['#3b82f6', '#f59e0b', '#22c55e', '#a855f7', '#06b6d4',
                '#ef4444', '#ec4899', '#84cc16', '#f97316', '#64748b'];

const $ = s => document.querySelector(s);
const $$ = s => Array.from(document.querySelectorAll(s));
const esc = v => String(v == null ? '' : v)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;')
  .replace(/>/g, '&gt;').replace(/"/g, '&quot;')
  .replace(/'/g, '&#39;');

function toast(msg, kind) {
  const t = $('#toast');
  t.textContent = msg;
  t.className = 'toast ' + (kind || '');
  t.classList.remove('hidden');
  clearTimeout(t._t);
  t._t = setTimeout(() => t.classList.add('hidden'), 4200);
}

async function api(path, opts) {
  const r = await fetch(path, opts);
  // ⚠️ (08-Dec) server HTML error page (nginx 504/502/503) bhi bhej sakta
  // hai (request 60s se zyada chala, ya app ka 45-min refresh chal raha).
  // Pehle `r.json()` seedha call karne se "Unexpected token '<'" ka
  // cryptic error aata tha - ab clear message + ek automatic retry.
  let data = null;
  let raw = '';
  try { raw = await r.text(); } catch (e) { raw = ''; }
  try {
    data = raw ? JSON.parse(raw) : null;
  } catch (e) {
    if (r.status === 404 && !raw) return null;
    throw new Error(
      r.status === 504 || r.status === 502 || r.status === 503
        ? 'Server busy (' + r.status + ') - request time out ho gaya. ' +
          'Thodi der baad dobara try karein.'
        : 'Server ne JSON ke bajaye error page bheja (HTTP ' + r.status +
          ') - page refresh karke dobara try karein.');
  }
  if (!r.ok && r.status !== 404) {
    throw new Error((data && data.error) || r.statusText || ('HTTP ' + r.status));
  }
  return data;
}

/* Retry wrapper - 502/503/504 par ek baar dobara (app restart window). */
async function apiRetry(path, opts, tries) {
  const n = tries === undefined ? 2 : tries;
  let last = null;
  for (let i = 0; i < n; i++) {
    try {
      return await api(path, opts);
    } catch (e) {
      last = e;
      const msg = String(e && e.message || '');
      if (!/Server busy|error page/.test(msg)) throw e;
      if (i + 1 < n) await new Promise(r2 => setTimeout(r2, 1500));
    }
  }
  throw last;
}

/* ── LONG request helper (09-Dec web 504 fix) ───────────────────────
   LiteSpeed 60 s par request kaat kar APNA HTML 504 page bhejta hai -
   `r.json()` us page par "Unexpected token '<', "<html> <h"... is not
   valid JSON" deta tha (Smart Search -> Bulk Bags). Ye helper:
     * text pehle padhta hai (JSON.parse crash nahi karta),
     * 502/503/504 par CLEAR message + background-job hint,
     * browser-side timeout (AbortController) - screen hang nahi hoga.
*/
async function apiLong(path, opts, timeoutMs) {
  const ms = timeoutMs || 75000;
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), ms);
  let r;
  try {
    r = await fetch(path, Object.assign({}, opts || {}, { signal: ctl.signal }));
  } catch (e) {
    clearTimeout(timer);
    if (e && e.name === 'AbortError') {
      throw new Error('Request time out ho gaya (' + Math.round(ms / 1000) +
        's). Kam IDs karke try karein, ya background "Bulk Bag search" job ' +
        'use karein (usme time limit nahi hai).');
    }
    throw e;
  }
  clearTimeout(timer);
  let raw = '';
  try { raw = await r.text(); } catch (e) { raw = ''; }
  let data = null;
  try {
    data = raw ? JSON.parse(raw) : null;
  } catch (e) {
    if (r.status === 504 || r.status === 502 || r.status === 503) {
      throw new Error('Server ne request 60 second se zyada chalne diya (HTTP ' +
        r.status + ') - is batch ke liye background "Bulk Bag search" job use ' +
        'karein ya kam IDs karke try karein.');
    }
    throw new Error('Server ne JSON ke bajaye error page bheja (HTTP ' +
      r.status + ') - page refresh karke dobara try karein.');
  }
  if (!r.ok && r.status !== 404) {
    throw new Error((data && data.error) || ('HTTP ' + r.status));
  }
  return data;
}

/* ── STATUS VISUAL HELPERS ── */
function groupChip(g) {
  const map = {
    DELIVERED: 'ok', EXPECTED: 'info', AT_HUB: 'purple',
    OUT_FOR_DELIVERY: 'warn', DELIVERY_UPDATE: 'info',
    UNDELIVERED: 'bad', IN_TRANSIT: '', NOT_FOUND: 'gray',
    UNKNOWN: 'gray'
  };
  const c = map[g] !== undefined ? map[g] : '';
  return `<span class="chip ${c}">${esc(g || '?')}</span>`;
}
function promiseChip(p) {
  if (p === 'YES') return '<span class="chip ok">met</span>';
  if (p === 'NO')  return '<span class="chip bad">overdue</span>';
  return '<span class="chip gray">n/a</span>';
}
function rowClass(s) {
  if (s.status === 'NOT_FOUND') return 'nf';
  return s.is_delivered === 'YES' ? 'delivered' : 'undelivered';
}

/* ── BOOT ── */
async function boot() {
  try {
    const d = await api('/api/meta');
    S.overview = d.overview;
    S.facets = d.facets;
    renderKpis(d.overview);
    renderDonut(d.overview);
    renderAgeing(d.overview);
    renderHubs(d.overview);
    renderMix(d.overview);
    fillFacets(d.facets);
    $('#badgeShip').textContent = d.overview.total;
    $('#badgeBag').textContent = d.overview.bulk_bags || d.overview.unique_bags;
    $('#badgeItem').textContent = d.overview.items;
    if (d.item_match) {
      const bil = $('#badgeItemList');
      if (bil) bil.textContent = d.item_match.groups || 0;
    }
    const bl = $('#badgeLead');
    if (bl) bl.textContent = d.assigned || 0;
    const bp = $('#searchBridgePhone');
    if (bp && !bp.value && d.bridge_phone) bp.value = d.bridge_phone;
    $('#footAdmin').textContent = d.admin || 'admin';
    $('#footGen').textContent = (d.overview.meta_generated || '—')
      .replace(/^\d{4}-\d{2}-\d{2} /, '');
    $('#footCod').textContent = '₹' + Number(d.overview.cod_total)
      .toLocaleString('en-IN');
    $('#dashSub').textContent =
      `${d.overview.total} shipments · ${d.overview.found} in TMS · ` +
      `source: ${d.overview.source || 'bulk search'}`;
    renderPrefixUI(d);
    loadStatusFilter();
    await Promise.all([loadWatch(), loadShipments()]);
    try { loadDashDp(); } catch (e) { console.error("optional: " + e.message); /* optional */ }
    try { loadBagsCreator(); } catch (e) { console.error("optional: " + e.message); /* optional */ }
    try { loadCallLog(); } catch (e) { console.error("optional: " + e.message); /* optional */ }
    checkVpn();
  } catch (e) {
    toast('Load fail: ' + e.message, 'bad');
  }
  const f = document.body.dataset.focus;
  if (f) openShipment(f);
}

/* ── TRACKING-ID PREFIX EXCLUSION ── */
function renderPrefixUI(d) {
  const prefs = (d && d.exclude_prefixes) || S.prefixes || [];
  const pos4 = (d && (d.exclude_pos4 || d.pos4)) || S.pos4 || [];
  const hidden = d && d.hidden_tracking_ids != null
    ? d.hidden_tracking_ids
    : ((d && d.overview && d.overview.hidden_tracking_ids) ||
       (d && d.hidden_shipments) ||
       ((d && d.overview && d.overview.hidden_shipments) || 0));
  const hiddenRows = d && d.hidden_item_rows != null
    ? d.hidden_item_rows
    : ((d && d.overview && d.overview.hidden_item_rows) || 0);
  S.prefixes = prefs;
  S.pos4 = pos4;
  const inp = $('#prefixInput');
  if (inp && document.activeElement !== inp) inp.value = prefs.join(', ');
  const box = $('#prefixPos4');
  if (box) box.checked = !!pos4.includes('P');
  const boxR = $('#prefixPos4R');
  if (boxR) boxR.checked = !!pos4.includes('R');
  const hint = $('#prefixHint');
  if (hint) {
    const rules = pos4.length + prefs.length;
    const extraRows = hiddenRows > hidden
      ? ` (+${hiddenRows.toLocaleString('en-IN')} item rows)` : '';
    hint.textContent = rules
      ? (rules + ' rule(s) active · ' +
         Number(hidden).toLocaleString('en-IN') +
         ' tracking ID(s) hidden' + extraRows)
      : 'No prefix excluded';
  }
  const act = $('#prefixActive');
  if (act) {
    const chips = [];
    pos4.forEach(ch => chips.push(
      `<span class="chip bad">4th char = ${esc(ch)}</span>`));
    prefs.forEach(p => chips.push(`<span class="chip bad">${esc(p)}</span>`));
    act.innerHTML = chips.length
      ? 'Hidden in every view (shipments, items, item list, bags, leads, ' +
        'hubs, reports and the mobile apps): ' + chips.join('') +
        ` <b>${Number(hidden).toLocaleString('en-IN')}</b> tracking ID(s) hidden.`
      : 'All tracking IDs are visible in every view.';
  }
  const act2 = $('#prefixActive2');
  if (act2) {
    act2.innerHTML = pos4.length
      ? 'Active 4th-character rules: ' +
        pos4.map(ch => `<span class="chip bad">${esc(ch)}</span>`).join('')
      : 'No 4th-character rule active.';
  }
  renderExclusionChips();
}

/* ── removable chips (prefixes + pos4 chars) ── */
function renderExclusionChips() {
  const pc = $('#prefixChips');
  if (pc) {
    pc.innerHTML = (S.prefixes || []).map(p =>
      `<span class="chip-x" data-rm-pfx="${esc(p)}" title="Remove ${esc(p)}">` +
      `${esc(p)}<b>&times;</b></span>`).join('');
  }
  const zc = $('#prefixPos4Chips');
  if (zc) {
    zc.innerHTML = (S.pos4 || []).map(c =>
      `<span class="chip-x" data-rm-pos4="${esc(c)}" title="Remove ${esc(c)}">` +
      `4th char ${esc(c)}<b>&times;</b></span>`).join('');
  }
  const stc = $('#statusChips');
  if (stc) {
    stc.innerHTML = (S.statuses || []).map(s =>
      `<span class="chip-x" data-rm-st="${esc(s)}" title="Remove ${esc(s)}">` +
      `${esc(s)}<b>&times;</b></span>`).join('');
  }
  const badge = $('#badgeExcl');
  if (badge) {
    badge.textContent = (S.prefixes || []).length + (S.pos4 || []).length +
      (S.statuses || []).length + (S.excludeRto ? 1 : 0);
  }
}

/* 4th-character rules collect karo (P + R + custom) */
function collectPos4() {
  const out = [];
  const p = $('#prefixPos4');
  const r = $('#prefixPos4R');
  if (p && p.checked) out.push('P');
  if (r && r.checked) out.push('R');
  (S.pos4 || []).forEach(c => {
    if (!out.includes(c) && c !== 'P' && c !== 'R') out.push(c);
  });
  return out;
}

async function applyPrefixFilter() {
  const val = ($('#prefixInput').value || '').trim();
  const pos4 = collectPos4();
  const btn = $('#prefixApply');
  if (btn) btn.disabled = true;
  try {
    const r = await api('/api/prefix-filter', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prefixes: val, pos4: pos4 })
    });
    if (r.ok === false) { toast(r.error || 'Fail', 'bad'); return; }
    const rules = (r.prefixes || []).length + (r.pos4 || []).length;
    toast(rules
      ? (rules + ' rule(s) applied · ' + r.hidden +
         ' tracking ID(s) hidden')
      : 'Prefix filter cleared', 'ok');
    await reloadAfterFilter();
  } catch (e) {
    toast('Fail: ' + e.message, 'bad');
  } finally {
    if (btn) btn.disabled = false;
  }
}

/* ── STATUS EXCLUSION (status-wise hide + RTO / Marked RTO) ── */
S.statuses = [];
S.excludeRto = true;
S.statusOptions = [];

function renderStatusUI(d) {
  const sts = (d && (d.statuses || d.status)) || S.statuses || [];
  const rto = d && d.exclude_rto !== undefined
    ? !!d.exclude_rto : (d && d.exclude_rto === false ? false : S.excludeRto);
  const hidden = d && d.hidden_shipments !== undefined
    ? d.hidden_shipments : (d && d.hidden) || 0;
  const total = d && d.total !== undefined ? d.total : 0;
  const marked = (d && (d.marked_rto || d.marked_rto_count)) || 0;
  const opts = (d && d.available) || S.statusOptions || [];
  S.statuses = sts;
  S.excludeRto = rto;
  S.statusOptions = opts;
  const inp = $('#statusInput');
  if (inp && document.activeElement !== inp) inp.value = sts.join(', ');
  const box = $('#statusRto');
  if (box) box.checked = !!rto;
  const hint = $('#statusHint');
  if (hint) {
    const rules = sts.length + (rto ? 1 : 0);
    hint.textContent = rules
      ? (rules + ' rule(s) active · ' + hidden + ' shipment(s) hidden')
      : 'No status excluded';
  }
  const act = $('#statusActive');
  if (act) {
    const chips = [];
    if (rto) chips.push('<span class="chip bad">RTO / Marked RTO</span>');
    sts.forEach(s => chips.push('<span class="chip bad">' + esc(s) + '</span>'));
    act.innerHTML = chips.length
      ? 'Hidden in every view (shipments, items, item list, bags, leads, ' +
        'hubs, reports and the mobile apps): ' + chips.join('') +
        ' <b>' + hidden + '</b> shipment(s) hidden.'
      : 'Every status is visible in every view.';
    if (marked) {
      act.innerHTML += ' <b>' + marked + '</b> shipment(s) are marked as ' +
        '<b>Marked RTO</b> (hub name contains MPHub).';
    }
  }
  const list = $('#statusList');
  if (list) {
    if (!opts.length) {
      list.innerHTML = '<span class="dim">No status data yet.</span>';
    } else {
      list.innerHTML = opts.map(o => {
        const on = sts.some(x => String(x).toLowerCase()
          === String(o.status).toLowerCase());
        return '<label class="' + (on ? 'on' : '') + '" data-st="' +
          esc(o.status) + '"><input type="checkbox"' +
          (on ? ' checked' : '') + '><span>' + esc(o.status) +
          '</span><span class="n">' + (o.count || 0) + '</span></label>';
      }).join('');
      list.querySelectorAll('input').forEach(cb => {
        cb.onchange = () => {
          const lab = cb.closest('label');
          if (lab) lab.classList.toggle('on', cb.checked);
          syncStatusInput();
        };
      });
    }
  }
  renderExclusionChips();
}

function syncStatusInput() {
  const list = $('#statusList');
  const inp = $('#statusInput');
  if (!list || !inp) return;
  const picked = [];
  list.querySelectorAll('input').forEach(cb => {
    if (!cb.checked) return;
    const lab = cb.closest('label');
    const st = lab && lab.dataset.st;
    if (st) picked.push(st);
  });
  inp.value = picked.join(', ');
}

async function applyStatusFilter() {
  const inp = $('#statusInput');
  const box = $('#statusRto');
  const val = (inp && inp.value || '').trim();
  const rto = !!(box && box.checked);
  const btn = $('#statusApply');
  if (btn) btn.disabled = true;
  try {
    const r = await api('/api/status-filter', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ statuses: val, exclude_rto: rto })
    });
    if (r.ok === false) { toast(r.error || 'Fail', 'bad'); return; }
    const rules = (r.statuses || []).length + (r.exclude_rto ? 1 : 0);
    toast(rules
      ? (rules + ' rule(s) applied · ' + r.hidden + ' shipment(s) hidden')
      : 'Status filter cleared', 'ok');
    renderStatusUI(r);
    await reloadAfterFilter();
  } catch (e) {
    toast('Fail: ' + e.message, 'bad');
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function loadStatusFilter() {
  try {
    const r = await api('/api/status-filter');
    renderStatusUI(r);
  } catch (e) { console.error("ignore card: " + e.message); /* ignore - card stays empty */ }
}

/* Exclusions menu - fresh state dono APIs se */
async function loadExclusions() {
  try {
    const p = await api('/api/prefix-filter');
    renderPrefixUI(p);
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
  try {
    const s = await api('/api/status-filter');
    renderStatusUI(s);
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}

async function reloadAfterFilter() {
  const d = await api('/api/meta');
  S.overview = d.overview;
  S.facets = d.facets;
  renderKpis(d.overview);
  renderDonut(d.overview);
  renderAgeing(d.overview);
  renderHubs(d.overview);
  renderMix(d.overview);
  fillFacets(d.facets);
  $('#badgeShip').textContent = d.overview.total;
  $('#badgeBag').textContent = d.overview.bulk_bags || d.overview.unique_bags;
  $('#badgeItem').textContent = d.overview.items;
  if (d.item_match) {
    const bil = $('#badgeItemList');
    if (bil) bil.textContent = d.item_match.groups || 0;
  }
  renderPrefixUI(d);
  $('#dashSub').textContent =
    `${d.overview.total} shipments · ${d.overview.found} in TMS · ` +
    `source: ${d.overview.source || 'bulk search'}`;
  await loadWatch();
  showView(S.view);
}

/* ── DASHBOARD ── */
function renderKpis(o) {
  const pct = o.total ? Math.round(o.delivered / o.total * 100) : 0;
  const cards = [
    ['Total Shipments', o.total, `${o.found} in TMS`, ''],
    ['Delivered', o.delivered, pct + '% of total', 'ok'],
    ['Non-delivered', o.non_delivered,
      o.missing ? (o.missing + ' not in TMS') : 'all in TMS',
      o.non_delivered ? 'warn' : 'ok'],
    ['COD Value', '₹' + Number(o.cod_total).toLocaleString('en-IN'),
      'to collect', 'info'],
    ['Promise Overdue', o.promise_late, 'past due date',
      o.promise_late ? 'bad' : 'ok'],
    ['Bulk Bags', o.bulk_bags || 0,
      (o.bulk_bag_links || 0) + ' shipment links', 'purple'],
    ['Items', o.items, 'shipments with item data', ''],
    ['Data Age', o.meta_generated ? o.meta_generated.slice(0, 10) : '—',
      'bulk search snapshot', ''],
  ];
  $('#kpiRow').innerHTML = cards.map(c => `
    <div class="kpi ${c[3]}">
      <div class="kpi-label">${esc(c[0])}</div>
      <div class="kpi-val">${esc(c[1])}</div>
      <div class="kpi-sub">${esc(c[2])}</div>
    </div>`).join('');
}

function renderDonut(o) {
  const g = o.groups || [];
  const total = g.reduce((a, b) => a + b[1], 0) || 1;
  let acc = 0;
  const segs = g.map((x, i) => {
    const from = acc / total * 360;
    acc += x[1];
    const to = acc / total * 360;
    const col = COLORS[i % COLORS.length];
    return `${col} ${from}deg ${to}deg`;
  }).join(',');
  $('#donut').style.background =
    g.length ? `conic-gradient(${segs})` : 'var(--card2)';
  $('#donut').innerHTML = '';
  $('#donut').insertAdjacentHTML('beforeend',
    `<div class="donut-center"><div><b>${total}</b><span>shipments</span></div></div>`);
  $('#donutTotal').textContent = total + ' total';
  $('#donutLegend').innerHTML = g.map((x, i) => `
    <div class="leg">
      <span class="leg-dot" style="background:${COLORS[i % COLORS.length]}"></span>
      <span class="leg-name" title="${esc(x[0])}">${esc(x[0])}</span>
      <span class="leg-val">${x[1]}</span>
      <span class="leg-pct">${(x[1] / total * 100).toFixed(1)}%</span>
    </div>`).join('');
}

function barBlock(container, rows, color) {
  if (!rows.length) {
    container.innerHTML = '<div class="muted">No data</div>';
    return;
  }
  const max = Math.max(...rows.map(r => r[1]));
  container.innerHTML = rows.map((r, i) => `
    <div class="bar-row">
      <span class="bar-name" title="${esc(r[0])}">${esc(r[0])}</span>
      <span class="bar-track"><span class="bar-fill" style="width:${(r[1] / max * 100)
        .toFixed(1)}%;background:${color ? color(i) :
        COLORS[i % COLORS.length]}"></span></span>
      <span class="bar-val">${r[1]}</span>
    </div>`).join('');
}

function renderAgeing(o) {
  const a = o.ageing || {};
  const rows = Object.entries(a).map(([k, v]) => [k + ' days', v]);
  barBlock($('#ageingBars'), rows, i => ['#22c55e', '#06b6d4', '#f59e0b',
    '#f97316', '#ef4444'][i % 5]);
}

function renderHubs(o) {
  barBlock($('#hubBars'), (o.hubs || []).slice(0, 16));
}

function renderMix(o) {
  const groups = o.groups || [];
  const total = groups.reduce((a, b) => a + b[1], 0) || 1;
  const tier = o.tiers || [];
  $('#mixRows').innerHTML = `
    <div class="mix-row">
      <span class="mix-label">By status</span>
      <span class="mix-track">${groups.map((g, i) =>
        `<span class="mix-seg" style="width:${(g[1] / total * 100)
          .toFixed(2)}%;background:${COLORS[i % COLORS.length]}"
          title="${esc(g[0])}: ${g[1]}"></span>`).join('')}</span>
    </div>
    <div class="mix-row">
      <span class="mix-label">By tier</span>
      <span class="mix-track">${tier.map((t, i) =>
        `<span class="mix-seg" style="width:${(t[1] / total * 100)
          .toFixed(2)}%;background:${COLORS[(i + 3) % COLORS.length]}"
          title="${esc(t[0])}: ${t[1]}"></span>`).join('')}</span>
    </div>
    <div class="mix-row">
      <span class="mix-label">By type</span>
      <span class="mix-track">${(o.types || []).map((t, i) =>
        `<span class="mix-seg" style="width:${(t[1] / total * 100)
          .toFixed(2)}%;background:${COLORS[(i + 5) % COLORS.length]}"
          title="${esc(t[0])}: ${t[1]}"></span>`).join('')}</span>
    </div>
    <div class="mix-legend">
      ${groups.map((g, i) => `<span><i style="background:${COLORS[i % COLORS.length]}
        "></i>${esc(g[0])} (${g[1]})</span>`).join('')}
    </div>`;
}

async function loadWatch() {
  const tb = $('#watchTbl tbody');
  try {
    const r = await api('/api/shipments?group=UNDELIVERED&per_page=40'
      + '&sort=days_in_transit&order=desc');
    if (!r.rows.length) {
      const r2 = await api('/api/shipments?per_page=40&sort=days_in_transit'
        + '&order=desc');
      tb.innerHTML = r2.rows.map(rowHtml).join('')
        || '<tr><td colspan="6" class="dim pad">No shipments</td></tr>';
    } else {
      tb.innerHTML = r.rows.map(rowHtml).join('');
    }
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="6" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

function rowHtml(s) {
  return `<tr class="${rowClass(s)}" data-sid="${esc(s.shipment_id)}">
    <td class="mono">${esc(s.shipment_id)}</td>
    <td>${groupChip(s.status_group)}</td>
    <td class="wrap" title="${esc(s.delivery_hub)}">${esc(s.delivery_hub || '—')}</td>
    <td>${promiseChip(s.promise_met)}</td>
    <td class="num">${s.total_price != null && s.total_price !== ''
      ? Number(s.total_price).toLocaleString('en-IN') : '—'}</td>
    <td class="mono dim">${esc(s.bag_id || '—')}</td>
  </tr>`;
}

/* ── FACETS ── */
function fillFacets(f) {
  const set = (id, list, label) => {
    const el = $(id);
    const cur = el.value;
    el.innerHTML = `<option value="">${label}</option>` +
      list.map(([v, n]) =>
        `<option value="${esc(v)}">${esc(v)} (${n})</option>`).join('');
    el.value = cur;
  };
  set('#fGroup', f.group, 'All status groups');
  set('#fHub', f.hub, 'All hubs');
  set('#fTier', f.tier, 'All tiers');
  set('#fType', f.type, 'All types');
}

/* ── SHIPMENTS ── */
function queryString() {
  const p = new URLSearchParams();
  const st = ls('shipments');
  const q = st.q || S.q;
  if (q) p.set('q', q);
  Object.entries(S.filters).forEach(([k, v]) => { if (v) p.set(k, v); });
  p.set('sort', S.sort);
  p.set('order', S.order);
  p.set('page', st.page || S.page);
  p.set('per_page', st.perPage || S.perPage);
  if (shHiddenOn()) p.set('show_hidden', '1');
  return p.toString();
}

/* ── "Show excluded" toggle (shipments view) ── */
const SH_HIDDEN_KEY = 'ekart.shipments.showHidden';

function shHiddenOn() {
  const e = $('#shShowHidden');
  return !!(e && e.checked);
}

function shSaveHidden() {
  try { localStorage.setItem(SH_HIDDEN_KEY, shHiddenOn() ? '1' : '0'); }
  catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}

function shRestoreHidden() {
  try {
    const v = localStorage.getItem(SH_HIDDEN_KEY);
    const e = $('#shShowHidden');
    if (e && v !== null) e.checked = (v === '1');
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}

/* ══ GENERIC LIST — pagination + bulk filter + delete selected ══════════
   Har list view me same 3 cheezein:
     · search box  (server side filter - fast)
     · page size + page buttons (sirf ek page data bhejti hai)
     · Delete selected  (per row checkbox) + Delete by prefix
   ---------------------------------------------------------------------- */
const LS = {};

function ls(key) {
  if (!LS[key]) {
    LS[key] = {page: 1, perPage: 50, q: '', ids: [], sel: new Set(), loader: null};
  }
  return LS[key];
}

function lsParams(key, extra) {
  const st = ls(key);
  const p = new URLSearchParams();
  if (st.q) p.set('q', st.q);
  if (st.perPage) p.set('per_page', st.perPage);
  if (st.page) p.set('page', st.page);
  if (extra) {
    Object.keys(extra).forEach(k => {
      const v = extra[k];
      if (v !== undefined && v !== null && v !== '') p.set(k, v);
    });
  }
  return p.toString();
}

function lsSetIds(key, ids) {
  const st = ls(key);
  st.ids = (ids || []).filter(x => x !== null && x !== undefined && x !== '');
  Array.from(st.sel).forEach(id => { if (!st.ids.includes(id)) st.sel.delete(id); });
  lsSelInfo(key);
}

function lsSelInfo(key) {
  const st = ls(key);
  const tools = document.querySelector(`[data-lstools="${key}"]`);
  if (!tools) return;
  const cnt = tools.querySelector('.ls-count');
  if (cnt) {
    cnt.textContent = st.sel.size
      ? `${st.sel.size.toLocaleString('en-IN')} selected of ` +
        `${st.ids.length.toLocaleString('en-IN')} on this page`
      : '';
  }
  const del = tools.querySelector('.ls-del');
  if (del) del.disabled = !st.sel.size;
}

function lsWireChecks(key) {
  const st = ls(key);
  document.querySelectorAll(`input.ls-row[data-lskey="${key}"]`).forEach(cb => {
    cb.checked = st.sel.has(cb.dataset.sid);
    cb.onclick = ev => {
      ev.stopPropagation();
      if (cb.checked) st.sel.add(cb.dataset.sid); else st.sel.delete(cb.dataset.sid);
      lsSelInfo(key);
    };
  });
  const all = document.querySelector(`input.ls-all[data-lskey="${key}"]`);
  if (all) {
    all.checked = st.ids.length > 0 && st.ids.every(id => st.sel.has(id));
    all.indeterminate = !all.checked && st.sel.size > 0;
    all.onchange = () => {
      st.ids.forEach(id => {
        if (all.checked) st.sel.add(id); else st.sel.delete(id);
      });
      lsWireChecks(key);
      lsSelInfo(key);
    };
  }
}

function lsPager(key, r) {
  const el = document.querySelector(`[data-lspager="${key}"]`);
  if (!el) return;
  const pages = r.pages || 1;
  const cur = r.page || 1;
  let h = `<button class="pg" data-go="${cur - 1}" ${cur <= 1 ? 'disabled' : ''}>‹</button>`;
  const win = [];
  for (let i = 1; i <= pages; i++) {
    if (i === 1 || i === pages || Math.abs(i - cur) <= 2) win.push(i);
    else if (win[win.length - 1] !== '…') win.push('…');
  }
  win.forEach(i => {
    h += i === '…' ? '<span class="pg" style="border:0;background:none">…</span>'
      : `<button class="pg ${i === cur ? 'on' : ''}" data-go="${i}">${i}</button>`;
  });
  h += `<button class="pg" data-go="${cur + 1}" ${cur >= pages ? 'disabled' : ''}>›</button>`;
  h += `<span class="pg-info">${(r.total || 0).toLocaleString('en-IN')} rows · ` +
    `${r.per_page || 0}/page · page ${cur}/${pages}</span>`;
  el.innerHTML = h;
  el.querySelectorAll('.pg[data-go]').forEach(b => b.onclick = () => {
    const n = parseInt(b.dataset.go, 10);
    if (n >= 1 && n <= pages) {
      const st = ls(key);
      st.page = n;
      st.sel.clear();
      if (st.loader) st.loader();
    }
  });
}

function lsInit(key, loader, kind) {
  const st = ls(key);
  st.loader = loader;
  st.kind = kind || st.kind;
  const tools = document.querySelector(`[data-lstools="${key}"]`);
  // har list view me "Export selected (Excel)" - generic button
  if (tools && kind && !tools.querySelector('.ls-exp')) {
    const b = document.createElement('button');
    b.className = 'btn sm ghost ls-exp';
    b.type = 'button';
    b.textContent = 'Export selected';
    b.onclick = () => lsExport(key, kind);
    const clr = tools.querySelector('.ls-clear');
    if (clr) tools.insertBefore(b, clr); else tools.appendChild(b);
  }
  const q = tools ? tools.querySelector('.ls-q') : null;
  const per = tools ? tools.querySelector('.ls-per')
    : document.querySelector(`.ls-per[data-lsper="${key}"]`);
  if (q) {
    let t = null;
    q.oninput = () => {
      clearTimeout(t);
      t = setTimeout(() => {
        st.q = q.value.trim();
        st.page = 1;
        st.sel.clear();
        loader();
      }, 320);
    };
  }
  if (per) {
    per.onchange = () => {
      st.perPage = parseInt(per.value, 10) || 50;
      st.page = 1;
      st.sel.clear();
      loader();
    };
  }
  if (tools) {
    const clr = tools.querySelector('.ls-clear');
    if (clr) {
      clr.onclick = () => {
        if (q) q.value = '';
        st.q = '';
        st.page = 1;
        st.sel.clear();
        loader();
      };
    }
    const del = tools.querySelector('.ls-del');
    if (del) del.onclick = () => lsDelete(key, del.dataset.kind || 'shipments');
    const pfx = tools.querySelector('.ls-prefix');
    if (pfx) pfx.onclick = openPurge;
  }
}

async function lsExport(key, kind) {
  const st = ls(key);
  const ids = Array.from(st.sel);
  if (!ids.length) { toast('Select rows first', 'bad'); return; }
  toast('Preparing the Excel file…');
  try {
    const r = await fetch('/api/export/rows', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({kind: kind, ids: ids})
    });
    if (!r.ok) {
      let m = 'Export failed';
      try { m = (await r.json()).error || m; } catch (e) {}
      toast(m, 'bad');
      return;
    }
    const blob = await r.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'ekart-' + kind + '-' +
      new Date().toISOString().slice(0, 10) + '.xlsx';
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 2000);
    toast(`Exported ${ids.length.toLocaleString('en-IN')} row(s)`, 'ok');
  } catch (e) {
    toast(e.message || 'Export failed', 'bad');
  }
}

async function lsDelete(key, kind) {
  if (kind === 'team') return lsTeamDelete();
  const st = ls(key);
  const ids = Array.from(st.sel);
  if (!ids.length) { toast('Select rows first', 'bad'); return; }
  const what = kind === 'bags' ? 'bag' : 'shipment';
  if (!confirm(
    `Delete ${ids.length} ${what}(s) from the app data?\n\n` +
    `This removes the data, customer details, assignments, statuses and the ` +
    `call log. Deleted tracking IDs are kept in a private backup file.`)) return;
  try {
    const url = kind === 'bags' ? '/api/data/delete-bags' : '/api/data/delete-ids';
    const r = await api(url, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ids: ids, confirm: 'DELETE'})
    });
    if (!r.ok) { toast(r.error || 'Delete failed', 'bad'); return; }
    const d = r.deleted || {};
    const n = kind === 'bags' ? (d.bags || 0) : (d.shipments || 0);
    toast(`Deleted ${n} ${what}(s)`, 'ok');
    st.sel.clear();
    st.page = 1;
    if (typeof boot === 'function') boot();
    st.loader();
  } catch (e) { toast('Delete failed: ' + e.message, 'bad'); }
}

/* Chhoti list (client side) ke liye - page size + pager */
function lsClientPager(key, rows, render) {
  const st = ls(key);
  const total = rows.length;
  const pages = Math.max(1, Math.ceil(total / st.perPage));
  if (st.page > pages) st.page = pages;
  const start = (st.page - 1) * st.perPage;
  render(rows.slice(start, start + st.perPage));
  lsPager(key, {total: total, page: st.page, per_page: st.perPage, pages: pages});
}

async function loadShipments() {
  const tb = $('#shipTbl tbody');
  tb.innerHTML = '<tr><td colspan="14" class="dim pad">Loading…</td></tr>';
  try {
    const r = await api('/api/shipments?' + queryString());
    const ex = r.exclusion || {};
    const vis = Number(ex.visible != null ? ex.visible : r.total || 0);
    const hid = Number(ex.hidden || 0);
    $('#shipSub').textContent =
      `${Number(r.total || 0).toLocaleString('en-IN')} matching · ` +
      `page ${r.page}/${r.pages || 1}` +
      (hid ? ` · ${hid.toLocaleString('en-IN')} excluded by your rules` : '');
    const xi = $('#shExclInfo');
    if (xi) {
      if (!ex.rules) {
        xi.textContent = 'No exclusion rules active';
      } else {
        const parts = [];
        if (ex.prefixes && ex.prefixes.length)
          parts.push('prefix ' + ex.prefixes.join(','));
        if (ex.pos4 && ex.pos4.length)
          parts.push('4th char ' + ex.pos4.join(','));
        if (ex.statuses && ex.statuses.length)
          parts.push('status ' + ex.statuses.join(','));
        if (ex.exclude_rto) parts.push('RTO');
        xi.innerHTML = `Showing <b>${vis.toLocaleString('en-IN')}</b> of ` +
          `<b>${Number(ex.total || 0).toLocaleString('en-IN')}</b> · hidden: ` +
          `${hid.toLocaleString('en-IN')} (${esc(parts.join(' · ') || 'rules')})` +
          (shHiddenOn() ? ' · <b>excluded bhi dikha rahe hain</b>' : '');
      }
    }
    $('#shipHead').innerHTML =
      '<th class="sel"><input type="checkbox" class="ls-all" data-lskey="shipments"></th>' +
      S.shipCols.map(c => {
        const on = S.sort === c[0];
        return `<th class="sortable ${c[2]}" data-sort="${c[0]}">${c[1]}
        <span class="arrow">${on ? (S.order === 'asc' ? '▲' : '▼') : '↕'}</span></th>`;
      }).join('');
    tb.innerHTML = r.rows.length
      ? r.rows.map(fullRowHtml).join('')
      : '<tr><td colspan="14" class="dim pad">No matching shipments</td></tr>';
    lsSetIds('shipments', r.rows.map(s => s.shipment_id));
    lsWireChecks('shipments');
    lsPager('shipments', r);
    $$('#shipTbl tbody tr[data-sid]').forEach(tr =>
      tr.onclick = () => openShipment(tr.dataset.sid));
    $$('#shipHead th.sortable').forEach(th => th.onclick = () => {
      const k = th.dataset.sort;
      if (S.sort === k) S.order = S.order === 'asc' ? 'desc' : 'asc';
      else { S.sort = k; S.order = 'asc'; }
      loadShipments();
    });
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="14" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

/* ── MANUAL SHEET SYNC FOR SHIPMENTS ────────────────────────────────────── */
async function syncShipmentsToSheet() {
  const btn = $('#sheetSyncShipBtn');
  const msg = $('#sheetSyncShipMsg');
  const orig = btn.textContent;
  btn.disabled = true;
  btn.textContent = '⏳ Pushing…';
  msg.textContent = '';
  msg.className = 'hint';
  try {
    const r = await fetch('/api/sheet-sync-shipments', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tab: 'shipments' })
    });
    let body = '';
    try { body = await r.text(); } catch (e) { body = '(no body)'; }
    if (!r.ok) {
      let errMsg = `HTTP ${r.status}`;
      try { const j = JSON.parse(body); errMsg = j.error || j.message || body; } catch (e) { errMsg = body; }
      throw new Error(errMsg);
    }
    let data = {};
    try { data = JSON.parse(body); } catch (e) { data = {}; }
    msg.className = 'msg ok show';
    msg.textContent = `✓ ${data.added || 0} naya shipment Google Sheet "Shipment" tab mein push hua.`;
    loadShipments();
  } catch (e) {
    msg.className = 'msg bad show';
    msg.textContent = '✗ Fail: ' + e.message;
    console.error('Sheet sync error:', e);
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
    setTimeout(() => { msg.textContent = ''; }, 8000);
  }
}

function fullRowHtml(s) {
  return `<tr class="${rowClass(s)}" data-sid="${esc(s.shipment_id)}">
    <td class="sel"><input type="checkbox" class="ls-row" data-lskey="shipments"
      data-sid="${esc(s.shipment_id)}"></td>
    <td class="mono">${esc(s.shipment_id)}</td>
    <td class="wrap" title="${esc(s.item_names || '')}">${esc(s.item_names || '—')}</td>
    <td><span class="wrap" title="${esc(s.status)}">${esc(s.status || '—')}</span></td>
    <td class="wrap" title="${esc(s.delivery_hub)}">${esc(s.delivery_hub || '—')}</td>
    <td class="wrap dim" title="${esc(s.current_hub)}">${esc(s.current_hub || '—')}</td>
    <td>${esc(s.delivery_pincode || '—')}</td>
    <td class="num">${s.total_price != null && s.total_price !== ''
      ? Number(s.total_price).toLocaleString('en-IN') : '—'}</td>
    <td class="num">${esc(s.number_of_attempts ?? '—')}</td>
    <td class="mono dim">${esc(s.bag_id || '—')}</td>
    <td class="num">${esc(s.items_count ?? '—')}</td>
    <td class="dim">${esc((s.customer_promise_date || '—').slice(0, 16))}</td>
    <td>${promiseChip(s.promise_met)}</td>
    <td class="num">${esc(s.days_in_transit ?? '—')}</td>
    <td class="dim">${esc((s.latest_update_time || '—').slice(0, 16))}</td>
  </tr>`;
}

function renderPager(r) {
  const p = $('#pager');
  const pages = r.pages || 1;
  const cur = r.page;
  let h = `<button class="pg" data-go="${cur - 1}" ${cur <= 1 ? 'disabled' : ''}>‹</button>`;
  const win = [];
  for (let i = 1; i <= pages; i++) {
    if (i === 1 || i === pages || Math.abs(i - cur) <= 2) win.push(i);
    else if (win[win.length - 1] !== '…') win.push('…');
  }
  win.forEach(i => {
    h += i === '…' ? '<span class="pg" style="border:0;background:none">…</span>'
      : `<button class="pg ${i === cur ? 'on' : ''}" data-go="${i}">${i}</button>`;
  });
  h += `<button class="pg" data-go="${cur + 1}" ${cur >= pages ? 'disabled' : ''}>›</button>`;
  h += `<span class="pg-info">${r.total} rows · ${r.per_page}/page</span>`;
  p.innerHTML = h;
  $$('#pager .pg[data-go]').forEach(b => b.onclick = () => {
    const n = parseInt(b.dataset.go, 10);
    if (n >= 1 && n <= pages) { S.page = n; loadShipments(); }
  });
}

/* ── BAG DETAIL (Excel-style list of the bag's shipments) ── */
async function openBag(bid) {
  const m = $('#modal');
  m.classList.remove('hidden');
  $('#mId').textContent = bid;
  $('#mStatus').innerHTML = '<span class="chip info">loading</span>';
  $('#mBody').innerHTML = '<div class="muted pad">Loading…</div>';
  try {
    const d = await api('/api/bags/' + encodeURIComponent(bid));
    const bag = d.bag || {};
    const rows = d.shipments || [];
    $('#mStatus').innerHTML = `<span class="chip ok">${rows.length} shipments</span>`;
    let h = `<div class="d-grid">
      <div class="d-item"><div class="d-lab">Bag ID</div>
        <div class="d-val mono">${esc(bag.bag_tracking_id || bid)}</div></div>
      <div class="d-item"><div class="d-lab">Status</div>
        <div class="d-val">${esc(bag.bag_status || '—')}</div></div>
      <div class="d-item"><div class="d-lab">Source Hub</div>
        <div class="d-val">${esc(bag.source_hub_name || '—')}</div></div>
      <div class="d-item"><div class="d-lab">Destination Hub</div>
        <div class="d-val">${esc(bag.destination_hub_name || '—')}</div></div>
      <div class="d-item"><div class="d-lab">Current Hub</div>
        <div class="d-val">${esc(bag.current_hub_name || '—')}</div></div>
      <div class="d-item"><div class="d-lab">Received</div>
        <div class="d-val">${esc(bag.bag_receive_time || '—')}</div></div>
      <div class="d-item"><div class="d-lab">Shipments</div>
        <div class="d-val">${rows.length}</div></div>
      <div class="d-item"><div class="d-lab">COD</div>
        <div class="d-val">${esc(Number(d.cod || 0).toLocaleString('en-IN'))}</div></div>
    </div>`;
    h += `<div class="sec-title">Shipments in this bag (${rows.length})</div>
      <div class="table-wrap"><table class="tbl hover">
        <thead><tr><th>Bag ID</th><th>Tracking ID</th><th>Item</th>
          <th class="num">COD</th><th>Dispatch</th><th>Status</th>
          <th>Hub</th><th>Pin</th></tr></thead>
        <tbody>${rows.map(r => `<tr data-sid="${esc(r.shipment_id)}">
          <td class="mono dim">${esc(r.bag_id || bid)}</td>
          <td class="mono">${esc(r.shipment_id)}</td>
          <td class="wrap">${esc(r.item || '—')}</td>
          <td class="num">${esc(r.cod ?? '—')}</td>
          <td class="dim">${esc(r.dispatch_time || r.first_receive_time || '—')}</td>
          <td>${r.error ? `<span class="chip bad">${esc(r.error)}</span>`
            : groupChip(r.status_group)}</td>
          <td class="dim">${esc(r.delivery_hub || '—')}</td>
          <td class="dim">${esc(r.pincode || '—')}</td>
        </tr>`).join('') || '<tr><td colspan="8" class="dim pad">No shipments</td></tr>'}
        </tbody></table></div>`;
    const miss = rows.filter(r => r.error).length;
    if (miss) {
      h += `<div class="pad"><div class="msg warn show">
        ${miss} shipment${miss === 1 ? '' : 's'} is/are not in the local data yet.
        They are being fetched from the TMS right now — this list updates by
        itself.</div>
        <div class="row-end" style="justify-content:flex-start;margin-top:9px">
          <button class="btn primary" id="bagFetchBtn">
            Fetch ${miss} missing shipment${miss === 1 ? '' : 's'} now</button>
          <span class="hint" id="bagFetchInfo" style="margin-left:10px"></span>
        </div></div>`;
    }
    $('#mBody').innerHTML = h;
    $$('#mBody tr[data-sid]').forEach(tr => tr.onclick = () => {
      if (tr.querySelector('.chip.bad')) { toast('Shipment details not loaded yet', 'bad'); return; }
      openShipment(tr.dataset.sid);
    });
    const fb = $('#bagFetchBtn');
    if (fb) fb.onclick = () => fetchBagShipments(bid);
    // ── AUTO: missing shipments apne aap background me fetch karo ────────
    if (miss) autoBagFollow(bid);
  } catch (e) {
    $('#mBody').innerHTML = `<div class="pad"><div class="msg bad show">${esc(e.message)}</div></div>`;
  }
}

/* Bag ke missing shipments background me fetch + list apne aap refresh */
let BAGPOLL_TIMER = null;

function stopBagPoll() {
  if (BAGPOLL_TIMER) { clearTimeout(BAGPOLL_TIMER); BAGPOLL_TIMER = null; }
}

async function autoBagFollow(bid) {
  try {
    await api('/api/bag-follow', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({bag_ids: [bid]}),
    });
  } catch (e) { console.error("bagfollow retry: " + e.message); /* bagfollow khud retry karega */ }
  stopBagPoll();
  let tries = 0;
  const tick = async () => {
    tries += 1;
    if (tries > 50) { stopBagPoll(); return; }
    try {
      const d = await api('/api/bags/' + encodeURIComponent(bid));
      const miss = (d.shipments || []).filter(r => r.error).length;
      const info = $('#bagFetchInfo');
      if (info) {
        info.textContent = miss
          ? `${miss} shipment(s) still fetching…`
          : 'All shipments are now in All Shipments.';
      }
      if (!miss) {
        openBag(bid);                    // list refresh
        return;
      }
    } catch (e) { console.error("retry: " + e.message); /* retry */ }
    BAGPOLL_TIMER = setTimeout(tick, 4000);
  };
  BAGPOLL_TIMER = setTimeout(tick, 2500);
}

/* Bag ke missing shipments background me fetch karo (60s limit safe) */
async function fetchBagShipments(bid) {
  const btn = $('#bagFetchBtn');
  const info = $('#bagFetchInfo');
  if (btn) btn.disabled = true;
  if (info) info.textContent = 'starting…';
  let jobId = null;
  try {
    const r = await api('/api/jobs/bag-shipments', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bag_id: bid })
    });
    if (!r.job_id) {
      if (info) info.textContent = r.message || 'nothing to fetch';
      return;
    }
    jobId = r.job_id;
  } catch (e) {
    if (info) info.textContent = e.message;
    if (btn) btn.disabled = false;
    return;
  }
  let attempts = 0;
  const maxAttempts = 120; // ~3 minutes max
  const poll = async () => {
    let job;
    attempts++;
    if (attempts > maxAttempts) {
      if (info) info.textContent = 'poll timeout - job stuck';
      if (btn) btn.disabled = false;
      return;
    }
    try {
      const rr = await api('/api/jobs/' + jobId);
      job = rr.job;
    } catch (e) {
      if (info) info.textContent = e.message;
      if (btn) btn.disabled = false;
      return;
    }
    if (info) info.textContent = `${job.done}/${job.total} fetched`;
    if (job.state === 'running') { setTimeout(poll, 1500); return; }
    if (job.state === 'error') {
      if (info) info.textContent = job.error || 'failed';
      if (btn) btn.disabled = false;
      return;
    }
    const res = job.result || {};
    toast(`Fetched ${res.found || 0}/${res.requested || 0} shipments`, 'ok');
    openBag(bid);
  };
  setTimeout(poll, 800);
}

/* ── DETAIL ── */
async function openShipment(sid) {
  const m = $('#modal');
  m.classList.remove('hidden');
  $('#mBody').innerHTML = '<div class="muted">Loading…</div>';
  try {
    const d = await api('/api/shipments/' + encodeURIComponent(sid));
    const s = d.shipment;
    if (!s) {
      $('#mId').textContent = sid;
      $('#mStatus').innerHTML = '<span class="chip bad">not found</span>';
      $('#mBody').innerHTML =
        '<div class="pad"><div class="msg bad show">This shipment is not in the ' +
        'local data yet. Run a single search for it first.</div></div>';
      return;
    }
    $('#mId').textContent = s.shipment_id;
    $('#mStatus').innerHTML = groupChip(s.status_group);
    let h = '';
    // ── CONTACT FIRST (name / address / mobile on top) ──
    if (d.detail && d.detail.customer_name) {
      const dt = d.detail;
      const contact = [dt.address1, dt.address2, dt.city, dt.state, dt.pincode]
        .filter(Boolean).join(', ');
      h += `<div class="sec-title">Customer Contact</div><div class="d-grid">`;
      const p = (l, v) => {
        h += `<div class="d-item"><div class="d-lab">${esc(l)}</div>
          <div class="d-val">${esc(v || '—')}</div></div>`;
      };
      p('Customer', dt.customer_name);
      p('Address', contact);
      p('City', dt.city); p('State', dt.state); p('Pincode', dt.pincode);
      p('Hub', dt.hub_display_name || dt.hub_name);
      p('Zone', dt.zone); p('COC', dt.coc_code);
      p('Merchant', dt.merchant_id);
      h += '</div>';
      if (d.call) {
        h += `<div class="sec-title">Call Log (${d.call.count})</div>
          <div class="d-grid">
            <div class="d-item"><div class="d-lab">Last Feedback</div>
              <div class="d-val">${esc(d.call.feedback || '—')}</div></div>
            <div class="d-item"><div class="d-lab">Customer Mobile</div>
              <div class="d-val">${esc(d.call.customer_mobile || '—')}</div></div>
            <div class="d-item"><div class="d-lab">Landmark</div>
              <div class="d-val">${esc(d.call.landmark || '—')}</div></div>
            <div class="d-item"><div class="d-lab">Other Address</div>
              <div class="d-val">${esc(d.call.alt_address || '—')}</div></div>
            <div class="d-item"><div class="d-lab">Calls</div>
              <div class="d-val">${esc(d.call.count)}</div></div>
          </div>`;
      }
    } else {
      // ── AUTO CUSTOMER CONTACT: detail nahi hai to apne aap fetch ho raha hai
      h += `<div class="sec-title">Customer Contact</div>
        <div class="msg ${d.contact_pending ? 'show' : 'warn show'}"
             style="margin-bottom:0">
          ${d.contact_pending
            ? 'Fetching customer contact from the TMS… this takes 30-45 seconds. ' +
              'The window updates by itself — nothing else to do.'
            : (d.contact_error
              ? esc(d.contact_error) +
                ' — customer contact is not available for this shipment yet.'
              : 'Customer contact is not available for this shipment.')}
        </div>`;
    }
    if (d.bridge && d.bridge.bridge) {
      // ⚠️ dial-ready: "08069617777,132" (bridge + PIN ek saath)
      const bdisp = d.bridge.bridge +
        (d.bridge.pin ? ',' + d.bridge.pin : '');
      h += `<div class="sec-title">Bridge Number</div><div class="d-grid">
        <div class="d-item"><div class="d-lab">Bridge + PIN</div>
          <div class="d-val mono">${esc(bdisp)}
            <button class="btn sm ghost" data-copy="${esc(bdisp)}">Copy</button>
            <a class="btn sm ghost" href="tel:${esc(bdisp)}">Dial</a></div></div>
        <div class="d-item"><div class="d-lab">PIN</div>
          <div class="d-val mono">${esc(d.bridge.pin || '—')}</div></div>
      </div>`;
    }
    h += '<div class="sec-title">Shipment</div><div class="d-grid">';
    const add = (l, v) => {
      h += `<div class="d-item"><div class="d-lab">${esc(l)}</div>
        <div class="d-val">${esc(v === '' || v == null ? '—' : v)}</div></div>`;
    };
    add('Status', s.status);
    add('Tier', s.tier_type);
    add('Type', s.shipment_type);
    add('COD Amount', s.total_price);
    add('Delivery Hub', s.delivery_hub);
    add('Current Hub', s.current_hub);
    add('First Assigned Hub', s.first_assigned_hub);
    add('First Receive Hub', s.first_recieve_hub);
    add('Pincode', s.delivery_pincode);
    add('Customer Promise', s.customer_promise_date);
    add('Logistics Promise', s.logistics_promise_date);
    add('Promise Met', s.promise_met);
    add('Hours To Promise', s.hours_to_promise);
    add('Days In Transit', s.days_in_transit);
    add('Hours Since Update', s.hours_since_update);
    add('Attempts', s.number_of_attempts);
    add('Bag ID', s.bag_id);
    add('Bag Status', s.bag_status);
    add('Shipments In Bag', s.bag_shipments_in_batch);
    add('Latest Update', s.latest_update_time);
    add('First Receive', s.first_receive_time);
    add('Last Receive', s.last_receive_time);
    add('Items', s.items_count);
    add('Payment State', s.pay_state);
    add('Payment Mode', s.pay_mode);
    add('Trade-in', s.is_tradein);
    add('OBD', s.is_obd);
    h += '</div>';

    if (s.item_names) {
      h += `<div class="sec-title">Items (${s.items_count})</div>
        <div class="d-grid">${s.item_names.split(' | ').map(n =>
          `<div class="d-item"><div class="d-val">${esc(n)}</div></div>`).join('')}</div>`;
    }
    const notes = [];
    if (s.cs_notes) notes.push(['CS Notes', s.cs_notes]);
    if (s.hub_notes) notes.push(['Hub Notes', s.hub_notes]);
    if (s.on_hold_by_ops_reason) notes.push(['OPS Hold', s.on_hold_by_ops_reason]);
    if (s.reverse_shipment_id) notes.push(['Reverse Shipment', s.reverse_shipment_id]);
    if (notes.length) {
      h += '<div class="sec-title">Flags & Notes</div><div class="d-grid">' +
        notes.map(n => `<div class="d-item"><div class="d-lab">${esc(n[0])}</div>
          <div class="d-val">${esc(n[1])}</div></div>`).join('') + '</div>';
    }
    if (d.timeline && d.timeline.length) {
      h += `<div class="sec-title">Event Timeline (${d.timeline.length})</div>
        <div class="tl">` + d.timeline.map(e => `
          <div class="tl-item">
            <div class="tl-time">${esc(e.time || '')}</div>
            <div class="tl-st">${esc(e.status || '')}</div>
            <div class="tl-desc">${esc(e.desc || '')}</div>
            <div class="tl-loc">${esc(e.loc_name || e.loc || '')}
              ${e.notes ? ' · ' + esc(e.notes) : ''}</div>
          </div>`).join('') + '</div>';
    }
    $('#mBody').innerHTML = h;
    // bridge copy button (modal ke andar)
    $$('#mBody [data-copy]').forEach(b => b.onclick = ev => {
      ev.stopPropagation();
      navigator.clipboard.writeText(b.dataset.copy)
        .then(() => toast('Copied: ' + b.dataset.copy, 'ok'))
        .catch(() => toast('Copy fail', 'bad'));
    });
    // ── AUTO CUSTOMER CONTACT: background job chal raha hai to poll karo ──
    if (d.contact_pending) pollContact(sid, 0);
    else stopContactPoll();
  } catch (e) {
    $('#mBody').innerHTML = `<div class="muted">${esc(e.message)}</div>`;
  }
}

/* ── AUTO CUSTOMER CONTACT (poll till the TMS detail arrives) ───────────── */
let CONTACT_TIMER = null;

function stopContactPoll() {
  if (CONTACT_TIMER) { clearTimeout(CONTACT_TIMER); CONTACT_TIMER = null; }
}

async function pollContact(sid, tries) {
  stopContactPoll();
  tries = tries || 0;
  if (tries > 50) return;                 // ~2.5 min max
  const wait = Math.min(4000, 1500 + tries * 250);
  CONTACT_TIMER = setTimeout(async () => {
    try {
      const d = await api('/api/shipments/' + encodeURIComponent(sid) + '/contact');
      if (d && d.has_contact) {
        openShipment(sid);                 // modal apne aap refresh
        return;
      }
      if (d && d.pending === false && d.retry_after) {
        const box = $('#mBody');
        if (box) {
          const n = box.querySelector('.msg');
          if (n && !n.dataset.done) {
            n.dataset.done = '1';
            n.className = 'msg warn show';
            n.textContent = 'Customer detail could not be fetched from the ' +
              'TMS right now (' + (d.retry_after || 0) +
              's cooldown). Please try again in a moment.';
          }
        }
        stopContactPoll();
        return;
      }
    } catch (e) { /* agli baar try hogi */ }
    pollContact(sid, tries + 1);
  }, wait);
}

/* ── BAGS / ITEMS ── */
async function loadBags() {
  const tb = $('#bagTbl tbody');
  tb.innerHTML = '<tr><td colspan="9" class="dim pad">Loading…</td></tr>';
  try {
    const bs = ls('bags');
    const r = await api('/api/bags?' + lsParams('bags', {
      sort: bs.sort, order: bs.order,
    }));
    const s = r.summary || {};
    $('#bagSub').textContent =
      `${s.bags || 0} bags · ${s.links || 0} shipment links · ` +
      `${s.unique_shipments || 0} unique shipments`;
    const kp = [
      ['Bags', s.bags || 0, 'bulk bag search', 'info'],
      ['Shipment Links', s.links || 0, 'bag × shipment', ''],
      ['Unique Shipments', s.unique_shipments || 0, 'across all bags', 'purple'],
      ['In >1 Bag', s.multi_bag || 0, 'multi-bag shipments',
       s.multi_bag ? 'warn' : 'ok'],
      ['Avg / Bag', s.bags ? (s.links / s.bags).toFixed(1) : 0,
       'shipments per bag', ''],
    ];
    $('#bagKpis').innerHTML = kp.map(c => `
      <div class="kpi ${c[3]}">
        <div class="kpi-label">${esc(c[0])}</div>
        <div class="kpi-val">${esc(c[1])}</div>
        <div class="kpi-sub">${esc(c[2])}</div>
      </div>`).join('');
    barBlock($('#bagStatusBars'), s.status || []);
    barBlock($('#bagDestBars'), (s.dest_hubs || []).slice(0, 16));
    const bags = r.bags || r.rows || [];
    tb.innerHTML = bags.map(b => `<tr>
      <td class="sel"><input type="checkbox" class="ls-row" data-lskey="bags"
        data-sid="${esc(b.bag_tracking_id)}"></td>
      <td class="mono"><a href="#" class="lnk" data-bag="${esc(b.bag_tracking_id)}"
        >${esc(b.bag_tracking_id)}</a></td>
      <td><span class="chip ${b.bag_status === 'IN_TRANSIT' ? 'info'
        : b.bag_status === 'TERMINATED' ? '' : 'ok'}">${esc(b.bag_status || '—')}</span></td>
      <td class="num">${b.shipment_count}</td>
      <td class="dim">${esc(b.source_hub_name || '—')}</td>
      <td>${esc(b.destination_hub_name || '—')}</td>
      <td class="dim">${esc(b.current_hub_name || '—')}</td>
      <td class="num dim">${esc(b.consignment_id ?? '—')}</td>
      <td class="mono dim wrap" title="${esc((b.shipment_ids || []).join(', '))}"
        >${esc((b.shipment_ids || []).join(', '))}</td>
    </tr>`).join('') || '<tr><td colspan="9" class="dim pad">No bags</td></tr>';
    lsSetIds('bags', bags.map(b => b.bag_tracking_id));
    lsWireChecks('bags');
    lsPager('bags', r);
    // ⚠️ (14-Dec round-34) sort dropdown state sync (server ne jo lagaya)
    const bs2 = ls('bags');
    const sortSel = $('#bagSortSel');
    if (sortSel) sortSel.value = bs2.sort || '';
    const sortDir = $('#bagSortDir');
    if (sortDir) sortDir.textContent = (bs2.order === 'desc') ? '↓ Descending' : '↑ Ascending';
    $$('#bagTbl tbody a[data-bag]').forEach(a => a.onclick = ev => {
      ev.preventDefault(); ev.stopPropagation();
      openBag(a.dataset.bag);
    });
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="9" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

async function loadItems() {
  const tb = $('#itemTbl tbody');
  tb.innerHTML = '<tr><td colspan="7" class="dim pad">Loading…</td></tr>';
  try {
    const r = await api('/api/items?' + lsParams('items'));
    const rows = r.rows || r.items || [];
    $('#itemSub').textContent =
      `${Number(r.shipment_total || 0).toLocaleString('en-IN')} shipments · ` +
      `${Number(r.total || 0).toLocaleString('en-IN')} item lines ` +
      `(multiple products in one shipment are kept separately)`;
    tb.innerHTML = rows.map(i => `<tr>
      <td class="sel"><input type="checkbox" class="ls-row" data-lskey="items"
        data-sid="${esc(i.shipment_id)}"></td>
      <td class="mono">${esc(i.shipment_id)}</td>
      <td class="wrap" title="${esc(i.item_type)}">${esc(i.item_type || '—')}</td>
      <td class="wrap" title="${esc(i.item_description)}">${esc(i.item_description || '—')}</td>
      <td class="mono dim">${esc(i.order_id || '—')}</td>
      <td class="dim">${esc(i.delivery_hub || '—')}</td>
      <td class="num">${esc(i.item_price ?? '—')}</td>
    </tr>`).join('') || '<tr><td colspan="7" class="dim pad">No items</td></tr>';
    lsSetIds('items', rows.map(i => i.shipment_id));
    lsWireChecks('items');
    lsPager('items', r);
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="7" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

/* ── ITEM LIST (product selection -> single search) ── */
let IL_ROWS = [];
let IL_MAP = {};
const IL_SEL = new Set();

function ilSelectedShipments() {
  const ids = [];
  const seen = new Set();
  Array.from(IL_SEL).forEach(key => {
    (IL_MAP[key] || []).forEach(sid => {
      if (!seen.has(sid)) { seen.add(sid); ids.push(sid); }
    });
  });
  return ids;
}

function ilSelInfo() {
  const ids = ilSelectedShipments();
  const el = $('#ilSelInfo');
  if (el) {
    el.textContent = `${IL_SEL.size} product${IL_SEL.size === 1 ? '' : 's'} ` +
      `selected · ${ids.length} shipment${ids.length === 1 ? '' : 's'}`;
  }
  const btn = $('#ilSingleBtn');
  if (btn) btn.disabled = !ids.length;
}

function renderItemList() {
  const tb = $('#ilTbl tbody');
  tb.innerHTML = IL_ROWS.map(r => `<tr data-key="${esc(r.key)}">
    <td class="sel"><input type="checkbox" data-key="${esc(r.key)}"
        ${IL_SEL.has(r.key) ? 'checked' : ''}></td>
    <td class="wrap" title="${esc(r.title)}">${esc(r.title)}
      ${r.variants && r.variants.length > 1
        ? `<div class="dim" style="font-size:11px">${r.variants.length} name variants</div>`
        : ''}</td>
    <td>${stockChip(r)}</td>
    <td class="num" title="${esc(r.same_name || r.title)}">${r.same_name_count != null
      ? r.same_name_count : (r.variants && r.variants[0] ? r.variants[0].count : 0)}</td>
    <td class="num">${r.count}</td>
    <td class="num">${esc(Number(r.cod || 0).toLocaleString('en-IN'))}</td>
    <td class="dim">${esc((r.hubs || []).slice(0, 3).map(h => h[0]).join(' · ') || '—')}</td>
    <td>${(r.groups || []).slice(0, 3).map(g =>
      `<span class="chip">${esc(g[0])} ${g[1]}</span>`).join(' ')}</td>
  </tr>`).join('') || '<tr><td colspan="8" class="dim pad">No products</td></tr>';
  $$('#ilTbl tbody input[type=checkbox]').forEach(cb => cb.onclick = ev => {
    ev.stopPropagation();
    if (cb.checked) IL_SEL.add(cb.dataset.key); else IL_SEL.delete(cb.dataset.key);
    ilSelInfo();
  });
  $$('#ilTbl tbody tr').forEach(tr => tr.onclick = () => {
    const cb = tr.querySelector('input[type=checkbox]');
    cb.checked = !cb.checked;
    cb.onclick({ stopPropagation() {} });
    ilSelInfo();
  });
  ilSelInfo();
}

/* stock chip - available / not available / check stock */
function stockChip(r) {
  const a = r.stock_available;
  if (a === 'yes') {
    const q = r.stock_qty ? ` · ${esc(r.stock_qty)} pcs` : '';
    return `<span class="chip ok" title="${esc(r.stock_products || '')}">` +
      `in stock${q}</span>`;
  }
  if (a === 'no') {
    return `<span class="chip bad" title="${esc(r.stock_products || '')}">` +
      `not available</span>`;
  }
  if (r.stock_status === 'not in product list') {
    return '<span class="chip gray">not in product list</span>';
  }
  return '<span class="chip warn">check stock</span>';
}

/* ── ITEM LIST: super advanced filter + delete ── */
const IL_STORE_KEY = 'ekart.itemlist.filter';
const IL_FIELDS = ['ilFStock', 'ilFMinCount', 'ilFMaxCount', 'ilFMinCod',
  'ilFMaxCod', 'ilFHub', 'ilFGrp', 'ilFVars', 'ilFExcl', 'ilFIncl',
  'ilFSort', 'ilSearch', 'ilPhrase'];

/* filter + page save (reload ke baad bhi wahi rahe) */
function ilSaveState() {
  try {
    const o = { f: {}, page: (ls('itemlist').page || 1),
      per: (ls('itemlist').perPage || 50),
      avail: !!($('#ilAvailOnly') && $('#ilAvailOnly').checked) };
    IL_FIELDS.forEach(id => {
      const e = $('#' + id);
      if (e) o.f[id] = e.value || '';
    });
    localStorage.setItem(IL_STORE_KEY, JSON.stringify(o));
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}

function ilRestoreState() {
  let o = null;
  try { o = JSON.parse(localStorage.getItem(IL_STORE_KEY) || 'null'); } catch (e) { }
  if (!o) return;
  if (o.f) Object.keys(o.f).forEach(id => {
    const e = $('#' + id);
    if (e && o.f[id] !== undefined && o.f[id] !== null) e.value = o.f[id];
  });
  const av = $('#ilAvailOnly');
  if (av) av.checked = !!o.avail;
  const st = ls('itemlist');
  if (o.page) st.page = o.page;
  if (o.per) st.perPage = o.per;
}

function ilFilterParams() {
  const g = id => {
    const e = $('#' + id);
    return e ? String(e.value || '').trim() : '';
  };
  const onlyAvail = !!($('#ilAvailOnly') && $('#ilAvailOnly').checked);
  let stock = g('ilFStock');
  if (onlyAvail) stock = 'yes';
  return {
    kw: (($('#ilSearch') || {}).value || '').trim(),
    stock: stock,
    min_count: g('ilFMinCount'),
    max_count: g('ilFMaxCount'),
    min_cod: g('ilFMinCod'),
    max_cod: g('ilFMaxCod'),
    hub: g('ilFHub'),
    grp: g('ilFGrp'),
    min_variants: g('ilFVars'),
    excl: g('ilFExcl'),
    incl: g('ilFIncl'),
    phrase: g('ilPhrase'),
    sort: g('ilFSort'),
  };
}

/* active filter chips */
function ilRenderChips(chips) {
  const row = $('#ilFChips');
  if (!row) return;
  const list = chips || [];
  row.innerHTML = list.length
    ? list.map(c => `<span class="chip">${esc(c.label)}</span>`).join('')
    : '<span class="dim">No filter applied - showing everything</span>';
}

async function loadItemList() {
  const tb = $('#ilTbl tbody');
  const raw = (($('#ilSearch') || {}).value || '').trim();
  const keywords = raw.split(/[,;|\n\r]+/).map(s => s.trim().toLowerCase())
    .filter(Boolean);
  const onlyAvail = !!($('#ilAvailOnly') && $('#ilAvailOnly').checked);
  if (!tb.innerHTML) tb.innerHTML = '<tr><td colspan="7" class="dim pad">Loading…</td></tr>';
  try {
    const r = await api('/api/item-list?' + lsParams('itemlist', ilFilterParams()));
    IL_ROWS = r.items || r.rows || [];
    IL_ROWS.forEach(x => { IL_MAP[x.key] = x.shipments || []; });
    const st = r.stock || {};
    const si = $('#ilStockInfo');
    if (si) {
      si.textContent = st.count
        ? `${st.count} products in list${st.partial ? ' (partial - sheet se ' +
            'adhoora read)' : ''} · ${st.available} in stock · ` +
          `${st.not_available} not available · updated ${st.updated || '—'}`
        : 'Product list not loaded yet (sheet se padho)';
    }
    ilRenderChips(r.filter_chips);
    const fi = $('#ilFilterInfo');
    if (fi) {
      const n = (r.filter_chips || []).length;
      fi.textContent = n
        ? `${n} filter(s) active - ${Number(r.total || 0).toLocaleString('en-IN')} products match`
        : 'filter lagane ke liye Apply dabao';
    }
    const kwTxt = keywords.length
      ? `keywords: ${keywords.map(k => '"' + k + '"').join(' + ')} · `
      : 'all products · ';
    $('#ilSub').textContent =
      `${Number(r.total || 0).toLocaleString('en-IN')} products · ` +
      `${Number(r.shipments || 0).toLocaleString('en-IN')} shipments · ` +
      `₹${Number(r.cod || 0).toLocaleString('en-IN')} COD · ${kwTxt}` +
      `size / quantity ignored`;
    const kp = [
      ['Products', r.total || 0, 'unique items', 'info'],
      ['Shipments', r.shipments || 0, 'in the product list', 'purple'],
      ['COD', '₹' + Number(r.cod || 0).toLocaleString('en-IN'), 'total value', 'warn'],
      ['Selected', IL_SEL.size, 'products checked', IL_SEL.size ? 'ok' : ''],
    ];
    $('#ilKpis').innerHTML = kp.map(c => `
      <div class="kpi ${c[3]}">
        <div class="kpi-label">${esc(c[0])}</div>
        <div class="kpi-val">${esc(c[1])}</div>
        <div class="kpi-sub">${esc(c[2])}</div>
      </div>`).join('');
    renderItemList();
    lsPager('itemlist', r);
    ilSaveState();
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="7" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

/* ── select ALL products matching the filter (har page ka) ── */
async function ilSelectAllMatching() {
  const btn = $('#ilMatchAllBtn');
  if (btn) btn.disabled = true;
  try {
    const r = await api('/api/item-list/resolve', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ filter: ilFilterParams() })
    });
    IL_SEL.clear();
    IL_MAP = {};
    (r.pairs || []).forEach(p => {
      IL_SEL.add(p[0]);
      IL_MAP[p[0]] = p[1] || [];
    });
    (r.keys || []).forEach(k => IL_SEL.add(k));
    ilSelInfo();
    renderItemList();
    toast(`Selected ${IL_SEL.size} matching products - ` +
      `${Number(r.shipment_total || 0).toLocaleString('en-IN')} shipments`, 'ok');
  } catch (e) {
    toast('Select all matching failed: ' + e.message, 'bad');
  } finally {
    if (btn) btn.disabled = false;
  }
}

/* Selected products YA filter ke sab matching products ka data delete karo */
async function deleteSelectedItems() {
  const scope = ($('#ilDelScope') || {}).value || 'selected';
  const ids = ilSelectedShipments();
  if (scope === 'selected' && !ids.length) {
    toast('Select at least one product first', 'bad');
    return;
  }
  const body = {
    filter: ilFilterParams(),
    mode: scope === 'selected' ? 'selected' : 'filtered',
    keys: Array.from(IL_SEL),
  };
  let pv;
  try {
    pv = await api('/api/item-list/delete', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
  } catch (e) {
    toast('Preview failed: ' + e.message, 'bad');
    return;
  }
  if (!pv || !pv.ok) {
    toast((pv && pv.error) || 'Preview failed', 'bad');
    return;
  }
  const w = pv.preview_full || {};
  const n = x => Number(x || 0).toLocaleString('en-IN');
  const lines = [
    `Products matching : ${n(pv.products)}`,
    `Shipments          : ${n(pv.shipments)}`,
    `Items              : ${n(w.items)}`,
    `Customer details   : ${n(w.detail_pii)}`,
    `Assignments        : ${n(w.assignments)}`,
    `Call log rows      : ${n(w.calls)}`,
    `Bags affected      : ${n(w.bags)}`,
    `TOTAL records      : ${n(w.total_records)}`,
  ];
  if (!confirm(
    `DELETE ${scope === 'filtered' ? 'ALL MATCHING' : 'SELECTED'} PRODUCT DATA\n\n` +
    lines.join('\n') + '\n\n' +
    'This removes the shipment data, customer details, assignments and the ' +
    'call log.\nIt cannot be undone (except from a backup).\n\n' +
    'Are you sure?')) return;
  try {
    body.confirm = 'DELETE';
    const r = await api('/api/item-list/delete', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    toast(`Deleted ${n((r.deleted || {}).shipments || r.shipments)} shipment(s)`, 'ok');
    IL_SEL.clear();
    IL_MAP = {};
    boot();
    loadItemList();
  } catch (e) { toast('Delete failed: ' + e.message, 'bad'); }
}

/* Selected products ke orders -> delivery boy (pincode) + telecaller */
async function assignSelectedItems() {
  const ids = ilSelectedShipments();
  if (!ids.length) { toast('Select at least one product first', 'bad'); return; }
  const btn = $('#ilAssignBtn');
  if (btn) btn.disabled = true;
  try {
    const r = await api('/api/item-list/assign', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'selected', keys: Array.from(IL_SEL),
                             filter: ilFilterParams() })
    });
    if (!r || !r.ok) throw new Error((r && r.error) || 'assign fail');
    const dp = Object.entries(r.dp_split || {})
      .map(([k, v]) => k + ':' + v).join(', ') || '-';
    const tc = Object.entries(r.tc_split || {})
      .map(([k, v]) => k + ':' + v).join(', ') || '-';
    toast(`Assigned ${Number(r.assigned || 0).toLocaleString('en-IN')} orders`
      + ` · DP ${dp} · TC ${tc}`
      + (r.stock_blocked ? ` · ${r.stock_blocked} out-of-stock (DP skipped)` : ''),
      'ok');
    boot();
  } catch (e) {
    toast('Assign failed: ' + e.message, 'bad');
  } finally {
    if (btn) btn.disabled = false;
  }
}

/* Single search for the selected products - background job (60s limit safe) */
async function runItemSingleSearch() {
  const ids = ilSelectedShipments();
  if (!ids.length) { toast('Select at least one product', 'bad'); return; }
  const m = $('#modal');
  m.classList.remove('hidden');
  $('#mId').textContent = 'Single search';
  $('#mStatus').innerHTML = '<span class="chip info">running</span>';
  $('#mBody').innerHTML =
    `<div class="pad"><div class="muted">Starting…</div>
     <div class="muted" id="ilJobInfo" style="margin-top:8px"></div></div>`;
  let jobId = null;
  try {
    const r = await api('/api/jobs/single-search', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ids: ids, save: true })
    });
    jobId = r.job_id;
  } catch (e) {
    $('#mBody').innerHTML = `<div class="pad"><div class="msg bad show">${esc(e.message)}</div></div>`;
    return;
  }
  const poll = async () => {
    let job;
    let attempts = 0;
    const maxAttempts = 120; // ~3 minutes max
    try {
      const r = await api('/api/jobs/' + jobId);
      job = r.job;
    } catch (e) {
      $('#mBody').innerHTML = `<div class="pad"><div class="msg bad show">${esc(e.message)}</div></div>`;
      return;
    }
    const info = $('#ilJobInfo');
    if (info) {
      info.textContent = `${job.done}/${job.total} fetched · ${job.message || ''}`;
    }
    if (job.state === 'running') {
      attempts++;
      if (attempts > maxAttempts) {
        $('#mStatus').innerHTML = '<span class="chip bad">poll timeout</span>';
        return;
      }
      setTimeout(poll, 1500); return;
    }
    if (job.state === 'error') {
      $('#mStatus').innerHTML = '<span class="chip bad">failed</span>';
      $('#mBody').innerHTML = `<div class="pad"><div class="msg bad show">${esc(job.error || 'failed')}</div></div>`;
      return;
    }
    const res = job.result || {};
    const rows = res.shipments || [];
    $('#mStatus').innerHTML = `<span class="chip ok">${rows.length} found</span>`;
    $('#mBody').innerHTML = renderSearchResultTable(rows);
    $$('#mBody tr[data-sid]').forEach(tr => tr.onclick = () =>
      openShipment(tr.dataset.sid));
    toast(`Single search done — ${res.found || 0}/${res.requested || 0} found`, 'ok');
    boot();
  };
  setTimeout(poll, 800);
}

/* Result table - contact details FIRST (name / address / mobile on top) */
function renderSearchResultTable(rows) {
  if (!rows.length) return '<div class="pad"><div class="muted">No results</div></div>';
  return `<div class="table-wrap"><table class="tbl hover">
    <thead><tr><th>Shipment</th><th>Customer</th><th>Contact</th>
      <th>Item</th><th class="num">COD</th><th>Status</th><th>Hub</th>
      </tr></thead><tbody>${rows.map(r => {
        const contact = [r.customer_address, r.customer_pincode]
          .filter(Boolean).join(', ');
        return `<tr data-sid="${esc(r.shipment_id)}">
          <td class="mono">${esc(r.shipment_id)}</td>
          <td class="wrap">${esc(r.customer_name || '—')}</td>
          <td class="dim wrap">${esc(contact || '—')}</td>
          <td class="wrap">${esc(r.item_names || '—')}</td>
          <td class="num">${esc(r.total_price ?? '—')}</td>
          <td>${groupChip(r.status_group)}</td>
          <td class="dim">${esc(r.delivery_hub || '—')}</td>
        </tr>`;
      }).join('')}</tbody></table></div>`;
}

/* Ek list ke shipment IDs delete karo */
async function deleteShipmentList(ids) {
  ids = (ids || []).filter(Boolean);
  if (!ids.length) { toast('Nothing to delete', 'bad'); return; }
  if (!confirm(`Delete ${ids.length} shipment(s) from the app data?\n\n` +
    `Customer details, assignments, statuses and the call log also go.`)) return;
  try {
    let done = 0;
    for (let i = 0; i < ids.length; i += 2000) {
      const part = ids.slice(i, i + 2000);
      const r = await api('/api/data/delete-ids', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ids: part, confirm: 'DELETE'})
      });
      if (!r.ok) { toast(r.error || 'Delete failed', 'bad'); return; }
      done += (r.deleted && r.deleted.shipments) || 0;
    }
    toast(`Deleted ${done} shipment(s)`, 'ok');
    boot();
    loadItemList();
  } catch (e) { toast('Delete failed: ' + e.message, 'bad'); }
}

/* ── LEADS (delivery boy + telecaller) ── */
let LEAD_ROWS = [];
/* ⚠️ (11-Dec) "Hide delivered + cancelled" toggle - leads board me
   delivered / cancelled orders chhupane ke liye. */
let LEAD_HIDE_DONE = false;
const LEAD_SEL = ls('leads').sel;
let TEAM = { dps: [], tcs: [], members: [] };

async function loadLeads() {
  const tb = $('#leadTbl tbody');
  tb.innerHTML = '<tr><td colspan="9" class="dim pad">Loading…</td></tr>';
  try {
    const q = (($('#leadSearch') || {}).value || '').trim();
    const [lr, tr] = await Promise.all([
      api('/api/leads?' + lsParams('leads', {
        q: q,
        hide: LEAD_HIDE_DONE ? 'delivered,cancelled' : '',
      })),
      api('/api/team')]);
    LEAD_ROWS = lr.rows || [];
    TEAM = tr;
    const withDp = LEAD_ROWS.filter(r => r.dp).length;
    const withTc = LEAD_ROWS.filter(r => r.tc).length;
    $('#leadSub').textContent =
      `${Number(lr.total || 0).toLocaleString('en-IN')} shipments · ` +
      `${withDp} delivery boy assigned · ` +
      `${withTc} telecaller assigned · team ${tr.total || 0} members`;
    const kp = [
      ['Shipments', lr.total || 0, 'lead board', 'info'],
      ['DP Assigned', withDp, 'delivery boy', withDp ? 'ok' : 'warn'],
      ['TC Assigned', withTc, 'telecaller', withTc ? 'ok' : 'warn'],
      ['Unassigned', (lr.stats && lr.stats.unassigned) || 0,
       'no delivery boy yet',
       (lr.stats && lr.stats.unassigned) ? 'bad' : 'ok'],
      ['Team', tr.total || 0, `${tr.dp || 0} DP · ${tr.tc || 0} TC`, 'purple'],
    ];
    $('#leadKpis').innerHTML = kp.map(c => `
      <div class="kpi ${c[3]}">
        <div class="kpi-label">${esc(c[0])}</div>
        <div class="kpi-val">${esc(c[1])}</div>
        <div class="kpi-sub">${esc(c[2])}</div>
      </div>`).join('');
    const opt = (list, label) => `<option value="">${label}</option>` +
      list.map(m => `<option value="${esc(m.mobile)}">${esc(m.name)}
        (${esc(m.mobile)})</option>`).join('');
    $('#leadDp').innerHTML = opt(TEAM.dps || [], '— Delivery boy —');
    $('#leadTc').innerHTML = opt(TEAM.tcs || [], '— Telecaller —');
    renderTeam();
    renderLeadRows();
    lsPager('leads', lr);
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="9" class="dim pad">${esc(e.message)}</td></tr>`;
  }
  loadAssignmentAudit();
}

/* ══ LABELS & DELIVERY BOYS (B34) ══════════════════════════════════════ */
let LBL_DPS = [];          // delivery boy rows
let LBL_MULTI = [];        // bulk list (mobiles)
let LBL_HUBS = [];

/* Dial-ready bridge string: "08069617777,132" */
function bridgeCell(r) {
  const disp = r.bridge_display ||
    ((r.bridge ? r.bridge + (r.bridge_pin ? ',' + r.bridge_pin : '') : ''));
  if (!disp) {
    if (r.bridge_expired) {
      return '<span class="dim">expired (raat 12 baje)</span>';
    }
    return '<span class="dim">—</span>';
  }
  if (r.bridge_expired) {
    return `<span class="dim" title="Ye bridge number raat 12 baje ke baad
      expire ho jata hai">${esc(r.bridge || '')} <span class="chip warn">
      expired</span></span>`;
  }
  return `<span class="mono">${esc(disp)}</span>
    <button class="btn sm ghost" data-copy="${esc(disp)}">Copy</button>
    <a class="btn sm ghost" href="tel:${esc(disp)}">Dial</a>`;
}

async function loadLabels() {
  const tb = $('#lblDpTbl tbody');
  if (tb) tb.innerHTML = '<tr><td colspan="6" class="dim pad">Loading…</td></tr>';
  try {
    const r = await api('/api/dp/orders');
    LBL_DPS = r.rows || [];
    $('#lblSub').textContent =
      `${LBL_DPS.length} delivery boys with assigned orders · ` +
      `${Number(r.total || 0).toLocaleString('en-IN')} assigned orders total.`;
    const kp = [
      ['Delivery Boys', LBL_DPS.length, 'with assigned orders', 'info'],
      ['Assigned Orders', r.total || 0, 'total', 'ok'],
      ['With Bridge', LBL_DPS.filter(d => d.bridge_display).length,
        'bridge + PIN ready', 'purple'],
      ['Without Bridge', LBL_DPS.filter(d => !d.bridge_display).length,
        'bridge banana baaki', 'warn'],
    ];
    $('#lblKpis').innerHTML = kp.map(c => `
      <div class="kpi ${c[3]}">
        <div class="kpi-label">${esc(c[0])}</div>
        <div class="kpi-val">${esc(c[1])}</div>
        <div class="kpi-sub">${esc(c[2])}</div>
      </div>`).join('');
    renderLblDpTable();
    // dropdowns
    const opt = (list, label) => `<option value="">${label}</option>` +
      list.map(d => `<option value="${esc(d.mobile)}">${esc(d.name)}
        (${esc(d.mobile)})</option>`).join('');
    if ($('#lblDp')) $('#lblDp').innerHTML = opt(LBL_DPS, '— Delivery boy —');
    if ($('#lblDpMulti')) $('#lblDpMulti').innerHTML = opt(LBL_DPS, '— Delivery boy —');
    // hubs
    try {
      const h = await api('/api/hubs?per_page=500');
      LBL_HUBS = h.hubs || [];
      if ($('#lblHub')) {
        $('#lblHub').innerHTML = '<option value="">All hubs</option>' +
          LBL_HUBS.map(x => `<option value="${esc(x.hub)}">${esc(x.hub)}
            (${esc(x.shipments || 0)})</option>`).join('');
      }
    } catch (e) { console.error("hubs optional: " + e.message); /* hubs optional */ }
  } catch (e) {
    if (tb) tb.innerHTML =
      `<tr><td colspan="6" class="dim pad">${esc(e.message)}</td></tr>`;
  }
  // telecaller-confirmed orders (app se marked)
  try { loadLblConfirmed(); } catch (e) { console.error("optional: " + e.message); /* optional */ }
}

/* ── telecaller-confirmed orders (app se "confirmed" mark) ───────────── */
let LBL_CONF = [];
async function loadLblConfirmed() {
  const tb = $('#lblConfTbl tbody');
  if (!tb) return;
  tb.innerHTML = '<tr><td colspan="7" class="dim pad">Loading…</td></tr>';
  try {
    const r = await api('/api/confirmed?per_page=500');
    LBL_CONF = r.rows || [];
    renderLblConfirmed();
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="7" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

function renderLblConfirmed() {
  const tb = $('#lblConfTbl tbody');
  if (!tb) return;
  const q = (($('#lblConfSearch') || {}).value || '').trim().toLowerCase();
  const rows = LBL_CONF.filter(r => !q ||
    ((r.tracking_id || '') + ' ' + (r.item || '') + ' ' +
     (r.confirmed_by_name || '') + ' ' + (r.dp_name || '')).toLowerCase().includes(q));
  tb.innerHTML = rows.map(r => `<tr data-sid="${esc(r.tracking_id)}">
    <td class="mono">${esc(r.tracking_id)}</td>
    <td class="wrap">${esc(r.item || '—')}</td>
    <td>${esc(r.pincode || '—')}</td>
    <td class="num">${r.cod ? Number(r.cod).toLocaleString('en-IN') : '—'}</td>
    <td>${esc(r.confirmed_by_name || r.confirmed_by || '—')}</td>
    <td class="dim">${esc(r.at || '')}</td>
    <td>${esc(r.dp_name || '—')}</td>
  </tr>`).join('') || '<tr><td colspan="7" class="dim pad">No telecaller-confirmed order</td></tr>';
  $$('#lblConfTbl tbody tr[data-sid]').forEach(tr => tr.onclick = () => {
    openShipment(tr.dataset.sid);
  });
  const msg = $('#lblConfMsg');
  if (msg) {
    msg.className = 'msg show';
    msg.textContent = `${LBL_CONF.length} telecaller-confirmed order(s)`;
  }
}

function renderLblDpTable() {
  const tb = $('#lblDpTbl tbody');
  if (!tb) return;
  const q = (($('#lblDpSearch') || {}).value || '').trim().toLowerCase();
  const rows = LBL_DPS.filter(d => !q ||
    ((d.name || '') + ' ' + (d.mobile || '')).toLowerCase().includes(q));
  tb.innerHTML = rows.map(d => `<tr>
    <td><a href="#" data-dpname="${esc(d.mobile)}"
       class="dp-name-link" title="Click to see all assigned orders">
       <b>${esc(d.name)}</b></a></td>
    <td class="mono dim">${esc(d.mobile)}</td>
    <td class="num" title="Delivery boy ke app me active orders (web = app)">${Number(d.assigned || 0).toLocaleString('en-IN')}</td>
    <td class="num dim" title="Total assignment ledger (delivered / cancelled / hidden bhi)">${Number(d.assigned_raw != null ? d.assigned_raw : (d.active_count || 0)).toLocaleString('en-IN')}</td>
    <td>${bridgeCell(d)}</td>
    <td><span class="hint">${Number(d.labels != null ? d.labels
        : (d.assigned || 0)).toLocaleString('en-IN')} label(s)</span></td>
    <td>
      <button class="btn sm primary" data-lblpdf="${esc(d.mobile)}">PDF</button>
      <button class="btn sm ghost" data-lblzip="${esc(d.mobile)}">ZIP</button>
      <button class="btn sm ghost" data-dpbridge="${esc(d.mobile)}"
        title="Is delivery boy ke saare assigned orders ke bridge numbers banao">Bridge</button>
    </td>
  </tr>`).join('') || '<tr><td colspan="7" class="dim pad">No delivery boy has assigned orders</td></tr>';
  $$('#lblDpTbl tbody a[data-dpname]').forEach(a => a.onclick = ev => {
    ev.preventDefault();
    openDpOrders(a.dataset.dpname);
  });
  $$('#lblDpTbl tbody button[data-lblpdf]').forEach(b => b.onclick = () =>
    downloadLabels('/api/labels/pdf?dp=' + encodeURIComponent(b.dataset.lblpdf),
      b.dataset.lblpdf));
  $$('#lblDpTbl tbody button[data-lblzip]').forEach(b => b.onclick = () =>
    downloadLabels('/api/labels/zip?dps=' + encodeURIComponent(b.dataset.lblzip),
      b.dataset.lblzip));
  $$('#lblDpTbl tbody button[data-dpbridge]').forEach(b => b.onclick = ev => {
    ev.stopPropagation();
    bridgeOneDp(b.dataset.dpbridge);
  });
  $$('#lblDpTbl tbody [data-copy]').forEach(b => b.onclick = () => {
    navigator.clipboard.writeText(b.dataset.copy)
      .then(() => toast('Copied: ' + b.dataset.copy, 'ok'))
      .catch(() => toast('Copy fail', 'bad'));
  });
}

/* Delivery boy ke saare assigned orders -> popup (checkbox multi-select) */
const DPO = {
  mobile: '', q: '', active: false, status: '', pincode: '', hub: '',
  bridge: '', date_from: '', date_to: '', sort: 'shipment_id', dir: 'asc',
  rows: [], sel: new Set(), facets: null,
};

const DPO_SORTS = [
  ['shipment_id', 'Tracking ID'], ['cod', 'COD'], ['status', 'Status'],
  ['pincode', 'Pincode'], ['hub', 'Hub'], ['item', 'Item'],
  ['at', 'Assigned date'], ['bridge', 'Bridge'],
];

function dpoSortIcon(key) {
  if (DPO.sort !== key) return '';
  return DPO.dir === 'asc' ? ' \u25B2' : ' \u25BC';
}

function dpoQuery() {
  const p = new URLSearchParams();
  p.set('dp', DPO.mobile);
  p.set('per_page', '1000');
  if (DPO.q) p.set('q', DPO.q);
  if (DPO.active) p.set('active', '1');
  if (DPO.status) p.set('status', DPO.status);
  if (DPO.pincode) p.set('pincode', DPO.pincode);
  if (DPO.hub) p.set('hub', DPO.hub);
  if (DPO.bridge) p.set('bridge', DPO.bridge);
  if (DPO.date_from) p.set('date_from', DPO.date_from);
  if (DPO.date_to) p.set('date_to', DPO.date_to);
  p.set('sort', DPO.sort);
  p.set('dir', DPO.dir);
  return p.toString();
}

async function openDpOrders(mobile) {
  DPO.mobile = mobile; DPO.q = ''; DPO.active = false; DPO.status = '';
  DPO.pincode = ''; DPO.hub = ''; DPO.bridge = ''; DPO.date_from = '';
  DPO.date_to = ''; DPO.sort = 'shipment_id'; DPO.dir = 'asc';
  DPO.sel.clear();
  const m = $('#dpOrdersModal');
  if (!m) return;
  m.classList.remove('hidden');
  $('#dpOrdersTitle').textContent = 'Assigned orders';
  $('#dpOrdersSub').textContent = 'Loading…';
  $('#dpOrdersBody').innerHTML = '<div class="muted pad">Loading…</div>';
  await loadDpOrders();
}

function dpOrdSelIds() {
  return Array.from(DPO.sel);
}

async function loadDpOrders() {
  const body = $('#dpOrdersBody');
  if (!body || !DPO.mobile) return;
  try {
    const r = await api('/api/dp/orders?' + dpoQuery());
    const dp = r.dp || {}, st = r.stats || {}, fl = r.filters || {};
    DPO.facets = fl;
    const rows = r.rows || [];
    DPO.rows = rows;
    const vis = new Set(rows.map(o => o.shipment_id));
    DPO.sel = new Set(Array.from(DPO.sel).filter(x => vis.has(x)));
    $('#dpOrdersTitle').textContent = dp.name || DPO.mobile;
    $('#dpOrdersSub').textContent =
      `${Number(st.assigned_active != null ? st.assigned_active : (st.app_count || 0)).toLocaleString('en-IN')} assigned (app me active) · ` +
      `${Number(st.assigned_total || 0).toLocaleString('en-IN')} total assigned · ` +
      `${Number(st.shown || rows.length).toLocaleString('en-IN')} dikha rahe · ` +
      `COD ₹${Number(st.cod || 0).toLocaleString('en-IN')}` +
      (st.missing ? ` · ${Number(st.missing).toLocaleString('en-IN')} ka data nahi aaya` : '') +
      (dp.bridge_display ? ` · DP bridge ${dp.bridge_display}` :
        ' · bridge nahi hai (raat 12 baje wala naya banana padega)');
    const opt = (list, cur, label) => `<option value="">${label}</option>` +
      (list || []).map(x => `<option value="${esc(x)}"
        ${cur && String(cur).toLowerCase() === String(x).toLowerCase()
          ? 'selected' : ''}>${esc(x)}</option>`).join('');
    body.innerHTML = `
      <div class="dp-toolbar">
        <input id="dpOrdSearch" class="sel" style="max-width:220px"
               type="search" placeholder="Search ID / item / customer / pincode…"
               value="${esc(DPO.q)}">
        <label class="chk" title="Sirf wo orders jo delivery boy ke app me active hain">
          <input type="checkbox" id="dpOrdActive"
            ${DPO.active ? 'checked' : ''}> Sirf app wale</label>
        <select id="dpOrdSort" class="sel" style="max-width:155px">
          ${DPO_SORTS.map(x => `<option value="${esc(x[0])}"
            ${DPO.sort === x[0] ? 'selected' : ''}>Sort: ${esc(x[1])}</option>`).join('')}
        </select>
        <button class="btn sm ghost" id="dpOrdDir"
          title="Ascending / Descending toggle">${DPO.dir === 'asc'
            ? '↑ Ascending' : '↓ Descending'}</button>
        <select id="dpOrdStatus" class="sel" style="max-width:165px">
          <option value="">All status</option>
          <option value="active" ${DPO.status === 'active' ? 'selected' : ''}>Active (app wale)</option>
          <option value="delivered" ${DPO.status === 'delivered' ? 'selected' : ''}>Delivered</option>
          <option value="cancelled" ${DPO.status === 'cancelled' ? 'selected' : ''}>Cancelled</option>
          <option value="confirmed" ${DPO.status === 'confirmed' ? 'selected' : ''}>Confirmed</option>
          ${opt(fl.statuses, DPO.status, '')}
        </select>
        <select id="dpOrdPin" class="sel" style="max-width:140px">
          ${opt(fl.pincodes, DPO.pincode, 'All pincodes')}
        </select>
        <select id="dpOrdHub" class="sel" style="max-width:165px">
          ${opt(fl.hubs, DPO.hub, 'All hubs')}
        </select>
        <select id="dpOrdBridgeF" class="sel" style="max-width:150px">
          <option value="">Bridge: all</option>
          <option value="1" ${DPO.bridge === '1' ? 'selected' : ''}>With bridge</option>
          <option value="0" ${DPO.bridge === '0' ? 'selected' : ''}>Without bridge</option>
        </select>
        <input id="dpOrdFrom" class="sel" style="max-width:140px" type="date"
               value="${esc(DPO.date_from)}" title="Assigned date - from">
        <input id="dpOrdTo" class="sel" style="max-width:140px" type="date"
               value="${esc(DPO.date_to)}" title="Assigned date - to">
        <button class="btn sm ghost" id="dpOrdClearF">Clear filters</button>
      </div>
      <div class="dp-actions">
        <span class="hint" id="dpOrdSelInfo"></span>
        <button class="btn sm primary" id="dpOrdPrintSel"
          title="Checkbox se selected orders ke labels print karo">Print selected labels</button>
        <button class="btn sm ghost" id="dpOrdZipSel">ZIP (selected)</button>
        <button class="btn sm ghost" id="dpOrdRemoveSel">Remove call (selected)</button>
        <button class="btn sm ghost" id="dpOrdUnassignSel">Unassign (selected)</button>
        <button class="btn sm ghost" id="dpOrdSelClear">Clear selection</button>
        <button class="btn sm primary" id="dpOrdBridge"
          title="Is delivery boy ke saare assigned orders ke bridge numbers banao">
          Create bridge numbers</button>
        <button class="btn sm ghost" id="dpOrdPdf">Download labels PDF</button>
        <button class="btn sm ghost" id="dpOrdZip">ZIP (this delivery boy)</button>
        <button class="btn sm ghost" id="dpOrdConfirmed">Only telecaller-confirmed</button>
      </div>
      <div class="table-wrap tall"><table class="tbl hover">
        <thead><tr>
          <th class="sel" style="width:32px"><input type="checkbox" id="dpOrdSelAll"></th>
          <th class="sortable" data-sort="shipment_id">Tracking ID${dpoSortIcon('shipment_id')}</th>
          <th class="sortable" data-sort="item">Item${dpoSortIcon('item')}</th>
          <th class="sortable" data-sort="customer_name">Customer${dpoSortIcon('customer_name')}</th>
          <th class="sortable" data-sort="hub">Hub${dpoSortIcon('hub')}</th>
          <th class="sortable" data-sort="pincode">Pincode${dpoSortIcon('pincode')}</th>
          <th class="num sortable" data-sort="cod">COD${dpoSortIcon('cod')}</th>
          <th class="sortable" data-sort="status">Status${dpoSortIcon('status')}</th>
          <th class="sortable" data-sort="bridge">Bridge${dpoSortIcon('bridge')}</th>
          <th>TC</th><th></th></tr></thead>
        <tbody>${rows.map(o => `<tr data-sid="${esc(o.shipment_id)}"
          ${o.missing ? 'style="opacity:.55"' : ''}>
          <td class="sel"><input type="checkbox" class="dpChk"
            data-sid="${esc(o.shipment_id)}"
            ${DPO.sel.has(o.shipment_id) ? 'checked' : ''}></td>
          <td class="mono">${esc(o.shipment_id)}</td>
          <td class="wrap">${o.missing
            ? '<span class="dim">data nahi aaya abhi</span>'
            : esc(o.item || '—')}</td>
          <td class="wrap">${o.missing
            ? '<span class="dim">—</span>'
            : `<b>${esc(o.customer_name || '—')}</b>` +
              (o.address || o.city
                ? `<div class="dim">${esc([o.address, o.city].filter(Boolean).join(', '))}</div>`
                : '')}</td>
          <td class="dim">${esc(o.hub || '—')}</td>
          <td>${esc(o.pincode || '—')}</td>
          <td class="num">${o.cod ? Number(o.cod).toLocaleString('en-IN') : '—'}</td>
          <td>${o.missing ? '<span class="dim">—</span>'
            : groupChip(o.status_group || '')}</td>
          <td>${o.bridge ? `<span class="mono">${esc(o.bridge_display || o.bridge)}</span>`
            : '<span class="dim">—</span>'}</td>
          <td>${o.lead_status === 'confirmed'
            ? `<span class="chip ok" title="${esc(o.confirmed_by || '')}">✓ confirmed</span>`
            : (o.lead_status ? `<span class="chip">${esc(o.lead_status)}</span>`
              : '<span class="dim">—</span>')}</td>
          <td style="white-space:nowrap">
            <button class="btn sm ghost" data-dpRemoveCall="${esc(o.shipment_id)}"
              title="Is order ki call history hatao">Remove call</button>
            <button class="btn sm ghost" data-dpUnassign="${esc(o.shipment_id)}"
              title="Delivery boy ki list se hatao">Unassign</button>
          </td>
        </tr>`).join('') || '<tr><td colspan="11" class="dim pad">No orders (filter hatao)</td></tr>'}
        </tbody></table></div>
      <div id="dpOrdMsg" class="msg"></div>`;
    const si = $('#dpOrdSelInfo');
    const updSel = () => {
      if (si) si.textContent = `${DPO.sel.size} selected`;
    };
    updSel();
    const search = $('#dpOrdSearch');
    if (search) {
      search.oninput = () => {
        clearTimeout(search._t);
        search._t = setTimeout(() => {
          DPO.q = search.value.trim();
          loadDpOrders();
        }, 350);
      };
    }
    const act = $('#dpOrdActive');
    if (act) act.onchange = () => { DPO.active = act.checked; loadDpOrders(); };
    const srt = $('#dpOrdSort');
    if (srt) srt.onchange = () => { DPO.sort = srt.value; loadDpOrders(); };
    const dir = $('#dpOrdDir');
    if (dir) dir.onclick = () => {
      DPO.dir = DPO.dir === 'asc' ? 'desc' : 'asc';
      loadDpOrders();
    };
    const bind = (id, key, cast) => {
      const el = $(id);
      if (!el) return;
      const go = () => {
        DPO[key] = cast ? cast(el.value) : el.value;
        loadDpOrders();
      };
      if (el.tagName === 'SELECT') el.onchange = go;
      else el.onchange = go;
    };
    bind('#dpOrdStatus', 'status');
    bind('#dpOrdPin', 'pincode');
    bind('#dpOrdHub', 'hub');
    bind('#dpOrdBridgeF', 'bridge');
    bind('#dpOrdFrom', 'date_from');
    bind('#dpOrdTo', 'date_to');
    const cf = $('#dpOrdClearF');
    if (cf) cf.onclick = () => {
      DPO.q = ''; DPO.active = false; DPO.status = ''; DPO.pincode = '';
      DPO.hub = ''; DPO.bridge = ''; DPO.date_from = ''; DPO.date_to = '';
      loadDpOrders();
    };
    $$('#dpOrdersBody th.sortable').forEach(th => th.onclick = () => {
      const k = th.dataset.sort;
      if (DPO.sort === k) DPO.dir = DPO.dir === 'asc' ? 'desc' : 'asc';
      else { DPO.sort = k; DPO.dir = 'asc'; }
      loadDpOrders();
    });
    const all = $('#dpOrdSelAll');
    if (all) all.onchange = () => {
      if (all.checked) rows.forEach(o => DPO.sel.add(o.shipment_id));
      else rows.forEach(o => DPO.sel.delete(o.shipment_id));
      $$('#dpOrdersBody .dpChk').forEach(c => {
        c.checked = DPO.sel.has(c.dataset.sid);
      });
      updSel();
    };
    $$('#dpOrdersBody .dpChk').forEach(c => c.onchange = () => {
      if (c.checked) DPO.sel.add(c.dataset.sid); else DPO.sel.delete(c.dataset.sid);
      updSel();
    });
    $$('#dpOrdersBody tbody tr[data-sid]').forEach(tr => tr.onclick = ev => {
      if (ev.target.closest('input,button,a')) return;
      $('#dpOrdersModal').classList.add('hidden');
      openShipment(tr.dataset.sid);
    });
    $$('#dpOrdersBody button[data-dpRemoveCall]').forEach(b => b.onclick = ev => {
      ev.stopPropagation();
      dpRemoveCall(b.dataset.dpRemoveCall, false);
    });
    $$('#dpOrdersBody button[data-dpUnassign]').forEach(b => b.onclick = ev => {
      ev.stopPropagation();
      dpRemoveCall(b.dataset.dpUnassign, true);
    });
    const br = $('#dpOrdBridge');
    if (br) br.onclick = () => bridgeOneDp(DPO.mobile);
    const selIds = () => Array.from(DPO.sel);
    const ps = $('#dpOrdPrintSel');
    if (ps) ps.onclick = () => {
      const ids = selIds();
      if (!ids.length) {
        toast('Pehle orders select karo (checkbox)', 'bad');
        return;
      }
      downloadLabels('/api/labels/pdf?ids=' +
        ids.map(encodeURIComponent).join(','),
        (DPO.mobile || 'labels') + '_selected', $('#dpOrdMsg'));
    };
    const zs = $('#dpOrdZipSel');
    if (zs) zs.onclick = () => {
      const ids = selIds();
      if (!ids.length) {
        toast('Pehle orders select karo (checkbox)', 'bad');
        return;
      }
      downloadLabels('/api/labels/zip?ids=' +
        ids.map(encodeURIComponent).join(','),
        (DPO.mobile || 'labels') + '_selected', $('#dpOrdMsg'));
    };
    const rc = $('#dpOrdRemoveSel');
    if (rc) rc.onclick = () => dpRemoveSelected(false);
    const us = $('#dpOrdUnassignSel');
    if (us) us.onclick = () => dpRemoveSelected(true);
    const sc = $('#dpOrdSelClear');
    if (sc) sc.onclick = () => {
      DPO.sel.clear();
      loadDpOrders();
    };
    const pdf = $('#dpOrdPdf'), zip = $('#dpOrdZip');
    const conf = $('#dpOrdConfirmed');
    if (pdf) pdf.onclick = () => downloadLabels(
      '/api/labels/pdf?dp=' + encodeURIComponent(DPO.mobile), DPO.mobile);
    if (zip) zip.onclick = () => downloadLabels(
      '/api/labels/zip?dps=' + encodeURIComponent(DPO.mobile), DPO.mobile);
    if (conf) conf.onclick = () => downloadLabels(
      '/api/labels/pdf?dp=' + encodeURIComponent(DPO.mobile) + '&confirmed=1',
      DPO.mobile + '_confirmed');
  } catch (e) {
    body.innerHTML = `<div class="pad"><div class="msg bad show">
      ${esc(e.message)}</div></div>`;
  }
}

/* Selected orders par bulk remove-call / unassign */
async function dpRemoveSelected(unassign) {
  const ids = Array.from(DPO.sel);
  if (!ids.length) {
    toast('Pehle orders select karo (checkbox)', 'bad');
    return;
  }
  const what = unassign ? 'delivery boy ki list se hatao' :
    'call history delete karo';
  if (!confirm(`${ids.length} order(s) — ${what}?`)) return;
  let done = 0;
  for (const sid of ids) {
    try {
      const r = await api('/api/dp/remove-call', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ tracking_id: sid, clear_calls: true,
                               clear_assignment: !!unassign })
      });
      if (r.ok) done += 1;
    } catch (e) { /* continue */ }
  }
  toast(`${done}/${ids.length} order par kaam hua`, 'ok');
  DPO.sel.clear();
  await loadDpOrders();
}

/* "Remove call" / "Unassign" - delivery boy ki list se */
async function dpRemoveCall(sid, unassign) {
  const what = unassign ? 'delivery boy ki list se hatao' :
    'call history delete karo';
  if (!confirm(`${sid} — ${what}?`)) return;
  try {
    const r = await api('/api/dp/remove-call', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tracking_id: sid, clear_calls: true,
                             clear_assignment: !!unassign })
    });
    if (!r.ok) throw new Error(r.error || 'fail');
    toast(unassign ? 'Order delivery boy ki list se hata diya' :
      'Call history hata di (' + Number(r.calls_removed || 0) + ')', 'ok');
    DPO.sel.delete(sid);
    await loadDpOrders();
  } catch (e) {
    toast('Fail: ' + e.message, 'bad');
  }
}

/* Ek delivery boy ke saare assigned orders ke bridge numbers */
async function bridgeOneDp(mobile) {
  const box = $('#dashDpMsg');
  try {
    const pv = await api('/api/bridge/bulk?dp=' + encodeURIComponent(mobile) +
      '&scope=assigned&limit=2000');
    if (!pv.ok) throw new Error(pv.error || 'preview fail');
    if (!pv.taking) {
      toast(pv.message || 'Koi shipment nahi jise bridge number chahiye', 'ok');
      return;
    }
    if (!confirm(`${pv.name || mobile} ke ${pv.taking} shipment(s) ke bridge ` +
      `numbers banayein?`)) return;
    const r = await api('/api/bridge/bulk', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dp: mobile, scope: 'assigned', limit: 2000,
                             confirm: true })
    });
    if (!r.ok) throw new Error(r.error || 'fail');
    toast(`Started — ${r.total} bridge number(s) ban rahe hain`, 'ok');
    if (box) {
      box.className = 'msg ok show';
      box.textContent = `Bridge numbers ban rahe hain — ${r.total} shipment(s).`;
    }
    pollBrJob(r.job_id, null, box);
  } catch (e) {
    toast('Bridge fail: ' + e.message, 'bad');
  }
}

/* ONE CLICK - SAB delivery boys ke bridge numbers */
async function brRunAllDps(scope) {
  const box = $('#dashDpMsg') || $('#lblMsg');
  const sc = scope || 'assigned';
  try {
    const pv = await api('/api/bridge/all-dps?scope=' + encodeURIComponent(sc));
    if (!pv.ok) throw new Error(pv.error || 'preview fail');
    if (!Number(pv.total_need || 0)) {
      if (box) {
        box.className = 'msg warn show';
        box.textContent = 'Sab delivery boys ke bridge numbers aaj ke liye ' +
          'pehle se maujood hain.';
      }
      return;
    }
    const lines = (pv.rows || []).filter(x => x.taking)
      .map(x => `${x.name}: ${x.taking}`).join('\n');
    if (!confirm(`SAAB delivery boys ke bridge numbers banayein?\n\n${lines}`))
      return;
    const r = await api('/api/bridge/all-dps', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ scope: sc, confirm: true })
    });
    if (!r.ok) throw new Error(r.error || 'fail');
    if (box) {
      box.className = 'msg ok show';
      box.textContent = `Started — ${r.total} bridge number(s) ` +
        `(${r.dps} delivery boys) background me ban rahe hain.`;
    }
    pollBrJob(r.job_id, null, box);
  } catch (e) {
    if (box) { box.className = 'msg bad show'; box.textContent = e.message; }
    else toast(e.message, 'bad');
  }
}

/* ══ BAGS_CREATOR (Google Sheet tab "bags_creator") ═════════════════════ */
let BC_TIMER = null;

function bcPoll(on) {
  if (BC_TIMER) { clearInterval(BC_TIMER); BC_TIMER = null; }
  if (on) BC_TIMER = setInterval(loadBagsCreator, 10000);
}

async function loadBagsCreator() {
  const tb = $('#bcHubTbl tbody');
  if (!tb) return;
  try {
    const r = await api('/api/bags-creator');
    const c = r.creator || {};
    const rcActive = !!c.recheck_active;
    // ⚠️ (13-Dec round-28) time config inputs ko server value se sync karo
    //    (sirf tab jab user type na kar raha ho).
    const rmIn = $('#bcRoundMin');
    if (rmIn && document.activeElement !== rmIn && c.round_minutes != null)
      rmIn.value = c.round_minutes;
    const gmIn = $('#bcGapMin');
    if (gmIn && document.activeElement !== gmIn && c.gap_minutes != null)
      gmIn.value = c.gap_minutes;
    const kp = [
      ['Bag IDs (sheet)', c.sheet_total || 0,
        `${Number(c.sheet_cells || c.sheet_total || 0).toLocaleString('en-IN')} cells in range · ${c.sheet_rows || 0} rows`, 'info'],
      ['To check', c.to_check != null ? c.to_check : c.sheet_total || 0,
        'jinse shipment nahi aayi — dobara check honge', 'warn'],
      ['Auto skip', c.skipped_shipped || 0,
        'jinse shipment aa chuki hai — skip', 'ok'],
      ['Checked', c.checked || 0, 'check ho gayi', 'ok'],
      ['Checking', c.checking || 0, 'abhi ho rahi hai', 'warn'],
      ['Found (TMS)', c.found || 0, 'record mila', 'ok'],
      ['Missing', c.missing || 0, 'TMS me nahi mila', 'bad'],
      ['Shipments', c.ship_found || 0, 'shipments mila', 'purple'],
      ['Recheck round', c.recheck_round || 0,
        rcActive ? `auto-recheck ON · ${Number(c.remaining_no_data || 0).toLocaleString('en-IN')} ID ka data abhi nahi aaya`
                 : 'auto-recheck band', rcActive ? 'purple' : 'info'],
      ['Round time left', c.recheck_round_left_sec
          ? `${Math.floor((c.recheck_round_left_sec || 0) / 60)}:${String((c.recheck_round_left_sec || 0) % 60).padStart(2, '0')}`
          : '—',
        rcActive && c.recheck_round_left_sec
          ? `har round max ${Math.round((c.recheck_round_max_sec || 600) / 60)} min · ${c.recheck_timed_out_rounds || 0} round time-out`
          : `har round max ${c.round_minutes || 10} min (badal sakte ho)`,
        rcActive && c.recheck_round_left_sec ? 'warn' : 'info'],
    ];
    if ($('#bcKpis')) $('#bcKpis').innerHTML = kp.map(x => `
      <div class="kpi ${x[3]}">
        <div class="kpi-label">${esc(x[0])}</div>
        <div class="kpi-val">${esc(x[1])}</div>
        <div class="kpi-sub">${esc(x[2])}</div>
      </div>`).join('');
    const hubs = c.hubs || [];
    tb.innerHTML = hubs.map(h => `<tr>
      <td><b>${esc(h.name || h.hub)}</b>${h.name && h.hub && h.name !== h.hub
        ? ` <span class="dim">(${esc(h.hub)})</span>` : ''}</td>
      <td class="num">${Number(h.total || 0).toLocaleString('en-IN')}</td>
      <td class="num" title="jinse shipment aa chuki hai — auto skip">${Number(h.shipped || 0).toLocaleString('en-IN')}</td>
      <td class="num">${Number(h.checked || 0).toLocaleString('en-IN')}</td>
      <td class="num">${Number(h.found || 0).toLocaleString('en-IN')}</td>
      <td class="num">${Number(h.missing || 0).toLocaleString('en-IN')}</td>
      <td class="num">${Number(h.pending || 0).toLocaleString('en-IN')}</td>
    </tr>`).join('') ||
      '<tr><td colspan="7" class="dim pad">Sheet read pending…</td></tr>';
    const msg = $('#bcMsg');
    if (msg) {
      if (c.sheet_error) {
        msg.className = 'msg bad show';
        msg.textContent = 'Sheet read fail: ' + c.sheet_error;
      } else if (c.reading) {
        msg.className = 'msg show';
        msg.textContent = 'Sheet se bag IDs padh rahe hain…';
      } else {
        let run = '';
        if (c.recheck_active) {
          const rem = Number(c.remaining_no_data || 0).toLocaleString('en-IN');
          const left = Number(c.recheck_round_left_sec || 0);
          run = ` · 🔁 auto-recheck ON (round ${c.recheck_round || 0}` +
            `, ${rem} ID ka data abhi nahi aaya — apne aap dobara check` +
            ` honge` +
            (left ? `, is round me ${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')} bacha (max ${Math.round((c.recheck_round_max_sec || 600) / 60)} min/round)` : '') +
            `)`;
          if (c.recheck_waiting_for_job)
            run += ` · doosra bulk job: ${c.recheck_job_status || 'busy'}` +
              (c.recheck_job_error ? ` (${String(c.recheck_job_error).slice(0, 120)})` : '');
        } else if (c.running) run = ' · check chal raha hai';
        else if (c.queued) run = ' · list queue me hai (current job ke baad chalegi)';
        else if (c.other_job_running) run = ' · doosra bulk job chal raha hai';
        else if (Number(c.checked || 0) > 0)
          run = ' · check complete (' + Number(c.checked).toLocaleString('en-IN') + ')';
        else run = ' · abhi start nahi hua — "Start checking" dabao';
        msg.className = 'msg show';
        msg.textContent = `Sheet read: ${c.sheet_read_at || '—'} · ` +
          `${Number(c.sheet_total || 0).toLocaleString('en-IN')} bag ID(s) · ` +
          `${c.hub_count || 0} hub` + run;
      }
    }
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="6" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

/* ══ TRACKING IDs FETCH LIVE REPORT (round-44) ════════════════════════ */
let FR_TIMER = null;

/* ⚠️ (17-Dec round-63) "Fetch pending now" - report ke pending IDs ka
   fetch background me start (bulkimport job). Worker (VPN) off ho to
   job pause/resume khud sambhalta hai. */
async function frFetchPending() {
  const msg = $('#frMsg');
  const btn = $('#frFetchBtn');
  if (btn) { btn.disabled = true; btn.textContent = 'Starting…'; }
  try {
    const r = await api('/api/bags/fetch-pending', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({})
    });
    if (!r.ok) throw new Error(r.error || 'start fail');
    if (msg) {
      if (r.started) {
        msg.className = 'msg ok show';
        msg.textContent =
          'Started — ' + Number(r.pending || 0).toLocaleString('en-IN') +
          ' pending tracking ID(s) fetch ho rahi hain' +
          (r.worker_ok === false
            ? ' · ⚠️ worker (VPN) OFF dikha — job pause/resume khud karega'
            : '');
      } else {
        msg.className = 'msg show';
        msg.textContent = r.message || 'Koi pending tracking ID nahi';
      }
    }
    loadFetchReport();
  } catch (e) {
    if (msg) { msg.className = 'msg bad show'; msg.textContent = e.message; }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '⬇ Fetch pending now'; }
  }
}

/* ⚠️ (18-Dec round-72) PENDING IDs LIST - click par 853 wali list
   khulti hai (tracking ID + bag), "Copy all" se paste bhi. */
async function frPendingList() {
  const panel = $('#frPendingPanel');
  const tbody = $('#frPendingTbl tbody');
  const title = $('#frPendingTitle');
  const btn = $('#frPendingIds');
  if (!panel || !tbody) return;
  if (!panel.classList.contains('hidden')) {
    panel.classList.add('hidden');
    return;
  }
  panel.classList.remove('hidden');
  title.textContent = 'Loading pending IDs…';
  tbody.innerHTML = '<tr><td colspan="3" class="dim pad">Loading…</td></tr>';
  if (btn) btn.disabled = true;
  try {
    const r = await api('/api/bags/pending-ids');
    if (!r.ok) throw new Error(r.error || 'fail');
    const rows = r.rows || [];
    title.textContent = 'Pending tracking IDs — ' +
      Number(r.total || 0).toLocaleString('en-IN');
    tbody.innerHTML = rows.map((o, i) => `<tr>
      <td class="num dim">${i + 1}</td>
      <td class="mono">${esc(o.tid)}</td>
      <td class="mono dim">${esc(o.bag || '—')}</td>
    </tr>`).join('') ||
      '<tr><td colspan="3" class="dim pad">Koi pending ID nahi</td></tr>';
    panel.dataset.ids = rows.map(o => o.tid).join('\n');
  } catch (e) {
    title.textContent = 'Load fail: ' + e.message;
    tbody.innerHTML = '';
  } finally {
    if (btn) btn.disabled = false;
  }
}

function frPendingCopy() {
  const panel = $('#frPendingPanel');
  const ids = (panel && panel.dataset.ids) || '';
  if (!ids) return;
  const done = () => toast('Copied ' + ids.split('\n').length + ' tracking ID(s)', 'ok');
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(ids).then(done).catch(() => {
      window.prompt('Copy karke paste karo:', ids);
    });
  } else {
    window.prompt('Copy karke paste karo:', ids);
  }
}

/* ⚠️ (17-Dec round-65) TMS GATE - saari TMS requests STOP/RESUME +
   live metrics (calls, errors, lane_busy, cache hits). */
async function frTmsGateLoad() {
  const info = $('#frTmsGateInfo');
  const btn = $('#frTmsGateBtn');
  try {
    const r = await api('/api/tms/gate');
    const g = r.gate || {};
    if (btn) {
      btn.textContent = g.stopped ? '▶ Resume TMS' : '⏹ Stop TMS';
      btn.className = 'btn sm ' + (g.stopped ? 'primary' : 'danger');
    }
    if (info) {
      info.textContent =
        (g.stopped ? 'STOPPED (' + (g.reason || 'admin') + ') · ' : '') +
        'calls ' + Number(g.calls || 0).toLocaleString('en-IN') +
        ' · errors ' + Number(g.errors || 0) +
        ' · lane-busy ' + Number(g.lane_busy || 0) +
        ' · cache-hits ' + Number(g.cache_hits || 0);
    }
  } catch (e) {
    if (info) info.textContent = 'gate status fail: ' + e.message;
  }
}

async function frTmsGateToggle() {
  const btn = $('#frTmsGateBtn');
  const stopping = !(btn && /Resume/.test(btn.textContent || ''));
  if (btn) { btn.disabled = true; }
  try {
    await api('/api/tms/gate', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({stopped: stopping,
        reason: stopping ? 'admin - web button' : ''})
    });
    const msg = $('#frMsg');
    if (msg) {
      msg.className = stopping ? 'msg warn show' : 'msg ok show';
      msg.textContent = stopping
        ? 'TMS requests STOP ho gayi — chal rahi jobs fail-fast hongi.'
        : 'TMS requests RESUME — jobs apne aap chalenge.';
    }
    frTmsGateLoad();
  } catch (e) {
    toast('TMS gate fail: ' + e.message, 'bad');
  } finally {
    if (btn) btn.disabled = false;
  }
}

function frPoll(on) {
  if (FR_TIMER) { clearInterval(FR_TIMER); FR_TIMER = null; }
  if (on) { loadFetchReport(); FR_TIMER = setInterval(loadFetchReport, 10000); }
}

async function loadFetchReport(perBag) {
  const body = $('#frKpis');
  if (!body) return;
  frTmsGateLoad();
  try {
    const r = await api('/api/bags/fetch-report' +
      (perBag ? '?per_bag=all' : ''));
    const d = r.report || {};
    const pct = Number(d.pct || 0);
    const bar = $('#frBar');
    if (bar) {
      bar.style.width = pct.toFixed(1) + '%';
      bar.style.background = pct >= 99 ? '#16a34a' : '#3b82f6';
    }
    const kp = [
      ['Tracking IDs', d.total_tracking_ids || 0,
        'bag IDs scrap se aaye (total)', 'info'],
      ['Fetched', d.fetched || 0,
        'data store me aa gaya (' + pct + '%)', 'ok'],
      ['Excluded', d.excluded_by_id_rules || 0,
        'aapke exclusion rules se (ye fetch nahi hongi)', ''],
      ['Pending', d.pending || 0,
        (d.bags_with_pending || 0) + ' bag(s) me data baaki', 'warn'],
      ['Bags', d.bags_total || 0,
        (d.bags_with_pending || 0) + ' me pending hai', 'purple'],
    ];
    body.innerHTML = kp.map(c => `
      <div class="kpi ${c[3]}">
        <div class="kpi-label">${esc(c[0])}</div>
        <div class="kpi-val">${esc(Number(c[1]).toLocaleString('en-IN'))}</div>
        <div class="kpi-sub">${esc(c[2])}</div>
      </div>`).join('');
    const lj = d.live_job || {};
    const job = $('#frJob');
    if (job) {
      job.textContent = 'Live job: ' + (lj.status || 'idle') +
        (lj.phase ? ' (' + lj.phase + ')' : '') +
        (lj.ship_total ? ` · shipments ${Number(lj.ship_done || 0)
          .toLocaleString('en-IN')}/${Number(lj.ship_total)
          .toLocaleString('en-IN')}` +
          (lj.ship_found ? ` · found ${Number(lj.ship_found)
            .toLocaleString('en-IN')}` : '') : '') +
        (lj.errors ? ` · errors ${lj.errors}` : '');
    }
    if (perBag) {
      const tb = $('#frTbl tbody');
      if (tb) {
        const rows = d.per_bag || [];
        tb.innerHTML = rows.map(b => `<tr>
          <td class="mono">${esc(b.bag)}</td>
          <td class="num">${Number(b.total).toLocaleString('en-IN')}</td>
          <td class="num">${Number(b.fetched).toLocaleString('en-IN')}</td>
          <td class="num">${Number(b.pending).toLocaleString('en-IN')}</td>
          <td>${esc(b.status || '—')}</td>
        </tr>`).join('') ||
          '<tr><td colspan="5" class="dim pad">No bag data</td></tr>';
      }
      const w = $('#frPerBagWrap');
      if (w) w.classList.remove('hidden');
    }
    const msg = $('#frMsg');
    if (msg && !perBag) msg.className = 'msg';
  } catch (e) {
    const msg = $('#frMsg');
    if (msg) { msg.className = 'msg bad show'; msg.textContent = e.message; }
  }
}

/* ══ CALL LOG (live) ═══════════════════════════════════════════════════ */
let CL_TIMER = null;

function clPoll(on) {
  if (CL_TIMER) { clearInterval(CL_TIMER); CL_TIMER = null; }
  if (on) CL_TIMER = setInterval(loadCallLog, 10000);
}

async function loadCallLog() {
  const tb = $('#clTbl tbody');
  if (!tb) return;
  try {
    const r = await api('/api/calls/recent?limit=40');
    const rows = r.rows || [];
    tb.innerHTML = rows.map(c => `<tr>
      <td class="mono" style="font-size:11px">${esc(c.at || '')}</td>
      <td>${esc(c.name || c.by || '—')}</td>
      <td class="mono">${esc(c.customer_mobile || '—')}</td>
      <td class="mono" style="font-size:11px">${esc(c.tracking_id || '')}</td>
      <td>${esc(c.landmark || '—')}</td>
      <td>${c.outcome ? `<span class="chip">${esc(c.outcome)}</span>` : '<span class="dim">—</span>'}</td>
      <td class="wrap">${esc((c.feedback || '').slice(0, 90))}</td>
    </tr>`).join('') ||
      '<tr><td colspan="7" class="dim pad">Abhi tak koi call log nahi</td></tr>';
    const up = $('#clUpdated');
    if (up) up.textContent = `${rows.length} calls · ${new Date().toLocaleTimeString('en-IN')}`;
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="7" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

/* DASHBOARD - delivery boys & their assigned orders */
let DASH_DP_ROWS = [];
async function loadDashDp() {
  const tb = $('#dashDpTbl tbody');
  if (!tb) return;
  tb.innerHTML = '<tr><td colspan="6" class="dim pad">Loading…</td></tr>';
  try {
    const r = await api('/api/dp/orders');
    DASH_DP_ROWS = r.rows || [];
    tb.innerHTML = DASH_DP_ROWS.map(d => `<tr>
      <td><a href="#" data-dashdp="${esc(d.mobile)}" class="dp-name-link"
         title="Click to see all assigned orders"><b>${esc(d.name)}</b></a></td>
      <td class="mono dim">${esc(d.mobile)}</td>
      <td class="num" title="Delivery boy ke app me active orders (web = app)">${Number(d.assigned || 0).toLocaleString('en-IN')}</td>
      <td class="num dim" title="Total assignment ledger (delivered / cancelled / hidden bhi)">${Number(d.assigned_raw != null ? d.assigned_raw : (d.active_count || 0)).toLocaleString('en-IN')}</td>
      <td>${bridgeCell(d)}</td>
      <td style="white-space:nowrap">
        <button class="btn sm ghost" data-dashview="${esc(d.mobile)}">View orders</button>
        <button class="btn sm ghost" data-dashbridge="${esc(d.mobile)}">Bridge</button>
        <button class="btn sm ghost" data-dashlbl="${esc(d.mobile)}">Labels</button>
      </td>
    </tr>`).join('') ||
      '<tr><td colspan="6" class="dim pad">No delivery boy has assigned orders</td></tr>';
    $$('#dashDpTbl a[data-dashdp]').forEach(a => a.onclick = ev => {
      ev.preventDefault();
      openDpOrders(a.dataset.dashdp);
    });
    $$('#dashDpTbl button[data-dashview]').forEach(b => b.onclick = () =>
      openDpOrders(b.dataset.dashview));
    $$('#dashDpTbl button[data-dashbridge]').forEach(b => b.onclick = () =>
      bridgeOneDp(b.dataset.dashbridge));
    $$('#dashDpTbl button[data-dashlbl]').forEach(b => b.onclick = () =>
      downloadLabels('/api/labels/pdf?dp=' + encodeURIComponent(b.dataset.dashlbl),
        b.dataset.dashlbl));
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="6" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

function lblQuery() {
  const p = new URLSearchParams();
  const dp = ($('#lblDp') || {}).value || '';
  if (dp) p.set('dp', dp);
  const hub = ($('#lblHub') || {}).value || '';
  if (hub) p.set('hub', hub);
  const st = ($('#lblStatus') || {}).value || '';
  if (st) p.set('status', st);
  const lim = ($('#lblLimit') || {}).value || '';
  if (lim) p.set('limit', lim);
  if (($('#lblDelivered') || {}).checked) p.set('delivered', '1');
  if (($('#lblConfirmed') || {}).checked) p.set('confirmed', '1');
  return p.toString();
}

async function downloadLabels(url, name, msgEl) {
  const msg = msgEl || $('#lblMsg');
  if (msg) {
    msg.className = 'msg show';
    msg.textContent = 'PDF ban raha hai…';
  }
  try {
    const r = await fetch(url, { credentials: 'same-origin' });
    if (!r.ok) {
      let e = 'PDF nahi bana (HTTP ' + r.status + ')';
      try {
        const j = await r.json();
        if (j && j.error) e = j.error;
      } catch (_) { /* non-json */ }
      if (msg) { msg.className = 'msg bad show'; msg.textContent = e; }
      else toast(e, 'bad');
      return;
    }
    const blob = await r.blob();
    const cd = r.headers.get('Content-Disposition') || '';
    let fname = '';
    const m = cd.match(/filename="?([^";]+)"?/i);
    if (m) fname = m[1];
    if (!fname) {
      fname = String(name || 'labels').replace(/[^A-Za-z0-9_.-]+/g, '_');
      if (!/\.pdf$/i.test(fname) && !/\.zip$/i.test(fname)) fname += '.pdf';
    }
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = objUrl;
    a.download = fname;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(objUrl), 5000);
    if (msg) {
      msg.className = 'msg ok show';
      msg.textContent = 'Download ho gaya: ' + fname +
        ' (' + Math.round(blob.size / 1024) + ' KB)';
    }
  } catch (e) {
    if (msg) { msg.className = 'msg bad show'; msg.textContent = e.message; }
    else toast(e.message || 'Download fail', 'bad');
  }
}

/* ── ASSIGNMENT AUDIT (B3) ───────────────────────────────────────────── */
async function loadAssignmentAudit() {
  const tb = $('#auditTbl tbody');
  if (!tb) return;
  const days = ($('#auditDays') || {}).value || '7';
  try {
    const a = await api('/api/assignment-audit?days=' + days + '&limit=100');
    const evs = a.events || [];
    const kp = [
      ['Events', a.total_events || 0, `last ${days} day(s)`, 'info'],
      ['Manual', a.manual_events || 0, 'admin ne kiya', 'purple'],
      ['Auto', a.auto_events || 0, 'system ne kiya', 'ok'],
      ['Assigned IDs', a.assigned_ids || 0, 'total assignment file me', 'warn'],
    ];
    const k = $('#auditKpis');
    if (k) {
      k.innerHTML = kp.map(c => `
        <div class="kpi ${c[3]}">
          <div class="kpi-label">${esc(c[0])}</div>
          <div class="kpi-val">${esc(c[1])}</div>
          <div class="kpi-sub">${esc(c[2])}</div>
        </div>`).join('');
    }
    tb.innerHTML = evs.map(e => `<tr>
      <td class="dim">${esc(e.at || '')}</td>
      <td><span class="chip ${e.action === 'unassign' ? 'bad' : 'ok'}">
        ${esc(e.action || '')}</span></td>
      <td>${esc(e.by || '—')}</td>
      <td>${esc(e.dp_name || e.dp || '—')}</td>
      <td>${esc(e.tc_name || e.tc || '—')}</td>
      <td class="num">${esc(e.count || 0)}</td>
      <td class="dim">${esc(e.source || '')}</td>
      <td class="dim">${esc(e.note || '')}</td>
    </tr>`).join('') ||
      '<tr><td colspan="8" class="dim pad">No assignment activity yet</td></tr>';
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="8" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

function renderTeam() {
  const g = $('#teamGrid');
  const q = (($('#teamSearch') || {}).value || '').trim().toLowerCase();
  const match = m => !q || ((m.name || '') + ' ' + (m.mobile || '') +
    ' ' + (m.role || '')).toLowerCase().includes(q);
  const dps = (TEAM.dps || []).filter(match);
  const tcs = (TEAM.tcs || []).filter(match);
  const card = (title, list, cls) => `
    <div class="team-card">
      <h3>${title} <span class="count">${list.length}</span></h3>
      <div class="team-list">${list.length ? list.map(m => `
        <div class="team-row">
          <span class="n" title="${esc(m.name)}">${esc(m.name)}</span>
          <span class="m">${esc(m.mobile)}</span>
          <span class="chip ${m.role === 'tc' ? 'purple' : 'info'}">
            ${esc(m.role)}</span>
        </div>`).join('') : '<div class="muted">No members</div>'}</div>
    </div>`;
  g.innerHTML = card('Delivery Boys (active)', dps, 'dp') +
    card('Telecallers (active)', tcs, 'tc');
}

function leadFiltered() {
  const f = ($('#leadFilter') || {}).value || '';
  return LEAD_ROWS.filter(r => {
    if (f === 'unassigned' && r.assigned) return false;
    if (f === 'dp' && !r.dp) return false;
    if (f === 'tc' && !r.tc) return false;
    if (f === 'both' && !(r.dp && r.tc)) return false;
    return true;
  });
}

function renderLeadRows() {
  const tb = $('#leadTbl tbody');
  const rows = leadFiltered();
  const badge = (v, n, cls) => v
    ? `<span class="assign-badge ${cls}"><span class="dot"></span>
       ${esc(n || v)}</span>` : '<span class="assign-badge none">—</span>';
  tb.innerHTML = rows.map(r => `<tr data-sid="${esc(r.shipment_id)}">
    <td class="sel"><input type="checkbox" class="ls-row" data-lskey="leads"
      data-sid="${esc(r.shipment_id)}"
      ${LEAD_SEL.has(r.shipment_id) ? 'checked' : ''}></td>
    <td class="mono">${esc(r.shipment_id)}</td>
    <td class="wrap" title="${esc(r.item)}">${esc(r.item || '—')}</td>
    <td class="dim">${esc(r.hub || '—')}</td>
    <td>${esc(r.pincode || '—')}</td>
    <td class="num">${r.cod != null && r.cod !== ''
      ? Number(r.cod).toLocaleString('en-IN') : '—'}</td>
    <td>${badge(r.dp, r.dp_name, 'dp')}</td>
    <td>${badge(r.tc, r.tc_name, 'tc')}</td>
    <td>${groupChip(r.status_group)}</td>
  </tr>`).join('') || '<tr><td colspan="9" class="dim pad">No shipments</td></tr>';
  lsSetIds('leads', rows.map(r => r.shipment_id));
  lsWireChecks('leads');
  $$('#leadTbl tbody tr[data-sid]').forEach(tr => tr.onclick = () =>
    openShipment(tr.dataset.sid));
  const info = $('#leadSelInfo');
  if (info) {
    info.textContent = LEAD_SEL.size
      ? `${LEAD_SEL.size} selected` : '0 selected';
  }
}

async function leadAction(url, body, okMsg) {
  try {
    const r = await api(url, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    });
    if (r.ok === false) { toast(r.error || 'fail', 'bad'); return false; }
    // ── STOCK GATE (06-Dec): out-of-stock orders delivery boy nahi milte
    const sb = r.stock_blocked || 0;
    if (sb) {
      const by = r.stock_blocked_by || {};
      const parts = Object.keys(by).map(k => `${by[k]} ${k}`);
      toast(okMsg + (r.assigned ? ' (' + r.assigned + ')' : '') +
        (r.removed ? ' (' + r.removed + ')' : '') +
        ` — ${sb} order out of stock (delivery boy nahi mila): ` +
        parts.join(', '), 'warn');
      return true;
    }
    toast(okMsg + (r.assigned ? ' (' + r.assigned + ')' : '') +
      (r.removed ? ' (' + r.removed + ')' : ''), 'ok');
    return true;
  } catch (e) {
    toast('Fail: ' + e.message, 'bad');
    return false;
  }
}

/* ── SMART SEARCH ── */
let SM_MODE = 'shipment_single';

/* VPN laptop status - search se pehle dikhao (2-3 sec) */
async function checkVpn() {
  const el = $('#vpnStatus');
  if (!el) return;
  try {
    const d = await api('/api/status');
    const devs = d.devices || [];
    const main = devs.find(v => String(v.host || '').toUpperCase()
      .indexOf('3631') >= 0) || devs[0];
    if (!d.ok || !main) {
      el.className = 'msg warn show';
      el.textContent = 'Relay status unavailable - you can still try a search.';
      return;
    }
    const vpn = String(main.vpn || '');
    const off = vpn.toLowerCase().indexOf('vpn off') >= 0;
    el.className = 'msg ' + (off ? 'bad' : 'ok') + ' show';
    el.textContent = off
      ? `VPN laptop ${main.host}: ${vpn} - please wait until the VPN is ON.`
      : `VPN laptop ${main.host}: ${vpn || 'connected'} - search ready.`;
  } catch (e) {
    el.className = 'msg warn show';
    el.textContent = 'VPN status check failed: ' + e.message;
  }
}

function smIds() {
  if (SM_MODE.endsWith('_single')) {
    return ($('#searchSingle').value || '').trim();
  }
  return ($('#searchBulk').value || '').trim();
}

async function runSmartSearch() {
  const ids = smIds();
  const msg = $('#searchMsg');
  const btn = $('#searchRun');
  const out = $('#searchResults');
  if (!ids) { msg.className = 'msg bad show'; msg.textContent = 'Enter an ID'; return; }
  btn.disabled = true; btn.textContent = 'Searching…';
  msg.className = 'msg show';
  msg.textContent = 'Relay → VPN laptop → TMS is running… (up to 40 seconds - ' +
    'for thousands of IDs use the background Bulk Bag search job)';
  out.innerHTML = '<div class="card"><div class="pad muted">Searching…</div></div>';
  checkVpn();
  try {
    const d = await apiLong('/api/smart-search', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        mode: SM_MODE, ids,
        with_bridge: $('#searchBridge').checked,
        bridge_phone: $('#searchBridgePhone').value.trim(),
        save: $('#searchSave').checked
      })
    }, 75000);
    if (!d.ok) {
      msg.className = 'msg bad show'; msg.textContent = d.error || 'fail';
      out.innerHTML = '';
      btn.disabled = false; btn.textContent = '🔍 Search';
      return;
    }
    const savedTxt = d.saved && (d.saved.new || d.saved.updated)
      ? ` · ${d.saved.new || 0} new / ${d.saved.updated || 0} updated saved` : '';
    const noteTxt = d.note ? ` · ${d.note}` : '';
    // ── bag search ke baad us bag ke shipments All Shipments me ja rahe hain
    const sf = d.shipment_fetch || null;
    const sfTxt = sf && sf.ok
      ? ` · ${sf.total || 0} shipment(s) of the bag(s) are being added to ` +
        `All Shipments in the background` : '';
    msg.className = 'msg ok show';
    msg.textContent = `Done — ${d.found}/${d.requested} found` +
      (d.bridge_count ? ` · ${d.bridge_count} bridge numbers` : '') + savedTxt +
      noteTxt + sfTxt;
    renderSearchResults(d);
    if (sf && sf.ok && (sf.total || 0) > 0) startBfPoll();
    toast('Search complete', 'ok');
    boot();
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
    out.innerHTML = '';
  }
  btn.disabled = false; btn.textContent = '🔍 Search';
}

function renderSearchResults(d) {
  const out = $('#searchResults');
  if (d.mode && d.mode.startsWith('bag')) {
    const rows = d.bags || [];
    const sf = d.shipment_fetch || null;
    const sfBox = sf && sf.ok
      ? `<div class="msg ${sf.total ? 'show' : 'ok show'}" style="margin:0 16px 12px">
          ${sf.total
            ? `All Shipments me <b>${sf.total}</b> shipment(s) of these bag(s) ` +
              `are being added right now (background job). The progress is ` +
              `in the "Bag → Shipments" card above.`
            : `All shipments of these bag(s) are already in the app.`}
        </div>` : '';
    out.innerHTML = `
      <div class="card tight">
        <div class="card-head"><h2>Bags (${rows.length})</h2>
          <span class="hint">${d.shipment_links || 0} shipment links</span></div>
        ${sfBox}
        <div class="table-wrap"><table class="tbl">
          <thead><tr><th>Bag ID</th><th>Status</th><th class="num">Shipments</th>
            <th>Source Hub</th><th>Dest Hub</th><th>Current Hub</th>
            <th>Shipment IDs</th></tr></thead>
          <tbody>${rows.map(b => `<tr>
            <td class="mono"><a href="#" class="lnk" data-bag="${esc(b.bag_tracking_id)}"
              >${esc(b.bag_tracking_id)}</a></td>
            <td><span class="chip ${b.bag_status === 'IN_TRANSIT' ? 'info'
              : b.bag_status === 'TERMINATED' ? '' : 'ok'}">
              ${esc(b.bag_status || (b.error ? 'not found' : '—'))}</span></td>
            <td class="num">${b.shipment_count || 0}</td>
            <td class="dim">${esc(b.source_hub_name || '—')}</td>
            <td>${esc(b.destination_hub_name || '—')}</td>
            <td class="dim">${esc(b.current_hub_name || '—')}</td>
            <td class="mono dim wrap">${esc((b.shipment_ids || []).join(', '))}</td>
          </tr>`).join('')}</tbody></table></div>
      </div>`;
    $$('#searchResults a[data-bag]').forEach(a => a.onclick = ev => {
      ev.preventDefault();
      openBag(a.dataset.bag);
    });
    return;
  }
  const list = d.shipments || [];
  out.innerHTML = list.map(s => {
    if (s.error) {
      return `<div class="card" style="margin-bottom:12px"><div class="pad">
        <div class="mono" style="font-weight:700">${esc(s.shipment_id)}</div>
        <div class="msg bad show" style="margin-top:8px">${esc(s.error)}</div>
      </div></div>`;
    }
    const items = (s.item_names || '').split(' | ').filter(Boolean);
    return `<div class="card" style="margin-bottom:12px">
      <div class="card-head">
        <div>
          <h2 class="mono">${esc(s.shipment_id)}</h2>
          <span class="hint">${esc(s.status || '')} · ${esc(s.delivery_hub || '')}
            · pin ${esc(s.delivery_pincode || '—')} · COD ₹${esc(s.total_price ?? '—')}</span>
        </div>
        <div>${groupChip(s.status_group || '')}</div>
      </div>
      <div class="pad">
        <div class="d-grid">
          <div class="d-item"><div class="d-lab">Customer</div>
            <div class="d-val">${esc(s.customer_name || '—')}</div></div>
          <div class="d-item"><div class="d-lab">Address</div>
            <div class="d-val">${esc(s.customer_address || '—')}</div></div>
          <div class="d-item"><div class="d-lab">Current Hub</div>
            <div class="d-val">${esc(s.current_hub || '—')}</div></div>
          <div class="d-item"><div class="d-lab">Bag</div>
            <div class="d-val">${esc(s.bag_id || '—')}
              ${s.bag_status ? ' · ' + esc(s.bag_status) : ''}</div></div>
          <div class="d-item"><div class="d-lab">Attempts</div>
            <div class="d-val">${esc(s.number_of_attempts ?? '—')}</div></div>
          <div class="d-item"><div class="d-lab">Last Event</div>
            <div class="d-val">${esc(s.event_status || '—')}
              ${s.event_time ? '<br><span class="dim">' + esc(s.event_time) +
                '</span>' : ''}</div></div>
        </div>
        ${items.length ? `<div class="sec-title">Items (${items.length})</div>
          <div class="d-grid">${items.map(n =>
            `<div class="d-item"><div class="d-val">${esc(n)}</div></div>`).join('')}</div>` : ''}
        <div class="sec-title">Bridge / Contact</div>
        <div class="d-grid">
          <div class="d-item"><div class="d-lab">Bridge Number</div>
            <div class="d-val mono">${s.bridge
              ? esc(s.bridge) + ' <button class="btn sm ghost" data-copy="' +
                esc(s.bridge) + '">Copy</button>'
              : '<span class="dim">— (not fetched)</span>'}</div></div>
          <div class="d-item"><div class="d-lab">PIN</div>
            <div class="d-val mono">${s.pin ? esc(s.pin) : '<span class="dim">—</span>'}</div></div>
        </div>
        <div class="row-end"><button class="btn ghost sm" data-open-ship="${esc(s.shipment_id)}">
          Open full details</button></div>
      </div>
    </div>`;
  }).join('');
  $$('#searchResults [data-copy]').forEach(b => b.onclick = () => {
    navigator.clipboard.writeText(b.dataset.copy)
      .then(() => toast('Copied: ' + b.dataset.copy, 'ok'))
      .catch(() => toast('Copy fail', 'bad'));
  });
  $$('#searchResults [data-open-ship]').forEach(b => b.onclick = () =>
    openShipment(b.dataset.openShip));
}

/* ── HEALTH ── */
/* ── QUEUES (background queue manager) ───────────────────────────────── */
let Q_TIMER = null;

function qChip(st) {
  const s = String(st || '').toLowerCase();
  if (s === 'running') return '<span class="chip ok">running</span>';
  if (s === 'paused') return '<span class="chip warn">paused</span>';
  if (s === 'done') return '<span class="chip">done</span>';
  if (s === 'error') return '<span class="chip bad">error</span>';
  if (s === 'idle') return '<span class="chip gray">idle</span>';
  return `<span class="chip gray">${esc(st || 'idle')}</span>`;
}

async function loadQueues() {
  const tb = $('#qTbl tbody');
  const sum = $('#qSummary');
  if (!tb) return;
  try {
    const d = await api('/api/queues');
    const rows = d.queues || [];
    const running = rows.filter(r => r.running).length;
    const paused = rows.filter(r => r.status === 'paused').length;
    const badge = $('#badgeQueue');
    if (badge) badge.textContent = running;
    sum.textContent = running + ' running · ' + paused + ' paused · ' +
      rows.length + ' queues';
    tb.innerHTML = rows.map(r => {
      const pct = r.total
        ? Math.min(100, Math.round((r.done / r.total) * 100)) : 0;
      let acts = '<span class="hint">—</span>';
      if (r.can_stop && r.status === 'paused' && r.can_resume) {
        acts = `<button class="btn ghost" data-q-resume="${esc(r.kind)}">
          Resume</button>`;
      } else if (r.can_stop && r.running) {
        acts = `<button class="btn ghost" data-q-stop="${esc(r.kind)}">
          Stop</button>`;
      }
      // Priority button
      const priBadge = r.priority ? '<span class="chip ok">PRIORITY</span>' :
        `<button class="btn ghost sm" data-q-prio="${esc(r.kind)}">
          Set Priority</button>`;
      const upd = r.updated ? String(r.updated).replace('T', ' ')
        .slice(0, 19) : '';
      return `<tr>
        <td><div class="h-name">${esc(r.label)}</div>
          <div class="h-sub">${esc(r.hint || '')}</div></td>
        <td>${qChip(r.status)}
          ${r.phase && r.phase !== r.status
            ? `<div class="h-sub">${esc(r.phase)}</div>` : ''}
          ${priBadge}</td>
        <td class="speed-col">${r.speed_text}
          ${r.eta_text ? `<div class="h-sub" style="font-size:11px">ETA: ${r.eta_text}</div>` : ''}</td>
        <td><div class="bi-bar" style="min-width:130px">
            <i style="width:${pct}%"></i></div>
          <div class="h-sub">${r.done} / ${r.total}${r.total
            ? ' (' + pct + '%)' : ''}</div></td>
        <td>${r.found}</td>
        <td>${r.missing}</td>
        <td>${r.errors}</td>
        <td><div class="h-sub">${esc(upd)}</div>
          ${r.error ? `<div class="h-sub" style="color:var(--bad)">${
            esc(r.error)}</div>` : ''}</td>
        <td>${acts}</td>
      </tr>`;
    }).join('');
    tb.querySelectorAll('[data-q-stop]').forEach(b => {
      b.onclick = async () => {
        const kind = b.dataset.qStop;
        b.disabled = true;
        try {
          const r = await api('/api/queues/stop', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({kind})});
          toast(r.ok ? ('Queue stopped - ' + kind)
            : (r.error || 'Could not stop that queue'), r.ok ? 'ok' : 'bad');
          await loadQueues();
        } catch (e) {
          toast('Stop failed - ' + e.message, 'bad');
          b.disabled = false;
        }
      };
    });
    tb.querySelectorAll('[data-q-resume]').forEach(b => {
      b.onclick = async () => {
        const kind = b.dataset.qResume;
        b.disabled = true;
        try {
          const r = await api('/api/queues/resume', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({kind})});
          toast(r.ok ? ('Queue resumed - ' + kind)
            : (r.error || 'Could not resume that queue'), r.ok ? 'ok' : 'bad');
          await loadQueues();
        } catch (e) {
          toast('Resume failed - ' + e.message, 'bad');
          b.disabled = false;
        }
      };
    });
    tb.querySelectorAll('[data-q-prio]').forEach(b => {
      b.onclick = async () => {
        const kind = b.dataset.qPrio;
        b.disabled = true;
        try {
          const r = await api('/api/queues/priority', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({kind})});
          if (r.ok) {
            toast('Priority queue: ' + kind, 'ok');
            await loadQueues();
          } else {
            toast(r.error || 'Could not set priority', 'bad');
          }
        } catch (e) {
          toast('Priority set failed - ' + e.message, 'bad');
        } finally {
          b.disabled = false;
        }
      };
    });
  } catch (e) {
    sum.textContent = 'The queue list could not be loaded.';
    tb.innerHTML = `<tr><td colspan="8"><div class="msg bad show">${
      esc(e.message)}</div></td></tr>`;
  }
}

/* Logs & Server Monitor mein dikhne wale background jobs ko stop karo */
async function stopLogJob(jobId, kind) {
  if (!confirm(kind + ' ko stop kar dein?')) return;
  try {
    const r = await api('/api/jobs/stop/' + encodeURIComponent(jobId), {
      method: 'POST',
      headers: {'Content-Type': 'application/json'}});
    toast(r.ok ? ('Job stop kiya - ' + kind)
      : (r.error || 'Could not stop job'), r.ok ? 'ok' : 'bad');
    if (r.ok) await loadLogs();
  } catch (e) {
    toast('Stop failed - ' + e.message, 'bad');
  }
}

function qPolling(on) {
  if (Q_TIMER) { clearInterval(Q_TIMER); Q_TIMER = null; }
  if (on) Q_TIMER = setInterval(loadQueues, 5000);
}

async function loadHealth() {
  const box = $('#healthBox');
  box.innerHTML = '<div class="pad">Checking the relay…</div>';
  // ⚠️ nginx 60s par kaat deta hai - client side par bhi timeout rakho
  // taaki screen "Loading..." par atke na rahe.
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 25000);
  try {
    const r = await fetch('/api/status', { signal: ctl.signal });
    const d = await r.json();
    if (!d.secret) {
      box.innerHTML = `<div class="pad"><div class="msg bad show">
        ${esc(d.error || 'EKART_RELAY_SECRET is not configured')}</div>
        <div class="h-sub" style="margin-top:8px">
        ${esc(d.hint || '')}</div></div>`;
      return;
    }
    let h = '<div class="pad">';
    // ── relay servers ──
    h += '<div class="h-row"><div><div class="h-name">Relay servers</div>' +
      '<div class="h-sub">active: ' + esc(d.active || 'none') +
      (d.secs != null ? ' · checked in ' + esc(d.secs) + 's' : '') +
      '</div></div></div>';
    (d.relays || []).forEach(rel => {
      h += `<div class="h-row">
        <div><div class="h-name">${esc(rel.host || rel.url)}</div>
          <div class="h-sub">${esc(rel.role || '')} · ${esc(rel.url)}</div>
          ${rel.error ? `<div class="h-sub" style="color:var(--bad)">${esc(rel.error)}</div>` : ''}
        </div>
        <div style="text-align:right">
          <span class="chip ${rel.ok ? 'ok' : 'bad'}">${rel.ok ? 'up' : 'down'}</span>
        </div></div>`;
    });
    if (!d.ok) {
      h += `<div class="msg bad show">${esc(d.error || 'No relay answered')}</div>`;
    }
    // ── devices (VPN laptop) ──
    const PREFERRED_HOST = 'DESKTOP-3631OUD';
    let vpnDown = false;
    let vpnDownHosts = [];
    let staleHost = '';
    (d.devices || []).forEach(v => {
      const note = String(v.vpn || '');
      const off = note.toLowerCase().indexOf('vpn off') >= 0;
      if (off) {
        vpnDownHosts.push(v.host || '?');
        // sirf preferred laptop ka tunnel OFF hona hi search rokta hai
        if (String(v.host || '').toUpperCase() === PREFERRED_HOST) vpnDown = true;
      }
      const ok = !off && v.age_min != null && v.age_min < 8;
      if (!off && !ok) staleHost = v.host || '';
      h += `<div class="h-row">
        <div><div class="h-name">${esc(v.host || '?')}</div>
          <div class="h-sub" ${off ? 'style="color:var(--bad)"' : ''}>${esc(note)}</div></div>
        <div style="text-align:right">
          <span class="chip ${ok ? 'ok' : 'bad'}">${off ? 'vpn down' : (ok ? 'online' : 'stale')}</span>
          <div class="h-sub">${v.age_min != null ? v.age_min + ' min ago' : ''}
            · ${esc(v.version || '')}</div>
        </div></div>`;
    });
    if (!(d.devices || []).length) {
      vpnDown = true;
      h += '<div class="h-row"><div class="h-name">VPN laptop</div>' +
        '<div><span class="chip bad">no heartbeat</span></div></div>';
    }
    if (vpnDown) {
      h += `<div class="msg bad show">
        The VPN laptop is not connected to Accops. Open Accops HySecure on
        the main worker laptop and log in (a "Login into HySecure" or "Idle timeout"
        dialog is waiting). Searches cannot reach TMS until the tunnel is up.
      </div>`;
    } else if (vpnDownHosts.length) {
      h += `<div class="msg warn show">
        The VPN tunnel is down on ${esc(vpnDownHosts.join(', '))} (the backup
        laptop). The main worker laptop is still used for the TMS
        traffic.
      </div>`;
    }
    if (staleHost) {
      h += `<div class="msg bad show">
        The VPN laptop worker (${esc(staleHost)}) is offline - it has not sent
        a heartbeat for a while. Switch that laptop on and make sure the
        worker is running. Bulk jobs (import, contact fill, pull) pause
        automatically and continue when it is back.
      </div>`;
    }
    if (d.counts && d.counts.length) {
      h += '<div class="h-row"><div class="h-name">Relay queue</div><div>' +
        (d.counts || []).map(c =>
          `<span class="chip ${c.status === 'PENDING' ? 'warn' : ''}">
           ${esc(c.status)}: ${c.c}</span>`).join(' ') + '</div></div>';
    }
    h += '</div>';
    box.innerHTML = h;
  } catch (e) {
    const msg = (e && e.name === 'AbortError')
      ? 'The relay health check timed out after 25 seconds. The relay ' +
        'server or the VPN laptop is not answering.'
      : (e && e.message) || 'health check failed';
    box.innerHTML = `<div class="pad"><div class="msg bad show">${esc(msg)}</div></div>`;
  } finally {
    clearTimeout(timer);
  }
}

/* ── LOGS / SERVER MONITOR ─────────────────────────────────────────────── */
let LOG_TIMER = null;

function _logBytes(n) {
  n = Number(n || 0);
  if (!n) return '0 B';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (i ? n.toFixed(1) : Math.round(n)) + ' ' + u[i];
}

function _logDur(s) {
  s = Math.max(0, Math.round(Number(s || 0)));
  if (s < 60) return s + 's';
  const m = Math.floor(s / 60), h = Math.floor(m / 60);
  if (h) return h + 'h ' + (m % 60) + 'm';
  return m + 'm ' + (s % 60) + 's';
}

function _logBar(pct, cls) {
  pct = Math.max(0, Math.min(100, Math.round(pct || 0)));
  return '<div style="height:6px;background:var(--line);border-radius:4px;' +
    'overflow:hidden;margin-top:5px"><div style="height:100%;width:' + pct +
    '%;background:var(--' + (cls || 'acc') + ')"></div></div>';
}

async function loadLogs() {
  const kpis = $('#logKpis');
  if (kpis && !kpis.innerHTML.trim()) {
    kpis.innerHTML = '<div class="kpi"><div class="kpi-label">Loading…' +
      '</div><div class="kpi-val">—</div></div>';
  }
  let d;
  try {
    d = await api('/api/logs?limit=80');
  } catch (e) {
    if (kpis) kpis.innerHTML = '<div class="kpi bad"><div class="kpi-label">' +
      'Logs</div><div class="kpi-val" style="font-size:15px">' +
      esc((e && e.message) || 'fail') + '</div></div>';
    return;
  }
  if (!d || !d.ok) return;
  const s = d.server || {};
  const perMin = s.per_min || [];
  const lastMin = perMin.length ? perMin[perMin.length - 1] : null;
  const reqNow = lastMin ? lastMin.n : 0;
  const busyCls = s.busy === 'busy' ? 'bad' : (s.busy === 'warm' ? 'warn' : 'ok');
  const memPct = s.mem_pct || 0;
  const memCls = memPct > 90 ? 'bad' : (memPct > 75 ? 'warn' : 'ok');
  const loadCls = (s.load_pct || 0) > 80 ? 'bad' :
    ((s.load_pct || 0) > 40 ? 'warn' : 'ok');

  if (kpis) {
    kpis.innerHTML = [
      ['Server', (s.busy || 'idle').toUpperCase(),
        'load ' + (s.load1 || 0) + ' · ' + (s.cpus || 1) + ' core',
        busyCls],
      ['Memory used', (memPct || 0) + '%',
        _logBytes(s.mem_avail) + ' free of ' + _logBytes(s.mem_total),
        memCls],
      ['Requests / min', String(reqNow),
        (s.inflight || 0) + ' running now · ' +
        (s.req_total || 0) + ' in last ' + (perMin.length || 0) + ' min',
        'info'],
      ['App uptime', _logDur(s.uptime),
        'pid ' + (s.pid || '-') + ' · ' + (s.threads || 0) + ' threads',
        'purple'],
      ['Database', _logBytes((d.data || {}).db_bytes),
        ((d.data || {}).total || 0).toLocaleString('en-IN') + ' shipments · v' +
        ((d.data || {}).data_version || 0),
        'ok'],
      ['Errors (last ' + (perMin.length || 0) + ' min)',
        String(s.err_total || 0), 'HTTP 5xx count', (s.err_total > 0) ? 'bad' : 'ok'],
    ].map(x => '<div class="kpi ' + x[3] + '"><div class="kpi-label">' +
      esc(x[0]) + '</div><div class="kpi-val">' + esc(x[1]) +
      '</div><div class="kpi-sub">' + esc(x[2]) + '</div></div>').join('');
  }

  // ── load card ──
  const loadBox = $('#logLoad');
  if (loadBox) {
    let h = '<div style="display:grid;gap:12px;grid-template-columns:' +
      'repeat(auto-fit,minmax(190px,1fr))">';
    h += '<div><div class="hint">CPU load (1 / 5 / 15 min)</div>' +
      '<div class="kpi-val" style="font-size:19px">' +
      (s.load1 || 0) + ' <span class="dim" style="font-size:13px">/ ' +
      (s.load5 || 0) + ' / ' + (s.load15 || 0) + '</span></div>' +
      _logBar(s.load_pct || 0, loadCls === 'ok' ? 'ok' : loadCls) + '</div>';
    h += '<div><div class="hint">Memory</div><div class="kpi-val" ' +
      'style="font-size:19px">' + (memPct || 0) + '%</div>' +
      _logBar(memPct, memCls === 'ok' ? 'ok' : memCls) + '</div>';
    h += '<div><div class="hint">Disk</div><div class="kpi-val" ' +
      'style="font-size:19px">' + (s.disk_pct || 0) + '%</div>' +
      _logBar(s.disk_pct || 0, (s.disk_pct > 90) ? 'bad' : 'info') + '</div>';
    h += '<div><div class="hint">Process RAM</div><div class="kpi-val" ' +
      'style="font-size:19px">' + _logBytes(s.rss) + '</div></div>';
    h += '</div>';
    // requests per minute sparkline
    if (perMin.length) {
      const maxN = Math.max(1, ...perMin.map(m => m.n || 0));
      h += '<div class="hint" style="margin:14px 0 6px">Requests per minute ' +
        '(last ' + perMin.length + ' min)</div><div style="display:flex;' +
        'align-items:flex-end;gap:3px;height:54px">';
      perMin.forEach(m => {
        const hpx = Math.max(3, Math.round(48 * (m.n || 0) / maxN));
        h += '<div title="' + esc(m.minute) + ': ' + (m.n || 0) +
          ' request(s), avg ' + (m.avg_ms || 0) + 'ms" style="flex:1;' +
          'background:var(--' + ((m.err ? 'bad' : 'info')) + ');height:' +
          hpx + 'px;border-radius:3px 3px 0 0"></div>';
      });
      h += '</div><div class="hint" style="margin-top:4px">' +
        esc(perMin[0].minute) + ' → ' + esc(perMin[perMin.length - 1].minute) +
        '</div>';
    }
    loadBox.innerHTML = h;
  }

  // ── what is running now ──
  const runBox = $('#logRunning');
  const runHint = $('#logRunningHint');
  if (runBox) {
    let h = '';
    const jobs = d.jobs || [];
    const inflight = s.inflight_list || [];
    if (runHint) runHint.textContent = jobs.length + ' job(s) · ' +
      inflight.length + ' request(s) in flight';
    if (jobs.length) {
      h += '<div class="hint" style="margin-bottom:6px">Background jobs</div>';
      jobs.forEach(j => {
        h += '<div class="h-row"><div><div class="h-name">' +
          esc(j.kind || 'job') + '</div><div class="h-sub">' +
          esc(j.message || '') + (j.total ? ' · ' + (j.done || 0) + '/' +
            j.total : '') + '</div></div><div style="text-align:right">' +
          '<span class="chip warn">running</span><div class="h-sub">' +
          _logDur((Date.now() / 1000) - (j.started || 0)) + '</div>' +
          (j.kind ? '<button class="btn ghost sm" data-logjob-stop="' +
          esc(j.id) + '" data-logjob-kind="' + esc(j.kind) +
          '" style="margin-top:6px">Stop</button>' : '') +
          '</div></div>';
      });
    } else {
      h += '<div class="hint" style="margin-bottom:6px">Background jobs: ' +
        'koi nahi chal raha</div>';
    }
    if (inflight.length) {
      h += '<div class="hint" style="margin:10px 0 6px">Web requests in flight' +
        '</div>';
      inflight.forEach(r => {
        h += '<div class="h-row"><div><div class="h-name mono">' +
          esc(r.path || '') + '</div></div><div style="text-align:right">' +
          '<span class="chip info">' + esc(r.method || '') + '</span>' +
          '<div class="h-sub">' + (r.for || 0) + 's</div></div></div>';
      });
    }
    const qs = d.queues || [];
    if (qs.length) {
      h += '<div class="hint" style="margin:10px 0 6px">Queues</div>';
      qs.forEach(q => {
        const on = !!q.running;
        const stt = q.status || 'idle';
        const ph = (q.phase && q.phase !== stt) ? ' · ' + esc(q.phase) : '';
        h += '<div class="h-row"><div><div class="h-name">' +
          esc(q.label || q.kind || '') + '</div><div class="h-sub">' +
          esc(stt) + ph +
          (q.total ? ' · ' + (q.done || 0) + '/' + q.total : '') +
          (q.error ? ' · ' + esc(q.error) : '') + '</div></div>' +
          '<div style="text-align:right"><span class="chip ' +
          (on ? 'warn' : (stt === 'done' ? 'ok' : '')) + '">' +
          (on ? 'running' : stt) +
          '</span></div></div>';
      });
    }
    if (!h) h = '<div class="hint">Abhi koi job ya request chal nahi raha ' +
      '- server idle hai.</div>';
    runBox.innerHTML = h;
  }

  // ── data + relay status ──
  const dataBox = $('#logData');
  if (dataBox) {
    const dt = d.data || {};
    let h = '<div class="h-row"><div><div class="h-name">Data</div>' +
      '<div class="h-sub">' + (dt.total || 0).toLocaleString('en-IN') +
      ' shipments · ' + (dt.unique_bags || 0).toLocaleString('en-IN') +
      ' bags · version ' + (dt.data_version || 0) + '</div></div>' +
      '<div style="text-align:right"><span class="chip">' +
      esc(dt.generated || '-') + '</span></div></div>';
    (d.relays || []).forEach(rel => {
      h += '<div class="h-row"><div><div class="h-name">' +
        esc(rel.host || '') + '</div><div class="h-sub">' + esc(rel.role || '') +
        (rel.dead ? ' · dead ' + (rel.dead_for || 0) + 's' : '') + '</div></div>' +
        '<div style="text-align:right"><span class="chip ' +
        (rel.dead ? 'bad' : 'ok') + '">' + (rel.dead ? 'dead' : 'alive') +
        '</span></div></div>';
    });
    const evs = d.events || [];
    const lastData = evs.filter(e => e.kind === 'data')[0];
    if (lastData) {
      h += '<div class="h-row"><div><div class="h-name">Last data arrival</div>' +
        '<div class="h-sub">' + esc(lastData.msg) + '</div></div>' +
        '<div style="text-align:right"><span class="chip info">' +
        esc(lastData.time || '') + '</span></div></div>';
    }
    dataBox.innerHTML = h;
  }

  // ── relay traffic table ──
  const rt = $('#logRelayTbl');
  if (rt) {
    const rows = (d.relay_calls || []).map(c => '<tr><td>' +
      esc(c.time || '') + '</td><td class="mono">' + esc(c.host || '') +
      '</td><td>' + esc(c.action || '-') + '</td><td class="num">' +
      (c.ms || 0) + '</td><td class="' + (c.ok ? '' : 'dim') + '">' +
      (c.ok ? 'ok' : esc(c.err || 'fail')) + '</td></tr>').join('');
    rt.querySelector('tbody').innerHTML = rows ||
      '<tr><td colspan="5" class="dim">Abhi koi relay call nahi hui</td></tr>';
  }

  // ── web requests table ──
  const qt = $('#logReqTbl');
  if (qt) {
    const rows = (d.requests || []).map(r => '<tr><td>' + esc(r.time || '') +
      '</td><td>' + esc(r.method || '') + '</td><td class="mono">' +
      esc(r.path || '') + '</td><td class="num">' + (r.status || '') +
      '</td><td class="num">' + (r.ms || 0) + '</td></tr>').join('');
    qt.querySelector('tbody').innerHTML = rows ||
      '<tr><td colspan="5" class="dim">Abhi koi request nahi</td></tr>';
  }

  // ── events table ──
  const et = $('#logEvtTbl');
  if (et) {
    const rows = (d.events || []).map(e => '<tr><td>' + esc(e.time || '') +
      '</td><td>' + esc(e.kind || '') + '</td><td>' + esc(e.msg || '') +
      '</td></tr>').join('');
    et.querySelector('tbody').innerHTML = rows ||
      '<tr><td colspan="3" class="dim">Abhi koi event nahi</td></tr>';
  }

  // Logs page job stop buttons
  const rb = $('#logRunning');
  if (rb) {
    rb.querySelectorAll('[data-logjob-stop]').forEach(b => {
      b.onclick = async () => {
        await stopLogJob(b.dataset.logjobStop, b.dataset.logjobKind);
      };
    });
  }
}

/* ── BULK BAGS SPEED CONTROL ── */
async function loadBulkSpeed() {
  try {
    const r = await api('/api/bulk-bags/speed');
    if (!r.ok) { $('#bulkSpeedMsg').textContent = 'Load fail: ' + r.error; return; }
    const s = r.settings || {};
    $('#bulkSpeedChunk').value = s.chunk || '';
    $('#bulkSpeedChunkVal').textContent = s.chunk || '—';
    $('#bulkSpeedParallel').value = s.parallel || '';
    $('#bulkSpeedParallelVal').textContent = s.parallel || '—';
    $('#bulkSpeedMaxTries').value = s.max_tries || '';
    $('#bulkSpeedMaxTriesVal').textContent = s.max_tries || '—';
    $('#bulkSpeedWorkers').value = s.workers || '';
    $('#bulkSpeedWorkersVal').textContent = s.workers || '—';
    $('#bulkSpeedDetailBatch').value = s.detail_batch || '';
    $('#bulkSpeedDetailBatchVal').textContent = s.detail_batch || '—';
    $('#bulkSpeedDetailWave').value = s.detail_wave || '';
    $('#bulkSpeedDetailWaveVal').textContent = s.detail_wave || '—';
    $('#bulkSpeedMsg').textContent = '';
    // Disk file vs memory comparison
    const fc = s.file_cfg || {};
    if (fc._read_error) {
      $('#bulkSpeedMsg').textContent = 'Config file read error: ' + fc._read_error;
      $('#bulkSpeedMsg').className = 'msg bad show';
    } else if (Object.keys(fc).length > 0) {
      const keys = Object.keys(fc);
      const mismatched = keys.filter(k => String(fc[k]) !== String(s[k]));
      if (mismatched.length) {
        $('#bulkSpeedMsg').textContent = '⚠ Disk↔Memory mismatch: ' +
          mismatched.map(k => k + '=' + fc[k]).join(', ');
        $('#bulkSpeedMsg').className = 'msg warn show';
      }
    }
  } catch (e) {
    $('#bulkSpeedMsg').textContent = 'Load fail: ' + e.message;
  }
}

async function saveBulkSpeed() {
  const btn = $('#bulkSpeedSave');
  const old = btn.textContent;
  btn.disabled = true; btn.textContent = 'Saving…';
  const body = {};
  const map = {
    chunk: 'bulkSpeedChunk', parallel: 'bulkSpeedParallel',
    max_tries: 'bulkSpeedMaxTries', workers: 'bulkSpeedWorkers',
    detail_batch: 'bulkSpeedDetailBatch', detail_wave: 'bulkSpeedDetailWave'};
  for (const [key, id] of Object.entries(map)) {
    const v = $(id).value;
    if (v && v.trim()) body[key] = parseInt(v);
  }
  try {
    const r = await api('/api/bulk-bags/speed', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body)});
    if (!r.ok) {
      const verify = r.verify || {};
      const detail = Object.entries(verify || {}).map(([k, v]) =>
        k + ': wrote=' + v.wrote + ' file=' + v.file_has).join(', ');
      const tb = r.traceback ? ' | Server traceback: ' + r.traceback.join(' | ') : '';
      const fullErr = (r.error || 'fail') + (detail ? ' | ' + detail : '') + tb;
      throw new Error(fullErr);
    }
    $('#bulkSpeedMsg').textContent = '✅ Saved: ' + JSON.stringify(r.saved || body)
      + ' | file: ' + (r.file || '?');
    $('#bulkSpeedMsg').className = 'msg ok show';
    console.log('[SPEED] Save response:', r);
    await loadBulkSpeed();
  } catch (e) {
    console.error('[SPEED] Save error:', e);
    const msg = $('#bulkSpeedMsg');
    msg.textContent = '❌ Save FAILED: ' + e.message;
    msg.className = 'msg bad show';
    msg.style.fontSize = '16px';
    msg.style.padding = '15px';
    msg.style.margin = '15px 0';
    msg.style.border = '2px solid #d00';
    msg.style.background = '#ffe6e6';
    // Also show as toast for visibility
    if (typeof toast === 'function') toast('❌ Speed save FAILED: ' + e.message, 'bad');
    // Show alert for critical errors so user can't miss it
    if (e.message.includes('403') || e.message.includes('admin')) {
      alert('Save failed: You are not logged in as admin. Please log in as admin first.');
    } else if (e.message.includes('verification')) {
      alert('Save failed: File write verification failed. Check server logs.');
    } else {
      alert('Save failed: ' + e.message);
    }
  } finally {
    btn.disabled = false; btn.textContent = old;
    setTimeout(() => { $('#bulkSpeedMsg').textContent = ''; msg.style = ''; }, 15000);
  }
}

function logAutoToggle(on) {
  if (LOG_TIMER) { clearInterval(LOG_TIMER); LOG_TIMER = null; }
  if (on) LOG_TIMER = setInterval(() => {
    if (S.view === 'logs') loadLogs();
  }, 3000);
}

/* ── AUTOMATIC ADVANCE FILTER ── */
let ADV_RUN = '';
let ADV_JOB = '';
let ADV_TIMER = null;

function advChip(on, label) {
  return `<span class="chip ${on ? 'ok' : 'gray'}">${esc(label)}</span>`;
}

/* ── CREATE USER (Routes & Areas card 4) ──────────────────────────────── */
/* Do alag apps hain: TeleCaller App (calls + call confirmation) aur
   Delivery Boy App (delivery). Profile ka role decide karta hai kaunsa
   app use hoga. Mobile number hi login ID hai. */
const APP_FOR_ROLE = {
  tc: 'TeleCaller App',
  dp: 'Delivery Boy App',
  both: 'Both apps',
};

/* Team map - mobile -> {has_account, role, name} (Routes card 1 + card 4) */
let CU_TEAM = {};
let CU_LAST = null;

function roleLabel(role) {
  if (role === 'tc') return 'Telecaller';
  if (role === 'dp') return 'Delivery boy';
  if (role === 'both') return 'Both';
  return role || '—';
}

async function loadCreateUsers() {
  const tb = $('#cuTbl tbody');
  if (!tb) return;
  tb.innerHTML = '<tr><td colspan="7" class="dim pad">Loading…</td></tr>';
  try {
    const r = await api('/api/app/users');
    renderCreateUsers(r);
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="7" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

function renderCreateUsers(r) {
  const tb = $('#cuTbl tbody');
  if (!tb) return;
  const team = r.team || [];
  const sum = r.summary || {};
  CU_LAST = r;
  CU_TEAM = {};
  team.forEach(t => { CU_TEAM[t.mobile] = t; });
  // Routes card 1 ki table me bhi "app login" chip update karo
  if (ROUTES_LAST) renderTeamMembers(ROUTES_LAST);
  lsClientPager('createusers', team, (page) => {
  tb.innerHTML = page.map(t => {
    const app = APP_FOR_ROLE[t.role] || '—';
    const on = t.member_active !== false;
    return `<tr>
      <td>${esc(t.name || '—')}</td>
      <td class="mono dim">${esc(t.mobile || '—')}</td>
      <td>${esc(roleLabel(t.role))}</td>
      <td><span class="chip purple">${esc(app)}</span></td>
      <td>${t.has_account
        ? (t.account_active === false
          ? '<span class="chip gray">inactive</span>'
          : '<span class="chip green">connected</span>')
        : '<span class="chip gray">not created</span>'}</td>
      <td>${on ? '<span class="chip ok">active</span>'
               : '<span class="chip gray">inactive</span>'}</td>
      <td class="dim">${esc(t.last_seen || '—')}</td>
      <td><button class="btn sm ${t.has_account ? 'ghost' : 'primary'}"
        data-cu="${esc(t.mobile || '')}"
        data-name="${esc(t.name || '')}"
        data-role="${esc(t.role || 'tc')}">
        ${t.has_account ? 'Reset password' : 'Create'}</button>
        <button class="btn sm ghost" data-cu-active="${esc(t.mobile || '')}"
          data-on="${on ? '1' : '0'}">${on ? 'Make inactive' : 'Make active'}</button>
        ${t.has_account ? `<button class="btn sm ghost" data-cu-del="${
          esc(t.mobile || '')}">Remove</button>` : ''}</td>
    </tr>`;
  }).join('') ||
    '<tr><td colspan="8" class="dim pad">Nobody in the team list yet</td></tr>';
  });
  const info = $('#cuMsg');
  if (info && info.dataset.counted !== '1') {
    info.className = 'msg';
    info.textContent = `${sum.accounts || 0} profile(s) created · ` +
      `${sum.without_account || 0} team member(s) still without a profile`;
    info.dataset.counted = '1';
  }
  $$('#cuTbl button[data-cu]').forEach(b => b.onclick = () => {
    $('#cuName').value = b.dataset.name || '';
    $('#cuMobile').value = b.dataset.mobile || '';
    $('#cuRole').value = b.dataset.role || 'tc';
    $('#cuPass').value = '';
    const msg = $('#cuMsg');
    msg.className = 'msg';
    msg.textContent = b.dataset.mobile
      ? 'Enter a new password and press Create user.'
      : '';
    $('#cuPass').focus();
  });
  $$('#cuTbl button[data-cu-active]').forEach(b => b.onclick = async () => {
    const on = b.dataset.on === '1';
    try {
      const rr = await api('/api/team/active', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({mobile: b.dataset.cuActive, active: !on})
      });
      if (!rr.ok) { toast(rr.error || 'Fail', 'bad'); return; }
      toast(on ? 'Person made inactive' : 'Person made active', 'ok');
      loadCreateUsers();
      loadRoutes();
    } catch (e) { toast('Fail: ' + e.message, 'bad'); }
  });
  $$('#cuTbl button[data-cu-del]').forEach(b => b.onclick = async () => {
    if (!confirm('Remove the app profile of ' + b.dataset.cuDel +
      '? The person will not be able to sign in any more.')) return;
    try {
      await api('/api/app/users/' + encodeURIComponent(b.dataset.cuDel),
        { method: 'DELETE' });
      toast('Profile removed', 'ok');
      loadCreateUsers();
    } catch (e) { toast('Fail: ' + e.message, 'bad'); }
  });
}

async function createUserProfile() {
  const msg = $('#cuMsg');
  const name = ($('#cuName') || {}).value || '';
  const mobile = (($('#cuMobile') || {}).value || '').trim();
  const pass = (($('#cuPass') || {}).value || '').trim();
  const role = ($('#cuRole') || {}).value || 'tc';
  if (!name.trim()) { msg.className = 'msg bad show';
    msg.textContent = 'Enter the full name'; return; }
  if (!/^\d{10}$/.test(mobile)) { msg.className = 'msg bad show';
    msg.textContent = 'Enter a valid 10-digit mobile number'; return; }
  if (pass.length < 4) { msg.className = 'msg bad show';
    msg.textContent = 'Password must be at least 4 characters'; return; }
  try {
    const r = await api('/api/app/users', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: name.trim(), mobile, password: pass, role }),
    });
    if (!r.ok) { msg.className = 'msg bad show';
      msg.textContent = r.error || 'Could not create the profile'; return; }
    msg.className = 'msg ok show';
    msg.textContent = (r.created ? 'Profile created. ' : 'Password updated. ') +
      `Share the mobile number and password — the person signs in to the ` +
      `${APP_FOR_ROLE[role] || 'app'}.`;
    $('#cuName').value = '';
    $('#cuPass').value = '';
    loadCreateUsers();
  } catch (e) {
    msg.className = 'msg bad show';
    msg.textContent = e.message;
  }
}

async function loadAdvance() {
  const tb = $('#advTbl tbody');
  tb.innerHTML = '<tr><td colspan="11" class="dim pad">Loading…</td></tr>';
  advRestoreAuto();
  try {
    const r = await api('/api/advance');
    const a = r.advance || {};
    const cfg = a.config || {};
    ADV_RUN = a.latest || '';
    // ── settings form ──
    const pxEl = $('#advPrefixes');
    if (pxEl && document.activeElement !== pxEl) {
      pxEl.value = (cfg.exclude_prefixes || []).join(', ');
    }
    const setChk = (id, v) => {
      const el = $(id);
      if (el && document.activeElement !== el) el.checked = !!v;
    };
    setChk('#advUsePin', cfg.use_pincode_filter);
    setChk('#advAutoDp', cfg.auto_dp);
    setChk('#advBrTc', cfg.bridge_tc);
    setChk('#advBrDp', cfg.bridge_dp);
    setChk('#advSingle', cfg.single_search);

    // ── KPIs ──
    const run = a.latest_run || {};
    const kp = [
      ['Working data', run.working_count || 0, 'pincode-wise rows', 'info'],
      ['Tracking IDs', run.tracking_ids || 0, 'from the bag IDs', ''],
      ['Excluded', run.excluded || 0, 'prefix rule applied', 'warn'],
      ['Assigned', run.assigned || 0, 'delivery boys (auto)', 'ok'],
      ['Bridge TC / DP', (run.bridge_tc || 0) + ' / ' + (run.bridge_dp || 0),
        'bridge numbers', 'purple'],
    ];
    $('#advKpis').innerHTML = kp.map(c => `
      <div class="kpi ${c[3]}">
        <div class="kpi-label">${esc(c[0])}</div>
        <div class="kpi-val">${esc(c[1])}</div>
        <div class="kpi-sub">${esc(c[2])}</div>
      </div>`).join('');
    const ba = $('#badgeAdv');
    if (ba) ba.textContent = run.working_count || 0;

    // serve pincodes = delivery boy areas ka union
    const serve = a.serve_pincodes || [];
    const serveInfo = $('#advServeInfo');
    if (serveInfo) {
      serveInfo.textContent = serve.length
        ? ` Serving ${serve.length} pincode(s): ` + serve.slice(0, 14).join(', ') +
          (serve.length > 14 ? '…' : '')
        : ' No route has pincodes yet — add them in “Routes & Areas”.';
    }

    $('#advSub').textContent = run.status
      ? `Run ${ADV_RUN} · ${run.status} · ${run.step || ''} ` +
        `(${run.created || ''})`
      : 'Bag IDs in, pincode-wise working data out — bulk search, ' +
        'assignment and bridge numbers in one run.';

    // ── bridge table ──
    const br = a.bridges || {};
    const brRows = [];
    ['tc', 'dp'].forEach(side => {
      (br[side] || []).forEach(x => brRows.push(
        `<tr><td>${side === 'tc' ? 'Telecaller' : 'Delivery boy'}</td>` +
        `<td>${esc(x.name || '—')}</td>` +
        `<td class="mono dim">${esc(x.mobile || '—')}</td>` +
        `<td class="mono">${esc(x.bridge || '—')}</td>` +
        `<td class="mono dim">${esc(x.pin || '—')}</td>` +
        `<td class="dim">${esc(x.at || '—')}</td></tr>`));
    });
    $('#advBrTbl tbody').innerHTML = brRows.join('') ||
      '<tr><td colspan="6" class="dim pad">No bridge numbers yet</td></tr>';

    // ── run history ──
    $('#advRunTbl tbody').innerHTML = (a.runs || []).map(x => `<tr>
      <td class="mono"><a href="#" data-adv-run="${esc(x.id)}">${esc(x.id)}</a></td>
      <td class="dim">${esc(x.created || '—')}</td>
      <td>${advChip(x.status === 'done', x.status || '—')}</td>
      <td class="num">${x.bags || 0}</td>
      <td class="num">${x.tracking_ids || 0}</td>
      <td class="num">${x.excluded || 0}</td>
      <td class="num">${x.found || 0}</td>
      <td class="num">${x.working || 0}</td>
      <td class="num">${x.assigned || 0}</td>
    </tr>`).join('') || '<tr><td colspan="9" class="dim pad">No runs yet</td></tr>';
    $$('#advRunTbl a[data-adv-run]').forEach(a2 => a2.onclick = e => {
      e.preventDefault();
      ADV_RUN = a2.dataset.advRun;
      loadAdvanceRows();
    });

    await loadAdvanceRows();
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="11" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

async function loadAdvanceRows() {
  const tb = $('#advTbl tbody');
  if (!ADV_RUN) {
    tb.innerHTML = '<tr><td colspan="12" class="dim pad">No run yet — ' +
      'paste bag IDs and press Run</td></tr>';
    return;
  }
  try {
    const q = (($('#advSearch') || {}).value || '').trim();
    const pin = (($('#advPinPick') || {}).value || '').trim();
    const url = '/api/advance/rows-page?run_id=' + encodeURIComponent(ADV_RUN) +
      '&' + lsParams('advrows', {q: q, pincode: pin});
    const r = await api(url);
    const rows = r.rows || [];
    tb.innerHTML = rows.map(x => `<tr>
      <td class="sel"><input type="checkbox" class="ls-row" data-lskey="advrows"
        data-sid="${esc(x.shipment_id)}"></td>
      <td class="mono">${esc(x.shipment_id)}</td>
      <td>${esc(x.pincode || '—')}</td>
      <td>${esc(x.customer_name || '—')}</td>
      <td class="wrap">${esc(x.item || '—')}</td>
      <td class="num">${esc(x.cod || 0)}</td>
      <td>${esc(x.hub || '—')}</td>
      <td>${esc(x.dp_name || '—')}</td>
      <td>${esc(x.tc_name || '—')}</td>
      <td class="mono">${esc(x.bridge_tc || '—')}</td>
      <td class="mono">${esc(x.bridge_dp || '—')}</td>
      <td>${esc(x.status || '—')}</td>
    </tr>`).join('') ||
      '<tr><td colspan="12" class="dim pad">No rows for this run</td></tr>';
    lsSetIds('advrows', rows.map(x => x.shipment_id));
    lsWireChecks('advrows');
    lsPager('advrows', r);
    $('#advSub').textContent =
      `Run ${ADV_RUN} · ${Number(r.working_count || r.total || 0)
        .toLocaleString('en-IN')} working row(s)`;

    // pincode dropdown
    const pc = await api('/api/advance/pincodes?run_id=' +
      encodeURIComponent(ADV_RUN));
    const pick = $('#advPinPick');
    if (pick) {
      const cur = pick.value;
      pick.innerHTML = '<option value="">— All pincodes —</option>' +
        (pc.pincodes || []).map(p =>
          `<option value="${esc(p.pincode)}">${esc(p.pincode)} (${p.count})` +
          ` · ${esc(p.dp || 'no DP')}</option>`).join('');
      if (cur) pick.value = cur;
    }
    const csv = $('#advCsv');
    if (csv) csv.href = '/api/advance/export.csv?run_id=' +
      encodeURIComponent(ADV_RUN);
    const asset = $('#advAsset');
    if (asset) asset.href = '/api/advance/asset/' + encodeURIComponent(ADV_RUN);
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="12" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

/* ── DELIVERY ROUTES (areas · pincodes · hubs · delivery boys) ── */
let ROUTE_AREAS = [];
let ROUTES_LAST = null;

function renderAreas() {
  const list = $('#rtAreaList');
  if (!list) return;
  if (!ROUTE_AREAS.length) {
    list.innerHTML = '<li class="dim pad">No delivery boy yet — add one above</li>';
    return;
  }
  list.innerHTML = ROUTE_AREAS.map((a, i) => `<li class="dpa-item" draggable="true"
      data-mobile="${esc(a.mobile || '')}">
    <div class="dpa-head">
      <span class="dpa-grip" title="Drag to reorder">&#8942;&#8942;</span>
      <span class="dpa-route">${i + 1}</span>
      <input class="dpa-name sel" value="${esc(a.name || '')}"
             placeholder="Route name">
      <span class="mono dim dpa-mob">${esc(a.mobile || '')}</span>
      <label class="chk"><input type="checkbox" class="dpa-active"
        ${a.active ? 'checked' : ''}> Active</label>
      <span class="hint dpa-count">${a.pincode_count || 0} pincode(s)</span>
      <button class="btn ghost sm dpa-del" type="button">Remove</button>
    </div>
    <textarea class="dpa-pins ta" rows="2"
      placeholder="Pincodes, comma separated">${esc((a.pincodes || []).join(', '))}</textarea>
  </li>`).join('');
  wireAreaEvents();
}

function wireAreaEvents() {
  const list = $('#rtAreaList');
  if (!list) return;
  let dragFrom = -1;
  $$('#rtAreaList .dpa-item').forEach((it, idx) => {
    it.ondragstart = ev => {
      dragFrom = idx;
      it.classList.add('dragging');
      try { ev.dataTransfer.effectAllowed = 'move'; } catch (e) {}
    };
    it.ondragend = () => {
      it.classList.remove('dragging');
      $$('#rtAreaList .dpa-item').forEach(x => x.classList.remove('over'));
    };
    it.ondragover = ev => {
      ev.preventDefault();
      it.classList.add('over');
    };
    it.ondragleave = () => it.classList.remove('over');
    it.ondrop = ev => {
      ev.preventDefault();
      it.classList.remove('over');
      const to = idx;
      if (dragFrom < 0 || dragFrom === to) return;
      const moved = ROUTE_AREAS.splice(dragFrom, 1)[0];
      ROUTE_AREAS.splice(to, 0, moved);
      dragFrom = -1;
      renderAreas();
    };
    const pins = it.querySelector('.dpa-pins');
    if (pins) {
      pins.oninput = () => {
        const c = it.querySelector('.dpa-count');
        const n = pins.value.split(/[\s,;]+/).filter(Boolean).length;
        if (c) c.textContent = n + ' pincode(s)';
      };
    }
    const del = it.querySelector('.dpa-del');
    if (del) del.onclick = async () => {
      if (!confirm('Remove this delivery boy route? His leads go to the ' +
        'next delivery boy in the route order.')) return;
      try {
        await api('/api/routes/dp/' + encodeURIComponent(it.dataset.mobile),
          { method: 'DELETE' });
        toast('Delivery boy removed', 'ok');
        loadRoutes();
      } catch (e) { toast('Fail: ' + e.message, 'bad'); }
    };
  });
}

/* ── TEAM MEMBERS (delivery boys + telecallers) ─────────────────────────
   Apna section (Team Members). Har member ke liye:
     · app login banao (connected to the app)
     · active / inactive
     · delete (assignments + app account + route sab hata jata hai)
   List par search + role/status filter + pagination + bulk delete.
   -------------------------------------------------------------------- */
function teamRows() {
  const areas = (ROUTES_LAST && ROUTES_LAST.areas && ROUTES_LAST.areas.areas) || [];
  const areaMap = {};
  areas.forEach(a => { areaMap[a.mobile] = a; });
  const team = Object.values(CU_TEAM || {});
  // area me hai par team list me nahi -> bhi dikhao
  areas.forEach(a => {
    if (!CU_TEAM[a.mobile]) {
      team.push({mobile: a.mobile, name: a.name, role: 'dp',
                 has_account: false, member_active: a.active !== false,
                 account_active: false});
    }
  });
  const roleF = (($('#teamRoleFilter') || {}).value || '').toLowerCase();
  const stateF = (($('#teamStateFilter') || {}).value || '').toLowerCase();
  const q = (ls('team').q || '').trim().toLowerCase();

  const rows = team.filter(t => {
    if (roleF && (t.role || '') !== roleF) return false;
    const on = t.member_active !== false;
    if (stateF === 'active' && !on) return false;
    if (stateF === 'inactive' && on) return false;
    if (stateF === 'noapp' && t.has_account) return false;
    if (stateF === 'withapp' && !t.has_account) return false;
    if (q) {
      const hay = ((t.name || '') + ' ' + (t.mobile || '')).toLowerCase();
      if (hay.indexOf(q) < 0) return false;
    }
    return true;
  });

  const byRoute = (a, b) => {
    const ra = areaMap[a.mobile] ? areaMap[a.mobile].route : 9999;
    const rb = areaMap[b.mobile] ? areaMap[b.mobile].route : 9999;
    if (ra !== rb) return ra - rb;
    return String(a.name || '').localeCompare(String(b.name || ''));
  };
  const byName = (a, b) =>
    String(a.name || '').localeCompare(String(b.name || ''));
  // poori team ke hisaab se counts (KPI hamesha poora team dikhaye)
  const allDps = team.filter(t => t.role === 'dp' || t.role === 'both')
    .sort(byRoute);
  const allTcs = team.filter(t => t.role === 'tc').sort(byName);
  const dps = rows.filter(t => t.role === 'dp' || t.role === 'both').sort(byRoute);
  const tcs = rows.filter(t => t.role === 'tc').sort(byName);
  return {rows: dps.concat(tcs), areaMap: areaMap, total: team.length,
          dps: allDps.length, tcs: allTcs.length,
          shown: rows.length,
          withApp: team.filter(t => t.has_account).length,
          active: team.filter(t => t.member_active !== false).length};
}

function renderTeamMembers(data) {
  const tb = $('#rtDpTbl tbody');
  if (!tb) return;
  const info = teamRows();
  const areaMap = info.areaMap;

  const kp = [
    ['Team Members', info.total, 'delivery boys + telecallers', 'info'],
    ['Delivery Boys', info.dps, 'in the route order', 'purple'],
    ['Telecallers', info.tcs, 'calling the customers', ''],
    ['App Logins', info.withApp, 'can open the app', info.withApp ? 'ok' : 'warn'],
  ];
  const k = $('#teamKpis');
  if (k) {
    k.innerHTML = kp.map(c => `
      <div class="kpi ${c[3]}">
        <div class="kpi-label">${esc(c[0])}</div>
        <div class="kpi-val">${esc(c[1])}</div>
        <div class="kpi-sub">${esc(c[2])}</div>
      </div>`).join('');
  }
  const badge = $('#badgeTeam');
  if (badge) badge.textContent = info.total;
  const sub = $('#teamSub');
  if (sub) {
    sub.textContent = `${info.total} team member(s) · ${info.dps} delivery boy ` +
      `· ${info.tcs} telecaller · ${info.withApp} app login(s) ready` +
      (info.shown !== info.total
        ? ` · showing ${info.shown} matching member(s)` : '') + '.';
  }

  lsClientPager('team', info.rows, (page) => {
  tb.innerHTML = page.map((t, i) => {
    const a = areaMap[t.mobile];
    const hasAcc = !!t.has_account;
    const on = t.member_active !== false;
    const app = APP_FOR_ROLE[t.role] || '—';
    return `<tr>
    <td class="sel"><input type="checkbox" class="ls-row" data-lskey="team"
      data-sid="${esc(t.mobile || '')}"></td>
    <td class="num">${t.role === 'tc' ? '—' : (a ? a.route : '—')}</td>
    <td>${esc(t.name || '—')}</td>
    <td class="mono dim">${esc(t.mobile || '—')}</td>
    <td><span class="chip ${t.role === 'tc' ? 'purple' : 'info'}">
      ${esc(roleLabel(t.role))}</span>
      <span class="chip gray" style="margin-left:4px">${esc(app)}</span></td>
    <td class="num">${a ? (a.pincode_count || 0) : '—'}</td>
    <td>${on ? '<span class="chip green">active</span>'
               : '<span class="chip gray">inactive</span>'}</td>
    <td>${hasAcc
      ? (t.account_active === false
        ? '<span class="chip gray">login inactive</span>'
        : '<span class="chip green">login created</span>')
      : '<span class="chip gray">no login</span>'}</td>
    <td><button class="btn sm ${hasAcc ? 'ghost' : 'primary'}"
      data-rt-login="${esc(t.mobile || '')}"
      data-rt-name="${esc(t.name || '')}">
      ${hasAcc ? 'Reset password' : 'Create login'}</button>
      <button class="btn sm ghost" data-rt-active="${esc(t.mobile || '')}"
        data-on="${on ? '1' : '0'}">${on ? 'Make inactive' : 'Make active'}</button>
      <button class="btn sm ghost" data-rt-del="${esc(t.mobile || '')}">
      Delete</button></td>
  </tr>`;
  }).join('') || '<tr><td colspan="9" class="dim pad">No team member found</td></tr>';
  lsSetIds('team', page.map(t => t.mobile).filter(Boolean));
  lsWireChecks('team');
  });   // lsClientPager('team') end

  $$('#rtDpTbl button[data-rt-del]').forEach(b => b.onclick = async () => {
    if (!confirm('Delete this person from the team?\n\n' +
      'His assignments, app account (app login) and route are removed too. ' +
      'The shipment data stays.')) return;
    try {
      const r = await api('/api/team/' + encodeURIComponent(b.dataset.rtDel),
        {method: 'DELETE'});
      if (!r.ok) { toast(r.error || 'Delete failed', 'bad'); return; }
      toast('Person deleted', 'ok');
      loadTeamSection();
    } catch (e) { toast('Fail: ' + e.message, 'bad'); }
  });
  $$('#rtDpTbl button[data-rt-active]').forEach(b => b.onclick = async () => {
    const on = b.dataset.on === '1';
    try {
      const r = await api('/api/team/active', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({mobile: b.dataset.rtActive, active: !on})
      });
      if (!r.ok) { toast(r.error || 'Fail', 'bad'); return; }
      toast(on ? 'Person made inactive' : 'Person made active', 'ok');
      loadTeamSection();
    } catch (e) { toast('Fail: ' + e.message, 'bad'); }
  });
  // "Create login" -> Create user card ka form pre-fill kar do
  $$('#rtDpTbl button[data-rt-login]').forEach(b => b.onclick = () => {
    const mob = b.dataset.rtLogin || '';
    const name = b.dataset.rtName || '';
    const f = $('#cuName'); const m = $('#cuMobile');
    const p = $('#cuPass'); const r = $('#cuRole');
    const msg = $('#cuMsg');
    if (f) f.value = name;
    if (m) m.value = mob;
    if (p) p.value = '';
    if (r) r.value = 'dp';
    if (msg) {
      msg.className = 'msg';
      msg.textContent = mob
        ? 'Enter a password for ' + (name || mob) + ' and press Create user.'
        : '';
    }
    const card = $('#cuCreateBtn');
    if (card) card.scrollIntoView({ behavior: 'smooth', block: 'center' });
    if (p) setTimeout(() => p.focus(), 350);
  });
}

/* Team section load karo (list + app logins) */
async function loadTeamSection() {
  try {
    await Promise.all([loadRoutes(), loadCreateUsers(), loadTeamBridges()]);
    renderTeamMembers(ROUTES_LAST);
  } catch (e) {
    toast('Fail: ' + e.message, 'bad');
  }
}

/* ⚠️ (17-Dec round-60) TEAM VIEW - "kis staff ko kitni leads assign
   hain + bridge number bana hai ya nahi" - dono sides (TC + DP) ek
   jagah. Data: /api/bridge/dp-list?side=tc|dp (assigned count +
   aaj ka bridge + expiry). */
let _TB_LAST = {tc: [], dp: []};

async function loadTeamBridges() {
  const msg = $('#teamBridgeMsg');
  const fetchSide = async (side) => {
    try {
      const r = await api('/api/bridge/dp-list?side=' + side);
      return (r && r.rows) || [];
    } catch (e) { return []; }
  };
  const chipBridge = (row) => {
    if (!row.bridge) return '<span class="chip gray">bridge nahi bana</span>';
    const exp = row.bridge_expired
      ? ' <span class="chip gray">expired</span>' : '';
    return '<span class="mono">' + esc(row.bridge_display || row.bridge) +
      '</span>' + exp;
  };
  const fill = (tblSel, rows, roleLabel, side) => {
    const tb = $(tblSel + ' tbody');
    if (!tb) return;
    tb.innerHTML = rows.map(r => `<tr>
      <td>${esc(r.name || '—')}${r.active === false
        ? ' <span class="chip gray">inactive</span>' : ''}</td>
      <td class="mono dim">${esc(r.mobile || '—')}</td>
      <td class="num"><b>${Number(r.assigned || 0).toLocaleString('en-IN')}</b></td>
      <td>${chipBridge(r)}</td>
      <td>${Number(r.assigned || 0) > 0
        ? `<button class="btn sm ghost" data-tbgen="${esc(r.mobile)}"
           data-tbside="${esc(side)}" title="Is staff ka bridge number banao">🔑 Generate</button>`
        : ''}</td>
      <td>${Number(r.assigned || 0) > 0
        ? (r.bridge ? '<span class="chip green">ready</span>'
                    : '<span class="chip warn">bridge banana hai</span>')
        : '<span class="chip gray">koi lead assign nahi</span>'}</td>
      <td>${Number(r.assigned || 0) > 0
        ? `<button class="btn sm ghost" data-tborders="${esc(r.mobile)}"
           data-tbside="${esc(side)}">Orders dekho</button>`
        : ''}<button class="btn sm ghost" data-tbdel="${esc(r.mobile)}"
          title="Iska bridge record DELETE (5 min me apne number se auto ban jayega)">🗑</button></td>
    </tr>`).join('') ||
      `<tr><td colspan="7" class="dim pad">Koi ${esc(roleLabel)} nahi</td></tr>`;
    $$(tblSel + ' button[data-tborders]').forEach(b => b.onclick =
      () => tbToggleOrders(b));
    $$(tblSel + ' button[data-tbdel]').forEach(b => b.onclick =
      () => tbDeleteBridge(b.dataset.tbdel));
    $$(tblSel + ' button[data-tbgen]').forEach(b => b.onclick =
      () => tbGenerateBridge(b.dataset.tbgen, b.dataset.tbside));
  };
  try {
    const [tc, dp] = await Promise.all([fetchSide('tc'), fetchSide('dp')]);
    _TB_LAST = {tc: tc, dp: dp};
    fill('#teamBridgeTcTbl', tc, 'telecaller', 'tc');
    fill('#teamBridgeDpTbl', dp, 'delivery boy', 'dp');
    if (msg) msg.textContent = '';
  } catch (e) {
    if (msg) msg.textContent = 'Load fail: ' + e.message;
  }
}

/* ⚠️ (19-Dec round-80) Bridge DELETE - single staff ka record hatao
   (5-min auto system uske apne number se dobara bana dega). */
async function tbDeleteBridge(mob) {
  if (!mob) return;
  if (!confirm(`${mob} ka bridge record DELETE kar dein?\n\n` +
    `Delete hone ke 5 min ke andar uska bridge USKE apne number se ` +
    `dobara ban jayega (VPN ON hona chahiye).`)) return;
  try {
    const r = await api('/api/bridges/delete', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({mobiles: [mob]})
    });
    if (!r.ok) throw new Error(r.error || 'fail');
    toast(`${mob} ka bridge delete - auto system dobara banayega`, 'ok');
    loadTeamBridges();
  } catch (e) {
    toast('Delete fail: ' + e.message, 'bad');
  }
}

/* BULK: sab active staff ke bridges delete (fresh start). */
async function tbDeleteAllBridges() {
  const mobs = [];
  ((_TB_LAST && _TB_LAST.tc) || []).forEach(r => mobs.push(r.mobile));
  ((_TB_LAST && _TB_LAST.dp) || []).forEach(r => mobs.push(r.mobile));
  if (!mobs.length) { toast('Koi staff nahi mila', 'bad'); return; }
  if (!confirm(`${mobs.length} staff ke SARE bridge records delete ` +
    `kar dein?\n\n5 min ke andar sabke bridges unke apne numbers se ` +
    `dobara ban jayenge (VPN ON zaroori).`)) return;
  try {
    const r = await api('/api/bridges/delete', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({mobiles: mobs})
    });
    if (!r.ok) throw new Error(r.error || 'fail');
    toast('Sare bridge records deleted - auto re-fetch hoga', 'ok');
    loadTeamBridges();
  } catch (e) {
    toast('Fail: ' + e.message, 'bad');
  }
}

/* SINGLE: ek staff ka bridge number banao */
async function tbGenerateBridge(mob, side) {
  if (!mob) return;
  const btn = $(`button[data-tbgen="${esc(mob)}"]`);
  if (btn) { btn.disabled = true; btn.textContent = 'Generating…'; }
  try {
    const r = await api('/api/bridge/team-generate', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({mobile: mob, role: side, scope: 'assigned',
                            limit: 300, confirm: true})
    });
    if (!r.ok) throw new Error((r.error || '') + (r.detail ? ' | ' + r.detail : '') || 'fail');
    if (r.started) {
      // Background job started - poll for result
      const jobId = r.job_id;
      toast(`${mob}: bridge job start hua, result wait kar raha hain…`, 'ok');
      let made = 0;
      for (let i = 0; i < 30; i++) {  // up to ~30 seconds
        await new Promise(res => setTimeout(res, 1000));
        const jr = await api('/api/jobs/' + encodeURIComponent(jobId));
        if (jr.ok && jr.job) {
          const job = jr.job;
          if (job.state === 'done' || job.state === 'error' || job.state === 'cancelled') {
            made = (job.result && job.result.made) || 0;
            const members = job.result && job.result.members || [];
            const memberResult = members.find(m => m.mobile === mob);
            if (memberResult) {
              const reason = memberResult.reason || '';
              const assigned = memberResult.assigned || 0;
              const need = memberResult.need_bridge || 0;
              if (memberResult.made > 0) {
                toast(`${mob}: ${memberResult.made} bridge banaye${memberResult.bridge ? ' - ' + memberResult.bridge : ''}`, 'ok');
              } else if (assigned === 0) {
                toast(`${mob}: koi order assign nahi hai (bridge ka koi order nahi)`, 'bad');
              } else if (need === 0) {
                toast(`${mob}: sabhi orders ke bridge aaj pehle se bane hain (day-scoped)`, 'bad');
              } else {
                toast(`${mob}: 0 bridge bane (reason: ${reason})`, 'bad');
              }
            } else {
              toast(`${mob}: job complete, made=${made}`, made > 0 ? 'ok' : 'bad');
            }
            break;
          }
        }
      }
      loadTeamBridges();
    } else {
      const made = r.made || 0;
      toast(`${mob}: ${made} bridge banaye`, made > 0 ? 'ok' : 'bad');
      loadTeamBridges();
    }
  } catch (e) {
    toast('Generate fail: ' + e.message, 'bad');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '🔑 Generate'; }
  }
}

/* BULK: sab active staff ke bridges ek saath banao */
async function tbGenerateAllBridges() {
  const btn = $('#teamBridgeGenAll');
  if (!btn) return;
  const members = [];
  ((_TB_LAST && _TB_LAST.tc) || []).forEach(r => members.push({mobile: r.mobile, side: 'tc'}));
  ((_TB_LAST && _TB_LAST.dp) || []).forEach(r => members.push({mobile: r.mobile, side: 'dp'}));
  if (!members.length) { toast('Koi staff nahi mila', 'bad'); return; }
  btn.disabled = true; btn.textContent = 'Generating…';
  try {
    const r = await api('/api/bridge/team-generate', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({role: 'both', scope: 'assigned',
                            limit: 300, confirm: true})
    });
    if (!r.ok) throw new Error((r.error || '') + (r.detail ? ' | ' + r.detail : '') || 'fail');
    if (r.started) {
      const jobId = r.job_id;
      toast(`Sab staff ka bridge job start hua (${r.members || 0} staff), result wait kar raha hain…`, 'ok');
      let totalMade = 0;
      for (let i = 0; i < 60; i++) {  // up to ~60 seconds
        await new Promise(res => setTimeout(res, 1000));
        const jr = await api('/api/jobs/' + encodeURIComponent(jobId));
        if (jr.ok && jr.job) {
          const job = jr.job;
          if (job.state === 'done' || job.state === 'error' || job.state === 'cancelled') {
            totalMade = (job.result && job.result.made) || 0;
            const members = job.result && job.result.members || [];
            const totalMembers = members.length;
            const totalNeed = members.reduce((s, m) => s + (m.need_bridge || 0), 0);
            const totalAssigned = members.reduce((s, m) => s + (m.assigned || 0), 0);
            let msg = `${totalMembers} staff, ${totalMade}/${totalNeed} bridge banaye`;
            if (totalAssigned === 0) msg += ' - koi order assign nahi';
            else if (totalNeed === 0) msg += ' - sab pehle se bridged hain (day-scoped)';
            toast(msg, totalMade > 0 ? 'ok' : 'bad');
            break;
          }
        }
      }
      loadTeamBridges();
    } else {
      const made = r.made || 0;
      toast(`${made} bridge banaye`, made > 0 ? 'ok' : 'bad');
      loadTeamBridges();
    }
  } catch (e) {
    toast('Generate fail: ' + e.message, 'bad');
  } finally {
    btn.disabled = false; btn.textContent = '🔑 Sabka bridge banao';
  }
}

/* Staff ka assigned-orders list - DP Orders view jaisi RICH details
   (item, customer+address, hub, COD, status, bridge) - round-62.
   Data /api/dp/orders?dp=<mob>&side=tc|dp se (wahi endpoint). */
async function tbToggleOrders(btn) {
  const mob = btn.dataset.tborders;
  const side = btn.dataset.tbside === 'tc' ? 'tc' : 'dp';
  const panel = $('#teamOrdersPanel');
  const tbody = $('#teamOrdersTbl tbody');
  const title = $('#teamOrdersTitle');
  if (!panel || !tbody) return;
  if (panel.dataset.mob === mob + ':' + side &&
      !panel.classList.contains('hidden')) {
    panel.classList.add('hidden');
    panel.dataset.mob = '';
    return;
  }
  panel.classList.remove('hidden');
  panel.dataset.mob = mob + ':' + side;
  title.textContent = 'Loading orders for ' + mob + '…';
  tbody.innerHTML = '<tr><td colspan="9" class="dim pad">Loading…</td></tr>';
  try {
    const r = await api('/api/dp/orders?dp=' + encodeURIComponent(mob) +
      '&side=' + side + '&per_page=1000');
    const rows = r.rows || [];
    title.textContent = (side === 'tc' ? 'Telecaller' : 'Delivery boy') +
      ' ' + mob + ' — ' + Number(rows.length).toLocaleString('en-IN') +
      ' assigned order(s)';
    tbody.innerHTML = rows.map(o => `<tr>
      <td class="mono">${esc(o.shipment_id)}</td>
      <td class="wrap">${esc(o.item || '—')}</td>
      <td><b>${esc(o.customer_name || '—')}</b>${(o.address || o.city)
        ? `<div class="dim">${esc([o.address, o.city].filter(Boolean)
            .join(', '))}</div>` : ''}</td>
      <td class="dim">${esc(o.hub || '—')}</td>
      <td>${esc(o.pincode || '—')}</td>
      <td class="num">${o.cod ? Number(o.cod).toLocaleString('en-IN') : '—'}</td>
      <td>${groupChip(o.status_group || o.status || '')}</td>
      <td>${o.bridge
        ? '<span class="mono">' + esc(o.bridge_display || o.bridge) + '</span>'
        : '<span class="chip gray">bridge nahi</span>'}</td>
      <td>${o.lead_status === 'confirmed'
        ? `<span class="chip ok" title="${esc(o.confirmed_by || '')}">
           ✓ confirmed</span>`
        : (o.lead_status
          ? '<span class="chip gray">' + esc(o.lead_status) + '</span>'
          : '')}</td>
    </tr>`).join('') ||
      '<tr><td colspan="9" class="dim pad">Koi active order nahi</td></tr>';
  } catch (e) {
    title.textContent = 'Load fail: ' + e.message;
    tbody.innerHTML = '';
  }
}

/* Selected team members ek saath delete */
async function lsTeamDelete() {
  const st = ls('team');
  const ids = Array.from(st.sel).filter(Boolean);
  if (!ids.length) { toast('Select rows first', 'bad'); return; }
  const names = ids.map(m => {
    const t = (CU_TEAM || {})[m];
    return (t && t.name ? t.name : m) + ' (' + m + ')';
  });
  if (!confirm(
    `Delete ${ids.length} selected team member(s)?\n\n` +
    `${names.slice(0, 12).join('\n')}` +
    `${names.length > 12 ? '\n…' : ''}\n\n` +
    `Their assignments, app logins and routes are removed too. ` +
    `The shipment data stays.`)) return;
  try {
    const r = await api('/api/team/bulk-delete', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({mobiles: ids})
    });
    if (!r.ok) { toast(r.error || 'Delete failed', 'bad'); return; }
    st.sel.clear();
    toast(`Deleted ${r.deleted_count || 0} team member(s)` +
      ((r.failed_count || 0) ? ` · ${r.failed_count} failed` : ''), 'ok');
    loadTeamSection();
  } catch (e) { toast('Delete failed: ' + e.message, 'bad'); }
}

function sortAreas(dir) {
  ROUTE_AREAS.sort((a, b) => {
    const x = String(a.name || a.mobile || '').toLowerCase();
    const y = String(b.name || b.mobile || '').toLowerCase();
    return dir > 0 ? x.localeCompare(y) : y.localeCompare(x);
  });
  renderAreas();
}

async function saveAreas() {
  const items = $$('#rtAreaList .dpa-item');
  if (!items.length) { toast('Nothing to save', 'bad'); return; }
  const msg = $('#rtAreaMsg');
  try {
    for (const it of items) {
      const body = {
        mobile: it.dataset.mobile,
        name: (it.querySelector('.dpa-name') || {}).value || '',
        pincodes: (it.querySelector('.dpa-pins') || {}).value || '',
        active: !!(it.querySelector('.dpa-active') || {}).checked,
      };
      await api('/api/routes/area', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
      });
    }
    await api('/api/routes/area/order', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ order: items.map(it => it.dataset.mobile) })
    });
    if (msg) msg.textContent = 'Saved just now';
    toast('Routes saved', 'ok');
    loadRoutes();
  } catch (e) { toast('Fail: ' + e.message, 'bad'); }
}

/* Naya team member add karo - delivery boy ya telecaller (app login ke saath) */
async function addDeliveryBoy() {
  const name = (($('#rtDpName') || {}).value || '').trim();
  const mobile = (($('#rtDpMobile') || {}).value || '').trim();
  const role = (($('#rtDpRole') || {}).value || 'dp');
  const pass = (($('#rtDpPass') || {}).value || '').trim();
  const pins = (($('#rtDpPins') || {}).value || '').trim();
  const msg = $('#rtMemberMsg');
  if (!name) {
    if (msg) { msg.className = 'msg bad show'; msg.textContent = 'Enter the full name'; }
    return;
  }
  if (!/^\d{10}$/.test(mobile)) {
    if (msg) {
      msg.className = 'msg bad show';
      msg.textContent = 'Enter a valid 10-digit mobile number';
    }
    return;
  }
  if (pass && pass.length < 4) {
    if (msg) {
      msg.className = 'msg bad show';
      msg.textContent = 'Password must be at least 4 characters';
    }
    return;
  }
  try {
    const r = await api('/api/team/connect', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({name: name, mobile: mobile, password: pass,
                            role: role, pincodes: pins})
    });
    if (!r.ok) {
      if (msg) { msg.className = 'msg bad show'; msg.textContent = r.error || 'Could not add'; }
      return;
    }
    const app = APP_FOR_ROLE[role] || 'app';
    if (msg) {
      msg.className = 'msg ok show';
      msg.textContent = `${name} added to the team` +
        (pass ? ` · app login created for the ${app}.` :
          ` · create an app login below (or send him to sign up).`) +
        (r.warning ? ` (${r.warning})` : '');
    }
    const n = $('#rtDpName'), m = $('#rtDpMobile'), p = $('#rtDpPass'),
          pc = $('#rtDpPins');
    if (n) n.value = ''; if (m) m.value = ''; if (p) p.value = '';
    if (pc) pc.value = '';
    toast('Team member added', 'ok');
    loadRoutes();
    loadCreateUsers();
  } catch (e) {
    if (msg) { msg.className = 'msg bad show'; msg.textContent = e.message; }
  }
}

async function applyRoutes() {
  const msg = $('#rtAreaMsg');
  if (msg) msg.textContent = 'Applying…';
  try {
    const r = await api('/api/routes/apply', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bridge: true })
    });
    const res = r.result || {};
    if (msg) {
      msg.textContent = `Applied — ${res.working || 0} working row(s), ` +
        `${res.assigned || 0} assigned`;
    }
    toast('Routes applied to the current leads', 'ok');
    loadRoutes();
    if (r.job_id) pollBridgeJob(r.job_id, msg);
  } catch (e) {
    if (msg) msg.textContent = '';
    toast('Fail: ' + e.message, 'bad');
  }
}

function pollBridgeJob(jobId, msg) {
  let tries = 0;
  const tick = async () => {
    tries += 1;
    try {
      const rr = await api('/api/jobs/' + jobId);
      const j = rr.job || rr;
      if (j.state === 'running') {
        if (msg) msg.textContent = 'Bridge numbers are being made…';
        if (tries < 600) setTimeout(tick, 3000);
        return;
      }
      if (j.state === 'error') {
        if (msg) msg.textContent = 'Applied, but the bridge number failed: ' +
          (j.error || '');
        return;
      }
      const made = ((j.result || {}).made) || [];
      if (msg) {
        msg.textContent = made.length
          ? `Applied — ${made.length} new bridge number(s) made`
          : 'Applied — every delivery boy already has a bridge number';
      }
    } catch (e) { /* poll khatam */ }
  };
  setTimeout(tick, 2500);
}

/* ══ DELIVERY BOY BRIDGE NUMBERS (bulk) ══════════════════════════════ */
let BR_ROWS = [];

async function loadBridgeDp() {
  const sel = $('#brDp');
  if (!sel) return;
  try {
    const side = (($('#brSide') || {}).value || 'dp');
    const r = await api('/api/bridge/dp-list?side=' + encodeURIComponent(side));
    BR_ROWS = r.rows || [];
    const cur = sel.value;
    if (!BR_ROWS.length) {
      sel.innerHTML = `<option value="">— koi ${side === 'tc' ? 'telecaller' : 'delivery boy'} nahi —</option>`;
      return;
    }
    sel.innerHTML = BR_ROWS.map(d => {
      const pins = (d.pincodes || []).length;
      const br = d.bridge ? ' · bridge ' + d.bridge : ' · bridge nahi';
      return `<option value="${esc(d.mobile)}">${esc(d.name)} — ${esc(d.mobile)}` +
        ` · ${pins} pincode · ${d.assigned || 0} assigned${esc(br)}</option>`;
    }).join('');
    if (cur && BR_ROWS.some(d => d.mobile === cur)) sel.value = cur;
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}

function brParams() {
  return {
    dp: ($('#brDp') || {}).value || '',
    side: ($('#brSide') || {}).value || 'dp',
    scope: ($('#brScope') || {}).value || 'assigned',
    hub: ($('#brHub') || {}).value || '',
    limit: parseInt((($('#brLimit') || {}).value || '300'), 10) || 300,
  };
}

async function brPreview() {
  const msg = $('#brMsg'), info = $('#brInfo');
  const p = brParams();
  if (!p.dp) {
    toast(p.side === 'tc' ? 'Telecaller select karo' : 'Delivery boy select karo', 'bad');
    return;
  }
  if (msg) msg.textContent = 'Preview…';
  try {
    const r = await api('/api/bridge/bulk?' + new URLSearchParams(p).toString());
    if (!r.ok) throw new Error(r.error || 'preview fail');
    if (info) {
      info.innerHTML = `Matched <b>${Number(r.matched || 0).toLocaleString('en-IN')}</b>` +
        ` · already have bridge <b>${Number(r.already_have_bridge || 0).toLocaleString('en-IN')}</b>` +
        ` · need bridge <b>${Number(r.need_bridge || 0).toLocaleString('en-IN')}</b>` +
        ` · is run me banenge <b>${Number(r.taking || 0).toLocaleString('en-IN')}</b>` +
        (r.pincodes && r.pincodes.length
          ? ` · pincodes: ${esc(r.pincodes.slice(0, 12).join(', '))}` +
            (r.pincodes.length > 12 ? '…' : '')
          : '') +
        (r.existing_bridge ? ` · delivery boy ka apna bridge: <b>${esc(r.existing_bridge)}</b>` : '');
    }
    if (msg) msg.textContent = `Ready — ${r.taking} bridge number(s) banenge`;
    return r;
  } catch (e) {
    if (msg) msg.textContent = 'Preview fail: ' + e.message;
    toast('Preview failed: ' + e.message, 'bad');
    return null;
  }
}

async function brRun() {
  const msg = $('#brMsg'), box = $('#brMsgBox');
  const p = brParams();
  if (!p.dp) {
    toast(p.side === 'tc' ? 'Telecaller select karo' : 'Delivery boy select karo', 'bad');
    return;
  }
  const pv = await brPreview();
  if (!pv) return;
  if (!pv.taking) {
    if (box) {
      box.className = 'msg warn show';
      box.textContent = 'Is scope me koi shipment nahi hai jise bridge number chahiye.';
    }
    return;
  }
  if (!confirm(`${pv.name || p.dp} ke ${pv.taking} shipment(s) ke bridge numbers ` +
    `banayein?`)) return;
  try {
    const r = await api('/api/bridge/bulk', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(Object.assign({}, p, { confirm: true }))
    });
    if (!r.ok) throw new Error(r.error || 'fail');
    if (box) {
      box.className = 'msg ok show';
      box.textContent = `Started — ${r.total} bridge number(s) background me ban rahe hain.`;
    }
    if (msg) msg.textContent = 'Running…';
    pollBrJob(r.job_id, msg, box);
  } catch (e) {
    if (box) { box.className = 'msg bad show'; box.textContent = e.message; }
  }
}

function pollBrJob(jobId, msg, box) {
  let tries = 0;
  const tick = async () => {
    tries += 1;
    try {
      const rr = await api('/api/jobs/' + jobId);
      const j = rr.job || rr;
      if (j.state === 'running') {
        const done = Number(j.done || 0), total = Number(j.total || 0);
        if (msg) {
          msg.textContent = `Bridge numbers ban rahe hain… ${done}/${total}` +
            (j.message ? ' · ' + j.message : '');
        }
        if (tries < 1200) setTimeout(tick, 3000);
        return;
      }
      if (j.state === 'error') {
        if (msg) msg.textContent = 'Fail: ' + (j.error || '');
        if (box) { box.className = 'msg bad show'; box.textContent = j.error || 'fail'; }
        return;
      }
      const res = j.result || {};
      const made = Number(res.made || 0);
      if (msg) msg.textContent = `Done — ${made} bridge number(s) ban gaye` +
        (res.failed ? `, ${res.failed} fail` : '');
      if (box) {
        box.className = 'msg ok show';
        box.textContent = `Done — ${made} bridge number(s) made` +
          (res.failed ? `, ${res.failed} failed` : '') +
          (res.bridge ? ` · delivery boy ka bridge: ${res.bridge}` : '');
      }
      loadBridgeDp();
      loadRoutes();
    } catch (e) { /* poll khatam */ }
  };
  setTimeout(tick, 2500);
}

async function loadRoutes() {
  try {
    const [r, au] = await Promise.all([api('/api/routes'), api('/api/app/users')]);
    const sum = r.summary || {};
    const kp = [
      ['Delivery Boys', sum.delivery_boys || 0, 'routes in the order', 'info'],
      ['Active Routes', sum.active_routes || 0, 'serving parcels', 'ok'],
      ['Serve Pincodes', sum.serve_pincodes || 0, 'from the route areas', 'purple'],
      ['Hubs', sum.assigned_hubs || 0, `of ${sum.total_hubs || 0} assigned`,
        sum.unassigned_hubs ? 'warn' : ''],
    ];
    const k = $('#routeKpis');
    if (k) {
      k.innerHTML = kp.map(c => `
        <div class="kpi ${c[3]}">
          <div class="kpi-label">${esc(c[0])}</div>
          <div class="kpi-val">${esc(c[1])}</div>
          <div class="kpi-sub">${esc(c[2])}</div>
        </div>`).join('');
    }
    const badge = $('#badgeRoute');
    if (badge) badge.textContent = sum.serve_pincodes || 0;
    const sub = $('#routeSub');
    if (sub) {
      sub.textContent = `${sum.delivery_boys || 0} delivery boy route(s), ` +
        `${sum.serve_pincodes || 0} serve pincode(s), ` +
        `${sum.assigned_hubs || 0} hub(s) assigned — the Advance Filter reads ` +
        `this section automatically.`;
    }
    ROUTE_AREAS = (r.areas && r.areas.areas) || [];
    renderAreas();
    ROUTES_LAST = r;
    CU_TEAM = {};
    (au.team || []).forEach(t => { CU_TEAM[t.mobile] = t; });
    renderTeamMembers(r);
    renderCreateUsers(au);
    const serve = (r.areas && r.areas.serve_pincodes) || [];
    const info = $('#rtServeInfo');
    if (info) {
      info.textContent = serve.length
        ? ` Serving ${serve.length} pincode(s): ` + serve.slice(0, 14).join(', ') +
          (serve.length > 14 ? '…' : '')
        : ' No route has pincodes yet — add them below.';
    }
    await loadHubs({ hubs: r.hubs || [], unassigned_hubs: r.unassigned_hubs || [],
      summary: { assigned_hubs: sum.assigned_hubs || 0,
                 total_hubs: sum.total_hubs || 0,
                 unassigned_hubs: sum.unassigned_hubs || 0 } });
    loadBridgeDp();
  } catch (e) {
    toast('Fail: ' + e.message, 'bad');
  }
}

async function saveAdvanceConfig() {
  const body = {
    use_pincode_filter: ($('#advUsePin') || {}).checked,
    auto_dp: ($('#advAutoDp') || {}).checked,
    bridge_tc: ($('#advBrTc') || {}).checked,
    bridge_dp: ($('#advBrDp') || {}).checked,
    single_search: ($('#advSingle') || {}).checked,
  };
  try {
    const r = await api('/api/advance/config', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    if (r.ok === false) { toast(r.error || 'Save failed', 'bad'); return; }
    toast('Advance Filter options saved', 'ok');
    loadAdvance();
  } catch (e) { toast('Fail: ' + e.message, 'bad'); }
}

async function saveAdvancePrefixes() {
  const body = { exclude_prefixes: ($('#advPrefixes') || {}).value || '' };
  try {
    const r = await api('/api/advance/config', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    if (r.ok === false) { toast(r.error || 'Save failed', 'bad'); return; }
    toast('Prefix exclusion saved', 'ok');
    loadAdvance();
  } catch (e) { toast('Fail: ' + e.message, 'bad'); }
}

async function runAdvance() {
  const bags = ($('#advBags') || {}).value || '';
  if (!bags.trim()) { toast('Enter at least one bag ID', 'bad'); return; }
  try {
    const r = await api('/api/advance/run', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bags })
    });
    if (r.ok === false) { toast(r.error || 'Run failed', 'bad'); return; }
    ADV_RUN = r.run_id;
    ADV_JOB = r.job_id;
    $('#advRunBtn').disabled = true;
    $('#advStopBtn').disabled = false;
    $('#advProgress').textContent = 'Run started…';
    pollAdvanceJob();
  } catch (e) { toast('Fail: ' + e.message, 'bad'); }
}

/* ── ADVANCE FILTER: bag list auto-save + saved lists ─────────────────── */
let ADV_SAVE_TIMER = null;
let ADV_LAST_SAVED = '';

function advBagIds() {
  const raw = ($('#advBags') || {}).value || '';
  const parts = raw.split(/\r?\n/);
  const seen = new Set();
  const out = [];
  for (const l of parts) {
    const t = l.split(',')[0].split('\t')[0].trim().replace(/^["']|["']$/g, '');
    if (!t || seen.has(t)) continue;
    seen.add(t);
    out.push(t);
  }
  return out;
}

function advBagsMsg(text, cls) {
  const m = $('#advBagsMsg');
  if (!m) return;
  m.className = 'msg ' + (cls || 'show');
  m.textContent = text;
}

/** Advance Filter ka auto-saved bag list wapas box me bhar do. */
async function advRestoreAuto() {
  const ta = $('#advBags');
  if (!ta) return;
  try {
    const r = await api('/api/bulk-draft/auto?mode=advbag');
    const n = Number(r.count || 0);
    if (!n) return;
    if (!String(ta.value || '').trim()) {
      ta.value = r.text || '';
      const hint = $('#advBagsHint');
      if (hint) {
        hint.textContent = n.toLocaleString('en-IN') +
          ' bag IDs · restored from auto-save';
      }
    } else if (String(ta.value || '').trim().split(/\r?\n/).length !== n) {
      const hint = $('#advBagsHint');
      if (hint) {
        hint.textContent = String(ta.value || '').trim().split(/\r?\n/).length
          .toLocaleString('en-IN') + ' bag IDs in the box';
      }
    }
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}

function advAutoSave() {
  const ta = $('#advBags');
  if (!ta) return;
  if (!String(ta.value || '').trim()) return;
  if (ADV_SAVE_TIMER) clearTimeout(ADV_SAVE_TIMER);
  ADV_SAVE_TIMER = setTimeout(async () => {
    const ids = advBagIds();
    if (!ids.length) return;
    const key = ids.length + ':' + ids[0] + ':' + ids[ids.length - 1];
    if (key === ADV_LAST_SAVED) return;
    try {
      const r = await api('/api/bulk-draft/auto', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ids: ids, mode: 'advbag' }),
      });
      ADV_LAST_SAVED = key;
      const hint = $('#advBagsHint');
      if (hint) {
        hint.textContent = Number(r.count || ids.length).toLocaleString('en-IN') +
          ' bag IDs · auto-saved ' + (r.updated || '');
      }
    } catch (e) { /* save fail hua to agli baar try hoga */ }
  }, 2500);
}

async function advLoadSavedList() {
  try {
    const r = await api('/api/bulk-draft');
    const lists = (r.lists || []).filter(x => (x.mode || '') === 'bag');
    const auto = r.auto_bag || {};
    const autoAdv = r.auto_advbag || {};
    if (!lists.length && !auto.count && !autoAdv.count) {
      advBagsMsg('No saved bag list yet — save one from the Bulk Search section.',
        'warn show');
      return;
    }
    const names = lists.map(x => x.name + ' (' +
      Number(x.count || 0).toLocaleString('en-IN') + ')');
    if (autoAdv.count) {
      names.unshift('Auto-saved list (Advance Filter) (' +
        Number(autoAdv.count).toLocaleString('en-IN') + ')');
    }
    if (auto.count) {
      names.unshift('Auto-saved list (' +
        Number(auto.count).toLocaleString('en-IN') + ')');
    }
    const pick = prompt('Which bag list should be loaded?\n\n' +
      names.join('\n') + '\n\nType the number:',
      auto.count ? '1' : '1');
    const idx = parseInt(pick, 10) - 1;
    let text = '';
    if (lists.length && idx >= 0 && idx < lists.length) {
      const t = await api('/api/bulk-draft/list/' +
        encodeURIComponent(lists[idx].id));
      text = t.text || '';
    } else if (auto.count) {
      const t = await api('/api/bulk-draft/auto?mode=bag');
      text = t.text || '';
    } else if (autoAdv.count) {
      const t = await api('/api/bulk-draft/auto?mode=advbag');
      text = t.text || '';
    }
    if (!text) { advBagsMsg('That list could not be loaded.', 'bad show'); return; }
    const ta = $('#advBags');
    if (ta) ta.value = text;
    advBagsMsg('Loaded ' + text.split('\n').filter(Boolean).length.toLocaleString('en-IN') +
      ' bag IDs into the box.', 'ok show');
    advAutoSave();
  } catch (e) {
    advBagsMsg(e.message, 'bad show');
  }
}

async function advForgetSavedList() {
  if (!confirm('Forget the auto-saved bag list?')) return;
  try {
    await api('/api/bulk-draft/auto?mode=advbag', { method: 'DELETE' });
    ADV_LAST_SAVED = '';
    advBagsMsg('Auto-saved bag list forgotten.', 'ok show');
    const hint = $('#advBagsHint');
    if (hint) hint.textContent = 'One bag ID per line';
  } catch (e) {
    advBagsMsg(e.message, 'bad show');
  }
}

function pollAdvanceJob() {
  if (ADV_TIMER) clearTimeout(ADV_TIMER);
  ADV_TIMER = setTimeout(async () => {
    if (!ADV_JOB) return;
    try {
      const rr = await api('/api/jobs/' + ADV_JOB);
      const j = rr.job || rr;
      const msg = j.message || j.state;
      $('#advProgress').textContent = `${j.state} · ${j.done}/${j.total} · ${msg}`;
      if (j.state === 'running') { pollAdvanceJob(); return; }
      $('#advRunBtn').disabled = false;
      $('#advStopBtn').disabled = true;
      if (j.state === 'error') toast('Run failed: ' + (j.error || ''), 'bad');
      else toast('Advance Filter run finished', 'ok');
      loadAdvance();
    } catch (e) {
      $('#advProgress').textContent = 'poll failed: ' + e.message;
      $('#advRunBtn').disabled = false;
      $('#advStopBtn').disabled = true;
    }
  }, 1500);
}

/* ── HUBS (hub-wise delivery partner + bridge number) ── */
let HUB_ROWS = [];
let HUB_UNASSIGNED = [];

function hubStateChip(active) {
  return active
    ? '<span class="chip ok">active</span>'
    : '<span class="chip gray">inactive</span>';
}

async function loadHubs(dropdownData) {
  const tb = $('#hubTbl tbody');
  tb.innerHTML = '<tr><td colspan="8" class="dim pad">Loading…</td></tr>';
  try {
    const q = (($('#hubSearch') || {}).value || '').trim();
    const r = await api('/api/hubs?' + lsParams('hubs', {q: q}));
    HUB_ROWS = r.hubs || [];
    HUB_UNASSIGNED = (dropdownData && dropdownData.unassigned_hubs) ||
      r.unassigned_hubs || [];
    const allAssigned = (dropdownData && dropdownData.hubs) || HUB_ROWS;
    const s = r.summary || {};

    // hub dropdown - assigned + unassigned hubs
    const pick = $('#hubPick');
    if (pick) {
      const all = [
        ...allAssigned.map(h => ({ hub: h.hub, n: h.shipments })),
        ...HUB_UNASSIGNED.map(h => ({ hub: h.hub, n: h.shipments })),
      ].sort((a, b) => (b.n || 0) - (a.n || 0));
      const cur = pick.value;
      pick.innerHTML = '<option value="">— Select hub —</option>' +
        all.map(h => `<option value="${esc(h.hub)}">${esc(h.hub)} ` +
          `(${h.n || 0})</option>`).join('');
      if (cur) pick.value = cur;
    }

    tb.innerHTML = HUB_ROWS.map(h => `<tr data-hub="${esc(h.hub)}">
      <td class="wrap">${esc(h.hub)}</td>
      <td class="num">${h.shipments || 0}</td>
      <td>${esc(h.dp_name || '—')}</td>
      <td class="mono dim">${esc(h.dp || '—')}</td>
      <td class="mono">${esc(h.bridge || '—')}</td>
      <td class="mono dim">${esc(h.pin || '—')}</td>
      <td class="dim">${esc(h.at || '—')}</td>
      <td>${hubStateChip(h.active)}
        <button class="btn sm ghost" data-hub-edit="${esc(h.hub)}">Edit</button>
        <button class="btn sm ghost" data-hub-del="${esc(h.hub)}">Remove</button></td>
    </tr>`).join('') || '<tr><td colspan="8" class="dim pad">No hubs assigned yet</td></tr>';
    lsPager('hubs', r);
    $$('#hubTbl tbody tr[data-hub]').forEach(tr => tr.onclick = ev => {
      if (ev.target.closest('button')) return;
      const h = HUB_ROWS.find(x => x.hub === tr.dataset.hub);
      if (!h) return;
      const pick = $('#hubPick');
      if (pick) pick.value = h.hub;
      $('#hubDp').value = h.dp || '';
      $('#hubDpName').value = h.dp_name || '';
      $('#hubBridge').value = h.bridge || '';
      $('#hubPin').value = h.pin || '';
    });
    $$('#hubTbl button[data-hub-del]').forEach(b => b.onclick = async ev => {
      ev.stopPropagation();
      if (!confirm('Remove the delivery boy assignment of hub "' +
        b.dataset.hubDel + '"? The hub stays in the shipment data.')) return;
      try {
        await api('/api/routes/hub/' + encodeURIComponent(b.dataset.hubDel),
          {method: 'DELETE'});
        toast('Hub assignment removed', 'ok');
        loadRoutes();
      } catch (e) { toast('Fail: ' + e.message, 'bad'); }
    });
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="8" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

async function saveHubAssignment() {
  const hub = ($('#hubPick') || {}).value || '';
  if (!hub) { toast('Select a hub first', 'bad'); return; }
  try {
    const r = await api('/api/hubs', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        hub: hub,
        dp: ($('#hubDp') || {}).value || '',
        dp_name: ($('#hubDpName') || {}).value || '',
        bridge: ($('#hubBridge') || {}).value || '',
        pin: ($('#hubPin') || {}).value || ''
      })
    });
    if (!r.ok) { toast(r.error || 'Save failed', 'bad'); return; }
    toast(`Saved — ${hub} · bridge applied to all its tracking IDs`, 'ok');
    loadRoutes();
  } catch (e) {
    toast(e.message, 'bad');
  }
}

/* ── CALL REPORTS ── */
const REP_TABS = {
  calls: {
    url: '/api/calls',
    action: true,
    cols: [
      ['tracking_id', 'Tracking ID', 'mono'],
      ['at', 'When', ''],
      ['by', 'Called by', 'mono'],
      ['name', 'Name', ''],
      ['customer_mobile', 'Customer mobile', 'mono'],
      ['landmark', 'Landmark', ''],
      ['alt_address', 'Other address', 'wrap'],
      ['feedback', 'Feedback', 'wrap'],
      ['outcome', 'Outcome', ''],
      ['calls_for_lead', 'Calls', 'num'],
    ],
  },
  summary: {
    url: '/api/calls/summary',
    action: true,
    cols: [
      ['tracking_id', 'Tracking ID', 'mono'],
      ['calls', 'Call count', 'num'],
      ['lead_status', 'Lead status', ''],
      ['name', 'Called by', ''],
      ['by', 'Mobile', 'mono'],
      ['feedback', 'Feedback', 'wrap'],
      ['hub', 'Hub', ''],
      ['item', 'Item', 'wrap'],
    ],
  },
  confirmed: {
    url: '/api/confirmed',
    action: true,
    cols: [
      ['tracking_id', 'Tracking ID', 'mono'],
      ['status', 'Our status', ''],
      ['hub', 'Hub', ''],
      ['pincode', 'Pincode', 'mono'],
      ['dp_name', 'Delivery boy', ''],
      ['tc_name', 'Confirmed by', ''],
      ['at', 'When', ''],
      ['calls', 'Calls', 'num'],
      ['feedback', 'Feedback', 'wrap'],
      ['item', 'Item', 'wrap'],
    ],
  },
  delivered: {
    url: '/api/delivered',
    action: true,
    cols: [
      ['tracking_id', 'Tracking ID', 'mono'],
      ['status', 'Our status', ''],
      ['source', 'Marked by', ''],
      ['marked_by_name', 'Who', ''],
      ['at', 'When', ''],
      ['calls', 'Calls', 'num'],
      ['feedback', 'Feedback', 'wrap'],
      ['hub', 'Hub', ''],
      ['item', 'Item', 'wrap'],
    ],
  },
  cancelled: {
    url: '/api/cancelled',
    action: true,
    cols: [
      ['tracking_id', 'Tracking ID', 'mono'],
      ['status', 'Our status', ''],
      ['cancelled_by_name', 'Cancelled by', ''],
      ['cancelled_by', 'Mobile', 'mono'],
      ['at', 'When', ''],
      ['note', 'Note', 'wrap'],
      ['feedback', 'Feedback', 'wrap'],
      ['calls', 'Calls', 'num'],
      ['hub', 'Hub', ''],
    ],
  },
  // ── TEAM CHANGES (TC + DP ke updates + admin ke edits) ────────────────
  changes: {
    url: '/api/team-changes',
    action: true,
    cols: [
      ['at', 'When', ''],
      ['who', 'Who', ''],
      ['role', 'Role', ''],
      ['tracking_id', 'Tracking ID', 'mono'],
      ['change', 'Change', ''],
      ['detail', 'Detail', 'wrap'],
    ],
  },
};
let REP_TAB = 'calls';

/* ── ADMIN: lead status change (single + bulk) ─────────────────────────
   ⚠️ Ye "HUMARA" lead status hai (TC / DP app ka update + admin ka
   correction). TMS ka delivery / cancellation status ALAG hai - wo TMS
   se aata hai aur isse kabhi touch nahi hota.
   ───────────────────────────────────────────────────────────────────── */
const REP_STATUS_LABEL = {
  lead: 'Lead (retry + reassign)', pending: 'Pending', called: 'Called',
  busy: 'Busy (same lead retry)', confirmed: 'Confirmed',
  delivered: 'Delivered', not_delivered: 'Not Delivered',
  cancelled: 'Cancelled', rto: 'RTO',
  blank: 'NEW / Blank (dobara calling)',
};

/* ── ADVANCED FILTERS + SORT (round-15) ─────────────────────────────────
   ?sort=<field>&dir=asc|desc  +  ?outcome= ?who= ?hub= ?date_from= ?date_to=
   ───────────────────────────────────────────────────────────────────── */
const REP_FILTERS = {
  outcome: '', who: '', hub: '', date_from: '', date_to: '',
  sort: '', dir: '', hide: '',
};

/* ── "SELECT ALL FILTERED" (saare pages ke rows select - bulk ke liye) ── */
let REP_SEL_ALL = new Set();

function repSelectedIds() {
  const st = ls('reports');
  const ids = new Set(st.sel || []);
  REP_SEL_ALL.forEach(id => ids.add(id));
  return Array.from(ids);
}

async function repSelectAllFiltered() {
  const cfg = REP_TABS[REP_TAB];
  if (!cfg) return;
  const q = (($('#repSearch') || {}).value || '').trim();
  const extra = repFilterParams();
  if (q) extra.q = q;
  const btn = $('#repSelectAll');
  const msg = $('#repSelAllMsg');
  if (btn) btn.disabled = true;
  if (msg) msg.textContent = 'Sabhi filtered rows la rahe hain…';
  const ids = [];
  try {
    let page = 1, pages = 1, per = 500;
    do {
      const p = new URLSearchParams(extra);
      p.set('per_page', per);
      p.set('page', page);
      const r = await api(cfg.url + '?' + p.toString());
      (r.rows || []).forEach(x => {
        const id = x.tracking_id;
        if (id) ids.push(id);
      });
      pages = r.pages || 1;
      page = (r.page || page) + 1;
    } while (page <= pages && pages > 1);
  } catch (e) {
    if (msg) msg.textContent = 'Fail: ' + e.message;
    if (btn) btn.disabled = false;
    return;
  }
  REP_SEL_ALL = new Set(ids);
  if (REP_SEL_ALL.size > 2000) {
    // safety - bahut bada bulk change
    if (!confirm(`${REP_SEL_ALL.size.toLocaleString('en-IN')} rows select hue.\n\n` +
      `Itna bada bulk status change karein? (filter aur tight kar sakte ho)`)) {
      REP_SEL_ALL = new Set();
      if (msg) msg.textContent = 'Cancel - koi row select nahi hui';
      if (btn) btn.disabled = false;
      return;
    }
  }
  // current page ke checkboxes bhi tick kar do
  const st = ls('reports');
  st.ids.forEach(id => { if (REP_SEL_ALL.has(id)) st.sel.add(id); });
  lsWireChecks('reports');
  if (msg) {
    msg.textContent = REP_SEL_ALL.size
      ? `${REP_SEL_ALL.size.toLocaleString('en-IN')} row select hai (saare filtered rows)`
      : 'Koi row nahi mili';
  }
  if (btn) btn.disabled = false;
}

function repClearSelAll() {
  REP_SEL_ALL = new Set();
  const msg = $('#repSelAllMsg');
  if (msg) msg.textContent = '';
}

function repFilterParams() {
  const out = {};
  Object.keys(REP_FILTERS).forEach(k => {
    const v = (REP_FILTERS[k] || '').trim();
    if (v) out[k] = v;
  });
  return out;
}

function repFilterSyncUI() {
  const set = (id, v) => {
    const el = $('#' + id);
    if (el && el.value !== (v || '')) el.value = v || '';
  };
  set('repFilterOutcome', REP_FILTERS.outcome);
  set('repFilterWho', REP_FILTERS.who);
  set('repFilterHub', REP_FILTERS.hub);
  set('repFilterFrom', REP_FILTERS.date_from);
  set('repFilterTo', REP_FILTERS.date_to);
  set('repSort', REP_FILTERS.sort);
  const dirEl = $('#repSortDir');
  if (dirEl) dirEl.value = REP_FILTERS.dir || 'desc';
  const hideBtn = $('#repHideDone');
  if (hideBtn) {
    const on = !!REP_FILTERS.hide;
    hideBtn.classList.toggle('primary', on);
    hideBtn.classList.toggle('ghost', !on);
    hideBtn.textContent = on
      ? '✅ Show delivered + cancelled'
      : '🚫 Hide delivered + cancelled';
    hideBtn.title = on
      ? 'Abhi DELIVERED + CANCELLED orders CHHUPE hain - click karke wapas dikhao'
      : 'Click karo - saare delivered + cancelled orders chhup jayenge';
  }
  const n = Object.keys(REP_FILTERS).filter(k =>
    k !== 'sort' && k !== 'dir' && REP_FILTERS[k]).length;
  const chip = $('#repFilterCount');
  if (chip) chip.textContent = n ? `${n} filter(s) lage` : '';
}

function repReload() {
  ls('reports').page = 1;
  ls('reports').sel.clear();
  repClearSelAll();
  repFilterSyncUI();
  loadReports(REP_TAB);
}

async function repSetStatus(ids, note) {
  const list = (ids || []).filter(x => x);
  if (!list.length) { toast('Pehle lead(s) choose karo', 'bad'); return false; }
  const st = (($('#repStatusSel') || {}).value || '').trim();
  if (!st) { toast('Pehle status choose karo', 'bad'); return false; }
  const lbl = REP_STATUS_LABEL[st] || st;
  // ⚠️ (12-Dec round-25) FORCE - delivered/cancelled lead ko bhi
  //    "NEW / Blank" (change to fresh) kholne ke liye. Server par POD
  //    record bhi 'reopened' ho jata hai (COD settlement se hat jata hai).
  const force = !!((($('#repStatusForce') || {}).checked));
  let ask = `${list.length} lead(s) ka status "${lbl}" kar dein?\n\n` +
    `(Ye hamara status hai - TMS ka delivery/cancellation status alag hai.)`;
  if (st === 'blank') {
    ask = `${list.length} lead(s) ka status BLANK kar dein?\n\n` +
      `Iska matlab: lead ka status hat jayega aur wahi lead\n` +
      `TELECALLER KE QUEUE ME WAPAS AA JAYEGI (dobara call ho sakti hai).\n` +
      (force
        ? `(FORCE ON: delivered lead bhi khol diya jayega - uska COD\n` +
          `settlement se hat jayega aur POD record "reopened" ho jayega.)`
        : `(Jo lead deliver ho chuki hai wo blank nahi hogi -\n` +
          `checkbox "Force - delivered bhi khol do" ON karo.)`);
  }
  if (!confirm(ask)) return false;
  const msg = $('#repStatusMsg');
  if (msg) { msg.className = 'hint'; msg.textContent = 'Saving…'; }
  try {
    const _call = (f) => api('/api/lead-status', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ids: list, status: st, force: f,
        note: note || ('Admin correction - Call Reports (' + lbl + ')'),
      }),
    });
    let r = await _call(force);
    if (!r.ok) throw new Error(r.error || 'fail');
    let n = Number(r.updated != null ? r.updated : list.length);
    let sk = Number(r.skipped || 0);
    // ⚠️ (18-Dec round-77) "DIRECT DELETE" - Blank par delivered/terminal
    //    lead SKIP ho gayi to khud poochh kar FORCE se khol do (pehle
    //    chhota message miss ho jata tha aur lagta tha kaam nahi hua).
    if (st === 'blank' && sk > 0 && !force) {
      if (confirm(`${sk} lead(s) DELIVERED/terminal hain — unhe bhi ` +
        `FORCE se khol dein?\n\n(COD settlement adjust hoga — jo ` +
        `delivered mark galti se hua tha)`)) {
        r = await _call(true);
        if (!r.ok) throw new Error(r.error || 'force fail');
        n = Number(r.updated != null ? r.updated : list.length);
        sk = Number(r.skipped || 0);
      }
    }
    if (msg) {
      msg.className = 'hint';
      msg.textContent = `✓ ${n.toLocaleString('en-IN')} lead(s) → ${lbl}` +
        (sk ? ` · ${sk} skip (deliver ho chuki hai)` : '');
    }
    toast(`${n.toLocaleString('en-IN')} lead status → ${lbl}` +
      (sk ? ` · ${sk} skip` : ''), 'ok');
    loadReports();
    return true;
  } catch (e) {
    if (msg) { msg.className = 'hint'; msg.textContent = 'Fail: ' + e.message; }
    else toast('Fail: ' + e.message, 'bad');
    return false;
  }
}

async function repRevertStatus(ids) {
  const list = (ids || []).filter(x => x);
  if (!list.length) { toast('Pehle lead(s) choose karo', 'bad'); return false; }
  const ask = `${list.length} lead(s) ka LAST status change revert karein?\n\n` +
    `Purana status wapas set hoga (undo ki apni history bhi bachegi).\n` +
    `(Delivered / terminal lead par force chahiye.)`;
  if (!confirm(ask)) return false;
  const msg = $('#repStatusMsg');
  if (msg) { msg.className = 'hint'; msg.textContent = 'Reverting…'; }
  try {
    const r = await api('/api/lead-status/revert', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ids: list,
        note: 'Admin undo - last status change revert kiya',
      }),
    });
    const n = Number(r.reverted || 0);
    const sk = Number(r.skipped || 0);
    const firstErr = (r.skipped_ids || []).filter(x => x && x.error)[0];
    if (!n && sk) throw new Error(firstErr ? firstErr.error : (r.error || 'fail'));
    if (msg) {
      msg.className = 'hint';
      msg.textContent = `⟲ ${n.toLocaleString('en-IN')} lead revert hua` +
        (sk ? ` · ${sk} skip${firstErr ? ' (' + firstErr.error + ')' : ''}` : '');
    }
    toast(`⟲ ${n.toLocaleString('en-IN')} lead ka status revert hua` +
      (sk ? ` · ${sk} skip` : ''), 'ok');
    loadReports();
    return true;
  } catch (e) {
    if (msg) { msg.className = 'hint'; msg.textContent = 'Fail: ' + e.message; }
    else toast('Fail: ' + e.message, 'bad');
    return false;
  }
}

async function loadReports(tab) {
  const _newTab = tab || REP_TAB;
  if (_newTab !== REP_TAB) {
    // tab badla -> purana selection reset (alag tab ke rows)
    REP_SEL_ALL = new Set();
    ls('reports').sel.clear();
    repClearSelAll();
  }
  REP_TAB = _newTab;
  const cfg = REP_TABS[REP_TAB];
  const tb = $('#repTbl tbody');
  const withAction = !!cfg.action;
  // ── sortable headers (click = asc / desc toggle) ─────────────────────
  const sortKey = REP_FILTERS.sort || '';
  const sortDir = REP_FILTERS.dir || 'desc';
  $('#repHead').innerHTML =
    '<th class="sel"><input type="checkbox" class="ls-all" data-lskey="reports"></th>' +
    cfg.cols
      .map(c => {
        const cls = c[2] === 'num' ? 'num' : (c[2] || '');
        const on = sortKey === c[0];
        const arrow = on ? (sortDir === 'asc' ? ' ↑' : ' ↓') : '';
        return `<th class="${cls} sortable" data-sort="${esc(c[0])}" ` +
          `title="Click = sort (ascending / descending)">${esc(c[1])}${arrow}</th>`;
      }).join('') +
    (withAction ? '<th>Status</th>' : '');
  tb.innerHTML = '<tr><td colspan="10" class="dim pad">Loading…</td></tr>';
  $$('.view [data-rep]').forEach(b =>
    b.classList.toggle('primary', b.dataset.rep === REP_TAB));
  try {
    const q = (($('#repSearch') || {}).value || '').trim();
    const extra = repFilterParams();
    if (q) extra.q = q;
    const r = await api(cfg.url + '?' + lsParams('reports', extra));
    const rows = r.rows || [];
    $('#repSub').textContent =
      `${Number(r.total || 0).toLocaleString('en-IN')} rows · ${REP_TAB} report` +
      (r.stats ? ` · ${r.stats.total_calls || 0} calls by ` +
        `${(r.stats.per_user || []).length} telecallers` : '');
    const sc = r.status_counts || {};
    // ── TEAM CHANGES tab: apne KPIs (calls / delivery / admin edits) ────
    let kp;
    if (REP_TAB === 'changes') {
      const kindCount = k => rows.filter(x => (x.kind || '') === k).length;
      const people = new Set(rows.map(x => x.who || '').filter(Boolean));
      kp = [
        ['Total changes', Number(r.total || rows.length || 0),
          'team + admin ke updates', 'info'],
        ['Calls (TC)', kindCount('call'), 'telecaller ke call logs', 'purple'],
        ['Delivery (DP)', kindCount('delivery'), 'delivery boy ke updates', 'ok'],
        ['Status', kindCount('status'), 'lead status change', 'warn'],
        ['Change to Fresh', kindCount('status_reopen'),
          'galti wala delivered wapas fresh', 'purple'],
        ['Admin edits', kindCount('status_edit'), 'admin ke correction', 'bad'],
        ['People', people.size, 'jitne logon ne change kiya', ''],
      ];
    } else {
      kp = [
        ['Confirmed', sc.confirmed || 0, 'sent to the delivery boy', 'purple'],
        ['Delivered', sc.delivered || 0, 'marked delivered', 'ok'],
        ['Not Delivered', sc.not_delivered || 0, 'call failed', 'warn'],
        ['Cancelled', sc.cancelled || 0, 'order cancelled', 'bad'],
        ['Called', sc.called || 0, 'call logged', 'info'],
        ['Calls', (r.stats && r.stats.total_calls) || 0, 'total attempts', ''],
      ];
    }
    $('#repKpis').innerHTML = kp.map(c => `
      <div class="kpi ${c[3]}">
        <div class="kpi-label">${esc(c[0])}</div>
        <div class="kpi-val">${esc(c[1])}</div>
        <div class="kpi-sub">${esc(c[2])}</div>
      </div>`).join('');
    const bc = $('#badgeCalls');
    if (bc) bc.textContent = (r.stats && r.stats.total_calls) || rows.length;
    tb.innerHTML = rows.map(row => `<tr${row.tracking_id
      ? ` data-sid="${esc(row.tracking_id)}"` : ''}>
      <td class="sel">${row.tracking_id
        ? `<input type="checkbox" class="ls-row" data-lskey="reports"
             data-sid="${esc(row.tracking_id)}">` : ''}</td>
      ${cfg.cols.map(c => {
        const v = row[c[0]];
        const cls = c[2] === 'num' ? 'num' : (c[2] || '');
        // status column hamesha HAMARA status (friendly label)
        let out = v;
        if (c[0] === 'status' || c[0] === 'lead_status' ||
            c[0] === 'filter_status') {
          out = REP_STATUS_LABEL[v] || v;
        }
        return `<td class="${cls}">${esc(out == null || out === '' ? '—' : out)}</td>`;
      }).join('')}${(withAction && row.tracking_id)
        ? `<td>${(REP_TAB === 'changes' && /status/.test(row.kind || ''))
            ? `<button class="btn sm ghost" data-rep-undo="${esc(row.tracking_id)}"
                 title="Is lead ka last status change revert karo">Undo</button>` : ''}
             <button class="btn sm ghost" data-rep-set="${esc(row.tracking_id)}"
             title="Is lead ka status change karo">Change</button></td>` : ''}</tr>`).join('') ||
      '<tr><td colspan="10" class="dim pad">No data</td></tr>';
    lsSetIds('reports', rows.map(x => x.tracking_id).filter(Boolean));
    lsWireChecks('reports');
    lsPager('reports', r);
    // ── sortable column headers (ascending / descending) ────────────────
    $$('#repHead th[data-sort]').forEach(th => th.onclick = () => {
      const k = th.dataset.sort;
      if (REP_FILTERS.sort === k) {
        REP_FILTERS.dir = REP_FILTERS.dir === 'asc' ? 'desc' : 'asc';
      } else {
        REP_FILTERS.sort = k;
        REP_FILTERS.dir = 'asc';
      }
      repReload();
    });
    // ── "who" filter dropdown - is page ke logon se bharo ───────────────
    const whoSel = $('#repFilterWho');
    if (whoSel) {
      const cur = REP_FILTERS.who;
      const whoKeys = ['name', 'who', 'marked_by_name', 'cancelled_by_name',
                       'confirmed_by_name', 'tc_name', 'dp_name'];
      const names = [...new Set(rows.flatMap(x => whoKeys
        .map(k => x[k]).filter(Boolean).map(v => String(v))))]
        .sort();
      whoSel.innerHTML = '<option value="">— sabhi —</option>' +
        names.map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join('');
      whoSel.value = cur || '';
      if (cur && !names.includes(cur)) {
        whoSel.innerHTML += `<option value="${esc(cur)}">${esc(cur)}</option>`;
        whoSel.value = cur;
      }
    }
    $$('#repTbl tbody tr[data-sid]').forEach(tr => tr.onclick = () =>
      openShipment(tr.dataset.sid));
    $$('#repTbl tbody button[data-rep-set]').forEach(b => b.onclick = ev => {
      ev.stopPropagation();
      repSetStatus([b.dataset.repSet]);
    });
    $$('#repTbl tbody button[data-rep-undo]').forEach(b => b.onclick = ev => {
      ev.stopPropagation();
      repRevertStatus([b.dataset.repUndo]);
    });
    const ex = $('#repExport');
    if (ex) ex.href = cfg.url;
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="10" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

/* ── HR ── */
async function loadHR() {
  const tb = $('#hrTbl tbody');
  tb.innerHTML = '<tr><td colspan="9" class="dim pad">Loading…</td></tr>';
  try {
    const q = (($('#hrSearch') || {}).value || '').trim();
    const r = await api('/api/hr?' + lsParams('hr', {q: q}));
    const s = r.summary || {};
    $('#hrSub').textContent =
      `${s.total || 0} app users · ${s.working || 0} working · ` +
      `${s.live || 0} live · ${s.idle || 0} idle · ${s.offline || 0} offline`;
    const kp = [
      ['Team', s.total || 0, 'telecallers + delivery boys', 'info'],
      ['Working', s.working || 0, 'on a lead right now', 'ok'],
      ['Live', s.live || 0, 'app connected', 'purple'],
      ['Idle', s.idle || 0, 'connected, not working', 'warn'],
      ['Offline', s.offline || 0, 'not connected', 'bad'],
      ['Calls', s.calls_today || 0, 'logged calls', ''],
    ];
    $('#hrKpis').innerHTML = kp.map(c => `
      <div class="kpi ${c[3]}">
        <div class="kpi-label">${esc(c[0])}</div>
        <div class="kpi-val">${esc(c[1])}</div>
        <div class="kpi-sub">${esc(c[2])}</div>
      </div>`).join('');
    const bh = $('#badgeHR');
    if (bh) bh.textContent = s.total || 0;
    const stateChip = st => {
      const map = { working: 'ok', live: 'info', idle: 'warn', offline: 'gray' };
      return `<span class="chip ${map[st] || ''}">${esc(st || 'offline')}</span>`;
    };
    const rows = r.rows || [];
    tb.innerHTML = rows.map(u => `<tr>
      <td class="sel"><input type="checkbox" class="ls-row" data-lskey="hr"
        data-sid="${esc(u.mobile)}"></td>
      <td>${esc(u.name)}</td>
      <td class="mono dim">${esc(u.mobile)}</td>
      <td>${esc(u.role)}</td>
      <td>${stateChip(u.state)}</td>
      <td class="dim">${esc(u.last_seen || '—')}</td>
      <td class="num">${u.calls || 0}</td>
      <td class="num">${u.leads_touched || 0}</td>
      <td class="num">${u.open_leads || 0}</td>
      <td class="mono dim wrap">${esc(u.current_lead || '—')}</td>
    </tr>`).join('') || '<tr><td colspan="10" class="dim pad">No app users yet</td></tr>';
    lsSetIds('hr', rows.map(u => u.mobile));
    lsWireChecks('hr');
    lsPager('hr', r);
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="10" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

/* HR list se app accounts delete karo */
async function deleteAppAccounts() {
  const ids = Array.from(ls('hr').sel);
  if (!ids.length) { toast('Select rows first', 'bad'); return; }
  if (!confirm(`Remove the app account of ${ids.length} person(s)?\n\n` +
    `They will not be able to sign in any more. The team list and the ` +
    `shipment data stay as they are.`)) return;
  try {
    for (const m of ids) {
      await api('/api/app/users/' + encodeURIComponent(m), {method: 'DELETE'});
    }
    toast('App accounts removed', 'ok');
    ls('hr').sel.clear();
    loadHR();
    loadAppAccess();
  } catch (e) { toast('Fail: ' + e.message, 'bad'); }
}

/* ── APP ACCESS (delivery boy + telecaller app accounts) ── */
let AA_TEAM = [];

async function loadAppAccess() {
  const tb = $('#aaTbl tbody');
  if (!tb) return;
  tb.innerHTML = '<tr><td colspan="6" class="dim pad">Loading…</td></tr>';
  try {
    const r = await api('/api/app/users');
    AA_TEAM = r.team || [];
    const sum = r.summary || {};
    const q = (($('#aaSearch') || {}).value || '').trim().toLowerCase();
    const f = (($('#aaFilter') || {}).value || 'all');
    let rows = AA_TEAM.filter(t => {
      if (q && !((t.name || '') + ' ' + (t.mobile || '')).toLowerCase().includes(q))
        return false;
      if (f === 'missing') return !t.has_account;
      if (f === 'dp') return t.role === 'dp' || t.role === 'both';
      if (f === 'tc') return t.role === 'tc' || t.role === 'both';
      if (f === 'inactive') return t.member_active === false;
      return true;
    });
    const info = $('#aaInfo');
    if (info) {
      info.textContent = `${sum.accounts || 0} app account(s) · ` +
        `${sum.without_account || 0} team member(s) not connected yet · ` +
        `${sum.inactive || 0} inactive`;
    }
    lsClientPager('appaccess', rows, (page) => {
      tb.innerHTML = page.map(t => {
        const app = APP_FOR_ROLE[t.role] || '—';
        const on = t.member_active !== false;
        return `<tr>
        <td>${esc(t.name || '—')}</td>
        <td class="mono dim">${esc(t.mobile || '—')}</td>
        <td>${esc(roleLabel(t.role))}</td>
        <td>${t.has_account
          ? (t.account_active === false
            ? '<span class="chip gray">inactive</span>'
            : '<span class="chip green">connected</span>')
          : '<span class="chip gray">not created</span>'}</td>
        <td>${on ? '<span class="chip ok">active</span>'
                 : '<span class="chip gray">inactive</span>'}</td>
        <td class="dim">${esc(t.last_seen || '—')}</td>
        <td><button class="btn sm ${t.has_account ? 'ghost' : 'primary'}"
          data-aa="${esc(t.mobile || '')}"
          data-name="${esc(t.name || '')}"
          data-role="${esc(t.role || 'tc')}">
          ${t.has_account ? 'Reset password' : 'Connect'}</button>
          <button class="btn sm ghost" data-aa-active="${esc(t.mobile || '')}"
            data-on="${on ? '1' : '0'}">${on ? 'Make inactive' : 'Make active'}</button>
          ${t.has_account ? `<button class="btn sm ghost" data-aa-del="${
            esc(t.mobile || '')}">Remove</button>` : ''}</td>
      </tr>`;
      }).join('') || '<tr><td colspan="7" class="dim pad">Nobody here</td></tr>';
    });
    $$('#aaTbl button[data-aa-del]').forEach(b => b.onclick = async () => {
      if (!confirm('Remove the app account of ' + b.dataset.aaDel +
        '? The person will not be able to sign in any more.')) return;
      try {
        await api('/api/app/users/' + encodeURIComponent(b.dataset.aaDel),
          { method: 'DELETE' });
        toast('App account removed', 'ok');
        loadAppAccess();
        loadHR();
      } catch (e) { toast('Fail: ' + e.message, 'bad'); }
    });
    $$('#aaTbl button[data-aa-active]').forEach(b => b.onclick = async () => {
      const on = b.dataset.on === '1';
      try {
        const r = await api('/api/team/active', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({mobile: b.dataset.aaActive, active: !on})
        });
        if (!r.ok) { toast(r.error || 'Fail', 'bad'); return; }
        toast(on ? 'Person made inactive' : 'Person made active', 'ok');
        loadAppAccess();
        loadHR();
        loadRoutes();
      } catch (e) { toast('Fail: ' + e.message, 'bad'); }
    });
    $$('#aaTbl button[data-aa]').forEach(b => b.onclick = () => {
      $('#aaTitle').textContent = b.dataset.name
        ? `App access — ${b.dataset.name}` : 'Connect app account';
      $('#aaSub').textContent = b.dataset.mobile;
      $('#aaName').value = b.dataset.name || '';
      $('#aaMobile').value = b.dataset.mobile || '';
      $('#aaRole').value = b.dataset.role || 'tc';
      $('#aaPass').value = '';
      $('#aaMsg').className = 'msg';
      $('#aaMsg').textContent = '';
      $('#aaModal').classList.remove('hidden');
    });
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="7" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

/* ══ BULK IMPORT (50k - 1 lakh tracking IDs, background) ══════════════ */
let BI_TIMER = null;

function biIdsFromText() {
  const raw = ($('#biIds') || {}).value || '';
  // TSV (Excel ka paste) me sirf pehla column (ID) lena hai
  let parts;
  if (raw.indexOf('\n') === -1 && raw.indexOf('\r') === -1 &&
      raw.indexOf('\t') !== -1) {
    parts = raw.split('\t');
  } else {
    parts = raw.split(/\r?\n/);
  }
  const seen = new Set();
  const out = [];
  for (const l of parts) {
    const t = l.split(',')[0].split('\t')[0].trim().replace(/^["']|["']$/g, '');
    if (!t || seen.has(t)) continue;
    seen.add(t);
    out.push(t);
  }
  return out;
}

function biRender(st) {
  const wrap = $('#biProgress');
  if (!wrap) return;
  const total = st.total || 0;
  const multi = st.multi_done || 0;
  const detail = st.detail_done || 0;
  const phase = st.phase || 'idle';
  const withDetail = !!st.with_detail;
  let pct = 0;
  if (total) {
    if (phase === 'detail' || (withDetail && multi >= total)) {
      const dTotal = st.multi_found || st.detail_total || 0;
      pct = 80 + (dTotal ? 20 * Math.min(1, detail / dTotal) : 0);
    } else {
      pct = 80 * Math.min(1, multi / total);
    }
  }
  if (st.status === 'done') pct = 100;
  wrap.classList.remove('hidden');
  const bar = $('#biBar');
  if (bar) bar.style.width = pct.toFixed(1) + '%';
  const bw = $('#biBarWrap');
  if (bw) {
    bw.classList.toggle('done', st.status === 'done');
    bw.classList.toggle('paused', st.status === 'paused' || st.status === 'error');
  }
  const kp = [
    ['Status', st.status || 'idle', phase === 'multi'
      ? 'bulk status (multi-track)' : phase === 'detail'
        ? 'customer detail' : '', st.status === 'done' ? 'ok'
      : st.status === 'running' ? 'info' : st.status === 'paused' ? 'warn' : ''],
    ['Tracking IDs', total.toLocaleString('en-IN'), 'in the list', ''],
    ['Searched', multi.toLocaleString('en-IN'),
      pct.toFixed(0) + '% complete', 'info'],
    ['Found', (st.multi_found || 0).toLocaleString('en-IN'),
      'shipments saved', 'ok'],
    ['Saved new', (st.saved_new || 0).toLocaleString('en-IN'),
      (st.saved_updated || 0).toLocaleString('en-IN') + ' updated', 'purple'],
    ['Errors', (st.errors || 0).toLocaleString('en-IN'),
      'not found / failed', st.errors ? 'warn' : ''],
  ];
  if (withDetail) {
    kp.push(['Customer details', (detail || 0).toLocaleString('en-IN'),
      'names / addresses fetched', 'purple']);
  }
  const box = $('#biStats');
  if (box) {
    box.innerHTML = kp.map(c => `
      <div class="kpi ${c[3]}">
        <div class="kpi-label">${esc(c[0])}</div>
        <div class="kpi-val">${esc(c[1])}</div>
        <div class="kpi-sub">${esc(c[2])}</div>
      </div>`).join('');
  }
}

async function biPoll() {
  try {
    const r = await api('/api/bulk-import');
    const st = r.import || {};
    biRender(st);
    const msg = $('#biMsg');
    if (msg) {
      if (st.status === 'running') {
        msg.className = 'msg show';
        msg.textContent = 'Bulk search is running — data is added to ' +
          'All Shipments chunk by chunk. Closing this page does not stop ' +
          'it (it is a background job).';
      } else if (st.status === 'done') {
        msg.className = 'msg ok show';
        msg.textContent = 'Bulk search complete — ' +
          (st.multi_found || 0).toLocaleString('en-IN') +
          ' shipment(s) added to All Shipments.';
        stopBiPoll();
      } else if (st.status === 'paused') {
        msg.className = 'msg warn show';
        msg.textContent = (st.error || 'Bulk search paused') +
          ' — press Resume when the relay / VPN is back.';
        stopBiPoll();
      } else if (st.status === 'error') {
        msg.className = 'msg bad show';
        msg.textContent = st.error || 'Bulk search failed';
        stopBiPoll();
      }
    }
  } catch (e) { console.error("poll fail: " + e.message); /* poll fail - agli baar try hogi */ }
}

function startBiPoll() {
  stopBiPoll();
  biPoll();
  BI_TIMER = setInterval(biPoll, 5000);
}

function stopBiPoll() {
  if (BI_TIMER) { clearInterval(BI_TIMER); BI_TIMER = null; }
}

async function biStart() {
  const msg = $('#biMsg');
  const btn = $('#biStart');
  const ids = biIdsFromText();
  if (!ids.length) {
    msg.className = 'msg bad show';
    msg.textContent = 'The tracking ID list is empty — paste the IDs or upload a file.';
    return;
  }
  btn.disabled = true;
  msg.className = 'msg show';
  msg.textContent = 'Sending the list (' + ids.length.toLocaleString('en-IN') +
    ' IDs)…';
  try {
    const r = await api('/api/bulk-import', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ids: ids, with_detail: $('#biDetail').checked }),
    });
    if (!r.ok) {
      msg.className = 'msg bad show';
      msg.textContent = r.error || 'The bulk search could not be started';
      btn.disabled = false;
      return;
    }
    msg.className = 'msg ok show';
    msg.textContent = 'Bulk search started — ' + (r.total || ids.length).toLocaleString('en-IN') +
      ' IDs will be searched in the background.';
    biRender(r.import || {});
    startBiPoll();
    setTimeout(() => { btn.disabled = false; }, 2000);
  } catch (e) {
    msg.className = 'msg bad show';
    msg.textContent = e.message;
    btn.disabled = false;
  }
}

async function biCancel() {
  const msg = $('#biMsg');
  try {
    const r = await api('/api/bulk-import/cancel', { method: 'POST' });
    biRender(r.import || {});
    msg.className = 'msg warn show';
    msg.textContent = 'Bulk search stopped. Everything already saved stays in All Shipments.';
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  }
}

async function biResume() {
  const msg = $('#biMsg');
  try {
    const r = await api('/api/bulk-import/resume', { method: 'POST' });
    if (!r.ok) {
      msg.className = 'msg bad show';
      msg.textContent = r.error || 'The bulk search could not be resumed';
      return;
    }
    msg.className = 'msg show';
    msg.textContent = 'Bulk search is running again…';
    biRender(r.import || {});
    startBiPoll();
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  }
}

async function biClear() {
  const msg = $('#biMsg');
  try {
    await api('/api/bulk-import/clear', { method: 'POST' });
    const p = $('#biProgress');
    if (p) p.classList.add('hidden');
    const c = $('#biCount');
    if (c) c.textContent = '';
    msg.className = 'msg ok show';
    msg.textContent = 'Bulk search history cleared.';
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  }
}

async function biFilePicked(ev) {
  const f = (ev.target.files || [])[0];
  if (!f) return;
  const c = $('#biCount');
  try {
    const txt = await f.text();
    const ta = $('#biIds');
    if (ta) ta.value = txt;
    const n = biIdsFromText().length;
    if (c) c.textContent = f.name + ' — ' + n.toLocaleString('en-IN') + ' IDs loaded';
    biAutoSave();               // file upload = auto-save bhi
  } catch (e) {
    if (c) c.textContent = 'The file could not be read: ' + e.message;
  }
}

/* ══ BULK LIST: AUTO-SAVE + SAVED LISTS ═══════════════════════════════
   50k-1 lakh ki list bahut badi hoti hai - dobara paste karna mushkil
   hota hai. Isliye list server par apne aap save hoti hai (private
   storage) aur page kholte hi wapas aa jaati hai. User chahe to naam
   dekar bhi save kar sakta hai.                                     */
let BI_SAVE_TIMER = null;
let BI_LAST_SAVED = '';

function biAutoSave() {
  const ta = $('#biIds');
  if (!ta) return;
  const text = ta.value || '';
  if (!text.trim()) return;
  if (BI_SAVE_TIMER) clearTimeout(BI_SAVE_TIMER);
  BI_SAVE_TIMER = setTimeout(async () => {
    const ids = biIdsFromText();
    if (!ids.length) return;
    const key = ids.length + ':' + ids[0] + ':' + ids[ids.length - 1];
    if (key === BI_LAST_SAVED) return;
    try {
      const r = await api('/api/bulk-draft/auto', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ids: ids, mode: 'tracking' }),
      });
      BI_LAST_SAVED = key;
      const hint = $('#biAutoHint');
      if (hint) {
        hint.textContent = 'Auto-saved · ' +
          (r.count || ids.length).toLocaleString('en-IN') + ' IDs · ' +
          (r.updated || '');
      }
      const c = $('#biCount');
      if (c && !c.textContent) {
        c.textContent = ids.length.toLocaleString('en-IN') + ' IDs in the list';
      }
    } catch (e) { /* save fail hua to agli baar try hoga */ }
  }, 2500);
}

function blMsg(text, cls) {
  const m = $('#blMsg');
  if (!m) return;
  m.className = 'msg ' + (cls || 'show');
  m.textContent = text;
}

function blRenderLists(lists, mode, tableId, hintId) {
  const tb = $(tableId || '#blTbl');
  const hint = $(hintId || '#blHint');
  const rows = (lists || []).filter(x => !mode || (x.mode || 'tracking') === mode);
  if (hint) {
    hint.textContent = rows.length
      ? rows.length + ' saved list(s)'
      : 'No named list yet';
  }
  if (!tb) return;
  const what = mode === 'bag' ? 'bag IDs' : 'IDs';
  tb.querySelector('tbody').innerHTML = rows.map(x => `
    <tr>
      <td><b>${esc(x.name || '')}</b></td>
      <td class="num">${esc((x.count || 0).toLocaleString('en-IN'))}</td>
      <td class="dim">${esc(x.created || '')}</td>
      <td class="row-end" style="justify-content:flex-end;gap:7px">
        <button class="btn ghost sm" data-bl-load="${esc(x.id || '')}">Load</button>
        <button class="btn ghost sm" data-bl-del="${esc(x.id || '')}">Delete</button>
      </td>
    </tr>`).join('') || '<tr><td colspan="4" class="muted">No named list yet — ' +
    'paste your ' + what + ' above and press “Save”.</td></tr>';
  tb.querySelectorAll('[data-bl-load]').forEach(b => {
    b.onclick = () => blLoad(b.getAttribute('data-bl-load'), mode);
  });
  tb.querySelectorAll('[data-bl-del]').forEach(b => {
    b.onclick = () => blDelete(b.getAttribute('data-bl-del'));
  });
}

async function loadBulkSection() {
  // 1) auto-saved list wapas lao (agar textarea khaali hai)
  const ta = $('#biIds');
  try {
    const r = await api('/api/bulk-draft');
    const auto = r.auto || {};
    blRenderLists(r.lists || [], 'tracking', '#blTbl', '#blHint');
    blRenderLists(r.lists || [], 'bag', '#bbTbl', '#bbListsHint');
    const hint = $('#biAutoHint');
    if (hint) {
      hint.textContent = auto.count
        ? 'Auto-saved · ' + Number(auto.count).toLocaleString('en-IN') +
          ' IDs · ' + (auto.updated || '')
        : 'Auto-save: on (nothing saved yet)';
    }
    if (ta && !ta.value.trim() && auto.count) {
      const t = await api('/api/bulk-draft/auto');
      if (t && t.text) {
        ta.value = t.text;
        const c = $('#biCount');
        if (c) c.textContent = Number(t.count || 0).toLocaleString('en-IN') +
          ' IDs restored from auto-save';
      }
    }
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
  // 2) chal raha hua import ka progress dikhao
  try {
    const r = await api('/api/bulk-import');
    const st = r.import || {};
    if (st.status && st.status !== 'idle') {
      biRender(st);
      if (st.status === 'running') startBiPoll();
    }
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
  // 3) super bulk bag IDs - auto draft + chal raha hua job
  await loadBulkBags();
}

async function blSave() {
  const ta = $('#biIds');
  const nameEl = $('#blName');
  const ids = biIdsFromText();
  if (!ids.length) {
    blMsg('There is no list to save — paste the tracking IDs first.', 'bad show');
    return;
  }
  const name = (nameEl && nameEl.value || '').trim() ||
    ('List · ' + new Date().toLocaleString('en-IN'));
  try {
    const r = await api('/api/bulk-draft/list', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: name, ids: ids, mode: 'tracking' }),
    });
    if (!r.ok) {
      blMsg(r.error || 'Could not save the list', 'bad show');
      return;
    }
    if (nameEl) nameEl.value = '';
    blMsg('Saved “' + (r.list && r.list.name) + '” — ' +
      Number(r.list.count || 0).toLocaleString('en-IN') +
      ' IDs. You can load it any time.', 'ok show');
    await loadBulkSection();
  } catch (e) {
    blMsg(e.message, 'bad show');
  }
}

async function blLoad(id, mode) {
  const isBag = mode === 'bag';
  try {
    const r = await api('/api/bulk-draft/list/' + encodeURIComponent(id));
    if (!r.ok) {
      (isBag ? bbListsMsg : blMsg)((r.error || 'Could not load the list'),
        'bad show');
      return;
    }
    const ta = $(isBag ? '#bbIds' : '#biIds');
    if (ta) ta.value = r.text || '';
    const c = $(isBag ? '#bbCount' : '#biCount');
    if (c) c.textContent = Number(r.count || 0).toLocaleString('en-IN') +
      (isBag ? ' bag IDs loaded — press “Start bulk bag search” to run it'
        : ' IDs loaded — press “Start bulk search” to run it');
    (isBag ? bbListsMsg : blMsg)('Loaded “' + (r.name || '') + '”.', 'ok show');
    if (isBag) bbAutoSave();
    else biAutoSave();
  } catch (e) {
    (isBag ? bbListsMsg : blMsg)(e.message, 'bad show');
  }
}

async function blDelete(id) {
  if (!confirm('Delete this saved list? The shipments already searched stay.'))
    return;
  try {
    await api('/api/bulk-draft/list/' + encodeURIComponent(id),
      { method: 'DELETE' });
    blMsg('Saved list deleted.', 'ok show');
    await loadBulkSection();
  } catch (e) {
    blMsg(e.message, 'bad show');
  }
}

async function blForget() {
  if (!confirm('Forget the auto-saved list? (The shipments already searched '
    + 'stay in All Shipments.)')) return;
  try {
    await api('/api/bulk-draft/auto', { method: 'DELETE' });
    BI_LAST_SAVED = '';
    blMsg('Auto-saved list forgotten.', 'ok show');
    await loadBulkSection();
  } catch (e) {
    blMsg(e.message, 'bad show');
  }
}

/* ══ SUPER BULK BAG IDs (10,000+, background job) ══════════════════════ */
let BB_TIMER = null;
let BB_SAVE_TIMER = null;
let BB_LAST_SAVED = '';
let BB_DAILY_TIMER = null;

function bbIdsFromText(src) {
  let raw;
  if (typeof src === 'string' && src) {
    const el = (src.charAt(0) === '#') ? $(src) : null;
    raw = el ? (el.value || '') : src;
  } else {
    raw = ($('#bbIds') || {}).value || '';
  }
  let parts;
  if (raw.indexOf('\n') === -1 && raw.indexOf('\r') === -1 &&
      raw.indexOf('\t') !== -1) {
    parts = raw.split('\t');
  } else {
    parts = raw.split(/\r?\n/);
  }
  const seen = new Set();
  const out = [];
  for (const l of parts) {
    const t = l.split(',')[0].split('\t')[0].trim().replace(/^["']|["']$/g, '');
    if (!t || seen.has(t)) continue;
    // header row (bag_id / id / tracking_id) count me nahi aani chahiye
    const low = t.toLowerCase();
    if (low === 'bag_id' || low === 'bagid' || low === 'bag_tracking_id' ||
        low === 'bag' || low === 'id' || low === 'tracking_id') continue;
    seen.add(t);
    out.push(t);
  }
  return out;
}

function bbAutoSave() {
  const ta = $('#bbIds');
  if (!ta) return;
  const text = ta.value || '';
  if (!text.trim()) return;
  if (BB_SAVE_TIMER) clearTimeout(BB_SAVE_TIMER);
  BB_SAVE_TIMER = setTimeout(async () => {
    const ids = bbIdsFromText();
    if (!ids.length) return;
    const key = ids.length + ':' + ids[0] + ':' + ids[ids.length - 1];
    if (key === BB_LAST_SAVED) return;
    try {
      const r = await api('/api/bulk-draft/auto', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ids: ids, mode: 'bag' }),
      });
      BB_LAST_SAVED = key;
      const hint = $('#bbAutoHint');
      if (hint) {
        hint.textContent = 'Auto-saved · ' +
          (r.count || ids.length).toLocaleString('en-IN') +
          ' bag IDs · ' + (r.updated || '');
      }
      const c = $('#bbCount');
      if (c && !c.textContent) {
        c.textContent = ids.length.toLocaleString('en-IN') + ' bag IDs in the list';
      }
    } catch (e) { /* save fail hua to agli baar try hoga */ }
  }, 2500);
}

function bbListsMsg(text, cls) {
  const m = $('#bbListsMsg');
  if (!m) return;
  m.className = 'msg ' + (cls || 'show');
  m.textContent = text;
}

function bbRender(st) {
  const wrap = $('#bbProgress');
  if (!wrap) return;
  const total = st.total || 0;
  const done = st.done || 0;
  const phase = st.phase || 'idle';
  const shipTotal = st.ship_total || 0;
  const shipDone = st.ship_done || 0;
  const qs = st.queue_stats || {};
  const sqs = st.ship_queue_stats || {};
  let pct = 0;
  if (total) {
    if (phase === 'follow' || phase === 'detail' || phase === 'done') {
      pct = 80 + (shipTotal ? 20 * Math.min(1, shipDone / shipTotal) : 20);
    } else {
      pct = 80 * Math.min(1, done / total);
    }
  }
  if (st.status === 'done') pct = 100;
  wrap.classList.remove('hidden');
  const bar = $('#bbBar');
  if (bar) bar.style.width = pct.toFixed(1) + '%';
  const bw = $('#bbBarWrap');
  if (bw) {
    bw.classList.toggle('done', st.status === 'done');
    bw.classList.toggle('paused', st.status === 'paused' || st.status === 'error');
  }
  const kp = [
    ['Status', st.status || 'idle', phase === 'multi'
      ? 'checking bag IDs' : phase === 'follow'
        ? 'bag shipments' : phase === 'detail'
          ? 'customer detail' : '', st.status === 'done' ? 'ok'
      : st.status === 'running' ? 'info' : st.status === 'paused' ? 'warn' : ''],
    ['Bag IDs', total.toLocaleString('en-IN'), 'in the list', ''],
    ['Checked', done.toLocaleString('en-IN'),
      pct.toFixed(0) + '% complete', 'info'],
    ['Bags found', (st.found || 0).toLocaleString('en-IN'),
      'saved to the bag list', 'ok'],
    ['Shipments', shipDone ? shipDone.toLocaleString('en-IN') +
      ' / ' + shipTotal.toLocaleString('en-IN') : '—',
      'added to All Shipments', 'purple'],
    ['Not in TMS', (st.missing || 0).toLocaleString('en-IN'),
      'bag IDs TMS me nahi mile (download button se list lo)', st.missing ? 'warn' : ''],
    ['Unconfirmed', (st.unconfirmed || 0).toLocaleString('en-IN'),
      'TMS ne confirm nahi kiya - list dobara search karne par retry hote hain',
      st.unconfirmed ? 'warn' : ''],
    ['Re-check', (qs.recheck_ids || 0).toLocaleString('en-IN'),
      (qs.recheck || 0) + ' small chunk(s) - dobara check ho rahe hain',
      qs.recheck ? 'info' : ''],
    ['Queue', qs.total ? (qs.done || 0) + ' / ' + qs.total + ' chunks' : '—',
      (qs.pending || 0) + ' pending' + (qs.failed ?
        ', ' + qs.failed + ' failed' : ''), qs.failed ? 'warn' : ''],
    ['Ship queue', sqs.total ? (sqs.done || 0) + ' / ' + sqs.total + ' chunks'
      : '—', (sqs.pending || 0) + ' pending', ''],
    ['TMS calls', (st.calls || 0).toLocaleString('en-IN'),
      (st.split || 0) + ' chunk split(s)', ''],
    ['Next list', st.next_total ? st.next_total.toLocaleString('en-IN') : '—',
      st.next_total ? 'queued - starts after this search' : '',
      st.next_total ? 'info' : ''],
    ['Errors', (st.errors || 0).toLocaleString('en-IN'),
      'not found / failed', st.errors ? 'warn' : ''],
  ];
  const box = $('#bbStats');
  if (box) {
    box.innerHTML = kp.map(c => `
      <div class="kpi ${c[3]}">
        <div class="kpi-label">${esc(c[0])}</div>
        <div class="kpi-val">${esc(c[1])}</div>
        <div class="kpi-sub">${esc(c[2])}</div>
      </div>`).join('');
  }
}

async function bbPoll() {
  try {
    const r = await api('/api/bulk-bags');
    const st = r.bags || {};
    bbRender(st);
    const msg = $('#bbMsg');
    if (msg) {
      if (st.status === 'running') {
        msg.className = 'msg show';
        msg.textContent = 'The bulk bag search is running in the background — ' +
          'you can close this page, it keeps going. Saved bags appear in ' +
          'Bags and their shipments in All Shipments.' +
          (st.next_total ? ' A second list (' +
            st.next_total.toLocaleString('en-IN') + ' bag IDs) is queued and ' +
            'starts automatically when this one finishes.' : '');
      } else if (st.status === 'done') {
        msg.className = 'msg ok show';
        msg.textContent = 'Bulk bag search complete — ' +
          (st.found || 0).toLocaleString('en-IN') + ' bag(s) checked.' +
          (st.unconfirmed ? ' ' + (st.unconfirmed || 0).toLocaleString('en-IN') +
            ' bag ID(s) TMS ne confirm nahi kiye (Unconfirmed) - inhe list se ' +
            'dobara search kar sakte ho.' : '');
        stopBbPoll();
      } else if (st.status === 'paused') {
        msg.className = 'msg warn show';
        msg.textContent = (st.error || 'Bulk bag search paused') +
          ' — press Resume when the relay / VPN is back.';
        stopBbPoll();
      } else if (st.status === 'error') {
        msg.className = 'msg bad show';
        msg.textContent = st.error || 'Bulk bag search failed';
        stopBbPoll();
      }
    }
  } catch (e) { console.error("poll fail: " + e.message); /* poll fail - agli baar try hogi */ }
}

function startBbPoll() {
  stopBbPoll();
  bbPoll();
  BB_TIMER = setInterval(bbPoll, 6000);
}

function stopBbPoll() {
  if (BB_TIMER) { clearInterval(BB_TIMER); BB_TIMER = null; }
}

async function bbStart() {
  const msg = $('#bbMsg');
  const btn = $('#bbStart');
  const ids = bbIdsFromText();
  if (!ids.length) {
    msg.className = 'msg bad show';
    msg.textContent = 'The bag ID list is empty — paste the bag IDs or upload a file.';
    return;
  }
  btn.disabled = true;
  msg.className = 'msg show';
  msg.textContent = 'Sending the bag list (' + ids.length.toLocaleString('en-IN') +
    ' bag IDs)…';
  try {
    const r = await apiRetry('/api/bulk-bags', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        bag_ids: ids,
        with_shipments: ($('#bbShip') || {}).checked !== false,
        with_detail: !!($('#bbDetail') || {}).checked,
      }),
    });
    if (!r.ok) {
      msg.className = 'msg bad show';
      msg.textContent = r.error || 'The bulk bag search could not be started';
      btn.disabled = false;
      return;
    }
    // pehle se ek search chal raha hai -> nayi list "next" me queue hui
    if (r.queued) {
      msg.className = 'msg warn show';
      msg.textContent = 'A bulk bag search is already running. This list (' +
        (r.next_total || ids.length).toLocaleString('en-IN') +
        ' bag IDs) is queued - it starts automatically when the current ' +
        'search finishes.';
      bbRender(r.bags || {});
      startBbPoll();
      btn.disabled = false;
      return;
    }
    // bilkul wahi list pehle se chal rahi hai
    if (r.already) {
      msg.className = 'msg warn show';
      msg.textContent = 'This exact list is already being searched (' +
        ((r.bags && r.bags.total) || ids.length).toLocaleString('en-IN') +
        ' bag IDs) - nothing new was started.';
      bbRender(r.bags || {});
      startBbPoll();
      btn.disabled = false;
      return;
    }
    msg.className = 'msg ok show';
    msg.textContent = 'Bulk bag search started — ' +
      (r.total || ids.length).toLocaleString('en-IN') +
      ' bag IDs will be checked in the background.';
    bbRender(r.bags || {});
    startBbPoll();
    setTimeout(() => { btn.disabled = false; }, 2000);
  } catch (e) {
    msg.className = 'msg bad show';
    msg.textContent = e.message;
    btn.disabled = false;
  }
}

async function bbCancel() {
  const msg = $('#bbMsg');
  try {
    const r = await api('/api/bulk-bags/cancel', { method: 'POST' });
    bbRender(r.bags || {});
    msg.className = 'msg warn show';
    msg.textContent = 'Bulk bag search stopped. Everything already saved stays.';
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  }
}

async function bbResume() {
  const msg = $('#bbMsg');
  try {
    const r = await api('/api/bulk-bags/resume', { method: 'POST' });
    if (!r.ok) {
      msg.className = 'msg bad show';
      msg.textContent = r.error || 'The bulk bag search could not be resumed';
      return;
    }
    msg.className = 'msg show';
    msg.textContent = 'Bulk bag search is running again…';
    bbRender(r.bags || {});
    startBbPoll();
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  }
}

async function bbClear() {
  const msg = $('#bbMsg');
  try {
    await api('/api/bulk-bags/clear', { method: 'POST' });
    const p = $('#bbProgress');
    if (p) p.classList.add('hidden');
    const c = $('#bbCount');
    if (c) c.textContent = '';
    msg.className = 'msg ok show';
    msg.textContent = 'Bulk bag search history cleared.';
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  }
}

// ── DAILY 5K AUTO-RUN ───────────────────────────────────────────────────
async function bbDailyPause() {
  const msg = $('#bbDailyMsg');
  const btn = $('#bbDailyPause');
  const st = $('#bbDailyStats');
  const isPaused = btn && (btn.dataset.on === '1');
  btn.disabled = true;
  msg.className = 'msg show';
  msg.textContent = isPaused ? 'Resuming the daily auto-run…'
                             : 'Pausing the daily auto-run…';
  try {
    const r = await api('/api/bulk-bags/daily', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pause: !isPaused }),
    });
    if (!r.ok) {
      msg.className = 'msg bad show';
      msg.textContent = r.error || 'could not change the daily setting';
      btn.disabled = false;
      return;
    }
    msg.className = 'msg ok show';
    msg.textContent = r.paused
      ? 'Daily auto-run is paused — nothing will start on its own.'
      : 'Daily auto-run is active again.';
    await bbDailyStatus();
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  }
  btn.disabled = false;
}

async function bbDailyStatus() {
  const st = $('#bbDailyStats');
  if (!st) return;
  try {
    const r = await api('/api/bulk-bags/daily');
    if (!r.ok) {
      st.textContent = r.error || 'could not read the daily status';
      return;
    }
    st.textContent = 'Master list: ' + (r.master || 0).toLocaleString('en-IN') +
      ' · processed: ' + (r.done || 0).toLocaleString('en-IN') +
      ' · pending: ' + (r.pending || 0).toLocaleString('en-IN') +
      ' · per day: ' + (r.daily || 5000).toLocaleString('en-IN') +
      (r.last_run ? ' · last run: ' + r.last_run : '') +
      (r.paused ? ' · PAUSED' : '');
    const hint = $('#bbDailyHint');
    const pbtn = $('#bbDailyPause');
    if (pbtn) {
      pbtn.dataset.on = r.paused ? '1' : '0';
      pbtn.textContent = r.paused ? 'Resume daily auto-run'
                                  : 'Pause daily auto-run';
    }
    if (hint) {
      const h = r.hour;
      let when = 'Scheduler: every hour check';
      if (typeof h === 'number') {
        const ist = (h + 5) % 24;
        when = 'Scheduler: ' + String(ist).padStart(2, '0') + ':30 IST';
      }
      hint.textContent = when;
    }
  } catch (e) { /* status fail - UI silently */ }
}

function stopBbDailyStatus() {
  if (BB_DAILY_TIMER) {
    clearInterval(BB_DAILY_TIMER);
    BB_DAILY_TIMER = null;
  }
}

async function bbDailySave() {
  const msg = $('#bbDailyMsg');
  const btn = $('#bbDailySave');
  const ids = bbIdsFromText('#bbDailyIds');
  if (!ids.length) {
    msg.className = 'msg bad show';
    msg.textContent = 'The master bag list is empty — paste bag IDs or upload a file.';
    return;
  }
  btn.disabled = true;
  msg.className = 'msg show';
  msg.textContent = 'Saving the master list (' +
    ids.length.toLocaleString('en-IN') + ' bag IDs)…';
  try {
    const r = await api('/api/bulk-bags/daily', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bag_ids: ids }),
    });
    if (!r.ok) {
      msg.className = 'msg bad show';
      msg.textContent = r.error || 'The master list could not be saved';
      btn.disabled = false;
      return;
    }
    msg.className = 'msg ok show';
    msg.textContent = 'Master list saved — ' +
      (r.count || ids.length).toLocaleString('en-IN') +
      ' bag IDs. Every day ' + (r.daily || 5000).toLocaleString('en-IN') +
      ' fresh bags will be checked automatically (with their shipments).';
    await bbDailyStatus();
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  }
  btn.disabled = false;
}

async function bbDailyRun() {
  const msg = $('#bbDailyMsg');
  const btn = $('#bbDailyRun');
  btn.disabled = true;
  msg.className = 'msg show';
  msg.textContent = 'Starting the next 5,000 bags now…';
  try {
    const r = await api('/api/bulk-bags/daily?run=1', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    if (!r.ok) {
      msg.className = 'msg bad show';
      msg.textContent = r.error || 'The daily run could not be started';
      btn.disabled = false;
      return;
    }
    if (r.skipped) {
      msg.className = 'msg warn show';
      msg.textContent = 'Nothing to run: ' + (r.reason || 'skipped') +
        (r.hour ? ' (scheduler hour ' + r.hour + ')' : '');
    } else {
      msg.className = 'msg ok show';
      msg.textContent = 'Daily run started — ' +
        (r.taken || 0).toLocaleString('en-IN') +
        ' bag IDs are being checked now (with their shipments).';
    }
    await bbDailyStatus();
    startBbPoll();
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  }
  btn.disabled = false;
}

async function bbDailyFilePicked(ev) {
  const f = (ev.target.files || [])[0];
  if (!f) return;
  const ta = $('#bbDailyIds');
  const msg = $('#bbDailyMsg');
  const isExcel = /\.(xlsx|xlsm)$/i.test(f.name);
  try {
    if (isExcel) {
      if (msg) {
        msg.className = 'msg show';
        msg.textContent = 'Reading ' + f.name + '…';
      }
      const r = await fetch('/api/bulk-bags/file?filename=' +
        encodeURIComponent(f.name), {
        method: 'POST',
        body: f,
        credentials: 'same-origin',
        headers: {'Content-Type': 'application/octet-stream'},
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || j.ok === false) {
        if (msg) {
          msg.className = 'msg bad show';
          msg.textContent = 'The file could not be read: ' +
            (j.error || ('HTTP ' + r.status));
        }
        return;
      }
      if (ta) ta.value = (j.ids || []).join('\n');
      if (msg) {
        msg.className = 'msg show';
        msg.textContent = f.name + ' — ' +
          Number(j.count || 0).toLocaleString('en-IN') +
          ' bag IDs loaded. Press "Save master list" to store it.';
      }
      return;
    }
    const txt = await f.text();
    if (ta) ta.value = txt;
    const n = bbIdsFromText('#bbDailyIds').length;
    if (msg) {
      msg.className = 'msg show';
      msg.textContent = f.name + ' — ' + n.toLocaleString('en-IN') +
        ' bag IDs loaded. Press "Save master list" to store it.';
    }
  } catch (e) {
    if (msg) { msg.className = 'msg bad show'; msg.textContent = e.message; }
  }
}

async function bbFilePicked(ev) {
  const f = (ev.target.files || [])[0];
  if (!f) return;
  const c = $('#bbCount');
  const ta = $('#bbIds');
  const isExcel = /\.(xlsx|xlsm)$/i.test(f.name);
  try {
    if (isExcel) {
      // Excel file server par padhi jati hai (front.php multipart nahi
      // bhej sakta - is liye raw bytes bhejte hain).
      if (c) c.textContent = 'Reading ' + f.name + '…';
      const r = await fetch('/api/bulk-bags/file?filename=' +
        encodeURIComponent(f.name), {
        method: 'POST',
        body: f,
        credentials: 'same-origin',
        headers: {'Content-Type': 'application/octet-stream'},
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || j.ok === false) {
        if (c) c.textContent = 'The file could not be read: ' +
          (j.error || ('HTTP ' + r.status));
        return;
      }
      if (ta) ta.value = (j.ids || []).join('\n');
      if (c) c.textContent = f.name + ' — ' +
        Number(j.count || 0).toLocaleString('en-IN') + ' bag IDs loaded';
      bbAutoSave();
      return;
    }
    const txt = await f.text();
    if (ta) ta.value = txt;
    const n = bbIdsFromText().length;
    if (c) c.textContent = f.name + ' — ' + n.toLocaleString('en-IN') +
      ' bag IDs loaded';
    bbAutoSave();
  } catch (e) {
    if (c) c.textContent = 'The file could not be read: ' + e.message;
  }
}

async function bbSaveList() {
  const nameEl = $('#bbName');
  const ids = bbIdsFromText();
  if (!ids.length) {
    bbListsMsg('There is no list to save — paste the bag IDs first.', 'bad show');
    return;
  }
  const name = (nameEl && nameEl.value || '').trim() ||
    ('Bag list · ' + new Date().toLocaleString('en-IN'));
  try {
    const r = await api('/api/bulk-draft/list', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: name, ids: ids, mode: 'bag' }),
    });
    if (!r.ok) {
      bbListsMsg(r.error || 'Could not save the bag list', 'bad show');
      return;
    }
    if (nameEl) nameEl.value = '';
    bbListsMsg('Saved “' + (r.list && r.list.name) + '” — ' +
      Number(r.list.count || 0).toLocaleString('en-IN') +
      ' bag IDs. You can load it any time.', 'ok show');
    await loadBulkSection();
  } catch (e) {
    bbListsMsg(e.message, 'bad show');
  }
}

async function bbForget() {
  if (!confirm('Forget the auto-saved bag list?')) return;
  try {
    await api('/api/bulk-draft/auto?mode=bag', { method: 'DELETE' });
    BB_LAST_SAVED = '';
    bbListsMsg('Auto-saved bag list forgotten.', 'ok show');
    await loadBulkSection();
  } catch (e) {
    bbListsMsg(e.message, 'bad show');
  }
}

async function loadBulkBags() {
  const ta = $('#bbIds');
  try {
    const r = await api('/api/bulk-draft');
    const auto = r.auto_bag || {};
    const hint = $('#bbAutoHint');
    if (hint) {
      hint.textContent = auto.count
        ? 'Auto-saved · ' + Number(auto.count).toLocaleString('en-IN') +
          ' bag IDs · ' + (auto.updated || '')
        : 'Auto-save: on (nothing saved yet)';
    }
    if (ta && !ta.value.trim() && auto.count) {
      const t = await api('/api/bulk-draft/auto?mode=bag');
      if (t && t.text) {
        ta.value = t.text;
        const c = $('#bbCount');
        if (c) c.textContent = Number(t.count || 0).toLocaleString('en-IN') +
          ' bag IDs restored from auto-save';
      }
    }
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
  try {
    const r = await api('/api/bulk-bags');
    const st = r.bags || {};
    if (st.status && st.status !== 'idle') {
      bbRender(st);
      if (st.status === 'running') startBbPoll();
    }
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}

/* ══ DELETE DATA BY PREFIX (har list view se open hota hai) ═══════════ */
function openPurge() {
  const m = $('#purgeModal');
  if (!m) return;
  const box = $('#pgPreviewBox');
  if (box) { box.classList.add('hidden'); box.innerHTML = ''; }
  const msg = $('#pgMsg');
  if (msg) { msg.className = 'msg'; msg.textContent = ''; }
  m.classList.remove('hidden');
}

async function pgPreview() {
  const msg = $('#pgMsg');
  const prefix = (($('#pgPrefix') || {}).value || '').trim();
  const pos4 = (($('#pgPos4') || {}).value || '').trim();
  if (!prefix && !pos4) {
    msg.className = 'msg bad show';
    msg.textContent = 'Prefix (ya 4th character rule) likho.';
    return;
  }
  msg.className = 'msg show'; msg.textContent = 'Counting…';
  try {
    const q = new URLSearchParams();
    if (prefix) q.set('prefix', prefix);
    if (pos4) q.set('pos4', pos4);
    const r = await api('/api/data/purge-preview?' + q.toString());
    if (!r.ok) {
      msg.className = 'msg bad show'; msg.textContent = r.error || 'fail';
      return;
    }
    const box = $('#pgPreviewBox');
    const rows = [
      ['Shipments', r.shipments, 'of ' + r.shipments_total + ' — ' +
        r.shipments_remaining + ' will stay'],
      ['Items', r.items, 'item rows'],
      ['Bag links', r.bag_links, r.bags + ' bag(s) affected'],
      ['Customer details (PII)', r.detail_pii, 'names / addresses'],
      ['Assignments', r.assignments, 'delivery boy / telecaller'],
      ['Lead status', r.lead_status, 'status entries'],
      ['Call log', r.calls, 'call rows'],
      ['Bridge numbers', r.bridge, 'entries'],
    ];
    if (box) {
      box.classList.remove('hidden');
      box.innerHTML = `
        <div class="msg warn show">Ye delete PERMANENT hai. ${esc(
          r.total_records.toLocaleString('en-IN'))} record(s) delete honge.</div>
        <div class="table-wrap" style="margin-top:10px"><table class="tbl">
          <thead><tr><th>Data</th><th class="num">Records</th><th>Note</th></tr></thead>
          <tbody>${rows.map(x => `<tr><td>${esc(x[0])}</td>
            <td class="num">${esc((x[1] || 0).toLocaleString('en-IN'))}</td>
            <td class="dim">${esc(x[2] || '')}</td></tr>`).join('')}</tbody>
        </table></div>
        ${(r.sample || []).length ? `<div class="hint" style="margin-top:9px">
          Example IDs: <span class="mono">${esc((r.sample || []).join(', '))}</span>
          </div>` : ''}
        <div style="margin-top:12px;display:flex;gap:9px;align-items:center;
             flex-wrap:wrap">
          <input id="pgConfirm" class="sel" style="max-width:220px"
                 placeholder="Type the prefix to confirm">
          <button class="btn" id="pgDo"
                  style="background:var(--bad);color:#fff;border-color:var(--bad)">
            Yes, delete permanently</button>
        </div>`;
      const doBtn = $('#pgDo');
      if (doBtn) doBtn.onclick = pgDoDelete;
    }
    msg.className = 'msg ok show';
    msg.textContent = r.total_records.toLocaleString('en-IN') +
      ' record(s) delete honge — neeche confirm karo.';
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  }
}

async function pgDoDelete() {
  const msg = $('#pgMsg');
  const prefix = (($('#pgPrefix') || {}).value || '').trim();
  const pos4 = (($('#pgPos4') || {}).value || '').trim();
  const confirmVal = (($('#pgConfirm') || {}).value || '').trim();
  if (!confirmVal) {
    msg.className = 'msg bad show';
    msg.textContent = 'Confirm likho (prefix exactly).';
    return;
  }
  if (!confirm('Delete ' + (prefix || ('4th char ' + pos4)) +
    ' ka saara data? Ye wapas nahi aayega (backup file private folder me hai).')) {
    return;
  }
  msg.className = 'msg show'; msg.textContent = 'Deleting…';
  try {
    const r = await api('/api/data/purge', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prefix, pos4, confirm: confirmVal }),
    });
    if (!r.ok) {
      msg.className = 'msg bad show'; msg.textContent = r.error || 'fail';
      return;
    }
    const d = r.deleted || {};
    const box = $('#pgPreviewBox');
    if (box) { box.classList.add('hidden'); box.innerHTML = ''; }
    msg.className = 'msg ok show';
    msg.textContent = 'Delete complete — ' +
      (d.shipments || 0).toLocaleString('en-IN') + ' shipment(s), ' +
      (d.items || 0).toLocaleString('en-IN') + ' item(s), ' +
      (d.assignments || 0) + ' assignment(s) hata diye. Ab ' +
      (r.remaining_shipments || 0).toLocaleString('en-IN') +
      ' shipment bache hain.';
    boot();
    showView(S.view);
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  }
}

/* ══ DELETE EXCLUDED DATA (Exclusions menu - 08-Dec) ═══════════════════ */
let PE_TIMER = null;

function openPurgeExcl() {
  const m = $('#purgeExclModal');
  if (!m) return;
  const box = $('#pePreviewBox');
  if (box) { box.classList.add('hidden'); box.innerHTML = ''; }
  const msg = $('#peMsg');
  if (msg) { msg.className = 'msg'; msg.textContent = ''; }
  const cf = $('#peConfirm');
  if (cf) cf.value = '';
  m.classList.remove('hidden');
}

async function pePreview() {
  const msg = $('#peMsg');
  const hint = $('#exclDelHint');
  if (hint) hint.textContent = 'Counting…';
  if (msg) { msg.className = 'msg show'; msg.textContent = 'Counting…'; }
  try {
    const r = await api('/api/exclusions/purge-preview', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    if (!r.ok) {
      if (msg) { msg.className = 'msg bad show'; msg.textContent = r.error || 'fail'; }
      if (hint) hint.textContent = 'Nothing to delete';
      return;
    }
    const box = $('#pePreviewBox');
    const rules = r.rules || {};
    const ruleTxt = [
      (rules.prefixes || []).length ? 'prefix: ' + (rules.prefixes || []).join(', ') : '',
      (rules.pos4 || []).length ? '4th char: ' + (rules.pos4 || []).join(', ') : '',
      (rules.statuses || []).length ? 'status: ' + (rules.statuses || []).join(', ') : '',
      rules.exclude_rto ? 'RTO: yes' : '',
    ].filter(Boolean).join('  ·  ');
    const rows = [
      ['Shipments', r.shipments, 'of ' + r.shipments_total + ' — ' +
        (r.shipments_remaining !== undefined && r.shipments_remaining !== null
          ? r.shipments_remaining.toLocaleString('en-IN')
          : (r.shipments_total - (r.shipments || 0)).toLocaleString('en-IN'))
        + ' will stay'],
      ['Items', r.items, 'item rows'],
      ['Bag links', r.bag_links, r.bags + ' bag(s) affected'],
      ['Customer details (PII)', r.detail_pii, 'names / addresses'],
      ['Assignments', r.assignments, 'delivery boy / telecaller'],
      ['Lead status', r.lead_status, 'status entries'],
      ['Call log', r.calls, 'call rows'],
      ['Bridge numbers', r.bridge, 'entries'],
    ];
    if (box) {
      box.classList.remove('hidden');
      box.innerHTML = `
        <div class="msg warn show">Ye delete PERMANENT hai. ${esc(
          (r.total_records || 0).toLocaleString('en-IN'))} record(s) delete honge.</div>
        ${ruleTxt ? `<div class="hint" style="margin-top:8px">Rules: <span class="mono">${esc(ruleTxt)}</span></div>` : ''}
        <div class="table-wrap" style="margin-top:10px"><table class="tbl">
          <thead><tr><th>Data</th><th class="num">Records</th><th>Note</th></tr></thead>
          <tbody>${rows.map(x => `<tr><td>${esc(x[0])}</td>
            <td class="num">${esc((x[1] || 0).toLocaleString('en-IN'))}</td>
            <td class="dim">${esc(x[2] || '')}</td></tr>`).join('')}</tbody>
        </table></div>
        ${(r.sample || []).length ? `<div class="hint" style="margin-top:9px">
          Example IDs: <span class="mono">${esc((r.sample || []).join(', '))}</span>
          </div>` : ''}`;
    }
    if (msg) {
      msg.className = 'msg ok show';
      msg.textContent = (r.total_records || 0).toLocaleString('en-IN') +
        ' record(s) delete honge — neeche DELETE type karke confirm karo.';
    }
    if (hint) hint.textContent = (r.shipments || 0).toLocaleString('en-IN') +
      ' shipment(s) hidden';
  } catch (e) {
    if (msg) { msg.className = 'msg bad show'; msg.textContent = e.message; }
    if (hint) hint.textContent = 'Fail';
  }
}

async function peRun() {
  const msg = $('#peMsg');
  const hint = $('#exclDelHint');
  const confirmVal = (($('#peConfirm') || {}).value || '').trim().toUpperCase();
  if (confirmVal !== 'DELETE') {
    if (msg) { msg.className = 'msg bad show'; msg.textContent = 'Type DELETE to confirm.'; }
    return;
  }
  if (!confirm('Excluded data PERMANENTLY delete karein? Ye wapas nahi aayega.')) return;
  if (msg) { msg.className = 'msg show'; msg.textContent = 'Deleting…'; }
  if (hint) hint.textContent = 'Deleting…';
  try {
    const r = await api('/api/exclusions/purge', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ confirm: 'DELETE' }),
    });
    if (!r.ok) {
      if (msg) { msg.className = 'msg bad show'; msg.textContent = r.error || 'fail'; }
      if (hint) hint.textContent = 'Fail';
      return;
    }
    if (r.started) {
      if (msg) { msg.className = 'msg show'; msg.textContent = 'Delete chal raha hai (' + (r.ids || 0) + ' IDs)…'; }
      if (hint) hint.textContent = 'Deleting…';
      pePoll();
      return;
    }
    const d = r.deleted || {};
    const box = $('#pePreviewBox');
    if (box) { box.classList.add('hidden'); box.innerHTML = ''; }
    if (msg) {
      msg.className = 'msg ok show';
      msg.textContent = 'Delete complete — ' +
        (d.shipments || 0).toLocaleString('en-IN') + ' shipment(s), ' +
        (d.items || 0).toLocaleString('en-IN') + ' item(s) delete ho gaye.';
    }
    if (hint) hint.textContent = 'Deleted';
    boot();
    showView(S.view);
  } catch (e) {
    if (msg) { msg.className = 'msg bad show'; msg.textContent = e.message; }
    if (hint) hint.textContent = 'Fail';
  }
}

async function pePoll() {
  if (PE_TIMER) { clearInterval(PE_TIMER); PE_TIMER = null; }
  const msg = $('#peMsg');
  const hint = $('#exclDelHint');
  PE_TIMER = setInterval(async () => {
    try {
      const r = await api('/api/exclusions/purge/status');
      const j = (r && r.job) || {};
      if (j.state === 'running') {
        if (msg) { msg.className = 'msg show'; msg.textContent = 'Deleting… (' + (j.ids || 0) + ' IDs)'; }
        return;
      }
      if (PE_TIMER) { clearInterval(PE_TIMER); PE_TIMER = null; }
      if (j.state === 'done') {
        const d = j.deleted || {};
        if (msg) {
          msg.className = 'msg ok show';
          msg.textContent = 'Delete complete — ' +
            (d.shipments || 0).toLocaleString('en-IN') + ' shipment(s), ' +
            (d.items || 0).toLocaleString('en-IN') + ' item(s) delete ho gaye.';
        }
        if (hint) hint.textContent = 'Deleted';
        boot();
        showView(S.view);
      } else {
        if (msg) { msg.className = 'msg bad show'; msg.textContent = j.error || 'Delete fail'; }
        if (hint) hint.textContent = 'Fail';
      }
    } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
  }, 3000);
}

/* ══ DELETE ALL - all bag IDs / all shipments (one click - 12-Dec) ═══════ */
let DELALL_TIMER = null;

function delAllMsg(text, cls) {
  const box = $('#delAllBox');
  if (!box) return;
  box.className = 'msg ' + (cls || 'show');
  box.style.display = 'block';
  box.textContent = text;
}

function delAllCounts(pv) {
  const n = (x) => (Number(x || 0)).toLocaleString('en-IN');
  if (pv.kind === 'bags') {
    return n(pv.bags) + ' bag ID(s) (' + n(pv.bag_links) +
      ' shipment link(s)) delete honge. All Shipments ka data safe rahega.';
  }
  return n(pv.shipments) + ' shipment(s), ' + n(pv.items) + ' item(s), ' +
    n(pv.detail_pii) + ' customer detail(s) delete honge. Bags records bache rahenge.';
}

async function delAllPreview(kind) {
  const hint = $('#delAllHint');
  if (hint) hint.textContent = 'Counting…';
  delAllMsg('Counting…', 'show');
  try {
    const r = await api('/api/data/purge-all-preview', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kind: kind }),
    });
    if (!r.ok) {
      delAllMsg(r.error || 'fail', 'bad');
      if (hint) hint.textContent = 'Fail';
      return null;
    }
    const what = kind === 'bags' ? 'ALL BAG IDs' : 'ALL SHIPMENTS';
    delAllMsg('Preview — ' + delAllCounts(r) +
      ' Ye PERMANENT hai (undo nahi hoga).', 'warn show');
    if (hint) hint.textContent = what + ' — ' +
      (kind === 'bags' ? (r.bags || 0) : (r.shipments || 0)) + ' record(s)';
    return r;
  } catch (e) {
    delAllMsg(e.message, 'bad');
    if (hint) hint.textContent = 'Fail';
    return null;
  }
}

async function delAllRun(kind) {
  const hint = $('#delAllHint');
  const what = kind === 'bags' ? 'ALL BAG IDs' : 'ALL SHIPMENTS';
  const pv = await delAllPreview(kind);
  if (!pv) return;
  if (!confirm(what + ' PERMANENTLY delete karein?\n\n' +
    delAllCounts(pv) + '\n\nYe wapas nahi aayega.')) {
    delAllMsg('Cancel ho gaya - kuch delete nahi hua.', 'show');
    if (hint) hint.textContent = 'Cancelled';
    return;
  }
  delAllMsg('Deleting ' + what + '…', 'show');
  if (hint) hint.textContent = 'Deleting…';
  try {
    const r = await api('/api/data/purge-all', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kind: kind, confirm: 'DELETE' }),
    });
    if (!r.ok) {
      delAllMsg(r.error || 'fail', 'bad');
      if (hint) hint.textContent = 'Fail';
      return;
    }
    if (r.started) {
      delAllMsg('Delete chal raha hai (' + what + ')…', 'show');
      delAllPoll(kind);
      return;
    }
    const d = (r.job && r.job.deleted) || r.deleted || {};
    delAllMsg('Delete complete — ' +
      (d.bags || 0).toLocaleString('en-IN') + ' bag(s), ' +
      (d.shipments || 0).toLocaleString('en-IN') + ' shipment(s), ' +
      (d.items || 0).toLocaleString('en-IN') + ' item(s) delete ho gaye.',
      'ok show');
    if (hint) hint.textContent = 'Deleted';
    boot();
    showView(S.view);
  } catch (e) {
    delAllMsg(e.message, 'bad');
    if (hint) hint.textContent = 'Fail';
  }
}

function delAllPoll(kind) {
  if (DELALL_TIMER) { clearInterval(DELALL_TIMER); DELALL_TIMER = null; }
  const hint = $('#delAllHint');
  DELALL_TIMER = setInterval(async () => {
    try {
      const r = await api('/api/data/purge-all/status');
      const j = (r && r.job) || {};
      if (j.state === 'running') {
        delAllMsg('Deleting…', 'show');
        return;
      }
      if (DELALL_TIMER) { clearInterval(DELALL_TIMER); DELALL_TIMER = null; }
      if (j.state === 'done') {
        const d = j.deleted || {};
        delAllMsg('Delete complete — ' +
          (d.bags || 0).toLocaleString('en-IN') + ' bag(s), ' +
          (d.shipments || 0).toLocaleString('en-IN') + ' shipment(s), ' +
          (d.items || 0).toLocaleString('en-IN') + ' item(s) delete ho gaye.',
          'ok show');
        if (hint) hint.textContent = 'Deleted';
        boot();
        showView(S.view);
      } else {
        delAllMsg(j.error || 'Delete fail', 'bad');
        if (hint) hint.textContent = 'Fail';
      }
    } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
  }, 3000);
}

/* ══ ALL_BAG_IDS -> GOOGLE SHEET (manual push - 08-Dec) ═════════════════ */
let ABI_TIMER = null;

async function pushAllBagIds() {
  const btn = $('#pushAllBagIds');
  const hint = $('#pushAllBagIdsHint');
  if (btn) btn.disabled = true;
  if (hint) hint.textContent = 'Pushing…';
  try {
    const r = await api('/api/bags/all-bag-ids', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    if (!r.ok) {
      if (hint) hint.textContent = r.error || 'fail';
      toast(r.error || 'Push fail', 'bad');
      if (btn) btn.disabled = false;
      return;
    }
    if (hint) hint.textContent = 'Pushing ' + (r.ids || 0) + ' bag ID(s)…';
    abiPoll();
  } catch (e) {
    if (hint) hint.textContent = e.message;
    toast('Push fail: ' + e.message, 'bad');
    if (btn) btn.disabled = false;
  }
}

async function abiPoll() {
  if (ABI_TIMER) { clearInterval(ABI_TIMER); ABI_TIMER = null; }
  const btn = $('#pushAllBagIds');
  const hint = $('#pushAllBagIdsHint');
  ABI_TIMER = setInterval(async () => {
    try {
      const r = await api('/api/bags/all-bag-ids');
      const st = (r && r.status) || {};
      if (st.state === 'running' || st.running) {
        if (hint) hint.textContent = 'Pushing…';
        return;
      }
      if (ABI_TIMER) { clearInterval(ABI_TIMER); ABI_TIMER = null; }
      if (st.state === 'done') {
        if (hint) hint.textContent = 'Pushed ' + (st.written || st.ids || 0) +
          ' row(s) at ' + (st.finished || '');
        toast('Bag IDs sheet me push ho gaye (' + (st.ids || 0) + ')', 'ok');
      } else {
        if (hint) hint.textContent = st.error || 'Fail';
        toast('Push fail: ' + (st.error || 'unknown'), 'bad');
      }
      if (btn) btn.disabled = false;
    } catch (e) {
      if (ABI_TIMER) { clearInterval(ABI_TIMER); ABI_TIMER = null; }
      if (hint) hint.textContent = e.message;
      if (btn) btn.disabled = false;
    }
  }, 3000);
}

/* ══ ALL_BAG_IDS AUTO-PUSH status (har nayi bag ID -> Google Sheet) ══════ */
let ABI_AUTO_TIMER = null;

async function loadAbiAuto() {
  const hint = $('#allBagIdsAutoHint');
  if (!hint) return;
  try {
    const r = await api('/api/bags/all-bag-ids/auto');
    const a = (r && r.auto) || {};
    if (!a.enabled) {
      hint.textContent = 'Auto-push OFF';
      return;
    }
    const parts = [];
    if (a.pending) parts.push(a.pending + ' pending');
    if (a.total) parts.push(a.total.toLocaleString('en-IN') + ' in sheet');
    else if (a.sent) parts.push((a.sent || 0).toLocaleString('en-IN') + ' in sheet');
    if (a.swept_at) {
      parts.push('swept ' + String(a.swept_at).slice(11, 16) +
                 ' (' + (a.swept_total || 0).toLocaleString('en-IN') + ' bags)');
    }
    if (a.last_push) parts.push('last ' + a.last_push);
    if (!a.available) parts.push('(sheet credentials missing)');
    if (a.errors) parts.push(a.errors + ' errors');
    hint.textContent = 'Auto-push: ' + (parts.join(' • ') || 'ON');
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}

function abiAutoPoll() {
  if (ABI_AUTO_TIMER) { clearInterval(ABI_AUTO_TIMER); ABI_AUTO_TIMER = null; }
  ABI_AUTO_TIMER = setInterval(loadAbiAuto, 10000);
  loadAbiAuto();
}

function stopAbiAutoPoll() {
  if (ABI_AUTO_TIMER) { clearInterval(ABI_AUTO_TIMER); ABI_AUTO_TIMER = null; }
}

/* ══ REFRESH ALL STATUSES (dashboard one-click) ═══════════════════════ */
let RS_TIMER = null;

function rsRender(st) {
  const wrap = $('#rsProgress');
  if (!wrap) return;
  const total = st.total || 0;
  const multi = st.multi_done || 0;
  const detail = st.detail_done || 0;
  const phase = st.phase || 'idle';
  let pct = 0;
  if (total) {
    if (phase === 'detail' || multi >= total) {
      pct = 50 + (total ? 50 * Math.min(1, detail / total) : 0);
    } else {
      pct = 50 * Math.min(1, multi / total);
    }
  }
  if (st.status === 'done') pct = 100;
  wrap.classList.remove('hidden');
  const bar = $('#rsBar');
  if (bar) bar.style.width = pct.toFixed(1) + '%';
  const bw = $('#rsBarWrap');
  if (bw) {
    bw.classList.toggle('done', st.status === 'done');
    bw.classList.toggle('paused', st.status === 'paused' || st.status === 'error');
  }
  const kp = [
    ['Status', st.status || 'idle', phase === 'multi'
      ? 'status refresh (bulk search)' : phase === 'detail'
        ? 'CS notes + customer detail' : '', st.status === 'done' ? 'ok'
      : st.status === 'running' ? 'info' : st.status === 'paused' ? 'warn' : ''],
    // ⚠️ (13-Dec round-28) USER RULE: "count of shipments sahi nahi aa
    //    raha hai". Pehle yahan job START ka snapshot (st.total) dikhta
    //    tha - naye import / exclusions badalne par wo STALE ho jata tha.
    //    Ab LIVE count (dashboard ke number ke saath match) primary hai,
    //    aur job-start wala number sub-text me reference ke liye.
    ['Shipments (live)', Number(st.live_total != null ? st.live_total : total)
      .toLocaleString('en-IN'),
      st.non_delivered_only
        ? ('non-delivered abhi: ' + Number(st.live_non_delivered || 0)
          .toLocaleString('en-IN') + ' · job start par: '
          + total.toLocaleString('en-IN'))
        : ('abhi live (after exclusions) · job start par: '
          + total.toLocaleString('en-IN')), 'ok'],
    ['Status done', multi.toLocaleString('en-IN'),
      pct.toFixed(0) + '% complete', 'info'],
    ['Status changed', (st.status_changed || 0).toLocaleString('en-IN'),
      'shipment(s) ka status update hua', 'ok'],
    ['CS notes', (st.cs_notes || 0).toLocaleString('en-IN'),
      'note(s) mile', (st.cs_notes || 0) ? 'ok' : ''],
    ['Errors', (st.errors || 0).toLocaleString('en-IN'),
      'failed calls', st.errors ? 'warn' : ''],
  ];
  const box = $('#rsStats');
  if (box) {
    box.innerHTML = kp.map(c => `
      <div class="kpi ${c[3]}">
        <div class="kpi-label">${esc(c[0])}</div>
        <div class="kpi-val">${esc(c[1])}</div>
        <div class="kpi-sub">${esc(c[2])}</div>
      </div>`).join('');
  }
}

async function rsPoll() {
  try {
    const r = await api('/api/refresh-status');
    const st = r.refresh || {};
    rsRender(st);
    const info = $('#rsInfo');
    if (info) {
      // ⚠️ (13-Dec round-28) live count dikhaao (snapshot nahi)
      const live = Number(st.live_total != null ? st.live_total : st.total || 0);
      info.textContent = st.status === 'running'
        ? `Running · ${st.multi_done || 0}/${st.total || 0} status · ` +
          `${st.detail_done || 0} CS notes · live shipments: ` +
          live.toLocaleString('en-IN')
        : st.status === 'done'
          ? `Done · ${st.status_changed || 0} status changed · ` +
            `${st.cs_notes || 0} CS notes · live shipments: ` +
            live.toLocaleString('en-IN')
          : st.status === 'paused'
            ? `Paused · ${st.pending_multi || 0} status + ` +
              `${st.pending_detail || 0} CS-note pending · live shipments: ` +
              live.toLocaleString('en-IN')
            : `Idle · live shipments: ${live.toLocaleString('en-IN')}`;
    }
    const msg = $('#rsMsg');
    if (msg) {
      if (st.status === 'running') {
        msg.className = 'msg show';
        msg.textContent = 'Refreshing every shipment status from the TMS — ' +
          'this runs in the background, the page can be closed.';
      } else if (st.status === 'done') {
        msg.className = 'msg ok show';
        msg.textContent = 'Done — ' +
          (st.status_changed || 0).toLocaleString('en-IN') +
          ' shipment(s) ka status update hua, ' +
          (st.cs_notes || 0).toLocaleString('en-IN') + ' CS note(s) mile.';
        stopRsPoll();
      } else if (st.status === 'paused') {
        msg.className = 'msg warn show';
        msg.textContent = (st.error || 'Paused') +
          ' — press Resume when the relay / VPN is back.';
        stopRsPoll();
      }
    }
  } catch (e) { console.error("poll fail: " + e.message); /* poll fail - agli baar try hogi */ }
}

function startRsPoll() {
  stopRsPoll();
  rsPoll();
  RS_TIMER = setInterval(rsPoll, 5000);
}

function stopRsPoll() {
  if (RS_TIMER) { clearInterval(RS_TIMER); RS_TIMER = null; }
}

async function rsStart() {
  const msg = $('#rsMsg');
  const btn = $('#rsStart');
  try {
    if (btn) btn.disabled = true;
    const r = await api('/api/refresh-status', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        non_delivered_only: ($('#rsNonDelivered') || {}).checked || false,
        reset: true,
      }),
    });
    if (!r.ok) {
      msg.className = 'msg bad show';
      msg.textContent = r.error || 'Could not start';
      return;
    }
    msg.className = 'msg show';
    msg.textContent = 'Refreshing all shipment statuses…';
    rsRender(r.refresh || {});
    startRsPoll();
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function rsResume() {
  const msg = $('#rsMsg');
  try {
    const r = await api('/api/refresh-status/resume', { method: 'POST' });
    if (!r.ok) {
      msg.className = 'msg bad show';
      msg.textContent = r.error || 'Could not resume';
      return;
    }
    msg.className = 'msg show';
    msg.textContent = 'Resumed…';
    rsRender(r.refresh || {});
    startRsPoll();
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  }
}

async function rsCancel() {
  const msg = $('#rsMsg');
  try {
    const r = await api('/api/refresh-status/cancel', { method: 'POST' });
    rsRender(r.refresh || {});
    msg.className = 'msg warn show';
    msg.textContent = 'Stopped. The data that was already saved stays.';
    stopRsPoll();
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  }
}

/* ══ BAG FOLLOW-UP (bag ke shipments -> All Shipments) ═════════════════ */
let BF_TIMER = null;

function bfRender(st) {
  const wrap = $('#bfProgress');
  if (!wrap) return;
  const total = st.total || 0;
  const done = st.done || 0;
  const phase = st.phase || 'idle';
  const withDetail = !!st.with_detail;
  let pct = 0;
  if (total) {
    if (phase === 'detail' || (withDetail && done >= total)) {
      const dTotal = st.detail_total || total;
      pct = 80 + (dTotal ? 20 * Math.min(1, (st.detail_done || 0) / dTotal) : 0);
    } else {
      pct = 80 * Math.min(1, done / total);
    }
  }
  if (st.status === 'done') pct = 100;
  wrap.classList.remove('hidden');
  const bar = $('#bfBar');
  if (bar) bar.style.width = pct.toFixed(1) + '%';
  const bw = $('#bfBarWrap');
  if (bw) {
    bw.classList.toggle('done', st.status === 'done');
    bw.classList.toggle('paused', st.status === 'paused' || st.status === 'error');
  }
  const kp = [
    ['Status', st.status || 'idle', phase === 'multi'
      ? 'shipment data (multi-track)' : phase === 'detail'
        ? 'customer contact' : '', st.status === 'done' ? 'ok'
      : st.status === 'running' ? 'info' : st.status === 'paused' ? 'warn' : ''],
    ['Shipments', total.toLocaleString('en-IN'), 'in this bag pull', ''],
    ['Fetched', done.toLocaleString('en-IN'),
      pct.toFixed(0) + '% complete', 'info'],
    ['Saved', (st.found || 0).toLocaleString('en-IN'),
      'added to All Shipments', 'ok'],
    ['Errors', (st.errors || 0).toLocaleString('en-IN'),
      'not found / failed', st.errors ? 'warn' : ''],
  ];
  const box = $('#bfStats');
  if (box) {
    box.innerHTML = kp.map(c => `
      <div class="kpi ${c[3]}">
        <div class="kpi-label">${esc(c[0])}</div>
        <div class="kpi-val">${esc(c[1])}</div>
        <div class="kpi-sub">${esc(c[2])}</div>
      </div>`).join('');
  }
}

async function bfPoll() {
  try {
    const r = await api('/api/bag-follow');
    const st = r.follow || {};
    bfRender(st);
    const info = $('#bfInfo');
    if (info) {
      info.textContent = st.status === 'running'
        ? `Running · ${st.done || 0}/${st.total || 0} shipments`
        : st.status === 'done'
          ? `Done · ${st.done || 0} shipment(s) added to All Shipments`
          : st.status === 'paused'
            ? `Paused · ${st.pending_count || 0} shipment(s) pending`
            : 'Idle';
    }
    const msg = $('#bfMsg');
    if (msg) {
      if (st.status === 'running') {
        msg.className = 'msg show';
        msg.textContent = 'Fetching the shipments of these bags into ' +
          'All Shipments — this runs in the background, the page can be closed.';
      } else if (st.status === 'done') {
        msg.className = 'msg ok show';
        msg.textContent = 'Done — ' + (st.done || 0).toLocaleString('en-IN') +
          ' shipment(s) added to All Shipments.';
        stopBfPoll();
      } else if (st.status === 'paused') {
        msg.className = 'msg warn show';
        msg.textContent = (st.error || 'Paused') +
          ' — press Resume when the relay / VPN is back.';
        stopBfPoll();
      }
    }
  } catch (e) { console.error("poll fail: " + e.message); /* poll fail - agli baar try hogi */ }
}

function startBfPoll() {
  stopBfPoll();
  bfPoll();
  BF_TIMER = setInterval(bfPoll, 5000);
}

function stopBfPoll() {
  if (BF_TIMER) { clearInterval(BF_TIMER); BF_TIMER = null; }
}

async function bfStart() {
  const msg = $('#bfMsg');
  try {
    const r = await api('/api/bag-follow', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        with_detail: ($('#bfDetail') || {}).checked || false,
        refresh: ($('#bfRefresh') || {}).checked || false,
      }),
    });
    if (!r.ok) {
      msg.className = 'msg bad show';
      msg.textContent = r.error || 'Could not start';
      return;
    }
    msg.className = 'msg show';
    msg.textContent = r.note || 'Fetching bag shipments into All Shipments…';
    bfRender(r.follow || {});
    startBfPoll();
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  }
}

async function bfResume() {
  const msg = $('#bfMsg');
  try {
    const r = await api('/api/bag-follow/resume', { method: 'POST' });
    if (!r.ok) {
      msg.className = 'msg bad show';
      msg.textContent = r.error || 'Could not resume';
      return;
    }
    msg.className = 'msg show';
    msg.textContent = 'Resumed…';
    bfRender(r.follow || {});
    startBfPoll();
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  }
}

async function bfCancel() {
  const msg = $('#bfMsg');
  try {
    const r = await api('/api/bag-follow/cancel', { method: 'POST' });
    bfRender(r.follow || {});
    msg.className = 'msg warn show';
    msg.textContent = 'Stopped. The data that was already saved stays.';
    stopBfPoll();
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  }
}

/* ══════════════════════════════════════════════════════════════════════════
   ADMIN & TOOLS (TOP 15)
   ══════════════════════════════════════════════════════════════════════════ */
let ADMIN_TEAM = {dps: [], tcs: []};

function adminMsg(id, text, kind) {
  const el = $('#' + id);
  if (!el) return;
  el.className = 'msg ' + (kind || 'show');
  el.textContent = text;
}

async function loadAdminTeam() {
  try {
    const r = await api('/api/team');
    ADMIN_TEAM = r || {dps: [], tcs: []};
    const fill = (sel, list, label) => {
      const el = $(sel);
      if (!el) return;
      const cur = el.value;
      el.innerHTML = `<option value="">${label}</option>` +
        (list || []).map(m =>
          `<option value="${esc(m.mobile)}">${esc(m.name || m.mobile)}` +
          ` · ${esc(m.mobile)}</option>`).join('');
      if (cur) el.value = cur;
    };
    fill('#baDp', ADMIN_TEAM.dps, 'Delivery boy — auto');
    fill('#baTc', ADMIN_TEAM.tcs, 'Telecaller — auto (equal)');
    fill('#cbTc', ADMIN_TEAM.tcs, 'Telecaller — pick one');
    fill('#ptDp', ADMIN_TEAM.dps, 'Delivery boy — pick one');
    fill('#ptTc', ADMIN_TEAM.tcs, 'Telecaller — pick one');
    fill('#capDp', ADMIN_TEAM.dps, 'Delivery boy — pick one');
    fill('#dlvDp', ADMIN_TEAM.dps, 'All delivery boys');
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}

/* ── 1 · bulk customer contact + missing queue ─────────────────────────── */
async function loadContactMissing() {
  const st = ls('cmissing');
  const params = new URLSearchParams();
  if (st.q) params.set('q', st.q);
  params.set('limit', st.perPage || 50);
  params.set('page', st.page || 1);
  try {
    const r = await api('/api/contact-missing?' + params.toString());
    const rows = r.rows || [];
    lsSetIds('cmissing', rows.map(x => x.shipment_id));
    const info = $('#cmMissingInfo');
    if (info) {
      info.textContent = `${(r.all_missing || r.total || 0).toLocaleString('en-IN')}` +
        ` shipment(s) without the customer contact`;
    }
    const tb = $('#cmTbl');
    if (tb) {
      tb.querySelector('tbody').innerHTML = rows.map(x => `
        <tr>
          <td class="sel"><input type="checkbox" class="ls-row"
            data-lskey="cmissing" data-sid="${esc(x.shipment_id)}"></td>
          <td class="mono"><a href="#" class="lnk" data-sid="${esc(x.shipment_id)}"
            >${esc(x.shipment_id)}</a></td>
          <td class="dim">${esc(x.item || '—')}</td>
          <td class="dim">${esc(x.hub || '—')}</td>
          <td class="mono">${esc(x.pincode || '—')}</td>
          <td>${groupChip(x.status_group)}</td>
          <td class="num">${esc(x.cod || 0)}</td>
        </tr>`).join('') || '<tr><td colspan="7" class="muted">Nothing missing — ' +
        'every shipment has the customer contact.</td></tr>';
      tb.querySelectorAll('a[data-sid]').forEach(a => {
        a.onclick = ev => { ev.preventDefault(); openShipment(a.dataset.sid); };
      });
    }
    lsWireChecks('cmissing');
    lsPager('cmissing', {total: r.total || 0, page: r.page || 1,
                         per_page: r.per_page || 50, pages: r.pages || 1});
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}

function cmRender(st) {
  const wrap = $('#cmProgress');
  if (!wrap) return;
  const total = st.total || 0;
  const done = st.done || 0;
  let pct = total ? (100 * done / total) : 0;
  if (st.status === 'done') pct = 100;
  wrap.classList.remove('hidden');
  const bar = $('#cmBar');
  if (bar) bar.style.width = pct.toFixed(1) + '%';
  const bw = $('#cmBarWrap');
  if (bw) {
    bw.classList.toggle('done', st.status === 'done');
    bw.classList.toggle('paused', st.status === 'paused' || st.status === 'error');
  }
  const kp = [
    ['Status', st.status || 'idle', '', st.status === 'done' ? 'ok'
      : st.status === 'running' ? 'info' : st.status === 'paused' ? 'warn' : ''],
    ['Shipments', total.toLocaleString('en-IN'), 'in this batch', ''],
    ['Fetched', done.toLocaleString('en-IN'), pct.toFixed(0) + '% complete', 'info'],
    ['Contact found', (st.found || 0).toLocaleString('en-IN'),
      'customer details saved', 'ok'],
    ['Errors', (st.errors || 0).toLocaleString('en-IN'), 'could not fetch',
      st.errors ? 'warn' : ''],
  ];
  const box = $('#cmStats');
  if (box) {
    box.innerHTML = kp.map(c => `
      <div class="kpi ${c[3]}">
        <div class="kpi-label">${esc(c[0])}</div>
        <div class="kpi-val">${esc(c[1])}</div>
        <div class="kpi-sub">${esc(c[2])}</div>
      </div>`).join('');
  }
}

let CM_TIMER = null;
async function cmPoll() {
  try {
    const r = await api('/api/contact-bulk');
    const st = r.follow || {};
    cmRender(st);
    const info = $('#cmMissingInfo');
    if (info && r.missing !== undefined) {
      info.textContent = `${(r.missing || 0).toLocaleString('en-IN')}` +
        ` shipment(s) without the customer contact`;
    }
    if (st.status === 'running') {
      startCmPoll();
    } else {
      stopCmPoll();
      if (st.status === 'done') {
        adminMsg('cmMsg', `Done — ${(st.found || 0).toLocaleString('en-IN')}` +
          ` customer contact(s) fetched.`, 'ok show');
        loadContactMissing();
      } else if (st.status === 'paused') {
        const why = st.error || 'Paused';
        // job apne aap resume ho jata hai (watchdog) - sirf tab batao jab
        // user ko kuch dabana ho (admin ne cancel kiya ho)
        const auto = /automatically|continue after it|will continue/i.test(why);
        adminMsg('cmMsg', auto ? why : (why + ' — press Resume.'),
                 'warn show');
      }
    }
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}
function startCmPoll() {
  stopCmPoll();
  CM_TIMER = setInterval(cmPoll, 4000);
}
function stopCmPoll() {
  if (CM_TIMER) { clearInterval(CM_TIMER); CM_TIMER = null; }
}

async function cmStart(ids, withMissing) {
  try {
    const r = await api('/api/contact-bulk', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ids: ids || [], with_missing: !!withMissing})
    });
    if (!r.ok) { adminMsg('cmMsg', r.error || 'Could not start', 'bad show'); return; }
    adminMsg('cmMsg', r.note || 'Fetching the customer contact in the ' +
      'background…', 'show');
    cmRender(r.follow || {});
    startCmPoll();
  } catch (e) {
    adminMsg('cmMsg', e.message, 'bad show');
  }
}

async function cmFetchMissing() {
  adminMsg('cmMsg', 'Starting…', 'show');
  await cmStart([], true);
}
async function cmFetchSelected() {
  const st = ls('cmissing');
  const ids = Array.from(st.sel);
  const info = $('#cmSelectionInfo');
  if (info) info.textContent = ids.length
    ? `${ids.length} row(s) selected` : 'no rows selected';
  if (!ids.length) {
    adminMsg('cmMsg', 'Select the rows in the table below first.', 'warn show');
    return;
  }
  await cmStart(ids, false);
}
async function cmResume() {
  try {
    const r = await api('/api/contact-bulk/resume', {method: 'POST'});
    if (!r.ok) { adminMsg('cmMsg', r.error || 'Could not resume', 'bad show'); return; }
    adminMsg('cmMsg', 'Resumed…', 'show');
    cmRender(r.follow || {});
    startCmPoll();
  } catch (e) { adminMsg('cmMsg', e.message, 'bad show'); }
}
async function cmCancel() {
  try {
    const r = await api('/api/contact-bulk/cancel', {method: 'POST'});
    cmRender(r.follow || {});
    adminMsg('cmMsg', 'Stopped. The data already saved stays.', 'warn show');
    stopCmPoll();
  } catch (e) { adminMsg('cmMsg', e.message, 'bad show'); }
}

/* ── 2 · bulk assignment ────────────────────────────────────────────────── */
function selectedShipmentIds() {
  const a = Array.from(ls('shipments').sel);
  const b = Array.from(ls('cmissing').sel);
  return Array.from(new Set(a.concat(b)));
}
async function baAssign() {
  const ids = selectedShipmentIds();
  const info = $('#baSelInfo');
  if (info) info.textContent = ids.length
    ? `${ids.length.toLocaleString('en-IN')} shipment(s) selected`
    : 'no rows selected';
  if (!ids.length) {
    adminMsg('baMsg', 'Select rows in the Shipments view (or the ' +
      'customer-contact table) first.', 'warn show');
    return;
  }
  try {
    const r = await api('/api/bulk-assign', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ids: ids, dp: ($('#baDp') || {}).value || '',
        tc: ($('#baTc') || {}).value || '',
        keep_tc: ($('#baKeepTc') || {}).checked !== false
      })
    });
    if (!r.ok) { adminMsg('baMsg', r.error || 'Could not assign', 'bad show'); return; }
    const tcN = Object.keys(r.tc_split || {}).length;
    const dpN = Object.keys(r.dp_split || {}).length;
    let msg = `Assigned ${(r.assigned || 0).toLocaleString('en-IN')} ` +
      `shipment(s) — ${dpN} delivery boy(ies), ${tcN} telecaller(s).`;
    // ── STOCK GATE (06-Dec): out-of-stock orders ko delivery boy nahi mila
    const sb = r.stock_blocked || 0;
    if (sb) {
      const by = r.stock_blocked_by || {};
      const parts = Object.keys(by).map(k => `${by[k]} ${k}`);
      msg += ` ⚠ ${sb.toLocaleString('en-IN')} order out of stock ` +
        `(delivery boy nahi mila): ${parts.join(', ')}.`;
      adminMsg('baMsg', msg, 'warn show');
    } else {
      adminMsg('baMsg', msg, 'ok show');
    }
    toast('Assignment done', sb ? 'warn' : 'ok');
    loadShipments();
    loadLeads();
  } catch (e) { adminMsg('baMsg', e.message, 'bad show'); }
}
async function baPreview() {
  const ids = selectedShipmentIds();
  if (!ids.length) {
    adminMsg('baMsg', 'Select rows first.', 'warn show');
    return;
  }
  try {
    const r = await api('/api/bulk-assign/preview', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ids: ids, dp: ($('#baDp') || {}).value || '',
        tc: ($('#baTc') || {}).value || ''
      })
    });
    const sb = r.stock_blocked || 0;
    let pmsg = `${r.total} shipment(s) selected — ` +
      `${r.dp_change} delivery boy change(s), ${r.tc_change} telecaller ` +
      `change(s), ${r.already_assigned} already assigned.`;
    if (sb) {
      const by = r.stock_blocked_by || {};
      const parts = Object.keys(by).map(k => `${by[k]} ${k}`);
      pmsg += ` ⚠ ${sb} order out of stock (delivery boy nahi milega): ` +
        `${parts.join(', ')}.`;
      adminMsg('baMsg', pmsg, 'warn show');
    } else {
      adminMsg('baMsg', pmsg, 'show');
    }
  } catch (e) { adminMsg('baMsg', e.message, 'bad show'); }
}

/* ── 3 · callback queue ─────────────────────────────────────────────────── */
async function loadCallbacks() {
  const st = ls('callbacks');
  const params = new URLSearchParams();
  const tools = document.querySelector('[data-lstools="callbacks"]');
  const sf = tools ? tools.querySelector('.ls-filter') : null;
  const status = sf ? sf.value : 'open';
  const dueBox = tools ? tools.querySelector('.ls-check') : null;
  if (status !== undefined) params.set('status', status);
  if (dueBox && dueBox.checked) params.set('due', '1');
  try {
    const r = await api('/api/callbacks?' + params.toString());
    const rows = r.rows || [];
    lsSetIds('callbacks', rows.map(x => x.tracking_id));
    const info = $('#cbInfo');
    if (info) {
      const c = r.counts || {};
      info.textContent = `${(c.open || 0)} open · ${(c.due || 0)} due now`;
    }
    const tb = $('#cbTbl');
    if (tb) {
      tb.querySelector('tbody').innerHTML = rows.map(x => `
        <tr>
          <td class="mono"><a href="#" class="lnk" data-sid="${esc(x.tracking_id)}"
            >${esc(x.tracking_id)}</a></td>
          <td class="mono">${esc(x.due_at || '—')}</td>
          <td class="mono">${esc(x.tc || '—')}</td>
          <td class="dim">${esc(x.note || '')}</td>
          <td>${x.status === 'done'
            ? '<span class="chip ok">done</span>'
            : '<span class="chip warn">open</span>'}</td>
          <td class="num">${x.status === 'done'
            ? '<button class="btn sm ghost" data-del="${esc(x.id)}">Remove</button>'
            : `<button class="btn sm ghost" data-done="${esc(x.id)}">Done</button>
               <button class="btn sm ghost" data-del="${esc(x.id)}">Remove</button>`}
          </td>
        </tr>`).join('') || '<tr><td colspan="6" class="muted">No callbacks.</td></tr>';
      tb.querySelectorAll('a[data-sid]').forEach(a => {
        a.onclick = ev => { ev.preventDefault(); openShipment(a.dataset.sid); };
      });
      tb.querySelectorAll('button[data-done]').forEach(b => {
        b.onclick = async () => {
          try {
            await api('/api/callbacks/' + encodeURIComponent(b.dataset.done) +
              '/done', {method: 'POST'});
            adminMsg('cbMsg', 'Callback marked as done.', 'ok show');
            loadCallbacks();
          } catch (e) { adminMsg('cbMsg', e.message, 'bad show'); }
        };
      });
      tb.querySelectorAll('button[data-del]').forEach(b => {
        b.onclick = async () => {
          try {
            await api('/api/callbacks/' + encodeURIComponent(b.dataset.del),
              {method: 'DELETE'});
            loadCallbacks();
          } catch (e) { adminMsg('cbMsg', e.message, 'bad show'); }
        };
      });
    }
    lsWireChecks('callbacks');
    lsPager('callbacks', {total: rows.length, page: 1, per_page: rows.length || 1,
                           pages: 1});
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}
async function cbAdd() {
  const sid = ($('#cbSid') || {}).value || '';
  if (!sid.trim()) { adminMsg('cbMsg', 'Enter a tracking ID.', 'warn show'); return; }
  try {
    const r = await api('/api/callbacks', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        tracking_id: sid.trim(), due_at: ($('#cbDue') || {}).value || '',
        tc: ($('#cbTc') || {}).value || '', note: ($('#cbNote') || {}).value || ''
      })
    });
    if (!r.ok) { adminMsg('cbMsg', r.error || 'Could not add', 'bad show'); return; }
    adminMsg('cbMsg', 'Callback added.', 'ok show');
    if ($('#cbSid')) $('#cbSid').value = '';
    if ($('#cbNote')) $('#cbNote').value = '';
    loadCallbacks();
  } catch (e) { adminMsg('cbMsg', e.message, 'bad show'); }
}

/* ── 4 · pincode → team ─────────────────────────────────────────────────── */
async function loadPincodes() {
  const st = ls('pincodes');
  const params = new URLSearchParams();
  if (st.q) params.set('q', st.q);
  try {
    const r = await api('/api/pincode-team?' + params.toString());
    const rows = r.rows || [];
    lsSetIds('pincodes', rows.map(x => x.pincode));
    const info = $('#ptInfo');
    if (info) {
      const c = r.counts || {};
      info.textContent = `${c.total || 0} pincode(s) · ${c.with_dp || 0} ` +
        `with a delivery boy`;
    }
    const tb = $('#ptTbl');
    if (tb) {
      tb.querySelector('tbody').innerHTML = rows.map(x => `
        <tr>
          <td class="mono">${esc(x.pincode)}</td>
          <td class="mono">${esc(x.dp || '—')}</td>
          <td class="mono">${esc(x.tc || '—')}</td>
          <td class="num">${esc(x.shipments || 0)}</td>
          <td class="dim">${esc(x.hub || '—')}</td>
          <td class="dim">${esc(x.note || '')}</td>
          <td class="num"><button class="btn sm ghost" data-del="${esc(x.pincode)}"
            >Remove</button></td>
        </tr>`).join('') || '<tr><td colspan="7" class="muted">' +
        'No pincode mapping yet — add the first one above.</td></tr>';
      tb.querySelectorAll('button[data-del]').forEach(b => {
        b.onclick = async () => {
          try {
            await api('/api/pincode-team/' + encodeURIComponent(b.dataset.del),
              {method: 'DELETE'});
            adminMsg('ptMsg', 'Pincode removed.', 'ok show');
            loadPincodes();
          } catch (e) { adminMsg('ptMsg', e.message, 'bad show'); }
        };
      });
    }
    lsWireChecks('pincodes');
    lsPager('pincodes', {total: rows.length, page: 1, per_page: rows.length || 1,
                          pages: 1});
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}
async function ptSave() {
  const pin = ($('#ptPin') || {}).value || '';
  if (!pin.trim()) { adminMsg('ptMsg', 'Enter a pincode.', 'warn show'); return; }
  try {
    const r = await api('/api/pincode-team', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        pincode: pin.trim(), dp: ($('#ptDp') || {}).value || '',
        tc: ($('#ptTc') || {}).value || ''
      })
    });
    if (!r.ok) { adminMsg('ptMsg', r.error || 'Could not save', 'bad show'); return; }
    adminMsg('ptMsg', `Pincode ${pin.trim()} saved. Press "Apply to current ` +
      `leads" to use it right now.`, 'ok show');
    if ($('#ptPin')) $('#ptPin').value = '';
    loadPincodes();
  } catch (e) { adminMsg('ptMsg', e.message, 'bad show'); }
}
async function ptApply() {
  try {
    const r = await api('/api/pincode-team/apply', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
    adminMsg('ptMsg', `Applied — ${r.shipments} shipment(s) updated ` +
      `(${r.dp_changed} delivery boy, ${r.tc_changed} telecaller).`, 'ok show');
    loadLeads();
  } catch (e) { adminMsg('ptMsg', e.message, 'bad show'); }
}

/* ── 5 · delivery boy capacity ──────────────────────────────────────────── */
async function loadCapacity() {
  try {
    const r = await api('/api/dp-capacity');
    const rows = (r.report || {}).rows || [];
    const tb = $('#capTbl');
    if (tb) {
      tb.querySelector('tbody').innerHTML = rows.map(x => `
        <tr>
          <td class="mono">${esc(x.dp)}</td>
          <td class="num">${esc(x.assigned_today || 0)}</td>
          <td class="num">${x.limit ? esc(x.limit) : '—'}</td>
          <td>${x.full ? '<span class="chip bad">full</span>'
            : (x.limit ? '<span class="chip ok">room left</span>'
              : '<span class="chip gray">no limit</span>')}</td>
        </tr>`).join('') || '<tr><td colspan="4" class="muted">' +
        'No delivery boy in the route order yet.</td></tr>';
    }
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}
async function capSave() {
  const dp = ($('#capDp') || {}).value || '';
  const v = parseInt(($('#capVal') || {}).value, 10);
  if (!dp) { adminMsg('capMsg', 'Pick a delivery boy first.', 'warn show'); return; }
  try {
    const r = await api('/api/dp-capacity', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({mobile: dp, limit: v || 0})
    });
    adminMsg('capMsg', v ? `Limit set to ${v} parcel(s) per day.`
      : 'Limit removed.', 'ok show');
    loadCapacity();
  } catch (e) { adminMsg('capMsg', e.message, 'bad show'); }
}

/* ── 6 · delivery records ───────────────────────────────────────────────── */
async function loadDeliveryRecords() {
  const params = new URLSearchParams();
  const dp = ($('#dlvDp') || {}).value || '';
  const day = ($('#dlvDay') || {}).value || '';
  if (dp) params.set('dp', dp);
  if (day) params.set('day', day);
  try {
    const r = await api('/api/delivery/settlement?' + params.toString());
    const rows = r.rows || [];
    const info = $('#dlvInfo');
    if (info) {
      info.textContent = `${r.total} record(s) · collected ` +
        `Rs ${(r.cod_collected || 0).toLocaleString('en-IN')}` +
        (r.short ? ` · short Rs ${(r.short || 0).toLocaleString('en-IN')}` : '');
    }
    const tb = $('#dlvTbl');
    if (tb) {
      tb.querySelector('tbody').innerHTML = rows.map(x => `
        <tr>
          <td class="mono">${esc(x.tracking_id)}</td>
          <td>${x.status === 'delivered'
            ? '<span class="chip ok">delivered</span>'
            : '<span class="chip bad">failed</span>'}</td>
          <td class="mono">${esc(x.by || '—')}</td>
          <td class="num">${esc(x.cod_expected || '—')}</td>
          <td class="num">${esc(x.cod_collected || '—')}</td>
          <td class="dim">${esc(x.reason || '—')}</td>
          <td class="mono dim">${esc(x.reattempt_at || '—')}</td>
          <td class="num">${esc(x.photos || 0)}</td>
          <td class="dim">${esc(x.delivered_at || x.failed_at || '')}</td>
        </tr>`).join('') || '<tr><td colspan="9" class="muted">' +
        'No delivery record yet — the delivery boy app se aayega.</td></tr>';
    }
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}
async function dlvExport() {
  const ids = $$('#dlvTbl tbody tr').map(tr =>
    (tr.querySelector('td.mono') || {}).textContent).filter(Boolean);
  if (!ids.length) { adminMsg('dlvMsg', 'Nothing to export.', 'warn show'); return; }
  try {
    const r = await fetch('/api/export/rows', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({kind: 'delivery', ids: ids})
    });
    if (!r.ok) {
      let m = 'Export failed';
      try { m = (await r.json()).error || m; } catch (e) {}
      adminMsg('dlvMsg', m, 'bad show');
      return;
    }
    const blob = await r.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'ekart-delivery-settlement.xlsx';
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 2000);
    adminMsg('dlvMsg', 'Settlement sheet downloaded.', 'ok show');
  } catch (e) { adminMsg('dlvMsg', e.message, 'bad show'); }
}

/* ── 7 · daily summary ──────────────────────────────────────────────────── */
async function loadSummary() {
  try {
    const r = await api('/api/summary/daily');
    const s = r.summary || {};
    const day = $('#sumDay');
    if (day) day.textContent = s.day || '—';
    const pre = $('#sumText');
    if (pre) pre.textContent = r.text || '';
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}
async function sumSend() {
  try {
    const r = await api('/api/summary/send', {method: 'POST'});
    adminMsg('sumMsg', r.sent ? 'Summary sent and saved.'
      : 'Summary saved (no webhook configured — set one in the private ' +
        'folder to send it).', 'ok show');
    loadSummary();
  } catch (e) { adminMsg('sumMsg', e.message, 'bad show'); }
}

/* ── 8 · backup ─────────────────────────────────────────────────────────── */
async function loadBackup() {
  try {
    const r = await api('/api/backup');
    const st = r.status || {};
    const info = $('#bakInfo');
    if (info) {
      info.textContent = `${st.backups || 0} backup(s) · ` +
        `${(st.total_mb || 0)} MB total · last: ${st.last_at || 'never'}`;
    }
    const tb = $('#bakTbl');
    if (tb) {
      tb.querySelector('tbody').innerHTML = (r.backups || []).map(b => `
        <tr><td class="mono">${esc(b.name)}</td>
          <td class="num">${esc(b.size_mb)}</td>
          <td class="dim">${esc(b.at)}</td></tr>`).join('') ||
        '<tr><td colspan="3" class="muted">No backup yet.</td></tr>';
    }
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}
async function bakNow() {
  adminMsg('bakMsg', 'Taking the backup…', 'show');
  try {
    const r = await api('/api/backup', {method: 'POST'});
    if (!r.ok) { adminMsg('bakMsg', r.error || 'Backup failed', 'bad show'); return; }
    adminMsg('bakMsg', `Backup created — ${r.files} files, ${r.size_mb} MB.`,
             'ok show');
    loadBackup();
  } catch (e) { adminMsg('bakMsg', e.message, 'bad show'); }
}

/* ── 9 · google sheet mirror ────────────────────────────────────────────── */
async function loadSheetsMirror() {
  try {
    const r = await api('/api/sheets-mirror');
    const st = r.status || {};
    const info = $('#shmInfo');
    if (info) {
      info.textContent = st.available
        ? `ready · last update: ${st.last_at || 'never'} (${st.last_rows || 0} rows)`
        : 'Google Sheet credentials not found — set EKART_SHEET_CREDENTIALS';
    }
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}
async function shmRun() {
  adminMsg('shmMsg', 'Updating the sheet…', 'show');
  try {
    const r = await api('/api/sheets-mirror', {method: 'POST'});
    if (!r.ok) {
      adminMsg('shmMsg', r.error || 'Could not update the sheet', 'warn show');
    } else {
      adminMsg('shmMsg', `Sheet updated — ${r.rows} row(s) written.`, 'ok show');
    }
    loadSheetsMirror();
  } catch (e) { adminMsg('shmMsg', e.message, 'bad show'); }
}

/* ── 10 · retry queue ───────────────────────────────────────────────────── */
async function loadRetryQueue() {
  try {
    const r = await api('/api/retry-queue');
    const st = r.stats || {};
    const info = $('#rqInfo');
    if (info) {
      info.textContent = `${st.pending || 0} pending · ${st.done || 0} done · ` +
        `${st.failed || 0} failed`;
    }
    const tb = $('#rqTbl');
    if (tb) {
      tb.querySelector('tbody').innerHTML = (r.rows || []).map(x => `
        <tr><td class="mono">${esc(x.id)}</td>
          <td>${esc(x.kind)}</td>
          <td class="dim">${esc(x.note || '')}</td>
          <td class="num">${esc(x.attempts || 0)}</td>
          <td class="mono dim">${esc(x.next_at || '')}</td>
          <td>${esc(x.state || '')}</td>
          <td class="dim">${esc((x.last_error || '').slice(0, 60))}</td>
        </tr>`).join('') || '<tr><td colspan="7" class="muted">' +
        'The queue is empty.</td></tr>';
    }
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}
async function rqPump() {
  try {
    const r = await api('/api/retry-queue/pump', {method: 'POST'});
    adminMsg('rqMsg', `Processed ${r.processed || 0} item(s) — ` +
      `${r.done || 0} done, ${r.retry || 0} will be retried.`, 'ok show');
    loadRetryQueue();
  } catch (e) { adminMsg('rqMsg', e.message, 'bad show'); }
}
async function rqClear() {
  try {
    await api('/api/retry-queue/clear', {method: 'POST'});
    loadRetryQueue();
  } catch (e) { adminMsg('rqMsg', e.message, 'bad show'); }
}
/* ── MOBILE APP CRASH REPORTS (TeleCaller App / Delivery Boy App) ────── */
async function loadAppCrashes() {
  const tb = $('#crashTbl');
  if (!tb) return;
  const appSel = $('#crashApp');
  const appName = appSel ? appSel.value : '';
  try {
    const r = await api('/api/app/crashes?limit=100' +
      (appName ? '&app=' + encodeURIComponent(appName) : ''));
    const items = r.items || [];
    const info = $('#crashInfo');
    if (info) {
      info.textContent = items.length
        ? `${items.length} report(s) — newest first`
        : 'No crash reports — the apps are working fine';
    }
    tb.querySelector('tbody').innerHTML = items.map(x => `
      <tr><td class="mono dim">${esc(x.at || '')}</td>
        <td><span class="chip ${x.app === 'deliveryboy' ? 'purple' : 'info'}">
          ${esc(x.app === 'deliveryboy' ? 'Delivery Boy App'
              : x.app === 'telecaller' ? 'TeleCaller App' : (x.app || ''))}</span></td>
        <td class="mono dim">${esc(x.mobile || '—')}</td>
        <td>${esc(x.where || '—')}</td>
        <td>${esc((x.message || '').slice(0, 120))}</td>
      </tr>`).join('') || '<tr><td colspan="5" class="muted">' +
      'No crash reports. If an app shows an error, it is saved here.</td></tr>';
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}
async function crashClear() {
  if (!confirm('Delete all app crash reports?')) return;
  try {
    await api('/api/app/crashes/clear', {method: 'POST'});
    loadAppCrashes();
  } catch (e) { adminMsg('crashMsg', e.message, 'bad show'); }
}

/* ── MOBILE APP AUTO-UPDATE (APK publish) ─────────────────────────────── */
async function loadAppUpdates() {
  const tb = $('#updTbl');
  if (!tb) return;
  try {
    const r = await api('/api/app/updates');
    const ups = r.updates || {};
    const rows = Object.keys(ups).map(k => ups[k]).filter(x => x && x.app);
    const info = $('#updInfo');
    if (info) {
      const live = rows.filter(x => x.file_exists).length;
      info.textContent = live
        ? live + ' app(s) have a published update'
        : 'No update published yet';
    }
    tb.querySelector('tbody').innerHTML = rows.map(x => `
      <tr>
        <td><span class="chip ${x.app === 'deliveryboy' ? 'purple' : 'info'}">
          ${esc(x.label || x.app)}</span>
          <div class="dim" style="font-size:11px">${esc(x.package || '')}</div></td>
        <td>${x.file_exists
          ? `<b>${esc(x.version_name || '')}</b>
             <span class="dim">(code ${esc(x.version_code || 0)})</span>`
          : '<span class="dim">—</span>'}</td>
        <td class="num dim">${x.size
          ? (x.size / 1048576).toFixed(1) + ' MB' : '—'}</td>
        <td class="mono dim">${esc(x.published || '—')}</td>
        <td>${esc((x.notes || '').slice(0, 80) || '—')}</td>
        <td class="row-end" style="justify-content:flex-end;gap:7px">
          ${x.file_exists ? `<button class="btn ghost sm" data-upd-del="${esc(x.app)}">Remove</button>` : ''}
        </td>
      </tr>`).join('') || '<tr><td colspan="6" class="muted">Nothing published yet.</td></tr>';
    tb.querySelectorAll('[data-upd-del]').forEach(b => {
      b.onclick = () => removeAppUpdate(b.getAttribute('data-upd-del'));
    });
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}

async function publishAppUpdate() {
  const fileEl = $('#updFile');
  const appEl = $('#updApp');
  const notesEl = $('#updNotes');
  const mandEl = $('#updMandatory');
  const btn = $('#updPublishBtn');
  if (!fileEl || !fileEl.files || !fileEl.files.length) {
    adminMsg('updMsg', 'Choose the APK file first.', 'bad show');
    return;
  }
  const f = fileEl.files[0];
  if (!/\.apk$/i.test(f.name)) {
    adminMsg('updMsg', 'Only .apk files can be published.', 'bad show');
    return;
  }
  // multipart body front.php (PHP) nahi bhej sakta - is liye APK ko
  // raw bytes me, 4 MB ke chunks me upload karte hain.
  const CHUNK = 4 * 1024 * 1024;
  const total = Math.max(1, Math.ceil(f.size / CHUNK));
  const upload = 'u' + Date.now().toString(36) + Math.random()
    .toString(36).slice(2, 8);
  btn.disabled = true;
  adminMsg('updMsg', 'Uploading the APK (' +
    (f.size / 1048576).toFixed(1) + ' MB, ' + total + ' part(s))…',
    'show');
  try {
    for (let i = 0; i < total; i++) {
      const start = i * CHUNK;
      const end = Math.min(f.size, start + CHUNK);
      const part = await f.slice(start, end).arrayBuffer();
      const qs = new URLSearchParams({
        app: appEl ? appEl.value : 'telecaller',
        upload: upload,
        index: String(i),
        total: String(total),
        filename: f.name,
        notes: notesEl ? notesEl.value : '',
        mandatory: (mandEl && mandEl.checked) ? '1' : '0',
      });
      const r = await fetch('/api/app/update/upload?' + qs.toString(), {
        method: 'POST',
        body: part,
        credentials: 'same-origin',
        headers: {'Content-Type': 'application/octet-stream'},
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || j.ok === false) {
        throw new Error(j.error || ('upload failed (HTTP ' + r.status + ')'));
      }
      adminMsg('updMsg', 'Uploading… ' + Math.round(((i + 1) / total) * 100) +
        '% (' + (i + 1) + '/' + total + ')', 'show');
    }
    const j = await (await fetch('/api/app/updates',
      {credentials: 'same-origin'})).json();
    const up = (j.updates || {})[(appEl ? appEl.value : 'telecaller')] || {};
    adminMsg('updMsg', 'Published — version ' +
      (up.version_name || up.version_code || '?') +
      '. The app will offer this update the next time it starts.', 'ok show');
    fileEl.value = '';
    if (notesEl) notesEl.value = '';
    btn.disabled = false;
    loadAppUpdates();
  } catch (e) {
    adminMsg('updMsg', 'Upload failed: ' + (e.message || e), 'bad show');
    btn.disabled = false;
  }
}

async function removeAppUpdate(appName) {
  if (!confirm('Remove the published update for this app? The app will ' +
    'not be offered an update until a new APK is published.')) return;
  try {
    await api('/api/app/update/remove', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({app: appName}),
    });
    adminMsg('updMsg', 'The published update was removed.', 'ok show');
    loadAppUpdates();
  } catch (e) { adminMsg('updMsg', e.message, 'bad show'); }
}

async function tmsSessionRefresh() {
  adminMsg('rqMsg', 'Asking the VPN laptop for a new TMS session…', 'show');
  try {
    const r = await api('/api/tms/session-refresh', {method: 'POST'});
    if (r.ok) {
      adminMsg('rqMsg', 'Session refresh sent to the VPN laptop. It takes ' +
        'about 30-45 seconds.', 'ok show');
    } else {
      adminMsg('rqMsg', r.error || 'Could not send the refresh request.',
        'bad show');
    }
  } catch (e) { adminMsg('rqMsg', e.message, 'bad show'); }
}

/* ── 11 · security ──────────────────────────────────────────────────────── */
async function loadSecurity() {
  try {
    const r = await api('/api/admin/security');
    const s = r.security || {};
    const info = $('#secInfo');
    if (info) {
      info.textContent = `password ${s.password_changed ? 'changed' : 'default'} · ` +
        `2FA ${s.totp_enabled ? 'ON' : 'off'}`;
    }
  } catch (e) { console.error("ignore: " + e.message); /* ignore */ }
}
async function secChangePw() {
  try {
    const r = await api('/api/admin/password', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        old_password: ($('#secOld') || {}).value || '',
        new_password: ($('#secNew') || {}).value || ''
      })
    });
    if (!r.ok) { adminMsg('secMsg', r.error || 'Could not change', 'bad show'); return; }
    adminMsg('secMsg', 'The admin password was changed.', 'ok show');
    if ($('#secOld')) $('#secOld').value = '';
    if ($('#secNew')) $('#secNew').value = '';
    loadSecurity();
  } catch (e) { adminMsg('secMsg', e.message, 'bad show'); }
}
async function secSetup() {
  try {
    const r = await api('/api/admin/totp/setup', {method: 'POST'});
    const box = $('#secSecret');
    if (box) {
      box.classList.remove('hidden');
      box.innerHTML = `Secret: <b>${esc(r.secret || '')}</b><br>` +
        `Add it to your authenticator app (Google Authenticator / Authy), ` +
        `then type the 6-digit code below and press "Enable 2FA".`;
    }
    adminMsg('sec2faMsg', r.message || 'Setup started.', 'show');
  } catch (e) { adminMsg('sec2faMsg', e.message, 'bad show'); }
}
async function secEnable() {
  try {
    const r = await api('/api/admin/totp/enable', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({code: ($('#secCode') || {}).value || ''})
    });
    if (!r.ok) { adminMsg('sec2faMsg', r.error || 'Could not enable', 'bad show'); return; }
    adminMsg('sec2faMsg', 'Two-factor authentication is on.', 'ok show');
    const box = $('#secSecret');
    if (box) box.classList.add('hidden');
    loadSecurity();
  } catch (e) { adminMsg('sec2faMsg', e.message, 'bad show'); }
}
async function secDisable() {
  try {
    const r = await api('/api/admin/totp/disable', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({code: ($('#secCode') || {}).value || ''})
    });
    if (!r.ok) { adminMsg('sec2faMsg', r.error || 'Could not disable', 'bad show'); return; }
    adminMsg('sec2faMsg', 'Two-factor authentication is off.', 'warn show');
    loadSecurity();
  } catch (e) { adminMsg('sec2faMsg', e.message, 'bad show'); }
}

/* ── ADMIN VIEW LOADER ──────────────────────────────────────────────────── */
async function loadAdmin() {
  await loadAdminTeam();
  loadContactMissing();
  loadCallbacks();
  loadPincodes();
  loadCapacity();
  loadDeliveryRecords();
  loadSummary();
  loadBackup();
  loadSheetsMirror();
  loadRetryQueue();
  loadSecurity();
  loadAppCrashes();
  cmPoll();
}

/* ── NAV ── */
const VIEW_KEY = 'ekart.view';

function saveView(v) {
  try { localStorage.setItem(VIEW_KEY, v); } catch (e) { /* private mode */ }
  try { history.replaceState(null, '', '#' + v); } catch (e) { /* no history */ }
}

/* Reload ke baad wahi page khula rahe - URL hash pehle, phir localStorage. */
function restoreView() {
  let v = '';
  try { v = (location.hash || '').replace(/^#/, '').trim(); } catch (e) { }
  if (!v) { try { v = localStorage.getItem(VIEW_KEY) || ''; } catch (e) { } }
  if (v && $('#view-' + v)) { showView(v); return true; }
  return false;
}

function showView(v) {
  S.view = v;
  saveView(v);
  $$('.view').forEach(x => x.classList.add('hidden'));
  $('#view-' + v).classList.remove('hidden');
  $$('.nav-item').forEach(b => b.classList.toggle('active',
    b.dataset.view === v));
  $('#sidebar').classList.remove('open');
  document.body.classList.remove('nav-open');
  if (v === 'bags') { loadBags(); abiAutoPoll(); }
  else { stopBbDailyStatus(); stopAbiAutoPoll(); }
  if (v === 'items') loadItems();
  if (v === 'itemlist') { ilRestoreState(); loadItemList(); }
  if (v === 'bulk') loadBulkSection();
  else { stopBiPoll(); stopBbPoll(); }
  if (v === 'leads') loadLeads();
  if (v === 'labels') loadLabels();
  if (v === 'dashboard') { loadDashDp(); loadBagsCreator(); bcPoll(true); clPoll(true); frPoll(true); }
  else { bcPoll(false); clPoll(false); frPoll(false); stopBfPoll(); stopRsPoll(); }
  if (v === 'team') loadTeamSection();
  if (v === 'routes') { loadRoutes(); loadCreateUsers(); }
  if (v === 'advance') loadAdvance();
  if (v === 'reports') loadReports(REP_TAB);
  if (v === 'masterdashboard') loadMasterDash();
  if (v === 'stock') loadStock();
  if (v === 'hr') { loadHR(); loadAppAccess(); }
  if (v === 'health') loadHealth();
  if (v === 'logs') { loadLogs(); logAutoToggle(($('#logAuto') || {}).checked); loadBulkSpeed(); }
  else logAutoToggle(false);
  if (v === 'queues') loadQueues();
  else { stopCmPoll(); }
  qPolling(v === 'queues');
  if (v === 'admin') loadAdmin();
  else { stopCmPoll(); }
  if (v === 'shipments') loadShipments();
  if (v === 'search') checkVpn();
}

/* ── EVENTS ── */
function init() {
  $$('.nav-item').forEach(b => b.onclick = () => showView(b.dataset.view));
  $('#menuBtn').onclick = () => {
    const open = $('#sidebar').classList.toggle('open');
    document.body.classList.toggle('nav-open', open);
  };
  // Mobile: menu ke bahar tap karne par menu band ho jata hai
  const navBackdrop = $('#navBackdrop');
  if (navBackdrop) {
    navBackdrop.onclick = () => {
      $('#sidebar').classList.remove('open');
      document.body.classList.remove('nav-open');
    };
  }
  $('#refreshBtn').onclick = () => showView('search');
  // ── QUEUE MANAGER buttons ─────────────────────────────────────────
  $('#qRefresh').onclick = () => loadQueues();
  // ── LOGS / SERVER MONITOR buttons ─────────────────────────────────
  const logRefresh = $('#logRefresh');
  if (logRefresh) logRefresh.onclick = () => loadLogs();
  const logClear = $('#logClear');
  if (logClear) logClear.onclick = async () => {
    try {
      await api('/api/logs/clear', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: '{}'});
      await loadLogs();
      toast('Logs cleared', 'ok');
    } catch (e) { toast('Clear failed - ' + e.message, 'bad'); }
  };
  const logAuto = $('#logAuto');
  if (logAuto) logAuto.onchange = () => logAutoToggle(logAuto.checked);
  const bulkSpeedSave = $('#bulkSpeedSave');
  if (bulkSpeedSave) bulkSpeedSave.onclick = saveBulkSpeed;
  $('#qStopAll').onclick = async () => {
    const b = $('#qStopAll');
    if (!confirm('Stop all running queues?\n\n' +
      'Stopping pauses a queue only - data already fetched stays safe and ' +
      'each queue can be resumed later.')) return;
    b.disabled = true;
    try {
      const r = await api('/api/queues/stop-all', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: '{}'});
      const n = (r.stopped || []).length;
      toast(n ? ('Stopped ' + n + ' queue' + (n > 1 ? 's' : '') + ': ' +
        r.stopped.join(', '))
        : 'No queue was running', n ? 'ok' : '');
      await loadQueues();
    } catch (e) {
      toast('Stop all failed - ' + e.message, 'bad');
    }
    b.disabled = false;
  };
  $('#qPriority').onclick = async () => {
    const btn = $('#qPriority');
    btn.disabled = true;
    try {
      const r = await api('/api/queues/priority', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({kind: ''})
      });
      if (r.ok) {
        const kind = r.priority || '';
        btn.textContent = kind ? '🎯 Priority: ' + kind + ' (ON)' : '🎯 Priority Mode: OFF';
        btn.className = kind ? 'btn sm primary' : 'btn sm ghost';
        await loadQueues();
      } else {
        toast(r.error || 'Could not set priority mode', 'bad');
      }
    } catch (e) {
      toast('Priority toggle failed - ' + e.message, 'bad');
    } finally {
      btn.disabled = false;
    }
  };
  $('#searchRun').onclick = runSmartSearch;
  $('#searchSingle').onkeydown = e => { if (e.key === 'Enter') runSmartSearch(); };

  /* ── GENERIC LISTS: pagination + filter + delete ── */
  lsInit('shipments', loadShipments, 'shipments');
  // ── Manual sheet sync button for Shipments tab ──
  const sheetSyncShipBtn = $('#sheetSyncShipBtn');
  if (sheetSyncShipBtn) sheetSyncShipBtn.onclick = syncShipmentsToSheet;
  lsInit('bags', loadBags, 'bags');
  // ⚠️ (14-Dec round-34) BAGS sort - ascending / descending (user rule)
  const bagSortSel = $('#bagSortSel');
  if (bagSortSel) bagSortSel.onchange = () => {
    const st = ls('bags');
    st.sort = bagSortSel.value;
    st.order = st.sort ? (st.order || 'asc') : '';
    st.page = 1;
    loadBags();
  };
  const bagSortDir = $('#bagSortDir');
  if (bagSortDir) bagSortDir.onclick = () => {
    const st = ls('bags');
    st.order = (st.order === 'desc') ? 'asc' : 'desc';
    if (!st.sort) { st.sort = 'bag_tracking_id'; }
    loadBags();
  };
  lsInit('items', loadItems, 'items');
  lsInit('itemlist', loadItemList, 'itemlist');
  lsInit('leads', loadLeads, 'leads');
  lsInit('hubs', () => loadHubs(), 'hubs');
  lsInit('advrows', loadAdvanceRows, 'shipments');
  lsInit('reports', () => loadReports(REP_TAB), 'reports');
  lsInit('hr', loadHR, 'hr');
  lsInit('team', () => renderTeamMembers(ROUTES_LAST), 'team');
  lsInit('createusers', () => renderCreateUsers(CU_LAST || {team: [], summary: {}}), 'team');
  lsInit('appaccess', loadAppAccess, 'team');
  lsInit('cmissing', loadContactMissing, 'shipments');
  lsInit('callbacks', loadCallbacks, 'callbacks');
  lsInit('pincodes', loadPincodes, 'pincodes');

  /* ── BULK IMPORT (50k - 1 lakh IDs) ── */
  const biStartBtn = $('#biStart');
  if (biStartBtn) biStartBtn.onclick = biStart;
  const biCancelBtn = $('#biCancel');
  if (biCancelBtn) biCancelBtn.onclick = biCancel;
  const biResumeBtn = $('#biResume');
  if (biResumeBtn) biResumeBtn.onclick = biResume;
  const biClearBtn = $('#biClear');
  if (biClearBtn) biClearBtn.onclick = biClear;
  const biFile = $('#biFile');
  if (biFile) biFile.onchange = biFilePicked;
  biPoll();

  /* ── BULK LIST: auto-save + saved lists ── */
  const biIdsTa = $('#biIds');
  if (biIdsTa) {
    biIdsTa.addEventListener('input', biAutoSave);
    biIdsTa.addEventListener('paste', () => setTimeout(biAutoSave, 100));
    biIdsTa.addEventListener('blur', biAutoSave);
  }
  const blSaveBtn = $('#blSave');
  if (blSaveBtn) blSaveBtn.onclick = blSave;
  const blForgetBtn = $('#blForget');
  if (blForgetBtn) blForgetBtn.onclick = blForget;

  /* ── SUPER BULK BAG IDs (10,000+, background) ── */
  const bbStartBtn = $('#bbStart');
  if (bbStartBtn) bbStartBtn.onclick = bbStart;
  const bbCancelBtn = $('#bbCancel');
  if (bbCancelBtn) bbCancelBtn.onclick = bbCancel;
  const bbResumeBtn = $('#bbResume');
  if (bbResumeBtn) bbResumeBtn.onclick = bbResume;
  const bbClearBtn = $('#bbClear');
  if (bbClearBtn) bbClearBtn.onclick = bbClear;
  const bbFile = $('#bbFile');
  if (bbFile) bbFile.onchange = bbFilePicked;
  const bbIdsTa = $('#bbIds');
  if (bbIdsTa) {
    bbIdsTa.addEventListener('input', bbAutoSave);
    bbIdsTa.addEventListener('paste', () => setTimeout(bbAutoSave, 100));
    bbIdsTa.addEventListener('blur', bbAutoSave);
  }
  const bbSaveBtn = $('#bbSave');
  if (bbSaveBtn) bbSaveBtn.onclick = bbSaveList;
  const bbForgetBtn = $('#bbForget');
  if (bbForgetBtn) bbForgetBtn.onclick = bbForget;

  /* ── DAILY 5K AUTO-RUN ── */
  const bbDailySaveBtn = $('#bbDailySave');
  if (bbDailySaveBtn) bbDailySaveBtn.onclick = bbDailySave;
  const bbDailyRunBtn = $('#bbDailyRun');
  if (bbDailyRunBtn) bbDailyRunBtn.onclick = bbDailyRun;
  const bbDailyPauseBtn = $('#bbDailyPause');
  if (bbDailyPauseBtn) bbDailyPauseBtn.onclick = bbDailyPause;
  const bbDailyFile = $('#bbDailyFile');
  if (bbDailyFile) bbDailyFile.onchange = bbDailyFilePicked;
  bbDailyStatus();
  BB_DAILY_TIMER = setInterval(bbDailyStatus, 60000);

  /* ── DELETE BY PREFIX (modal) ── */
  const pgPrev = $('#pgPreview');
  if (pgPrev) pgPrev.onclick = pgPreview;
  const pgOpen = $('#pgOpenBtn');
  if (pgOpen) pgOpen.onclick = openPurge;

  /* ── DELETE EXCLUDED DATA (Exclusions menu - 08-Dec) ── */
  const pePrev = $('#pePreview');
  if (pePrev) pePrev.onclick = pePreview;
  const peRunBtn = $('#peRun');
  if (peRunBtn) peRunBtn.onclick = peRun;
  const exclDelOpen = $('#exclDelBtn');
  if (exclDelOpen) exclDelOpen.onclick = openPurgeExcl;
  const exclDelPrev = $('#exclDelPreview');
  if (exclDelPrev) exclDelPrev.onclick = async () => {
    openPurgeExcl();
    await pePreview();
  };

  /* ── DELETE ALL (all bag IDs / all shipments - 12-Dec) ── */
  const delAllBagsBtn = $('#delAllBagsBtn');
  if (delAllBagsBtn) delAllBagsBtn.onclick = () => delAllRun('bags');
  const delAllShipBtn = $('#delAllShipmentsBtn');
  if (delAllShipBtn) delAllShipBtn.onclick = () => delAllRun('shipments');

  /* ── ALL_BAG_IDS -> SHEET (manual push - 08-Dec) ── */
  const abiBtn = $('#pushAllBagIds');
  if (abiBtn) abiBtn.onclick = pushAllBagIds;

  /* ── BAG FOLLOW-UP (bag ke shipments -> All Shipments) ── */
  const bfStartBtn = $('#bfStart');
  if (bfStartBtn) bfStartBtn.onclick = bfStart;
  const bfResumeBtn = $('#bfResume');
  if (bfResumeBtn) bfResumeBtn.onclick = bfResume;
  const bfCancelBtn = $('#bfCancel');
  if (bfCancelBtn) bfCancelBtn.onclick = bfCancel;
  bfPoll();

  /* ── REFRESH ALL STATUSES (dashboard one-click) ── */
  const rsStartBtn = $('#rsStart');
  if (rsStartBtn) rsStartBtn.onclick = rsStart;
  const rsResumeBtn = $('#rsResume');
  if (rsResumeBtn) rsResumeBtn.onclick = rsResume;
  const rsCancelBtn = $('#rsCancel');
  if (rsCancelBtn) rsCancelBtn.onclick = rsCancel;
  rsPoll();

  /* ── ADMIN & TOOLS (TOP 15) ── */
  const on = (id, fn) => { const el = $('#' + id); if (el) el.onclick = fn; };
  on('cmFetchMissingBtn', cmFetchMissing);
  on('cmFetchSelectedBtn', cmFetchSelected);
  on('cmResumeBtn', cmResume);
  on('cmCancelBtn', cmCancel);
  on('baAssignBtn', baAssign);
  on('baPreviewBtn', baPreview);
  on('cbAddBtn', cbAdd);
  on('ptSaveBtn', ptSave);
  on('ptApplyBtn', ptApply);
  on('capSaveBtn', capSave);
  on('dlvReloadBtn', loadDeliveryRecords);
  on('dlvExportBtn', dlvExport);
  on('sumSendBtn', sumSend);
  on('sumReloadBtn', loadSummary);
  on('bakNowBtn', bakNow);
  on('bakReloadBtn', loadBackup);
  on('shmRunBtn', shmRun);
  on('shmReloadBtn', loadSheetsMirror);
  on('rqPumpBtn', rqPump);
  on('rqClearBtn', rqClear);
  on('tmsSessionBtn', tmsSessionRefresh);
  on('rqReloadBtn', loadRetryQueue);
  on('crashLoadBtn', loadAppCrashes);
  on('crashClearBtn', crashClear);
  const crashApp = $('#crashApp');
  if (crashApp) crashApp.onchange = loadAppCrashes;
  on('updPublishBtn', publishAppUpdate);
  on('updRefreshBtn', loadAppUpdates);
  loadAppUpdates();
  on('secPwBtn', secChangePw);
  on('secSetupBtn', secSetup);
  on('secEnableBtn', secEnable);
  on('secDisableBtn', secDisable);
  const cbFilter = document.querySelector('[data-lstools="callbacks"] .ls-filter');
  if (cbFilter) cbFilter.onchange = loadCallbacks;
  const cbDue = document.querySelector('[data-lstools="callbacks"] .ls-check');
  if (cbDue) cbDue.onchange = loadCallbacks;
  const dlvDp = $('#dlvDp');
  if (dlvDp) dlvDp.onchange = loadDeliveryRecords;
  const dlvDay = $('#dlvDay');
  if (dlvDay) dlvDay.onchange = loadDeliveryRecords;

  // Item Search (keyword wise -> single search for the selected products)
  const ilSearch = $('#ilSearch');
  const ilRunSearch = () => {
    ls('itemlist').page = 1;
    IL_SEL.clear();
    IL_MAP = {};
    loadItemList();
  };
  if (ilSearch) {
    let ilT = null;
    ilSearch.oninput = () => {
      clearTimeout(ilT);
      ilT = setTimeout(ilRunSearch, 400);
    };
    ilSearch.onkeydown = e => {
      if (e.key === 'Enter') { e.preventDefault(); ilRunSearch(); }
    };
  }
  const ilKwBtn = $('#ilSearchBtn');
  if (ilKwBtn) ilKwBtn.onclick = ilRunSearch;
  const ilKwClear = $('#ilClearKw');
  if (ilKwClear) ilKwClear.onclick = () => {
    if (ilSearch) ilSearch.value = '';
    const ilPhrase = $('#ilPhrase');
    if (ilPhrase) ilPhrase.value = '';
    ilRunSearch();
  };
  const ilPhraseBox = $('#ilPhrase');
  if (ilPhraseBox) {
    let ilPT = null;
    ilPhraseBox.oninput = () => {
      clearTimeout(ilPT);
      ilPT = setTimeout(ilRunSearch, 400);
    };
    ilPhraseBox.onkeydown = e => {
      if (e.key === 'Enter') { e.preventDefault(); ilRunSearch(); }
    };
  }
  const ilAvail = $('#ilAvailOnly');
  if (ilAvail) ilAvail.onchange = () => {
    // checkbox ON -> Stock select bhi 'yes'
    const sel = $('#ilFStock');
    if (sel && ilAvail.checked) sel.value = 'yes';
    ls('itemlist').page = 1;
    ilSaveState();
    loadItemList();
  };
  // ── Super advanced filter buttons ──
  const ilFStock = $('#ilFStock');
  if (ilFStock) ilFStock.onchange = () => {
    const av = $('#ilAvailOnly');
    if (av) av.checked = (ilFStock.value === 'yes');
  };
  const ilFApply = $('#ilFApply');
  if (ilFApply) ilFApply.onclick = () => {
    ls('itemlist').page = 1;
    ilSaveState();
    loadItemList();
  };
  const ilFReset = $('#ilFReset');
  if (ilFReset) ilFReset.onclick = () => {
    IL_FIELDS.forEach(id => {
      const e = $('#' + id);
      if (!e) return;
      if (id === 'ilFStock' || id === 'ilFSort') {
        e.value = (id === 'ilFStock') ? 'any' : 'count_desc';
      } else e.value = '';
    });
    const av = $('#ilAvailOnly');
    if (av) av.checked = false;
    const kw = $('#ilSearch');
    if (kw) kw.value = '';
    ls('itemlist').page = 1;
    ilSaveState();
    loadItemList();
  };
  // Enter key se bhi apply
  ['ilFMinCount', 'ilFMaxCount', 'ilFMinCod', 'ilFMaxCod', 'ilFHub',
    'ilFGrp', 'ilFVars', 'ilFExcl', 'ilFIncl'].forEach(id => {
      const e = $('#' + id);
      if (e) e.onkeydown = ev => {
        if (ev.key === 'Enter') {
          ev.preventDefault();
          ls('itemlist').page = 1;
          ilSaveState();
          loadItemList();
        }
      };
    });
  const ilMatchAll = $('#ilMatchAllBtn');
  if (ilMatchAll) ilMatchAll.onclick = ilSelectAllMatching;
  const ilStockRef = $('#ilStockRefresh');
  if (ilStockRef) ilStockRef.onclick = async () => {
    ilStockRef.disabled = true;
    const si = $('#ilStockInfo');
    if (si) si.textContent = 'refreshing from Google Sheet…';
    try {
      const r = await api('/api/products/refresh', { method: 'POST' });
      if (!r || !r.ok) throw new Error((r && r.error) || 'refresh fail');
      // background me chalta hai - poll karo (max 90s)
      let st = null;
      for (let i = 0; i < 30; i++) {
        await new Promise(res => setTimeout(res, 3000));
        const p = await api('/api/products');
        st = p && p.status;
        if (st && st.count) break;
      }
      if (st && st.count) {
        toast(`Stock list refreshed — ${st.count} products`, 'ok');
      } else {
        toast('Stock list refresh slow hai — baad me check karo', 'warn');
      }
    } catch (e) {
      toast('Refresh fail: ' + e.message, 'bad');
    }
    await loadItemList();
    ilStockRef.disabled = false;
  };
  const ilAll = $('#ilAllBtn');
  if (ilAll) ilAll.onclick = () => {
    IL_ROWS.forEach(r => IL_SEL.add(r.key));
    renderItemList();
  };
  const ilNone = $('#ilNoneBtn');
  if (ilNone) ilNone.onclick = () => {
    IL_SEL.clear();
    IL_MAP = {};
    renderItemList();
  };
  const ilRun = $('#ilSingleBtn');
  if (ilRun) ilRun.onclick = runItemSingleSearch;
  const ilAssign = $('#ilAssignBtn');
  if (ilAssign) ilAssign.onclick = assignSelectedItems;
  const ilDel = $('#ilDeleteBtn');
  if (ilDel) ilDel.onclick = deleteSelectedItems;

  // Team Members (own section) - role / status filter
  const teamRole = $('#teamRoleFilter');
  if (teamRole) teamRole.onchange = () => {
    ls('team').page = 1;
    ls('team').sel.clear();
    renderTeamMembers(ROUTES_LAST);
  };
  const teamState = $('#teamStateFilter');
  if (teamState) teamState.onchange = () => {
    ls('team').page = 1;
    ls('team').sel.clear();
    renderTeamMembers(ROUTES_LAST);
  };
  // Hubs (hub-wise delivery partner + bridge number)
  const hubSearch = $('#hubSearch');
  if (hubSearch) {
    let hT = null;
    hubSearch.oninput = () => {
      clearTimeout(hT);
      hT = setTimeout(() => {
        ls('hubs').page = 1;
        loadHubs();
      }, 250);
    };
  }
  const hubSave = $('#hubSaveBtn');
  if (hubSave) hubSave.onclick = saveHubAssignment;
  // Automatic Advance Filter
  const advRun = $('#advRunBtn');
  if (advRun) advRun.onclick = runAdvance;
  const advStop = $('#advStopBtn');
  if (advStop) advStop.onclick = () => {
    if (ADV_TIMER) clearTimeout(ADV_TIMER);
    ADV_TIMER = null;
    $('#advRunBtn').disabled = false;
    $('#advStopBtn').disabled = true;
    $('#advProgress').textContent = 'Stopped watching (the server run keeps ' +
      'going until it finishes)';
  };
  const advCfg = $('#advSaveCfgBtn');
  if (advCfg) advCfg.onclick = saveAdvanceConfig;
  const advPre = $('#advSavePrefixBtn');
  if (advPre) advPre.onclick = saveAdvancePrefixes;
  const advBagsTa = $('#advBags');
  if (advBagsTa) {
    advBagsTa.addEventListener('input', advAutoSave);
    advBagsTa.addEventListener('paste', () => setTimeout(advAutoSave, 100));
    advBagsTa.addEventListener('blur', advAutoSave);
  }
  const advLoadListBtn = $('#advLoadList');
  if (advLoadListBtn) advLoadListBtn.onclick = advLoadSavedList;
  const advForgetListBtn = $('#advForgetList');
  if (advForgetListBtn) advForgetListBtn.onclick = advForgetSavedList;
  const advAreaSave = $('#rtAreaSaveBtn');
  if (advAreaSave) advAreaSave.onclick = saveAreas;
  const advAreaReload = $('#rtAreaReloadBtn');
  if (advAreaReload) advAreaReload.onclick = loadRoutes;
  const advAreaAdd = $('#rtDpAddBtn');
  if (advAreaAdd) advAreaAdd.onclick = addDeliveryBoy;
  const advAreaAsc = $('#rtAreaAsc');
  if (advAreaAsc) advAreaAsc.onclick = () => sortAreas(1);
  const advAreaDesc = $('#rtAreaDesc');
  if (advAreaDesc) advAreaDesc.onclick = () => sortAreas(-1);
  const rtApply = $('#rtApplyBtn');
  if (rtApply) rtApply.onclick = applyRoutes;
  const rtSheetPins = $('#rtSheetPinsBtn');
  if (rtSheetPins) rtSheetPins.onclick = async () => {
    rtSheetPins.disabled = true;
    const msg = $('#rtAreaMsg');
    if (msg) msg.textContent = 'Google Sheet se pincode map import ho raha hai\u2026';
    try {
      const r = await api('/api/dpareas/import-sheet', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: '{}'
      });
      if (!r || !r.ok) throw new Error((r && r.error) || 'import fail');
      if (msg) {
        msg.textContent = r.imported + ' pincode(s) import hue'
          + (r.skipped_not_in_team ? ' \u00b7 ' + r.skipped_not_in_team +
             ' team me nahi the (skip)' : '');
      }
      toast('Pincode map imported: ' + r.imported + ' pincode(s)', 'ok');
      await loadRoutes();
    } catch (e) {
      if (msg) msg.textContent = 'Import fail: ' + e.message;
      toast('Pincode import fail: ' + e.message, 'bad');
    } finally {
      rtSheetPins.disabled = false;
    }
  };
  /* ── delivery boy bridge numbers (bulk) ── */
  const brPv = $('#brPreviewBtn');
  if (brPv) brPv.onclick = brPreview;
  const brGo = $('#brRunBtn');
  if (brGo) brGo.onclick = brRun;
  const brSel = $('#brDp');
  if (brSel) brSel.onchange = () => brPreview();
  const brSc = $('#brScope');
  if (brSc) brSc.onchange = () => brPreview();
  const brSide = $('#brSide');
  if (brSide) brSide.onchange = async () => {
    await loadBridgeDp();
    brPreview();
  };
  const cuCreate = $('#cuCreateBtn');
  if (cuCreate) cuCreate.onclick = createUserProfile;
  const goRoutes = $('#advGoRoutes');
  if (goRoutes) goRoutes.onclick = () => showView('routes');
  const advSrch = $('#advSearch');
  if (advSrch) {
    let aT = null;
    advSrch.oninput = () => {
      clearTimeout(aT);
      aT = setTimeout(loadAdvanceRows, 300);
    };
  }
  const advPick = $('#advPinPick');
  if (advPick) advPick.onchange = loadAdvanceRows;
  // ── PAYU PAYMENT GATEWAY (round-39) - Admin & Tools card + dashboard toggle
  async function payuLoad() {
    const info = $('#payuInfo'), tg = $('#payuToggleBtn');
    const dt = $('#dashPayuToggle');
    try {
      const r = await api('/api/payu/config');
      const c = r.payu || {};
      const on = !!c.enabled;
      if (info) info.textContent =
        `Status: ${on ? 'ON' : 'OFF'} · mode: ${c.mode} · key: ${c.key_set ? 'set' : 'MISSING'} · salt: ${c.salt_set ? 'set' : 'MISSING'}`;
      if (tg) { tg.textContent = on ? '⏸ TURN OFF' : '▶ TURN ON';
        tg.className = 'btn ' + (on ? 'ghost' : 'primary'); }
      if (dt) dt.textContent = `PayU: ${on ? 'ON' : 'OFF'}`;
      const ms = $('#payuModeSel');
      if (ms && c.mode) ms.value = c.mode;
    } catch (e) {
      if (info) info.textContent = 'PayU config unavailable';
    }
  }
  const payuToggle = $('#payuToggleBtn');
  if (payuToggle) payuToggle.onclick = async () => {
    const cur = ($('#payuInfo').textContent || '').includes('ON');
    const r = await api('/api/payu/config', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: !cur }),
    });
    toast(r.ok ? ('PayU ' + (r.payu.enabled ? 'ON' : 'OFF')) :
      (r.error || 'fail'), r.ok ? 'ok' : 'bad');
    payuLoad();
  };
  const payuSave = $('#payuSaveBtn');
  if (payuSave) payuSave.onclick = async () => {
    const msg = $('#payuMsg');
    const body = { mode: ($('#payuModeSel') || {}).value };
    const k = ($('#payuKeyIn') || {}).value || '';
    const sl = ($('#payuSaltIn') || {}).value || '';
    if (k.trim()) body.key = k.trim();
    if (sl.trim()) body.salt = sl.trim();
    if (msg) { msg.className = 'hint'; msg.textContent = 'Saving…'; }
    try {
      const r = await api('/api/payu/config', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (!r.ok) throw new Error(r.error || 'fail');
      if (msg) msg.textContent = '✓ saved';
      toast('PayU config saved', 'ok');
      if ($('#payuKeyIn')) $('#payuKeyIn').value = '';
      if ($('#payuSaltIn')) $('#payuSaltIn').value = '';
      payuLoad();
    } catch (e) {
      if (msg) msg.textContent = 'Fail: ' + e.message;
      else toast('PayU save fail: ' + e.message, 'bad');
    }
  };
  const dashPayu = $('#dashPayuToggle');
  if (dashPayu) dashPayu.onclick = async () => {
    const cur = (dashPayu.textContent || '').includes('ON');
    try {
      const r = await api('/api/payu/config', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: !cur }),
      });
      if (!r.ok) throw new Error(r.error || 'fail');
      toast('PayU ' + (r.payu.enabled ? 'ON' : 'OFF'), 'ok');
      payuLoad();
    } catch (e) { toast('Fail: ' + e.message, 'bad'); }
  };
  payuLoad();
  // Call reports tabs
  $$('[data-rep]').forEach(b => b.onclick = () => loadReports(b.dataset.rep));
  const sbp = $('#saveBridgePhone');
  if (sbp) sbp.onclick = async () => {
    const v = ($('#searchBridgePhone').value || '').trim();
    if (!v) { toast('Enter the telecaller mobile number', 'bad'); return; }
    try {
      const r = await api('/api/settings', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ bridge_phone: v })
      });
      if (r.ok === false) { toast(r.error || 'fail', 'bad'); return; }
      toast('Bridge phone saved', 'ok');
    } catch (e) { toast('Fail: ' + e.message, 'bad'); }
  };
  $$('.tab[data-smode]').forEach(t => t.onclick = () => {
    $$('.tab[data-smode]').forEach(x => x.classList.remove('active'));
    t.classList.add('active');
    SM_MODE = t.dataset.smode;
    const single = SM_MODE.endsWith('_single');
    $('#searchSingleField').classList.toggle('hidden', !single);
    $('#searchBulkField').classList.toggle('hidden', single);
    const bag = SM_MODE.startsWith('bag');
    $('#searchIdLabel').textContent = bag ? 'Bag ID' : 'Tracking ID';
    $('#searchBulkLabel').textContent = bag
      ? 'Bag IDs (ek line per ID)' : 'Tracking IDs (ek line per ID)';
    $('#searchSingle').placeholder = bag
      ? 'EAIRDED-546515' : 'CMDC0006435087';
    $('#searchBulk').placeholder = bag
      ? 'EAIRDED-546515\nEBBIKOL-2096321'
      : 'CMDC0006435087\nCMDC0006435088';
    $('#searchBridge').parentElement.style.display = bag ? 'none' : '';
    $('#searchBridgePhone').style.display = bag ? 'none' : '';
  });
  const exportMenu = $('#exportMenu');
  const exportBtn = $('#exportBtn');
  const closeExportMenu = () => {
    exportMenu.classList.add('hidden');
    exportBtn.setAttribute('aria-expanded', 'false');
  };
  exportBtn.onclick = e => {
    e.stopPropagation();
    const open = exportMenu.classList.toggle('hidden');
    exportBtn.setAttribute('aria-expanded', open ? 'false' : 'true');
  };
  exportMenu.onclick = e => {
    const b = e.target.closest('button[data-export]');
    if (!b) return;
    closeExportMenu();
    downloadExport(b.dataset.export);
  };
  /* ── EXPORT (CSV / TXT / JSON / Excel) ──
     Chhota file turant download hota hai. Bada Excel report background
     me banta hai (nginx 60 s limit) - uske liye UI poll karta hai. */
  $$('[data-export]').forEach(b => {
    if (b.closest('#exportMenu')) return;
    b.onclick = () => downloadExport(b.dataset.export);
  });

  function saveBlob(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(url); a.remove(); }, 2000);
  }

  function pollExport(jobId, kind) {
    toast('Preparing the Excel report. It will download when ready.', 'ok');
    const t = setInterval(async () => {
      try {
        const r = await fetch('/api/export/xlsx/status?job_id=' +
          encodeURIComponent(jobId), {credentials: 'same-origin'});
        const j = await r.json();
        const st = j.job || {};
        if (st.status === 'done') {
          clearInterval(t);
          const res = await fetch('/api/export/xlsx/download?file=' +
            encodeURIComponent(st.file), {credentials: 'same-origin'});
          if (!res.ok) { toast('Download failed', 'bad'); return; }
          const blob = await res.blob();
          saveBlob(blob, st.file || ('ekart-smart-shipments.' + kind));
          toast('Excel report ready - download started', 'ok');
        } else if (st.status === 'error') {
          clearInterval(t);
          toast('Export failed: ' + (st.error || 'unknown error'), 'bad');
        }
      } catch (e) { /* keep polling - network hiccup */ }
    }, 2000);
  }

  async function downloadExport(kind) {
    const url = '/api/export.' + kind + '?' + queryString();
    let res;
    try {
      res = await fetch(url, {credentials: 'same-origin'});
    } catch (e) {
      toast('Export failed: ' + e.message, 'bad');
      return;
    }
    const ct = (res.headers.get('content-type') || '').toLowerCase();
    if (ct.indexOf('application/json') >= 0) {
      let j = {};
      try { j = await res.json(); } catch (e) { /* not json */ }
      if (j.async && j.job_id) { pollExport(j.job_id, kind); return; }
      toast(j.error || 'Export failed', 'bad');
      return;
    }
    if (!res.ok) {
      toast('Export failed (HTTP ' + res.status + ')', 'bad');
      return;
    }
    const blob = await res.blob();
    saveBlob(blob, 'ekart-smart-shipments.' + kind);
    toast('Download started', 'ok');
  }
  document.addEventListener('click', e => {
    if (!e.target.closest('.export-wrap')) closeExportMenu();
  });
  $$('[data-close]').forEach(b => b.onclick = () =>
    b.closest('.modal').classList.add('hidden'));

  let t;
  $('#globalSearch').oninput = e => {
    clearTimeout(t);
    t = setTimeout(() => {
      S.q = e.target.value.trim();
      S.page = 1;
      ls('shipments').q = S.q;
      ls('shipments').page = 1;
      ls('bags').q = S.q;
      ls('bags').page = 1;
      ls('items').q = S.q;
      ls('items').page = 1;
      // list ke search boxes bhi sync
      $$('.ls-q').forEach(inp => { inp.value = S.q; });
      if (S.view === 'shipments') loadShipments();
      else if (S.view === 'bags') loadBags();
      else if (S.view === 'items') loadItems();
    }, 280);
  };
  document.addEventListener('keydown', e => {
    if (e.key === '/' && document.activeElement.tagName !== 'INPUT'
      && document.activeElement.tagName !== 'TEXTAREA') {
      e.preventDefault(); $('#globalSearch').focus();
    }
    if (e.key === 'Escape') $$('.modal').forEach(m => m.classList.add('hidden'));
  });
  const bind = (id, key) => {
    $(id).onchange = e => { S.filters[key] = e.target.value; S.page = 1; loadShipments(); };
  };
  bind('#fGroup', 'group'); bind('#fHub', 'hub'); bind('#fTier', 'tier');
  bind('#fType', 'type'); bind('#fDeliv', 'delivered');
  bind('#fPromise', 'promise'); bind('#fDays', 'days');
  $('#clearFilters').onclick = () => {
    Object.keys(S.filters).forEach(k => S.filters[k] = '');
    $$('.filter-bar .sel').forEach(s => s.value = '');
    S.page = 1; loadShipments();
  };
  /* ── "Show excluded" toggle ── */
  shRestoreHidden();
  const shHid = $('#shShowHidden');
  if (shHid) shHid.onchange = () => {
    shSaveHidden();
    ls('shipments').page = 1;
    loadShipments();
  };

  /* ── TRACKING-ID PREFIX EXCLUSION ── */
  const pApply = $('#prefixApply');
  if (pApply) pApply.onclick = applyPrefixFilter;
  const pClear = $('#prefixClear');
  if (pClear) pClear.onclick = async () => {
    $('#prefixInput').value = '';
    const box = $('#prefixPos4');
    if (box) box.checked = false;
    const boxR = $('#prefixPos4R');
    if (boxR) boxR.checked = false;
    S.pos4 = [];
    await applyPrefixFilter();
  };
  const pBox = $('#prefixPos4');
  if (pBox) pBox.onchange = () => applyPrefixFilter();
  const pBoxR = $('#prefixPos4R');
  if (pBoxR) pBoxR.onchange = () => applyPrefixFilter();
  const pInput = $('#prefixInput');
  if (pInput) {
    pInput.onkeydown = e => { if (e.key === 'Enter') applyPrefixFilter(); };
  }
  const pAdd = $('#prefixAdd');
  if (pAdd) pAdd.onclick = async () => {
    const inp = $('#prefixInput');
    if (!inp) return;
    const cur = (inp.value || '').split(/[,\s;]+/).map(x => x.trim().toUpperCase())
      .filter(Boolean);
    const add = (inp.value || '').trim().toUpperCase();
    if (!add) { toast('Type a prefix first', 'bad'); return; }
    if (!cur.includes(add)) cur.push(add);
    inp.value = cur.join(', ');
    await applyPrefixFilter();
  };
  const pPos4Add = $('#prefixPos4Add');
  if (pPos4Add) pPos4Add.onclick = async () => {
    const inp = $('#prefixPos4Input');
    if (!inp) return;
    const ch = (inp.value || '').trim().toUpperCase().charAt(0);
    if (!ch) { toast('Type one character', 'bad'); return; }
    if (!S.pos4.includes(ch)) S.pos4 = (S.pos4 || []).concat([ch]);
    inp.value = '';
    await applyPrefixFilter();
  };
  const pPos4In = $('#prefixPos4Input');
  if (pPos4In) {
    pPos4In.onkeydown = e => {
      if (e.key === 'Enter' && pPos4Add) pPos4Add.onclick();
    };
  }
  const pDef = $('#prefixDefaults');
  if (pDef) pDef.onclick = async () => {
    try {
      const d = await api('/api/prefix-filter');
      const def = (d && d.defaults) || {};
      const inp = $('#prefixInput');
      if (inp) inp.value = (def.prefixes || []).join(', ');
      S.pos4 = (def.pos4 || []).slice();
      const b = $('#prefixPos4');
      if (b) b.checked = S.pos4.includes('P');
      const br = $('#prefixPos4R');
      if (br) br.checked = S.pos4.includes('R');
      await applyPrefixFilter();
    } catch (e) { toast('Fail: ' + e.message, 'bad'); }
  };
  /* removable chips - prefix / pos4 / status */
  const pc = $('#prefixChips');
  if (pc) pc.onclick = async e => {
    const el = e.target.closest('[data-rm-pfx]');
    if (!el) return;
    const v = el.dataset.rmPfx;
    S.prefixes = (S.prefixes || []).filter(x => x !== v);
    const inp = $('#prefixInput');
    if (inp) inp.value = S.prefixes.join(', ');
    await applyPrefixFilter();
  };
  const zc = $('#prefixPos4Chips');
  if (zc) zc.onclick = async e => {
    const el = e.target.closest('[data-rm-pos4]');
    if (!el) return;
    const v = el.dataset.rmPos4;
    S.pos4 = (S.pos4 || []).filter(x => x !== v);
    await applyPrefixFilter();
  };

  /* ── STATUS EXCLUSION ── */
  const sApply = $('#statusApply');
  if (sApply) sApply.onclick = applyStatusFilter;
  const sClear = $('#statusClear');
  if (sClear) sClear.onclick = async () => {
    const inp = $('#statusInput');
    if (inp) inp.value = '';
    const list = $('#statusList');
    if (list) {
      list.querySelectorAll('input').forEach(cb => { cb.checked = false; });
      list.querySelectorAll('label').forEach(l => l.classList.remove('on'));
    }
    await applyStatusFilter();
  };
  const sBox = $('#statusRto');
  if (sBox) sBox.onchange = () => applyStatusFilter();
  const sInput = $('#statusInput');
  if (sInput) {
    sInput.onkeydown = e => { if (e.key === 'Enter') applyStatusFilter(); };
  }
  const sAdd = $('#statusAdd');
  if (sAdd) sAdd.onclick = async () => {
    const inp = $('#statusInput');
    if (!inp) return;
    const raw = (inp.value || '').split(/[,\n;]+/).map(x => x.trim())
      .filter(Boolean);
    if (!raw.length) { toast('Type a status name first', 'bad'); return; }
    const cur = (S.statuses || []).slice();
    raw.forEach(s => {
      if (!cur.some(x => String(x).toLowerCase() === s.toLowerCase())) cur.push(s);
    });
    inp.value = cur.join(', ');
    await applyStatusFilter();
  };
  const sc = $('#statusChips');
  if (sc) sc.onclick = async e => {
    const el = e.target.closest('[data-rm-st]');
    if (!el) return;
    const v = el.dataset.rmSt;
    S.statuses = (S.statuses || []).filter(x =>
      String(x).toLowerCase() !== String(v).toLowerCase());
    const inp = $('#statusInput');
    if (inp) inp.value = S.statuses.join(', ');
    await applyStatusFilter();
  };
  const sDef = $('#statusDefaults');
  if (sDef) sDef.onclick = async () => {
    try {
      const d = await api('/api/status-filter');
      const def = (d && d.defaults) || {};
      const inp = $('#statusInput');
      if (inp) inp.value = (def.statuses || []).join(', ');
      await applyStatusFilter();
    } catch (e) { toast('Fail: ' + e.message, 'bad'); }
  };

  /* ── LOGOUT ── */
  $('#logoutBtn').onclick = async () => {
    try { await fetch('/api/logout', { method: 'POST' }); } catch (e) {}
    location.href = '/login';
  };

  /* ── LEADS ── */
  let lT = null;
  $('#leadSearch').oninput = () => {
    clearTimeout(lT);
    lT = setTimeout(() => { ls('leads').page = 1; loadLeads(); }, 320);
  };
  $('#leadFilter').onchange = () => { ls('leads').page = 1; renderLeadRows(); };
  // ── Hide delivered + cancelled (leads board) ──────────────────────────
  const leadHideDone = $('#leadHideDone');
  if (leadHideDone) {
    leadHideDone.onclick = () => {
      LEAD_HIDE_DONE = !LEAD_HIDE_DONE;
      leadHideDone.classList.toggle('primary', LEAD_HIDE_DONE);
      leadHideDone.classList.toggle('ghost', !LEAD_HIDE_DONE);
      leadHideDone.textContent = LEAD_HIDE_DONE
        ? '✅ Show delivered + cancelled'
        : '🚫 Hide delivered + cancelled';
      ls('leads').page = 1;
      loadLeads();
    };
  }
  const leadAll = $('#leadAll');
  if (leadAll) {
    leadAll.classList.add('ls-all');
    leadAll.dataset.lskey = 'leads';
    leadAll.onchange = () => {
      const rows = leadFiltered();
      if (leadAll.checked) rows.forEach(r => LEAD_SEL.add(r.shipment_id));
      else rows.forEach(r => LEAD_SEL.delete(r.shipment_id));
      renderLeadRows();
    };
  }
  const leadDel = $('#leadDeleteBtn');
  if (leadDel) leadDel.onclick = () => lsDelete('leads', 'shipments');
  const teamSearch = $('#teamSearch');
  if (teamSearch) {
    teamSearch.oninput = () => renderTeam();
  }
  /* ── LABELS & DELIVERY BOYS (B34) ───────────────────────────────── */
  const lblDpSearch = $('#lblDpSearch');
  if (lblDpSearch) lblDpSearch.oninput = () => renderLblDpTable();
  const lblDpRefresh = $('#lblDpRefresh');
  if (lblDpRefresh) lblDpRefresh.onclick = () => loadLabels();
  const lblAllBridge = $('#lblAllBridgeBtn');
  if (lblAllBridge) lblAllBridge.onclick = () => brRunAllDps('assigned');
  const dashAllBridge = $('#dashAllBridgeBtn');
  if (dashAllBridge) dashAllBridge.onclick = () => brRunAllDps('assigned');
  /* ⚠️ (19-Dec round-79) SAB staff (TC + DP) ke bridges - ek button.
     Background job - har staff ka APNA number (route: advance). */
  const dashAllBoth = $('#dashAllBridgesBothBtn');
  if (dashAllBoth) dashAllBoth.onclick = async () => {
    const msg = $('#dashDpMsg');
    if (dashAllBoth.disabled) return;
    dashAllBoth.disabled = true;
    const old = dashAllBoth.textContent;
    dashAllBoth.textContent = 'Starting…';
    try {
      const r = await api('/api/bridges/all', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({})
      });
      if (!r.ok) throw new Error(r.error || 'start fail');
      if (msg) {
        msg.className = 'msg ok show';
        msg.textContent = 'Started — sab staff (TC + DP) ke bridges ' +
          'background me ban rahe hain (har staff ka apna number).';
      }
      toast('Bridges job started (TC + DP)', 'ok');
    } catch (e) {
      if (msg) { msg.className = 'msg bad show'; msg.textContent = e.message; }
      toast('Fail: ' + e.message, 'bad');
    } finally {
      dashAllBoth.disabled = false;
      dashAllBoth.textContent = old;
    }
  };
    const frRefresh = $('#frRefresh');
  if (frRefresh) frRefresh.onclick = () => loadFetchReport();
  const frFetchBtn = $('#frFetchBtn');
  if (frFetchBtn) frFetchBtn.onclick = frFetchPending;
  const frPend = $('#frPendingIds');
  if (frPend) frPend.onclick = frPendingList;
  const frPendCopy = $('#frPendingCopy');
  if (frPendCopy) frPendCopy.onclick = frPendingCopy;
  const frPendClose = $('#frPendingClose');
  if (frPendClose) frPendClose.onclick = () => {
    const p = $('#frPendingPanel');
    if (p) p.classList.add('hidden');
  };
  const frTmsGateBtn = $('#frTmsGateBtn');
  if (frTmsGateBtn) frTmsGateBtn.onclick = frTmsGateToggle;
  const frPerBag = $('#frPerBag');
  if (frPerBag) frPerBag.onclick = () => {
    const w = $('#frPerBagWrap');
    const open = w && !w.classList.contains('hidden');
    loadFetchReport(!open);
  };
  const dashDpRefresh = $('#dashDpRefresh');
  if (dashDpRefresh) dashDpRefresh.onclick = () => loadDashDp();
  // ⚠️ (14-Dec round-36) USER RULE: "auto-assign all ka button dashboard
  //    pr bhi karo" - Leads section wala hi action, dashboard se bhi.
  const dashAutoAssign = $('#dashAutoAssignBtn');
  if (dashAutoAssign) dashAutoAssign.onclick = async () => {
    if (!confirm('Auto-assign all shipments?\n' +
      'DP = ONLY from the pincode map (no round-robin / hub fallback).' +
      '\nA delivery boy gets a shipment only when the pincode is in his area' +
      ' AND every product of that shipment is IN STOCK.' +
      '\nIf either does not match - no delivery boy (calls keep running).' +
      '\nTC = round-robin.')) return;
    const b = dashAutoAssign;
    b.disabled = true;
    try {
      if (await leadAction('/api/auto-assign', {}, 'Auto-assigned')) {
        loadDashDp();
        loadLeads();
      }
    } finally {
      b.disabled = false;
    }
  };
  // ⚠️ (14-Dec round-37) USER RULE: "assigned orders ki contact details
  //    nikalna sabse zaroori - bridge se pehle customer details" -
  //    dashboard se ek click me missing contacts fetch (background).
  const dashContact = $('#dashContactBtn');
  if (dashContact) dashContact.onclick = async () => {
    const b = dashContact;
    b.disabled = true;
    const box = $('#dashDpMsg');
    if (box) { box.className = 'msg show'; box.textContent =
      'Assigned orders ki missing contact details fetch ho rahi hain…'; }
    try {
      const r = await api('/api/contact/assigned', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      });
      if (!r.ok) throw new Error(r.error || 'fail');
      const m = Number(r.missing_contact || 0);
      const msg = m
        ? `${m.toLocaleString('en-IN')} order ki contact details fetch ho ` +
          `rahi hain (background me - khatam hote hi naam/pata list me ` +
          `dikhega). Total assigned: ${Number(r.assigned_total || 0)}`
        : 'Sab assigned orders ki contact details pehle se maujood hain ✓';
      if (box) { box.className = 'msg ok show'; box.textContent = msg; }
      toast(m ? `Contact fetch started (${m})` : 'Contacts already complete',
        'ok');
      loadDashDp();
    } catch (e) {
      if (box) { box.className = 'msg bad show'; box.textContent =
        'Fail: ' + e.message; }
      else toast('Contact fetch fail: ' + e.message, 'bad');
    } finally {
      b.disabled = false;
    }
  };
  const bcStart = $('#bcStartBtn');
  if (bcStart) bcStart.onclick = async () => {
    const msg = $('#bcMsg');
    if (msg) {
      msg.className = 'msg show';
      msg.textContent = 'Sheet se bag IDs padh kar search start ho raha hai…';
    }
    try {
      const r = await api('/api/bags-creator/start', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ with_shipments: true })
      });
      if (!r.ok) throw new Error(r.error || 'fail');
      const skip = Number(r.skipped_shipped || 0);
      const todo = Number(r.to_check || r.total || 0);
      toast(`Started — ${todo.toLocaleString('en-IN')} bag ID check honge` +
        (skip ? ` · ${skip.toLocaleString('en-IN')} auto-skip (shipments aa chuki)` : '') +
        ` · 🔁 auto-recheck ON`, 'ok');
      if (msg) {
        msg.className = 'msg show';
        msg.textContent = r.message ||
          (`${todo} bag ID check honge · ${skip} auto-skip (shipments aa chuki)`);
      }
      loadBagsCreator();
    } catch (e) {
      if (msg) { msg.className = 'msg bad show'; msg.textContent = e.message; }
      else toast(e.message, 'bad');
    }
  };
  const bcStop = $('#bcStopBtn');
  if (bcStop) bcStop.onclick = async () => {
    const msg = $('#bcMsg');
    if (!confirm('Auto-recheck band karein?\n\n' +
      'Jo bag IDs ka data abhi nahi aaya, unke dobara check band ho jayenge.'))
      return;
    try {
      const r = await api('/api/bags-creator/stop', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ reason: 'dashboard button' })
      });
      toast(r.ok ? 'Auto-recheck band kar diya' : (r.error || 'fail'),
        r.ok ? 'ok' : 'bad');
      if (msg) {
        msg.className = 'msg show';
        msg.textContent = 'Auto-recheck band kar diya.';
      }
      loadBagsCreator();
    } catch (e) {
      toast(e.message, 'bad');
    }
  };
  const clRefresh = $('#clRefreshBtn');
  if (clRefresh) clRefresh.onclick = loadCallLog;
  const bcRefresh = $('#bcRefreshBtn');
  if (bcRefresh) bcRefresh.onclick = async () => {
    try {
      await api('/api/bags-creator/refresh', { method: 'POST' });
      toast('Sheet refresh chal raha hai…', 'ok');
    } catch (e) { toast('Refresh fail: ' + e.message, 'bad'); }
    setTimeout(loadBagsCreator, 3000);
  };
  /* ⚠️ (13-Dec round-28) bags-creator TIME config - user apne hisaab se
     round ka time + round ke beech ka gap set kar sakta hai. */
  const bcTimeSave = $('#bcTimeSave');
  if (bcTimeSave) bcTimeSave.onclick = async () => {
    const msg = $('#bcTimeMsg');
    const rm = Number(($('#bcRoundMin') || {}).value || 0);
    const gm = Number(($('#bcGapMin') || {}).value || 0);
    if (!rm || rm < 1 || rm > 240) {
      if (msg) { msg.className = 'hint'; msg.textContent =
        'Round time 1..240 minute hona chahiye.'; }
      else toast('Round time 1..240 minute hona chahiye', 'bad');
      return;
    }
    if (gm < 0 || gm > 720) {
      if (msg) { msg.className = 'hint'; msg.textContent =
        'Gap 0..720 minute (0 = auto).' ; }
      else toast('Gap 0..720 minute (0 = auto)', 'bad');
      return;
    }
    if (msg) { msg.className = 'hint'; msg.textContent = 'Saving…'; }
    try {
      const r = await api('/api/bags-creator/config', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ round_minutes: rm, gap_minutes: gm }),
      });
      if (!r.ok) throw new Error(r.error || 'fail');
      if (msg) {
        msg.className = 'hint';
        msg.textContent = '✓ saved - round ' + rm + ' min, gap ' + gm +
          ' min (0 = auto 2/5/10/15)';
      }
      toast('bags-creator time saved: round ' + rm + ' min, gap ' + gm +
        ' min', 'ok');
      loadBagsCreator();
    } catch (e) {
      if (msg) { msg.className = 'hint'; msg.textContent = 'Fail: ' + e.message; }
      else toast('Save fail: ' + e.message, 'bad');
    }
  };
  const lblCheck = $('#lblCheckBtn');
  if (lblCheck) lblCheck.onclick = async () => {
    const msg = $('#lblMsg');
    const dp = ($('#lblDp') || {}).value || '';
    const multi = LBL_MULTI.length ? LBL_MULTI : [];
    if (!dp && !multi.length) {
      toast('Pehle delivery boy chuno (ya list me add karo)', 'bad');
      return;
    }
    try {
      const q = new URLSearchParams(lblQuery());
      if (multi.length && !dp) q.set('dps', multi.join(','));
      const r = await api('/api/labels/rows?' + q.toString());
      if (msg) {
        msg.className = 'msg ok show';
        const miss = Number(r.missing || 0);
        msg.textContent = `${Number(r.total || 0).toLocaleString('en-IN')} label(s) · ` +
          ((r.groups || []).map(g => `${g.dp_name}: ${g.count}`).join(', ')
            || 'koi order nahi') +
          (miss ? ` · ${miss.toLocaleString('en-IN')} order ka data abhi nahi aaya`
            : '');
      }
    } catch (e) {
      if (msg) { msg.className = 'msg bad show'; msg.textContent = e.message; }
    }
  };
  const lblMultiAdd = $('#lblMultiAdd');
  if (lblMultiAdd) lblMultiAdd.onclick = () => {
    const v = ($('#lblDpMulti') || {}).value || '';
    if (!v) { toast('Delivery boy chuno', 'bad'); return; }
    if (!LBL_MULTI.includes(v)) LBL_MULTI.push(v);
    const names = LBL_MULTI.map(mob => {
      const d = LBL_DPS.find(x => x.mobile === mob);
      return d ? d.name : mob;
    });
    const el = $('#lblMultiList');
    if (el) el.textContent = LBL_MULTI.length
      ? names.join(', ') + ` (${LBL_MULTI.length})` : 'No delivery boy added';
  };
  const lblMultiClear = $('#lblMultiClear');
  if (lblMultiClear) lblMultiClear.onclick = () => {
    LBL_MULTI = [];
    const el = $('#lblMultiList');
    if (el) el.textContent = 'No delivery boy added';
  };
  const lblPdf = $('#lblPdfBtn');
  if (lblPdf) lblPdf.onclick = () => {
    const dp = ($('#lblDp') || {}).value || '';
    if (!dp) { toast('Pehle delivery boy chuno', 'bad'); return; }
    downloadLabels('/api/labels/pdf?' + lblQuery(), dp);
  };
  const lblZip = $('#lblZipBtn');
  if (lblZip) lblZip.onclick = () => {
    if (!LBL_MULTI.length) {
      toast('Pehle delivery boys add karo (Add to list)', 'bad'); return;
    }
    const p = new URLSearchParams();
    p.set('dps', LBL_MULTI.join(','));
    const lim = ($('#lblLimit') || {}).value || '';
    if (lim) p.set('limit', lim);
    const hub = ($('#lblHub') || {}).value || '';
    if (hub) p.set('hub', hub);
    const st = ($('#lblStatus') || {}).value || '';
    if (st) p.set('status', st);
    if (($('#lblDelivered') || {}).checked) p.set('delivered', '1');
    downloadLabels('/api/labels/zip?' + p.toString(), 'bulk');
  };
  const lblAll = $('#lblAllPdfBtn');
  if (lblAll) lblAll.onclick = () => {
    const p = new URLSearchParams();
    p.set('all', '1');
    const lim = ($('#lblLimit') || {}).value || '';
    if (lim) p.set('limit', lim);
    const hub = ($('#lblHub') || {}).value || '';
    if (hub) p.set('hub', hub);
    const st = ($('#lblStatus') || {}).value || '';
    if (st) p.set('status', st);
    if (($('#lblDelivered') || {}).checked) p.set('delivered', '1');
    downloadLabels('/api/labels/pdf?' + p.toString(), 'all');
  };
  const lblAllZip = $('#lblAllZipBtn');
  if (lblAllZip) lblAllZip.onclick = () => {
    const p = new URLSearchParams();
    p.set('all', '1');
    const lim = ($('#lblLimit') || {}).value || '';
    if (lim) p.set('limit', lim);
    downloadLabels('/api/labels/zip?' + p.toString(), 'all');
  };
  // ── telecaller-confirmed orders table + print ──
  const lblConfRefresh = $('#lblConfRefresh');
  if (lblConfRefresh) lblConfRefresh.onclick = () => loadLblConfirmed();
  const lblConfSearch = $('#lblConfSearch');
  if (lblConfSearch) lblConfSearch.oninput = () => renderLblConfirmed();
  const lblConfPdf2 = $('#lblConfPdfBtn2');
  if (lblConfPdf2) lblConfPdf2.onclick = () => {
    const p = new URLSearchParams(lblQuery());
    p.set('all', '1');
    p.set('confirmed', '1');
    downloadLabels('/api/labels/pdf?' + p.toString(), 'confirmed');
  };
  // ── telecaller-confirmed labels (app se "confirmed" mark) ──
  const lblConfPdf = $('#lblConfirmedPdfBtn');
  if (lblConfPdf) lblConfPdf.onclick = () => {
    const dp = ($('#lblDp') || {}).value || '';
    if (!dp) { toast('Pehle delivery boy chuno', 'bad'); return; }
    const p = new URLSearchParams(lblQuery());
    p.set('dp', dp);
    p.set('confirmed', '1');
    downloadLabels('/api/labels/pdf?' + p.toString(), dp + '_confirmed');
  };
  const lblConfAll = $('#lblConfirmedAllBtn');
  if (lblConfAll) lblConfAll.onclick = () => {
    const p = new URLSearchParams(lblQuery());
    p.set('all', '1');
    p.set('confirmed', '1');
    downloadLabels('/api/labels/pdf?' + p.toString(), 'confirmed');
  };
  const auditDays = $('#auditDays');
  if (auditDays) auditDays.onchange = () => loadAssignmentAudit();
  const auditRefresh = $('#auditRefresh');
  if (auditRefresh) auditRefresh.onclick = () => loadAssignmentAudit();
  $('#assignBtn').onclick = async () => {
    const ids = Array.from(LEAD_SEL);
    const dp = $('#leadDp').value;
    const tc = $('#leadTc').value;
    if (!ids.length) { toast('Select shipments first', 'bad'); return; }
    if (!dp && !tc) { toast('Select a delivery boy or telecaller', 'bad'); return; }
    const body = { ids };
    if (dp) body.dp = dp;
    if (tc) body.tc = tc;
    if (await leadAction('/api/assign', body, 'Assigned')) {
      LEAD_SEL.clear();
      loadLeads();
    }
  };
  $('#unassignBtn').onclick = async () => {
    const ids = Array.from(LEAD_SEL);
    if (!ids.length) { toast('Select shipments first', 'bad'); return; }
    if (await leadAction('/api/unassign', { ids }, 'Cleared')) {
      LEAD_SEL.clear();
      loadLeads();
    }
  };
  $('#autoAssignBtn').onclick = async () => {
    if (!confirm('Auto-assign all shipments?\n' +
      'DP = ONLY from the pincode map (no round-robin / hub fallback).' +
      '\nA delivery boy gets a shipment only when the pincode is in his area' +
      ' AND every product of that shipment is IN STOCK.' +
      '\nIf either does not match - no delivery boy (calls keep running).' +
      '\nTC = round-robin.')) return;
    if (await leadAction('/api/auto-assign', {}, 'Auto-assigned')) loadLeads();
  };
  // ── STOCK GATE bar (06-Dec) ────────────────────────────────────────────
  const sgCleanup = $('#stockGateCleanupBtn');
  if (sgCleanup) sgCleanup.onclick = stockGateCleanup;
  loadStockGate();

/* Stock gate status - in-stock / out-of-stock counts + policy */async function loadStockGate() {
  const el = $('#stockGateInfo');
  if (!el) return;
  try {
    const r = await api('/api/stock-gate');
    if (!r.ok) { el.textContent = 'Stock check: unavailable'; return; }
    el.textContent = `Stock check (${r.policy}): ` +
      `${r.available || 0} in stock · ${r.not_available || 0} out of stock · ` +
      `${r.unknown || 0} unknown (${r.products || 0} products)` +
      (r.stale ? ' · sheet data stale' : '') +
      (r.partial ? ' · partial read' : '');
    el.title = 'Delivery boy sirf un orders ko milega jinka product ' +
      'Master Data "products" tab me in stock (Yes) hai.';
  } catch (e) { el.textContent = 'Stock check: unavailable'; }
}

/* Purane out-of-stock delivery-boy assignments hatao (confirm ke saath) */
async function stockGateCleanup() {
  let dry = null;
  try {
    dry = await api('/api/stock-gate/cleanup', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
  } catch (e) { toast('Fail: ' + e.message, 'bad'); return; }
  const n = dry.blocked || 0;
  if (!n) { toast('No out-of-stock delivery-boy assignment found', 'ok'); return; }
  const by = dry.by_reason || {};
  const parts = Object.keys(by).map(k => `${by[k]} ${k}`);
  if (!confirm(`${n} out-of-stock order(s) par delivery boy laga hai.\n` +
    `${parts.join(', ')}\n\nUn sab par se delivery boy hata do?` +
    `\n(Telecaller assignment chalti rahegi.)`)) return;
  try {
    const r = await api('/api/stock-gate/cleanup', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ confirm: 'CLEANUP' })
    });
    if (!r.ok) { toast(r.error || 'Fail', 'bad'); return; }
    toast(`Removed ${r.removed || 0} out-of-stock delivery boy assignment(s)`,
      'ok');
    loadLeads();
  } catch (e) { toast('Fail: ' + e.message, 'bad'); }
}
  $('#sheetSyncBtn').onclick = async () => {    if (!confirm('Write assignments to the Google Sheet "Print" tab?\n' +
      'Delivery boy -> column K, Telecaller -> column N.\n' +
      'New tracking IDs will be appended as new rows.')) return;
    const r = await leadAction('/api/sheet-sync', { create_rows: true },
      'Sheet synced');
    if (r) loadLeads();
  };

  /* ── APP ACCESS modal ── */
  const aaSearch = $('#aaSearch');
  if (aaSearch) {
    let aT = null;
    aaSearch.oninput = () => {
      clearTimeout(aT);
      aT = setTimeout(() => { ls('appaccess').page = 1; loadAppAccess(); }, 250);
    };
  }
  const aaFilter = $('#aaFilter');
  if (aaFilter) aaFilter.onchange = () => { ls('appaccess').page = 1; loadAppAccess(); };
  const hrSearch = $('#hrSearch');
  if (hrSearch) {
    let hT2 = null;
    hrSearch.oninput = () => {
      clearTimeout(hT2);
      hT2 = setTimeout(() => { ls('hr').page = 1; loadHR(); }, 300);
    };
  }
  const hrDel = $('#hrDeleteBtn');
  if (hrDel) hrDel.onclick = deleteAppAccounts;
  const repSearch = $('#repSearch');
  if (repSearch) {
    let rT = null;
    repSearch.oninput = () => {
      clearTimeout(rT);
      rT = setTimeout(() => { ls('reports').page = 1; loadReports(REP_TAB); }, 300);
    };
  }
  // ── ADVANCED FILTERS + SORT (round-15) ───────────────────────────────
  const repFilterMap = {
    repFilterOutcome: 'outcome', repFilterWho: 'who', repFilterHub: 'hub',
    repFilterFrom: 'date_from', repFilterTo: 'date_to',
  };
  Object.keys(repFilterMap).forEach(id => {
    const el = $('#' + id);
    if (!el) return;
    const key = repFilterMap[id];
    el.onchange = () => {
      REP_FILTERS[key] = (el.value || '').trim();
      repReload();
    };
  });
  const repSortSel = $('#repSort');
  if (repSortSel) {
    repSortSel.onchange = () => {
      REP_FILTERS.sort = (repSortSel.value || '').trim();
      if (REP_FILTERS.sort && !REP_FILTERS.dir) REP_FILTERS.dir = 'asc';
      repReload();
    };
  }
  const repSortDir = $('#repSortDir');
  if (repSortDir) {
    repSortDir.onchange = () => {
      REP_FILTERS.dir = (repSortDir.value || 'desc').trim();
      repReload();
    };
  }
  const repFilterClear = $('#repFilterClear');
  if (repFilterClear) {
    repFilterClear.onclick = () => {
      Object.keys(REP_FILTERS).forEach(k => { REP_FILTERS[k] = ''; });
      REP_FILTERS.dir = 'desc';
      repReload();
    };
  }
  // ── HIDE delivered + cancelled (toggle button) ─────────────────────────
  const repHideDone = $('#repHideDone');
  if (repHideDone) {
    repHideDone.onclick = () => {
      REP_FILTERS.hide = REP_FILTERS.hide ? '' : 'delivered,cancelled';
      repReload();
    };
  }
  // ── ADMIN: lead status change - BULK (selected rows) ─────────────────
  const repApply = $('#repStatusApply');
  if (repApply) repApply.onclick = async () => {
    const sel = repSelectedIds();
    if (!sel.length) { toast('Pehle rows select karo (checkbox)', 'bad'); return; }
    await repSetStatus(sel, 'Admin bulk correction - Call Reports');
  };
  const repSelAll = $('#repSelectAll');
  if (repSelAll) repSelAll.onclick = () => repSelectAllFiltered();
  // ── ADMIN: status UNDO - last change revert (selected rows) ──────────
  const repUndo = $('#repStatusUndo');
  if (repUndo) repUndo.onclick = async () => {
    const sel = repSelectedIds();
    if (!sel.length) { toast('Pehle rows select karo (checkbox)', 'bad'); return; }
    await repRevertStatus(sel);
  };
  const aaSave = $('#aaSave');
  if (aaSave) aaSave.onclick = async () => {
    const msg = $('#aaMsg');
    const mobile = ($('#aaMobile') || {}).value || '';
    const pass = ($('#aaPass') || {}).value || '';
    if (!mobile.trim()) { msg.className = 'msg bad show';
      msg.textContent = 'Mobile number is required'; return; }
    if (pass.trim().length < 4) { msg.className = 'msg bad show';
      msg.textContent = 'Password must be at least 4 characters'; return; }
    try {
      const r = await api('/api/app/users', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          mobile: mobile.trim(),
          name: ($('#aaName') || {}).value || '',
          role: ($('#aaRole') || {}).value || 'tc',
          password: pass.trim(),
        })
      });
      if (!r.ok) { msg.className = 'msg bad show';
        msg.textContent = r.error || 'Could not create the account'; return; }
      msg.className = 'msg ok show';
      msg.textContent = r.created
        ? 'Account created - share the password with the person.'
        : 'Password updated.';
      loadAppAccess();
    } catch (e) {
      msg.className = 'msg bad show';
      msg.textContent = e.message;
    }
  };

  /* ── TEAM modal ── */
  let teamMode = 'add';
  const openTeam = mode => {
    teamMode = mode;
    $('#tmAddFields').classList.toggle('hidden', mode !== 'add');
    $('#teamPasteBox').classList.toggle('hidden', mode !== 'paste');
    $('#teamModalTitle').textContent = mode === 'add'
      ? 'Add Team Member' : 'Paste Team List';
    $('#teamModalSub').textContent = mode === 'add'
      ? 'Add a delivery boy or telecaller'
      : 'One per line: name,mobile,role  (role optional)';
    $('#teamMsg').className = 'msg';
    $('#teamModal').classList.remove('hidden');
  };
  $('#teamAddBtn').onclick = () => openTeam('add');
  $('#teamImportBtn').onclick = () => openTeam('paste');
  $('#teamSheetBtn').onclick = async () => {
    const r = await leadAction('/api/team/sheet', {}, 'Team imported');
    if (r) loadLeads();
  };
  // (10-Dec) DP names - sheet se ONE-TIME import (phir local snapshot)
  const teamDpNames = $('#teamDpNamesBtn');
  if (teamDpNames) teamDpNames.onclick = async () => {
    teamDpNames.disabled = true;
    try {
      const r = await api('/api/team/import-dp-names', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: '{}'
      });
      if (!r || !r.ok) throw new Error((r && r.error) || 'import fail');
      toast('DP names imported: ' + (r.count || 0), 'ok');
      loadLeads();
    } catch (e) {
      toast('DP names import fail: ' + e.message, 'bad');
    } finally {
      teamDpNames.disabled = false;
    }
  };
  // ── Team: cached sheet snapshot import (09-Dec) ────────────────────────
  // Google sheet READ down ho tab bhi team members add karne ka rasta.
  const teamCacheRows = [];
  async function loadTeamCache() {
    const card = $('#teamCacheCard');
    if (!card) return;
    card.classList.remove('hidden');
    const tb = $('#teamCacheTbl tbody');
    tb.innerHTML = '<tr><td colspan="4" class="dim pad">Loading…</td></tr>';
    const r = await api('/api/team/sheet-cache').catch(() => null);
    if (!r || !r.rows || !r.rows.length) {
      tb.innerHTML = '<tr><td colspan="4" class="dim pad">' +
        'No cached sheet snapshot on the server</td></tr>';
      $('#teamCacheMsg').className = 'msg bad show';
      $('#teamCacheMsg').textContent = (r && r.error) ||
        'No cached sheet snapshot found';
      return;
    }
    teamCacheRows.length = 0;
    teamCacheRows.push(...r.rows);
    $('#teamCacheInfo').textContent =
      `${r.rows.length} people in the cached snapshot` +
      (r.updated ? ` (saved ${r.updated})` : '') +
      ' — tick the ones you want and import';
    renderTeamCache();
  }
  function renderTeamCache() {
    const tb = $('#teamCacheTbl tbody');
    if (!tb) return;
    const q = ($('#teamCacheSearch')?.value || '').trim().toLowerCase();
    const rows = teamCacheRows.filter(r => !q ||
      (r.name + ' ' + r.mobile).toLowerCase().includes(q));
    if (!rows.length) {
      tb.innerHTML = '<tr><td colspan="4" class="dim pad">No match</td></tr>';
      return;
    }
    tb.innerHTML = rows.map(r => `
      <tr>
        <td><input type="checkbox" class="tcc" data-mob="${esc(r.mobile)}"
             ${r.active ? '' : 'disabled'}></td>
        <td>${esc(r.name)}</td>
        <td>${esc(r.mobile)}</td>
        <td>${r.active ? '<span class="chip ok">active</span>'
             : '<span class="chip gray">inactive</span>'}</td>
      </tr>`).join('');
  }
  const tcb1 = $('#teamCacheImportBtn');
  if (tcb1) tcb1.onclick = loadTeamCache;
  const tbr = $('#teamBridgeRefresh');
  if (tbr) tbr.onclick = loadTeamBridges;
  const tbgenall = $('#teamBridgeGenAll');
  if (tbgenall) tbgenall.onclick = tbGenerateAllBridges;
  const tbdelall = $('#teamBridgeDelAll');
  if (tbdelall) tbdelall.onclick = tbDeleteAllBridges;
  const tbc = $('#teamOrdersClose');
  if (tbc) tbc.onclick = () => {
    const p = $('#teamOrdersPanel');
    if (p) { p.classList.add('hidden'); p.dataset.mob = ''; }
  };
  const tcb2 = $('#teamCacheImportBtn2');
  if (tcb2) tcb2.onclick = async () => {
    const mobs = [...document.querySelectorAll('.tcc:checked')]
      .map(x => x.dataset.mob);
    const msg = $('#teamCacheMsg');
    if (!mobs.length) {
      msg.className = 'msg warn show';
      msg.textContent = 'Tick at least one person first';
      return;
    }
    msg.className = 'msg';
    const r = await api('/api/team/import-cache', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mobiles: mobs, role: $('#teamCacheRole').value })
    }).catch(e => ({ ok: false, error: e.message }));
    if (!r.ok) {
      msg.className = 'msg bad show';
      msg.textContent = r.error || 'Import failed';
      return;
    }
    msg.className = 'msg ok show';
    msg.textContent = `${r.added} added, ${r.updated} updated — team has ` +
      `${r.total} members now`;
    loadLeads();
    loadTeamCache();
  };
  const tcs = $('#teamCacheSelectAll');
  if (tcs) tcs.onclick = () => {
    document.querySelectorAll('.tcc:not([disabled])').forEach(x => {
      x.checked = !x.checked;
    });
  };
  const tcsrch = $('#teamCacheSearch');
  if (tcsrch) tcsrch.oninput = renderTeamCache;

  $('#tmSave').onclick = async () => {
    const msg = $('#teamMsg');
    if (teamMode === 'add') {
      const r = await api('/api/team', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: $('#tmName').value.trim(),
          mobile: $('#tmMobile').value.trim(), role: $('#tmRole').value })
      }).catch(e => ({ ok: false, error: e.message }));
      if (!r.ok) { msg.className = 'msg bad show'; msg.textContent = r.error; return; }
      $('#tmName').value = ''; $('#tmMobile').value = '';
    } else {
      const r = await api('/api/team/import', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: $('#tmText').value })
      }).catch(e => ({ ok: false, error: e.message }));
      if (!r.ok) { msg.className = 'msg bad show'; msg.textContent = r.error; return; }
      $('#tmText').value = '';
    }
    $('#teamModal').classList.add('hidden');
    loadLeads();
  };

  /* ── MASTER DASHBOARD + STOCK (round-14) ─────────────────────────────── */
  const mdRange = $('#mdRange');
  if (mdRange) {
    mdRange.querySelectorAll('[data-rng]').forEach(b => {
      b.onclick = () => {
        MD.range = b.dataset.rng || '30d';
        mdRange.querySelectorAll('[data-rng]').forEach(x =>
          x.classList.toggle('is-on', x === b));
        loadMasterDash();
      };
    });
  }
  const mdRefresh = $('#mdRefreshBtn');
  if (mdRefresh) mdRefresh.onclick = () => loadMasterDash();
  const mdSalSave = $('#mdSalSaveBtn');
  if (mdSalSave) mdSalSave.onclick = saveMdSalary;

  const stSaveBtn = $('#stSaveBtn');
  if (stSaveBtn) stSaveBtn.onclick = stSave;
  const stClearBtn = $('#stClearBtn');
  if (stClearBtn) stClearBtn.onclick = stClearForm;
  const stDemandBtn = $('#stDemandBtn');
  if (stDemandBtn) stDemandBtn.onclick = stDemand;
  const stAddKwBtn = $('#stAddKeywordBtn');
  if (stAddKwBtn) stAddKwBtn.onclick = () => stAddKeyword();
  const stKw = $('#stKeyword');
  if (stKw) stKw.onkeydown = e => {
    if (e.key !== 'Enter') return;
    e.preventDefault();
    stAddKeyword();
  };
}

document.addEventListener('DOMContentLoaded', () => {
  init();
  boot();
  // reload ke baad wahi page khule (URL hash / localStorage se)
  restoreView();
  window.addEventListener('hashchange', () => {
    const v = (location.hash || '').replace(/^#/, '').trim();
    if (v && $('#view-' + v) && v !== S.view) showView(v);
  });
});

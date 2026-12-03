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
  .replace(/'/g, '&#39');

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
  if (!r.ok && r.status !== 404) {
    let m = r.statusText;
    try { m = (await r.json()).error || m; } catch (e) {}
    throw new Error(m);
  }
  return r.json();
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
      const bm = $('#badgeMatch');
      if (bm) bm.textContent = d.item_match.multi_groups || 0;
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
    await Promise.all([loadWatch(), loadShipments()]);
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
  S.prefixes = prefs;
  S.pos4 = pos4;
  const inp = $('#prefixInput');
  if (inp && document.activeElement !== inp) inp.value = prefs.join(', ');
  const box = $('#prefixPos4');
  if (box) box.checked = !!pos4.length;
  const hint = $('#prefixHint');
  if (hint) {
    const rules = pos4.length + prefs.length;
    hint.textContent = rules
      ? (rules + ' rule(s) active · ' + hidden +
         ' tracking ID(s) hidden')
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
        ` <b>${hidden}</b> tracking ID(s) hidden.`
      : 'All tracking IDs are visible in every view.';
  }
}

async function applyPrefixFilter() {
  const val = ($('#prefixInput').value || '').trim();
  const box = $('#prefixPos4');
  const pos4 = (box && box.checked) ? 'P' : [];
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
    const bm = $('#badgeMatch');
    if (bm) bm.textContent = d.item_match.multi_groups || 0;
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
    ['Items', o.items, 'line items', ''],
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
  if (S.q) p.set('q', S.q);
  Object.entries(S.filters).forEach(([k, v]) => { if (v) p.set(k, v); });
  p.set('sort', S.sort);
  p.set('order', S.order);
  p.set('page', S.page);
  p.set('per_page', S.perPage);
  return p.toString();
}

async function loadShipments() {
  const tb = $('#shipTbl tbody');
  tb.innerHTML = '<tr><td colspan="13" class="dim pad">Loading…</td></tr>';
  try {
    const r = await api('/api/shipments?' + queryString());
    $('#shipSub').textContent =
      `${r.total} matching · page ${r.page}/${r.pages || 1}`;
    $('#shipHead').innerHTML = S.shipCols.map(c => {
      const on = S.sort === c[0];
      return `<th class="sortable ${c[2]}" data-sort="${c[0]}">${c[1]}
        <span class="arrow">${on ? (S.order === 'asc' ? '▲' : '▼') : '↕'}</span></th>`;
    }).join('');
    tb.innerHTML = r.rows.length
      ? r.rows.map(fullRowHtml).join('')
      : '<tr><td colspan="13" class="dim pad">No matching shipments</td></tr>';
    renderPager(r);
    $$('#shipTbl tbody tr[data-sid]').forEach(tr =>
      tr.onclick = () => openShipment(tr.dataset.sid));
    $$('#shipHead th.sortable').forEach(th => th.onclick = () => {
      const k = th.dataset.sort;
      if (S.sort === k) S.order = S.order === 'asc' ? 'desc' : 'asc';
      else { S.sort = k; S.order = 'asc'; }
      loadShipments();
    });
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="13" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

function fullRowHtml(s) {
  return `<tr class="${rowClass(s)}" data-sid="${esc(s.shipment_id)}">
    <td class="mono">${esc(s.shipment_id)}</td>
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
      h += `<div class="pad"><div class="msg bad show">
        ${miss} shipment${miss === 1 ? '' : 's'} is/are not in the local data yet.
        Fetch them from TMS to fill item, COD and dispatch time.</div>
        <button class="btn primary" id="bagFetchBtn">
          Fetch ${miss} missing shipment${miss === 1 ? '' : 's'}</button>
        <span class="hint" id="bagFetchInfo" style="margin-left:10px"></span></div>`;
    }
    $('#mBody').innerHTML = h;
    $$('#mBody tr[data-sid]').forEach(tr => tr.onclick = () => {
      if (tr.querySelector('.chip.bad')) { toast('Shipment details not loaded yet', 'bad'); return; }
      openShipment(tr.dataset.sid);
    });
    const fb = $('#bagFetchBtn');
    if (fb) fb.onclick = () => fetchBagShipments(bid);
  } catch (e) {
    $('#mBody').innerHTML = `<div class="pad"><div class="msg bad show">${esc(e.message)}</div></div>`;
  }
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
  const poll = async () => {
    let job;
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
    if (d.detail) {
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
    }
    if (d.bridge && d.bridge.bridge) {
      h += `<div class="sec-title">Bridge Number</div><div class="d-grid">
        <div class="d-item"><div class="d-lab">Bridge</div>
          <div class="d-val mono">${esc(d.bridge.bridge)}</div></div>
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
  } catch (e) {
    $('#mBody').innerHTML = `<div class="muted">${esc(e.message)}</div>`;
  }
}

/* ── BAGS / ITEMS ── */
async function loadBags() {
  const tb = $('#bagTbl tbody');
  tb.innerHTML = '<tr><td colspan="8" class="dim pad">Loading…</td></tr>';
  try {
    const r = await api('/api/bags' + (S.q ? '?q=' + encodeURIComponent(S.q) : ''));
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
    tb.innerHTML = r.bags.map(b => `<tr>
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
    </tr>`).join('') || '<tr><td colspan="8" class="dim pad">No bags</td></tr>';
    $$('#bagTbl tbody a[data-bag]').forEach(a => a.onclick = ev => {
      ev.preventDefault(); ev.stopPropagation();
      openBag(a.dataset.bag);
    });
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="8" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

async function loadItems() {
  const tb = $('#itemTbl tbody');
  tb.innerHTML = '<tr><td colspan="6" class="dim pad">Loading…</td></tr>';
  try {
    const r = await api('/api/items' + (S.q ? '?q=' + encodeURIComponent(S.q) : ''));
    $('#itemSub').textContent = r.total + ' items';
    tb.innerHTML = r.items.map(i => `<tr>
      <td class="mono">${esc(i.shipment_id)}</td>
      <td class="wrap" title="${esc(i.item_type)}">${esc(i.item_type || '—')}</td>
      <td class="wrap" title="${esc(i.item_description)}">${esc(i.item_description || '—')}</td>
      <td class="mono dim">${esc(i.order_id || '—')}</td>
      <td class="dim">${esc(i.delivery_hub || '—')}</td>
      <td class="num">${esc(i.item_price ?? '—')}</td>
    </tr>`).join('') || '<tr><td colspan="6" class="dim pad">No items</td></tr>';
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="6" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

/* ── ITEM LIST (product selection -> single search) ── */
let IL_ROWS = [];
const IL_SEL = new Set();

function ilSelectedShipments() {
  const ids = [];
  const seen = new Set();
  IL_ROWS.filter(r => IL_SEL.has(r.key)).forEach(r => {
    (r.shipments || []).forEach(sid => {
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
  const btn = $('#ilSearchBtn');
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
    <td class="num">${r.count}</td>
    <td class="num">${esc(Number(r.cod || 0).toLocaleString('en-IN'))}</td>
    <td class="dim">${esc((r.hubs || []).slice(0, 3).map(h => h[0]).join(' · ') || '—')}</td>
    <td>${(r.groups || []).slice(0, 3).map(g =>
      `<span class="chip">${esc(g[0])} ${g[1]}</span>`).join(' ')}</td>
  </tr>`).join('') || '<tr><td colspan="6" class="dim pad">No products</td></tr>';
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

async function loadItemList() {
  const tb = $('#ilTbl tbody');
  const q = (($('#ilSearch') || {}).value || '').trim();
  if (!tb.innerHTML) tb.innerHTML = '<tr><td colspan="6" class="dim pad">Loading…</td></tr>';
  try {
    const r = await api('/api/item-list' + (q ? '?q=' + encodeURIComponent(q) : ''));
    IL_ROWS = r.items || [];
    $('#ilSub').textContent =
      `${r.total} products · ${r.shipments} shipments · ` +
      `₹${Number(r.cod || 0).toLocaleString('en-IN')} COD · size/quantity ignore`;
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
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="6" class="dim pad">${esc(e.message)}</td></tr>`;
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
    if (job.state === 'running') { setTimeout(poll, 1500); return; }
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

/* ── ITEM MATCH (size/qty ignore) ── */
let IM_CACHE = null;

async function loadItemMatch() {
  const list = $('#imList');
  const q = (($('#imSearch') || {}).value || '').trim();
  if (!list.innerHTML) list.innerHTML = '<div class="muted pad">Loading…</div>';
  try {
    const r = await api('/api/item-match' + (q ? '?q=' + encodeURIComponent(q) : ''));
    IM_CACHE = r.groups;
    const s = r.summary || {};
    $('#imSub').textContent =
      `${s.groups} item groups · ${s.multi_groups} groups with the same item ` +
      `(${s.multi_shipments} shipments) · size/quantity ignore`;
    const kp = [
      ['Item Groups', s.groups || 0, 'unique products', 'info'],
      ['Same-Item Groups', s.multi_groups || 0, '2+ shipments', 'warn'],
      ['Shipments Matched', s.multi_shipments || 0, 'in same-item groups', 'purple'],
      ['Single Items', s.single_groups || 0, 'only one shipment', ''],
    ];
    $('#imKpis').innerHTML = kp.map(c => `
      <div class="kpi ${c[3]}">
        <div class="kpi-label">${esc(c[0])}</div>
        <div class="kpi-val">${esc(c[1])}</div>
        <div class="kpi-sub">${esc(c[2])}</div>
      </div>`).join('');
    if (!r.groups.length) {
      list.innerHTML = '<div class="muted pad">No item match found</div>';
      return;
    }
    list.innerHTML = r.groups.map((g, i) => `
      <div class="im-group ${i < 3 ? 'open' : ''}" data-key="${esc(g.key)}">
        <div class="im-head">
          <span class="im-caret">▶</span>
          <div class="im-title">${esc(g.title)}
            ${g.variants.length > 1
              ? `<span class="variants">${g.variants.length} name variants:
                 ${g.variants.slice(0, 4).map(v => esc(v.name)).join(' · ')}</span>`
              : ''}</div>
          <span class="im-count ${g.count > 1 ? 'multi' : ''}">
            ${g.count} shipment${g.count > 1 ? 's' : ''}</span>
          <span class="im-count">₹${Number(g.cod || 0).toLocaleString('en-IN')}</span>
        </div>
        <div class="im-body">
          <div style="margin-bottom:6px;font-size:11.5px;color:var(--fg3)">
            Hubs: ${g.hubs.map(h => esc(h[0]) + ' (' + h[1] + ')').join(' · ') || '—'}
            · Status: ${g.groups.map(x => esc(x[0]) + ' (' + x[1] + ')').join(' · ') || '—'}
          </div>
          ${g.shipments.map(sid =>
            `<span class="im-ship" data-sid="${esc(sid)}">${esc(sid)}</span>`).join('')}
          ${g.variants.length > 1 ? `<div style="margin-top:8px;font-size:11.5px;
            color:var(--fg3)">Variants:
            ${g.variants.map(v => esc(v.name) + ' ×' + v.count).join(' · ')}</div>` : ''}
        </div>
      </div>`).join('');
    $$('#imList .im-head').forEach(h => h.onclick = () =>
      h.parentElement.classList.toggle('open'));
    $$('#imList .im-ship').forEach(el => el.onclick = () =>
      openShipment(el.dataset.sid));
  } catch (e) {
    list.innerHTML = `<div class="muted pad">${esc(e.message)}</div>`;
  }
}

/* ── LEADS (delivery boy + telecaller) ── */
let LEAD_ROWS = [];
let LEAD_SEL = new Set();
let TEAM = { dps: [], tcs: [], members: [] };

async function loadLeads() {
  const tb = $('#leadTbl tbody');
  tb.innerHTML = '<tr><td colspan="9" class="dim pad">Loading…</td></tr>';
  try {
    const [lr, tr] = await Promise.all([api('/api/leads'), api('/api/team')]);
    LEAD_ROWS = lr.rows || [];
    TEAM = tr;
    const withDp = LEAD_ROWS.filter(r => r.dp).length;
    const withTc = LEAD_ROWS.filter(r => r.tc).length;
    $('#leadSub').textContent =
      `${LEAD_ROWS.length} shipments · ${withDp} delivery boy assigned · ` +
      `${withTc} telecaller assigned · team ${tr.total || 0} members`;
    const kp = [
      ['Shipments', LEAD_ROWS.length, 'lead board', 'info'],
      ['DP Assigned', withDp, 'delivery boy', withDp ? 'ok' : 'warn'],
      ['TC Assigned', withTc, 'telecaller', withTc ? 'ok' : 'warn'],
      ['Unassigned', LEAD_ROWS.length - withDp, 'no delivery boy yet',
       (LEAD_ROWS.length - withDp) ? 'bad' : 'ok'],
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
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="9" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

function renderTeam() {
  const g = $('#teamGrid');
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
  g.innerHTML = card('Delivery Boys', TEAM.dps || [], 'dp') +
    card('Telecallers', TEAM.tcs || [], 'tc');
}

function leadFiltered() {
  const q = (($('#leadSearch') || {}).value || '').trim().toLowerCase();
  const f = ($('#leadFilter') || {}).value || '';
  return LEAD_ROWS.filter(r => {
    if (q) {
      const hay = (`${r.shipment_id} ${r.item || ''} ${r.hub || ''} ` +
        `${r.pincode || ''} ${r.dp_name || ''} ${r.tc_name || ''}`).toLowerCase();
      if (!hay.includes(q)) return false;
    }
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
    <td class="sel"><input type="checkbox" data-sid="${esc(r.shipment_id)}"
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
  $$('#leadTbl tbody input[type=checkbox]').forEach(cb => cb.onclick = ev => {
    ev.stopPropagation();
    if (cb.checked) LEAD_SEL.add(cb.dataset.sid); else LEAD_SEL.delete(cb.dataset.sid);
    $('#leadSelInfo').textContent = LEAD_SEL.size + ' selected';
  });
  $$('#leadTbl tbody tr[data-sid]').forEach(tr => tr.onclick = () =>
    openShipment(tr.dataset.sid));
  $('#leadSelInfo').textContent = LEAD_SEL.size + ' selected';
}

async function leadAction(url, body, okMsg) {
  try {
    const r = await api(url, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    });
    if (r.ok === false) { toast(r.error || 'fail', 'bad'); return false; }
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
  msg.textContent = 'Relay → VPN laptop → TMS is running… (may take 1-3 minutes)';
  out.innerHTML = '<div class="card"><div class="pad muted">Searching…</div></div>';
  checkVpn();
  try {
    const r = await fetch('/api/smart-search', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        mode: SM_MODE, ids,
        with_bridge: $('#searchBridge').checked,
        bridge_phone: $('#searchBridgePhone').value.trim(),
        save: $('#searchSave').checked
      })
    });
    const d = await r.json();
    if (!d.ok) {
      msg.className = 'msg bad show'; msg.textContent = d.error || 'fail';
      out.innerHTML = '';
      btn.disabled = false; btn.textContent = '🔍 Search';
      return;
    }
    const savedTxt = d.saved && (d.saved.new || d.saved.updated)
      ? ` · ${d.saved.new || 0} new / ${d.saved.updated || 0} updated saved` : '';
    const noteTxt = d.note ? ` · ${d.note}` : '';
    msg.className = 'msg ok show';
    msg.textContent = `Done — ${d.found}/${d.requested} found` +
      (d.bridge_count ? ` · ${d.bridge_count} bridge numbers` : '') + savedTxt +
      noteTxt;
    renderSearchResults(d);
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
    out.innerHTML = `
      <div class="card tight">
        <div class="card-head"><h2>Bags (${rows.length})</h2>
          <span class="hint">${d.shipment_links || 0} shipment links</span></div>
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
    let vpnDown = false;
    (d.devices || []).forEach(v => {
      const note = String(v.vpn || '');
      const off = note.toLowerCase().indexOf('vpn off') >= 0;
      if (off) vpnDown = true;
      const ok = !off && v.age_min != null && v.age_min < 8;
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
        DESKTOP-3631OUD and log in (a "Login into HySecure" or "Idle timeout"
        dialog is waiting). Searches cannot reach TMS until the tunnel is up.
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
    const team = r.team || [];
    const sum = r.summary || {};
    CU_TEAM = {};
    team.forEach(t => { CU_TEAM[t.mobile] = t; });
    // Routes card 1 ki table me bhi "app login" chip update karo
    if (ROUTES_LAST) renderRouteDps(ROUTES_LAST);
    tb.innerHTML = team.map(t => {
      const app = APP_FOR_ROLE[t.role] || '—';
      return `<tr>
        <td>${esc(t.name || '—')}</td>
        <td class="mono dim">${esc(t.mobile || '—')}</td>
        <td>${esc(roleLabel(t.role))}</td>
        <td><span class="chip purple">${esc(app)}</span></td>
        <td>${t.has_account
          ? '<span class="chip green">connected</span>'
          : '<span class="chip gray">not created</span>'}</td>
        <td class="dim">${esc(t.last_seen || '—')}</td>
        <td><button class="btn sm ${t.has_account ? 'ghost' : 'primary'}"
          data-cu="${esc(t.mobile || '')}"
          data-name="${esc(t.name || '')}"
          data-role="${esc(t.role || 'tc')}">
          ${t.has_account ? 'Reset password' : 'Create'}</button>
          ${t.has_account ? `<button class="btn sm ghost" data-cu-del="${
            esc(t.mobile || '')}">Remove</button>` : ''}</td>
      </tr>`;
    }).join('') ||
      '<tr><td colspan="7" class="dim pad">Nobody in the team list yet</td></tr>';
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
    $$('#cuTbl button[data-cu-del]').forEach(b => b.onclick = async () => {
      if (!confirm('Remove the app profile of ' + b.dataset.cuDel +
        '? The person will not be able to sign in any more.')) return;
      try {
        await api('/api/app/users/' + encodeURIComponent(b.dataset.cuDel),
          { method: 'DELETE' });
        toast('Profile removed', 'ok');
        loadCreateUsers();
      } catch (e) { toast('Fail: ' + e.message, 'bad'); }
    });  } catch (e) {
    tb.innerHTML = `<tr><td colspan="7" class="dim pad">${esc(e.message)}</td></tr>`;
  }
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
    tb.innerHTML = '<tr><td colspan="11" class="dim pad">No run yet — ' +
      'paste bag IDs and press Run</td></tr>';
    return;
  }
  try {
    const q = (($('#advSearch') || {}).value || '').trim();
    const pin = (($('#advPinPick') || {}).value || '').trim();
    const url = '/api/advance/rows?run_id=' + encodeURIComponent(ADV_RUN) +
      '&limit=2000' + (q ? '&q=' + encodeURIComponent(q) : '') +
      (pin ? '&pincode=' + encodeURIComponent(pin) : '');
    const r = await api(url);
    const rows = r.rows || [];
    tb.innerHTML = rows.map(x => `<tr>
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
      '<tr><td colspan="11" class="dim pad">No rows for this run</td></tr>';
    $('#advSub').textContent = `Run ${ADV_RUN} · ${r.total || 0} working row(s)`;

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
    tb.innerHTML = `<tr><td colspan="11" class="dim pad">${esc(e.message)}</td></tr>`;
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

async function loadAreas() {
  try {
    const r = await api('/api/routes');
    ROUTE_AREAS = (r.areas && r.areas.areas) || [];
    ROUTES_LAST = r;
    renderAreas();
    renderRouteDps(r);
  } catch (e) {
    const list = $('#rtAreaList');
    if (list) list.innerHTML = `<li class="dim pad">${esc(e.message)}</li>`;
  }
}

function renderRouteDps(data) {
  const tb = $('#rtDpTbl tbody');
  if (!tb) return;
  const areas = (data.areas && data.areas.areas) || [];
  tb.innerHTML = areas.map((a, i) => {
    const acc = CU_TEAM[a.mobile] || null;
    const hasAcc = !!(acc && acc.has_account);
    return `<tr>
    <td class="num">${i + 1}</td>
    <td>${esc(a.name || '—')}</td>
    <td class="mono dim">${esc(a.mobile || '—')}</td>
    <td class="num">${a.pincode_count || 0}</td>
    <td>${a.active ? '<span class="chip green">active</span>'
                   : '<span class="chip gray">inactive</span>'}</td>
    <td>${hasAcc
      ? '<span class="chip green">login created</span>'
      : '<span class="chip gray">no login</span>'}</td>
    <td><button class="btn sm ${hasAcc ? 'ghost' : 'primary'}"
      data-rt-login="${esc(a.mobile || '')}"
      data-rt-name="${esc(a.name || '')}">
      ${hasAcc ? 'Reset password' : 'Create login'}</button>
      <button class="btn sm ghost" data-rt-del="${esc(a.mobile || '')}">
      Remove</button></td>
  </tr>`;
  }).join('') || '<tr><td colspan="7" class="dim pad">No delivery boy yet</td></tr>';
  $$('#rtDpTbl button[data-rt-del]').forEach(b => b.onclick = async () => {
    if (!confirm('Remove this delivery boy? His leads go to the next ' +
      'delivery boy in the route order.')) return;
    try {
      await api('/api/routes/dp/' + encodeURIComponent(b.dataset.rtDel),
        { method: 'DELETE' });
      toast('Delivery boy removed', 'ok');
      loadRoutes();
      loadCreateUsers();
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

async function addDeliveryBoy() {
  const name = (($('#rtDpName') || {}).value || '').trim();
  const mobile = (($('#rtDpMobile') || {}).value || '').trim();
  const pins = (($('#rtDpPins') || {}).value || '').trim();
  if (!mobile) { toast('Delivery boy mobile is required', 'bad'); return; }
  try {
    await api('/api/routes/dp', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, mobile, pincodes: pins, active: true })
    });
    const n = $('#rtDpName'), m = $('#rtDpMobile'), p = $('#rtDpPins');
    if (n) n.value = ''; if (m) m.value = ''; if (p) p.value = '';
    toast('Delivery boy added', 'ok');
    loadRoutes();
  } catch (e) { toast('Fail: ' + e.message, 'bad'); }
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

async function loadRoutes() {
  try {
    const r = await api('/api/routes');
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
    renderRouteDps(r);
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

async function loadHubs(data) {
  const tb = $('#hubTbl tbody');
  tb.innerHTML = '<tr><td colspan="8" class="dim pad">Loading…</td></tr>';
  try {
    const q = (($('#hubSearch') || {}).value || '').trim().toLowerCase();
    const r = data || await api('/api/hubs');
    HUB_ROWS = r.hubs || [];
    HUB_UNASSIGNED = r.unassigned_hubs || [];
    const s = r.summary || {};

    // hub dropdown - assigned + unassigned hubs
    const pick = $('#hubPick');
    if (pick) {
      const all = [
        ...HUB_ROWS.map(h => ({ hub: h.hub, n: h.shipments })),
        ...HUB_UNASSIGNED.map(h => ({ hub: h.hub, n: h.shipments })),
      ].sort((a, b) => (b.n || 0) - (a.n || 0));
      const cur = pick.value;
      pick.innerHTML = '<option value="">— Select hub —</option>' +
        all.map(h => `<option value="${esc(h.hub)}">${esc(h.hub)} ` +
          `(${h.n || 0})</option>`).join('');
      if (cur) pick.value = cur;
    }

    const rows = HUB_ROWS.filter(h => !q ||
      (h.hub || '').toLowerCase().includes(q) ||
      (h.dp_name || '').toLowerCase().includes(q) ||
      (h.dp || '').includes(q));
    tb.innerHTML = rows.map(h => `<tr data-hub="${esc(h.hub)}">
      <td class="wrap">${esc(h.hub)}</td>
      <td class="num">${h.shipments || 0}</td>
      <td>${esc(h.dp_name || '—')}</td>
      <td class="mono dim">${esc(h.dp || '—')}</td>
      <td class="mono">${esc(h.bridge || '—')}</td>
      <td class="mono dim">${esc(h.pin || '—')}</td>
      <td class="dim">${esc(h.at || '—')}</td>
      <td>${hubStateChip(h.active)}
        <button class="btn sm ghost" data-hub-edit="${esc(h.hub)}">Edit</button></td>
    </tr>`).join('') || '<tr><td colspan="8" class="dim pad">No hubs assigned yet</td></tr>';
    $$('#hubTbl tbody tr[data-hub]').forEach(tr => tr.onclick = () => {
      const h = HUB_ROWS.find(x => x.hub === tr.dataset.hub);
      if (!h) return;
      const pick = $('#hubPick');
      if (pick) pick.value = h.hub;
      $('#hubDp').value = h.dp || '';
      $('#hubDpName').value = h.dp_name || '';
      $('#hubBridge').value = h.bridge || '';
      $('#hubPin').value = h.pin || '';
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
    cols: [
      ['tracking_id', 'Tracking ID', 'mono'],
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
    cols: [
      ['tracking_id', 'Tracking ID', 'mono'],
      ['source', 'Marked by', ''],
      ['marked_by_name', 'Name', ''],
      ['at', 'When', ''],
      ['calls', 'Calls', 'num'],
      ['feedback', 'Feedback', 'wrap'],
      ['hub', 'Hub', ''],
      ['item', 'Item', 'wrap'],
    ],
  },
  cancelled: {
    url: '/api/cancelled',
    cols: [
      ['tracking_id', 'Tracking ID', 'mono'],
      ['cancelled_by_name', 'Cancelled by', ''],
      ['cancelled_by', 'Mobile', 'mono'],
      ['at', 'When', ''],
      ['note', 'Note', 'wrap'],
      ['feedback', 'Feedback', 'wrap'],
      ['calls', 'Calls', 'num'],
      ['hub', 'Hub', ''],
    ],
  },
};
let REP_TAB = 'calls';

async function loadReports(tab) {
  REP_TAB = tab || REP_TAB;
  const cfg = REP_TABS[REP_TAB];
  const tb = $('#repTbl tbody');
  $('#repHead').innerHTML = cfg.cols
    .map(c => `<th class="${c[2] === 'num' ? 'num' : ''}">${esc(c[1])}</th>`).join('');
  tb.innerHTML = '<tr><td colspan="10" class="dim pad">Loading…</td></tr>';
  $$('.view [data-rep]').forEach(b =>
    b.classList.toggle('primary', b.dataset.rep === REP_TAB));
  try {
    const r = await api(cfg.url);
    const rows = r.rows || [];
    $('#repSub').textContent =
      `${rows.length} rows · ${REP_TAB} report` +
      (r.stats ? ` · ${r.stats.total_calls || 0} calls by ` +
        `${(r.stats.per_user || []).length} telecallers` : '');
    const sc = r.status_counts || {};
    const kp = [
      ['Confirmed', sc.confirmed || 0, 'sent to the delivery boy', 'purple'],
      ['Delivered', sc.delivered || 0, 'marked delivered', 'ok'],
      ['Not Delivered', sc.not_delivered || 0, 'call failed', 'warn'],
      ['Cancelled', sc.cancelled || 0, 'order cancelled', 'bad'],
      ['Called', sc.called || 0, 'call logged', 'info'],
      ['Calls', (r.stats && r.stats.total_calls) || 0, 'total attempts', ''],
    ];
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
      ${cfg.cols.map(c => {
        const v = row[c[0]];
        const cls = c[2] === 'num' ? 'num' : (c[2] || '');
        return `<td class="${cls}">${esc(v == null || v === '' ? '—' : v)}</td>`;
      }).join('')}</tr>`).join('') ||
      '<tr><td colspan="10" class="dim pad">No data</td></tr>';
    $$('#repTbl tbody tr[data-sid]').forEach(tr => tr.onclick = () =>
      openShipment(tr.dataset.sid));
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
    const r = await api('/api/hr');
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
    tb.innerHTML = (r.rows || []).map(u => `<tr>
      <td>${esc(u.name)}</td>
      <td class="mono dim">${esc(u.mobile)}</td>
      <td>${esc(u.role)}</td>
      <td>${stateChip(u.state)}</td>
      <td class="dim">${esc(u.last_seen || '—')}</td>
      <td class="num">${u.calls || 0}</td>
      <td class="num">${u.leads_touched || 0}</td>
      <td class="num">${u.open_leads || 0}</td>
      <td class="mono dim wrap">${esc(u.current_lead || '—')}</td>
    </tr>`).join('') || '<tr><td colspan="9" class="dim pad">No app users yet</td></tr>';
  } catch (e) {
    tb.innerHTML = `<tr><td colspan="9" class="dim pad">${esc(e.message)}</td></tr>`;
  }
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
      return true;
    });
    const info = $('#aaInfo');
    if (info) {
      info.textContent = `${sum.accounts || 0} app account(s) · ` +
        `${sum.without_account || 0} team member(s) not connected yet`;
    }
    tb.innerHTML = rows.map(t => `<tr>
      <td>${esc(t.name || '—')}</td>
      <td class="mono dim">${esc(t.mobile || '—')}</td>
      <td>${esc(t.role || '—')}</td>
      <td>${t.has_account
        ? '<span class="chip green">connected</span>'
        : '<span class="chip gray">not connected</span>'}</td>
      <td class="dim">${esc(t.last_seen || '—')}</td>
      <td><button class="btn sm ${t.has_account ? 'ghost' : 'primary'}"
        data-aa="${esc(t.mobile || '')}"
        data-name="${esc(t.name || '')}"
        data-role="${esc(t.role || 'tc')}">
        ${t.has_account ? 'Reset password' : 'Connect'}</button>
        ${t.has_account ? `<button class="btn sm ghost" data-aa-del="${
          esc(t.mobile || '')}">Remove</button>` : ''}</td>
    </tr>`).join('') || '<tr><td colspan="6" class="dim pad">Nobody here</td></tr>';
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
    tb.innerHTML = `<tr><td colspan="6" class="dim pad">${esc(e.message)}</td></tr>`;
  }
}

/* ── NAV ── */
function showView(v) {
  S.view = v;
  $$('.view').forEach(x => x.classList.add('hidden'));
  $('#view-' + v).classList.remove('hidden');
  $$('.nav-item').forEach(b => b.classList.toggle('active',
    b.dataset.view === v));
  $('#sidebar').classList.remove('open');
  if (v === 'bags') loadBags();
  if (v === 'items') loadItems();
  if (v === 'itemlist') loadItemList();
  if (v === 'itemmatch') loadItemMatch();
  if (v === 'leads') loadLeads();
  if (v === 'routes') { loadRoutes(); loadCreateUsers(); }
  if (v === 'advance') loadAdvance();
  if (v === 'reports') loadReports(REP_TAB);
  if (v === 'hr') { loadHR(); loadAppAccess(); }
  if (v === 'health') loadHealth();
  if (v === 'shipments') loadShipments();
  if (v === 'search') checkVpn();
}

/* ── EVENTS ── */
function init() {
  $$('.nav-item').forEach(b => b.onclick = () => showView(b.dataset.view));
  $('#menuBtn').onclick = () => $('#sidebar').classList.toggle('open');
  $('#refreshBtn').onclick = () => showView('search');
  $('#searchRun').onclick = runSmartSearch;
  $('#searchSingle').onkeydown = e => { if (e.key === 'Enter') runSmartSearch(); };
  // Item List (product selection -> single search)
  const ilSearch = $('#ilSearch');
  if (ilSearch) {
    let ilT = null;
    ilSearch.oninput = () => {
      clearTimeout(ilT);
      ilT = setTimeout(loadItemList, 300);
    };
  }
  const ilAll = $('#ilAllBtn');
  if (ilAll) ilAll.onclick = () => {
    IL_ROWS.forEach(r => IL_SEL.add(r.key));
    renderItemList();
  };
  const ilNone = $('#ilNoneBtn');
  if (ilNone) ilNone.onclick = () => {
    IL_SEL.clear();
    renderItemList();
  };
  const ilRun = $('#ilSearchBtn');
  if (ilRun) ilRun.onclick = runItemSingleSearch;
  // Hubs (hub-wise delivery partner + bridge number)
  const hubSearch = $('#hubSearch');
  if (hubSearch) {
    let hT = null;
    hubSearch.oninput = () => {
      clearTimeout(hT);
      hT = setTimeout(loadHubs, 250);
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
    window.open('/api/export.' + b.dataset.export + '?' + queryString(), '_blank');
  };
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

  /* ── TRACKING-ID PREFIX EXCLUSION ── */
  const pApply = $('#prefixApply');
  if (pApply) pApply.onclick = applyPrefixFilter;
  const pClear = $('#prefixClear');
  if (pClear) pClear.onclick = async () => {
    $('#prefixInput').value = '';
    const box = $('#prefixPos4');
    if (box) box.checked = false;
    await applyPrefixFilter();
  };
  const pBox = $('#prefixPos4');
  if (pBox) pBox.onchange = () => applyPrefixFilter();
  const pInput = $('#prefixInput');
  if (pInput) {
    pInput.onkeydown = e => { if (e.key === 'Enter') applyPrefixFilter(); };
  }

  /* ── LOGOUT ── */
  $('#logoutBtn').onclick = async () => {
    try { await fetch('/api/logout', { method: 'POST' }); } catch (e) {}
    location.href = '/login';
  };

  /* ── ITEM MATCH search ── */
  let it;
  $('#imSearch').oninput = e => {
    clearTimeout(it);
    it = setTimeout(() => loadItemMatch(), 300);
  };

  /* ── LEADS ── */
  $('#leadSearch').oninput = () => renderLeadRows();
  $('#leadFilter').onchange = () => renderLeadRows();
  $('#leadAll').onchange = e => {
    const rows = leadFiltered();
    if (e.target.checked) rows.forEach(r => LEAD_SEL.add(r.shipment_id));
    else rows.forEach(r => LEAD_SEL.delete(r.shipment_id));
    renderLeadRows();
  };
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
      'DP = from the pincode map, otherwise round-robin. TC = round-robin.')) return;
    if (await leadAction('/api/auto-assign', {}, 'Auto-assigned')) loadLeads();
  };
  $('#sheetSyncBtn').onclick = async () => {
    if (!confirm('Write assignments to the Google Sheet "Print" tab?\n' +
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
      aT = setTimeout(loadAppAccess, 250);
    };
  }
  const aaFilter = $('#aaFilter');
  if (aaFilter) aaFilter.onchange = loadAppAccess;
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
}

document.addEventListener('DOMContentLoaded', () => { init(); boot(); });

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
    await Promise.all([loadWatch(), loadShipments()]);
    checkVpn();
  } catch (e) {
    toast('Load fail: ' + e.message, 'bad');
  }
  const f = document.body.dataset.focus;
  if (f) openShipment(f);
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

/* ── DETAIL ── */
async function openShipment(sid) {
  const m = $('#modal');
  m.classList.remove('hidden');
  $('#mBody').innerHTML = '<div class="muted">Loading…</div>';
  try {
    const d = await api('/api/shipments/' + encodeURIComponent(sid));
    const s = d.shipment;
    $('#mId').textContent = s.shipment_id;
    $('#mStatus').innerHTML = groupChip(s.status_group);
    let h = '<div class="d-grid">';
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
    if (d.detail) {
      const dt = d.detail;
      h += '<div class="sec-title">Customer (private dataset)</div><div class="d-grid">';
      const p = (l, v) => {
        h += `<div class="d-item"><div class="d-lab">${esc(l)}</div>
          <div class="d-val">${esc(v || '—')}</div></div>`;
      };
      p('Customer', dt.customer_name);
      p('Address', [dt.address1, dt.address2].filter(Boolean).join(', '));
      p('City', dt.city); p('State', dt.state); p('Pincode', dt.pincode);
      p('Hub', dt.hub_display_name || dt.hub_name);
      p('Zone', dt.zone); p('COC', dt.coc_code);
      p('Merchant', dt.merchant_id);
      h += '</div>';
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
      <td class="mono">${esc(b.bag_tracking_id)}</td>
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
            <td class="mono">${esc(b.bag_tracking_id)}</td>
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
  box.innerHTML = '<div class="pad">Loading…</div>';
  try {
    const d = await api('/api/status');
    if (!d.ok) {
      box.innerHTML = `<div class="pad"><div class="msg bad show">
        ${esc(d.error || 'relay unreachable')}</div></div>`;
      return;
    }
    let h = '<div class="pad">';
    (d.devices || []).forEach(v => {
      const ok = v.age_min != null && v.age_min < 8;
      h += `<div class="h-row">
        <div><div class="h-name">${esc(v.host || '?')}</div>
          <div class="h-sub">${esc(v.vpn || '')}</div></div>
        <div style="text-align:right">
          <span class="chip ${ok ? 'ok' : 'bad'}">${ok ? 'online' : 'stale'}</span>
          <div class="h-sub">${v.age_min != null ? v.age_min + ' min ago' : ''}
            · ${esc(v.version || '')}</div>
        </div></div>`;
    });
    if (d.counts) {
      h += '<div class="h-row"><div class="h-name">Relay queue</div><div>' +
        (d.counts || []).map(c =>
          `<span class="chip ${c.status === 'PENDING' ? 'warn' : ''}">
           ${esc(c.status)}: ${c.c}</span>`).join(' ') + '</div></div>';
    }
    h += '</div>';
    box.innerHTML = h;
  } catch (e) {
    box.innerHTML = `<div class="pad"><div class="msg bad show">${esc(e.message)}</div></div>`;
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
  if (v === 'itemmatch') loadItemMatch();
  if (v === 'leads') loadLeads();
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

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
  .replace(/&/g, '&').replace(/</g, '<').replace(/>/g, '>')
  .replace(/"/g, '"');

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
    $('#footGen').textContent = (d.overview.meta_generated || '—')
      .replace(/^\d{4}-\d{2}-\d{2} /, '');
    $('#footCod').textContent = '₹' + Number(d.overview.cod_total)
      .toLocaleString('en-IN');
    $('#dashSub').textContent =
      `${d.overview.total} shipments · ${d.overview.found} in TMS · ` +
      `source: ${d.overview.source || 'bulk search'}`;
    await Promise.all([loadWatch(), loadShipments()]);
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
  if (v === 'health') loadHealth();
  if (v === 'shipments') loadShipments();
}

/* ── REFRESH ── */
let refreshMode = 'shipments';

async function doRefresh() {
  const ids = $('#refreshIds').value.trim();
  const msg = $('#refreshMsg');
  if (!ids) { msg.className = 'msg bad show'; msg.textContent = 'IDs daalo'; return; }
  const btn = $('#doRefresh');
  btn.disabled = true; btn.textContent = 'Running…';
  msg.className = 'msg show';
  msg.textContent = refreshMode === 'bags'
    ? 'Bulk bag search chal raha hai (150 bags/call)…'
    : 'Bulk search chal raha hai (3000 IDs/call)…';
  try {
    const r = await fetch('/api/refresh', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ids, mode: refreshMode })
    });
    const d = await r.json();
    if (d.ok) {
      msg.className = 'msg ok show';
      msg.textContent = refreshMode === 'bags'
        ? `Done — ${d.found}/${d.requested} bags, ${d.unique_shipments} shipments`
        : `Done — ${d.found}/${d.requested} found, saved ${d.saved}`;
      toast(msg.textContent, 'ok');
      setTimeout(() => { $('#refreshModal').classList.add('hidden'); boot(); }, 1200);
    } else {
      msg.className = 'msg bad show'; msg.textContent = d.error || 'failed';
    }
  } catch (e) {
    msg.className = 'msg bad show'; msg.textContent = e.message;
  }
  btn.disabled = false; btn.textContent = 'Run bulk search';
}

/* ── EVENTS ── */
function init() {
  $$('.nav-item').forEach(b => b.onclick = () => showView(b.dataset.view));
  $('#menuBtn').onclick = () => $('#sidebar').classList.toggle('open');
  $('#refreshBtn').onclick = () => {
    $('#refreshModal').classList.remove('hidden');
    $('#refreshMsg').className = 'msg';
  };
  $('#doRefresh').onclick = doRefresh;
  $$('.tab[data-mode]').forEach(t => t.onclick = () => {
    $$('.tab[data-mode]').forEach(x => x.classList.remove('active'));
    t.classList.add('active');
    refreshMode = t.dataset.mode;
    const ta = $('#refreshIds');
    ta.value = '';
    ta.placeholder = refreshMode === 'bags'
      ? 'EAIRDED-546515\nEBBIKOL-2096321\n…'
      : 'CMDC0006411898\nCMDC0006412451\n…';
    $('#refreshHint').textContent = refreshMode === 'bags'
      ? 'Bag IDs paste karo. Bulk bag search: 150 bags per call (300 pe server ' +
        'HTTP 500 deta hai). Har bag ka shipment list + hub data aata hai.'
      : 'Tracking IDs paste karo (newline ya comma se alag). Relay VPN laptop ' +
        'ke through TMS tak jaata hai. 3000 IDs ek call me.';
  });
  $('#exportBtn').onclick = () => {
    window.open('/api/export.xlsx?' + queryString(), '_blank');
  };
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
}

document.addEventListener('DOMContentLoaded', () => { init(); boot(); });

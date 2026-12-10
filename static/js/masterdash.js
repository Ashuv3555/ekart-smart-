/* ══════════════════════════════════════════════════════════════════════
   MASTER DASHBOARD + STOCK  (round-14, 10-Dec-2026)
   - delivery activity (kaun, kab, kaunsa order)
   - telecaller activity (calls + confirmed + baaki status breakdown)
   - total sales + collection
   - delivery boy FIXED per-order salary (manageable)
   - manual STOCK: item name + exact keyword + qty + price + live counts
   ══════════════════════════════════════════════════════════════════════ */
const MD = {range: '30d', data: null};
const ST = {editing: '', rows: []};

function mdMoney(v) { return '₹' + Number(v || 0).toLocaleString('en-IN'); }
function mdNum(v) { return Number(v || 0).toLocaleString('en-IN'); }

function mdKpi(label, value, sub, cls) {
  return `<div class="kpi ${cls || ''}">` +
    `<div class="kpi-label">${esc(label)}</div>` +
    `<div class="kpi-val">${esc(value)}</div>` +
    (sub ? `<div class="kpi-sub">${esc(sub)}</div>` : '') + `</div>`;
}

function mdOutcomeChip(o) {
  const s = String(o || '').toLowerCase();
  if (s === 'confirmed') return '<span class="chip ok">confirmed</span>';
  if (s === 'delivered') return '<span class="chip ok">delivered</span>';
  if (s === 'cancelled' || s === 'rto')
    return '<span class="chip bad">' + esc(s) + '</span>';
  if (s === 'not_delivered')
    return '<span class="chip warn">not delivered</span>';
  if (s === 'wrong_number')
    return '<span class="chip bad">wrong number</span>';
  if (s === 'callback') return '<span class="chip info">callback</span>';
  return '<span class="chip gray">' + esc(o || 'called') + '</span>';
}

/* ── MASTER DASHBOARD ─────────────────────────────────────────────────── */
async function loadMasterDash() {
  const kpis = $('#mdKpis');
  if (!kpis) return;
  kpis.innerHTML = '<div class="kpi"><div class="kpi-label">Loading…</div></div>';
  let d;
  try {
    d = await api('/api/master/dashboard?range=' +
      encodeURIComponent(MD.range));
  } catch (e) {
    kpis.innerHTML = `<div class="kpi bad"><div class="kpi-label">Error</div>` +
      `<div class="kpi-val" style="font-size:14px">${esc(e.message)}</div></div>`;
    return;
  }
  MD.data = d;
  const s = d.sales || {}, a = d.activity || {}, sal = d.salary || {};

  kpis.innerHTML = [
    mdKpi('Total sales', mdMoney(s.sales_total),
      mdNum(s.orders_total) + ' orders', 'info'),
    mdKpi('Collection (COD)', mdMoney(s.cod_collected),
      mdMoney(s.sales_pending) + ' pending', 'ok'),
    mdKpi('Delivered orders', mdNum(a.deliveries_total),
      mdNum(a.delivery_failures) + ' failed attempts', 'ok'),
    mdKpi('Calls', mdNum(a.calls_total),
      mdNum(a.leads_called) + ' leads called', 'info'),
    mdKpi('Confirmed calls', mdNum(a.calls_confirmed),
      'confirmed outcome', 'purple'),
    mdKpi('DP salary', mdMoney(sal.total),
      'fixed per-order rates', 'warn'),
  ].join('');

  const sub = $('#mdSub');
  if (sub) {
    sub.innerHTML = `Range: <b>${esc(d.from === 'all' ? 'All time' : d.from)}` +
      ` → ${esc(d.to)}</b> (IST) · delivery activity, telecaller activity, ` +
      `sales (us range me aaye orders) / collection aur DP per-order salary.`;
  }

  /* delivery activity */
  const dpRows = d.delivery_rows || [];
  const dpTb = $('#mdDpTbl tbody');
  if (dpTb) {
    dpTb.innerHTML = dpRows.length ? dpRows.map(r => `
      <tr>
        <td><b>${esc(r.name || r.mobile)}</b>
          <div class="dim" style="font-size:11px">${esc(r.mobile)}</div></td>
        <td class="num"><b>${mdNum(r.delivered)}</b></td>
        <td class="num">${mdNum(r.failed)}</td>
        <td class="num">${mdMoney(r.cod_collected)}</td>
        <td class="num">${r.short > 0 ? mdMoney(r.short) : '—'}</td>
        <td class="num">${mdMoney(r.per_order_rate)}</td>
        <td class="num"><b>${mdMoney(r.salary)}</b></td>
        <td class="dim">${esc(r.last_at || '—')}</td>
      </tr>`).join('')
      : '<tr><td colspan="8" class="dim pad">Is range me koi delivery ' +
        'activity nahi</td></tr>';
  }
  const dpHint = $('#mdDpHint');
  if (dpHint) dpHint.textContent = dpRows.length + ' delivery boy(s)';

  /* telecaller activity */
  const tcRows = d.telecaller_rows || [];
  const tcTb = $('#mdTcTbl tbody');
  if (tcTb) {
    tcTb.innerHTML = tcRows.length ? tcRows.map(r => `
      <tr>
        <td><b>${esc(r.name || r.mobile)}</b>
          <div class="dim" style="font-size:11px">${esc(r.mobile)}</div></td>
        <td class="num"><b>${mdNum(r.calls)}</b></td>
        <td class="num">${mdNum(r.confirmed)}</td>
        <td class="num">${mdNum(r.ringing)}</td>
        <td class="num">${mdNum(r.busy)}</td>
        <td class="num">${mdNum(r.cancelled)}</td>
        <td class="num">${mdNum(r.wrong_number)}</td>
        <td class="num">${mdNum(r.delivered)}</td>
        <td class="dim">${esc(r.last_at || '—')}</td>
      </tr>`).join('')
      : '<tr><td colspan="9" class="dim pad">Is range me koi call nahi</td></tr>';
  }
  const tcHint = $('#mdTcHint');
  if (tcHint) tcHint.textContent = tcRows.length + ' telecaller(s)';

  /* salary management (roster) */
  const roster = (d.roster || []).filter(x =>
    x.role === 'dp' || x.role === 'both');
  const salTb = $('#mdSalTbl tbody');
  if (salTb) {
    salTb.innerHTML = roster.length ? roster.map(x => `
      <tr>
        <td><b>${esc(x.name || x.mobile)}</b></td>
        <td class="dim mono">${esc(x.mobile)}</td>
        <td class="num">${mdNum(x.delivered)}</td>
        <td><input class="inp md-sal-in" type="number" min="0" step="0.5"
             data-mob="${esc(x.mobile)}"
             value="${esc(Number(x.per_order_rate || 0))}"></td>
        <td class="num"><b>${mdMoney(x.salary)}</b></td>
        <td>${x.active ? '<span class="chip ok">active</span>'
              : '<span class="chip gray">inactive</span>'}</td>
      </tr>`).join('')
      : '<tr><td colspan="6" class="dim pad">Team me koi delivery boy nahi ' +
        '(TEAM MEMBERS se add karo)</td></tr>';
  }

  /* recent deliveries */
  const delTb = $('#mdDelTbl tbody');
  if (delTb) {
    const rows = d.recent_deliveries || [];
    delTb.innerHTML = rows.length ? rows.map(r => `
      <tr>
        <td class="dim">${esc(r.at || '—')}</td>
        <td>${esc(r.name || r.by || '—')}</td>
        <td class="mono">${esc(r.tracking_id || '')}</td>
        <td class="wrap"><span>${esc(r.item || '—')}</span></td>
        <td class="num">${mdMoney(r.cod)}</td>
        <td>${r.status === 'delivered'
              ? '<span class="chip ok">delivered</span>'
              : '<span class="chip bad">' + esc(r.status || 'failed') + '</span>'}</td>
      </tr>`).join('')
      : '<tr><td colspan="6" class="dim pad">Koi delivery nahi</td></tr>';
  }

  /* recent calls */
  const callTb = $('#mdCallTbl tbody');
  if (callTb) {
    const rows = d.recent_calls || [];
    callTb.innerHTML = rows.length ? rows.map(r => `
      <tr>
        <td class="dim">${esc(r.at || '—')}</td>
        <td>${esc(r.name || r.by || '—')}</td>
        <td class="mono">${esc(r.tracking_id || '')}</td>
        <td>${mdOutcomeChip(r.outcome)}</td>
        <td class="dim">${esc(r.customer_mobile || '—')}</td>
      </tr>`).join('')
      : '<tr><td colspan="5" class="dim pad">Koi call nahi</td></tr>';
  }
}

async function saveMdSalary() {
  const msg = $('#mdSalMsg');
  const rates = {};
  document.querySelectorAll('.md-sal-in').forEach(el => {
    const mob = el.dataset.mob || '';
    if (mob) rates[mob] = Number(el.value || 0);
  });
  if (!Object.keys(rates).length) {
    if (msg) { msg.className = 'msg warn show'; msg.textContent = 'Koi delivery boy nahi'; }
    return;
  }
  try {
    const r = await api('/api/master/salary', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rates })
    });
    if (!r.ok) throw new Error(r.error || 'save fail');
    if (msg) { msg.className = 'msg ok show'; msg.textContent = 'Rates saved ✓'; }
    toast('Salary rates saved', 'ok');
    loadMasterDash();
  } catch (e) {
    if (msg) { msg.className = 'msg bad show'; msg.textContent = e.message; }
  }
}

/* ── STOCK ────────────────────────────────────────────────────────────── */
function stClearForm() {
  ST.editing = '';
  const f = $('#stFormHint');
  if (f) f.textContent = 'naya item add karne ke liye form bharo';
  ['stItemName', 'stKeyword', 'stQty', 'stPrice', 'stNote'].forEach(id => {
    const el = $('#' + id);
    if (el) el.value = '';
  });
  const dm = $('#stDemand');
  if (dm) dm.innerHTML = '';
  const msg = $('#stMsg');
  if (msg) msg.className = 'msg';
}

function stEditRow(id) {
  const row = (ST.rows || []).find(r => r.id === id);
  if (!row) return;
  ST.editing = id;
  const f = $('#stFormHint');
  if (f) f.textContent = 'editing: ' + (row.item_name || row.keyword || id);
  const set = (id2, v) => { const el = $('#' + id2); if (el) el.value = v; };
  set('stItemName', row.item_name || '');
  set('stKeyword', row.keyword || '');
  set('stQty', row.quantity != null ? row.quantity : '');
  set('stPrice', row.price != null ? row.price : '');
  set('stNote', row.note || '');
  window.scrollTo({top: 0, behavior: 'smooth'});
}

async function stDeleteRow(id) {
  if (!confirm('Ye stock row delete karein?\n' +
    '(Order records delete nahi honge — sirf stock master se hat jayega.)')) return;
  try {
    const r = await api('/api/master/stock/delete', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id })
    });
    if (!r.ok) throw new Error(r.error || 'delete fail');
    toast('Stock row deleted', 'ok');
    if (ST.editing === id) stClearForm();
    loadStock();
  } catch (e) { toast('Delete fail: ' + e.message, 'bad'); }
}

async function stSave() {
  const msg = $('#stMsg');
  const body = {
    id: ST.editing || undefined,
    item_name: ($('#stItemName') || {}).value || '',
    keyword: ($('#stKeyword') || {}).value || '',
    quantity: ($('#stQty') || {}).value || 0,
    price: ($('#stPrice') || {}).value || 0,
    note: ($('#stNote') || {}).value || '',
  };
  if (!body.item_name.trim() && !body.keyword.trim()) {
    if (msg) { msg.className = 'msg bad show';
      msg.textContent = 'Item name ya keyword daalo'; }
    return;
  }
  try {
    const r = await api('/api/master/stock/save', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    if (!r.ok) throw new Error(r.error || 'save fail');
    if (msg) { msg.className = 'msg ok show';
      msg.textContent = 'Stock saved ✓ — live orders neeche list me hain'; }
    stClearForm();
    loadStock();
  } catch (e) {
    if (msg) { msg.className = 'msg bad show'; msg.textContent = e.message; }
  }
}

async function stDemand() {
  const dm = $('#stDemand');
  const kw = (($('#stKeyword') || {}).value || '').trim() ||
    (($('#stItemName') || {}).value || '').trim();
  if (!kw) {
    if (dm) dm.innerHTML = '<span class="dim">Pehle keyword daalo.</span>';
    return;
  }
  if (dm) dm.innerHTML = '<span class="dim">Checking live orders…</span>';
  try {
    const r = await api('/api/master/stock/search?keyword=' +
      encodeURIComponent(kw));
    const d = r.demand || {};
    const orders = r.orders || [];
    if (dm) {
      dm.innerHTML =
        `<div class="sd-kpis">` +
        `<span>Total orders <b>${mdNum(d.total)}</b></span>` +
        `<span>Pending <b>${mdNum(d.pending)}</b></span>` +
        `<span>Dispatched <b>${mdNum(d.dispatched)}</b></span>` +
        `<span>Delivered <b>${mdNum(d.delivered)}</b></span>` +
        `<span>Cancelled <b>${mdNum(d.cancelled)}</b></span>` +
        `<span>Order value <b>${mdMoney(d.cod)}</b></span>` +
        `</div>` +
        (orders.length
          ? `<div class="dim" style="margin-bottom:4px">Matching orders ` +
            `(first 40):</div><ul>` +
            orders.slice(0, 40).map(o =>
              `<li><span class="mono">${esc(o.shipment_id)}</span> — ` +
              `${esc(o.name || '')} <span class="dim">(${esc(o.status || '')})` +
              `</span></li>`).join('') + `</ul>`
          : '<div class="dim">Is keyword se koi order nahi mila.</div>');
    }
  } catch (e) {
    if (dm) dm.innerHTML = `<span style="color:var(--bad)">${esc(e.message)}</span>`;
  }
}

async function loadStock() {
  const kpis = $('#stKpis');
  if (!kpis) return;
  let r;
  try {
    r = await api('/api/master/stock');
  } catch (e) {
    kpis.innerHTML = `<div class="kpi bad"><div class="kpi-label">Error</div>` +
      `<div class="kpi-val" style="font-size:14px">${esc(e.message)}</div></div>`;
    return;
  }
  const rows = r.rows || [];
  ST.rows = rows;
  const totalQty = rows.reduce((a, x) => a + Number(x.quantity || 0), 0);
  const low = rows.filter(x => x.low_stock).length;
  kpis.innerHTML = [
    mdKpi('Stock items', mdNum(rows.length), 'keyword master rows', 'info'),
    mdKpi('Total quantity', mdNum(totalQty), 'pieces on hand', 'ok'),
    mdKpi('Stock value', mdMoney(r.value), 'quantity × price', 'purple'),
    mdKpi('Low / out of stock', mdNum(low), 'remaining <= 0', low ? 'bad' : 'ok'),
  ].join('');

  const hint = $('#stListHint');
  if (hint) {
    hint.textContent = `${rows.length} item(s)` +
      (r.updated ? ' · updated ' + r.updated : '');
  }
  const badge = $('#badgeStock');
  if (badge) badge.textContent = mdNum(rows.length);

  const tb = $('#stTbl tbody');
  if (!tb) return;
  tb.innerHTML = rows.length ? rows.map(x => `
    <tr>
      <td><b>${esc(x.item_name || '—')}</b>
        ${x.low_stock ? '<span class="chip bad">low stock</span>' : ''}
        ${x.note ? `<div class="dim" style="font-size:11px">${esc(x.note)}</div>` : ''}</td>
      <td><code>${esc(x.keyword || '')}</code></td>
      <td class="num">${mdNum(x.quantity)}</td>
      <td class="num">${mdMoney(x.price)}</td>
      <td class="num">${mdMoney(x.stock_value)}</td>
      <td class="num">${mdNum(x.orders_total)}</td>
      <td class="num">${mdNum(x.orders_pending)}</td>
      <td class="num">${mdNum(x.orders_dispatched)}</td>
      <td class="num">${mdNum(x.orders_delivered)}</td>
      <td class="num">${mdNum(x.consumed)}</td>
      <td class="num"><b style="color:${Number(x.remaining) <= 0
            ? 'var(--bad)' : 'var(--ok)'}">${mdNum(x.remaining)}</b></td>
      <td class="num">${Number(x.shortfall) > 0
            ? `<b style="color:var(--bad)">${mdNum(x.shortfall)}</b>`
            : '—'}</td>
      <td>
        <button class="btn sm ghost" data-st-edit="${esc(x.id)}">Edit</button>
        <button class="btn sm ghost" data-st-del="${esc(x.id)}">Delete</button>
      </td>
    </tr>`).join('')
    : '<tr><td colspan="13" class="dim pad">Koi stock entry nahi — upar form ' +
      'se add karo</td></tr>';
  tb.querySelectorAll('[data-st-edit]').forEach(b => {
    b.onclick = () => stEditRow(b.dataset.stEdit);
  });
  tb.querySelectorAll('[data-st-del]').forEach(b => {
    b.onclick = () => stDeleteRow(b.dataset.stDel);
  });
}

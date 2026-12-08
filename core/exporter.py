"""EXPORTER - CSV + TXT + JSON + Excel (.xlsx) generation.

Reports ke rows SQL se STREAM hote hain (poora dataset RAM me aata hi nahi)
- isiliye 68k shipments ka export bhi seconds me ban jata hai aur app ka
memory pressure nahi badhta.

Excel ke liye openpyxl ka `write_only` mode use hota hai (normal mode me
per-row styling 1.7 million cells banati thi - 60 second ka timeout).
"""
import csv
import io
import os
import time

from core import store
from core import isttime

CSV_COLS = [
    "shipment_id", "status", "status_group", "is_delivered", "tier_type",
    "shipment_type", "total_price", "delivery_pincode", "delivery_hub",
    "current_hub", "first_assigned_hub", "first_recieve_hub",
    "first_receive_time", "last_receive_time", "latest_update_time",
    "customer_promise_date", "logistics_promise_date", "promise_met",
    "hours_to_promise", "days_in_transit", "hours_since_update",
    "number_of_attempts", "bag_id", "bag_status", "bag_shipments_in_batch",
    "items_count", "item_names", "item_ids", "order_ids", "item_prices",
    "pay_state", "pay_mode", "pay_vendor", "pay_channel", "pay_txn_status",
    "is_tradein", "is_obd", "cs_notes", "hub_notes",
    "on_hold_by_ops_reason", "on_hold_by_ops_date", "reverse_shipment_id",
    "forward_reverse_type",
]

TXT_COLS = [
    "shipment_id", "status", "status_group", "delivery_hub", "current_hub",
    "delivery_pincode", "shipment_type", "total_price", "bag_id",
    "bag_status", "items_count", "item_names", "latest_update_time",
    "promise_date", "number_of_attempts",
]


def _val(v):
    if v is None:
        return ""
    if isinstance(v, (dict, list, tuple)):
        import json
        return json.dumps(v, ensure_ascii=False, default=str)
    if isinstance(v, bool):
        return "YES" if v else "NO"
    return v


def _rows_or_view(rows):
    if rows is None:
        return store.all_shipments()
    return rows


def _count_of(rows, total=None):
    if total is not None:
        return int(total)
    try:
        return len(rows)
    except Exception:
        return 0


# ── CSV ───────────────────────────────────────────────────────────────────
def to_csv(rows=None, columns=None):
    """CSV report - rows stream hote hain (RAM low)."""
    cols = list(columns or CSV_COLS)
    rows = _rows_or_view(rows)
    bio = io.BytesIO()
    bio.write(b"\xef\xbb\xbf")                 # Excel BOM
    txt = io.TextIOWrapper(bio, encoding="utf-8", newline="")
    w = csv.writer(txt)
    w.writerow(cols)
    for r in rows:
        w.writerow([_val(r.get(c)) for c in cols])
    txt.flush()
    txt.detach()
    return bio.getvalue()


# ── TXT ───────────────────────────────────────────────────────────────────
def to_txt(rows=None, columns=None):
    """Plain-text report - tab separated, one shipment per line."""
    cols = list(columns or TXT_COLS)
    rows = _rows_or_view(rows)
    bio = io.BytesIO()
    txt = io.TextIOWrapper(bio, encoding="utf-8", newline="")
    txt.write("\t".join(cols) + "\n")
    for r in rows:
        cells = []
        for c in cols:
            v = _val(r.get(c))
            cells.append(str(v).replace("\t", " ").replace("\r", " ")
                         .replace("\n", " "))
        txt.write("\t".join(cells) + "\n")
    txt.flush()
    txt.detach()
    return bio.getvalue()


# ── JSON ──────────────────────────────────────────────────────────────────
def to_json(rows=None, indent=2, total=None):
    """Raw JSON report - every field of every shipment, nothing dropped."""
    import json
    rows = _rows_or_view(rows)
    bio = io.BytesIO()
    head = {"generated": isttime.stamp(),
            "count": _count_of(rows, total)}
    bio.write(json.dumps(head, ensure_ascii=False).encode("utf-8")[:-1])
    bio.write(b', "shipments": [')
    first = True
    written = 0
    for row in rows:
        txt = json.dumps(row, ensure_ascii=False, indent=indent, default=str)
        if indent:
            txt = txt.replace("\n", "\n  ")
        if not first:
            bio.write(b",")
        bio.write(b"\n  ")
        bio.write(txt.encode("utf-8"))
        first = False
        written += 1
    bio.write(b"\n]}\n" if written else b"]}\n")
    return bio.getvalue()


# ── Excel ─────────────────────────────────────────────────────────────────
def _header_cells(ws, columns, widths=None):
    """Styled header row (write_only mode compatible)."""
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    hdr_fill = PatternFill("solid", fgColor="1F4E78")
    hdr_font = Font(color="FFFFFF", bold=True, size=10)
    for i, c in enumerate(columns, 1):
        ws.column_dimensions[get_column_letter(i)].width = \
            (widths or {}).get(c, min(46, max(12, len(str(c)) + 4)))
    cells = []
    for c in columns:
        cell = WriteOnlyCell(ws, value=str(c))
        cell.fill = hdr_fill
        cell.font = hdr_font
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cells.append(cell)
    ws.append(cells)


def _row_values(row, columns):
    return [_val(row.get(c)) for c in columns]


def generic_xlsx(rows, columns=None, filename=None, sheet_title="Export",
                 title=None):
    """Kisi bhi list view ka Excel export (columns auto-detect hote hain).

    rows     : list of dict (ya iterator)
    columns  : list of column names (None = pehli row ke keys)
    """
    from openpyxl import Workbook

    rows = list(rows or [])
    if not columns:
        cols = []
        for r in rows[:50]:
            for k in r.keys():
                if k not in cols:
                    cols.append(k)
        columns = cols or ["value"]
    columns = list(columns)

    wb = Workbook(write_only=True)
    ws = wb.create_sheet((sheet_title or "Export")[:31])
    head_row = 1
    if title:
        head_row = 3
    # write_only mode me freeze panes / row height PEHLE set karne padte hain
    # (header likhne ke baad nahi - tab tak wo file me chali jaati hai)
    ws.freeze_panes = "A%d" % (head_row + 1)
    if title:
        ws.append([str(title)])
        ws.append([])
    _header_cells(ws, columns)
    for r in rows:
        ws.append(_row_values(r, columns))
    bio = io.BytesIO()
    wb.save(bio)
    return bio.getvalue(), filename or ("ekart-%s.xlsx"
                                        % time.strftime("%Y%m%d-%H%M%S"))


def to_xlsx(rows=None, filename=None, items_rows=None, total=None):
    """Full Excel report - Shipments + Items + Bags + Summary.

    write_only mode: 68k rows bhi seconds me (normal mode 60 s+ leta tha).
    """
    from openpyxl import Workbook
    from openpyxl.formatting.rule import FormulaRule
    from openpyxl.styles import PatternFill
    from openpyxl.utils import get_column_letter

    rows = _rows_or_view(rows)
    if items_rows is None:
        items_rows = store.items()
    ov = store.overview()

    DEL = "C6EFCE"
    UND = "FFEB9C"
    NF = "FFC7CE"
    last_col = get_column_letter(len(CSV_COLS))

    wb = Workbook(write_only=True)

    # ── Shipments ──
    ws = wb.create_sheet("Shipments")
    ws.freeze_panes = "B2"
    ws.row_dimensions[1].height = 30
    _header_cells(ws, CSV_COLS, _shipment_widths())
    n = 0
    for s in rows:
        ws.append(_row_values(s, CSV_COLS))
        n += 1
    last = n + 1
    ws.auto_filter.ref = "A1:%s%d" % (last_col, last)
    # colour rules (file level - per-row styling nahi, isliye fast)
    ws.conditional_formatting.add(
        "A2:%s%d" % (last_col, last),
        FormulaRule(formula=['$B2="NOT_FOUND"'],
                    fill=PatternFill("solid", fgColor=NF), stopIfTrue=True))
    ws.conditional_formatting.add(
        "A2:%s%d" % (last_col, last),
        FormulaRule(formula=['$D2="YES"'],
                    fill=PatternFill("solid", fgColor=DEL)))
    ws.conditional_formatting.add(
        "A2:%s%d" % (last_col, last),
        FormulaRule(formula=['$D2<>"YES"'],
                    fill=PatternFill("solid", fgColor=UND)))

    # ── Items ──
    ihead = ["shipment_id", "status", "status_group", "item_id", "order_id",
             "item_type", "item_description", "item_price", "delivery_hub",
             "total_price"]
    ws2 = wb.create_sheet("Items")
    ws2.freeze_panes = "A2"
    _header_cells(ws2, ihead, {"shipment_id": 18, "status": 30,
                               "status_group": 16, "item_id": 16,
                               "order_id": 14, "item_type": 40,
                               "item_description": 44, "item_price": 12,
                               "delivery_hub": 24, "total_price": 12})
    m = 0
    for it in items_rows:
        ws2.append(_row_values(it, ihead))
        m += 1
    ws2.auto_filter.ref = "A1:J%d" % (m + 1)

    # ── Bags ──
    bhead = ["bag_id", "bag_status", "shipment_count", "cod", "hubs",
             "shipments"]
    ws3 = wb.create_sheet("Bags")
    ws3.freeze_panes = "A2"
    _header_cells(ws3, bhead, {"bag_id": 20, "bag_status": 14,
                               "shipment_count": 14, "cod": 14, "hubs": 44,
                               "shipments": 90})
    for b in store.bag_rows():
        ws3.append([b.get("bag_id"), b.get("bag_status"),
                    b.get("shipment_count"), b.get("cod"), b.get("hubs"),
                    b.get("shipments")])

    # ── Summary ──
    ws4 = wb.create_sheet("Summary")
    ws4.column_dimensions["A"].width = 44
    ws4.column_dimensions["B"].width = 18
    ws4.column_dimensions["C"].width = 60
    ws4.append(["EKART SMART - SHIPPING SUMMARY"])
    ws4.append(["Source: %s" % (ov.get("source") or "-")])
    ws4.append([])
    for k, v in (("Total shipments", ov.get("total")),
                 ("Delivered", ov.get("delivered")),
                 ("Non-delivered", ov.get("non_delivered")),
                 ("Not in TMS", ov.get("missing")),
                 ("COD value (Rs)", ov.get("cod_total")),
                 ("Unique bags", ov.get("unique_bags")),
                 ("Items", ov.get("items")),
                 ("Promise overdue", ov.get("promise_late")),
                 ("Data generated", ov.get("meta_generated"))):
        ws4.append([k, v])
    ws4.append([])
    ws4.append(["STATUS GROUP"])
    for k, v in (ov.get("groups") or []):
        ws4.append([k, v])
    ws4.append([])
    ws4.append(["AGEING (days in transit)"])
    for k, v in (ov.get("ageing") or {}).items():
        ws4.append([k, v])
    ws4.append([])
    ws4.append(["TOP HUBS"])
    for k, v in (ov.get("hubs") or [])[:25]:
        ws4.append([str(k)[:55], v])

    bio = io.BytesIO()
    wb.save(bio)
    bio.seek(0)
    return bio.getvalue(), filename or ("ekart-smart-%s.xlsx"
                                        % time.strftime("%Y%m%d-%H%M%S"))


def _shipment_widths():
    return {"shipment_id": 18, "status": 30, "status_group": 16,
            "is_delivered": 12, "tier_type": 12, "shipment_type": 13,
            "total_price": 12, "delivery_pincode": 11, "delivery_hub": 24,
            "current_hub": 24, "first_assigned_hub": 24,
            "first_recieve_hub": 22, "first_receive_time": 20,
            "last_receive_time": 20, "latest_update_time": 20,
            "customer_promise_date": 20, "logistics_promise_date": 20,
            "promise_met": 12, "hours_to_promise": 13,
            "days_in_transit": 13, "hours_since_update": 16,
            "number_of_attempts": 12, "bag_id": 18, "bag_status": 14,
            "bag_shipments_in_batch": 14, "items_count": 10,
            "item_names": 44, "item_ids": 24, "order_ids": 20,
            "item_prices": 18, "pay_state": 12, "pay_mode": 10,
            "pay_vendor": 13, "pay_channel": 13, "pay_txn_status": 13,
            "is_tradein": 11, "is_obd": 9, "cs_notes": 40,
            "hub_notes": 44, "on_hold_by_ops_reason": 26,
            "on_hold_by_ops_date": 20, "reverse_shipment_id": 20,
            "forward_reverse_type": 18}

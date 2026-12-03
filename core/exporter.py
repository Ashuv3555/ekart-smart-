"""EXPORTER - CSV + Excel (.xlsx) generation."""
import csv
import io
import os
import time

from core import store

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


def _val(v):
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        import json
        return json.dumps(v, ensure_ascii=False)
    return v


def generic_xlsx(rows, columns=None, filename=None, sheet_title="Export",
                 title=None):
    """Kisi bhi list view ka Excel export (columns auto-detect hote hain).

    rows     : list of dict
    columns  : list of column names (None = pehli row ke keys)
    """
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    rows = list(rows or [])
    if not columns:
        cols = []
        for r in rows[:50]:
            for k in r.keys():
                if k not in cols:
                    cols.append(k)
        columns = cols or ["value"]
    columns = list(columns)

    wb = Workbook()
    ws = wb.active
    ws.title = (sheet_title or "Export")[:31]
    HDR_FILL = PatternFill("solid", fgColor="1F4E78")
    HDR_FONT = Font(color="FFFFFF", bold=True, size=10)
    TITLE = Font(bold=True, size=12)

    if title:
        ws.cell(row=1, column=1, value=str(title)).font = TITLE
        ws.append([])
    ws.append([str(c) for c in columns])
    head_row = ws.max_row
    for i, c in enumerate(columns, 1):
        ws.column_dimensions[get_column_letter(i)].width = \
            min(46, max(12, len(str(c)) + 4))
        cell = ws.cell(row=head_row, column=i)
        cell.fill = HDR_FILL
        cell.font = HDR_FONT
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    for r in rows:
        ws.append([_val(r.get(c)) for c in columns])
    ws.freeze_panes = ws.cell(row=head_row + 1, column=1)
    ws.auto_filter.ref = "A%d:%s%d" % (head_row,
                                       get_column_letter(len(columns)),
                                       ws.max_row)
    bio = io.BytesIO()
    wb.save(bio)
    return bio.getvalue(), filename or ("ekart-%s.xlsx"
                                        % time.strftime("%Y%m%d-%H%M%S"))


def generic_csv(rows, columns=None):
    """Kisi bhi list view ka CSV export."""
    rows = list(rows or [])
    if not columns:
        cols = []
        for r in rows[:50]:
            for k in r.keys():
                if k not in cols:
                    cols.append(k)
        columns = cols or ["value"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(list(columns))
    for r in rows:
        w.writerow([_val(r.get(c)) for c in columns])
    return buf.getvalue().encode("utf-8-sig")


def to_csv(rows=None):
    if rows is None:
        rows = store.all_shipments()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CSV_COLS)
    for s in rows:
        w.writerow([_val(s.get(c)) for c in CSV_COLS])
    return buf.getvalue().encode("utf-8-sig")


def to_json(rows=None, indent=2):
    """Raw JSON report - every field of every shipment, nothing dropped."""
    import json
    if rows is None:
        rows = store.all_shipments()
    payload = {
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(rows),
        "shipments": rows,
    }
    return json.dumps(payload, ensure_ascii=False, indent=indent,
                      default=str).encode("utf-8")


TXT_COLS = [
    "shipment_id", "status", "status_group", "delivery_hub", "current_hub",
    "delivery_pincode", "shipment_type", "total_price", "bag_id",
    "bag_status", "items_count", "item_names", "latest_update_time",
    "promise_date", "number_of_attempts",
]


def to_txt(rows=None):
    """Plain-text report - tab separated, one shipment per line."""
    if rows is None:
        rows = store.all_shipments()
    lines = ["\t".join(TXT_COLS)]
    for s in rows:
        cells = []
        for c in TXT_COLS:
            v = _val(s.get(c))
            cells.append(str(v).replace("\t", " ").replace("\r", " ")
                         .replace("\n", " "))
        lines.append("\t".join(cells))
    return ("\n".join(lines) + "\n").encode("utf-8")


def to_xlsx(rows=None, filename=None):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    if rows is None:
        rows = store.all_shipments()
    ov = store.overview()

    HDR_FILL = PatternFill("solid", fgColor="1F4E78")
    HDR_FONT = Font(color="FFFFFF", bold=True, size=10)
    DEL = PatternFill("solid", fgColor="C6EFCE")
    UND = PatternFill("solid", fgColor="FFEB9C")
    NF = PatternFill("solid", fgColor="FFC7CE")
    TITLE = Font(bold=True, size=13)

    wb = Workbook()
    ws = wb.active
    ws.title = "Shipments"
    ws.append(CSV_COLS)
    widths = {"shipment_id": 18, "status": 30, "status_group": 16,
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
    for i, c in enumerate(CSV_COLS, 1):
        ws.column_dimensions[get_column_letter(i)].width = widths.get(c, 15)
        cell = ws.cell(row=1, column=i)
        cell.fill = HDR_FILL
        cell.font = HDR_FONT
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    for s in rows:
        ws.append([_val(s.get(c)) for c in CSV_COLS])
        rr = ws.max_row
        if s.get("status") == "NOT_FOUND":
            fill = NF
        elif s.get("is_delivered") == "YES":
            fill = DEL
        else:
            fill = UND
        for i in range(1, len(CSV_COLS) + 1):
            ws.cell(row=rr, column=i).fill = fill
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = "A1:%s%d" % (get_column_letter(len(CSV_COLS)),
                                      ws.max_row)
    ws.row_dimensions[1].height = 30

    # Items
    ws2 = wb.create_sheet("Items")
    ihead = ["shipment_id", "status", "status_group", "item_id", "order_id",
             "item_type", "item_description", "item_price", "delivery_hub",
             "total_price"]
    ws2.append(ihead)
    for i, w in enumerate([18, 30, 16, 16, 14, 40, 44, 12, 24, 12], 1):
        ws2.column_dimensions[get_column_letter(i)].width = w
        c = ws2.cell(row=1, column=i)
        c.fill = HDR_FILL
        c.font = HDR_FONT
    for it in store.items():
        ws2.append([_val(it.get(c)) for c in ihead])
    ws2.freeze_panes = "A2"
    ws2.auto_filter.ref = "A1:%s%d" % (get_column_letter(len(ihead)),
                                       ws2.max_row)

    # Bags
    ws3 = wb.create_sheet("Bags")
    bhead = ["bag_id", "bag_status", "shipment_count", "cod", "hubs",
             "shipments"]
    ws3.append(bhead)
    for i, w in enumerate([20, 14, 14, 14, 44, 90], 1):
        ws3.column_dimensions[get_column_letter(i)].width = w
        c = ws3.cell(row=1, column=i)
        c.fill = HDR_FILL
        c.font = HDR_FONT
    for b in store.bag_rows():
        ws3.append([b["bag_id"], b["bag_status"], b["shipment_count"],
                    b["cod"], b["hubs"], b["shipments"]])
    ws3.freeze_panes = "A2"
    ws3.auto_filter.ref = "A1:%s%d" % (get_column_letter(len(bhead)),
                                       ws3.max_row)

    # Summary
    ws4 = wb.create_sheet("Summary")
    ws4.column_dimensions["A"].width = 44
    ws4.column_dimensions["B"].width = 18
    ws4.column_dimensions["C"].width = 60
    ws4["A1"] = "EKART SMART - SHIPPING SUMMARY"
    ws4["A1"].font = TITLE
    ws4["A2"] = "Source: %s" % (ov.get("source") or "-")
    ws4["A2"].font = Font(italic=True, size=9)
    r = 4
    for k, v in (("Total shipments", ov["total"]),
                 ("Delivered", ov["delivered"]),
                 ("Non-delivered", ov["non_delivered"]),
                 ("Not in TMS", ov["missing"]),
                 ("COD value (Rs)", ov["cod_total"]),
                 ("Unique bags", ov["unique_bags"]),
                 ("Items", ov["items"]),
                 ("Promise overdue", ov["promise_late"]),
                 ("Data generated", ov.get("meta_generated"))):
        ws4.cell(row=r, column=1, value=k).font = Font(bold=True)
        ws4.cell(row=r, column=2, value=v)
        r += 1
    r += 1
    ws4.cell(row=r, column=1, value="STATUS GROUP").font = TITLE
    r += 1
    for k, v in ov["groups"]:
        ws4.cell(row=r, column=1, value=k)
        ws4.cell(row=r, column=2, value=v)
        r += 1
    r += 1
    ws4.cell(row=r, column=1, value="AGEING (days in transit)").font = TITLE
    r += 1
    for k, v in ov["ageing"].items():
        ws4.cell(row=r, column=1, value=k)
        ws4.cell(row=r, column=2, value=v)
        r += 1
    r += 1
    ws4.cell(row=r, column=1, value="TOP HUBS").font = TITLE
    r += 1
    for k, v in ov["hubs"][:25]:
        ws4.cell(row=r, column=1, value=str(k)[:55])
        ws4.cell(row=r, column=2, value=v)
        r += 1

    bio = io.BytesIO()
    wb.save(bio)
    bio.seek(0)
    return bio.getvalue(), filename or ("ekart-smart-%s.xlsx"
                                        % time.strftime("%Y%m%d-%H%M%S"))

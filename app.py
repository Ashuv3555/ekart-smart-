"""EKART SMART - Flask web app.

Run locally :  python app.py
Hostinger   :  passenger_wsgi.py  (Python app / Passenger)
GitHub Pages:  static fallback (data/*.json direct read)

API:
  GET  /api/meta              - meta + overview
  GET  /api/shipments         - filter/sort/paginate
  GET  /api/shipments/<id>    - one shipment (+ PII detail if present)
  GET  /api/items             - items list
  GET  /api/bags              - bag grouping
  GET  /api/facets            - filter dropdown data
  GET  /api/export.csv        - CSV download
  GET  /api/export.xlsx       - Excel download
  GET  /api/status            - relay / laptop health
  POST /api/refresh           - bulk search (multi-track) via relay
"""
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from flask import (Flask, Response, jsonify, render_template, request,
                   send_file)

from core import exporter, store, tms

app = Flask(__name__, template_folder="templates", static_folder="static")
app.config["JSON_SORT_KEYS"] = False
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024


# ── pages ──────────────────────────────────────────────────────────────
@app.route("/")
def index():
    store.load()
    return render_template("index.html")


@app.route("/shipment/<sid>")
def shipment_page(sid):
    store.load()
    return render_template("index.html", focus=sid)


@app.route("/health")
def health():
    return jsonify({"ok": True, "shipments": len(store.all_shipments())})


# ── api ────────────────────────────────────────────────────────────────
@app.route("/api/meta")
def api_meta():
    store.load()
    return jsonify({"overview": store.overview(), "meta": store.meta(),
                    "facets": store.facets(),
                    "has_detail": store.has_detail()})


@app.route("/api/shipments")
def api_shipments():
    store.load()
    a = request.args
    r = store.query(
        q=a.get("q"), status=a.getlist("status"), group=a.getlist("group"),
        hub=a.getlist("hub"), tier=a.getlist("tier"),
        stype=a.getlist("type"), delivered=a.get("delivered"),
        promise=a.get("promise"), bag=a.getlist("bag"),
        attempts=a.get("attempts"), days=a.get("days"),
        from_date=a.get("from"), to_date=a.get("to"),
        sort=a.get("sort", "shipment_id"), order=a.get("order", "asc"),
        page=a.get("page", 1), per_page=a.get("per_page", 50))
    return jsonify(r)


@app.route("/api/shipments/<sid>")
def api_shipment(sid):
    store.load()
    s = store.get(sid)
    if not s:
        return jsonify({"error": "not found", "shipment_id": sid}), 404
    d = store.detail(sid)
    out = {"shipment": s}
    if d:
        out["detail"] = d
        evs = d.get("events") or []
        out["timeline"] = sorted(
            [{"time": e.get("event_date_time"), "status": e.get("status"),
              "desc": e.get("event_desc"), "loc": e.get("location"),
              "loc_name": e.get("location_display_name"),
              "notes": e.get("cs_notes")} for e in evs],
            key=lambda x: str(x.get("time") or ""), reverse=True)
    return jsonify(out)


@app.route("/api/items")
def api_items():
    store.load()
    rows = store.items()
    q = (request.args.get("q") or "").strip().lower()
    if q:
        rows = [i for i in rows
                if q in " ".join(str(i.get(k) or "") for k in
                                 ("shipment_id", "item_type",
                                  "item_description", "order_id",
                                  "delivery_hub")).lower()]
    return jsonify({"total": len(rows), "items": rows})


@app.route("/api/bags")
def api_bags():
    store.load()
    rows, index = store.bag_dataset()
    q = (request.args.get("q") or "").strip().lower()
    if q:
        rows = [b for b in rows
                if q in (str(b.get("bag_tracking_id")) + " "
                         + str(b.get("source_hub_name")) + " "
                         + str(b.get("destination_hub_name")) + " "
                         + str(b.get("current_hub_name"))).lower()]
    return jsonify({"total": len(rows), "bags": rows,
                    "summary": store.bag_summary()})


@app.route("/api/bags/<bid>")
def api_bag(bid):
    store.load()
    rows, index = store.bag_dataset()
    for b in rows:
        if b.get("bag_tracking_id") == bid:
            return jsonify({"bag": b})
    return jsonify({"error": "not found", "bag_tracking_id": bid}), 404


@app.route("/api/shipment-bags/<sid>")
def api_shipment_bags(sid):
    """Kaunse bags me ye shipment hai (bulk bag search index)."""
    store.load()
    _, index = store.bag_dataset()
    return jsonify({"shipment_id": sid,
                    "bags": index.get(sid, []),
                    "count": len(index.get(sid, []))})


@app.route("/api/facets")
def api_facets():
    store.load()
    return jsonify(store.facets())


@app.route("/api/export.csv")
def api_export_csv():
    store.load()
    a = request.args
    rows = store.query(
        q=a.get("q"), status=a.getlist("status"), group=a.getlist("group"),
        hub=a.getlist("hub"), tier=a.getlist("tier"),
        stype=a.getlist("type"), delivered=a.get("delivered"),
        promise=a.get("promise"), bag=a.getlist("bag"),
        attempts=a.get("attempts"), days=a.get("days"),
        from_date=a.get("from"), to_date=a.get("to"),
        sort=a.get("sort", "shipment_id"), order=a.get("order", "asc"),
        page=1, per_page=500000)["rows"]
    data = exporter.to_csv(rows)
    return send_file(io.BytesIO(data), mimetype="text/csv",
                     as_attachment=True,
                     download_name="ekart-smart-shipments.csv")


@app.route("/api/export.xlsx")
def api_export_xlsx():
    store.load()
    a = request.args
    rows = store.query(
        q=a.get("q"), status=a.getlist("status"), group=a.getlist("group"),
        hub=a.getlist("hub"), tier=a.getlist("tier"),
        stype=a.getlist("type"), delivered=a.get("delivered"),
        promise=a.get("promise"), bag=a.getlist("bag"),
        attempts=a.get("attempts"), days=a.get("days"),
        from_date=a.get("from"), to_date=a.get("to"),
        sort=a.get("sort", "shipment_id"), order=a.get("order", "asc"),
        page=1, per_page=500000)["rows"]
    try:
        data, name = exporter.to_xlsx(rows)
    except ImportError:
        return jsonify({"error": "openpyxl not installed"}), 500
    return send_file(io.BytesIO(data),
                     mimetype="application/vnd.openxmlformats-officedocument"
                              ".spreadsheetml.sheet",
                     as_attachment=True, download_name=name)


@app.route("/api/status")
def api_status():
    """Relay + VPN laptop health."""
    if not tms.secret():
        return jsonify({"ok": False,
                        "error": "EKART_RELAY_SECRET env var set nahi hai"})
    st = tms.client_status()
    devices = st.get("devices") or []
    out = []
    import calendar
    for d in devices:
        age = None
        try:
            t = __import__("time").strptime(str(d.get("last_seen")),
                                            "%Y-%m-%d %H:%M:%S")
            age = round((__import__("time").time() - calendar.timegm(t)) / 60,
                        1)
        except Exception:
            pass
        out.append({"host": d.get("host"), "age_min": age,
                    "version": d.get("version"), "vpn": d.get("vpn")})
    return jsonify({"ok": bool(st.get("ok")), "devices": out,
                    "counts": st.get("counts")})


@app.route("/api/refresh", methods=["POST"])
def api_refresh():
    """Bulk search - shipment multi-track ya bag multi-track."""
    if not tms.secret():
        return jsonify({"ok": False,
                        "error": "EKART_RELAY_SECRET env var set nahi hai"}), 503
    try:
        payload = request.get_json(silent=True) or {}
    except Exception:
        payload = {}
    mode = (payload.get("mode") or "shipments").lower()
    raw = payload.get("ids") or ""
    if isinstance(raw, list):
        ids = raw
    else:
        ids = [x for x in str(raw).replace(",", "\n").replace(" ", "\n")
               .split("\n") if x.strip()]
    ids = [i.strip() for i in ids if i.strip()]

    if mode == "bags":
        ids = ids[:3000]
        if not ids:
            return jsonify({"ok": False, "error": "bag IDs chahiye"}), 400
        recs = tms.bag_multi_track(ids)
        if not recs:
            return jsonify({"ok": False,
                            "error": "relay se data nahi aaya (VPN/laptop check "
                                     "karo)"}), 502
        try:
            p, n, uniq = tms.save_bags(recs, store.DATA_DIR)
            store.reload()
        except Exception as e:
            return jsonify({"ok": False, "error": "save fail: %s" % e}), 500
        return jsonify({"ok": True, "mode": "bags", "requested": len(ids),
                        "found": len(recs), "saved": n,
                        "unique_shipments": uniq,
                        "file": os.path.basename(p)})

    ids = ids[:3000]
    if not ids:
        return jsonify({"ok": False, "error": "tracking IDs chahiye"}), 400
    recs = tms.multi_track(ids)
    if not recs:
        return jsonify({"ok": False,
                        "error": "relay se data nahi aaya (VPN/laptop check "
                                 "karo)"}), 502
    try:
        p, n = tms.save_result(recs, store.DATA_DIR)
        store.reload()
    except Exception as e:
        return jsonify({"ok": False, "error": "save fail: %s" % e}), 500
    return jsonify({"ok": True, "mode": "shipments", "requested": len(ids),
                    "found": len(recs), "saved": n,
                    "file": os.path.basename(p)})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    store.load()
    ov = store.overview()
    print("EKART SMART  ->  http://127.0.0.1:%d" % port)
    print("  shipments=%d  delivered=%d  non-delivered=%d  bags=%d"
          % (ov["total"], ov["delivered"], ov["non_delivered"],
             ov["unique_bags"]))
    print("  data dir: %s" % store.DATA_DIR)
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)

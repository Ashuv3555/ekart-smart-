"""Focused end-to-end regression for Bags Creator -> shipments.

This test uses the real Bulk Bags queue, real TMS response parsers and the
real SQLite ingest path. Only the network transport is replaced.

Proof chain:
  Bags Creator -> Bulk Bags -> TMS bag/multi-track -> shipment_ids ->
  TMS shipment/multi-track -> ingest.merge_shipments -> shipments table
"""
import io
import json
import os
import shutil
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

TMP = tempfile.mkdtemp(prefix="ekart_bags_creator_flow_")
DATA = os.path.join(TMP, "data")
PRIVATE = os.path.join(TMP, "private")
os.environ["EKART_DATA_DIR"] = DATA
os.environ["EKART_PRIVATE_DIR"] = PRIVATE
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_RELAY_SECRET"] = "bags-flow-test-secret"

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

PASS = 0
FAIL = 0


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS  %s" % name)
    else:
        FAIL += 1
        print("  FAIL  %s  %s" % (name, extra))


def main():
    os.makedirs(DATA, exist_ok=True)
    os.makedirs(PRIVATE, exist_ok=True)
    with io.open(os.path.join(DATA, "bags.json"), "w",
                 encoding="utf-8") as f:
        json.dump({"generated": "test", "count": 0,
                   "unique_shipments": 0, "bags": [], "index": {}}, f)

    from core import bagscreator, bulkbags, ingest, sq, store, tms

    bag_id = "EDELTEST-2180105"
    shipment_ids = ["FLOWTRK0000001", "FLOWTRK0000002"]
    shipment_calls = []

    def fake_api(method, path, body=None, **kwargs):
        text = "{}"
        if "/bag/multi-track" in path:
            # Alternate TMS shape: ``shipments`` contains objects rather
            # than a plain ``shipment_ids`` list.
            text = json.dumps({"results": [{"data": [{
                "bag_tracking_id": bag_id,
                "bag_status": "In_Transit",
                "shipments": [
                    {"shipment_id": shipment_ids[0]},
                    {"tracking_id": shipment_ids[1]},
                ],
            }]}]})
        elif "/shipment/multi-track" in path:
            requested = list(body or [])
            shipment_calls.extend(requested)
            text = json.dumps({"shipments": [{
                "shipment_id": sid,
                "status": "InTransit",
                "delivery_hub": "TESTHUB",
                "delivery_pincode": "110001",
                "total_price": 100,
            } for sid in requested]})
        return {"status_code": 200, "text": text, "error": ""}

    saved = {
        "api": tms._api,
        "secret": tms.secret,
        "worker": tms.worker_online,
        "hold": tms.hold_priority,
        "release": tms.release_priority,
    }
    tms._api = fake_api
    tms.secret = lambda *a, **k: "mocksecret"
    tms.worker_online = lambda *a, **k: {"ok": True, "vpn": "VPN ON (mock)"}
    tms.hold_priority = lambda *a, **k: True
    tms.release_priority = lambda *a, **k: True

    try:
        # Make Bags Creator read exactly one sheet bag ID. The sheet
        # transport is the only part not exercised here.
        def fake_refresh(timeout=25):
            st = bagscreator.state()
            st.update({"ids": [bag_id], "sheet_total": 1,
                       "sheet_cells": 1, "sheet_rows": 1,
                       "hubs": [{"hub": "EDELTEST", "ids": [bag_id],
                                 "total": 1}], "sheet_error": ""})
            bagscreator.save_state(st)
            return {"ok": True, "total": 1, "cells": 1, "rows": 1}

        bagscreator._refresh_now = fake_refresh

        started = bagscreator.start(with_shipments=True, with_detail=False)
        ok("Bags Creator starts the Bulk Bags job", started.get("started"),
           started)

        state = {}
        for _ in range(120):
            state = bulkbags.status()
            if state.get("status") in ("done", "paused", "error"):
                break
            time.sleep(0.25)

        print("    state=%s phase=%s ship_total=%s ship_found=%s" %
              (state.get("status"), state.get("phase"),
               state.get("ship_total"), state.get("ship_found")))
        ok("Bags Creator job completes", state.get("status") == "done", state)
        ok("Shipment phase is entered", state.get("ship_total") == 2, state)

        queued_ids = set(bulkbags._read_lines(bulkbags.SHIPMENTS_FILE))
        ok("Both bag-linked tracking IDs reach the shipment queue",
           queued_ids == set(shipment_ids), sorted(queued_ids))

        called = set(shipment_calls)
        ok("Both tracking IDs are searched by shipment/multi-track",
           called == set(shipment_ids), sorted(called))

        rows = set(sq.shipment_ids_in_ci(shipment_ids))
        ok("Fetched tracking IDs become actual shipment rows",
           rows == set(shipment_ids), sorted(rows))

        bags, _idx = store.bag_dataset()
        bag = next((b for b in bags
                    if b.get("bag_tracking_id") == bag_id), None)
        ok("Bag metadata stores canonical shipment_ids",
           bool(bag) and set(bag.get("shipment_ids") or []) ==
           set(shipment_ids), bag)

        # A later partial bag response must not erase the known mapping.
        ingest.merge_bags({bag_id: {"bag_tracking_id": bag_id,
                                    "shipment_ids": []}}, DATA)
        store.clear_cache()
        bags, _idx = store.bag_dataset()
        bag = next((b for b in bags
                    if b.get("bag_tracking_id") == bag_id), None)
        ok("Partial bag response preserves old shipment mapping",
           bool(bag) and set(bag.get("shipment_ids") or []) ==
           set(shipment_ids), bag)

        # A merge failure must leave the chunk pending; it must never be
        # marked done in the queue or the done ledger.
        fail_ship = "FLOWMERGEFAIL0001"
        fail_ship_file = os.path.join(PRIVATE, "merge_fail_shipments.txt")
        fail_done_file = os.path.join(PRIVATE, "merge_fail_done.txt")
        with io.open(fail_ship_file, "w", encoding="utf-8") as f:
            f.write(fail_ship + "\n")
        with io.open(fail_done_file, "w", encoding="utf-8") as f:
            f.write("")
        saved_files = (bulkbags.SHIPMENTS_FILE, bulkbags.SHIPMENTS_DONE_FILE)
        saved_merge = bulkbags.ingest.merge_shipments

        def failing_merge(records, data_dir):
            raise RuntimeError("simulated shipment store failure")

        bulkbags.SHIPMENTS_FILE = fail_ship_file
        bulkbags.SHIPMENTS_DONE_FILE = fail_done_file
        bulkbags.ingest.merge_shipments = failing_merge
        try:
            fail_state = {"phase": "follow", "ship_total": 0,
                          "ship_done": 0, "ship_found": 0,
                          "ship_missing": 0, "ship_queue": []}
            bulkbags._phase_shipments(fail_state, None)
            chunks = fail_state.get("ship_queue") or []
            ok("Shipment merge failure pauses the job",
               fail_state.get("status") == "paused", fail_state)
            ok("Shipment merge failure leaves chunk pending",
               bool(chunks) and all(c.get("state") == "pending"
                                    for c in chunks), chunks)
            ok("Shipment merge failure does not advance done ledger",
               fail_ship not in bulkbags._read_lines(fail_done_file),
               bulkbags._read_lines(fail_done_file))
        finally:
            bulkbags.SHIPMENTS_FILE = saved_files[0]
            bulkbags.SHIPMENTS_DONE_FILE = saved_files[1]
            bulkbags.ingest.merge_shipments = saved_merge
    finally:
        tms._api = saved["api"]
        tms.secret = saved["secret"]
        tms.worker_online = saved["worker"]
        tms.hold_priority = saved["hold"]
        tms.release_priority = saved["release"]
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
    print("\n----------------------------------------")
    print("PASS=%d  FAIL=%d" % (PASS, FAIL))
    print("----------------------------------------")
    sys.exit(1 if FAIL else 0)

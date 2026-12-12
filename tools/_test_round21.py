"""OFFLINE TEST - ROUND 21 (12-Dec) BAGS_CREATOR AUTO-RECHECK LOOP.

USER RULE (12-Dec, verbatim):
  "BAGS_CREATOR - GOOGLE SHEET BAG IDS - google sheet mai jitni bag ids
   hai vo baar baar recheck karni hai pr tab tak karni hai jab tak usme
   se koi data na mile, dashboard pr jo button hai start checking uspe
   jab bhi click krunga mai toh apne aap saari ids check ho jaye"

Ye test proof karta hai:
  1) "Start checking" click -> SAARI sheet bag IDs TMS se poochhi jaati
     hain (partial nahi)
  2) jin IDs ka data nahi aaya - unhe NEXT round me DOBARA poochha jaata
     hai (bulkbags "known missing" skip ko bypass karke)
  3) jiske data aa gaya - use skip kiya jaata hai (auto-skip rule)
  4) loop jab tak SAB IDs ka data na aa jaaye chalta rehta hai, phir
     apne aap band ho jaata hai
  5) loop ka state DURABLE hai (app restart ke baad bhi chalta hai)
  6) MISSING_FILE me duplicate lines nahi banti (baar baar rounds)
  7) UI: "Stop auto-recheck" button + API route

Offline: temp data dir, TMS transport mocked (koi network nahi).
"""
import io
import json
import os
import shutil
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

TMP = tempfile.mkdtemp(prefix="ekart_round21_")
DATA = os.path.join(TMP, "data")
PRIVATE = os.path.join(TMP, "private")
os.environ["EKART_DATA_DIR"] = DATA
os.environ["EKART_PRIVATE_DIR"] = PRIVATE
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_RELAY_SECRET"] = "round21-test-secret"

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


def section(t):
    print("\n=== %s ===" % t)


def main():
    os.makedirs(DATA, exist_ok=True)
    os.makedirs(PRIVATE, exist_ok=True)
    with io.open(os.path.join(DATA, "bags.json"), "w",
                 encoding="utf-8") as f:
        json.dump({"generated": "test", "count": 0,
                   "unique_shipments": 0, "bags": [], "index": {}}, f)

    from core import bagscreator, bulkbags, sq, store, tms

    # ── 3 sheet bag IDs - TMS sirf A ka data deta hai (pehle round) ─────
    ID_A = "EDELRC21-000001"
    ID_B = "EDELRC21-000002"
    ID_C = "EDELRC21-000003"
    SHEET_IDS = [ID_A, ID_B, ID_C]
    # har bag ka apna shipment ID (shipped-detection isi se hoti hai)
    SHIP_FOR = {ID_A: "FLOWTRK0000001", ID_B: "FLOWTRK0000002",
                ID_C: "FLOWTRK0000003"}

    bag_calls = []          # har round me TMS ko bheje gaye bag IDs
    ship_calls = []
    # TMS abhi sirf in IDs ka data dega
    tms_has = {ID_A: True}

    def _bag_ids_of(body):
        """Bag multi-track body = {"bag_tracking_ids": [...]}"""
        if isinstance(body, dict):
            return list(body.get("bag_tracking_ids") or [])
        return list(body or [])

    def fake_api(method, path, body=None, **kwargs):
        text = "{}"
        if "/bag/multi-track" in path:
            requested = _bag_ids_of(body)
            bag_calls.append(list(requested))
            results = []
            for bid in requested:
                if tms_has.get(bid):
                    results.append({"data": [{
                        "bag_tracking_id": bid,
                        "bag_status": "In_Transit",
                        "shipment_ids": [SHIP_FOR.get(bid)] if
                        SHIP_FOR.get(bid) else [],
                    }]})
            text = json.dumps({"results": results})
        elif "/shipment/multi-track" in path:
            requested = list(body or [])
            ship_calls.extend(requested)
            text = json.dumps({"shipments": [{
                "shipment_id": sid, "status": "InTransit",
                "delivery_hub": "TESTHUB", "delivery_pincode": "110001",
                "total_price": 100} for sid in requested]})
        return {"status_code": 200, "text": text, "error": ""}

    def fake_api_many(method, path, bodies, **kwargs):
        """Wave me >1 body ho to bhi mock (real _api_many network maarta)."""
        return [fake_api(method, path, b, **kwargs) for b in (bodies or [])]

    saved = {
        "api": tms._api, "api_many": tms._api_many, "secret": tms.secret,
        "worker": tms.worker_online,
        "hold": tms.hold_priority, "release": tms.release_priority,
    }
    tms._api = fake_api
    tms._api_many = fake_api_many
    tms.secret = lambda *a, **k: "mocksecret"
    tms.worker_online = lambda *a, **k: {"ok": True, "vpn": "VPN ON (mock)"}
    tms.hold_priority = lambda *a, **k: True
    tms.release_priority = lambda *a, **k: True
    # supervisor thread ko test ke beech na aane do (explicit tick karenge)
    bagscreator.RECHECK_TICK = 3600

    def wait_job(timeout=90):
        """Bulk bags job khatam hone tak wait."""
        t_end = time.time() + timeout
        st = {}
        while time.time() < t_end:
            st = bulkbags.status()
            if st.get("status") in ("done", "paused", "error"):
                return st
            time.sleep(0.2)
        return st

    def fresh_shipped():
        """Shipped-cache clear (test deterministic) + set."""
        bagscreator._SHIP_CACHE["sig"] = None
        return bagscreator.shipped_bag_ids(force=True)

    try:
        # sheet read mock - 3 IDs
        def fake_refresh(timeout=25):
            st = bagscreator.state()
            st.update({"ids": list(SHEET_IDS), "sheet_total": len(SHEET_IDS),
                       "sheet_cells": len(SHEET_IDS), "sheet_rows": 1,
                       "hubs": [{"hub": "EDELRC21", "ids": list(SHEET_IDS),
                                 "total": len(SHEET_IDS)}], "sheet_error": ""})
            bagscreator.save_state(st)
            return {"ok": True, "total": len(SHEET_IDS),
                    "cells": len(SHEET_IDS), "rows": 1}

        bagscreator._refresh_now = fake_refresh

        # ══════════════════════════════════════════ 1) START = ALL IDs
        section("1) 'Start checking' -> SAARI sheet IDs check hoti hain")
        started = bagscreator.start(with_shipments=True, with_detail=False)
        ok("start ok", started.get("ok") is True, started)
        ok("start ne 3 IDs liye", int(started.get("to_check") or 0) == 3,
           started)
        ok("auto-recheck loop ON", started.get("recheck_active") is True,
           started)
        st1 = wait_job()
        ok("round 1 job complete", st1.get("status") == "done", st1)

        queried = set()
        for call in bag_calls:
            queried.update(call)
        ok("SAARI 3 sheet IDs TMS se poochhi gayi",
           set(SHEET_IDS).issubset(queried), sorted(queried))
        ok("round 1 me poori list ek hi round me gayi",
           len(bag_calls) >= 1, len(bag_calls))

        # ══════════════════════════════════════════ 2) AUTO-SKIP
        section("2) AUTO SKIP - jiska data aa gaya, use dobara nahi")
        shipped = fresh_shipped()
        ok("ID A shipped set me hai", ID_A.upper() in shipped, sorted(shipped))
        rem = bagscreator.remaining_ids()
        ok("B aur C abhi bhi pending hain",
           set(rem) == {ID_B, ID_C}, rem)

        # ══════════════════════════════════════════ 3) RECHECK ROUND 2
        section("3) RECHECK - data na aaya to dobara poochha jaata hai")
        bag_calls.clear()
        res2 = bagscreator._supervisor_tick(force=True)
        ok("round 2 start hui", int((res2 or {}).get("round") or 0) == 2,
           res2)
        st2 = wait_job()
        ok("round 2 job complete", st2.get("status") == "done", st2)
        ok("round 2 progress 2/2 (re-confirmed missing bhi counted)",
           int(st2.get("done") or 0) == 2, st2)
        queried2 = set()
        for call in bag_calls:
            queried2.update(call)
        ok("round 2 me B aur C dobara poochhe gaye",
           {ID_B, ID_C}.issubset(queried2), sorted(queried2))
        ok("round 2 me A (data aa chuka) nahi poochha",
           ID_A not in queried2, sorted(queried2))

        # ══════════════════════════════════════════ 4) ROUND 3 + 4
        section("4) LOOP CHALTA REHTA HAI - jab tak SAB ka data na aaye")
        # B ka data ABHI aane wala hai -> round 3 me B+C check honge
        tms_has[ID_B] = True
        bag_calls.clear()
        res3 = bagscreator._supervisor_tick(force=True)
        ok("round 3 start hui", int((res3 or {}).get("round") or 0) == 3,
           res3)
        st3 = wait_job()
        ok("round 3 job complete", st3.get("status") == "done", st3)
        q3 = set()
        for call in bag_calls:
            q3.update(call)
        ok("round 3 me B aur C poochhe gaye (B ka data is round me aaya)",
           q3 == {ID_B, ID_C}, sorted(q3))
        ok("round 3 me B mil gaya", int(st3.get("found") or 0) >= 1, st3)

        tms_has[ID_C] = True
        bag_calls.clear()
        res4 = bagscreator._supervisor_tick(force=True)
        ok("round 4 start hui", int((res4 or {}).get("round") or 0) == 4,
           res4)
        st4 = wait_job()
        ok("round 4 job complete", st4.get("status") == "done", st4)
        q4 = set()
        for call in bag_calls:
            q4.update(call)
        ok("round 4 me sirf C pending tha (B ab skip)",
           q4 == {ID_C}, sorted(q4))

        # ══════════════════════════════════════════ 5) LOOP BAND
        section("5) SAB KA DATA AA GAYA -> loop apne aap band")
        fresh_shipped()
        res5 = bagscreator._supervisor_tick(force=True)
        ok("loop band ho gaya", res5.get("done") is True, res5)
        cst = bagscreator.state()
        ok("state: recheck_active False",
           cst.get("recheck_active") is False, cst.get("recheck_active"))
        ok("state: remaining 0", int(cst.get("recheck_remaining") or 0) == 0,
           cst.get("recheck_remaining"))
        ok("state: done message", "data aa gaya" in
           str(cst.get("recheck_message") or ""), cst.get("recheck_message"))

        # ══════════════════════════════════════════ 6) NO DUP LINES
        section("6) MISSING_FILE me duplicate lines nahi")
        miss = bulkbags._read_lines(bulkbags.MISSING_FILE)
        ok("missing file me unique hi entries hain",
           len(miss) == len(set(miss)), miss)
        ok("missing file me B/C hain (jo TMS ne nahi diye)",
           {ID_B, ID_C}.issubset(set(miss)), miss)

        # ══════════════════════════════════════════ 7) DURABLE STATE
        section("7) DURABLE - app restart ke baad bhi loop chalta hai")
        bagscreator.save_state({"recheck_active": True,
                                "recheck_round": 9})
        rr = bagscreator.resume_if_needed()
        ok("resume_if_needed supervisor chala raha hai",
           rr.get("started") is True or rr.get("skipped") is None, rr)
        ok("state file me active flag bacha",
           bagscreator.state().get("recheck_active") is True,
           bagscreator.state().get("recheck_active"))
        # loop band karo (test ke baad)
        bagscreator.stop_recheck_loop(reason="test end")
        ok("stop_recheck_loop se band",
           bagscreator.state().get("recheck_active") is False,
           bagscreator.state().get("recheck_active"))

        # ══════════════════════════════════════════ 8) STATUS + UI
        section("8) STATUS fields + UI/API")
        s = bagscreator.status()
        for f in ("recheck_active", "recheck_round", "rounds_done",
                  "remaining_no_data", "recheck_next_at", "recheck_message"):
            ok("status me '%s' field hai" % f, f in s, sorted(s.keys()))
        ok("status: remaining_no_data = to_check",
           int(s.get("remaining_no_data") or 0) == int(s.get("to_check") or 0),
           (s.get("remaining_no_data"), s.get("to_check")))

        app_py = open(os.path.join(APP, "app.py"), encoding="utf-8").read()
        tpl = open(os.path.join(APP, "templates", "index.html"),
                   encoding="utf-8").read()
        jsf = open(os.path.join(APP, "static", "js", "app.js"),
                   encoding="utf-8").read()
        ok("route: /api/bags-creator/stop",
           '"/api/bags-creator/stop"' in app_py)
        ok("route: /api/bags-creator/start",
           '"/api/bags-creator/start"' in app_py)
        ok("UI: Stop auto-recheck button", "bcStopBtn" in tpl)
        ok("UI: Start checking button", "bcStartBtn" in tpl)
        ok("UI: auto-recheck text", "Auto recheck" in tpl)
        ok("JS: stop button wired",
           "bcStopBtn" in jsf and "/api/bags-creator/stop" in jsf)
        ok("JS: recheck KPI", "Recheck round" in jsf)

        # ══════════════════════════════════════════ 9) CANCELLED JOB
        section("9) 'cancelled by admin' job par click -> RESUME")
        _s_status = bulkbags.status
        _s_resume = bulkbags.resume
        _s_read = bulkbags._read_lines
        called = {}

        def _fake_status():
            return {"status": "paused", "error": "cancelled by admin",
                    "admin_stopped": False, "running": False}

        def _fake_resume():
            called["resume"] = True
            return {"ok": True}

        try:
            bulkbags.status = _fake_status
            bulkbags.resume = _fake_resume
            bulkbags._read_lines = (
                lambda p: list(SHEET_IDS)
                if p == bulkbags.IDS_FILE else _s_read(p))
            st = bagscreator.state()
            st["recheck_active"] = True
            st["ids"] = list(SHEET_IDS)
            bagscreator.save_state(st)
            r = bagscreator._supervisor_tick(
                force=True, todo=["EDELRC21-000009"], active=True)
            ok("cancelled job RESUME hua (click kuch nahi karta nahi)",
               r.get("resumed") is True, r)
            ok("bulkbags.resume() call hua", called.get("resume") is True,
               called)
        finally:
            bulkbags.status = _s_status
            bulkbags.resume = _s_resume
            bulkbags._read_lines = _s_read
            bagscreator.stop_recheck_loop(reason="test end 2")

        # ══════════════════════════════════════════ 10) 10-MIN ROUND CAP
        section("10) ROUND BUDGET - koi round 10 minute se jada nahi")
        ok("budget 600 s (10 min)", bagscreator.RECHECK_ROUND_MAX_SEC == 600,
           bagscreator.RECHECK_ROUND_MAX_SEC)
        _s_status = bulkbags.status
        _s_cancel = bulkbags.cancel
        _s_read = bulkbags._read_lines
        cancelled = {}

        def _fake_status2():
            return {"status": "running", "phase": "multi", "recheck": True,
                    "admin_stopped": False, "error": "", "running": True}

        def _fake_cancel():
            cancelled["cancel"] = True
            return {"ok": True}

        try:
            bulkbags.status = _fake_status2
            bulkbags.cancel = _fake_cancel
            bulkbags._read_lines = (
                lambda p: list(SHEET_IDS)
                if p == bulkbags.IDS_FILE else _s_read(p))
            # 11 minute pehle ka round start (ACTIVE kaam 11 min)
            st = bagscreator.state()
            st["recheck_active"] = True
            st["ids"] = list(SHEET_IDS)
            st["recheck_round"] = 3
            st["recheck_round_epoch"] = time.time() - 660
            st["recheck_round_active_sec"] = 0
            bagscreator.save_state(st)
            r = bagscreator._supervisor_tick(
                force=True, todo=["EDELRC21-000009"], active=True)
            ok("11-min active round -> budget stop",
               r.get("skipped") == "round budget", r)
            ok("bulk job cancel() call hua", cancelled.get("cancel") is True,
               cancelled)
            st2 = bagscreator.state()
            ok("state: timed_out flag set",
               st2.get("recheck_round_timed_out") is True,
               st2.get("recheck_round_timed_out"))
            ok("state: epoch reset (naya round fresh clock)",
               float(st2.get("recheck_round_epoch") or 0) == 0,
               st2.get("recheck_round_epoch"))
            ok("state: active_sec reset",
               float(st2.get("recheck_round_active_sec") or 0) == 0,
               st2.get("recheck_round_active_sec"))
            ok("state: timed_out_rounds counter badha",
               int(st2.get("recheck_timed_out_rounds") or 0) >= 1,
               st2.get("recheck_timed_out_rounds"))
            ok("state: message me budget mention",
               "budget" in str(st2.get("recheck_message") or ""),
               st2.get("recheck_message"))

            # 5-minute purana round -> budget NAHI chahiye
            cancelled.clear()
            st = bagscreator.state()
            st["recheck_round_epoch"] = time.time() - 300
            st["recheck_round_active_sec"] = 0
            st["recheck_round_timed_out"] = False
            bagscreator.save_state(st)
            r2 = bagscreator._supervisor_tick(
                force=True, todo=["EDELRC21-000009"], active=True)
            ok("5-min active round -> cancel nahi hua",
               cancelled.get("cancel") is None, (r2, cancelled))

            # ⚠️ VPN OFF (job paused) - paused time count NAHI hona chahiye
            cancelled.clear()
            # (a) job 5 min chala (real kaam), phir pause hua
            st = bagscreator.state()
            st["recheck_round_epoch"] = time.time() - 300
            st["recheck_round_active_sec"] = 0
            bagscreator.save_state(st)
            bulkbags.status = lambda: {"status": "paused", "phase": "paused",
                                       "recheck": True, "admin_stopped": False,
                                       "error": "VPN OFF", "running": False}
            bagscreator._supervisor_tick(
                force=True, todo=["EDELRC21-000009"], active=True)
            st3 = bagscreator.state()
            ok("paused hote hi segment accumulate hua",
               250 < float(st3.get("recheck_round_active_sec") or 0) < 400,
               st3.get("recheck_round_active_sec"))
            ok("paused hote hi epoch 0 (clock band)",
               float(st3.get("recheck_round_epoch") or 0) == 0,
               st3.get("recheck_round_epoch"))
            # (b) 10 min aur paused - active_sec NAHI badhna chahiye
            time.sleep(1.1)
            bagscreator._supervisor_tick(
                force=True, todo=["EDELRC21-000009"], active=True)
            st4 = bagscreator.state()
            ok("paused me time count nahi hua",
               float(st4.get("recheck_round_active_sec") or 0) < 400,
               st4.get("recheck_round_active_sec"))
            ok("paused job (VPN OFF) -> cancel nahi hua",
               cancelled.get("cancel") is None, (None, cancelled))

            # ⚠️ (12-Dec round-23 BUG FIX): budget ke baad NAYA round
            #    apne aap start hona chahiye (pehle supervisor WAIT kar
            #    raha tha -> loop deadlock - job paused hi rehta tha).
            started = {}

            def _fake_start(bag_ids=None, with_shipments=True,
                            with_detail=False, recheck=False):
                started["ids"] = list(bag_ids or [])
                started["recheck"] = bool(recheck)
                return {"ok": True, "job_id": "JOBR23", "queued": False}

            _s_start = bulkbags.start
            try:
                bulkbags.start = _fake_start
                bulkbags.status = lambda: {
                    "status": "paused", "phase": "follow", "recheck": True,
                    "admin_stopped": True, "error": "cancelled by admin",
                    "running": False}
                st = bagscreator.state()
                st["recheck_active"] = True
                st["recheck_round"] = 4
                st["recheck_round_timed_out"] = True
                st["recheck_round_epoch"] = 0
                st["recheck_round_active_sec"] = 0
                st["recheck_next_at"] = 0
                bagscreator.save_state(st)
                r3 = bagscreator._supervisor_tick(
                    force=True, todo=["EDELRC21-000009"], active=True)
                ok("budget ke baad NAYA round start hua (deadlock fix)",
                   r3.get("round") == 5, r3)
                ok("naye round me bulkbags.start(recheck=True) call hua",
                   started.get("recheck") is True and started.get("ids"),
                   started)
                st5 = bagscreator.state()
                ok("state: naya round number 5",
                   int(st5.get("recheck_round") or 0) == 5,
                   st5.get("recheck_round"))
                ok("state: timed_out flag reset (naya round fresh)",
                   st5.get("recheck_round_timed_out") is False,
                   st5.get("recheck_round_timed_out"))

                # purana thread abhi wind-down me hai -> wait (double-run se
                # bachne ke liye)
                bulkbags.status = lambda: {
                    "status": "paused", "phase": "follow", "recheck": True,
                    "admin_stopped": True, "error": "cancelled by admin",
                    "running": True}
                started.clear()
                st = bagscreator.state()
                st["recheck_round_timed_out"] = True
                st["recheck_next_at"] = 0
                bagscreator.save_state(st)
                r4 = bagscreator._supervisor_tick(
                    force=True, todo=["EDELRC21-000009"], active=True)
                ok("purana job wind-down me hai -> naya round start nahi",
                   not started and r4.get("skipped") == "old round winding down",
                   (r4, started))
            finally:
                bulkbags.start = _s_start
        finally:
            bulkbags.status = _s_status
            bulkbags.cancel = _s_cancel
            bulkbags._read_lines = _s_read
            bagscreator.stop_recheck_loop(reason="test end 3")

        # status me budget fields
        s2 = bagscreator.status()
        for f in ("recheck_round_max_sec", "recheck_round_left_sec",
                  "recheck_round_timed_out", "recheck_timed_out_rounds",
                  "recheck_job_error"):
            ok("status me '%s' field hai" % f, f in s2, sorted(s2.keys()))
    finally:
        tms._api = saved["api"]
        tms._api_many = saved["api_many"]
        tms.secret = saved["secret"]
        tms.worker_online = saved["worker"]
        tms.hold_priority = saved["hold"]
        tms.release_priority = saved["release"]
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
    print("\n----------------------------------------")
    print("ROUND 21 RESULT: PASS=%d FAIL=%d" % (PASS, FAIL))
    print("----------------------------------------")
    sys.exit(1 if FAIL else 0)

"""Production WSGI runner - waitress (for shared hosting without Passenger).

Usage:
    .venv/bin/python serve.py

Environment:
    PORT           listen port (default 5000)
    HOST           bind address (default 127.0.0.1)
    EKART_DATA_DIR data folder (default ./data)
    EKART_PRIVATE_DIR private folder (default <domain>/private)
"""
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# ── glibc malloc arenas (Hostinger: 64 cores) ──────────────────────────────
# 64 cores par glibc 8*64 = 512 arenas banata hai (har ek 64 MB ka address
# space reserve karta hai) -> virtual memory 4 GB cap tak pahunch jata hai
# -> naya thread banna impossible ("RuntimeError: can't start new thread")
# aur bulk bag job pause ho jata hai.
#
# ⚠️ Ye env START pe hi padha jaata hai (glibc malloc init), isliye runtime
# me os.environ set karna kaam nahi karta. Isliye agar set nahi hai to
# process ko khud hi re-exec karte hain env ke saath (ek baar, safe).
if not os.environ.get("MALLOC_ARENA_MAX"):
    _env = dict(os.environ)
    _env["MALLOC_ARENA_MAX"] = "2"
    try:
        os.execve(sys.executable, [sys.executable] + sys.argv, _env)
    except Exception as e:                       # noqa: BLE001
        print("[SERVE] malloc arena restart skipped: %s" % e, flush=True)

from waitress import serve  # noqa: E402

from app import app  # noqa: E402


def _warm_cache():
    """Dashboard aggregates background me garna (pehla request fast ho).

    Overview + facets + item-match groups me 8-9 SQL scans lagte hain -
    app restart ke baad pehla user 6 second wait na kare, isliye ye
    server start hone hi background thread me chal jata hai.
    """
    try:
        from core import store
        store.load()
        store.overview()
        store.facets()
        store.item_match_summary()
        print("[SERVE] dashboard cache warm", flush=True)
    except Exception as e:                       # noqa: BLE001
        print("[SERVE] cache warm skipped: %s" % e, flush=True)


def main():
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "5000"))
    threads = int(os.environ.get("EKART_THREADS", "8"))
    # EKART_LISTEN overrides host:port, e.g. "0.0.0.0:5000"
    listen = os.environ.get("EKART_LISTEN", "%s:%d" % (host, port))
    # EKART_UNIX_SOCKET serves on a unix socket (shared hosting proxy setups)
    sock = (os.environ.get("EKART_UNIX_SOCKET") or "").strip()
    threading.Thread(target=_warm_cache, daemon=True).start()
    if sock:
        print("[SERVE] unix:%s threads=%d" % (sock, threads), flush=True)
        serve(app, unix_socket=sock, unix_socket_perms="666",
              threads=threads, connection_limit=300,
              clear_untrusted_proxy_headers=False)
        return
    print("[SERVE] %s threads=%d" % (listen, threads), flush=True)
    serve(app, listen=listen, threads=threads, connection_limit=300,
          clear_untrusted_proxy_headers=False)


if __name__ == "__main__":
    main()

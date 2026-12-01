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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from waitress import serve  # noqa: E402

from app import app  # noqa: E402


def main():
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "5000"))
    threads = int(os.environ.get("EKART_THREADS", "8"))
    # EKART_LISTEN overrides host:port, e.g. "0.0.0.0:5000"
    listen = os.environ.get("EKART_LISTEN", "%s:%d" % (host, port))
    # EKART_UNIX_SOCKET serves on a unix socket (shared hosting proxy setups)
    sock = (os.environ.get("EKART_UNIX_SOCKET") or "").strip()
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

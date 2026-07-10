"""`jobpilot start` — serve the dashboard on the first free port and open a browser."""

from __future__ import annotations

import socket
import threading
import webbrowser

import uvicorn

HOST = "127.0.0.1"  # never 0.0.0.0 (§14.6)
DEFAULT_PORT = 8765
PORT_SCAN_RANGE = 20


def find_free_port(preferred: int = DEFAULT_PORT, tries: int = PORT_SCAN_RANGE) -> int:
    for port in range(preferred, preferred + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((HOST, port))
                return port
            except OSError:
                continue
    raise RuntimeError(f"no free port in {preferred}..{preferred + tries - 1}")


def serve(port: int | None = None, open_browser: bool = True, scheduler: bool = True) -> None:
    from jobpilot.dashboard.app import create_app

    port = port or find_free_port()
    url = f"http://{HOST}:{port}"
    app = create_app()

    if scheduler:
        _start_scheduler(app)

    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    print(f"JobPilot dashboard → {url}   (Ctrl+C to stop)")
    uvicorn.run(app, host=HOST, port=port, log_level="warning")


def _start_scheduler(app) -> None:
    """Periodic ingest + score every 6 hours (§6)."""
    from apscheduler.schedulers.background import BackgroundScheduler

    def refresh() -> None:
        from jobpilot import db
        from jobpilot.config import load_sources
        from jobpilot.ingest import get_ingesters
        from jobpilot.score import pipeline

        conn = db.init()
        try:
            for ingester in get_ingesters(load_sources()).values():
                try:
                    ingester.ingest(conn)
                finally:
                    ingester.close()
            pipeline.run(conn, limit=200, fetch_jds=False)
        finally:
            conn.close()

    scheduler = BackgroundScheduler(daemon=True)
    scheduler.add_job(refresh, "interval", hours=6, id="refresh")
    scheduler.start()
    app.state.scheduler = scheduler

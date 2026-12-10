"""The order API and operations dashboard, on their own (no voice packages needed).

    .venv/bin/python -m api.server              # the real outcome store; open http://localhost:8000
    .venv/bin/python -m api.server --demo       # a sample day of calls (api.demo_data), in a temp folder

The voice server (agent.voice.server) serves the same API and dashboard next to the call page,
reading the store its calls write to.
"""

from __future__ import annotations

import argparse
import tempfile
from pathlib import Path
from typing import Callable

from fastapi import FastAPI
from fastapi.responses import FileResponse, RedirectResponse

from agent.data_loader import DataStore, get_store
from agent.outcomes import OutcomeStore
from api.routes import build_router

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def mount(app: FastAPI, outcomes: Callable[[], OutcomeStore], store: Callable[[], DataStore] = get_store,
          live: dict | None = None, source: str = "real", voice: bool = False) -> None:
    """Add the API (/api/...) and the dashboard page (/dashboard) to an app."""
    app.include_router(build_router(outcomes, store, live, source=source, voice=voice))

    @app.get("/dashboard", include_in_schema=False)
    def dashboard():
        return FileResponse(WEB_DIR / "dashboard.html")


def create_app(outcomes: OutcomeStore, source: str = "real") -> FastAPI:
    app = FastAPI(title="Marico telecalling agent: order API and operations dashboard")
    mount(app, lambda: outcomes, source=source)

    @app.get("/", include_in_schema=False)
    def home():
        return RedirectResponse("/dashboard")

    return app


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--demo", action="store_true", help="show a sample day of calls instead of the real store")
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()
    if args.demo:
        from api.demo_data import make_demo_day
        tmp = Path(tempfile.mkdtemp(prefix="marico-demo-"))
        outcomes = OutcomeStore(tmp / "demo.db", tmp / "outputs")
        counts = make_demo_day(outcomes)
        print(f"Demo data: {counts['calls']} calls, {counts['orders']} orders in {tmp}")
    else:
        outcomes = OutcomeStore()
    import uvicorn
    print(f"Dashboard: http://{args.host}:{args.port}/dashboard   API docs: http://{args.host}:{args.port}/docs")
    uvicorn.run(create_app(outcomes, "demo" if args.demo else "real"), host=args.host, port=args.port)


if __name__ == "__main__":
    main()

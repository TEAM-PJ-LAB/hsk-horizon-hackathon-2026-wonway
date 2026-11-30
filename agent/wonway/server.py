"""HTTP API and dashboard for a WonWay runtime."""

from __future__ import annotations

import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from .ports import DeskError
from .runtime import Runtime, receipt_dict

STATIC = Path(__file__).parent / "static"


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=500)


class InvoiceIn(BaseModel):
    usd_amount: float = Field(gt=0, le=1_000_000)
    description: str = Field(default="", max_length=200)


class RateIn(BaseModel):
    krw_per_usd: float = Field(gt=100, lt=10_000)


def create_app(runtime: Runtime, autostart: bool = True) -> FastAPI:
    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(runtime.agent.config.tick_interval_s):
            try:
                runtime.tick()
            except Exception as exc:  # keep the loop alive; the failure is visible in the journal
                runtime.agent.journal.record(runtime.clock(), "error", action="loop", reason=str(exc))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        worker = threading.Thread(target=loop, daemon=True) if autostart else None
        if worker:
            worker.start()
        yield
        stop.set()

    app = FastAPI(title="WonWay", version="0.1.0", lifespan=lifespan)

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return (STATIC / "index.html").read_text(encoding="utf-8")

    @app.get("/api/state")
    def state() -> dict:
        return runtime.state()

    @app.post("/api/tick")
    def tick() -> dict:
        return runtime.tick()

    @app.post("/api/chat")
    def chat(body: ChatIn) -> dict:
        with runtime.lock:
            result = runtime.chat.handle(body.message)
        return {"intent": result.intent, "reply": result.reply, "changes": result.changes, "ok": result.ok}

    @app.post("/api/invoice")
    def invoice(body: InvoiceIn) -> dict:
        try:
            return receipt_dict(runtime.new_invoice(body.usd_amount, body.description))
        except DeskError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/rate")
    def rate(body: RateIn) -> dict:
        try:
            runtime.set_rate(body.krw_per_usd)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"krw_per_usd": body.krw_per_usd}

    return app

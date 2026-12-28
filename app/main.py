import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import AwareDatetime
from pydantic_core import to_json

from . import alerts, devices, ingestion, telemetry, triage
from .db import create_pool


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.pool = create_pool(os.environ["DATABASE_URL"])
    yield
    app.state.pool.close()


app = FastAPI(title="Bus fleet telemetry", lifespan=lifespan)
app.state.clock = lambda: datetime.now(timezone.utc)  # tests replace this
app.state.offline_after = timedelta(seconds=int(os.environ.get("OFFLINE_AFTER_SECONDS", "300")))


def json_response(data) -> Response:
    """Like the default response, but writes UTC times with a Z, as in the brief."""
    return Response(to_json(data), media_type="application/json")


def process(body: bytes) -> JSONResponse:
    received_at = app.state.clock()
    try:
        message = ingestion.parse(body)
    except ingestion.Rejected as rejection:
        with app.state.pool.connection() as conn:
            ingestion.record_rejection(conn, body, rejection.reason, received_at)
        return JSONResponse({"error": rejection.reason}, rejection.status_code)
    with app.state.pool.connection() as conn:  # one transaction, committed on exit
        result = ingestion.store(conn, message, received_at)
    return JSONResponse({"result": result})


@app.post("/ingest")
async def ingest(request: Request):
    # The raw body is read here so that bad messages reach our own code and get counted.
    return await run_in_threadpool(process, await request.body())


@app.get("/devices")
def get_devices():
    with app.state.pool.connection() as conn:
        return json_response(devices.list_devices(conn, app.state.clock(), app.state.offline_after))


@app.get("/devices/{device_id}/telemetry")
def get_telemetry(
    device_id: str,
    start: AwareDatetime = Query(alias="from"),
    end: AwareDatetime = Query(alias="to"),
):
    if "\x00" in device_id:  # Postgres text cannot hold NUL
        raise HTTPException(404, "unknown device")
    if start > end:
        raise HTTPException(400, "'from' must not be after 'to'")
    with app.state.pool.connection() as conn:
        readings = telemetry.history(conn, device_id, start, end)
    if readings is None:
        raise HTTPException(404, "unknown device")
    return json_response(readings)


@app.get("/devices/{device_id}/triage")
def get_triage(device_id: str):
    if "\x00" in device_id:
        raise HTTPException(404, "unknown device")
    with app.state.pool.connection() as conn:
        return json_response(triage.diagnose(conn, device_id, app.state.clock()))


@app.get("/alerts")
def get_alerts(status: Literal["open", "closed"] | None = None):
    with app.state.pool.connection() as conn:
        return json_response(alerts.list_alerts(conn, status))


@app.get("/stats")
def get_stats():
    with app.state.pool.connection() as conn:
        counts = {row["name"]: row["value"] for row in conn.execute("SELECT * FROM counters")}
        rejected = conn.execute("SELECT count(*) AS n FROM rejected_messages").fetchone()["n"]
    return {
        "rejected": rejected,
        "duplicate": counts.get("duplicate", 0),
        "out_of_order": counts.get("out_of_order", 0),
        "clock_invalid": counts.get("clock_invalid", 0),
    }


@app.get("/dashboard", include_in_schema=False)
def dashboard():
    return FileResponse(Path(__file__).with_name("static") / "dashboard.html")


@app.get("/health")
def health():
    with app.state.pool.connection() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}

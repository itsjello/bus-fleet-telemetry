"""Validation, deduplication and storage of one message."""

import json
from datetime import datetime, timedelta

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, field_validator

from . import alerts
from .db import count

# A device timestamp outside this window around the server time is treated as a wrong clock.
MAX_AHEAD = timedelta(seconds=60)
MAX_BEHIND = timedelta(days=30)


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)


class Battery(Strict):
    soc: float = Field(ge=0, le=100)
    temp_c: float


class Gps(Strict):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class Message(Strict):
    device_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    seq: int = Field(ge=0, le=2**63 - 1)
    ts: AwareDatetime
    battery: Battery
    gps: Gps

    @field_validator("ts")
    @classmethod
    def ts_can_be_read_back(cls, ts: datetime) -> datetime:
        # At the edges, converting to UTC can leave the years Python can represent.
        if not 2 <= ts.year <= 9998:
            raise ValueError("year must be between 2 and 9998")
        return ts


class Rejected(Exception):
    def __init__(self, status_code: int, reason: str):
        self.status_code = status_code
        self.reason = reason


def parse(body: bytes) -> Message:
    try:
        json.loads(body)
    except (ValueError, RecursionError):
        raise Rejected(400, "malformed JSON") from None
    try:
        return Message.model_validate_json(body)
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc'])) or 'body'}: {e['msg']}" for e in error.errors()
        )
        raise Rejected(422, problems) from None


def clock_is_valid(ts: datetime, received_at: datetime) -> bool:
    return received_at - MAX_BEHIND <= ts <= received_at + MAX_AHEAD


def record_rejection(conn, body: bytes, reason: str, received_at: datetime) -> None:
    try:
        device_id = json.loads(body).get("device_id")
    except (ValueError, RecursionError, AttributeError):
        device_id = None

    def clean(text: str) -> str:  # Postgres text cannot hold NUL or lone surrogates
        return text.encode("utf-8", "replace").decode().replace("\x00", "\\0")

    conn.execute(
        "INSERT INTO rejected_messages (received_at, device_id, reason, body) VALUES (%s, %s, %s, %s)",
        (
            received_at,
            clean(device_id[:64]) if isinstance(device_id, str) else None,
            clean(reason[:1000]),
            clean(body[:4000].decode("utf-8", "replace")),
        ),
    )


def store(conn, message: Message, received_at: datetime) -> str:
    """Store one message in the caller's transaction. Returns "stored" or "duplicate"."""
    # The upsert also locks the device row, so messages from one bus are handled one at a time.
    device = conn.execute(
        "INSERT INTO devices (device_id, last_seen) VALUES (%s, %s) "
        "ON CONFLICT (device_id) DO UPDATE SET last_seen = greatest(devices.last_seen, excluded.last_seen) "
        "RETURNING *",
        (message.device_id, received_at),
    ).fetchone()

    # A later message (higher seq) with an earlier time means the device clock jumped back.
    # A late message is different: its seq is lower.
    stepped_back = (
        device["latest_seq"] is not None
        and message.seq > device["latest_seq"]
        and message.ts < device["latest_event_time"]
    )
    clock_valid = clock_is_valid(message.ts, received_at) and not stepped_back
    event_time = message.ts if clock_valid else received_at

    inserted = conn.execute(
        "INSERT INTO telemetry (device_id, seq, ts, received_at, event_time, clock_valid, soc, temp_c, lat, lon) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (device_id, seq) DO NOTHING",
        (
            message.device_id, message.seq, message.ts, received_at, event_time, clock_valid,
            message.battery.soc, message.battery.temp_c, message.gps.lat, message.gps.lon,
        ),
    ).rowcount
    if not inserted:
        count(conn, "duplicate")
        return "duplicate"

    newest = stepped_back or device["latest_event_time"] is None or (event_time, message.seq) > (
        device["latest_event_time"], device["latest_seq"]
    )
    if newest:
        conn.execute(
            "UPDATE devices SET latest_event_time = %s, latest_seq = %s, soc = %s, temp_c = %s, "
            "lat = %s, lon = %s WHERE device_id = %s",
            (
                event_time, message.seq, message.battery.soc, message.battery.temp_c,
                message.gps.lat, message.gps.lon, message.device_id,
            ),
        )
        alerts.apply_reading(conn, device, message.battery.temp_c, event_time)
    else:
        count(conn, "out_of_order")  # kept in history, ignored for latest state and alerts
    if not clock_valid:
        count(conn, "clock_invalid")
    return "stored"

from datetime import datetime


def history(conn, device_id: str, start: datetime, end: datetime) -> list[dict] | None:
    """Readings with start <= event_time <= end, or None if the device is unknown."""
    if not conn.execute("SELECT 1 FROM devices WHERE device_id = %s", (device_id,)).fetchone():
        return None
    rows = conn.execute(
        "SELECT * FROM telemetry WHERE device_id = %s AND event_time BETWEEN %s AND %s "
        "ORDER BY event_time, seq",
        (device_id, start, end),
    ).fetchall()
    return [
        {
            "device_id": row["device_id"],
            "seq": row["seq"],
            "ts": row["ts"],
            "received_at": row["received_at"],
            "clock_valid": row["clock_valid"],
            "battery": {"soc": row["soc"], "temp_c": row["temp_c"]},
            "gps": {"lat": row["lat"], "lon": row["lon"]},
        }
        for row in rows
    ]

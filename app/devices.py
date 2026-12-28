from datetime import datetime, timedelta


def list_devices(conn, now: datetime, offline_after: timedelta) -> list[dict]:
    rows = conn.execute("SELECT * FROM devices ORDER BY device_id").fetchall()
    return [
        {
            "device_id": row["device_id"],
            "last_seen": row["last_seen"],
            "status": "offline" if now - row["last_seen"] >= offline_after else "online",
            "battery": {"soc": row["soc"], "temp_c": row["temp_c"]},
            "gps": {"lat": row["lat"], "lon": row["lon"]},
        }
        for row in rows
    ]

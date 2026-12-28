"""Overheat alert rule, plus the queries that apply and list alerts."""

from dataclasses import dataclass

HOT_ABOVE_C = 55.0
CLEAR_BELOW_C = 50.0
READINGS_TO_OPEN = 3


@dataclass(frozen=True)
class Decision:
    hot_streak: int
    streak_max: float | None
    action: str | None = None  # "open", "update" or "close"
    max_temp_c: float | None = None


def evaluate(hot_streak: int, streak_max: float | None, open_max: float | None, temp_c: float) -> Decision:
    """Apply one reading. `open_max` is the open alert's maximum, or None if no alert is open."""
    if open_max is not None:
        if temp_c < CLEAR_BELOW_C:
            return Decision(0, None, "close", open_max)
        return Decision(0, None, "update", max(open_max, temp_c))

    if temp_c <= HOT_ABOVE_C:
        return Decision(0, None)

    hot_streak += 1
    streak_max = temp_c if streak_max is None else max(streak_max, temp_c)
    if hot_streak >= READINGS_TO_OPEN:
        return Decision(0, None, "open", streak_max)
    return Decision(hot_streak, streak_max)


def apply_reading(conn, device: dict, temp_c: float, event_time) -> None:
    """Must run in a transaction that holds the lock on this device's row."""
    device_id = device["device_id"]
    alert = conn.execute(
        "SELECT alert_id, max_temp_c FROM alerts WHERE device_id = %s AND status = 'open'",
        (device_id,),
    ).fetchone()
    decision = evaluate(
        device["hot_streak"], device["streak_max"], alert["max_temp_c"] if alert else None, temp_c
    )
    conn.execute(
        "UPDATE devices SET hot_streak = %s, streak_max = %s WHERE device_id = %s",
        (decision.hot_streak, decision.streak_max, device_id),
    )
    if decision.action == "open":
        conn.execute(
            "INSERT INTO alerts (device_id, status, opened_at, max_temp_c) VALUES (%s, 'open', %s, %s)",
            (device_id, event_time, decision.max_temp_c),
        )
    elif decision.action == "update":
        conn.execute(
            "UPDATE alerts SET max_temp_c = %s WHERE alert_id = %s",
            (decision.max_temp_c, alert["alert_id"]),
        )
    elif decision.action == "close":
        conn.execute(
            "UPDATE alerts SET status = 'closed', closed_at = %s WHERE alert_id = %s",
            (event_time, alert["alert_id"]),
        )


def list_alerts(conn, status: str | None) -> list[dict]:
    return conn.execute(
        "SELECT alert_id, device_id, status, opened_at, closed_at, max_temp_c FROM alerts "
        "WHERE %(status)s::text IS NULL OR status = %(status)s ORDER BY alert_id",
        {"status": status},
    ).fetchall()

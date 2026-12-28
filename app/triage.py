"""Answers "why did this bus stop showing data?" from what the server has stored."""

from datetime import datetime, timedelta

from .alerts import HOT_ABOVE_C
from .ingestion import MAX_AHEAD

# Buses send every second, so this much silence is already worth a look.
QUIET_AFTER = timedelta(seconds=10)
LAGGING_AFTER = timedelta(seconds=60)
LOW_SOC = 10


def _ago(then: datetime, now: datetime) -> str:
    seconds = int((now - then).total_seconds())
    return f"{seconds} s ago" if seconds < 120 else f"{seconds // 60} min ago"


def diagnose(conn, device_id: str, now: datetime) -> dict:
    device = conn.execute("SELECT * FROM devices WHERE device_id = %s", (device_id,)).fetchone()
    # Malformed JSON has no readable device_id, so the body is searched too.
    rejected = conn.execute(
        "SELECT received_at, reason FROM rejected_messages "
        "WHERE (device_id = %(id)s OR strpos(body, %(quoted)s) > 0) "
        "AND (%(since)s::timestamptz IS NULL OR received_at > %(since)s) ORDER BY id DESC LIMIT 5",
        {"id": device_id, "quoted": f'"{device_id}"', "since": device and device["last_seen"]},
    ).fetchall()
    checks = []
    still_rejecting = bool(rejected) and now - rejected[0]["received_at"] <= QUIET_AFTER

    def check(name: str, ok: bool, finding: str) -> None:
        checks.append({"name": name, "ok": ok, "finding": finding})

    def report(verdict: str) -> dict:
        return {"device_id": device_id, "verdict": verdict, "checks": checks, "rejected": rejected}

    if device is None:
        check("Valid messages", False, "none ever stored")
        check("Rejected messages", not rejected, f"{len(rejected)} recent" if rejected else "none")
        if still_rejecting:
            return report("Its messages arrive but are all rejected. Read the reasons below.")
        if rejected:
            return report(
                f"Only rejected messages were ever received, the last {_ago(rejected[0]['received_at'], now)}. "
                "Check the reasons below, then the device's power and network."
            )
        return report("The server has never heard from this device. Check the ID, power and network.")

    # Compare only with buses that were sending when this one was last heard, so retired buses do not count,
    # and count only those that stopped at about the same moment.
    others = conn.execute(
        "SELECT count(*) AS total, "
        "count(*) FILTER (WHERE last_seen <= %(until)s AND last_seen <= %(quiet_before)s) AS stopped "
        "FROM devices WHERE device_id <> %(id)s AND last_seen >= %(since)s",
        {
            "id": device_id,
            "since": device["last_seen"] - QUIET_AFTER,
            "until": device["last_seen"] + QUIET_AFTER,
            "quiet_before": now - QUIET_AFTER,
        },
    ).fetchone()
    fleet_wide = others["total"] > 1 and others["stopped"] > others["total"] / 2
    check(
        "Rest of the fleet", not fleet_wide,
        f"{others['stopped']} of {others['total']} buses sending at the time stopped with it",
    )

    quiet = now - device["last_seen"] >= QUIET_AFTER
    check("Still hearing from it", not quiet, f"last valid message {_ago(device['last_seen'], now)}")
    check(
        "Rejected since its last valid message", not rejected,
        f"{len(rejected)} or more" if len(rejected) == 5 else str(len(rejected)),
    )

    last = conn.execute(
        "SELECT * FROM telemetry WHERE device_id = %s ORDER BY received_at DESC, seq DESC LIMIT 1",
        (device_id,),
    ).fetchone()
    # Every valid message moves last_seen, but only a new seq is stored.
    dropped = device["last_seen"] - last["received_at"] >= QUIET_AFTER
    check(
        "New readings being stored", not dropped,
        f"last one stored {_ago(last['received_at'], now)}",
    )
    lag = last["received_at"] - last["ts"]
    clock_ok = last["clock_valid"] and -MAX_AHEAD <= lag <= LAGGING_AFTER
    check(
        "Device clock", clock_ok,
        f"last reading stamped {last['ts']:%Y-%m-%d %H:%M:%S} UTC, received {last['received_at']:%H:%M:%S}",
    )
    battery_ok = last["soc"] >= LOW_SOC and last["temp_c"] <= HOT_ABOVE_C
    check("Last battery reading", battery_ok, f"{last['soc']}% charge, {last['temp_c']}°C")
    check("Last position", True, f"{last['lat']}, {last['lon']}")

    if quiet:
        if still_rejecting:
            shared = " Other buses stopped at the same moment, so look for a change that affects them all." if fleet_wide else ""
            return report("It is still sending, but its messages are being rejected. Read the reasons below." + shared)
        if fleet_wide:
            return report("Most of the fleet is quiet too. Suspect the API, database or network, not this bus.")
        hint = "" if battery_ok else " Its last battery reading was abnormal, so check that first."
        if rejected:
            hint += f" Some messages were rejected before it stopped, the last {_ago(rejected[0]['received_at'], now)}."
        return report("Nothing is arriving. Check the bus's power, SIM and mobile coverage." + hint)
    if dropped:
        return report(
            "It is sending, but every message repeats a stored seq and is dropped. "
            "Did the device reboot and restart its numbering?"
        )
    if not last["clock_valid"]:
        return report(
            "It is sending, but its clock is wrong. "
            "Readings are filed under the time the server received them."
        )
    if not clock_ok:
        return report(
            "It is sending, but its clock is wrong or it is replaying old readings. "
            "Look for the data under other times."
        )
    return report("Data is arriving and being stored normally.")

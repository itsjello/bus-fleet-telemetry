#!/usr/bin/env python3
"""Pass/fail check of the running stack. Run after the simulator has been up for about 3 minutes."""

import json
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

API = "http://localhost:8000"
ROOT = Path(__file__).resolve().parent.parent
BUSES = [f"bus-{n:03d}" for n in range(1, 21)]

results = []


def check(name, passed, detail=""):
    results.append(passed)
    print(f"{'PASS' if passed else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not passed else ""))


def call(path, body=None):
    request = urllib.request.Request(API + path, data=body)
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def sql(query):
    command = ["docker", "compose", "exec", "-T", "db", "psql", "-U", "fleet", "-Atc", query]
    return subprocess.run(command, cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()


def history(device_id, minutes=10):
    now = datetime.now(timezone.utc)
    start, end = (now + timedelta(minutes=m) for m in (-minutes, 1))
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    return call(f"/devices/{device_id}/telemetry?from={start:{fmt}}&to={end:{fmt}}")


def main():
    devices = {d["device_id"]: d for d in call("/devices")}
    missing = [b for b in BUSES if b not in devices]
    check("GET /devices lists all 20 buses", not missing, f"missing {missing}")
    offline = sorted(b for b in BUSES if devices.get(b, {}).get("status") == "offline")
    check(
        "Only the silent bus (bus-020) is offline",
        offline == ["bus-020"],
        f"offline: {offline}; was the stack started with OFFLINE_AFTER_SECONDS=30 over a minute ago?",
    )

    readings = history("bus-001")
    times = [datetime.fromisoformat(r["ts"]) for r in readings]
    check("History returns one bus's readings in time order", bool(times) and times == sorted(times)
          and {r["device_id"] for r in readings} == {"bus-001"})

    alerts = call("/alerts")
    opened, closed = call("/alerts?status=open"), call("/alerts?status=closed")
    check(
        "bus-017 overheated and its alert closed after cooling",
        any(a["device_id"] == "bus-017" and a["closed_at"] and a["max_temp_c"] > 55 for a in closed),
        "no closed alert yet; wait about 3 minutes after starting",
    )
    # Only simulator buses: the dashboard's test bus (bus-099) may have alerts of its own.
    others = sorted({a["device_id"] for a in alerts} & set(BUSES) - {"bus-017"})
    check("A single hot reading (bus-008) raises no alert", "bus-008" not in others)
    check("No other bus has an alert", not others, f"alerts for {others}")
    check("No bus has two open alerts", len(opened) == len({a["device_id"] for a in opened}))
    check("The status filter returns only that status",
          all(a["status"] == "open" for a in opened) and all(a["status"] == "closed" for a in closed))

    # Send an already stored reading again.
    original = history("bus-001")[0]
    copy = {k: original[k] for k in ("device_id", "seq", "ts", "battery", "gps")}
    answer = call("/ingest", json.dumps(copy).encode())
    copies = sum(r["seq"] == copy["seq"] for r in history("bus-001"))
    check("The same message sent twice is stored once", answer == {"result": "duplicate"} and copies == 1,
          f"answer {answer}, stored {copies} times")

    late = int(sql(
        "SELECT count(*) FROM (SELECT seq < lag(seq) OVER (ORDER BY received_at) AS late "
        "FROM telemetry WHERE device_id = 'bus-003') t WHERE late"
    ))
    check("Out-of-order messages are stored", late > 0, "none found for bus-003")
    stale = sql(
        "SELECT d.device_id FROM devices d WHERE d.latest_event_time <> "
        "(SELECT max(event_time) FROM telemetry t WHERE t.device_id = d.device_id)"
    )
    check("Latest state is the newest reading for every bus", not stale, f"stale: {stale.split()}")

    for device_id, label in (("bus-004", "1970"), ("bus-005", "a day ahead")):
        wrong = history(device_id)
        check(f"Wrong clock ({label}) is kept and flagged",
              bool(wrong) and not any(r["clock_valid"] for r in wrong))

    for reason, label in (("malformed JSON", "Malformed JSON"), ("battery%", "A missing battery")):
        count = int(sql(f"SELECT count(*) FROM rejected_messages WHERE reason LIKE '{reason}'"))
        check(f"{label} is rejected and saved", count > 0)

    stats = call("/stats")
    check("Rejected and other cases are counted", all(v > 0 for v in stats.values()), str(stats))
    check("The service is still running", call("/health") == {"status": "ok"})


if __name__ == "__main__":
    try:
        main()
    except (urllib.error.URLError, ConnectionError, subprocess.CalledProcessError) as error:
        print(f"FAIL  Could not finish the check: {error}\nIs the stack running? docker compose ps")
        sys.exit(1)
    print(f"\n{sum(results)} of {len(results)} checks passed")
    sys.exit(0 if all(results) else 1)

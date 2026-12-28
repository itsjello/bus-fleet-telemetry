"""Runs against a real Postgres. It empties every table, so point it at a throwaway database."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL is not set")

T0 = datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone.utc)


class Clock:
    now = T0

    def __call__(self):
        return self.now


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", URL)
    from app.main import app

    clock = Clock()
    real_clock = app.state.clock
    app.state.clock = clock  # restored by hand: monkeypatch cannot restore app.state
    with TestClient(app) as test_client:
        with app.state.pool.connection() as conn:
            conn.execute("TRUNCATE alerts, telemetry, devices, rejected_messages, counters RESTART IDENTITY")
        test_client.clock = clock
        yield test_client
    app.state.clock = real_clock


def message(seq, *, second=None, temp=40.0, ts=None, device="bus-017"):
    ts = ts or T0 + timedelta(seconds=seq if second is None else second)
    return {
        "device_id": device,
        "seq": seq,
        "ts": ts.isoformat(),
        "battery": {"soc": 71.5, "temp_c": temp},
        "gps": {"lat": 12.9716, "lon": 77.5946},
    }


def send(client, body):
    return client.post("/ingest", content=body if isinstance(body, (str, bytes)) else json.dumps(body))


def history(client, start=T0 - timedelta(hours=1), end=T0 + timedelta(hours=1)):
    params = {"from": start.isoformat(), "to": end.isoformat()}
    return client.get("/devices/bus-017/telemetry", params=params)


def test_duplicate_is_stored_once_and_does_not_count_towards_an_alert(client):
    results = [send(client, message(1, temp=57)).json()["result"] for _ in range(3)]
    assert results == ["stored", "duplicate", "duplicate"]
    assert len(history(client).json()) == 1
    assert client.get("/alerts").json() == []
    assert client.get("/stats").json()["duplicate"] == 2


def test_out_of_order_is_stored_but_latest_uses_newest_ts(client):
    for seq, temp in [(10, 42), (12, 44), (11, 41)]:
        send(client, message(seq, temp=temp))
    assert [r["seq"] for r in history(client).json()] == [10, 11, 12]
    assert client.get("/devices").json()[0]["battery"]["temp_c"] == 44


@pytest.mark.parametrize("bad_ts", [datetime(1970, 1, 1, tzinfo=timezone.utc), T0 + timedelta(days=1)])
def test_wrong_clock_is_kept_flagged_and_still_alerts(client, bad_ts):
    for seq in (1, 2, 3):
        client.clock.now = T0 + timedelta(seconds=seq)
        send(client, message(seq, temp=57, ts=bad_ts))
    readings = history(client).json()
    assert [r["clock_valid"] for r in readings] == [False] * 3
    assert datetime.fromisoformat(readings[0]["ts"]) == bad_ts
    assert len(client.get("/alerts?status=open").json()) == 1
    assert client.get("/stats").json()["clock_invalid"] == 3


@pytest.mark.parametrize(
    "body",
    [
        "{not json",
        "",
        "[]",
        b"\xff\xfe\x00",
        json.dumps({k: v for k, v in message(1).items() if k != "battery"}),
        json.dumps(message(1) | {"seq": 2**70}),
        json.dumps(message(1) | {"device_id": "bus\u0000"}),
        json.dumps(message(1, temp=float("nan"))),
    ],
)
def test_bad_message_is_rejected_counted_and_service_keeps_running(client, body):
    assert send(client, body).status_code in (400, 422)
    assert client.get("/stats").json()["rejected"] == 1
    assert send(client, message(2)).status_code == 200


@pytest.mark.parametrize("ts", ["9999-12-31T23:59:59-01:00", "0001-01-01T00:00:00+01:00"])
def test_unreadable_timestamp_is_rejected_and_history_still_works(client, ts):
    send(client, message(1))
    assert send(client, message(2) | {"ts": ts}).status_code == 422
    assert [r["seq"] for r in history(client).json()] == [1]
    assert client.get("/stats").json()["rejected"] == 1


def test_dashboard_is_served(client):
    response = client.get("/dashboard")
    assert response.status_code == 200 and "Fleet test dashboard" in response.text


def triage(client, after):
    client.clock.now += timedelta(seconds=after)
    return client.get("/devices/bus-017/triage").json()


def test_triage_nothing_arriving(client):
    send(client, message(1))
    assert "Nothing is arriving" in triage(client, 60)["verdict"]


def test_triage_messages_rejected(client):
    send(client, message(1))
    client.clock.now += timedelta(seconds=30)
    send(client, '{"device_id": "bus-017", "seq": ')
    report = triage(client, 1)
    assert "rejected" in report["verdict"] and report["rejected"][0]["reason"] == "malformed JSON"


def test_triage_repeated_seq(client):
    send(client, message(1))
    client.clock.now += timedelta(seconds=30)
    send(client, message(1))
    assert "repeats a stored seq" in triage(client, 1)["verdict"]


def test_triage_slow_clock(client):
    send(client, message(1, ts=T0 - timedelta(hours=2)))
    assert "clock is wrong" in triage(client, 1)["verdict"]


def test_triage_healthy_fleet_wide_and_unknown(client):
    for device in ("bus-017", "bus-001", "bus-002"):
        send(client, message(1, second=0, device=device))
    assert "normally" in triage(client, 1)["verdict"]
    assert "Most of the fleet" in triage(client, 60)["verdict"]
    assert "never heard" in client.get("/devices/nope/triage").json()["verdict"]


def test_triage_old_rejection_does_not_mean_still_sending(client):
    send(client, message(1))
    client.clock.now += timedelta(seconds=1)
    send(client, '{"device_id": "bus-017", ')
    verdict = triage(client, 4 * 3600)["verdict"]
    assert "Nothing is arriving" in verdict and "rejected before it stopped" in verdict
    send(client, '{"device_id": "bus-999", ')
    client.clock.now += timedelta(hours=1)
    assert "Only rejected" in client.get("/devices/bus-999/triage").json()["verdict"]


def test_triage_retired_buses_do_not_make_a_fault_look_fleet_wide(client):
    for n in range(3):
        send(client, message(1, device=f"retired-{n}"))
    client.clock.now += timedelta(days=2)
    for device in ("bus-001", "bus-002", "bus-017"):
        send(client, message(1, device=device))
    client.clock.now += timedelta(seconds=30)
    for device in ("bus-001", "bus-002"):
        send(client, message(2, device=device))
    assert "Nothing is arriving" in triage(client, 1)["verdict"]
    # Hours later the others have stopped too, but not at the same time as bus-017.
    assert "Nothing is arriving" in triage(client, 4 * 3600)["verdict"]


def test_history_of_a_nul_device_id_is_not_found(client):
    response = client.get("/devices/%00/telemetry?from=2026-01-01T00:00:00Z&to=2026-01-02T00:00:00Z")
    assert response.status_code == 404


@pytest.mark.parametrize("first_offset", [timedelta(0), timedelta(seconds=45)])
def test_clock_jumping_back_still_alerts_and_clears(client, first_offset):
    send(client, message(1, ts=T0 + first_offset))
    for seq, temp in enumerate([60, 60, 60], start=2):
        client.clock.now = T0 + timedelta(seconds=seq)
        send(client, message(seq, temp=temp, ts=client.clock.now - timedelta(hours=2)))
    assert len(client.get("/alerts?status=open").json()) == 1
    assert client.get("/devices").json()[0]["battery"]["temp_c"] == 60
    assert "clock is wrong" in triage(client, 1)["verdict"]
    send(client, message(5, temp=45, ts=client.clock.now))  # clock corrected
    assert client.get("/alerts?status=open").json() == []


def test_late_message_with_lower_seq_is_not_a_clock_jump(client):
    send(client, message(5))
    send(client, message(4))
    assert [r["clock_valid"] for r in history(client).json()] == [True, True]
    assert client.get("/stats").json()["out_of_order"] == 1


def test_triage_fleet_wide_rejections_are_not_blamed_on_infrastructure(client):
    devices = ("bus-017", "bus-001", "bus-002")
    for device in devices:
        send(client, message(1, second=0, device=device))
    client.clock.now += timedelta(seconds=30)
    for device in devices:
        send(client, {k: v for k, v in message(2, device=device).items() if k != "battery"})
    verdict = triage(client, 1)["verdict"]
    assert "being rejected" in verdict and "affects them all" in verdict


def test_silent_device_goes_offline_after_five_minutes(client):
    send(client, message(1))
    client.clock.now = T0 + timedelta(seconds=299)
    assert client.get("/devices").json()[0]["status"] == "online"
    assert client.get("/devices").json()[0]["last_seen"] == "2026-12-18T10:00:00Z"
    client.clock.now = T0 + timedelta(seconds=300)
    assert client.get("/devices").json()[0]["status"] == "offline"


def test_alert_lifecycle_and_filter(client):
    for seq, temp in enumerate([54, 56, 57, 58, 56, 52, 53], start=1):
        send(client, message(seq, temp=temp))
    [alert] = client.get("/alerts?status=open").json()
    assert alert["max_temp_c"] == 58 and alert["closed_at"] is None
    send(client, message(8, temp=49))
    assert client.get("/alerts?status=open").json() == []
    assert len(client.get("/alerts?status=closed").json()) == 1
    assert client.get("/alerts?status=nope").status_code == 422


def test_concurrent_messages_make_one_alert(client):
    with ThreadPoolExecutor(10) as pool:
        codes = list(pool.map(lambda seq: send(client, message(seq, temp=57)).status_code, range(1, 41)))
    assert codes == [200] * 40
    assert len(client.get("/alerts").json()) == 1


def test_history_range_and_errors(client):
    for seq in (1, 2, 3):
        send(client, message(seq))
    two = history(client, T0 + timedelta(seconds=2), T0 + timedelta(seconds=3))
    assert [r["seq"] for r in two.json()] == [2, 3]
    assert history(client, T0 + timedelta(hours=1), T0).status_code == 400
    assert client.get("/devices/nope/telemetry?from=2026-01-01T00:00:00Z&to=2026-01-02T00:00:00Z").status_code == 404

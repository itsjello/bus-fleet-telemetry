# Bus fleet telemetry

Live fleet state and battery overheat alerts for an electric-bus fleet (option B1).

## Run

    docker compose up --build

This starts Postgres, the API and a simulator of 20 buses. Interactive API docs are at http://localhost:8000/docs.

A bus is marked offline after 5 minutes of silence. To see it sooner: `OFFLINE_AFTER_SECONDS=30 docker compose up --build`.

`docker compose down -v` removes the stored data.

## Dashboard

http://localhost:8000/dashboard shows the fleet moving on a map, alerts, counters and one bus's temperature chart.
Its buttons drive an extra test bus, `bus-099`, to trigger each case by hand. The data it sends is stored like any other.

## API

| Endpoint | Returns |
|---|---|
| `POST /ingest` | Accepts one message. `200` stored or duplicate, `400` malformed JSON, `422` invalid fields |
| `GET /devices` | Every bus: last seen, online or offline, latest battery and GPS |
| `GET /devices/{id}/telemetry?from=&to=` | One bus's readings, both ends inclusive. Times need a timezone |
| `GET /alerts?status=open\|closed` | Overheat alerts; all of them without the filter |
| `GET /stats` | Counts of rejected, duplicate, out-of-order and wrong-clock messages |

## Why Postgres

- The unique key on `(device_id, seq)` stores each message once, even when copies arrive together.
- A partial unique index allows at most one open alert per bus.
- One transaction keeps the reading, the bus's latest state and its alert consistent.
- An index on `(device_id, event_time)` serves the history query.

20 buses send 20 messages a second (about 1.7 million rows a day); 200 buses send about 17 million a day.
At that size the telemetry table would need time partitioning and a retention policy, which are not built here.

## How each case is handled

| Case | Handling | Simulated by |
|---|---|---|
| Same message twice | Stored once, counted as duplicate | bus-002 |
| Out of order | Stored; latest state keeps the newest time | bus-003 |
| Clock wrong (1970, or a day ahead) | Stored and flagged, see below | bus-004, bus-005 |
| Malformed JSON, missing battery | Rejected, saved in `rejected_messages`, counted | bus-006, bus-007 |
| Device goes silent | `offline` after 5 minutes | bus-020 (stops after 30 s) |
| Single hot reading | No alert | bus-008 |
| Overheating and cooling | One alert, opened then closed, about every 2.5 minutes | bus-017 |

## Decisions and limits

- **Wrong clock.** A `ts` more than 60 seconds ahead of the server, or more than 30 days behind, is treated as wrong.
  The reading keeps its original `ts`, is returned with `clock_valid: false`, and uses the server's receive time for
  history, latest state and alerts. So a bus with a broken clock can still raise an overheat alert.
- **Clock jumping back.** A message with a higher `seq` but an earlier `ts` than the latest one is treated the same
  way, even inside that window. A late message has a lower `seq`, so it is not affected.
- **Impossible timestamps.** A `ts` with a year below 2 or above 9998 cannot be read back reliably, so the message is
  rejected with `422`, saved in `rejected_messages` and counted.
- **Late readings** are kept in history but do not change alerts. A hot reading that arrives late therefore does not
  count towards the three in a row. Handling that would need buffering or replay.
- **"In a row"** means consecutive readings the server applied. A gap in `seq` does not reset the count.
- **Online or offline** uses the server's receive time and is worked out at query time, so no background job is needed.
  Rejected messages do not count as the bus being heard from.
- **`seq` must not restart at zero** when a device reboots, or new readings look like duplicates. The simulator starts
  `seq` from the current time in milliseconds.
- **History has no paging.** One hour is at most 3,600 readings; longer ranges would need a limit.
- **No authentication.** The API is only published on localhost. Real devices would need credentials and TLS.

## Triage: "bus-017 stopped showing data at 10:00. How do you find out why?"

Work out where between the bus and the screen the data stopped. The dashboard's **Diagnose** button
(or `GET /devices/bus-017/triage`) runs these checks:

1. **One bus or many?** If most of the fleet went quiet together, suspect the API, database or network
   (`docker compose ps`, `docker compose logs api db`, `GET /health`).
2. **Is the server still hearing from it?** Look at `last_seen`.
3. **If not:**
   - Look for rejected messages since then (bad format, for example after a firmware update).
   - If there are none, nothing is arriving: check the bus's power, SIM and mobile coverage.
   - Its last readings give clues: low charge, high temperature, or a location with no signal.
4. **If it is, but no new data shows:**
   - **Repeated `seq`.** After a reboot, reused numbers are dropped as duplicates. `last_seen` moves while
     no new reading is stored.
   - **Wrong or delayed times.** A clock that jumps back is flagged `clock_valid: false` and filed under the
     server's time. A device that was slow from its first message, or is replaying a backlog, files readings
     under earlier times, so query the history for those.

The diagnosis treats 10 seconds of silence as quiet, much sooner than the 5 minutes for `offline`.
It only sees what reached the server, so power and network still have to be checked at the source.

To read the rejected messages directly:

    docker compose exec db psql -U fleet -c "SELECT received_at, reason, body FROM rejected_messages WHERE body LIKE '%bus-017%' ORDER BY id DESC LIMIT 20"

## Check the running system

    docker compose down -v    # deletes stored data
    OFFLINE_AFTER_SECONDS=30 docker compose up --build -d
    sleep 180
    python3 scripts/check.py

It prints PASS or FAIL for each requirement. The 5-minute and temperature boundaries are covered by the tests below.

## Tests

    python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
    .venv/bin/pytest

The API tests need a throwaway Postgres, because **they empty every table**. Without `TEST_DATABASE_URL` they are skipped.

    TEST_DATABASE_URL=postgresql://user@localhost:5432/fleet_test .venv/bin/pytest

# Bus fleet telemetry

Live fleet state and battery overheat alerts for an electric-bus fleet (option B1).

## Run

    docker compose up --build

This starts Postgres, the API and a simulator of 20 buses. Interactive API docs are at http://localhost:8000/docs.

A bus is marked offline after 5 minutes of silence. To see it sooner: `OFFLINE_AFTER_SECONDS=30 docker compose up --build`.

`docker compose down -v` removes the stored data.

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

1. **One bus or many?** `GET /devices`. If many went quiet together, suspect the API, database or network
   (`docker compose ps`, `docker compose logs api db`, `GET /health`).
2. **What did it last say?** `GET /devices/bus-017/telemetry` around 10:00. Look for low battery, high temperature,
   location (a depot or a coverage gap) and missing `seq` numbers.
3. **Is it sending data that we reject?**

       docker compose exec db psql -U fleet -c "SELECT received_at, reason, body FROM rejected_messages WHERE device_id = 'bus-017' ORDER BY id DESC LIMIT 20"

   Malformed JSON has no readable `device_id`, so also search the `body` column for `bus-017`.
4. **Is its clock wrong?** Data may be there under a surprising `ts`: check for `clock_valid: false`.
5. **Nothing arriving at all?** The fault is before the server: the bus is switched off, the device has lost power,
   or it has no mobile signal. Check the SIM and network logs, then the device itself.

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

"""Pretends to be 20 buses, each sending one message per second."""

import asyncio
import json
import math
import os
import random
import time
from datetime import datetime, timedelta, timezone

import httpx

API_URL = os.environ.get("API_URL", "http://localhost:8000")
SILENT_AFTER_TICKS = int(os.environ.get("SILENT_AFTER_SECONDS", "30"))

# bus-017, one value per second: cool, heat up, stay hot, hover between 50 and 55, cool down.
OVERHEAT_CYCLE = [45.0] * 30 + [54.0, 56.0, 57.0, 58.0] + [58.0] * 60 + [56.0] + [52.0, 53.0] * 15 + [49.0] + [45.0] * 30


def position(device_id: str) -> dict:
    """Each bus drives its own one-minute loop; the loops are laid out in a 5 by 4 grid."""
    index = int(device_id[-3:]) - 1
    row, column = divmod(index, 5)
    angle = time.time() * 2 * math.pi / 60 + index
    return {
        "lat": round(12.9716 + (1.5 - row) * 0.012 + 0.004 * math.sin(angle), 6),
        "lon": round(77.5946 + (column - 2) * 0.012 + 0.004 * math.cos(angle), 6),
    }


def reading(device_id: str, seq: int, temp_c: float | None = None) -> dict:
    return {
        "device_id": device_id,
        "seq": seq,
        "ts": datetime.now(timezone.utc).isoformat(),
        "battery": {
            "soc": round(random.uniform(60, 90), 1),
            "temp_c": temp_c if temp_c is not None else round(random.uniform(35, 45), 1),
        },
        "gps": position(device_id),
    }


class Bus:
    def __init__(self, number: int, first_seq: int):
        self.device_id = f"bus-{number:03d}"
        self.first_seq = first_seq
        self.held: dict | None = None

    def payloads(self, tick: int) -> list[str]:
        """The request bodies this bus sends during one second."""
        seq = self.first_seq + tick
        message = reading(self.device_id, seq)
        extra: list[str] = []

        match self.device_id:
            case "bus-002" if tick % 10 == 5:  # same message twice
                extra = [json.dumps(message)]
            case "bus-003" if tick % 10 == 5:  # hold this one back...
                self.held = message
                return []
            case "bus-003" if self.held:  # ...and send it after the next one
                held, self.held = self.held, None
                extra = [json.dumps(held)]
            case "bus-004":  # clock stuck in 1970
                message["ts"] = "1970-01-01T00:00:00Z"
            case "bus-005":  # clock a day ahead
                message["ts"] = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
            case "bus-006" if tick % 10 == 5:  # malformed JSON
                extra = ['{"device_id": "bus-006", "seq": ']
            case "bus-007" if tick % 10 == 5:  # battery missing
                bad = reading(self.device_id, seq)
                del bad["battery"]
                extra = [json.dumps(bad)]
            case "bus-008" if tick % 30 == 5:  # a single hot glitch: must not alert
                message["battery"]["temp_c"] = 58.0
            case "bus-017":
                message["battery"]["temp_c"] = OVERHEAT_CYCLE[tick % len(OVERHEAT_CYCLE)]
            case "bus-020" if tick >= SILENT_AFTER_TICKS:  # goes silent
                return []
        return [json.dumps(message), *extra]


async def run(bus: Bus, client: httpx.AsyncClient) -> None:
    started = time.monotonic()
    tick = 0
    while True:
        for body in bus.payloads(tick):
            try:
                response = await client.post("/ingest", content=body, headers={"content-type": "application/json"})
                if response.status_code != 200:
                    print(bus.device_id, response.status_code, response.text, flush=True)
            except httpx.HTTPError as error:
                print(bus.device_id, "send failed:", repr(error), flush=True)
        tick += 1
        # Schedule against the start time so slow requests do not add up to drift.
        await asyncio.sleep(max(0, started + tick - time.monotonic()))


async def main() -> None:
    # Start seq from the clock so a restarted simulator does not reuse numbers already stored.
    first_seq = int(time.time() * 1000)
    async with httpx.AsyncClient(base_url=API_URL, timeout=5) as client:
        print(f"Simulating 20 buses against {API_URL}", flush=True)
        await asyncio.gather(*(run(Bus(n, first_seq), client) for n in range(1, 21)))


if __name__ == "__main__":
    asyncio.run(main())

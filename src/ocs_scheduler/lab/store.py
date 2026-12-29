"""Per-night append-only telemetry and atomic command snapshots on a Docker volume."""

import json
import os
import random
import time
from datetime import UTC, datetime
from math import asin, degrees
from pathlib import Path
from uuid import uuid4

ROOT = Path(os.getenv("OCS_LAB", "/lab"))


def write(path, data):
    tmp = path.with_name(uuid4().hex + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False))
    tmp.replace(path)


def read(path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def active():
    return read(ROOT / "active")


def now(state):
    return round(
        min(state["duration"], state["at"] + max(0, time.time() - state["wall"]) * state["rate"]), 6
    )


def iso(cfg, t):
    return datetime.fromtimestamp(cfg["epoch"] + t, UTC).isoformat()


def event(folder, t, kind, **fields):
    raw = json.dumps(
        {"t": t, "kind": kind, **fields}, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    with (folder / "events").open("ab", buffering=0) as f:
        f.write((raw + "\n").encode())


def target(cfg, rng, index, level="normal", t=0):
    end = cfg["duration"]
    normal = level == "normal"
    start = 0 if normal and rng.random() < 0.6 else (rng.random() * end * 0.75 if normal else t)
    return {
        "id": f"T{index:04d}" if normal else f"{level}-{index}",
        "ra": round(rng.random() * 360, 5),
        "dec": round(degrees(asin(rng.uniform(-1, 1))), 5),
        "level": level,
        "start": start,
        "end": min(
            end, start + rng.uniform(0.3, 1.6) * end if normal else start + rng.uniform(900, 4500)
        ),
        "exptime": rng.randint(25, 150) if normal else 30,
        "nframes": rng.randint(2, 6) if normal else 2,
        "filter": rng.choice("BVRI"),
        "priority": rng.randint(1, 10),
        "cloud": rng.randint(40, 100),
        "minAlt": 30,
        "moon": 35,
        "air": 2,
    }


def alerts(cfg):
    rng = random.Random(cfg["seed"] + 1)
    events = []
    for level, rate in zip(("L0", "L1", "L2"), cfg["rates"], strict=True):
        if not rate:
            continue
        t = 0
        while (t := t + rng.expovariate(rate / 3600)) < cfg["duration"] - 1:
            events.append(target(cfg, rng, len(events) + 1, level, t))
    return sorted(events, key=lambda r: r["start"])

"""Shared horizontal mount geometry, selection and isolated night projections."""

from datetime import UTC, datetime, timedelta
from functools import lru_cache
from math import atan2, ceil, cos, degrees, radians, sin, sqrt

AZ = (5.0, 2.0)
ALT = (3.0, 1.0)
SETTLE = 3.0


def axis(distance, speed, acc):
    ramp = min(speed / acc, sqrt(abs(distance) / acc))
    return ramp + abs(distance) / (acc * ramp) if ramp else 0.0


def travel(distance, seconds, speed, acc):
    total = axis(distance, speed, acc)
    if seconds >= total:
        return distance
    ramp = min(speed / acc, total / 2)
    t = max(0, min(seconds, total - seconds))
    moved = acc * t * t / 2 if t < ramp else speed * (t - ramp / 2)
    return (1 if distance >= 0 else -1) * (moved if seconds < total / 2 else abs(distance) - moved)


def sky_grid(site, start, length):
    """Sample the ICRS basis and local solar system directions once per minute."""
    import numpy as np
    from astropy.coordinates import SkyCoord

    from ..astronomy.visibility import _sky

    times = tuple(
        datetime.fromtimestamp(start, UTC) + timedelta(minutes=i)
        for i in range(ceil(length / 60) + 3)
    )
    frame, sun, moon = _sky(site, times, True)
    axes = [
        SkyCoord(ra, dec, unit="deg").transform_to(frame).cartesian.xyz.value.T
        for ra, dec in [(0, 0), (90, 0), (0, 90)]
    ]
    return (
        np.column_stack([*axes, sun.az.deg, sun.alt.deg, moon.az.deg, moon.alt.deg])
        .round(9)
        .tolist()
    )


@lru_cache(maxsize=4096)
def xyz(ra, dec):
    a, b = radians(ra), radians(dec)
    return cos(b) * cos(a), cos(b) * sin(a), sin(b)


def delta(a, b):
    return (b - a + 180) % 360 - 180


def sky(grid, t):
    x = max(0, min(len(grid) - 1.00001, t / 60))
    i = int(x)
    a, b = grid[i], grid[i + 1]
    return [v + (x - i) * (delta(v, b[k]) if k in (9, 11) else b[k] - v) for k, v in enumerate(a)]


def point(row, r):
    a, b, c = xyz(r["ra"], r["dec"])
    x, y, z = (row[k] * a + row[k + 3] * b + row[k + 6] * c for k in range(3))
    return degrees(atan2(y, x)) % 360, degrees(atan2(z, sqrt(x * x + y * y)))


def slew(grid, t, pose, r):
    s = 0
    for _ in range(4):
        az, alt = point(sky(grid, t + s), r)
        da, dh = delta(pose[0], az), alt - pose[1]
        s = max(axis(da, *AZ), axis(dh, *ALT))
    return {"origin": pose, "delta": [da, dh], "slew": s, "settle": SETTLE}


def position(grid, job, t):
    p = job["motion"]
    elapsed = t - job["start"]
    if elapsed >= p["slew"]:
        return point(sky(grid, t), job["r"])
    return [
        (p["origin"][0] + travel(p["delta"][0], elapsed, *AZ)) % 360,
        p["origin"][1] + travel(p["delta"][1], elapsed, *ALT),
    ]


def inspect(cfg, r, t, pose, cloud):
    grid = cfg["sky"]
    m = slew(grid, t, pose, r)
    span = m["slew"] + SETTLE + r["nframes"] * (r["exptime"] + cfg["readout"])
    latest = min(r["end"] - span, r.get("limit", r["end"]) if r.get("limit", -1) >= t else r["end"])
    rank = min(
        max(0, r["priority"] - r.get("bonus", 0)), max(0, int((latest - t) // cfg["urgency"]))
    )
    why = ""
    if t < r["start"]:
        why = "窗口未开"
    elif t + span > r["end"]:
        why = "剩余窗口不足"
    elif cloud > r["cloud"]:
        why = "云量超限"
    else:
        n = ceil(span / 60)
        for i in range(n + 1):
            row = sky(grid, t + i * span / n)
            az, alt = point(row, r)
            if row[10] > cfg["sun"]:
                why = "太阳高度超限"
            elif alt < r["minAlt"]:
                why = "高度不足"
            elif alt > cfg["maxAlt"]:
                why = "超过仰角上限"
            elif sin(radians(alt)) < 1 / r["air"]:
                why = "大气质量超限"
            elif sum(a * b for a, b in zip(xyz(az, alt), xyz(row[11], row[12]), strict=True)) > cos(
                radians(r["moon"])
            ):
                why = "月距不足"
            if why:
                break
    return {
        "id": r["id"],
        "rank": rank,
        "latest": latest,
        "slew": m["slew"],
        "span": span,
        "why": why,
        "motion": m,
    }


def choose(cfg, items, t, pose, cloud=5):
    rows = {}

    def measure(r):
        if r["id"] not in rows:
            rows[r["id"]] = inspect(cfg, r, t, pose, cloud)
        return rows[r["id"]]

    def ordered(r):
        a = measure(r)
        base = (r.get("order", 10**9), r.get("qid", 0))
        if cfg["policy"] == "fifo":
            return base
        return (a["rank"], a["latest"], a["slew"], *base)

    for level in ("L0", "L1"):
        for r in items:
            if r["level"] == level and not measure(r)["why"]:
                return r, rows, level
    timed = sorted(
        [r for r in items if r["level"] == "L2" and not measure(r)["why"]],
        key=lambda r: (r["end"], r["priority"], r.get("qid", 0)),
    )
    for r in sorted((r for r in items if r["level"] == "normal"), key=ordered):
        a = measure(r)
        if a["why"]:
            continue
        end = t + a["span"]
        last = r
        for limited in timed:
            nxt = inspect(cfg, limited, end, point(sky(cfg["sky"], end), last), cloud)
            end += nxt["span"]
            if nxt["why"] or end >= limited["end"]:
                a["why"] = "预留 L2 窗口"
                break
            last = limited
        else:
            return r, rows, cfg["policy"]
    if timed:
        return timed[0], rows, "L2"
    return None, rows, "无可执行任务"


def project(cfg, items, t, pose, cloud=5):
    pending = list(items)
    blocks = []
    while pending and t < cfg["duration"]:
        pending = [r for r in pending if r["end"] > t]
        r, rows, _ = choose(cfg, pending, t, pose, cloud)
        if r is None:
            t = min([t + 300] + [a["start"] for a in pending if a["start"] > t])
            continue
        end = t + rows[r["id"]]["span"]
        blocks.append({"id": r["id"], "start": t, "end": end, "level": r["level"]})
        pose = point(sky(cfg["sky"], end), r)
        pending.remove(r)
        t = end
    return blocks

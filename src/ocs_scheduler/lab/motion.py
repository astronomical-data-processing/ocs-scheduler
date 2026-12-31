# 实时选源和整夜预测共用这里的地平式机架运动、天空位置和候选评分计算。
"""Shared horizontal mount geometry, selection and isolated night projections."""

from datetime import UTC, datetime, timedelta
from functools import lru_cache
from math import atan2, ceil, cos, degrees, radians, sin, sqrt

AZ = (5.0, 2.0)
ALT = (3.0, 1.0)
SETTLE = 3.0


# 根据转轴速度和加速度上限计算一次转动所需秒数。
def axis(distance, speed, acc):
    ramp = min(speed / acc, sqrt(abs(distance) / acc))
    return ramp + abs(distance) / (acc * ramp) if ramp else 0.0


# 按加速、匀速和减速阶段计算指定时刻的有向位移。
def travel(distance, seconds, speed, acc):
    total = axis(distance, speed, acc)
    if seconds >= total:
        return distance
    ramp = min(speed / acc, total / 2)
    t = max(0, min(seconds, total - seconds))
    moved = acc * t * t / 2 if t < ramp else speed * (t - ramp / 2)
    return (1 if distance >= 0 else -1) * (moved if seconds < total / 2 else abs(distance) - moved)


# 逐分钟采样赤道坐标基向量与日月方向，供整夜插值。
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


# 把赤经和赤纬转换成单位方向向量。
@lru_cache(maxsize=4096)
def xyz(ra, dec):
    a, b = radians(ra), radians(dec)
    return cos(b) * cos(a), cos(b) * sin(a), sin(b)


# 计算跨越零度时两方位角之间的最短有向角差。
def delta(a, b):
    return (b - a + 180) % 360 - 180


# 在相邻分钟的天空采样间插值得到指定时刻的数据。
def sky(grid, t):
    x = max(0, min(len(grid) - 1.00001, t / 60))
    i = int(x)
    a, b = grid[i], grid[i + 1]
    return [v + (x - i) * (delta(v, b[k]) if k in (9, 11) else b[k] - v) for k, v in enumerate(a)]


# 把目标赤道坐标投影为当前方位角和高度角。
def point(row, r):
    a, b, c = xyz(r["ra"], r["dec"])
    x, y, z = (row[k] * a + row[k + 3] * b + row[k + 6] * c for k in range(3))
    return degrees(atan2(y, x)) % 360, degrees(atan2(z, sqrt(x * x + y * y)))


# 迭代估算望远镜到达移动目标时的指向和双轴转向耗时。
def slew(grid, t, pose, r):
    s = 0
    for _ in range(4):
        az, alt = point(sky(grid, t + s), r)
        da, dh = delta(pose[0], az), alt - pose[1]
        s = max(axis(da, *AZ), axis(dh, *ALT))
    return {"origin": pose, "delta": [da, dh], "slew": s, "settle": SETTLE}


# 求出望远镜在转向途中或跟踪目标时的指向。
def position(grid, job, t):
    p = job["motion"]
    elapsed = t - job["start"]
    if elapsed >= p["slew"]:
        return point(sky(grid, t), job["r"])
    return [
        (p["origin"][0] + travel(p["delta"][0], elapsed, *AZ)) % 360,
        p["origin"][1] + travel(p["delta"][1], elapsed, *ALT),
    ]


# 估算目标占用时间，检查整段观测约束并记录淘汰原因。
def inspect(cfg, r, t, pose, cloud):
    grid = cfg["sky"]
    m = slew(grid, t, pose, r)
    span = m["slew"] + SETTLE + r["nframes"] * (r["exptime"] + cfg["readout"])
    latest = min(r["end"] - span, r.get("limit", r["end"]) if r.get("limit", -1) >= t else r["end"])
    peak_air = 1.0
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
            if not why:
                peak_air = max(peak_air, 1 / max(1e-9, sin(radians(alt))))
            if why:
                break
    return {
        "id": r["id"],
        "rank": r.get("order"),
        "airmass": peak_air,
        "latest": latest,
        "slew": m["slew"],
        "span": span,
        "why": why,
        "motion": m,
    }


# 按告警等级和预留窗口筛选目标，对上游前 N 个合格普通源加权评分。
def choose(cfg, items, t, pose, cloud=5):
    rows = {}

    # 缓存本轮对单个目标的检查结果，避免重复计算。
    def measure(r):
        if r["id"] not in rows:
            rows[r["id"]] = inspect(cfg, r, t, pose, cloud)
        return rows[r["id"]]

    # 紧急目标一旦满足条件就立即返回，避免等待整批普通源的评分。
    for level in ("L0", "L1"):
        for r in items:
            if r["level"] == level and not measure(r)["why"]:
                return r, rows, level
    timed = sorted(
        [r for r in items if r["level"] == "L2" and not measure(r)["why"]],
        key=lambda r: (r["end"], r["priority"], r.get("qid", 0)),
    )
    pool = []
    normal = sorted(
        (r for r in items if r["level"] == "normal"), key=lambda r: r.get("order", 10**9)
    )
    for r in normal:
        a = measure(r)
        if a["why"]:
            continue
        end = t + a["span"]
        last = r
        # 试排每个 L2 时计入等待下一轮询的时间和从上一目标转向的开销。
        for limited in timed:
            end = poll_time(cfg, end)
            nxt = inspect(cfg, limited, end, point(sky(cfg["sky"], end), last), cloud)
            end += nxt["span"]
            if nxt["why"] or end >= limited["end"]:
                a["why"] = "预留 L2 窗口"
                break
            last = limited
        else:
            pool.append(r)
            if len(pool) >= cfg.get("candidates", 10):
                break
    if pool:
        weights = cfg.get(
            "weights", {"order": 0.35, "slew": 0.25, "urgency": 0.25, "quality": 0.15}
        )
        # 顺序分取决于通过检查后的候选位置，科学优先级已由上游排序体现。
        for i, r in enumerate(pool):
            a = rows[r["id"]]
            factors = {
                "order": 1 - i / max(1, cfg.get("candidates", 10) - 1),
                "slew": max(0, 1 - a["slew"] / 40),
                "urgency": 1 / (1 + max(0, a["latest"] - t) / cfg["urgency"]),
                "quality": 1 / a["airmass"],
            }
            a.update(factors=factors, score=sum(weights[k] * v for k, v in factors.items()))
        return max(pool, key=lambda r: rows[r["id"]]["score"]), rows, "weighted"
    if timed:
        return timed[0], rows, "L2"
    return None, rows, "无可执行任务"


# 把模拟时间向上对齐到最近的轮询时刻。
def poll_time(cfg, t):
    interval = cfg.get("poll_s", 60)
    return ceil(t / interval) * interval


# 逐个轮询时刻模拟后续选源，生成预测轨道上的任务块。
def project(cfg, items, t, pose, cloud=5):
    t = poll_time(cfg, t)
    pending = list(items)
    blocks = []
    while pending and t < cfg["duration"]:
        pending = [r for r in pending if r["end"] > t]
        r, rows, _ = choose(cfg, pending, t, pose, cloud)
        if r is None:
            t += cfg.get("poll_s", 60)
            continue
        end = t + rows[r["id"]]["span"]
        blocks.append({"id": r["id"], "start": t, "end": end, "level": r["level"]})
        pose = point(sky(cfg["sky"], end), r)
        pending.remove(r)
        t = poll_time(cfg, end)
    return blocks

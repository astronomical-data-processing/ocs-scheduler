# 接收数据库上游输入，并为模拟夜提供有序普通源和告警。
"""Simulated producer. Runs independently of AAOS, including during link loss."""

import logging
import random
import time
from datetime import UTC, datetime

from psycopg2.extras import Json

from ..data.database import Database
from ..models import ObservationRequest
from .store import ROOT, active, alerts, iso, now, read, target, write


# 把目标记录中的相对时间和观测参数转换为标准观测请求。
def request(cfg, r):
    return ObservationRequest(
        request_id=r["id"],
        target=r["id"],
        level=r["level"],
        start=iso(cfg, r["start"]),
        end=iso(cfg, r["end"]),
        ra=r["ra"],
        dec=r["dec"],
        exptime=r["exptime"],
        nframes=r["nframes"],
        filter=r["filter"],
        priority=r.get("priority", 10),
        min_alt=r["minAlt"],
        max_airmass=r["air"],
        alert_id=r["id"] if r["level"] != "normal" else None,
        max_cloud_pct=r["cloud"],
        min_moon_sep=r["moon"],
        allow_partial=True,
        alert_received_at=iso(cfg, r["start"]) if r["level"] != "normal" else None,
    )


# 准备本夜的有序目标列表并将顺序冻结到数据库。
def prepare(dsn, cfg, site):
    run = cfg["run"]
    batch = cfg["batch"] or run
    with Database(dsn, cfg["tel"]).transaction() as repo:
        cur = repo.cur
        if not cfg["batch"]:
            rng = random.Random(cfg["seed"])
            rows = [target(cfg, rng, i + 1) for i in range(cfg["count"])]
            cur.execute(
                "INSERT INTO ocs.source_batches VALUES (%s,%s) ON CONFLICT DO NOTHING",
                (batch, Json(rows)),
            )
        cur.execute("SELECT items FROM ocs.source_batches WHERE batch_id=%s", (batch,))
        row = cur.fetchone()
        if not row or not 1 <= len(row["items"]) <= 300:
            raise ValueError("来源批次不存在或数量不在 1–300 之间")
        items = []
        ids = set()
        for i, raw in enumerate(row["items"], 1):
            r = normalize(cfg, raw, site)
            if r["level"] != "normal" or r["id"] in ids:
                raise ValueError("普通源批次包含重复编号或 ToO")
            items.append(r | {"order": i})
            ids.add(r["id"])
        cur.execute(
            """INSERT INTO ocs.nights VALUES (%s,%s,%s,%s,%s)
                       ON CONFLICT (run) DO NOTHING""",
            (run, cfg["tel"], batch, datetime.fromtimestamp(cfg["epoch"], UTC), Json(items)),
        )
        cur.execute("SELECT items FROM ocs.nights WHERE run=%s", (run,))
        return cur.fetchone()["items"]


# 校验上游目标字段和观测能力限制，统一记录格式。
def normalize(cfg, raw, site):
    if not isinstance(raw, dict):
        raise TypeError("目标格式错误")
    r = {
        "level": "normal",
        "priority": 10,
        "cloud": 100,
        "minAlt": 30,
        "moon": 45,
        "air": 2,
        "start": 0,
        "end": cfg["duration"],
    } | raw
    req = request(cfg, r)
    if req.filter not in site.filters or not 0 <= r["start"] < r["end"] <= cfg["duration"]:
        raise ValueError("不支持的滤镜或时间窗口")
    return {
        "id": req.request_id,
        "ra": req.ra,
        "dec": req.dec,
        "level": req.level,
        "start": r["start"],
        "end": r["end"],
        "exptime": req.exptime,
        "nframes": req.nframes,
        "filter": req.filter,
        "priority": req.priority,
        "cloud": req.max_cloud_pct,
        "minAlt": req.min_alt,
        "moon": req.min_moon_sep,
        "air": req.max_airmass,
    }


# 跟踪观测夜切换并将模拟目标及到时的告警送入数据库。
def produce(dsn, site):
    run = None
    while True:
        time.sleep(0.1)
        try:
            pending = read(ROOT / "prepare")
            if pending and not (ROOT / pending["run"] / "input").exists():
                try:
                    response = {"items": prepare(dsn, pending, site)}
                except (ValueError, KeyError, TypeError, OverflowError) as exc:
                    logging.getLogger(__name__).exception("invalid batch")
                    response = {"error": str(exc)[:180]}
                write(ROOT / pending["run"] / "input", response)
            if not active():
                continue
            if run != active():
                run = active()
                folder = ROOT / run
                cfg = read(folder / "night")
                auto = alerts(cfg)
                indices = [0, 0]
            if "poll_s" not in cfg:
                continue
            ctrl = read(folder / "control")
            t = now(ctrl)
            for k, (source, entries) in enumerate([("auto", auto), ("manual", ctrl["manual"])]):
                while indices[k] < len(entries) and entries[indices[k]]["start"] <= t:
                    r = entries[indices[k]]
                    with Database(dsn, cfg["tel"]).transaction() as repo:
                        repo.cur.execute(
                            """INSERT INTO ocs.incoming_alerts(run,alert_id,payload,source)
                        VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                            (run, r["id"], Json(r), source),
                        )
                    indices[k] += 1
        except Exception:
            logging.getLogger(__name__).exception("simulated upstream")
            time.sleep(1)

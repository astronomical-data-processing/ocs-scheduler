# 验证定时轮询下的候选筛选、加权评分和 L0 处理。
from uuid import uuid4

import pytest
from psycopg2.extras import Json

from ocs_scheduler.lab import dispatch
from ocs_scheduler.lab.device import stop_frame
from ocs_scheduler.lab.motion import choose, project
from ocs_scheduler.lab.store import iso, write
from ocs_scheduler.lab.upstream import normalize, prepare


# 构造可控的天空数据与实时调度参数。
@pytest.fixture
def cfg(now):
    return {
        "sky": [[1, 0, 0, 0, 1, 0, 0, 0, 1, 0, -30, 180, 0]] * 80,
        "epoch": now.timestamp(),
        "duration": 3600,
        "readout": 4,
        "sun": -12,
        "maxAlt": 85,
        "urgency": 600,
        "candidates": 2,
        "poll_s": 60,
        "weights": {"order": 0.35, "slew": 0.25, "urgency": 0.25, "quality": 0.15},
    }


# 构造可按测试场景覆盖属性的目标。
def target(name, **kw):
    return {
        "id": name,
        "ra": 10,
        "dec": 45,
        "exptime": 30,
        "nframes": 3,
        "filter": "R",
        "moon": 0,
    } | kw


# 验证先过滤再按上游顺序截取候选，并按权重评分。
def test_order_filter_and_weights(cfg, site):
    items = [
        target("hidden", dec=-30),
        target("A", priority=99),
        target("B", priority=0),
        target("C", end=125),
    ]
    rows = [normalize(cfg, r, site) | {"order": i} for i, r in enumerate(items, 1)]
    pick, details, _ = choose(cfg, list(reversed(rows)), 0, [10, 45])
    assert pick["id"] == "A"
    assert list(details) == ["hidden", "A", "B"]
    assert details["hidden"]["why"]
    assert details["A"]["score"] - details["B"]["score"] == pytest.approx(0.35)
    assert details["A"]["factors"]["quality"] == pytest.approx(2**-0.5)
    cfg["weights"] = {"order": 0, "slew": 0, "urgency": 1, "quality": 0}
    cfg["candidates"] = 3
    assert choose(cfg, rows, 0, [10, 45])[0]["id"] == "C"
    assert all(b["start"] % 60 == 0 for b in project(cfg, rows, 2, [10, 45]))


# 检查中断决策是否预留当前帧的读出时间。
@pytest.mark.parametrize(
    ("t", "deadline", "frames"), [(2, 60, 0), (10, 40, 1), (10, 39, 0), (45, 75, 2), (45, 73, 1)]
)
def test_stop_accounts_for_readout(t, deadline, frames):
    job = {"start": 0, "motion": {"slew": 3, "settle": 3}, "r": target("A")}
    assert stop_frame(job, t, deadline, 4) == frames


# 串联上游批次、忙闲轮询、L0 通知与结果结算。
def test_batch_poll_and_l0_settlement(scheduler, cfg, tmp_path, monkeypatch):
    db = scheduler.db
    run = uuid4().hex
    cfg.update(tel=db.tel_id, batch=run, run=run)
    folder = tmp_path / run
    folder.mkdir()
    monkeypatch.setattr(dispatch, "ROOT", tmp_path)
    monkeypatch.setattr(dispatch, "active", lambda: run)
    with db.transaction() as repo:
        repo.cur.execute(
            "INSERT INTO ocs.source_batches VALUES (%s,%s)", (run, Json([target("A", exptime=200)]))
        )
    try:
        cfg["items"] = prepare(db.dsn, cfg, scheduler.site)
        with db.transaction() as repo:
            repo.cur.execute("UPDATE ocs.source_batches SET items='[]' WHERE batch_id=%s", (run,))
        write(folder / "night", cfg)
        live = dispatch.Live(scheduler.site, db.dsn)
        t = 0
        live.elapsed = lambda: t
        live.session(run, None)

        # 构造并发送一次带设备状态的模拟轮询。
        def poll(key, current=None, result=None):
            return live.dispatch(
                {
                    "GENERAL-INFO": {"operate": "poll", "request_id": key},
                    "TELESCOPE-INFO": {"tel_id": db.tel_id},
                    "pose": [10, 45],
                    "next_pose": [10, 45],
                    "current": current,
                    "result": result,
                    "next_poll": t + 60,
                    "conditions": {
                        "observed_at": iso(cfg, t),
                        "cloud_pct": 5,
                        "idle": not current,
                        "safe": True,
                        "automatic": True,
                    },
                }
            )

        first = poll("first")
        assert first["record"]["id"] == "A"
        assert poll("first")["GENERAL-INFO"] == first["GENERAL-INFO"]
        current = {"dispatch_id": first["GENERAL-INFO"]["dispatch_id"]}
        with db.transaction() as repo:
            for key, end in [("late", 200), ("good", 1500)]:
                repo.cur.execute(
                    "INSERT INTO ocs.incoming_alerts(run,alert_id,payload) VALUES (%s,%s,%s)",
                    (
                        run,
                        key,
                        Json(target(key, level="L0", start=120 if key == "good" else 0, end=end)),
                    ),
                )
        t = 60
        # 'late' fits now, but would expire before a dispatch at t=120 could finish.
        assert poll("busy", current)["OCS"]["target"] == "good"
        result = current | {
            "task_id": "first",
            "event_id": "terminal",
            "actual_nframes": 0,
            "status": "INCOMPLETE",
            "reason": "PREEMPTED",
            "released": True,
            "ended_at": iso(cfg, 62),
        }
        t = 120
        second = poll("next", result=result)
        assert second["record"]["id"] == "good"
        assert second["ack"] == "terminal"
        assert poll("next", result=result)["GENERAL-INFO"] == second["GENERAL-INFO"]
        with db.transaction() as repo:
            repo.cur.execute("SELECT count(*) AS n FROM ocs.tasks WHERE tel_id=%s", (db.tel_id,))
            assert repo.cur.fetchone()["n"] == 2
    finally:
        with db.transaction() as repo:
            repo.cur.execute("DELETE FROM ocs.incoming_alerts WHERE run=%s", (run,))
            repo.cur.execute("DELETE FROM ocs.nights WHERE run=%s", (run,))
            repo.cur.execute("DELETE FROM ocs.source_batches WHERE batch_id=%s", (run,))

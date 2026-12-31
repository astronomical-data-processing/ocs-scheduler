# 检查 PostgreSQL 事务中的派发、恢复和进度结算。
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest

from ocs_scheduler.data.database import read_task
from ocs_scheduler.models import Task, TaskResult
from ocs_scheduler.scheduler import Scheduler


# 为指定派发构造可覆盖字段的执行回报。
def result(task, now, **changes):
    return TaskResult(
        **(
            {
                "dispatch_id": task.dispatch_id,
                "task_id": "81",
                "event_id": "E41",
                "ended_at": now,
                "status": "COMPLETE",
                "released": True,
                "actual_nframes": task.item.remaining,
            }
            | changes
        )
    )


# 验证并发请求只产生一次派发，重启后仍能恢复并结算。
def test_concurrent_and_recovery(scheduler, req, now):
    s = scheduler
    assert s.submit([req]) == 1
    assert s.submit([req]) == 0
    with pytest.raises(ValueError):
        s.submit([req.model_copy(update={"priority": 5})])
    with s.db.transaction() as repo:
        assert [i.sample for i in repo.candidates()] == [1]
    with ThreadPoolExecutor(2) as pool:
        decisions = list(pool.map(s.get_next_task, ["R1", "R2"]))
    (task,) = [d for d in decisions if isinstance(d, Task)]
    snapshot = task.model_dump(mode="json")
    snapshot["item"].update(planned_order=1, planned_latest=now.isoformat())
    assert read_task(snapshot) == task
    assert snapshot["item"]["planned_order"] == 1
    restarted = Scheduler(s.site, s.db, s.clock)
    assert restarted.get_next_task().reason == "unresolved_dispatch"
    for change in ({"actual_nframes": 6}, {"released": False}, {"actual_nframes": 3}):
        with pytest.raises(ValueError):
            restarted.report_result(result(task, now, **change))
    assert restarted.query()["active"]["dispatch_id"] == task.dispatch_id
    finished = result(task, now)
    restarted.report_result(finished)
    restarted.report_result(finished)
    with pytest.raises(ValueError):
        restarted.report_result(result(task, now, task_id="82"))
    assert restarted.get_next_task().reason == "no_candidate"
    later = now + timedelta(minutes=30)
    restarted.clock = lambda: later
    with s.db.transaction() as repo:
        state = repo.conditions()
    restarted.observe_conditions(state.model_copy(update={"observed_at": later}))
    assert restarted.get_next_task().item.sample == 2


# 检查抢占后续拍的剩余帧数与状态。
@pytest.mark.parametrize(("allow", "remaining"), [(True, 2), (False, 5)])
def test_preempt_and_resume(scheduler, now, req, allow, remaining):
    s = scheduler
    s.submit([req.model_copy(update={"allow_partial": allow})])
    first = s.get_next_task("R1")
    s.submit([req.model_copy(update={"request_id": "urgent", "level": "L0", "samples": 1})])
    advice = s.query()["advice"]
    assert advice["action"] == "INTERRUPT" and advice["dispatch_id"] == first.dispatch_id
    assert s.get_next_task().reason == "unresolved_dispatch"
    s.report_result(result(first, now, status="INCOMPLETE", reason="preempted", actual_nframes=3))
    assert s.get_next_task("R1").reason == "duplicate_inquiry"
    urgent = s.get_next_task("R2")
    assert urgent.item.request.level == "L0"
    s.report_result(result(urgent, now, event_id="E42", task_id="82"))
    resumed = s.get_next_task("R3")
    assert resumed.item.remaining == remaining and resumed.item.qid == first.item.qid
    assert resumed.dispatch_id != first.dispatch_id


# 模拟启动前回复丢失，检查任务能否正确恢复。
def test_reply_lost_before_start(scheduler, req, now):
    s = scheduler
    s.submit([req])
    first = s.get_next_task()
    assert s.lookup(first.dispatch_id)["result"] is None
    s.report_result(
        result(
            first, now, task_id=None, actual_nframes=0, status="INCOMPLETE", reason="NOT_STARTED"
        )
    )
    assert s.lookup(first.dispatch_id)["result"]["reason"] == "NOT_STARTED"
    assert s.get_next_task().item.remaining == 5


# 检查服务重启后对过期设备状态的处理。
def test_restart_and_stale_telemetry(scheduler, req, state, now):
    s = scheduler
    s.submit([req])
    s.clock = lambda: now + timedelta(seconds=60)
    assert s.get_next_task().reason == "stale_conditions"
    with pytest.raises(ValueError):
        s.observe_conditions(state.model_copy(update={"observed_at": now - timedelta(seconds=2)}))
    s.observe_conditions(state.model_copy(update={"observed_at": s.clock(), "safe": False}))
    assert s.get_next_task().reason == "unsafe_or_manual"


# 比较数据库服务与纯算法在相同条件下的选源结果。
def test_service_matches_pure_selection(scheduler, now, req, state):
    from ocs_scheduler.algorithm import select_next
    from ocs_scheduler.models import ObservationContext

    s = scheduler
    requests = [
        req,
        req.model_copy(
            update={"request_id": "deadline", "level": "L2", "end": now + timedelta(minutes=12)}
        ),
        req.model_copy(update={"request_id": "blocked", "level": "L0", "filter": "unknown"}),
    ]
    s.submit(requests)
    with s.db.transaction() as repo:
        items = repo.candidates()
    pure = select_next(items, ObservationContext(site=s.site, now=now, conditions=state))
    assert pure.item.request.request_id == "deadline"
    assert pure.item == s.get_next_task("comparison").item

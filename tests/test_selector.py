# 检查独立队列的选源顺序、可观测限制和等待条件。
from datetime import timedelta

import pytest
from pydantic import ValidationError

from ocs_scheduler.algorithm.selector import select_next
from ocs_scheduler.astronomy.duration import duration
from ocs_scheduler.models import ObservationContext, ObservationRequest


# 组合站点、时间和设备状态作为决策输入。
@pytest.fixture
def ctx(site, now, state):
    return ObservationContext(site=site, now=now, conditions=state)


# 复制样例并替换编号和需求字段，生成新的候选项。
def candidate(item, qid, **fields):
    return item.model_copy(
        update={
            "qid": qid,
            "request": item.request.model_copy(update={"request_id": str(qid), **fields}),
        }
    )


# 核对准备、曝光和读出合计占用的时间。
def test_duration(item, site):
    assert duration(item, site) == timedelta(seconds=360)


# 比较优先级策略和先进先出策略的选择。
def test_policy(item, ctx):
    other = candidate(item, 2, priority=1)
    assert select_next([item, other], ctx).item == other
    fifo = ctx.model_copy(update={"site": ctx.site.model_copy(update={"policy": "fifo"})})
    assert select_next([other, item], fifo).item == item


# 验证普通任务恰好碰到 L2 预留边界时的选择。
@pytest.mark.parametrize(("seconds", "expected"), [(719, 2), (720, 2), (721, 1)])
def test_reservation(item, ctx, seconds, expected):
    limited = candidate(item, 2, level="L2", end=ctx.now + timedelta(seconds=seconds))
    assert select_next([item, limited], ctx).item.qid == expected


# 确认优先处理可执行告警并跳过不满足约束的目标。
def test_urgent_and_invalid(item, ctx):
    l0 = candidate(item, 2, level="L0")
    l1 = candidate(item, 3, level="L1")
    assert select_next([item, l1, l0], ctx).item == l0
    for fields in (
        {"dec": -89},
        {"filter": "U"},
        {"end": ctx.now + timedelta(seconds=359)},
        {"max_cloud_pct": 1},
        {"min_moon_sep": 179},
    ):
        bad = candidate(item, 2, level="L0", **fields)
        assert select_next([item, l1, bad], ctx).item == l1


# 检查不安全、手动或忙碌状态下不会派发。
@pytest.mark.parametrize("change", [{"safe": False}, {"idle": False}, {"automatic": False}])
def test_not_ready(ctx, item, change):
    c = ctx.conditions.model_copy(update=change)
    assert select_next([item], ctx.model_copy(update={"conditions": c})).item is None


# 验证过期天气数据及非法请求字段会被拒绝。
def test_expired_weather_and_bad_input(ctx, item):
    delayed = ctx.model_copy(update={"now": ctx.now + timedelta(seconds=31)})
    assert select_next([item], delayed).reason == "stale_conditions"
    for change in ({"target": "daytime"}, {"ra": 360}, {"start": "2026-01-01T00:00:00"}):
        with pytest.raises(ValidationError):
            ObservationRequest.model_validate(item.request.model_dump() | change)


# 检查多项 L2 的时间预留和短窗口普通源的紧迫性。
def test_multiple_l2_and_tight_window(ctx, item):
    limited = [
        candidate(item, j, level="L2", end=ctx.now + timedelta(minutes=m))
        for j, m in [(3, 17), (2, 13)]
    ]
    assert select_next([item, *limited], ctx).item.qid == 2
    near = candidate(item, 4, end=ctx.now + timedelta(minutes=8))
    assert select_next([item, near], ctx).item.qid == 4


# 验证 L0 同级顺序及曝光时间不足时的等待行为。
def test_short_window_and_l0_order(ctx, item):
    alerts = [candidate(item, i, level="L0") for i in (3, 2)]
    assert select_next(alerts, ctx).item.qid == 2
    assert (
        select_next([candidate(item, 5, end=ctx.now + timedelta(seconds=359))], ctx).reason
        == "no_candidate"
    )

"""队列模式和离线快照的单次选源入口。当前 AAOS 轮询模式由 lab/dispatch.py 调用 lab/motion.py 选源。"""

from datetime import timedelta

from ..astronomy.duration import duration
from ..models import Decision, ObservationContext, QueueItem
from .constraints import eligible, unavailable
from .priority import ordinary_key
from .too import reserve_l2


def wait(ctx: ObservationContext, reason: str, items=()) -> Decision:
    """生成等待决策，若有任务将在默认重试时间前就绪，则提前到最早的就绪时刻重试。"""
    retry = ctx.now + timedelta(seconds=ctx.site.retry_s)
    for item in items:
        if ctx.now < item.ready_at < retry:
            retry = item.ready_at
    return Decision(reason=reason, retry_at=retry)


def select_next(items: list[QueueItem], ctx: ObservationContext) -> Decision:
    """优先选择可执行的 L0、L1，再尝试能在 L2 预留时间前完成的普通源，最后选择 L2 或等待。"""
    if reason := unavailable(ctx):
        return wait(ctx, reason)
    # 先检查紧急告警，避免普通源的可见性计算拖慢 L0 响应。
    for level in ("L0", "L1"):
        for item in sorted((i for i in items if i.request.level == level), key=lambda i: i.qid):
            if eligible(item, ctx):
                return Decision(item=item, reason=level)
    ordinary = sorted(
        (i for i in items if i.request.level == "normal"),
        key=lambda i: ordinary_key(i, ctx.site, ctx.now),
    )
    limited = [i for i in items if i.request.level == "L2" and eligible(i, ctx)]
    if limited:
        first, start = reserve_l2(limited, ctx.site)
        ordinary = [i for i in ordinary if ctx.now + duration(i, ctx.site) < start]
    for item in ordinary:
        if eligible(item, ctx):
            return Decision(item=item, reason=ctx.site.policy)
    if limited:
        return Decision(item=first, reason="L2")
    return wait(ctx, "no_candidate", items)

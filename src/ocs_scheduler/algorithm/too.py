"""处理队列模式的 ToO 抢占建议和 L2 时间预留。轮询模式的 L0 通知逻辑见 lab/dispatch.py。"""

from ..astronomy.duration import duration
from ..models import ObservationContext, QueueItem, Site, Task
from .constraints import eligible, unavailable


def should_preempt(current: QueueItem, eligible_alert: QueueItem) -> bool:
    """判断是否建议抢占，只有可执行的 L0 告警可以打断普通源观测。"""
    return current.request.level == "normal" and eligible_alert.request.level == "L0"


def reserve_l2(limited: list[QueueItem], site: Site):
    """按截止时间排列 L2 任务，从后往前推算整批的最晚开始时刻，返回首个任务和该时刻。"""
    jobs = sorted(
        limited, key=lambda item: (item.request.deadline, item.request.priority, item.qid)
    )
    start = jobs[-1].request.deadline
    for item in reversed(jobs):
        start = min(start, item.request.deadline) - duration(item, site)
    return jobs[0], start


def control_advice(items: list[QueueItem], ctx: ObservationContext, task: Task | None):
    """根据设备状态和可执行的 L0 告警建议中断或唤醒，无建议时返回 None。中断建议不代表设备已释放。"""
    if unavailable(ctx, require_idle=False):
        return None
    for alert in sorted((i for i in items if i.request.level == "L0"), key=lambda i: i.qid):
        if not eligible(alert, ctx):
            continue
        if task and should_preempt(task.item, alert):
            return {"action": "INTERRUPT", "dispatch_id": task.dispatch_id, "qid": alert.qid}
        if task is None and ctx.conditions.idle:
            return {"action": "WAKEUP", "qid": alert.qid}
        break
    return None

"""为旧版队列选择器生成普通源排序键。轮询模式的多因素评分见 lab/motion.py。"""

from ..astronomy.duration import duration
from ..models import QueueItem, Site


def ordinary_key(item: QueueItem, site: Site, now):
    """生成升序排序键。FIFO 沿用入队顺序，优先级模式还考虑补偿和距最晚开始时间的余量。"""
    if site.policy == "fifo":
        return (item.qid,)
    latest = item.request.deadline - duration(item, site)
    # 距最晚开始时间每少一个步长，紧迫性对应的排序值就减一，最低为零。
    base = max(0, item.request.priority - item.bonus)
    steps_left = max(0, int((latest - now).total_seconds() // site.urgency_step_s))
    return (min(base, steps_left), latest, item.qid)

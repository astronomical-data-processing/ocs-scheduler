"""调度算法包的公共入口，统一导出选源、观测夜管理和任务结算函数。时间、设备状态和候选任务由调用方提供。"""

from .lifecycle import demotions, night
from .progress import frames_left, settle
from .selector import select_next
from .too import control_advice

__all__ = [
    "control_advice",
    "demotions",
    "frames_left",
    "night",
    "select_next",
    "settle",
]

"""按站点当地时间划分观测夜，供调度器在跨夜时更新未完成的 ToO 等级。"""

from datetime import timedelta
from zoneinfo import ZoneInfo


def night(instant, site):
    """按站点时区和配置的分界时刻，返回给定时刻所属观测夜的起始日期。"""
    local = instant.astimezone(ZoneInfo(site.timezone))
    return (local - timedelta(hours=site.night_boundary_hour)).date()


def demotions(level, since, today):
    """逐夜生成降级后的等级和生效日期，L0 降为 L1，L1 再降为普通源。"""
    while level in ("L0", "L1") and since < today:
        since += timedelta(days=1)
        level = "L1" if level == "L0" else "normal"
        yield level, since

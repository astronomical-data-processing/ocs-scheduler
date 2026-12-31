# 估算队列任务占用望远镜的时间，供时间窗口检查使用。
from datetime import timedelta

from ..models import QueueItem, Site


# 合计准备时间及剩余各帧的曝光和读出时间。
def duration(item: QueueItem, site: Site) -> timedelta:
    return timedelta(
        seconds=site.setup_s + item.remaining * (item.request.exptime + site.readout_s)
    )

"""把 AAOS 的执行回报转换为任务进度和后续处理建议，由调用方写入数据库。"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from ..models import QueueItem, Site, TaskResult


def frames_left(item: QueueItem, result: TaskResult) -> int:
    """校验设备释放状态和帧数，按是否允许保留部分成果计算还需拍摄的帧数。"""
    if not result.released:
        raise ValueError("equipment release not confirmed")
    if result.actual_nframes > item.remaining:
        raise ValueError("frame count exceeds dispatch")
    if result.status == "COMPLETE" and result.actual_nframes != item.remaining:
        raise ValueError("incomplete file manifest")
    if result.status == "INCOMPLETE" and not result.reason:
        raise ValueError("missing termination reason")
    if item.request.allow_partial or result.status == "COMPLETE":
        return item.remaining - result.actual_nframes
    return item.request.nframes


@dataclass(frozen=True)
class Progress:
    """记录一次执行后的剩余帧数、队列状态、重试信息、采样时间及补偿和降级建议。"""

    remaining: int
    status: str
    failures: int
    first_start: datetime | None
    next_ready_at: datetime | None
    compensate_after: datetime | None
    demote: bool


def settle(
    item: QueueItem, result: TaskResult, created_at: datetime, now: datetime, site: Site
) -> Progress:
    """根据回报计算任务状态、失败次数、下次采样时间及补偿和降级建议。调用方负责核对任务身份并去重。"""
    if (
        not created_at
        <= (result.started_at or result.ended_at)
        <= result.ended_at
        <= now + timedelta(seconds=5)
    ):
        raise ValueError("invalid execution time")
    r = item.request
    left = frames_left(item, result)
    reason = result.reason.upper()
    failed = reason not in {"PREEMPTED", "WEATHER", "EQUIPMENT", "MANUAL", "NOT_STARTED"}
    failures = item.failures + int(result.status == "INCOMPLETE" and failed)
    status = "done" if not left else ("expired" if now >= r.deadline else "queued")
    if status == "queued" and failures > site.max_retries:
        status = "failed"
    anchor = result.started_at or created_at
    if item.first_start and r.allow_partial:
        anchor = item.first_start
    return Progress(
        remaining=left,
        status=status,
        failures=failures,
        first_start=anchor if r.allow_partial and left < r.nframes else None,
        next_ready_at=None
        if left
        else max(result.ended_at, anchor + timedelta(seconds=r.cadence_s)),
        compensate_after=result.ended_at
        if reason == "PREEMPTED" and r.level == "normal" and left
        else None,
        demote=status == "queued"
        and r.level == "L0"
        and not result.actual_nframes
        and reason in {"WEATHER", "EQUIPMENT"},
    )

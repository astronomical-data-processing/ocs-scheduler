# 离线调度入口，仅读取快照和站点配置即可复现一次队列决策，无需连接数据库或 AAOS。
"""Read one decision snapshot. No database, AAOS or wall clock is consulted."""

import argparse
import json
from pathlib import Path

import yaml
from pydantic import model_validator

from ..astronomy.duration import duration
from ..models import Conditions, Model, ObservationContext, QueueItem, Site, Task, Timestamp
from . import control_advice, select_next
from .priority import ordinary_key


class Snapshot(Model):
    """保存一次离线决策所需的时间、设备状态、候选队列和当前任务。"""

    now: Timestamp
    conditions: Conditions | None
    items: list[QueueItem]
    active: Task | None = None

    @model_validator(mode="after")
    def check_items(self):
        """检查队列和当前任务中的编号是否重复，以及采样序号和剩余帧数是否在有效范围内。"""
        ids = set()
        requests = set()
        for item in self.items + ([self.active.item] if self.active else []):
            if item.qid in ids or item.request.request_id in requests:
                raise ValueError("pass one pending sample per request and unique queue ids")
            if (
                not 1 <= item.remaining <= item.request.nframes
                or not 1 <= item.sample <= item.request.samples
            ):
                raise ValueError("invalid sample or remaining frame count")
            ids.add(item.qid)
            requests.add(item.request.request_id)
        return self


def evaluate(snapshot: Snapshot, site: Site):
    """根据快照生成一次决策，设备有任务时给出控制建议或保持当前任务，空闲时返回任务或等待原因。"""
    ctx = ObservationContext(site=site, now=snapshot.now, conditions=snapshot.conditions)
    if snapshot.active:
        advice = control_advice(snapshot.items, ctx, snapshot.active)
        return advice or {"action": "HOLD", "dispatch_id": snapshot.active.dispatch_id}
    decision = select_next(snapshot.items, ctx)
    item = decision.item
    if item is None:
        return {
            "action": "WAIT",
            "reason": decision.reason,
            "retry_at": decision.retry_at.isoformat(),
        }
    r = item.request
    result = {
        "action": "TASK",
        "reason": decision.reason,
        "qid": item.qid,
        "request_id": r.request_id,
        "target": r.target,
        "level": r.level,
        "sample": item.sample,
        "filter": r.filter,
        "exptime": r.exptime,
        "nframes": item.remaining,
        "duration_s": duration(item, site).total_seconds(),
    }
    if decision.reason == "priority":
        result["effective_priority"] = ordinary_key(item, site, ctx.now)[0]
    return result


def main():
    """读取并校验命令行指定的站点配置和观测快照，将决策打印为 JSON。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--config", type=Path, default=Path("config/scheduler.yaml"))
    args = parser.parse_args()
    try:
        site = Site.model_validate(yaml.safe_load(args.config.read_text()))
        snapshot = Snapshot.model_validate_json(args.snapshot.read_bytes())
    except (ValueError, OSError, yaml.YAMLError) as error:
        parser.error(str(error))
    print(json.dumps(evaluate(snapshot, site), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

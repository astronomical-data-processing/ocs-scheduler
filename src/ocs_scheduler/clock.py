# 为独立模拟器和调度服务提供可跨重启恢复的加速时钟。
"""Both containers run on one host. Persist the epoch across restarts."""

import json
import time
from datetime import datetime, timedelta
from pathlib import Path

import yaml


# 通过临时文件替换保存状态，避免读到未写完的内容。
def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


# 以共享的时间基准把真实时间换算为模拟时间。
class Clock:
    # 加载模拟配置和已有的时间基准。
    def __init__(self, config, path):
        self.config = yaml.safe_load(Path(config).read_text())
        self.path = Path(path)
        self.start = datetime.fromisoformat(self.config["start"])
        self.rate = self.config["rate"]
        if not self.start.tzinfo or not 1 < self.rate <= 600:
            raise ValueError("expected aware UTC start and acceleration (1,600]")
        self.anchor = None
        if self.path.exists():
            self.sync(json.loads(self.path.read_text()))

    # 建立或核对双方时间基准，拒绝配置或起点不一致的会话。
    def sync(self, anchor=None):
        if anchor is None:
            anchor = self.anchor or {"epoch": time.time(), "config": self.config}
        if anchor["config"] != self.config or (self.anchor and self.anchor != anchor):
            raise ValueError("simulation epoch mismatch")
        if not self.anchor:
            self.offset = time.monotonic() - (time.time() - anchor["epoch"])
            save(self.path, anchor)
            self.anchor = anchor
        return anchor

    # 按时间基准和加速倍率计算当前模拟时刻。
    def __call__(self):
        if not self.anchor:
            raise ValueError("clock not synchronized")
        return self.start + timedelta(seconds=(time.monotonic() - self.offset) * self.rate)

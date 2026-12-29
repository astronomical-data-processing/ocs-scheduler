"""Both containers run on one host. Persist the epoch across restarts."""

import json
import time
from datetime import datetime, timedelta
from pathlib import Path

import yaml


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


class Clock:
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

    def __call__(self):
        if not self.anchor:
            raise ValueError("clock not synchronized")
        return self.start + timedelta(seconds=(time.monotonic() - self.offset) * self.rate)

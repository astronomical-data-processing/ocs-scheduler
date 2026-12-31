# 为独立 TCP 服务模拟可恢复的台站观测和结果回报。
"""Virtual station. Exposure proceeds independently of RPC and reconnects."""

import json
import logging
import os
import random
import socket
import time
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event, RLock, Thread
from uuid import uuid4

from ..aaos.protocol import receive, send
from ..aaos.session import Session
from ..clock import save

log = logging.getLogger(__name__)


# 管理单台模拟设备的本地任务状态和曝光线程。
class Device:
    # 绑定站点和时钟，从本地文件恢复设备进度。
    def __init__(self, site, clock, path):
        self.site, self.clock, self.path = site, clock, path
        self.state = json.loads(path.read_text()) if path.exists() else {}
        self.lock = RLock()
        self.wake = Event()
        self.worker = None

    # 在锁内更新并持久化设备状态。
    def update(self, **changes):
        with self.lock:
            self.state.update(changes)
            save(self.path, self.state)

    # 响应调度端的查询及控制消息。
    def callback(self, msg):
        op = msg["GENERAL-INFO"]["operate"]
        with self.lock:
            s = self.state
            if op == "query":
                d = msg["dispatch_id"]
                return {
                    "dispatch_id": d,
                    "result": s.get("result") if d == s.get("dispatch") else None,
                }
            if op == "etc":
                return {"exptime": 60, "nframes": msg["request"].get("nframes") or 1}
            if op != "control":
                raise ValueError("unknown callback")
            c = msg["command"]
            ident = c["command_id"]
            if c["action"] == "WAKEUP":
                ok = not s.get("dispatch")
                if ok:
                    self.wake.set()
            else:
                ok = bool(
                    c["action"] == "INTERRUPT"
                    and c.get("dispatch_id") == s.get("dispatch")
                    and s.get("dispatch")
                    and not s.get("result")
                )
                if ok and not s.get("stop"):
                    self.update(stop=ident)
                    log.info("INTERRUPT %s", ident)
            return {"command_id": ident, "accepted": ok}

    # 确保同一时间只有一个曝光线程运行。
    def start(self):
        if self.worker and self.worker.is_alive():
            return
        self.worker = Thread(target=self.expose, daemon=True)
        self.worker.start()

    # 推进模拟曝光并保存完成或中止的结果。
    def expose(self):
        s = self.state
        info = s["task"]["TELESCOPE-INFO"]
        start = datetime.fromisoformat(s["sent"])
        for index in range(s.get("frames", 0) + 1, info["nframes"] + 1):
            end = start + timedelta(
                seconds=self.site.setup_s + index * (info["exptime"] + self.site.readout_s)
            )
            time.sleep(max(0, (end - self.clock()).total_seconds() / self.clock.rate))
            with self.lock:
                self.update(frames=index)
                log.info("FRAME %s %s/%s", s["dispatch"], index, info["nframes"])
                if s.get("stop"):
                    break
        with self.lock:
            done = s["frames"] == info["nframes"]
            self.update(
                result={
                    "dispatch_id": s["dispatch"],
                    "task_id": s["id"],
                    "event_id": "E" + s["id"],
                    "status": "COMPLETE" if done else "INCOMPLETE",
                    "reason": "" if done else "PREEMPTED",
                    "started_at": s["sent"],
                    "ended_at": self.clock().isoformat(),
                    "actual_nframes": s["frames"],
                    "released": True,
                }
            )

    # 封装台站请求并通过当前会话发给调度器。
    def rpc(self, op, header=None, **fields):
        return self.peer.call(
            {
                "GENERAL-INFO": {"operate": op, **(header or {})},
                "TELESCOPE-INFO": {"tel_id": self.site.tel_id},
                **fields,
            }
        )

    # 根据本地进度申请任务、登记任务号或补报执行结果。
    def observe(self):
        s = self.state
        if not s.get("dispatch"):
            if not s.get("inquiry"):
                self.update(inquiry=uuid4().hex)
            task = self.rpc("request", {"request_id": s["inquiry"]})
            if task["OCS"]["action"] == "WAIT":
                reason = task["OCS"]["reason"]
                if reason in ("reconcile_dispatch", "unresolved_dispatch"):
                    log.warning("blocked pending reconciliation: %s", reason)
                else:
                    self.update(inquiry=None)
                return datetime.fromisoformat(task["OCS"]["retry_at"])
            self.update(
                task=task, dispatch=task["GENERAL-INFO"]["dispatch_id"], id=uuid4().hex, frames=0
            )
        d = s["dispatch"]
        receipt = {"dispatch_id": d, "task_id": s["id"]}
        if not s.get("sent") and not s.get("result"):
            if self.rpc("bind", receipt=receipt).get("ack") != d:
                raise ValueError("bind mismatch")
            latest = s["task"]["OCS"]["latest_start"]
            if latest and self.clock() > datetime.fromisoformat(latest):
                self.update(
                    result=dict(
                        **receipt,
                        event_id="E" + s["id"],
                        status="INCOMPLETE",
                        reason="NOT_STARTED",
                        ended_at=self.clock().isoformat(),
                        actual_nframes=0,
                        released=True,
                    )
                )
            else:
                self.update(sent=self.clock().isoformat())
                log.info("START %s %s %s", d, s["task"]["TARGET-INFO"]["targname"], s["sent"])
                self.start()
        if s.get("sent") and not s.get("confirmed"):
            if self.rpc("sent", receipt=receipt | {"dispatched_at": s["sent"]}).get("ack") != d:
                raise ValueError("sent mismatch")
            self.update(confirmed=True)
        if result := s.get("result"):
            if self.rpc("result", result=result).get("ack") != result["event_id"]:
                raise ValueError("result mismatch")
            log.info("ACK %s %s frames=%s", d, result["status"], result["actual_nframes"])
            with self.lock:
                self.state = {k: s[k] for k in ("alert", "seeded", "finished") if k in s}
                self.update()
        return self.clock()

    # 在连接期间同步设备条件并推进观测流程。
    def online(self):
        now = self.clock()
        config = self.clock.config
        base = json.loads(Path("examples/requests.json").read_text())[0]
        base.update(
            request_id=config["run"],
            start=self.clock.start.isoformat(),
            end=(self.clock.start + timedelta(seconds=config["duration_s"])).isoformat(),
        )
        if not self.state.get("seeded"):
            self.rpc("push", request=base)
            self.update(seeded=True)
        d = self.state.get("dispatch")
        if d:
            record = self.rpc("query", {"dispatch_id": d})["record"]
            if not record or record["aaos_task_id"] not in (None, self.state["id"]):
                raise ValueError("dispatch mismatch")
            if record["result"] and not self.state.get("result"):
                raise ValueError("server already settled this dispatch")
            if self.state.get("sent") and not self.state.get("result"):
                self.start()
        retry = now
        refresh = now
        next_progress = now
        while not self.peer.closed.is_set():
            now = self.clock()
            age = (now - self.clock.start).total_seconds()
            if age >= config["duration_s"] and not self.state.get("dispatch"):
                if not self.state.get("finished"):
                    self.update(finished=True)
                    log.info("NIGHT COMPLETE %s %s", config["run"], now)
                Path("/tmp/online").touch()
                self.peer.closed.wait(5)
                continue
            if now >= next_progress:
                log.info(
                    "NIGHT %s UTC=%s elapsed=%.0fs rate=%sx",
                    config["run"],
                    now,
                    age,
                    self.clock.rate,
                )
                next_progress = now + timedelta(hours=1)
            if now >= refresh:
                self.rpc(
                    "conditions",
                    conditions={
                        "observed_at": now.isoformat(),
                        "safe": True,
                        "automatic": True,
                        "idle": not self.state.get("dispatch"),
                        "cloud_pct": 5,
                    },
                )
                refresh = now + timedelta(seconds=10)
                Path("/tmp/online").touch()
            delay = config.get("alert_after_s")
            if delay is not None and age >= delay and not self.state.get("alert"):
                alert = base | {
                    "request_id": config["run"] + "-L0",
                    "level": "L0",
                    "target": "L0-M31",
                    "alert_id": config["run"] + "-alert",
                    "samples": 1,
                    "nframes": 1,
                    "alert_received_at": (self.clock.start + timedelta(seconds=delay)).isoformat(),
                }
                self.rpc("push", request=alert)
                self.update(alert=True)
            if now >= retry or self.wake.is_set():
                self.wake.clear()
                retry = self.observe()
                if not self.state.get("dispatch") and retry <= self.clock():
                    refresh = self.clock()
            self.wake.wait(min(0.1, 2 / self.clock.rate))


# 启动独立虚拟台站，维护连接并在断线后恢复通信。
def run(site, clock, args):
    device = Device(site, clock, args.state / "device.json")
    delay = 1
    while True:
        try:
            with socket.create_connection((args.host, args.port), timeout=5) as sock:
                send(
                    sock,
                    {
                        "v": 1,
                        "kind": "hello",
                        "run": clock.config["run"],
                        "key": os.environ["AAOS_KEY"],
                        "tel_id": site.tel_id,
                    },
                )
                welcome = receive(sock)
                if (
                    welcome.get("kind") != "welcome"
                    or welcome.get("v") != 1
                    or not welcome.get("anchor")
                ):
                    raise ValueError("invalid handshake")
                clock.sync(welcome["anchor"])
                device.peer = Session(sock, device.callback)
                log.info("ONLINE %s session=%s", clock(), welcome["session"])
                delay = 1
                try:
                    device.online()
                finally:
                    device.peer.close()
        except (OSError, ValueError, KeyError) as exc:
            log.warning("reconnecting: %s", exc)
        time.sleep(delay + random.random() / 4)
        delay = min(30, delay * 2)

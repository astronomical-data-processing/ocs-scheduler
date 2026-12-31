# 模拟地平式望远镜的观测、定时轮询和断线后结果补报。
"""Virtual AAOS. Keep advancing the axes and detector even with TCP down."""

import logging
import os
import socket
import time
from pathlib import Path
from uuid import uuid4

from ..aaos.protocol import receive, send
from ..aaos.session import Session
from .motion import inspect, position
from .store import ROOT, active, event, iso, now, read, write

log = logging.getLogger(__name__)


# 收到 L0 通知后判断当前帧能否在下次轮询前读完，不再开始新曝光。
def stop_frame(job, t, deadline, readout):
    """Last frame we can read before the next slot. Never begin another exposure."""
    first = job["start"] + job["motion"]["slew"] + job["motion"]["settle"]
    if t < first:
        return 0
    step = job["r"]["exptime"] + readout
    done = int((t - first) / step)
    return min(job["r"]["nframes"], done + int(first + (done + 1) * step <= deadline))


# 维护单个模拟夜的设备状态、执行进度和调度连接。
class Instrument:
    # 加载该夜配置和持久化的设备进度。
    def __init__(self, site, args, run):
        self.site, self.args = site, args
        self.folder = ROOT / run
        self.cfg = read(self.folder / "night")
        self.path = self.folder / "device"
        self.s = read(self.path, {"pose": [180, 45]})

        self.peer = None
        self.connect_at = 0
        self.backoff = 1
        self.connected = None

    # 合并状态变化并保存，供断线或进程重启后恢复。
    def save(self, **fields):
        self.s.update(fields)
        write(self.path, self.s)

    # 应答任务结果和曝光参数查询，拒绝推送式控制指令。
    def callback(self, msg):
        job = self.s.get("job")
        op = msg["GENERAL-INFO"]["operate"]
        if op == "query":
            d = msg["dispatch_id"]
            return {
                "dispatch_id": d,
                "result": self.s.get("result") if job and d == job["dispatch"] else None,
            }
        if op == "etc":
            return {"exptime": 60, "nframes": 1}
        raise ValueError("polling station does not accept push control")

    # 建立到调度器的 TCP 连接并完成会话握手。
    def connect(self):
        sock = socket.create_connection((self.args.host, self.args.port), timeout=3)
        try:
            send(
                sock,
                {
                    "kind": "hello",
                    "v": 1,
                    "tel_id": self.site.tel_id,
                    "key": os.environ["AAOS_KEY"],
                    "run": self.cfg["run"],
                },
            )
            welcome = receive(sock)
            if welcome["kind"] != "welcome":
                raise ValueError("handshake")
            self.peer = Session(sock, self.callback)

            self.backoff = 1
        except Exception:
            sock.close()
            raise

    # 封装 AAOS 操作及望远镜标识并等待调度器回复。
    def rpc(self, op, **fields):
        header = {"operate": op}
        if op == "poll":
            header["request_id"] = self.s["inquiry"]
        reply = self.peer.call(
            {
                "GENERAL-INFO": header,
                "TELESCOPE-INFO": {"tel_id": self.cfg["tel"]},
                "pose": self.s["pose"],
                **fields,
            }
        )
        return reply

    # 按模拟时间推进转向和曝光，处理故障、中断与完成。
    def advance(self, t, c):
        j = self.s.get("job")
        faults = c["faults"]
        if not j or self.s.get("result"):
            return
        r = j["r"]
        self.s["pose"] = position(self.cfg["sky"], j, t)
        first = j["start"] + j["motion"]["slew"] + j["motion"]["settle"]
        step = r["exptime"] + self.cfg["readout"]
        done = min(r["nframes"], max(0, int((t - first) / step)))
        reason = ""
        if c.get("closing"):
            reason = "MANUAL"
        elif "weather" in faults:
            reason = "WEATHER"
        elif "safe" in faults:
            reason = "EQUIPMENT"
        elif c["fail"] != self.s.get("failed") and c["fail"]:
            typ = c["fail"].split(":")[0]
            if typ == "slew" and t < first or typ == "expose" and t >= first:
                reason = typ.upper() + "_FAILED"
                self.save(failed=c["fail"])
        if "stopAt" in j and done >= j["stopAt"]:
            done = j["stopAt"]
            reason = reason or "PREEMPTED"
        if done != self.s["frames"]:
            for k in range(self.s["frames"] + 1, done + 1):
                event(self.folder, first + k * step, "frame", id=r["id"], num=k)
            self.save(frames=done)
        complete = done == r["nframes"]
        if complete or reason:
            result = {
                "dispatch_id": j["dispatch"],
                "task_id": j["task"],
                "event_id": "E" + j["task"],
                "actual_nframes": done,
                "status": "COMPLETE" if complete else "INCOMPLETE",
                "reason": "" if complete else reason,
                "released": True,
                "started_at": iso(self.cfg, j["start"]),
                "ended_at": iso(self.cfg, t),
            }
            self.save(result=result)
            event(self.folder, t, "finish", id=r["id"], result=result, pose=self.s["pose"])

    # 在轮询时刻同步设备状态和结果，处理新任务或 L0 提示。
    def network(self, t, c):
        s = self.s
        closing = c.get("closing") or t >= c["duration"]
        if not closing and (not c["rate"] or t < s.get("next_poll", 0)):
            return
        interval = self.cfg["poll_s"]
        future = (int(t // interval) + 1) * interval
        # Persist the slot before sending so reconnects cannot create extra polls.
        inquiry = s.get("inquiry") or uuid4().hex
        self.save(inquiry=inquiry, next_poll=future)
        job = s.get("job")
        pending = s.get("result")
        current = receipt = None
        next_pose = s["pose"]
        if job and not job.get("not_started"):
            receipt = {
                "dispatch_id": job["dispatch"],
                "task_id": job["task"],
                "dispatched_at": iso(self.cfg, job["start"]),
            }
            if not pending:
                current = {
                    "dispatch_id": job["dispatch"],
                    "id": job["r"]["id"],
                    "frames": s["frames"],
                    "end": job["end"],
                }
                next_pose = position(self.cfg["sky"], job, min(future, job["end"]))
        safe = not set(c["faults"]).intersection(("weather", "safe"))
        reply = self.rpc(
            "poll",
            conditions={
                "observed_at": iso(self.cfg, t),
                "safe": safe,
                "automatic": True,
                "idle": not current,
                "cloud_pct": c["cloud"],
            },
            current=current,
            receipt=receipt,
            result=pending,
            next_pose=next_pose,
            next_poll=future,
            closing=bool(closing),
        )
        if pending:
            if reply.get("ack") != pending["event_id"]:
                raise ValueError("result mismatch")
            event(self.folder, now(read(self.folder / "control")), "ack", id=job["r"]["id"])
        action = reply["OCS"]["action"]
        n = now(read(self.folder / "control"))
        if action == "L0_AVAILABLE" and current and job["r"]["level"] == "normal":
            self.advance(n, c)
            if not s.get("result") and "stopAt" not in job:
                job["stopAt"] = stop_frame(job, n, future, self.cfg["readout"])
                self.save(job=job)
                event(
                    self.folder,
                    n,
                    "control",
                    action="L0_AVAILABLE",
                    id=reply["OCS"]["target"],
                    stopAt=job["stopAt"],
                )
                self.advance(n, c)
        if action != "TASK":
            if action not in ("L0_AVAILABLE", "CONTINUE", "WAIT"):
                raise ValueError("unknown scheduling response")
            if pending:
                self.save(job=None, result=None, inquiry=None)
            else:
                self.save(inquiry=None)
            return
        if current:
            raise ValueError("duplicate dispatch")
        d = reply["GENERAL-INFO"]["dispatch_id"]
        r = reply["record"]
        state = read(self.folder / "control")
        check = inspect(self.cfg, r, n, s["pose"], state["cloud"])
        if (
            check["why"]
            or closing
            or state.get("closing")
            or set(state["faults"]) & {"weather", "safe"}
        ):
            result = {
                "dispatch_id": d,
                "task_id": inquiry,
                "event_id": "E" + inquiry,
                "status": "INCOMPLETE",
                "actual_nframes": 0,
                "reason": "NOT_STARTED",
                "released": True,
                "ended_at": iso(self.cfg, n),
            }
            self.save(
                job={"dispatch": d, "task": inquiry, "r": r, "not_started": True},
                result=result,
                inquiry=None,
            )
            return
        job = {
            "dispatch": d,
            "task": inquiry,
            "r": r,
            "start": n,
            "motion": check["motion"],
            "end": n + check["span"],
        }
        self.save(job=job, frames=0, result=None, inquiry=None)
        event(self.folder, n, "job", job=job)

    # 在本观测夜内持续推进设备并维护网络连接。
    def loop(self):
        while active() == self.cfg["run"]:
            Path("/tmp/online").touch()
            c = read(self.folder / "control")
            t = now(c)
            if c["rate"] or c.get("closing") or c["faults"]:
                self.advance(t, c)
            if c.get("closing") and not self.s.get("job") and not self.s.get("inquiry"):
                self.save(finished=True)
                time.sleep(0.1)
                continue
            if "tcp" in c["faults"] and self.peer:
                self.peer.close()
            if self.peer and self.peer.closed.is_set():
                self.peer = None
            try:
                if (
                    not self.peer
                    and "tcp" not in c["faults"]
                    and time.monotonic() >= self.connect_at
                ):
                    self.connect()
                if not self.peer and t >= self.s.get("next_poll", 0):
                    interval = self.cfg["poll_s"]
                    self.save(next_poll=(int(t // interval) + 1) * interval)
                if self.connected != bool(self.peer):
                    self.connected = bool(self.peer)
                    event(self.folder, t, "link", online=self.connected)
                if self.peer:
                    if t >= c["duration"] and not self.s.get("job") and not self.s.get("inquiry"):
                        if not self.s.get("finished"):
                            self.save(finished=True)
                            event(self.folder, t, "end")
                        time.sleep(0.5)
                        continue
                    self.network(t, c)
            except (OSError, KeyError, ValueError):
                log.exception("station RPC")
                if self.peer:
                    self.peer.close()
                self.connect_at = time.monotonic() + self.backoff
                self.backoff = min(30, self.backoff * 2)
            time.sleep(0.025)
        if self.peer:
            self.peer.close()


# 跟踪当前观测夜，切换时为新一夜启动对应的虚拟设备。
def run(site, args):
    while True:
        run_id = active()
        Path("/tmp/online").touch()
        if run_id and "poll_s" in read(ROOT / run_id / "night"):
            Instrument(site, args, run_id).loop()
        else:
            time.sleep(0.5)

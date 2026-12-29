"""Virtual AAOS. Keep advancing the axes and detector even with TCP down."""

import logging
import os
import socket
import time
from pathlib import Path
from threading import Event
from uuid import uuid4

from ..aaos.protocol import receive, send
from ..aaos.session import Session
from .motion import position, slew
from .store import ROOT, active, alerts, event, iso, now, read, write

log = logging.getLogger(__name__)


class Instrument:
    def __init__(self, site, args, run):
        self.site, self.args = site, args
        self.folder = ROOT / run
        self.cfg = read(self.folder / "night")
        self.path = self.folder / "device"
        self.s = read(self.path, {"pose": [180, 45], "auto": 0, "manual": 0, "faults": []})
        self.alerts = alerts(self.cfg)
        self.stop = Event()
        self.peer = None
        self.connect_at = self.refresh = self.retry = 0
        self.backoff = 1
        self.connected = None

    def save(self, **fields):
        self.s.update(fields)
        write(self.path, self.s)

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
        c = msg["command"]
        if c["action"] == "WAKEUP":
            self.retry = 0
            ok = not job
        else:
            ok = bool(job and not self.s.get("result") and c["dispatch_id"] == job["dispatch"])
            if ok:
                self.stop.set()
        return {"command_id": c["command_id"], "accepted": ok}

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
            self.refresh = 0
            self.backoff = 1
        except Exception:
            sock.close()
            raise

    def rpc(self, op, **fields):
        header = {"operate": op}
        if op == "request":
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
        if self.stop.is_set() and "stopAt" not in j:
            j["stopAt"] = 0 if t < first else min(r["nframes"], done + 1)
            self.save(job=j)
        if "stopAt" in j and done >= j["stopAt"]:
            done = j["stopAt"]
            reason = "PREEMPTED"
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

    def network(self, t, c):
        s = self.s
        if s.get("job"):
            j = s["job"]
            if not s.get("sent"):
                self.rpc(
                    "sent",
                    receipt={
                        "dispatch_id": j["dispatch"],
                        "task_id": j["task"],
                        "dispatched_at": iso(self.cfg, j["start"]),
                    },
                )
                self.save(sent=True)
            if s.get("result"):
                if self.rpc("result", result=s["result"]).get("ack") != s["result"]["event_id"]:
                    raise ValueError("result mismatch")
                event(self.folder, t, "ack", id=j["r"]["id"])
                self.stop.clear()
                self.save(job=None, result=None, sent=False, inquiry=None)
                self.refresh = 0
        if c.get("closing"):
            if not self.s.get("job"):
                self.save(finished=True)
            return
        safe = not set(c["faults"]).intersection(("weather", "safe"))
        if t >= self.refresh or self.last_conditions != (safe, c["cloud"]):
            self.rpc(
                "conditions",
                conditions={
                    "observed_at": iso(self.cfg, t),
                    "safe": safe,
                    "automatic": True,
                    "idle": not s.get("job"),
                    "cloud_pct": c["cloud"],
                },
            )
            self.last_conditions = (safe, c["cloud"])
            self.refresh = t + 10
        for source, queue, key in [("自动", self.alerts, "auto"), ("手动", c["manual"], "manual")]:
            while s[key] < len(queue) and queue[s[key]]["start"] <= t:
                self.rpc("alert", r=queue[s[key]], source=source)
                self.save(**{key: s[key] + 1})
        if s.get("job") or not safe or t < self.retry or not c["rate"] or t >= c["duration"]:
            return
        if not s.get("inquiry"):
            self.save(inquiry=uuid4().hex)
        answer = self.rpc("request")
        if answer["OCS"]["action"] == "WAIT":
            self.retry = t + 30
            self.save(inquiry=None)
            return
        d = answer["GENERAL-INFO"]["dispatch_id"]
        ident = s["inquiry"]
        if self.rpc("bind", receipt={"dispatch_id": d, "task_id": ident}).get("ack") != d:
            raise ValueError("binding mismatch")
        r = answer["record"]
        n = now(read(self.folder / "control"))
        m = slew(self.cfg["sky"], n, s["pose"], r)
        end = n + m["slew"] + m["settle"] + (r["exptime"] + self.cfg["readout"]) * r["nframes"]
        if end > r["end"]:
            self.rpc(
                "result",
                result={
                    "dispatch_id": d,
                    "task_id": ident,
                    "event_id": "E" + ident,
                    "status": "INCOMPLETE",
                    "actual_nframes": 0,
                    "reason": "NOT_STARTED",
                    "released": True,
                    "ended_at": iso(self.cfg, n),
                },
            )
            self.save(inquiry=None)
            return
        job = {"dispatch": d, "task": ident, "r": r, "start": n, "motion": m, "end": end}
        self.save(job=job, frames=0)
        event(self.folder, n, "job", job=job)
        self.refresh = 0

    def loop(self):
        self.last_conditions = None
        while active() == self.cfg["run"]:
            Path("/tmp/online").touch()
            c = read(self.folder / "control")
            t = now(c)
            if c["rate"] or c.get("closing") or c["faults"]:
                self.advance(t, c)
            if c.get("closing") and not self.s.get("job"):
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
                if self.connected != bool(self.peer):
                    self.connected = bool(self.peer)
                    event(self.folder, t, "link", online=self.connected)
                if self.peer:
                    if t >= c["duration"] and not self.s.get("job"):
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


def run(site, args):
    while True:
        run_id = active()
        Path("/tmp/online").touch()
        if run_id:
            Instrument(site, args, run_id).loop()
        else:
            time.sleep(0.5)

# 为两个可视化页面提供静态资源、事件回放、实时预测和模拟控制接口。
"""LAN-only console. Static assets, incremental event stream and simulator commands."""

import json
import logging
import random
import secrets
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import yaml

from ..models import Site
from .motion import point, project, sky, sky_grid
from .store import ROOT, active, event, now, read, target, write

lock = threading.Lock()
site = Site(**yaml.safe_load(Path("config/scheduler.yaml").read_text()))
STATIC = Path("/app/public")


# 读取数值参数并检查允许范围。
def limit(d, key, lo, hi):
    val = float(d[key])
    if not lo <= val <= hi:
        raise ValueError(key)
    return val


# 创建模拟夜配置、初始时钟和共享状态。
def start(data):
    run = uuid4().hex[:12]
    epoch = datetime.fromisoformat(data["date"] + "T" + data["hour"] + ":00+08:00").timestamp()
    rate = limit(data, "rate", 1, 120)
    cfg = {
        "run": run,
        "tel": secrets.randbelow(3000000000) + 100000,
        "seed": secrets.randbits(32),
        "epoch": epoch,
        "duration": limit(data, "hours", 1, 16) * 3600,
        "readout": site.readout_s,
        "urgency": site.urgency_step_s,
        "sun": site.max_sun_alt,
        "maxAlt": site.max_alt,
        "lat": site.lat,
        "lon": site.lon,
        "rates": [limit(data, k, 0, 12) for k in ("L0", "L1", "L2")],
    }
    rt = yaml.safe_load(Path("config/realtime.yaml").read_text())
    cfg.update(rt, batch=data.get("batch", "").strip(), count=int(limit(data, "count", 1, 300)))
    if (
        type(cfg["poll_s"]) is not int
        or not 1 <= cfg["poll_s"] <= 3600
        or type(cfg["candidates"]) is not int
        or cfg["candidates"] < 1
    ):
        raise ValueError("轮询周期或候选数量无效")
    w = cfg["weights"]
    if (
        set(w) != {"order", "slew", "urgency", "quality"}
        or not all(0 <= v <= 1 for v in w.values())
        or abs(sum(w.values()) - 1) > 1e-8
    ):
        raise ValueError("四项权重之和应为 1")
    folder = ROOT / run
    folder.mkdir()
    write(ROOT / "prepare", cfg)
    for _ in range(150):
        if response := read(folder / "input"):
            if "error" in response:
                raise ValueError(response["error"])
            cfg["items"] = response["items"]
            break
        time.sleep(0.1)
    else:
        raise ValueError("数据库上游未响应")
    cfg["sky"] = sky_grid(site, epoch, cfg["duration"])
    if previous := active():
        old = ROOT / previous
        ctrl = read(old / "control")
        original = ctrl.copy()
        frozen = now(ctrl)
        ctrl.update(at=frozen, rate=0, closing=True, faults=[])
        write(old / "control", ctrl)
        for _ in range(120):
            if read(old / "device", {}).get("finished"):
                break
            time.sleep(0.1)
        else:
            write(old / "control", original)
            raise ValueError("旧场次未结清，请检查设备与连接")
        event(old, frozen, "archive")
    write(folder / "night", cfg)
    c = {
        "at": 0,
        "wall": time.time(),
        "duration": cfg["duration"],
        "rate": rate,
        "manual": [],
        "faults": [],
        "cloud": 5,
        "fail": None,
    }
    write(folder / "control", c)
    event(folder, 0, "start", rate=rate)
    write(ROOT / "active", run)
    return run


# 串行处理模拟控制指令并更新对应的观测夜状态。
def command(d):
    with lock:
        run = active()
        if d.get("run") != run:
            raise ValueError("当前场次已变化，请刷新")
        op = d["op"]
        if op == "new":
            return {"run": start(d)}
        folder = ROOT / run
        c = read(folder / "control")
        t = now(c)
        if t >= c["duration"] and not (op == "fault" and d["value"] == "clear"):
            raise ValueError("该场已结束，请新建模拟夜")
        if op == "rate":
            c.update(at=t, wall=time.time(), rate=limit(d, "value", 0, 120))
        elif op == "alert":
            if d["level"] not in ("L0", "L1", "L2"):
                raise ValueError("level")
            r = target(c, random.Random(), "M" + uuid4().hex[:6], d["level"], t)
            if d.get("ra") != "":
                r.update(ra=limit(d, "ra", 0, 359.999999), dec=limit(d, "dec", -90, 90))
            if t + 1 >= c["duration"]:
                raise ValueError("观测夜即将结束")
            c["manual"].append(r)
        elif op == "cloud":
            c["cloud"] = limit(d, "value", 0, 100)
        elif op == "fault":
            f = d["value"]
            if f in ("slew", "expose"):
                c["fail"] = f + ":" + uuid4().hex
            elif f == "clear":
                c.update(faults=[], fail=None, cloud=5)
            elif f in ("safe", "tcp", "weather"):
                c["faults"] = sorted(set(c["faults"]) ^ {f})
            else:
                raise ValueError("fault")
        else:
            raise ValueError("command")
        write(folder / "control", c)
        event(
            folder,
            t,
            "command",
            op=op,
            value=d.get("value", d.get("level")),
            cloud=c["cloud"],
            faults=c["faults"],
            rate=c["rate"],
        )
        return {"ok": True}


# 从指定字节偏移读取增量事件，供网页继续同步。
def tail(folder, offset):
    with (folder / "events").open("rb") as f:
        f.seek(offset)
        raw = f.read()
    # 仅推进到最后一个换行符，正在写入的事件留到下一次读取。
    complete = raw[: raw.rfind(b"\n") + 1]
    return [json.loads(x) for x in complete.splitlines()], offset + len(complete)


# 根据最新观测事件更新剩余时间的预测轨道。
def predict():
    run = None
    while True:
        time.sleep(0.6)
        try:
            if not active():
                continue
            if run != active():
                run = active()
                folder = ROOT / run
                cfg = read(folder / "night")
                index = 0
                queue = {r["id"]: r for r in cfg["items"]}
                pose = [180, 45]
                job = None
                blocked = False
            if "poll_s" not in cfg:
                continue
            changes, index = tail(folder, index)
            dirty = False
            for ev in changes:
                kind = ev["kind"]
                if kind in ("poll", "frame", "forecast", "link", "end", "archive"):
                    continue
                dirty = True
                if kind == "decision":
                    queue = {r["id"]: r for r in ev["rows"]}
                    pose = ev["pose"]
                if kind == "alert":
                    queue[ev["r"]["id"]] = ev["r"]
                if kind == "job":
                    job = ev["job"]
                    queue.pop(job["r"]["id"], None)
                if kind == "finish":
                    pose = ev["pose"]
                    job = None
                if kind == "control" and ev["action"] == "L0_AVAILABLE" and job:
                    job = job | {
                        "end": job["start"]
                        + job["motion"]["slew"]
                        + job["motion"]["settle"]
                        + ev["stopAt"] * (job["r"]["exptime"] + cfg["readout"])
                    }
                if kind == "command":
                    blocked = bool(set(ev["faults"]) & {"weather", "safe"})
            if not dirty:
                continue
            c = read(folder / "control")
            t = now(c)
            begin = max(t, job["end"]) if job else t
            origin = point(sky(cfg["sky"], begin), job["r"]) if job else pose
            blocks = [] if blocked else project(cfg, queue.values(), begin, origin, c["cloud"])
            after, _ = tail(folder, index)
            if not any(
                e["kind"] in ("job", "finish", "alert", "command", "decision") for e in after
            ):
                event(folder, now(read(folder / "control")), "forecast", blocks=blocks)
        except Exception:
            logging.getLogger(__name__).exception("prediction")


# 处理控制台页面及模拟数据的 HTTP 请求。
class API(BaseHTTPRequestHandler):
    # 关闭默认访问日志，避免频繁轮询刷屏。
    def log_message(self, *args):
        pass

    # 按指定状态码和内容类型发送 JSON 或二进制响应。
    def respond(self, data, code=200, mime="application/json"):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(data)

    # 按请求路径返回页面资源、运行状态或事件数据。
    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/api":
            args = parse_qs(url.query)
            run = args.get("run", [active()])[0]
            runs = sorted(
                [x.name for x in ROOT.iterdir() if (x / "night").is_file()],
                key=lambda x: (ROOT / x / "night").stat().st_mtime,
                reverse=True,
            )
            if run not in runs:
                return self.respond({"error": "unknown run"}, 404)
            folder = ROOT / run
            c = read(folder / "control")
            start = (
                int(args.get("offset", ["0"])[0]) if args.get("offset", ["0"])[0].isdigit() else 0
            )
            if start and start > (folder / "events").stat().st_size:
                start = 0
            events, index = tail(folder, start)
            return self.respond(
                {
                    "run": run,
                    "runs": runs,
                    "active": active(),
                    "time": now(c),
                    "rate": c["rate"],
                    "offset": index,
                    "cfg": read(folder / "night") if not start else None,
                    "events": events,
                }
            )
        path = (
            "index.html" if url.path in ("/", "/telescope", "/scheduler") else url.path.lstrip("/")
        )
        file = (STATIC / path).resolve()
        if file.is_relative_to(STATIC) and file.is_file():
            return self.respond(
                file.read_bytes(),
                mime={
                    ".html": "text/html; charset=utf-8",
                    ".js": "text/javascript",
                    ".css": "text/css",
                }.get(file.suffix, "application/octet-stream"),
            )
        self.send_error(404)

    # 校验控制请求并返回命令执行结果。
    def do_POST(self):
        if (
            self.path != "/api"
            or self.headers.get("Origin") != "http://" + self.headers.get("Host", "")
            or self.headers.get("Content-Type") != "application/json"
            or self.headers.get("X-OCS") != "control"
        ):
            return self.send_error(403)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 4096:
                raise ValueError("size")
            data = json.loads(self.rfile.read(size))
            self.respond(command(data))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            self.respond({"error": str(exc)}, 400)


if __name__ == "__main__":
    if not active() or (
        "poll_s" not in read(ROOT / active() / "night")
        and read(ROOT / active() / "device", {}).get("finished")
    ):
        start(
            {
                "date": "2026-12-14",
                "hour": "20:00",
                "hours": 10,
                "rate": 10,
                "count": 100,
                "L0": 0.3,
                "L1": 0.5,
                "L2": 1,
            }
        )
    threading.Thread(target=predict, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8080), API).serve_forever()

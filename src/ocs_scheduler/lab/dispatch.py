"""Live single-station adapter. PostgreSQL owns dispatch identity and settlement."""

from datetime import UTC, datetime, timedelta

from ..aaos.protocol import handle
from ..aaos.siu import encode
from ..aaos.station import adapter
from ..data.database import Database
from ..models import ObservationRequest
from ..scheduler import Scheduler
from .motion import choose, inspect
from .store import ROOT, active, event, iso, now, read


def request(cfg, r):
    return ObservationRequest(
        request_id=r["id"],
        target=r["id"],
        level=r["level"],
        start=iso(cfg, r["start"]),
        end=iso(cfg, r["end"]),
        ra=r["ra"],
        dec=r["dec"],
        exptime=r["exptime"],
        nframes=r["nframes"],
        filter=r["filter"],
        priority=r["priority"],
        max_cloud_pct=r["cloud"],
        min_moon_sep=r["moon"],
        allow_partial=True,
        alert_received_at=iso(cfg, r["start"]) if r["level"] != "normal" else None,
    )


class Live:
    def __init__(self, site, dsn):
        self.site, self.dsn = site, dsn

    def session(self, run, peer):
        if active() != run:
            raise ValueError("obsolete night")
        self.folder = ROOT / run
        self.cfg = read(self.folder / "night")
        self.base = datetime.fromtimestamp(self.cfg["epoch"], UTC)
        # A unique virtual instrument per run keeps existing task keys and old runs intact.
        site = self.site.model_copy(update={"tel_id": self.cfg["tel"]})
        self.scheduler = Scheduler(
            site, Database(self.dsn, site.tel_id), self.clock, adapter(peer, site.tel_id)
        )
        self.scheduler.submit([request(self.cfg, r) for r in self.cfg["items"]])
        self.orders = {x["id"]: i for i, x in enumerate(self.cfg["plan"])}
        self.pose = [180, 45]

    def clock(self):
        return self.base + timedelta(seconds=self.elapsed())

    def elapsed(self):
        return now(read(self.folder / "control"))

    def items(self, repo):
        items = repo.candidates()
        rows = []
        for item in items:
            rows.append(self.record(item))
        return items, rows

    def record(self, item):
        r = item.request
        return {
            "id": r.request_id,
            "level": r.level,
            "ra": r.ra,
            "dec": r.dec,
            "filter": r.filter,
            "start": (max(r.start, item.ready_at) - self.base).total_seconds(),
            "end": (r.deadline - self.base).total_seconds(),
            "priority": r.priority,
            "bonus": item.bonus,
            "qid": item.qid,
            "nframes": item.remaining,
            "exptime": r.exptime,
            "cloud": r.max_cloud_pct,
            "minAlt": r.min_alt,
            "moon": r.min_moon_sep,
            "air": r.max_airmass,
            "order": self.orders.get(r.request_id, 999999),
        }

    def dispatch(self, msg):
        if active() != self.cfg["run"]:
            raise ValueError("obsolete night")
        s = self.scheduler
        op = msg["GENERAL-INFO"]["operate"]
        if op not in ("request", "conditions", "alert"):
            return handle(s, msg)
        self.pose = msg["pose"]
        if op == "alert":
            r = msg["r"]
            if s.submit([request(self.cfg, r)]):
                event(self.folder, self.elapsed(), "alert", r=r, source=msg["source"])
        if op == "conditions":
            from ..models import Conditions

            s.observe_conditions(Conditions.model_validate(msg["conditions"]))
        t = self.elapsed()
        with s.db.transaction() as repo:
            ctx = s.context(repo)
            c = ctx.conditions
            if op == "request" and (
                previous := s.replay(repo, msg["GENERAL-INFO"]["request_id"], ctx)
            ):
                answer = encode(previous, s.site)
                if answer["OCS"]["action"] == "TASK":
                    answer["record"] = self.record(previous.item)
                return answer
            task = repo.active()
            if op != "request" and not task and op == "conditions":
                return {"ack": op}
            repo.refresh(ctx.now, s.site)
            items, rows = self.items(repo)
            if op == "request":
                from ..algorithm.constraints import unavailable

                why = unavailable(ctx) or ("未结派发" if task else None)
                if why:
                    pick, details = None, {}
                else:
                    pick, details, why = choose(self.cfg, rows, t, self.pose, c.cloud_pct)
                if pick:
                    item = items[rows.index(pick)]
                    task = repo.dispatch(
                        item,
                        msg["GENERAL-INFO"]["request_id"],
                        ctx,
                        why,
                        span=timedelta(seconds=details[pick["id"]]["span"]),
                    )
                    response = encode(task, s.site) | {"record": pick}
                else:
                    response = {"OCS": {"action": "WAIT", "retry_at": iso(self.cfg, t + 30)}}
                audit = {
                    "pose": self.pose,
                    "cloud": c.cloud_pct if c else None,
                    "pick": pick and pick["id"],
                    "reason": why,
                    "details": details,
                    "rows": rows,
                }
                repo.event("decision", {"t": t, **audit})
        if op == "request":
            event(self.folder, t, "decision", **audit)
            return response
        if c and c.safe and (not task or task.item.request.level == "normal"):
            for r in rows:
                if r["level"] != "L0" or inspect(self.cfg, r, t, self.pose, c.cloud_pct)["why"]:
                    continue
                cmd = {"action": "INTERRUPT" if task else "WAKEUP", "qid": r["qid"]}
                if task:
                    cmd["dispatch_id"] = task.dispatch_id
                cmd["command_id"] = f"{cmd['action']}-{cmd.get('dispatch_id', 'idle')}-{r['qid']}"
                if getattr(self, "accepted", None) != cmd["command_id"]:
                    reply = s.call("control", command=cmd)
                    if reply.get("accepted") and reply.get("command_id") == cmd["command_id"]:
                        self.accepted = cmd["command_id"]
                        event(
                            self.folder, self.elapsed(), "control", action=cmd["action"], id=r["id"]
                        )
                break
        return {"ack": op}

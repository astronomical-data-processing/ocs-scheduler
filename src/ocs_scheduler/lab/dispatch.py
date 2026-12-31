# 实现 AAOS 定时轮询入口，在数据库事务中完成实时选源与派发。
"""Live single-station adapter. PostgreSQL owns dispatch identity and settlement."""

from datetime import UTC, datetime, timedelta

from ..aaos.siu import encode
from ..aaos.station import adapter
from ..algorithm.constraints import unavailable
from ..data.database import Database
from ..models import Conditions, ObservationContext, TaskResult
from ..scheduler import Scheduler
from .motion import choose, inspect
from .store import ROOT, active, event, now, read
from .upstream import normalize, request


# 管理当前模拟夜的调度上下文与轮询请求。
class Live:
    # 保存站点配置和数据库连接信息。
    def __init__(self, site, dsn):
        self.site, self.dsn = site, dsn

    # 核对观测夜，绑定台站连接并载入上游冻结的目标顺序。
    def session(self, run, peer):
        if active() != run:
            raise ValueError("obsolete night")
        self.folder = ROOT / run
        self.cfg = read(self.folder / "night")
        if "poll_s" not in self.cfg:
            raise ValueError("archive only")
        self.base = datetime.fromtimestamp(self.cfg["epoch"], UTC)
        # A unique virtual instrument per run keeps existing task keys and old runs intact.
        site = self.site.model_copy(update={"tel_id": self.cfg["tel"]})
        self.scheduler = Scheduler(
            site, Database(self.dsn, site.tel_id), self.clock, adapter(peer, site.tel_id)
        )
        with self.scheduler.db.transaction() as repo:
            repo.cur.execute(
                "SELECT items FROM ocs.nights WHERE run=%s AND tel_id=%s", (run, site.tel_id)
            )
            rows = repo.cur.fetchone()["items"]
            self.orders = {r["id"]: r["order"] for r in rows}
            for r in rows:
                repo.ingest(request(self.cfg, r), self.clock())

    # 把本夜已过秒数换算为绝对观测时间。
    def clock(self):
        return self.base + timedelta(seconds=self.elapsed())

    # 读取共享时钟，返回自开夜以来的模拟秒数。
    def elapsed(self):
        return now(read(self.folder / "control"))

    # 读取候选队列并生成与之逐项对应的评分输入。
    def items(self, repo):
        items = repo.candidates()
        rows = []
        for item in items:
            rows.append(self.record(item))
        return items, rows

    # 把队列项转换为包含时间窗口、约束和上游顺序的目标记录。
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

    # 读取未处理的 ToO 告警，校验入队并记录处理结果。
    def ingest_alerts(self, repo, at):

        repo.cur.execute(
            """SELECT alert_id,payload,source FROM ocs.incoming_alerts
            WHERE run=%s AND outcome IS NULL ORDER BY received_at,alert_id FOR UPDATE""",
            (self.cfg["run"],),
        )
        accepted = []
        for entry in repo.cur.fetchall():
            key = entry["alert_id"]
            try:
                r = normalize(self.cfg, entry["payload"] | {"id": key}, self.site)
                if r["level"] == "normal" or r["id"] != key or key in self.orders:
                    raise ValueError("invalid alert")
                if repo.ingest(request(self.cfg, r), at):
                    accepted.append(
                        (r, {"auto": "自动", "manual": "手动"}.get(entry["source"], "上游"))
                    )
                outcome = "accepted"
            except (ValueError, KeyError, TypeError, OverflowError):
                outcome = "rejected"
            repo.cur.execute(
                "UPDATE ocs.incoming_alerts SET outcome=%s WHERE run=%s AND alert_id=%s",
                (outcome, self.cfg["run"], key),
            )
        return accepted

    # 处理一次轮询，核对在途任务和回报，再决定继续、提示 L0、等待或派发。
    def dispatch(self, msg):
        header = msg["GENERAL-INFO"]
        if (
            active() != self.cfg["run"]
            or header["operate"] != "poll"
            or msg["TELESCOPE-INFO"]["tel_id"] != self.cfg["tel"]
        ):
            raise ValueError("wrong station or operation")
        inquiry = header["request_id"]
        if not isinstance(inquiry, str) or not inquiry or len(inquiry) > 64:
            raise ValueError("invalid inquiry")
        c = Conditions.model_validate(msg["conditions"])
        for angles in (msg["pose"], msg["next_pose"]):
            if len(angles) != 2 or not 0 <= angles[0] < 360 or not -90 <= angles[1] <= 90:
                raise ValueError("invalid pose")
        pose = msg["pose"]
        result = TaskResult.model_validate(msg["result"]) if msg.get("result") else None
        current = msg.get("current")
        if c.idle == bool(current) or (current and result):
            raise ValueError("inconsistent station snapshot")
        t = self.elapsed()
        at = self.base + timedelta(seconds=t)
        ctx = ObservationContext(site=self.scheduler.site, conditions=c, now=at)
        audit = None
        with self.scheduler.db.transaction() as repo:
            # 先登记回执，再结算同一轮询携带的结果，最后判断能否派发新任务。
            if receipt := msg.get("receipt"):
                d, ident = receipt["dispatch_id"], receipt["task_id"]
                previous = repo.lookup(d)
                if not previous or previous["result"] is None:
                    repo.bind(d, ident, at)
                    repo.dispatched(d, ident, datetime.fromisoformat(receipt["dispatched_at"]), at)
            if result:
                repo.finish(result, at, ctx.site)
            repo.event("conditions", c.model_dump(mode="json"))
            alerts = self.ingest_alerts(repo, at)
            repo.refresh(at, ctx.site)
            task = repo.active()
            why = unavailable(ctx, require_idle=False)
            answer = {"OCS": {"action": "WAIT"}}
            if task and current and task.dispatch_id == current["dispatch_id"]:
                answer = {"OCS": {"action": "CONTINUE"}}
                why = why or "busy"
                # 按下次轮询的时间和预计指向检查 L0，由 AAOS 决定是否中断。
                future = msg["next_poll"]
                if (
                    why == "busy"
                    and task.item.request.level == "normal"
                    and t < future < self.cfg["duration"]
                    and not msg.get("closing")
                ):
                    for r in self.items(repo)[1]:
                        if (
                            r["level"] == "L0"
                            and not inspect(self.cfg, r, future, msg["next_pose"], c.cloud_pct)[
                                "why"
                            ]
                        ):
                            answer = {
                                "OCS": {"action": "L0_AVAILABLE", "target": r["id"], "at": future}
                            }
                            why = "L0"
                            break
            elif task and not current and repo.replay(inquiry):
                r = self.record(task.item)
                if why or msg.get("closing") or inspect(self.cfg, r, t, pose, c.cloud_pct)["why"]:
                    # Station retained the inquiry but never accepted the lost TASK.
                    repo.finish(
                        TaskResult(
                            dispatch_id=task.dispatch_id,
                            task_id=None,
                            event_id="N" + task.dispatch_id,
                            status="INCOMPLETE",
                            actual_nframes=0,
                            reason="NOT_STARTED",
                            released=True,
                            ended_at=at,
                        ),
                        at,
                        ctx.site,
                    )
                    why = why or "dispatch_expired"
                else:
                    answer = encode(task, ctx.site) | {"record": r}
            # 双方对在途任务的记录不一致时，暂停新派发以免重复占用设备。
            elif task or current:
                why = "unresolved_dispatch"
            elif msg.get("closing") or t >= self.cfg["duration"]:
                why = "night_closed"
            elif not why and repo.replay(inquiry) is None:
                items, rows = self.items(repo)
                pick, details, why = choose(self.cfg, rows, t, pose, c.cloud_pct)
                if pick:
                    item = items[rows.index(pick)]
                    task = repo.dispatch(
                        item, inquiry, ctx, why, span=timedelta(seconds=details[pick["id"]]["span"])
                    )
                    answer = encode(task, ctx.site) | {"record": pick}
                audit = {
                    "pose": pose,
                    "cloud": c.cloud_pct,
                    "pick": pick and pick["id"],
                    "reason": why,
                    "details": details,
                    "rows": rows,
                }
                repo.event("decision", {"t": t, **audit})
            poll = {
                "action": answer["OCS"]["action"],
                "reason": why,
                "current": current,
                "cloud": c.cloud_pct,
                "safe": c.safe,
                "pose": pose,
                "next_poll": msg["next_poll"],
                "target": answer["OCS"].get("target") or answer.get("record", {}).get("id"),
                "ack": result.event_id if result else None,
            }
            repo.event("poll", poll)
        for r, source in alerts:
            event(self.folder, t, "alert", r=r, source=source)
        if audit:
            event(self.folder, t, "decision", **audit)
        event(self.folder, t, "poll", **poll)
        answer["OCS"]["reason"] = why
        answer["ack"] = poll["ack"]
        return answer

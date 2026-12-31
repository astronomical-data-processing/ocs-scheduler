# 协调单站数据库和 AAOS 操作，提供独立队列选源及共用的任务管理接口。
from datetime import UTC, datetime

from .algorithm.constraints import eligible, unavailable
from .algorithm.selector import select_next, wait
from .algorithm.too import control_advice
from .data.database import Database
from .models import (
    Conditions,
    Decision,
    ObservationContext,
    ObservationRequest,
    Site,
    Task,
    TaskResult,
)


# 返回带 UTC 时区的当前真实时间。
def utc_now():
    return datetime.now(UTC)


# 集中处理单台望远镜的请求、派发、回报和状态查询。
class Scheduler:
    # 绑定站点、数据库、时钟和可选的台站回调。
    def __init__(self, site: Site, db: Database, clock=utc_now, station=None):
        self.station = station
        if db.tel_id != site.tel_id:
            raise ValueError("site mismatch")
        self.site = site
        self.db = db
        self.clock = clock

    # 通过已连接的台站执行指定操作。
    def call(self, operation, **fields):
        if not self.station:
            raise ValueError("no online station")
        return self.station(operation, **fields)

    # 校验观测请求，需要时向台站查询达到目标星等所需的曝光参数。
    def resolve(self, raw):
        if not isinstance(raw, dict):
            raise TypeError("request must be an object")
        if raw.get("exptime") is None and raw.get("mag_lim") is not None:
            proposal = ObservationRequest.model_validate(
                raw | {"exptime": 1, "nframes": raw.get("nframes") or 1}
            )
            reply = self.call("etc", request=raw)
            if not {"exptime", "nframes"} <= reply.keys():
                raise ValueError("missing ETC solution")
            plan = ObservationRequest.model_validate(
                raw | {k: reply[k] for k in ("exptime", "nframes")}
            )
            if plan.nframes * plan.exptime > 7200 or proposal.mode not in self.site.modes:
                raise ValueError("unsupported ETC solution")
            return plan
        return ObservationRequest.model_validate(raw)

    # 按请求编号和版本撤销待执行任务。
    def withdraw(self, request_id, revision):
        with self.db.transaction() as repo:
            return repo.withdraw(request_id, revision)

    # 登记台站任务编号及可选的实际下发时间。
    def bind(self, dispatch_id, task_id, dispatched_at=None):
        with self.db.transaction() as repo:
            if dispatched_at is None:
                repo.bind(dispatch_id, task_id, self.clock())
            else:
                repo.dispatched(dispatch_id, task_id, dispatched_at, self.clock())

    # 在同一事务内提交一批请求并统计新增数量。
    def submit(self, requests):
        with self.db.transaction() as repo:
            return sum(repo.ingest(r, self.clock()) for r in requests)

    # 拒绝未来或倒序的设备状态并记录最新条件。
    def observe_conditions(self, state: Conditions):
        with self.db.transaction() as repo:
            previous = repo.conditions()
            if state.observed_at > self.clock() or (
                previous and state.observed_at < previous.observed_at
            ):
                raise ValueError("out of order conditions")
            repo.event("conditions", state.model_dump(mode="json"))

    # 组合站点、最新设备状态和时钟，构造选源上下文。
    def context(self, repo):
        return ObservationContext(site=self.site, conditions=repo.conditions(), now=self.clock())

    # 处理重复询问，在条件仍允许时复用先前派发。
    def replay(self, repo, inquiry, ctx):
        if not inquiry:
            return None
        previous = repo.replay(inquiry)
        if previous is False:
            return wait(ctx, "duplicate_inquiry")
        if previous and (
            previous.site != ctx.site or unavailable(ctx) or not eligible(previous.item, ctx)
        ):
            return wait(ctx, "reconcile_dispatch")
        return previous

    # 在独立队列模式下检查设备占用，选择并登记下一项任务。
    def get_next_task(self, inquiry=None) -> Decision | Task:
        with self.db.transaction() as repo:
            ctx = self.context(repo)
            repo.refresh(ctx.now, self.site)
            if previous := self.replay(repo, inquiry, ctx):
                return previous
            if repo.active():
                return wait(ctx, "unresolved_dispatch")
            items = repo.candidates()
        decision = select_next(items, ctx)
        if decision.item is None:
            return decision
        with self.db.transaction() as repo:
            current = self.context(repo)
            repo.refresh(current.now, self.site)
            if previous := self.replay(repo, inquiry, current):
                return previous
            if repo.active():
                return wait(current, "already_dispatched")
            if current.conditions != ctx.conditions or items != repo.candidates():
                return wait(current, "inputs_changed")
            if unavailable(current) or not eligible(decision.item, current):
                return wait(current, "conditions_changed")
            return repo.dispatch(decision.item, inquiry, current, decision.reason)

    # 把台站执行结果交给数据层核验和结算。
    def report_result(self, result: TaskResult):
        with self.db.transaction() as repo:
            repo.finish(result, self.clock(), self.site)

    # 查询指定派发的任务及回报信息。
    def lookup(self, dispatch_id):
        with self.db.transaction() as repo:
            return repo.lookup(dispatch_id)

    # 向台站核对派发状态并处理已产生的结果。
    def reconcile(self, dispatch_id):
        record = self.lookup(dispatch_id)
        if not record:
            raise ValueError("unknown dispatch")
        reply = self.call("query", dispatch_id=dispatch_id)
        if reply.get("dispatch_id") != dispatch_id:
            raise ValueError("station dispatch mismatch")
        if reply.get("result") is not None:
            result = TaskResult.model_validate(reply["result"])
            if result.dispatch_id != dispatch_id:
                raise ValueError("station result mismatch")
            self.report_result(result)
        return reply

    # 按当前时刻刷新队列的过期和跨夜状态。
    def maintain(self):
        with self.db.transaction() as repo:
            repo.refresh(self.clock(), self.site)

    # 在独立服务模式下向台站发送带唯一标识的控制建议。
    def control(self):
        response = self.query()
        command = response["advice"]
        if command and self.station:
            key = f"{command['action']}-{command.get('dispatch_id', 'idle')}-{command['qid']}"
            command["command_id"] = key
            try:
                reply = self.call("control", command=command)
                if reply.get("command_id") != key or type(reply.get("accepted")) is not bool:
                    raise ValueError("unconfirmed control")
            except (ValueError, OSError):
                reply = {"command_id": key, "accepted": None}
            with self.db.transaction() as repo:
                repo.event("control", {"command": command, "response": reply})
            response["control"] = reply
        return response

    # 汇总当前任务、队列和控制建议供调用方查询。
    def query(self):
        with self.db.transaction() as repo:
            repo.refresh(self.clock(), self.site)
            task = repo.active()
            ctx = self.context(repo)
            items = repo.candidates()
        return {
            "active": task.model_dump(mode="json") if task else None,
            "advice": control_advice(items, ctx, task),
        }

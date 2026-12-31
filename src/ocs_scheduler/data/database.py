# 管理单台望远镜的数据库事务、候选队列、任务派发和执行回报。
"""Each interactive operation is serialized per telescope, including terminal reports."""

from contextlib import contextmanager
from datetime import timedelta
from importlib.resources import files
from uuid import uuid4

import psycopg2
from psycopg2.extras import Json, RealDictCursor

from ..algorithm.lifecycle import demotions, night
from ..algorithm.progress import settle
from ..astronomy.duration import duration
from ..models import Conditions, ObservationRequest, QueueItem, Task, TaskResult


# 兼容历史优先级取值，将数据库记录还原为观测请求。
def read_request(raw):
    # Legacy 0.1 stored its default priority as 100 and persisted its own observing limits.
    if raw.get("priority", 10) > 99:
        raw = raw | {"priority": 10 if raw["priority"] == 100 else 99}
    return ObservationRequest(**raw)


# 将历史回报中的单数帧数字段转换为当前格式。
def read_result(payload):
    # Read old result JSON without changing 0.1 audit records. All external fields are plural.
    if payload and "actual_nframe" in payload:
        payload = payload.copy()
        payload["actual_nframes"] = payload.pop("actual_nframe")
        payload.setdefault("started_at", None)
    return payload


# 忽略已停用的初排字段，从历史快照恢复派发任务。
def read_task(raw):
    # 历史派发快照可能仍包含日间初排字段，读取时忽略，保留原始审计记录。
    item = raw["item"].copy()
    item.pop("planned_order", None)
    item.pop("planned_latest", None)
    return Task(**(raw | {"item": item | {"request": read_request(item["request"])}}))


# 管理指定望远镜的数据库连接和事务边界。
class Database:
    # 保存数据库连接信息及望远镜编号。
    def __init__(self, dsn: str, tel_id: int):
        self.dsn = dsn
        self.tel_id = tel_id

    # 在事务内锁定当前望远镜，并提供操作该站数据的仓库对象。
    @contextmanager
    def transaction(self):
        connection = psycopg2.connect(self.dsn, connect_timeout=5)
        try:
            with connection, connection.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SET LOCAL lock_timeout TO '5s'")
                cur.execute("SELECT pg_advisory_xact_lock(%s::bigint)", (self.tel_id,))
                yield Repository(cur, self.tel_id)
        finally:
            connection.close()

    # 执行建表脚本，准备调度服务所需的表和索引。
    def initialize(self):
        with self.transaction() as repo:
            repo.cur.execute(files("ocs_scheduler.data").joinpath("schema.sql").read_text())


# 封装同一事务内针对指定望远镜的队列及任务操作。
class Repository:
    # 绑定当前事务的游标和望远镜编号。
    def __init__(self, cur, tel_id):
        self.cur = cur
        self.tel = tel_id

    # 记录调度事件及其关联数据。
    def event(self, kind, payload, event_id=None):
        self.cur.execute(
            "INSERT INTO ocs.events(tel_id,kind,payload,event_id) VALUES(%s,%s,%s,%s)",
            (self.tel, kind, Json(payload), event_id),
        )

    # 读取最近一次上报的观测条件。
    def conditions(self):
        self.cur.execute(
            """SELECT payload FROM ocs.events WHERE tel_id=%s AND kind='conditions'
                            ORDER BY id DESC LIMIT 1""",
            (self.tel,),
        )
        row = self.cur.fetchone()
        return Conditions(**row["payload"]) if row else None

    # 按请求标识写入观测需求并生成对应的采样队列。
    def ingest(self, r: ObservationRequest, now):
        data = r.model_dump(mode="json")
        self.cur.execute(
            """SELECT payload FROM ocs.obs_requests WHERE tel_id=%s
            AND (request_id=%s OR payload->>'alert_id'=%s)""",
            (self.tel, r.request_id, r.alert_id),
        )
        matches = self.cur.fetchall()
        if matches:
            if len(matches) != 1:
                raise ValueError("conflicting identities")
            old = read_request(matches[0]["payload"])
            if old.model_copy(update={"request_id": r.request_id}) == r:
                return False
            if (
                old.request_id != r.request_id
                or old.alert_id != r.alert_id
                or r.revision <= old.revision
            ):
                raise ValueError("request_id conflict")
            self.cur.execute(
                """SELECT 1 FROM ocs.queue_items WHERE tel_id=%s AND request_id=%s
                             AND (status!='queued' OR EXISTS
                              (SELECT 1 FROM ocs.tasks t WHERE t.qid=queue_items.qid))""",
                (self.tel, r.request_id),
            )
            if self.cur.fetchone():
                raise ValueError("withdraw unstarted remainder and submit a new request")
            self.event("revision", {"previous": old.model_dump(mode="json"), "next": data})
            self.cur.execute(
                "DELETE FROM ocs.queue_items WHERE tel_id=%s AND request_id=%s",
                (self.tel, r.request_id),
            )
        self.cur.execute(
            """INSERT INTO ocs.obs_requests(tel_id,request_id,payload) VALUES (%s,%s,%s)
               ON CONFLICT(tel_id,request_id) DO UPDATE SET payload=excluded.payload""",
            (self.tel, r.request_id, Json(data)),
        )
        self.cur.execute(
            """INSERT INTO ocs.queue_items(tel_id,request_id,sample,remaining,ready_at,level_since)
            SELECT %s,%s,i,%s,%s,%s FROM generate_series(1,%s) i""",
            (self.tel, r.request_id, r.nframes, r.start, max(now, r.start), r.samples),
        )
        self.event("ingest", data)
        return True

    # 按请求和版本撤回尚未派发的采样，返回受影响数量。
    def withdraw(self, request_id, revision):
        self.cur.execute(
            """SELECT payload FROM ocs.obs_requests WHERE tel_id=%s AND request_id=%s""",
            (self.tel, request_id),
        )
        row = self.cur.fetchone()
        if not row or read_request(row["payload"]).revision != revision:
            raise ValueError("unknown revision")
        self.cur.execute(
            """SELECT 1 FROM ocs.queue_items WHERE tel_id=%s AND request_id=%s
                            AND status='running'""",
            (self.tel, request_id),
        )
        if self.cur.fetchone():
            raise ValueError("settle active dispatch first")
        self.cur.execute(
            """UPDATE ocs.queue_items SET status='withdrawn'
                         WHERE tel_id=%s AND request_id=%s AND status='queued'""",
            (self.tel, request_id),
        )
        count = self.cur.rowcount
        if count:
            self.event("withdraw", {"request_id": request_id, "revision": revision})
        return count

    # 按入队顺序读取每条请求中可进入选源的最早未完成采样。
    def candidates(self):
        self.cur.execute(
            """SELECT q.qid,q.sample,q.remaining,q.ready_at,
                      q.current_level,q.bonus,q.failures,q.first_start,r.payload
             FROM ocs.queue_items q JOIN ocs.obs_requests r USING(tel_id,request_id)
             WHERE q.tel_id=%s AND q.status='queued' AND NOT EXISTS (
                SELECT 1 FROM ocs.queue_items p WHERE p.tel_id=q.tel_id AND p.request_id=q.request_id
                   AND p.sample<q.sample AND p.status!='done')
             ORDER BY q.qid""",
            (self.tel,),
        )
        items = []
        for row in self.cur.fetchall():
            request = read_request(row.pop("payload"))
            if level := row.pop("current_level"):
                request = request.model_copy(
                    update={"level": level, "category": request.category or "ToO"}
                )
            items.append(QueueItem(request=request, **row))
        return items

    # 更新过期任务、续拍条件、跨夜补偿和告警等级。
    def refresh(self, now, site):
        self.cur.execute(
            """UPDATE ocs.queue_items q SET status='expired' FROM ocs.obs_requests r
              WHERE q.tel_id=r.tel_id AND q.request_id=r.request_id AND q.tel_id=%s
              AND q.status='queued' AND (r.payload->>'end')::timestamptz<=%s""",
            (self.tel, now),
        )
        # A changed detector or instrument invalidates a partial stack, never the old record.
        self.cur.execute(
            """SELECT q.qid,r.payload FROM ocs.queue_items q
                    JOIN ocs.obs_requests r USING (tel_id,request_id)
                    WHERE q.tel_id=%s AND q.status='queued'
                    AND q.remaining<(r.payload->>'nframes')::int
                    AND (SELECT ARRAY[t.snapshot#>>'{site,instrument}',t.snapshot#>>'{site,detector}']
                         FROM ocs.tasks t WHERE t.qid=q.qid ORDER BY created_at DESC, (t.snapshot#>>'{item,remaining}')::int LIMIT 1)
                       IS DISTINCT FROM ARRAY[%s,%s]""",
            (self.tel, site.instrument, site.detector),
        )
        for row in self.cur.fetchall():
            self.cur.execute(
                "UPDATE ocs.queue_items SET remaining=%s,first_start=NULL WHERE qid=%s",
                (row["payload"]["nframes"], row["qid"]),
            )
            self.event("reset_stack", {"qid": row["qid"]})
        today = night(now, site)
        self.cur.execute(
            """SELECT q.qid,coalesce(q.current_level,r.payload->>'level') AS level,
                           coalesce(q.level_since,q.ready_at) AS since,q.compensate_after
                           FROM ocs.queue_items q JOIN ocs.obs_requests r USING(tel_id,request_id)
                           WHERE q.tel_id=%s AND q.status='queued'
                           AND (coalesce(q.current_level,r.payload->>'level') IN ('L0','L1')
                                OR q.compensate_after IS NOT NULL)""",
            (self.tel,),
        )
        for row in self.cur.fetchall():
            qid = row["qid"]
            if row["compensate_after"] and night(row["compensate_after"], site) < today:
                self.cur.execute(
                    """UPDATE ocs.queue_items SET bonus=least(99,bonus+1),
                                     compensate_after=NULL WHERE qid=%s""",
                    (qid,),
                )
                self.event("compensation", {"qid": qid, "night": str(today)})
            for level, day in demotions(row["level"], night(row["since"], site), today):
                self.change_level(qid, level, now, "night", day)

    # 修改排队任务的告警等级并记录降级原因。
    def change_level(self, qid, level, now, reason, day):
        self.cur.execute(
            """UPDATE ocs.queue_items SET current_level=%s,level_since=%s
                           WHERE qid=%s AND status='queued'""",
            (level, now, qid),
        )
        self.event("demotion", {"qid": qid, "level": level, "night": str(day), "reason": reason})

    # 读取本台望远镜尚未结算的派发快照。
    def active(self):
        self.cur.execute(
            """SELECT snapshot FROM ocs.tasks WHERE tel_id=%s AND result IS NULL""", (self.tel,)
        )
        row = self.cur.fetchone()
        return read_task(row["snapshot"]) if row else None

    # 按派发号查询台站任务、执行结果和告警响应时间。
    def lookup(self, dispatch_id):
        self.cur.execute(
            """SELECT dispatch_id,aaos_task_id,result,
                    extract(epoch from dispatched_at -
                    (snapshot#>>'{item,request,alert_received_at}')::timestamptz)::float8
                    AS alert_response_s FROM ocs.tasks
                          WHERE tel_id=%s AND dispatch_id=%s""",
            (self.tel, dispatch_id),
        )
        row = self.cur.fetchone()
        if row:
            row["result"] = read_result(row["result"])
        return row

    # 按询问编号查找先前派发，供重试时复用。
    def replay(self, inquiry):
        self.cur.execute(
            "SELECT snapshot,result,aaos_task_id FROM ocs.tasks WHERE tel_id=%s AND inquiry=%s",
            (self.tel, inquiry),
        )
        row = self.cur.fetchone()
        if not row:
            return None
        if row["result"] is not None or row["aaos_task_id"] is not None:
            return False
        return read_task(row["snapshot"])

    # 生成派发号，保存任务快照并更新采样占用状态。
    def dispatch(self, item, inquiry, ctx, reason, *, span=None):
        latest = (
            item.request.deadline - (span or duration(item, ctx.site)) if item.request.end else None
        )
        task = Task(dispatch_id=uuid4().hex, item=item, latest_start=latest, site=ctx.site)
        self.cur.execute(
            """UPDATE ocs.queue_items SET status='running'
              WHERE tel_id=%s AND qid=%s AND status='queued' AND remaining=%s""",
            (self.tel, item.qid, item.remaining),
        )
        if self.cur.rowcount != 1:
            raise ValueError("sample changed")
        self.cur.execute(
            """INSERT INTO ocs.tasks(dispatch_id,tel_id,qid,inquiry,snapshot,created_at)
                     VALUES (%s,%s,%s,%s,%s,%s)""",
            (
                task.dispatch_id,
                self.tel,
                item.qid,
                inquiry,
                Json(task.model_dump(mode="json")),
                ctx.now,
            ),
        )
        self.event(
            "dispatch",
            {
                "dispatch_id": task.dispatch_id,
                "reason": reason,
                "context": ctx.model_dump(mode="json"),
            },
        )
        return task

    # 将调度派发号与 AAOS 返回的任务号绑定。
    def bind(self, dispatch_id, task_id, now):
        self.cur.execute(
            """UPDATE ocs.tasks SET aaos_task_id=%s WHERE tel_id=%s
                            AND dispatch_id=%s AND aaos_task_id IS NULL AND result IS NULL""",
            (task_id, self.tel, dispatch_id),
        )
        if self.cur.rowcount:
            self.event(
                "bind", {"dispatch_id": dispatch_id, "task_id": task_id, "at": now.isoformat()}
            )
        else:
            row = self.lookup(dispatch_id)
            if not row or row["aaos_task_id"] != task_id or row["result"] is not None:
                raise ValueError("conflicting or closed dispatch")

    # 核对任务身份和时间范围后记录实际下发时刻。
    def dispatched(self, dispatch_id, task_id, at, now):
        self.cur.execute(
            """UPDATE ocs.tasks SET dispatched_at=%s WHERE tel_id=%s AND
            dispatch_id=%s AND aaos_task_id=%s AND created_at<=%s AND %s<=%s
            AND (dispatched_at IS NULL OR dispatched_at=%s)""",
            (at, self.tel, dispatch_id, task_id, at, at, now + timedelta(seconds=5), at),
        )
        if not self.cur.rowcount:
            raise ValueError("invalid send receipt")

    # 核验执行回报并去重，结算帧数和后续采样状态。
    def finish(self, result: TaskResult, now, site):
        payload = result.model_dump(mode="json")
        self.cur.execute(
            "SELECT payload FROM ocs.events WHERE tel_id=%s AND event_id=%s",
            (self.tel, result.event_id),
        )
        if previous := self.cur.fetchone():
            if read_result(previous["payload"]) != payload:
                raise ValueError("event_id conflict")
            return
        self.cur.execute(
            """SELECT snapshot,created_at,aaos_task_id FROM ocs.tasks
            WHERE tel_id=%s AND dispatch_id=%s AND result IS NULL FOR UPDATE""",
            (self.tel, result.dispatch_id),
        )
        row = self.cur.fetchone()
        if not row or (row["aaos_task_id"] and row["aaos_task_id"] != result.task_id):
            raise ValueError("no matching active dispatch")
        item = read_task(row["snapshot"]).item
        r = item.request
        progress = settle(item, result, row["created_at"], now, site)
        self.cur.execute(
            """UPDATE ocs.tasks SET result=%s,aaos_task_id=%s WHERE dispatch_id=%s""",
            (Json(payload), result.task_id, result.dispatch_id),
        )
        self.cur.execute(
            """UPDATE ocs.queue_items SET remaining=%s,status=%s,failures=%s,first_start=%s,
              compensate_after=coalesce(compensate_after,%s) WHERE qid=%s""",
            (
                progress.remaining,
                progress.status,
                progress.failures,
                progress.first_start,
                progress.compensate_after,
                item.qid,
            ),
        )
        if progress.status == "failed":
            self.cur.execute(
                """UPDATE ocs.queue_items SET status='failed' WHERE tel_id=%s AND
                request_id=%s AND sample>%s AND status='queued'""",
                (self.tel, r.request_id, item.sample),
            )
            self.event(
                "failed",
                {"qid": item.qid, "reason": result.reason.upper(), "attempts": progress.failures},
            )
        if progress.demote:
            self.change_level(
                item.qid, "L1", result.ended_at, result.reason.upper(), night(result.ended_at, site)
            )
        if progress.next_ready_at:
            self.cur.execute(
                """UPDATE ocs.queue_items SET ready_at=greatest(ready_at,%s)
               WHERE tel_id=%s AND request_id=%s AND sample=%s""",
                (
                    progress.next_ready_at,
                    self.tel,
                    r.request_id,
                    item.sample + 1,
                ),
            )
        self.event("result", payload, result.event_id)

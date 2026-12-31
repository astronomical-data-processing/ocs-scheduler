-- 初始化调度数据库并兼容已有表结构，供服务启动时重复执行。
CREATE SCHEMA IF NOT EXISTS ocs;
-- 按望远镜和请求编号保存原始观测需求。
CREATE TABLE IF NOT EXISTS ocs.obs_requests (
    tel_id bigint NOT NULL,
    request_id text NOT NULL,
    payload jsonb NOT NULL,
    PRIMARY KEY (tel_id,request_id)
);
-- 按采样记录队列状态、剩余帧数和最早就绪时刻。
CREATE TABLE IF NOT EXISTS ocs.queue_items (
    qid bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tel_id bigint NOT NULL,
    request_id text NOT NULL,
    sample integer NOT NULL CHECK (sample>0),
    remaining integer NOT NULL CHECK (remaining>=0),
    ready_at timestamptz NOT NULL,
    status text NOT NULL DEFAULT 'queued',
    FOREIGN KEY (tel_id,request_id) REFERENCES ocs.obs_requests,
    UNIQUE (tel_id,request_id,sample),
    UNIQUE (tel_id,qid)
);
-- 保存每次派发的任务快照、台站绑定和执行结果。
CREATE TABLE IF NOT EXISTS ocs.tasks (
    dispatch_id text PRIMARY KEY,
    tel_id bigint NOT NULL,
    qid bigint NOT NULL,
    inquiry text,
    snapshot jsonb NOT NULL,
    created_at timestamptz NOT NULL,
    result jsonb,
    aaos_task_id text,
    UNIQUE (tel_id,inquiry),
    UNIQUE (tel_id,aaos_task_id),
    FOREIGN KEY (tel_id,qid) REFERENCES ocs.queue_items(tel_id,qid)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_telescope ON ocs.tasks(tel_id) WHERE result IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS one_active_sample ON ocs.tasks(qid) WHERE result IS NULL;
-- 保留调度事件，按望远镜和事件编号防止重复回报。
CREATE TABLE IF NOT EXISTS ocs.events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tel_id bigint NOT NULL,
    kind text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    event_id text,
    payload jsonb NOT NULL,
    UNIQUE(tel_id,event_id)
);
CREATE INDEX IF NOT EXISTS event_lookup ON ocs.events(tel_id,kind,id DESC);

CREATE INDEX IF NOT EXISTS task_history ON ocs.tasks(qid,created_at DESC);

-- Upgrade an existing four-table installation in place. Original snapshots stay immutable.
ALTER TABLE ocs.queue_items ADD COLUMN IF NOT EXISTS current_level text
    CHECK(current_level IN ('L0','L1','L2','normal')),
    ADD COLUMN IF NOT EXISTS level_since timestamptz,
    ADD COLUMN IF NOT EXISTS failures integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS compensate_after timestamptz,
    ADD COLUMN IF NOT EXISTS bonus integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS first_start timestamptz;
ALTER TABLE ocs.queue_items DROP CONSTRAINT IF EXISTS queue_items_status_check;
ALTER TABLE ocs.queue_items ADD CONSTRAINT queue_items_status_check
    CHECK(status IN ('queued','running','done','expired','failed','withdrawn'));
CREATE UNIQUE INDEX IF NOT EXISTS one_alert ON ocs.obs_requests(tel_id,(payload->>'alert_id'))
    WHERE payload->>'alert_id' IS NOT NULL;
ALTER TABLE ocs.tasks ADD COLUMN IF NOT EXISTS dispatched_at timestamptz;

-- Producers publish a complete ordered JSON array atomically. Copy it to the
-- night at opening so subsequent changes to a batch cannot change a live run.
-- 接收上游一次性提交的有序普通源列表。
CREATE TABLE IF NOT EXISTS ocs.source_batches (
    batch_id text PRIMARY KEY,
    items jsonb NOT NULL CHECK (jsonb_typeof(items) = 'array')
);
-- 在开夜时复制目标列表，保证整夜使用同一份顺序。
CREATE TABLE IF NOT EXISTS ocs.nights (
    run text PRIMARY KEY,
    tel_id bigint NOT NULL UNIQUE,
    batch_id text NOT NULL REFERENCES ocs.source_batches,
    epoch timestamptz NOT NULL,
    items jsonb NOT NULL
);
-- 暂存外部或模拟 ToO 告警，供轮询时接收并记录处理结果。
CREATE TABLE IF NOT EXISTS ocs.incoming_alerts (
    run text NOT NULL REFERENCES ocs.nights,
    alert_id text NOT NULL,
    payload jsonb NOT NULL,
    source text NOT NULL DEFAULT 'upstream',
    received_at timestamptz NOT NULL DEFAULT now(),
    outcome text,
    PRIMARY KEY (run,alert_id)
);
CREATE INDEX IF NOT EXISTS pending_alerts ON ocs.incoming_alerts(run,received_at)
    WHERE outcome IS NULL;

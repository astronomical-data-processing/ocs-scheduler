#!/bin/sh
# 只读检查当前观测夜的容器、TCP 连接、任务进度和派发回报。
# Read-only overview. COMPOSE_PROJECT_NAME can select an isolated replay.
set -eu
cd "$(dirname "$0")/.."
docker compose ps
docker compose exec -T scheduler python - <<'PY'
from datetime import datetime, UTC
from ocs_scheduler.lab.store import active, now, read, ROOT

path=ROOT/active()
cfg=read(path/"night")
ctrl=read(path/"control")
t=now(ctrl)
print(active(),str(ctrl["rate"])+"x",datetime.fromtimestamp(cfg["epoch"]+t,UTC),f"{t/cfg['duration']:.1%}")
with open('/proc/net/tcp') as table:
    print("TCP 9100 established:",sum(row.split()[1].endswith(':238C') and row.split()[3]=='01' for row in table))
PY
tel=$(docker compose exec -T web python -c 'from ocs_scheduler.lab.store import ROOT,active,read;print(read(ROOT/active()/"night")["tel"])')
docker compose exec -T db psql -v tel="$tel" -X -v ON_ERROR_STOP=1 -U ocs <<'SQL'
SELECT q.qid,q.request_id,q.sample,q.status,q.remaining,
       count(t.dispatch_id) AS dispatches,
       sum((t.result->>'actual_nframes')::int) AS frames
FROM ocs.queue_items q LEFT JOIN ocs.tasks t USING(tel_id,qid)
WHERE q.tel_id=:tel GROUP BY q.qid ORDER BY q.qid;
SELECT left(t.dispatch_id,10) AS dispatch,qid,dispatched_at,
       result->>'status' AS status,result->>'reason' AS reason,
       result->>'actual_nframes' AS frames,
       (SELECT count(*) FROM ocs.events e WHERE e.tel_id=t.tel_id
        AND e.kind='result' AND e.event_id=t.result->>'event_id') AS results
FROM ocs.tasks t WHERE t.tel_id=:tel ORDER BY t.created_at;
SQL
docker compose logs --tail 5 aaos-simulator

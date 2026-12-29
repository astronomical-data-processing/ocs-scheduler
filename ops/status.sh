#!/bin/sh
# Read-only overview. COMPOSE_PROJECT_NAME can select an isolated replay.
set -eu
cd "$(dirname "$0")/.."
docker compose ps
docker compose exec -T scheduler python - <<'PY'
import json
from datetime import datetime,timedelta
from pathlib import Path
import time

state=json.loads(Path('/state/clock.json').read_text())
cfg=state['config']
elapsed=min((time.time()-state['epoch'])*cfg['rate'],cfg['duration_s'])
now=datetime.fromisoformat(cfg['start'])+timedelta(seconds=elapsed)
print(f"{cfg['run']}  {cfg['rate']}x  {now.isoformat(timespec='seconds')}  {elapsed/cfg['duration_s']:.1%}")
with open('/proc/net/tcp') as table:
    print("TCP 9100 established:",sum(row.split()[1].endswith(':238C') and row.split()[3]=='01' for row in table))
PY
docker compose exec -T db psql -X -v ON_ERROR_STOP=1 -U ocs <<'SQL'
SELECT q.qid,q.request_id,q.sample,q.status,q.remaining,
       count(t.dispatch_id) AS dispatches,
       sum((t.result->>'actual_nframes')::int) AS frames
FROM ocs.queue_items q LEFT JOIN ocs.tasks t USING(tel_id,qid)
GROUP BY q.qid ORDER BY q.qid;
SELECT left(t.dispatch_id,10) AS dispatch,qid,dispatched_at,
       result->>'status' AS status,result->>'reason' AS reason,
       result->>'actual_nframes' AS frames,
       (SELECT count(*) FROM ocs.events e WHERE e.tel_id=t.tel_id
        AND e.kind='result' AND e.event_id=t.result->>'event_id') AS results
FROM ocs.tasks t ORDER BY t.created_at;
SQL
docker compose logs --tail 5 aaos-simulator

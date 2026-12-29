# home-server 模拟观测验收记录

2026-12-29 在 /opt/ocs-scheduler 部署。night-01 从模拟 UTC 2026-12-14 14:00 运行至次日 00:00，倍率 60。5 个采样全部完成，6 次派发各有一条结果，普通任务 20 帧，L0 任务 1 帧。全程使用虚拟设备，未生成 FITS。

- 抢占时首组完成 1 帧，L0 完成后补拍 4 帧。启动延迟影响注入时已完成的帧数，本机为 2 + 3。
- 采样 3 的第 2 帧后发起调度器停机。虚拟站完成 5 帧，在断线期间保留结果，重连补报。第 5 帧的真实 UTC 时间为 07:25:12，收到确认时间为 07:25:26。
- 任务阶段及断线注入在 v1 完成。更新到 v2 后，握手增加运行编号校验和会话标识，继续使用同一模拟时间锚点、任务库和状态卷。历史日志和备份位于 /opt/ocs-scheduler/backups/pre-v2。备份在独立数据库恢复后仍为 6 次派发、21 帧。
- v2 本机全新 Compose 环境也完成 6 次派发和 21 帧。独立 PostgreSQL 测试库执行 pytest 共 71 项通过，Ruff 检查与格式验证通过。核对 48 个本地与远程文件的 SHA-256，均一致。
- 本机和远程均出现 NIGHT COMPLETE。下列内容取自远程 ops/status.sh。重新演示和恢复步骤见 [部署说明](DEPLOYMENT.md)。

```text
NAME                             IMAGE                COMMAND                  SERVICE          CREATED          STATUS                    PORTS
ocs-scheduler-aaos-simulator-1   ocs-sim:v2           "ocs-scheduler simul…"   aaos-simulator   5 minutes ago    Up 5 minutes (healthy)    
ocs-scheduler-db-1               postgres:16-alpine   "docker-entrypoint.s…"   db               10 minutes ago   Up 10 minutes (healthy)   5432/tcp
ocs-scheduler-scheduler-1        ocs-sim:v2           "sh -ec 'ocs-schedul…"   scheduler        5 minutes ago    Up 5 minutes (healthy)    
night-01  60x  2026-12-15T00:00:00+00:00  100.0%
TCP 9100 established: 1
 qid | request_id  | sample | status | remaining | dispatches | frames 
-----+-------------+--------+--------+-----------+------------+--------
   1 | night-01    |      1 | done   |         0 |          2 |      5
   2 | night-01    |      2 | done   |         0 |          1 |      5
   3 | night-01    |      3 | done   |         0 |          1 |      5
   4 | night-01    |      4 | done   |         0 |          1 |      5
   5 | night-01-L0 |      1 | done   |         0 |          1 |      1
(5 rows)

  dispatch  | qid |         dispatched_at         |   status   |  reason   | frames | results 
------------+-----+-------------------------------+------------+-----------+--------+---------
 f64270b673 |   1 | 2026-12-14 14:01:29.462755+00 | INCOMPLETE | PREEMPTED | 1      |       1
 4a28ca4d23 |   5 | 2026-12-14 14:03:34.071297+00 | COMPLETE   |           | 1      |       1
 253e222a15 |   1 | 2026-12-14 14:05:34.132161+00 | COMPLETE   |           | 4      |       1
 31f76cd8db |   2 | 2026-12-14 14:31:43.747635+00 | COMPLETE   |           | 5      |       1
 518d99442e |   3 | 2026-12-14 15:01:53.470788+00 | COMPLETE   |           | 5      |       1
 915c994dbc |   4 | 2026-12-14 15:33:18.490191+00 | COMPLETE   |           | 5      |       1
(6 rows)

aaos-simulator-1  | INFO:ocs_scheduler.simulator:NIGHT night-01 UTC=2026-12-14 20:59:26.147684+00:00 elapsed=25166s rate=60x
aaos-simulator-1  | INFO:ocs_scheduler.simulator:NIGHT night-01 UTC=2026-12-14 21:59:27.421653+00:00 elapsed=28767s rate=60x
aaos-simulator-1  | INFO:ocs_scheduler.simulator:NIGHT night-01 UTC=2026-12-14 22:59:30.400064+00:00 elapsed=32370s rate=60x
aaos-simulator-1  | INFO:ocs_scheduler.simulator:NIGHT night-01 UTC=2026-12-14 23:59:30.919316+00:00 elapsed=35971s rate=60x
aaos-simulator-1  | INFO:ocs_scheduler.simulator:NIGHT COMPLETE night-01 2026-12-15 00:00:01.294541+00:00
```

> 当前 v3 四容器系统使用 [可视化部署说明](VISUALIZATION.md)。以下为旧版 v2 的归档操作，仅适用于 releases/v2。

# home-server 模拟观测环境

工作目录为 /opt/ocs-scheduler/releases/v2。应用镜像为 ocs-sim:v2，数据库为 postgres:16-alpine。两个独立的 Docker 内部网络将虚拟站和数据库隔开。密钥存放在 /opt/ocs-scheduler/.env，发布目录以符号链接引用，禁止提交或复制到镜像。

## 查看与启停

```bash
ssh home-server
cd /opt/ocs-scheduler/releases/v2
./ops/status.sh
docker compose logs -f aaos-simulator scheduler
```

状态脚本只读。它显示容器健康、模拟 UTC 和进度、9100 端口的已建立连接、每次采样累计帧数、每次派发的结果条数和最新观测日志。进度由锚点计算，最终以 NIGHT COMPLETE 日志、设备状态和数据库三者为准。

- 启动或恢复用 `docker compose up -d --no-build --wait`。首次安装需先执行 `docker compose build scheduler`。
- 停机用 `docker compose stop`。停止期间时间仍按倍率推进。不要用 down -v 清卷。
- 只重启调度器用 `docker compose restart scheduler`。执行中的模拟曝光会继续。恢复时检查 ONLINE、ACK 和对应派发的 results 列。
- 三个持久卷分别保存 PostgreSQL、调度端时钟和模拟端状态。请同时保留。状态冲突时先查两端日志、派发号、任务号和结果事件，禁止手动重置未结任务。

## 重新演示

默认场景持续约 10 分钟，结束后保持连接等待。重新启动同一项目不会重放。需要从头演示时，为新一轮指定独立的 Compose 项目名。以下命令保留原轮次和数据，任一时刻仅运行一套三容器。

```bash
cd /opt/ocs-scheduler/releases/v2
docker compose stop
export COMPOSE_PROJECT_NAME=ocs-replay-$(date +%Y%m%d%H%M%S)
echo "$COMPOSE_PROJECT_NAME"
docker compose up -d --no-build --wait
./ops/status.sh
docker compose logs -f aaos-simulator
```

按 Ctrl+C 退出日志跟踪。记录项目名以便以后查看该轮数据。在同一 shell 中执行下列命令切回原项目。

```bash
docker compose stop
unset COMPOSE_PROJECT_NAME
docker compose up -d --no-build --wait
```

要修改倍率或起点，请复制发布目录并在副本中修改 config/simulation.yaml，使用新项目名和新卷。选择目标可见的夜间起点。现有锚点会拒绝不一致的配置。过高倍率会放大数据库延迟，现场条件有效期为 30 个模拟秒，建议先使用实测的 60 倍。

## 验收与故障排查

默认场景是普通 M31 四次采样，每次五帧，以及一次 L0 单帧。L0 在模拟开始后第 130 秒注入，实际打断帧数取决于启动延迟。被打断的采样允许累计，恢复后只拍剩余帧。确认 5 条采样均为 done，累计 21 帧，每个已结束派发有且仅有 1 个结果事件。数据库中 recorded_at 使用真实时间，业务时间以 dispatched_at、result.ended_at 等为准。

在测试轮次的五帧曝光中执行 `docker compose stop scheduler`，观察虚拟站继续记帧，再执行 `docker compose start scheduler`。断线时可能出现 DNS 暂不可用。若持续无法连接，检查数据库健康、容器网络、同一份密钥、run 和时间锚点。抢占仅在连接可用时送达。模拟器不生成 FITS，不承担真实设备安全联锁。

## 备份与恢复

选择没有正在执行任务的时段。停应用后再复制状态文件和数据库，避免分属不同派发。备份目录限制为当前用户可读。

```bash
umask 077
b=/opt/ocs-scheduler/backups/$(date +%Y%m%d%H%M%S)
mkdir -p "$b"
docker compose logs -t --no-color aaos-simulator scheduler > "$b/run.log"
docker compose stop aaos-simulator scheduler
docker compose cp scheduler:/state/clock.json "$b/clock.json"
docker compose cp aaos-simulator:/state/device.json "$b/device.json"
docker compose exec -T db pg_dump -U ocs -Fc ocs > "$b/ocs.dump"
docker compose exec -T db pg_restore -l < "$b/ocs.dump" > "$b/contents.txt"
docker compose up -d --no-build --wait
```

先在独立项目和空数据库演练恢复。用相同配置与镜像，启动 db 后执行下列命令。恢复步骤不覆盖原环境。

```bash
export COMPOSE_PROJECT_NAME=ocs-restore-$(date +%Y%m%d%H%M%S)
docker compose up -d --wait db
docker compose exec -T db pg_restore -U ocs -d ocs --exit-on-error < "$b/ocs.dump"
for svc in scheduler aaos-simulator; do
  docker compose run --rm -T --no-deps "$svc" sh -c 'cat > /state/clock.json' < "$b/clock.json"
done
docker compose run --rm -T --no-deps aaos-simulator sh -c 'cat > /state/device.json' < "$b/device.json"
docker compose up -d --no-build --wait
./ops/status.sh
```

验证后用 docker compose stop 停止恢复项目，再 unset COMPOSE_PROJECT_NAME。保留旧发布目录与镜像。回退前确认数据兼容，切换到旧发布目录，用同一项目名启动应用，验证通过后才更新 current 链接。

# OCS 双页面控制台

部署目录为 home-server 上的 /opt/ocs-scheduler/current。首版支持一个实时模拟夜和多个已保存场次，数据源是虚拟设备。页面不控制真实望远镜。

| 页面 | 入口 | 用途 |
| --- | --- | --- |
| 望远镜 | [/telescope](http://192.168.99.111:8080/telescope) | 机架姿态、天球全景、跟随、十个图层、目标与进度 |
| 调度器 | [/scheduler](http://192.168.99.111:8080/scheduler) | 执行、预测、原始列表、候选评分、轮询记录、决策详情和事件流 |

## 使用

1. 使用支持 WebGL 2 的浏览器，进入望远镜页。拖动旋转，滚轮缩放。天球全景可以检查分散的候选与历史轨迹。点目标查看坐标和观测参数。恒星背景为示意，任务坐标按天球面积均匀抽取。
2. 调度器上方双轨共享时间刻度。上轨只绘制已执行时段，下轨展示假设当前条件持续且没有未来新增告警时的预测。点事件流中的选源事件可查当时真正评估过的目标和排除原因。提前选中紧急目标后，其余项显示未评估。
3. 点击回放或拖动底部时间轴，选择历史场次。播放、暂停和倍速只影响当前网页。点击实时重新跟随服务器。实时模式下的暂停、变速、故障和注入会影响所有访问者。
4. 新建模拟夜时填入北京时间、时长、目标数、倍率和三种告警每模拟小时平均次数。新场启动前旧场安全结束并封存。批次 ID 留空时，每轮生成独立的随机目标、曝光、滤镜、帧数、优先级和时间窗口。各等级告警独立按泊松过程生成，不设保底。
5. 手动注入支持随机位置和指定赤经赤纬。测试抢占可点击当前可见目标，再用同一坐标注入 L0。窗口不够、目标不可见、设备保护或正在执行其他紧急任务时不会立即抢占。
6. 在设备与故障面板手动触发故障。一次性失败在下一个匹配阶段生效。TCP 中断期间继续拍摄，恢复后补报。天气和保护停机立即终止当前模拟任务，只计已完成读出的帧。解除所有阻塞条件后恢复派发。恢复全部会同时清除待触发故障并将云量恢复到 5%。

## 数据库输入

模拟上游与调度器运行在同一容器中，独立于 AAOS 连接。Web 不连接数据库。可在数据库容器的 psql 中写入以下批次，再在“新建模拟夜”填写批次 ID `demo-01`。数组顺序是上游排名，开夜时复制到 `ocs.nights.items`，此后修改原批次不会影响当夜。批次支持 1–300 个编号唯一的普通源，随机模式也使用同一入口。

```sql
INSERT INTO ocs.source_batches(batch_id, items) VALUES ('demo-01',
 '[{"id":"M31","ra":10.6847,"dec":41.2688,"filter":"R","exptime":60,"nframes":5},
   {"id":"M33","ra":23.4621,"dec":30.6599,"filter":"V","exptime":30,"nframes":4}]');
```

坐标为 ICRS 十进制度，曝光单位为秒。可选 start、end 是相对开夜的可观测起止秒数，默认覆盖整夜。可选 minAlt、moon、air、cloud 分别限制最低高度、最小月距、最大大气质量、最大云量百分比。上游提供的 priority 不参与普通源评分。

将下面的 RUN_ID 替换为网页中的当前场次编号。alert_id 在场次内唯一，不能与普通源编号冲突。level 取 L0、L1 或 L2。下一次 AAOS 轮询后检查 outcome，accepted 表示已接收入队，rejected 表示输入无效。数据库上游只需往两个输入表写数据，不应修改调度状态或夜间快照。

```sql
INSERT INTO ocs.incoming_alerts(run,alert_id,payload)
VALUES ('RUN_ID','alert-01',
 '{"level":"L0","ra":10.6847,"dec":41.2688,"filter":"R","exptime":30,"nframes":2}');
```

## 候选评分与轮询

[配置文件](config/realtime.yaml) 在每个场次创建时读取。普通源先过滤设备、天气、观测窗口、日月、指向和 L2 预留约束，按原序取前 N 个合格目标。分数相等时保留原序。表内显示各项乘权重后的百分制贡献。

| 因素 | 默认权重 | 归一化方法 |
| --- | --- | --- |
| 上游排名 | 35% | 合格候选从 0 编号，得分为 1 − 编号 / max(1, N − 1) |
| 转向效率 | 25% | 1 − 双轴转向秒数 / 40，最低为 0 |
| 窗口紧迫程度 | 25% | 1 / (1 + 距最晚开始的秒数 / urgency_step_s)，默认尺度 600 秒 |
| 观测质量 | 15% | 预计占用期间最大大气质量的倒数 |

权重非负、总和为 1。忙时按下一次轮询时刻检查 L0，空闲时按当前条件复核并先处理可执行 L0、L1，再检查 L2 预留。轮询按模拟时钟对齐，断线期间的时隙跳过。设备保护在本地立即生效。

## 构建与网络

从 v3 升级前请先让当前观测夜结束并备份数据库和 lab 卷。旧场次只用于回放，不支持带在途任务跨版本切换。

在仓库根目录操作，使用 Node.js 22.12+、npm 和 Docker Compose。已有 .env 时保留其值。Web 容器和两个应用容器复用同一镜像，Web 只读挂载 web/dist。启动前需先构建前端。

```bash
if [ ! -e .env ]; then
  (umask 077
   echo POSTGRES_PASSWORD=$(openssl rand -hex 24)
   echo AAOS_KEY=$(openssl rand -hex 32)) > .env
fi
(cd web && npm ci && npm run build)
docker compose config -q
docker compose build scheduler
docker compose up -d --no-build --wait
./ops/status.sh
docker compose logs --tail 60 scheduler aaos-simulator web
```

默认监听 127.0.0.1:8080。向可信局域网开放时，在 .env 指定 OCS_BIND 为主机实际局域网地址。使用 HTTP 免登录，所有能访问此地址的设备均有控制权，勿转发到公网。9100 和 PostgreSQL 不发布到主机。浏览器控制请求需同源。Web 只连接 console 网络，无法直接访问业务数据库或充当 AAOS 客户端。

## 运行与数据

- PostgreSQL 的 ocs 表保存任务、队列、派发和结果。每个模拟夜使用单独的虚拟 tel_id 隔离业务记录，界面展示固定站点 VT1。上一版 tel_id=1001 的数据仍保留，早期缺少逐帧与实际决策事件的记录不会导入回放。
- lab 持久卷保存每轮 night、control、device、events 和当前场次指针。两个应用和 Web 通过同一主机上的卷交换模拟时钟、故障命令和只读事件。任务、L0 通知和结算共享单条 TCP 连接。Web 每约 550 毫秒增量读取新事件，浏览器在更新之间插值。Web 重启不会重置当前运行。
- 模拟专用选择器在 src/ocs_scheduler/lab 中，沿用 PostgreSQL 事务、去重、部分帧累计、失败重试和等级处理。地平式双轴按最短方位弧并行运动，最大速度 5 和 3 度每秒，加速度 2 和 1 度每平方秒，稳定 3 秒。任务耗时包含双轴中较慢的一轴、稳定和各帧曝光读出。独立离线命令仍使用旧的固定准备时间模型。
- 目标位置由 Astropy 每分钟生成的 ICRS 基向量和日月方向插值，适合演示。无机械硬限位、线缆缠绕和实机安全控制。一次预演只推演已知目标，按轮询周期推演后续派发，实际派发会再次判断。
- 备份需同时覆盖 lab 卷和 PostgreSQL。待没有在途任务时停应用，保留所有卷。恢复时使用同版本镜像与相匹配的数据库、时钟及事件文件。不要对有数据的项目执行 down -v。

```bash
umask 077
b=/opt/ocs-scheduler/backups/$(date +%Y%m%d%H%M%S)
mkdir -p "$b"
docker compose stop web aaos-simulator scheduler
docker compose cp web:/lab "$b/lab"
docker compose exec -T db pg_dump -U ocs -Fc ocs > "$b/ocs.dump"
docker compose up -d --no-build --wait
```

## 验证

在独立测试数据库设置 OCS_TEST_DSN 后运行 pytest。浏览器验证使用 Web 服务地址，默认本机 8080。

```bash
cd web
npx playwright install chromium
OCS_URL=http://192.168.99.111:8080 npm test
```

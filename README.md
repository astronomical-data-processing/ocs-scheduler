# OCS Scheduler · 单台望远镜实时调度

**虚拟 AAOS 执行观测，OCS Scheduler 决定下一步拍什么。** AAOS 默认每 60 模拟秒上报设备状态、天气和观测结果。调度器按上游顺序筛选普通源，结合现场条件处理 ToO，并在轮询时回复。两个网页分别展示望远镜的动作和调度器的选择依据。

[系统架构](#系统架构) · [观测流程](#观测流程) · [可视化控制台](#可视化控制台) · [快速启动](#快速启动) · [独立运行算法](#独立运行算法)

当前版本在一台主机上用 Docker Compose 模拟整夜观测。使用加速时钟和随机任务，可自动生成或手动注入临时观测目标（ToO）。原生 AAOS C 端尚未接入，模拟器不驱动真实设备，也不生成 FITS 文件。

## 系统架构

```mermaid
flowchart TB
    subgraph browser["浏览器 · 两个独立视图"]
        T["望远镜监控 /telescope"]
        S["调度器总览 /scheduler"]
    end
    subgraph host["单机 Docker Compose · 四个容器"]
        W["web · 页面与 HTTP API"]
        L[("共享卷 /lab<br/>时钟、控制、设备状态、回放事件")]
        A["aaos-simulator<br/>虚拟望远镜与相机"]
        O["scheduler<br/>选源、派发与结算"]
        D[("db · PostgreSQL 16<br/>需求、采样、派发与结果")]
        W <-->|读取事件与写入控制| L
        A <-->|设备状态与模拟时钟| L
        O <-->|决策事件与模拟时钟| L
        A <-->|单条双向 TCP 长连接 9100| O
        U["模拟上游 · 与 scheduler 同容器"] -->|有序批次与 ToO| D
        O <-->|SQL| D
    end
    T <-->|HTTP 8080| W
    S <-->|HTTP 8080| W
```

| 容器 | 负责的工作 | 主要入口 |
| --- | --- | --- |
| `aaos-simulator` | 主动连接调度器，模拟双轴转向、稳定、跟踪、曝光与读出，回报完成或终止结果 | [device.py](src/ocs_scheduler/lab/device.py) |
| `scheduler` | 评估候选、处理抢占、记录派发、结算有效帧数 | [dispatch.py](src/ocs_scheduler/lab/dispatch.py) · [motion.py](src/ocs_scheduler/lab/motion.py) |
| `db` | 持久化观测需求、采样队列、任务尝试和业务事件 | [schema.sql](src/ocs_scheduler/data/schema.sql) |
| `web` | 提供两个页面与控制 API，计算预测轨道，读取历史事件 | [web.py](src/ocs_scheduler/lab/web.py) · [前端](web/) |

**任务与结果**走 AAOS 和调度器之间的 TCP 会话，调度器和上游通过 PostgreSQL 交换数据。**模拟控制与回放**依赖三个应用容器共同挂载的 `/lab` 卷。浏览器约每 550 毫秒增量读取事件，前端在两次更新之间插值显示姿态。恢复完整场次需要同时保留数据库和共享卷。

## 观测流程

开夜前，上游将有序的普通源和观测需求写入 PostgreSQL。开夜时冻结列表和顺序，OCS 不做日间初排。夜间 ToO 可随时写入，下一次轮询才参与决策。详见[数据库接入与评分规则](VISUALIZATION.md#数据库输入)。

```mermaid
sequenceDiagram
    participant A as 虚拟 AAOS
    participant O as OCS 调度器
    participant D as PostgreSQL
    A->>O: 建立双向 TCP 长连接
    O->>D: 读取开夜时冻结的上游列表
    loop 每 60 模拟秒
        A->>O: poll 当前任务、结果、指向、天气与安全状态
        O->>D: 去重结算、接收新告警、读取队列
        alt 正在执行普通任务
            O->>O: 预测下次轮询时 L0 能否执行
            O-->>A: L0_AVAILABLE 或 CONTINUE
            A->>A: 自主决定是否中断，保留已读出帧
        else 正在执行 ToO
            O-->>A: CONTINUE
        else 设备空闲
            O->>O: 检查现场条件、ToO 与普通源评分
            O-->>A: TASK 或 WAIT
        end
    end
```

- **普通源**按上游顺序收集前 10 个可观测候选，综合排名、转向效率、窗口紧迫程度和观测质量打分。科学优先级仅由上游顺序体现。候选数、权重和轮询周期见 [realtime.yaml](config/realtime.yaml)。
- **紧急通知**不会直接派发。虚拟 AAOS 仅在当前帧能于下次轮询前曝光并读出时保留该帧，否则立即中断。下次轮询先结算，再按新条件复核 L0。
- **连接中断**时虚拟 AAOS 继续观测，重连后在轮询时补报。调度器按事件号去重。协议见 [AAOS 接入说明](AAOS.md)。

## 可视化控制台

望远镜截图展示目标 T0099 的跟踪与曝光。调度器截图来自新版模拟夜，展示候选评分和 AAOS 轮询记录。

### 望远镜监控

[打开局域网望远镜页](http://192.168.99.111:8080/telescope) · [本机访问](http://127.0.0.1:8080/telescope)

左侧展示地平式望远镜的实时姿态和指向，右侧显示目标坐标、滤镜、帧进度及设备状态。拖动旋转视角，滚轮缩放。

![望远镜正在跟踪 T0099，右侧显示第 4 帧曝光进度和设备状态](docs/images/telescope.png)

<details>
<summary>展开天球全景，查看目标分布与望远镜指向</summary>

切换到“天球全景”后，可独立开关恒星背景、坐标网格、各类目标、指向、可见性边界、日月和历史轨迹等图层。恒星背景为示意。

![天球全景中的当前指向、坐标网格和候选目标](docs/images/globe.png)

</details>

### 调度器总览

[打开局域网调度器页](http://192.168.99.111:8080/scheduler) · [本机访问](http://127.0.0.1:8080/scheduler)

![调度器双轨时间轴、上游原始顺序、加权评分和轮询记录](docs/images/scheduler.png)

| 时间轨道 | 如何解读 |
| --- | --- |
| 实际执行 | 已发生的观测时段，可对照事件流追查中断和偏差。 |
| 实时预测 | 基于当前条件和已知任务推演，不预设未来告警。 |

打开“决策详情”查看当次候选、筛选原因与选择结果。两个页面的回放场次、进度和倍速彼此独立。**实时模式中的暂停、变速、故障注入和新建模拟夜会影响所有访问者。**

## 快速启动

在仓库根目录执行，需要 Docker Compose、Node.js 22.12+、npm 和 OpenSSL。三个应用容器复用同一镜像，Web 容器只读挂载本地构建的 `web/dist`。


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
```

打开 [望远镜监控](http://127.0.0.1:8080/telescope) 和 [调度器总览](http://127.0.0.1:8080/scheduler)。若当前场次已结束，可选择历史回放，或点击“新建模拟夜”生成一轮任务。

默认仅监听本机。部署到可信局域网时，在 `.env` 中将 `OCS_BIND` 设为主机的局域网地址。页面免登录，能访问页面的用户都可以操作模拟环境。请勿向公网开放。部署、备份和浏览器测试见 [控制台使用说明](VISUALIZATION.md)。

## 独立运行算法

只想看算法现在会选谁，可以在仓库根目录用 Python 3.11 或更高版本运行以下命令。两个例子都使用固定时刻，无须启动 AAOS 或 PostgreSQL。

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m ocs_scheduler.algorithm examples/snapshot.json
python examples/replay.py
```

- [双目标示例](examples/snapshot.json)选中 **M33**。两个目标各耗时 360 秒，先拍 M31 会刚好碰到 L2 的预留起点。把 M33 的截止时间延后 1 秒再运行，就会先选 M31。
- [单目标示例](examples/replay.py)选中 **M31** 的第一次采样，R 波段 5 帧，每帧 60 秒。将[现场条件](examples/conditions.json)中的 `safe` 改为 `false` 可以观察等待原因。

这两个例子只预览决策，不占用设备。需要查看函数签名、构造自己的候选队列或重放月度样表时，参阅 [ALGORITHM.md](ALGORITHM.md)。

## 开发参考

四容器版通过 `OCS_LAB=/lab` 启用 [模拟运行模块](src/ocs_scheduler/lab/)。独立算法示例使用配置中的固定准备时间，模拟夜则根据当前姿态计算转向时间，两者的选源结果可能不同。

<details>
<summary>原生 AAOS 接入边界与独立 TCP 样例</summary>

### 在 AAOS 中的位置

| 参与方 | 负责什么 |
| --- | --- |
| 上游观测管理与告警平台 | 审批科学需求、归并重复告警，向调度服务提交普通需求或临时后随目标（ToO）。 |
| 本仓库的调度服务 | 维护采样队列，结合现场状态和天文约束选源，返回坐标、仪器设置、单帧曝光时长和本次帧数。根据终态回报计算还差多少帧。 |
| AAOS 站级调度服务 | 接收观测线程的领任务请求，调用外部算法，生成执行号并将任务交给观测线程。 |
| AAOS 观测线程与设备服务 | 控制转台、圆顶和相机，保存图像，处理安全联锁和设备停止。现场始终有权拒绝或中止观测。 |

以 AAOS `93c4bd3` 为例，观测线程在 `drivers/thread.c` 的 `__ObservationThread_cycle()` 中调用 `scheduler_get_task_by_telescope_id()`，经 RPC 到达站级服务。在 `unix_stream` 模式下，`drivers/scheduler.c` 中的 `__Scheduler_ipc_write_and_read()` 使用旧 Unix 域套接字。本版服务改为单条双向 TCP 长连接，由虚拟 AAOS 接入。原生 C 端保持原样，不能直连新协议。独立服务路径由 [handle()](src/ocs_scheduler/aaos/protocol.py) 解析请求，依次调用 [get_next_task()](src/ocs_scheduler/scheduler.py) 和 [select_next()](src/ocs_scheduler/algorithm/selector.py)，最后由 [encode()](src/ocs_scheduler/aaos/siu.py) 组装调度信息单元（SIU）或等待答复。

**接入进度**　AAOS 已有领任务和内部状态上报路径。本仓库实现了调度侧接口。要连续观测，台站还需提供适配端，发送现场条件、登记执行号、核实图像并回传结果。仅接通原生领任务接口时，没有有效条件会返回 `stale_conditions`，已有派发却未收到结果时会返回 `unresolved_dispatch`。完整原生进程链和实机停稳时间仍待联调。

### 启动独立调度服务

浏览器版采用四容器 Compose。构建前端、配置局域网访问和启动步骤见 [VISUALIZATION.md](VISUALIZATION.md)。以下说明适用于独立的旧版 TCP 样例，请勿将它与四容器模拟夜共用数据库或状态卷。

手动运行时，调度器需要 OCS_DSN，双方需要相同的 AAOS_KEY。先运行 ocs-scheduler init，再分别启动下列命令。

```bash
ocs-scheduler serve --host 127.0.0.1 --port 9100 --state /tmp/ocs-server
ocs-scheduler simulate --host 127.0.0.1 --port 9100 --state /tmp/ocs-device
```

- [配置文件](config/scheduler.yaml) 每个进程对应一台望远镜。使用 `ocs-scheduler --config config/site.local.yaml ...` 指定站点。以下为独立工具说明，离线命令使用真实 UTC，不要混入模拟库。在线回调须在常驻连接内发起。
- 由上游通过 `load` 或 `push` 提交批准的需求，每个观测夜由台站定时调用一次 `plan`，起止时间须包含时区。未做初排也可以执行实时选择。
- `conditions FILE` 更新一次现场快照。`query` 查看未结派发和抢占建议。`result FILE` 登记最终结果。输入文件使用对应消息中嵌套对象的内容。
- [AAOS 接口说明](AAOS.md) 列出消息实例、既有能力、等待兼容方式及待联调部分。

</details>

<details>
<summary>独立算法的代码结构、选源规则与跨夜处理</summary>

### 代码结构

| 入口 | 职责 |
| --- | --- |
| [scheduler.py](src/ocs_scheduler/scheduler.py) | 组织一次调度，复核占用和输入，处理结果、控制和恢复。 |
| [algorithm](src/ocs_scheduler/algorithm/) | 日间初排、实时选源、ToO 抢占和降级、续拍与重试计算。只使用传入的数据，可独立测试。 |
| [astronomy](src/ocs_scheduler/astronomy/) | 用 Astropy 计算可观测性，估算准备、曝光和读出耗时。 |
| [data](src/ocs_scheduler/data/) | 维护四张业务表，处理事务、占用、结果去重和进度写入。 |
| [aaos](src/ocs_scheduler/aaos/) | 监听领任务请求、编解码报文、生成 SIU、调用台站适配端。 |
| [models.py](src/ocs_scheduler/models.py) | 定义请求、条件、采样、派发和回报的数据结构。 |

### 选源与跨夜规则

1. 只导入已获批准的需求。每条需求展开为若干次采样。前一次完成并达到间隔后，下一次才能参加选择。同号同内容重送不重复入队。未派发的需求可递增 revision 改版。上游已归并的告警按 alert_id 去重。
2. 白天按可行窗口最早开始、科学优先级、最晚开始和队列号初排。优先级数值越小越靠前。初排只提供参考，夜间新任务仍可加入。日间采用一分钟网格，夜间沿预计占用时段每隔至多一分钟检查一次可观测性。短窗口和临界高度需要更精细的现场验证。
3. 空闲、自动模式、安全许可和新鲜的现场快照缺一不可。检查目标高度、大气质量、太阳高度、月距、云量、滤光片、时间窗和剩余帧耗时。时间须带时区。准备时间由台站配置统一估算。
4. 可执行的 L0 优先于 L1，同级先到先选。对当前可执行的 L2 按截止时间向前预留，能严格早于预留时刻结束的普通任务可以先拍。普通策略默认按优先级、最晚开始和初排顺序选择，配置为 `fifo` 时按初排和入队顺序选择。
5. 选中后在事务内复核并占用。未收到可信结果，重启、超时或再次询问都不会创建第二次派发。允许累计的 5 帧采样若中断时已存 3 帧，后续只补 2 帧，否则整组重拍。

### 单台站参数和例外处理

- [scheduler.yaml](config/scheduler.yaml) 统一保存经纬度、海拔、时区、观测夜分界、设备能力和开销。仅使用 [四张业务表](src/ocs_scheduler/data/schema.sql)。望远镜编号用于检查消息归属。实时安全和天气快照从台站接收，写入 events。
- 台站当地中午切换观测夜。先使截止的待拍项过期，再将剩余 L0 转 L1，L1 转普通。L2 只按截止检查。级别从入队与需求起点中较晚者起算，服务每分钟复查，重启后补齐错过的变化。正在执行或结果待查时保持占用。每次转换保留原类别并记录原因。
- L0 只抢占普通任务。若 L0 因 WEATHER 或 EQUIPMENT 保护终止且本次实存零帧，结算时转 L1。普通任务被抢占后当晚可续拍，跨夜仍未完成则补偿一级。指向或曝光失败按 max_retries 重试，默认一次，仍失败时标记 failed，终止后续依赖采样。
- 优先级取 0～99，默认 10。普通任务先扣除补偿，最低到 0，再取该值和距最晚开始时刻所剩完整步数的较小者，默认每步 600 秒。L2 依次比较截止时刻、原始优先级、队列编号。普通任务可利用预留空档，此处与两米方案的严格后随优先有差异。
- 默认最小高度 30°、最大大气质量 2、最小月距 45°、最大月面照明比例 1。end 可省略，L2 必填。光谱默认关闭，现场完成元件映射后才可配置对应的 modes 与 filters。
- samples 为采样次数，nframes 为每次的帧数，实际下发只填本次还要拍的帧数。间隔按开始到开始计算，cadence_s 为秒，或传 SIU 目标管理字段 cadence（小时），不可同时填写。缺少 started_at 时用派发时刻估算。允许累计时沿用首批有效帧的起点，仪器或探测器变化会恢复整组帧数。

</details>

<details>
<summary>ICRS 坐标约定与独立指向计算</summary>

### 目标坐标

`load` 和 `push` 接收 ICRS 十进制度坐标，赤经 `ra` 取 [0, 360)，赤纬 `dec` 取 [−90, 90]。约定位置参考历元为 J2000.0。调度器按固定方向计算，不传播自行。上游须在提交前将其他参考系的坐标转换为 ICRS。仅凭历元 2000.0 无法判断参考系。

调度器将输入数值直接写入 `obs_requests.payload`。可观测性和指向计算共用 ICRS 定义，均不做大气折射修正。可观测性使用台址配置的海拔，五参数指向函数默认海拔为零。历史数据应先核实来源，已符合 ICRS 的记录无需转换。

### 独立计算恒星指向

`radec_to_altaz` 返回方位角（北起东向）和高度角，单位为度。以下为虚拟星表与台址示例。

```bash
python azel_astropy.py \
  --utc 2025-01-01T14:00:00.123Z \
  --ra 101.287155 --dec -16.716116 \
  --lon 116.4 --lat 39.9 --height 50 \
  --pmra -546 --pmdec -1223 --parallax 379 --rv -5
```

在项目根目录激活虚拟环境后运行。原来的模块入口和长参数名仍可使用。`--pmra` 是已乘 cos(Dec) 的赤经自行，`--height` 单位为米。

- `epoch` 为星表位置参考历元（儒略年 TT，默认 2000.0）。`pm_ra_cosdec` 和 `pm_dec` 单位为 mas/yr，默认零。前者已包含 cos(Dec)，不要重复相乘。
- `parallax` 为正的周年视差（mas）。距离未知时省略，只按切平面匀速模型推算自行。`radial_velocity` 单位为 km/s，远离为正，默认零，非零时须提供正视差。
- `elevation` 是 WGS84 椭球高（米），默认零。上述选项用于独立指向计算，调度请求和 AAOS 报文未新增星表字段。

</details>

<details>
<summary>业务表、派发记录与旧库升级</summary>

### 数据库与派发记录

| 数据表 | 写入内容 | 关联方式 |
| --- | --- | --- |
| obs_requests | 上游批准的原始需求、版本和科学类别 | tel_id 与 request_id 唯一，非空 alert_id 在单台设备内唯一 |
| queue_items | 每次采样的剩余帧、当前等级、间隔和补偿 | 每个 request_id 和 sample 在单台设备内对应一条记录 |
| tasks | 每次尝试的快照、执行号、实际下发时间和结果 | dispatch_id 为主键，qid 指向采样。result 为空时占用设备和采样 |
| events | 现场条件、决定依据、降级、控制及结果事件 | 结果按 tel_id 和 event_id 去重 |

同一个目标拍四次，每次五帧，会有一条需求、四条采样记录。第一次被打断且允许续拍时，第二次尝试保留原 qid，换用新的 dispatch_id 和 AAOS 执行号。确认本次设备释放才能推进进度。实际任务数据与上报事件同时提交，重复回报不会再次累计帧数。

### 从 0.1 升级

先备份原数据库，暂停旧服务，核对未结派发后执行 `ocs-scheduler init`。该命令也可重复运行，在原四表上增加等级、补偿、重试计数、采样起点和实际下发时间。原始需求与历史快照保留。旧优先级 100 按原默认值处理为 10，更高的旧值按 99 读取。新结果消息只接受 `actual_nframes`，同步升级发送端。未经现场核对，不能手工删除未结派发。

</details>

## 验证

```bash
createdb ocs_test
export OCS_TEST_DSN='dbname=ocs_test'
python -m pytest -q
ruff check .
```

未设置 `OCS_TEST_DSN` 时跳过数据库和服务集成测试。集成测试在指定库中初始化业务表，使用随机测试望远镜编号，结束后清理该编号的记录。请使用独立测试库。

当前面向单台站。台站适配端负责采集遥测、提供安全许可、核实文件、响应控制与查询。配置默认只开放成像模式。完整原生进程链、设备停稳和 L0 五秒时限需要现场联调。

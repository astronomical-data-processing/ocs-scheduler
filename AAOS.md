# AAOS 接入说明

## 四容器版的定时轮询

启用 `OCS_LAB` 时，hello 携带台站编号和 run，后续使用该场次的虚拟 tel_id。单条双向 TCP 连接沿用 v1 长度帧、会话关联和心跳。业务调度仅由 AAOS 的 `poll` 触发。ToO 由上游写入数据库。以下示例为开夜后第 60 秒的空闲请求体，时间戳为 UTC，next_poll 是相对于开夜的模拟秒数。

```json
{
  "GENERAL-INFO": {"operate": "poll", "request_id": "poll-001"},
  "TELESCOPE-INFO": {"tel_id": 123456},
  "pose": [180, 45], "next_pose": [180, 45], "next_poll": 120,
  "conditions": {"observed_at": "2026-12-14T12:01:00Z", "safe": true, "automatic": true, "idle": true, "cloud_pct": 5},
  "current": null, "receipt": null, "result": null, "closing": false
}
```

运行期间 current 携带 dispatch_id、目标 id、已读出 frames 和预计结束秒数 end。receipt 携带 dispatch_id、task_id 和 dispatched_at。正常结束或终止后 current 为空，result 携带终态、实际帧数和释放状态。结果与领取请求合并发送，收到匹配 event_id 的 ack 后才清除本地回报。回复丢失时沿用原 request_id 重试。

| OCS.action | 含义 |
| --- | --- |
| TASK | 已占用采样，按 record 执行。 |
| WAIT | 等待下次轮询，reason 给出原因。 |
| CONTINUE | 保持当前观测，本地安全联锁始终有效。 |
| L0_AVAILABLE | target 预计在 at 时可执行，AAOS 自主判断是否中断。 |

正常任务结束和告警都不触发额外请求。手动封存或到达观测夜终点时，有未结结果则执行收尾结算，禁止派发新任务。新旧服务端和模拟器需配套升级。

## 独立旧版协议与样例

下面的分步 request、conditions、bind、sent、result 与反向控制适用于未启用 OCS_LAB 的旧版独立服务。

## TCP v1 与虚拟台站

本版的服务端与虚拟台站只使用一条双向 TCP 长连接。默认端点为 scheduler:9100。每帧以大端无符号 32 位整数表示后续 UTF-8 JSON 对象的字节数，允许 1 至 65536 字节，末尾不加 NUL。错误长度、截断或无效 JSON 会关闭会话。仅用于隔离的 Compose 网络，握手密钥明文传输，不要对公网开放。

首帧为 `{"v":1,"kind":"hello","run":"night-01","tel_id":1001,"key":"<部署密钥>"}`。调度器返回 welcome、session、utc 和 anchor。有效新连接替换旧会话，原会话的未完成调用失败。握手后普通消息示例如下。

```json
{"v":1,"id":"a1","kind":"request","body":{"GENERAL-INFO":{"operate":"bind"},"TELESCOPE-INFO":{"tel_id":1001},"receipt":{"dispatch_id":"D17","task_id":"81"}}}
{"v":1,"id":"s1","kind":"response","reply_to":"a1","body":{"ack":"D17"}}
```

body 是本文后续的业务对象。回复按 reply_to 分发，超时后的迟到回复丢弃。业务失败时 body 包含 error。每 5 秒真实时间发送 ping，收到后回 pong，连续 15 秒无消息则断开。重连按 1、2、4 秒退避至 30 秒并加入抖动。任务编号和事件编号跨连接保持不变。

虚拟台站遇到网络中断继续执行当前曝光，原子替换 /state/device.json，保留未确认结果。恢复后先校验时间锚点和派发记录，重发原结果，收到确认才申请下一任务。调度器以 tel_id 和 event_id 去重。同编号不同内容视为冲突。

## 已核对的原生路径（仅作迁移参考）

原生 C 客户端仍使用旧协议，不能直接连接本版 TCP 端点。以下原生路径保留供后续适配参考。

依据 AAOS 本地源码版本 `93c4bd3`。观测线程调用 `scheduler_get_task_by_telescope_id` 或名称入口，经 RPC 到台站。台站的 `__Scheduler_get_task_by_telescope_id` 在 `unix_stream` 模式下调用 `__Scheduler_ipc_write_and_read`，按配置的 `sock_file` 主动连接 Python 监听端。每次请求一个连接。不要让两个进程同时监听同一路径。

- 每条消息由 4 字节本机字节序无符号长度和 UTF-8 JSON 构成，约定上限 4096 字节。原生领任务请求不含末尾 NUL。服务端亦接受长度包含一个末尾 NUL 的消息。回复长度包含 NUL，方便 C 端解析。
- 生产环境须把套接字放入仅可信台站进程可读写的私有目录。能连接该套接字的进程可提交结果和现场条件。不要直接暴露给网络。
- 取任务的时间以调度端 UTC 时钟为准。原生 `timestam` 只作兼容字段。台站和调度时钟必须同步。

原生领任务请求示例

```json
{"GENERAL-INFO":{"operate":"request","timestam":"2026-12-14T14:00:00Z"},"TELESCOPE-INFO":{"tel_id":1001}}
```

选中目标时返回的 SIU 示意

```json
{
  "GENERAL-INFO": {
    "operate": "request",
    "dispatch_id": "D17",
    "category": "private"
  },
  "TELESCOPE-INFO": {
    "tel_id": 1001,
    "telescop": "VT1",
    "instrume": "imager",
    "detname": "VD1",
    "mode": "image",
    "filter": "R",
    "exptime": 60.0,
    "nframes": 5
  },
  "TARGET-INFO": {
    "targname": "M31",
    "targ_id": 2140282,
    "nside": 1024,
    "targ_ra": 10.6847,
    "targ_dec": 41.2688,
    "epoch": 2000.0,
    "expired": "2026-12-14T22:00:00.000Z"
  },
  "OCS": {
    "action": "TASK",
    "latest_start": "2026-12-14T21:54:00.000Z"
  }
}
```

原生台站负责生成数值型 `task_id`。适配端要在执行前持久化它与调度端 `dispatch_id` 的对应关系。图像以现场核实的文件为准。一个 SIU 对应一次采样的本次尝试，曝光帧数用原生线程读取的 `nframes`。

原生请求没有询问号。下面的兼容等待只用于这一路径。带询问号的适配端只收到 OCS 组，应在进入原生建号路径之前识别 WAIT。

```json
{"TARGET-INFO":{"targname":"daytime","expired":"2026-12-14T14:00:30.000Z"},"OCS":{"action":"WAIT","reason":"stale_conditions","retry_at":"2026-12-14T14:00:30.000Z"}}
```

当前原生线程只识别特定等待标记。这里借用 `daytime` 进入定时等待，实际原因在 `OCS.reason`。省略 `GENERAL-INFO` 避免台站对等待建科学任务。该兼容方式不代表当前是白天，也不能控制开窗或提前唤醒。原生线程有领任务前开窗的路径，台站必须独立执行安全联锁。

## 需要台站配合的扩展

以下消息已在 Python 侧提供。原生状态上报只带执行号与状态，不能直接提供这些完整数据。台站适配端在已认证的同一连接内发送。

### 现场快照

```json
{"GENERAL-INFO":{"operate":"conditions"},"TELESCOPE-INFO":{"tel_id":1001},"conditions":{"observed_at":"2026-12-14T14:00:00Z","safe":true,"automatic":true,"idle":true,"cloud_pct":5}}
```

台站定期汇总真实气象、设备和控制权。安全条件不明时必须撤回许可。缺失、过期或未来的快照都不能用于派发。现场保护不能等待选源结果。

### 需求和紧急告警

```json
{"GENERAL-INFO":{"operate":"push"},"TELESCOPE-INFO":{"tel_id":1001},"request":{"request_id":"alert-1","level":"L0","target":"test-alert","ra":15,"dec":32,"start":"2026-12-14T14:00:00Z","end":"2026-12-14T14:30:00Z","filter":"R","exptime":10,"nframes":2}}
```

这里的 `push` 是单条已批准需求的扩展格式。原生上级任务块是单向写入，须先转换数据结构，不能依赖该通道读取确认。主动查询或单条推送的回复中可能有 `advice`。只有可观测的 L0 才建议中断普通任务，当前已执行 L0 时新告警排队。

### 核对与控制

```json
{"GENERAL-INFO":{"operate":"query"},"TELESCOPE-INFO":{"tel_id":1001}}
```

返回 `active` 与 `advice`。在 `GENERAL-INFO` 增加 `dispatch_id` 则查询该次派发的 `record`，包括已收到的终态。示例控制建议如下。

```json
{"action":"INTERRUPT","dispatch_id":"D17","qid":7}
```

台站适配端读取建议，立即复核当前执行号和派发号，以动作、派发号和 qid 去重，决定是否安全停止。若已在执行另一项任务，应拒绝旧命令。空闲时的 `WAKEUP` 仅建议重新询问。在线时通过现有 TCP 会话发送控制命令，离线时仅返回建议。适配端应在告警到达时读取建议，并定期复查尚未可观测的告警。受理中断并不释放占用。

### 执行完成或终止

```json
{"GENERAL-INFO":{"operate":"result"},"TELESCOPE-INFO":{"tel_id":1001},"result":{"event_id":"E42","dispatch_id":"D17","task_id":"81","actual_nframes":3,"status":"INCOMPLETE","reason":"PREEMPTED","phase":"EXPOSING","ended_at":"2026-12-14T14:04:00Z","released":true,"result_ref":"manifest-81"}}
```

- 正常完成使用 `COMPLETE`，实存帧数必须等于本次计划。中途终止使用 `INCOMPLETE` 并给出原因。执行号用字符串传递。终态只在确认设备释放后受理，无需逐帧发送消息。
- 收到 `{"ack":"E42"}` 表明结果已经提交。丢失确认时原样重发，事件号相同而内容不同会被拒绝。若现场文件清单未齐，先核查，保持占用。
- 原生询问没有稳定的询问编号。可扩展 `GENERAL-INFO.request_id`。原询问尚未绑定、配置相同、条件仍允许时重放同一派发。已绑定或已结算时返回 WAIT。请求或回复丢失时先查派发号，核对 AAOS 日志和图像，再补报。仅在确认从未启动且设备空闲时，才允许以 `INCOMPLETE`、`NOT_STARTED`、0 帧和 `released=true` 收尾，此时可省略执行号。
- 异常报文的 `error` 回复不授权执行。台站应限制重试并报警。不得凭连接中断、超时或设备空闲单独推断原任务已完成。

## 单台站适配协议 V0.14

所有扩展沿用前面的长度和 JSON 封装。下表中的操作名放在 `GENERAL-INFO.operate`，设备号固定放在 `TELESCOPE-INFO.tel_id`。科学需求号在 request 内容中，领任务询问号在报头中，两者不能混用。AAOS 站级原生请求只负责领任务，其他操作由站级适配端对接。

| 调用方向 | 操作 | 数据与应答 |
| --- | --- | --- |
| 台站 → 算法 | request | 报头带稳定的 request_id。先按 OCS.action 分流，TASK 再按 dispatch_id 去重并检查 latest_start。 |
| 台站 → 算法 | bind | 发送 `"receipt":{"dispatch_id":"D17","task_id":"81"}`。必须在交付执行前收到 `{"ack":"D17"}`，相同绑定可重试。 |
| 台站 → 算法 | sent | receipt 另带 dispatched_at，记录下发观测指令的 UTC 时刻。重复消息保持时间相同。 |
| 上游 → 算法 | push | request 带 revision、alert_id、alert_received_at 和观测参数。外部天文事件先归并为唯一跟踪需求，重复内容只入队一次。 |
| 上游 → 算法 | withdraw | 发送 `"withdraw":{"request_id":"m31-r","revision":1}`，返回 withdrawn 条数。在途任务须先结清。 |
| 适配端 → 算法 | reconcile | 报头带 dispatch_id，算法主动向台站查询。只有完整且编号相符的 result 才按原事件处理。 |
| 算法 → 台站 | query | 顶层带 dispatch_id，回显该编号，可附完整 result。只报空闲或 UNKNOWN 不释放派发。 |
| 算法 → 台站 | control | command 包含 action、qid、command_id，中断另带 dispatch_id。返回同一 command_id 和布尔值 accepted。未知和超时保留占用，收到同一命令不得重复操作设备。 |
| 算法 → 台站 | etc | request 带 mag_lim 且没有 exptime。须返回正数 exptime 和整数 nframes，总曝光不能超过 7200 秒。没有可用解则拒绝入队。 |

算法通过相同的会话调用台站。push 和 conditions 可触发控制检查。设备安全由台站独立保障。

字段按 AAOS 93c4bd3 的 drivers/thread.c 和 drivers/scheduler.c 读取路径确定。调度端原样发送 ICRS 十进制度坐标 targ_ra、targ_dec，epoch 仍为 2000.0，表示位置参考历元。报文没有单独的参考系字段，联调时须核对接收端的坐标约定。targ_id 是同一组 ICRS 坐标对应的 HEALPix RING 像元，nside 默认为 1024，须与台站一致。像元不具有需求唯一性。显式 category 优先，缺省普通任务用 private，后随任务用 ToO，降级仍保留来源。在接入科学数据权限管理前，请上游显式指定正确类别。原生任务编号由台站生成，跨 cJSON 的数值要核验往返精度。天气保留名沿用原生拼写 `bad wearther`，不能当目标名使用。

按派发号查询时，alert_response_s 为响应秒数。L0 响应耗时取 tasks.dispatched_at 减去原始 alert_received_at。仅在两者均存在且台站时钟同步时统计。中断受理、开始曝光与实际下发是三个不同时间点。当前测试验证消息交互，不能替代原生设备计时。

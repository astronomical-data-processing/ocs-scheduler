// 望远镜与调度器共用的页面入口，负责实时同步、独立回放、状态展示和模拟控制。
import "./style.css";
import { scene, colors, grid, point, pose } from "./sky";
// 按 CSS 选择器获取首个匹配元素。
const $ = (q) => document.querySelector(q),
  // 按编号获取页面元素。
  el = (id) => document.getElementById(id);
const scope = location.pathname != "/scheduler";
// 按调度等级配色生成目标标签。
const tag = (l) =>
  '<span class="tag" style="color:' +
  colors[l] +
  '">' +
  (l === "normal" ? "普通" : l) +
  "</span>";
const label = {
  weather: "恶劣天气",
  safe: "保护停机",
  tcp: "通信中断",
  expose: "曝光失败",
  slew: "转向失败",
  clear: "全部恢复",
};
// 生成打开指定操作弹窗的按钮。
const buttons = (op, name) =>
  '<button data-modal="' + op + '">' + name + "</button>";
// 创建带标题、附加控件和内容容器的面板。
const panel = (title, id, extra = "", cls = "pad") =>
  '<section class="panel"><div class="bar"><h2>' +
  title +
  "</h2>" +
  extra +
  '</div><div id="' +
  id +
  '" class="' +
  cls +
  '"></div></section>';
// 生成指标名称与数值的展示块。
const kv = (name, val) =>
  '<div><span class="label">' + name + "</span><b>" + val + "</b></div>";
// 把两项内容放在同一行的左右两端。
const pair = (a, b) =>
  '<div class="row"><span>' + a + "</span><span>" + b + "</span></div>";
// 以两位小数显示角度。
const degree = (x) => x.toFixed(2) + "°";
// 将比例换算为百分数并限制在 0 到 100 之间。
const percentage = (x) => Math.max(0, Math.min(100, x * 100));
const names = {
  weighted: "普通源加权评分",
  priority: "优先级与时间窗",
  fifo: "初排顺序",
  L0: "L0 紧急抢占",
  L1: "L1 优先派发",
  L2: "L2 截止时间保障",
  busy: "设备忙",
  unsafe_or_manual: "安全联锁",
  stale_conditions: "条件过期",
};
// 将决策原因翻译为中文，未知原因保留原文。
const desc = (v) => names[v] || v;
const levels = Object.keys(colors).slice(0, 4);
const header = ["望远镜监控", "调度器总览"][+!scope];
$("h1").textContent = header;
document.title = header + " · OCS";
$("nav").children[+!scope].className = "active";
el("actions").innerHTML =
  buttons("alert", "＋ 注入 ToO") + buttons("fault", "设备与故障");
el("workspace").className = scope ? "scope" : "";
el("workspace").innerHTML = scope
  ? '<div id="view"><canvas></canvas><div class="hud"><b>VT1 &nbsp; / &nbsp; ALT–AZ</b><small>拖动旋转 · 滚轮缩放 · 点击目标</small></div><div class="tools"><button id="globe">天球全景</button><button id="follow">跟随</button><button id="reset">复位</button><button id="layerBtn">图层 ▾</button></div><div id="layers" hidden></div><div id="targetLabel" hidden></div><div id="axes" class="axes"></div></div><div class="stack">' +
    panel("当前观测", "task", '<span id="phase"></span>') +
    panel("设备状态", "device") +
    panel("观测事件", "feed", "", "") +
    "</div>"
  : '<section id="stats" class="panel stats"></section>' +
    panel(
      "整夜观测时间轴",
      "timeline",
      '<div class="legend">' + levels.map((k) => tag(k)).join("") + "</div>",
      "tracks",
    ) +
    '<div class="pair">' +
    panel("当前观测", "task", '<span id="phase"></span>') +
    panel(
      "最近一次调度",
      "decision",
      '<button data-modal="decision">决策详情 ↗</button>',
    ) +
    '</div><div class="pair">' +
    panel(
      "上游原始列表",
      "queue",
      '<select id="filter" aria-label="队列筛选">' +
        ["普通", "全部", "L0", "L1", "L2", "不可观测", "已完成"]
          .map((k) => "<option>" + k + "</option>")
          .join("") +
        "</select>",
      "scroll",
    ) +
    panel(
      "普通源候选评分",
      "scores",
      '<span class="label" id="pool"></span>',
      "scroll",
    ) +
    '</div><div class="pair">' +
    panel(
      "AAOS 轮询记录",
      "polls",
      '<span id="cycle" class="label"></span>',
      "scroll",
    ) +
    panel("实时事件流", "feed", "", "") +
    "</div>";
let lastSpeed = 10,
  replay = false,
  historyRun = "",
  run = "",
  cfg,
  events = [],
  stamp,
  serverAt = 0,
  wall = 0,
  rate = 0,
  offset = 0,
  playing = false,
  speed = 10,
  pos = 0,
  cursor = 0,
  s = null,
  active = "",
  lastOk = 0,
  busy = false;
// 从最近同步点推算实时进度，最多外推两秒并限制在本夜内。
const liveTime = () =>
  Math.min(
    cfg.duration,
    serverAt + Math.min(2, (performance.now() - wall) / 1000) * rate,
  );
// 返回当前页面的显示时间，独立回放不能超过已同步的进度。
const time = () =>
  replay
    ? Math.min(
        serverAt,
        pos + (playing ? ((performance.now() - cursor) / 1000) * speed : 0),
      )
    : liveTime();
// 将开夜后的秒数格式化为北京时间，可省略秒数。
const fmt = (t, short = false) =>
  new Date((cfg.epoch + t + 8 * 3600) * 1000)
    .toISOString()
    .slice(11, short ? 16 : 19);
// 同步回放与实时模式的按钮、倍率和控制权限。
function syncMode() {
  el("live").className = replay ? "" : "on";
  el("replay").className = replay ? "on" : "";
  el("runs").hidden = !replay;
  el("speed").innerHTML = [1, 2, 5, 10, 20, 30, 60, 120]
    .map((x) => '<option value="' + x + '">' + x + "×</option>")
    .join("");
  const selected = replay ? speed : rate || lastSpeed;
  if (![...el("speed").options].some((o) => +o.value === selected))
    el("speed").add(new Option(selected + "×", selected));
  el("speed").value = selected;
  el("play").textContent = (replay ? playing : rate) ? "Ⅱ" : "▶";
  el("play").title = (replay ? "回放" : "全局模拟") + "暂停 / 继续";
  el("mode").textContent = replay ? "独立回放" : "全局模拟";
  document
    .querySelectorAll(
      '[data-modal="alert"],[data-modal="new"],[data-modal="fault"]',
    )
    .forEach((b) => (b.disabled = replay));
}
// 将本页回放定位到指定时刻并设置播放状态。
function seek(t, go = false) {
  replay = true;
  historyRun = run;
  cursor = performance.now();
  pos = +t;
  playing = go;
  syncMode();
  stamp = null;
}
// 拖动时间轴时切换到本页回放。
el("seek").oninput = (e) => seek(e.target.value);
// 从当前显示时刻开始回放。
el("replay").onclick = () => seek(time());
// 退出回放并重新拉取活动观测夜的数据。
el("live").onclick = () => {
  replay = false;
  if (active !== run) offset = 0;
  historyRun = "";
  stamp = null;
  syncMode();
  poll();
};
// 切换历史观测夜时重置播放位置和事件偏移。
el("runs").onchange = (e) => {
  historyRun = e.target.value;
  pos = 0;
  playing = false;
  offset = 0;
  poll();
};
// 在回放时控制本页播放，在实时模式下控制全局模拟时钟。
el("play").onclick = () =>
  replay
    ? seek(time(), !playing)
    : command({ op: "rate", value: rate ? 0 : +el("speed").value });
// 改变倍率时保持回放位置连续，实时模式下向服务器提交倍率。
el("speed").onchange = (e) => {
  const v = +e.target.value;
  if (replay) {
    seek(time(), playing);
    speed = v;
    syncMode();
  } else command({ op: "rate", value: v });
};
// 短暂显示操作结果或通信错误。
function notice(msg) {
  el("notice").textContent = msg;
  clearTimeout(notice.timer);
  notice.timer = setTimeout(() => (el("notice").textContent = ""), 4000);
}
// 提交模拟控制命令并处理服务器反馈。
async function command(payload) {
  if (replay || busy) return;
  busy = true;
  try {
    const res = await fetch("/api", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-OCS": "control" },
      body: JSON.stringify({ ...payload, run }),
    });
    const d = await res.json();
    if (!res.ok) throw Error(d.error);
    if (payload.op === "new") offset = 0;
    el("panel").close();
    notice(payload.op === "new" ? "已启动新模拟夜" : "操作已提交");
    await poll();
  } catch (e) {
    if (el("panel").open) {
      const msg = document.createElement("p");
      msg.textContent = e.message;
      el("content").append(msg);
    } else notice(e.message);
  } finally {
    busy = false;
  }
}
let polling = false;
// 按事件偏移增量同步所选观测夜，避免重复发起请求。
async function poll() {
  if (polling) return;
  polling = true;
  try {
    const selected = historyRun;
    const res = await fetch(
      "/api?offset=" +
        (selected && selected !== run ? 0 : offset) +
        (selected ? "&run=" + selected : ""),
    );
    const x = await res.json();
    if (!res.ok) throw Error(x.error);
    if (selected !== historyRun) return;
    if (x.run !== run && !x.cfg) {
      offset = 0;
      return;
    }
    if (x.cfg) {
      if (run && x.run !== run) el("panel").close();
      cfg = x.cfg;
      run = x.run;
      events = [];
      stamp = null;
      el("runs").innerHTML = x.runs
        .map((k) => '<option value="' + k + '">' + k + "</option>")
        .join("");
      el("runs").value = run;
      el("from").textContent = fmt(0, true);
      el("to").textContent = fmt(cfg.duration, true);
    }
    if (x.events.length) {
      events.push(...x.events);
      stamp = null;
    }
    offset = x.offset;
    active = x.active;
    serverAt = x.time;
    wall = lastOk = performance.now();
    if (rate !== x.rate || x.cfg) {
      rate = x.rate;
      if (rate) lastSpeed = rate;
      syncMode();
    }
    render();
  } catch (e) {
    el("link").textContent = "等待连接";
    console.warn(e);
  } finally {
    polling = false;
  }
}
// 仅用指定时刻及之前的事件重建任务、设备和调度状态。
function snapshot(t) {
  const past = events.filter((e) => e.t <= t);
  if (stamp === past.length) return;
  stamp = past.length;
  // 筛选指定类型的历史事件。
  const by = (k) => past.filter((e) => e.kind === k),
    // 取得该类型最近发生的一条事件。
    last = (k) => past.findLast((e) => e.kind === k);
  const jobs = by("job").map((e) => e.job),
    finished = by("finish"),
    ends = new Map(finished.map((e) => [e.result.dispatch_id, e.t]));
  const job =
    jobs.at(-1) && !ends.has(jobs.at(-1).dispatch) ? jobs.at(-1) : null;
  const failed = new Set();
  const failedCount = {};
  for (const e of finished) {
    if (["SLEW_FAILED", "EXPOSE_FAILED"].includes(e.result.reason)) {
      failedCount[e.id] = (failedCount[e.id] || 0) + 1;
      if (failedCount[e.id] > 1) failed.add(e.id);
    }
  }
  const done = new Set(
    finished.filter((e) => e.result.status === "COMPLETE").map((e) => e.id),
  );
  const items = cfg.items.concat(by("alert").map((e) => e.r)),
    cmd = last("command");
  s = {
    run,
    cfg,
    time,
    past,
    jobs,
    finished,
    ends,
    job,
    done,
    failed,
    items,
    decision: last("decision"),
    polls: by("poll"),
    faults: cmd?.faults || [],
    cloud: cmd?.cloud ?? 5,
    online: last("link")?.online,
    pose: finished.at(-1)?.pose || [180, 45],
    forecast: last("forecast")?.blocks || [],
  };
  drawStatic();
}
// 把事件类型和相关参数转换为记录列表中的说明。
const eventName = (e) =>
  ({
    poll: "轮询 · " + e.action,
    archive: "本场已封存",
    start: "模拟夜开始",
    end: "本轮观测结束",
    link: e.online ? "AAOS 已连接" : "AAOS 断开",
    decision: "选源 · " + (e.pick || "等待") + "  ↗",
    alert: e.source + "告警 · " + e.r?.id,
    job: "转向 " + e.job?.r.id,
    frame: e.id + " · 第 " + e.num + " 帧读出",
    finish: e.id + " · " + (e.result?.reason || "完成"),
    ack: e.id + " 结果确认",
    control: e.action + " " + e.id,
    command: {
      fault: label[e.value],
      alert: "注入 " + e.value,
      rate: "模拟倍率 " + e.value + "×",
      cloud: "云量 " + e.value + "%",
    }[e.op],
  })[e.kind];
// 汇总本轮候选数量、选中目标和决策依据。
function rowInfo(d) {
  const a = Object.values(d.details),
    n = a.filter((v) => !v.why).length;
  return (
    '<div class="compare">' +
    kv("待选任务", d.rows.length) +
    kv("已评估", a.length) +
    kv("通过检查", n) +
    "</div>" +
    pair('<span class="green">' + (d.pick || "等待") + "</span>", fmt(d.t)) +
    "<small>" +
    desc(d.reason) +
    (d.pick ? " · 预计转向 " + d.details[d.pick].slew.toFixed(1) + " s" : "") +
    "</small>"
  );
}
// 按上游顺序生成队列表，可切换为单次决策的完整明细。
function table(d, all = false) {
  const completed = new Map(s.finished.map((e) => [e.id, e.result]));
  const filter = all ? "全部" : el("filter").value;
  const list = all
    ? [...d.rows]
    : s.items.map((r) => d?.rows.find((x) => x.id === r.id) || r);
  list.sort((a, b) => (a.order ?? Infinity) - (b.order ?? Infinity));
  return (
    "<table><thead><tr><th>目标</th><th>等级</th><th>上游排名</th><th>最晚开始</th><th>转向</th><th>耗时</th><th>判断</th></tr></thead><tbody>" +
    list
      // 合并目标的执行结果和候选检查信息，生成表格行。
      .map((r) => {
        const a = d?.details[r.id],
          done = !all && s.done.has(r.id);
        if (
          filter !== "全部" &&
          !(
            (filter === "已完成" && done) ||
            (filter === "不可观测" && a?.why && !done) ||
            filter === (r.level === "normal" ? "普通" : r.level)
          )
        )
          return "";
        const why =
          !all && s.failed.has(r.id)
            ? "失败"
            : !all && !done && r.end <= time()
              ? "已过期"
              : done
                ? "已完成"
                : !all && s.job?.r.id === r.id
                  ? "执行中"
                  : !all && completed.has(r.id)
                    ? "待续拍"
                    : r.id === d?.pick
                      ? "选中"
                      : !a
                        ? "未评估"
                        : a.why || "候选";
        return (
          '<tr data-id="' +
          r.id +
          '"><td>' +
          r.id +
          "</td><td>" +
          tag(r.level) +
          "</td><td>" +
          (r.level === "normal" ? (r.order ?? "—") : "—") +
          "</td><td>" +
          (a ? fmt(a.latest) : "—") +
          "</td><td>" +
          (a ? a.slew.toFixed(1) + "s" : "—") +
          "</td><td>" +
          (a ? Math.ceil(a.span) + "s" : "—") +
          '</td><td class="' +
          (r.id === d?.pick ? "green" : "muted") +
          '">' +
          why +
          "</td></tr>"
        );
      })
      .join("") +
    "</tbody></table>"
  );
}
// 生成普通源候选的分项评分与总分表。
function scores(d) {
  const rows = Object.values(d?.details ?? {})
    .filter((a) => a.factors)
    .sort((a, b) => b.score - a.score);
  if (!rows.length)
    return '<div class="pad muted">本次没有普通源参与评分</div>';
  const keys = ["order", "slew", "urgency", "quality"];
  return (
    "<table><thead><tr><th>目标</th><th>序号</th>" +
    ["排名", "转向", "紧迫", "质量"]
      .map(
        (name, i) =>
          "<th>" +
          name +
          " " +
          Math.round(cfg.weights[keys[i]] * 100) +
          "%</th>",
      )
      .join("") +
    "<th>总分</th></tr></thead><tbody>" +
    rows
      .map(
        (a) =>
          '<tr data-id="' +
          a.id +
          '" class="' +
          (a.id === d.pick ? "green" : "") +
          '"><td>' +
          a.id +
          "</td><td>" +
          a.rank +
          "</td>" +
          keys
            .map(
              (k) =>
                "<td>" +
                (a.factors[k] * cfg.weights[k] * 100).toFixed(1) +
                "</td>",
            )
            .join("") +
          "<td><b>" +
          (a.score * 100).toFixed(2) +
          "</b></td></tr>",
      )
      .join("") +
    "</tbody></table>"
  );
}
// 事件集合变化时重绘记录、队列和时间轴等面板。
function drawStatic() {
  const { past, decision: d, job: j, items, jobs, ends, done } = s;
  el("feed").innerHTML = past
    .map((e, i) => [e, i])
    .reverse()
    .filter(([e]) => e.kind !== "forecast")
    .filter(([e], i) => i < 150 || e.kind === "decision")
    .map(
      ([e, i]) =>
        '<div class="event" data-event="' +
        i +
        '"><span class="clock">' +
        fmt(e.t) +
        "</span>" +
        eventName(e) +
        "</div>",
    )
    .join("");
  if (scope) {
    el("device").innerHTML =
      pair("驱动与相机", s.faults.includes("safe") ? "保护停机" : "正常") +
      pair(
        "天气 / 云量",
        (s.faults.includes("weather") ? "恶劣" : "安全") +
          " · " +
          s.cloud +
          "%",
      ) +
      pair("通信", s.online ? "TCP 已连接" : "TCP 断开") +
      pair("已完成目标", done.size + " / " + items.length);
    return;
  }
  el("stats").innerHTML =
    kv("任务总量", items.length) +
    kv(
      "待观测",
      Math.max(
        0,
        items.filter(
          (r) => r.end > time() && !done.has(r.id) && !s.failed.has(r.id),
        ).length - (j ? 1 : 0),
      ),
    ) +
    kv("执行中", j ? 1 : 0) +
    kv("已完成", done.size) +
    kv(
      "中断 / 失败",
      s.finished.filter((e) => e.result.status !== "COMPLETE").length,
    ) +
    kv("ToO 告警", items.length - cfg.items.length);
  el("decision").innerHTML = d ? rowInfo(d) : "等待首次选源";
  const actual = jobs.map((x) => ({
    ...x,
    id: x.r.id,
    level: x.r.level,
    end: ends.get(x.dispatch) ?? x.end,
    open: !ends.has(x.dispatch),
  }));
  // 按任务起止时间绘制一条观测轨道。
  const track = (label, rows, opacity) =>
    '<div class="rail"><label>' +
    label +
    "</label>" +
    rows
      .map(
        (r) =>
          '<button class="block" data-id="' +
          r.id +
          '" title="' +
          r.id +
          " · " +
          fmt(r.start) +
          " – " +
          fmt(r.end) +
          '" style="left:' +
          percentage(r.start / cfg.duration) +
          "%;width:" +
          percentage((r.end - r.start) / cfg.duration) +
          "%;background:" +
          colors[r.level] +
          ";opacity:" +
          opacity +
          '" ' +
          (r.open ? 'data-start="' + r.start + '"' : "") +
          "></button>",
      )
      .join("") +
    '<i class="marker"></i></div>';
  el("timeline").innerHTML =
    '<div class="ticks">' +
    Array.from({ length: 6 }, (_, i) => fmt((cfg.duration * i) / 5, true))
      .map((a) => "<span>" + a + "</span>")
      .join("") +
    "</div>" +
    track("实际执行", actual, 1) +
    track("实时预测", s.forecast, 0.48);
  el("queue").innerHTML = table(d);
  el("scores").innerHTML = scores(d);
  el("pool").textContent = cfg.candidates
    ? "TOP " + cfg.candidates + " · 加权分 / 100"
    : "历史场次";
  el("cycle").textContent = cfg.poll_s ? "每 " + cfg.poll_s + " 模拟秒" : "";
  el("polls").innerHTML =
    "<table><thead><tr><th>模拟时间</th><th>当前目标</th><th>云量</th><th>回报</th><th>调度回复</th></tr></thead><tbody>" +
    s.polls
      .slice()
      .reverse()
      .map(
        (e) =>
          "<tr><td>" +
          fmt(e.t) +
          "</td><td>" +
          (e.current?.id ?? "空闲") +
          "</td><td>" +
          e.cloud +
          "%</td><td>" +
          (e.ack ? "已结算" : "—") +
          "</td><td>" +
          e.action +
          " " +
          (e.target ?? "") +
          "</td></tr>",
      )
      .join("") +
    "</tbody></table>";
}
if (!scope)
  // 筛选条件变化时只刷新目标列表。
  el("filter").onchange = () => (el("queue").innerHTML = table(s.decision));
// 按当前页面时间更新观测进度、设备读数和时间指针。
function render() {
  if (!cfg) return;
  const t = time();
  snapshot(t);
  if (replay && playing && t >= serverAt) seek(t);
  const j = s.job,
    r = j?.r,
    off = s.faults.some((k) => ["safe", "weather"].includes(k));
  el("subtitle").textContent =
    "VT1   /   " +
    new Date((cfg.epoch + 28800) * 1000).toISOString().slice(0, 10) +
    "   ·   " +
    run;
  el("time").innerHTML = "<small>模拟时间 UTC+8</small>" + fmt(t);
  el("link").innerHTML =
    '<span class="' +
    (s.online ? "green" : "red") +
    '"><i class="dot"></i>' +
    (performance.now() - lastOk > 3000
      ? "数据中断"
      : replay
        ? "历史回放"
        : t >= cfg.duration
          ? "本轮结束"
          : s.online
            ? "AAOS 在线"
            : "AAOS 离线") +
    "</span>";
  el("seek").max = cfg.duration;
  el("seek").value = t;
  el("play").disabled = el("speed").disabled = !replay && t >= cfg.duration;
  el("seek").style.backgroundSize = percentage(t / cfg.duration) + "% 100%";
  if (!replay && !rate && t < cfg.duration)
    el("mode").textContent = "模拟已暂停";
  const elapsed = j ? t - j.start : 0,
    ex = j ? elapsed - j.motion.slew - j.motion.settle : 0,
    step = r ? r.exptime + cfg.readout : 1;
  const upcoming = s.polls.at(-1)?.next_poll;
  const stage = off
    ? "安全停机"
    : !j
      ? t >= cfg.duration
        ? "本轮结束"
        : upcoming && upcoming > t
          ? "等待轮询 · " + Math.ceil(upcoming - t) + " s"
          : "等待派发"
      : elapsed < j.motion.slew
        ? "正在转向"
        : ex < 0
          ? "到位稳定"
          : ex % step < r.exptime
            ? "跟踪曝光"
            : "读出中";
  el("phase").innerHTML = '<span class="tag green">' + stage + "</span>";
  const [a, h] = pose(s, t);
  if (scope)
    el("axes").innerHTML =
      kv("AZ · 方位角", degree(a)) + kv("ALT · 高度角", degree(h));
  else {
    document
      .querySelectorAll(".marker")
      .forEach((m) => (m.style.left = percentage(t / cfg.duration) + "%"));
    document
      .querySelectorAll("[data-start]")
      .forEach(
        (m) =>
          (m.style.width =
            percentage((t - +m.dataset.start) / cfg.duration) + "%"),
      );
  }
  el("task").innerHTML = j
    ? pair('<b class="big">' + r.id + "</b>", tag(r.level)) +
      (scope
        ? '<div class="kv">' +
          kv("赤经 RA", degree(r.ra)) +
          kv("赤纬 DEC", degree(r.dec)) +
          kv("滤光片", r.filter) +
          kv("转向用时", j.motion.slew.toFixed(1) + " s") +
          "</div>"
        : "") +
      pair(
        "第 " +
          Math.max(1, Math.min(r.nframes, Math.floor(ex / step) + 1)) +
          " / " +
          r.nframes +
          " 帧",
        r.exptime + " s · " + r.filter,
      ) +
      '<div class="progress"><i style="width:' +
      percentage(elapsed / (j.end - j.start)) +
      '%"></i></div>' +
      pair(
        "<small>预计结束 " + fmt(j.end) + "</small>",
        "<small>剩余 " + Math.max(0, Math.ceil(j.end - t)) + " s</small>",
      )
    : '<div class="empty">' +
      (off
        ? "安全条件未恢复"
        : t >= cfg.duration
          ? "观测结束 · 可切换历史回放"
          : "等待可执行任务") +
      "</div>";
}
if (scope) scene(el("view"), () => s, showTarget);
setInterval(poll, 550);
setInterval(render, 150);
poll();
// 设置详情窗口的标题、内容和宽度并打开窗口。
function open(title, body, wide = false) {
  el("panel").className = wide ? "wide" : "";
  $("#panel h2").textContent = title;
  el("content").innerHTML = body;
  if (!el("panel").open) el("panel").showModal();
}
// 关闭当前详情窗口。
el("close").onclick = () => el("panel").close();
// 显示所选目标的参数、观测状态和调度依据。
function showTarget(id) {
  const r = s.items.find((r) => r.id === id);
  if (!r) return;
  const [a, h] = point(grid(cfg, time()), r),
    d = s.decision?.details[id];
  open(
    "目标 · " + id,
    tag(r.level) +
      '<div class="kv">' +
      kv("赤经", degree(r.ra)) +
      kv("赤纬", degree(r.dec)) +
      kv("方位角", degree(a)) +
      kv("高度角", degree(h)) +
      kv("观测窗口", fmt(r.start) + " – " + fmt(r.end)) +
      kv("曝光", r.nframes + " × " + r.exptime + "s") +
      kv("上游排名", r.order ?? "—") +
      kv("滤光片", r.filter) +
      "</div><p>最近决策 · " +
      (s.done.has(id)
        ? "已完成"
        : !d
          ? "未评估"
          : d.why ||
            (s.decision.pick === id
              ? "本轮选中"
              : "满足约束，其他任务排序在先")) +
      "</p>" +
      (!replay ? '<button id="injectTarget">用该坐标注入 ToO</button>' : ""),
  );
  if (el("injectTarget"))
    // 把当前目标的赤经和赤纬填入 ToO 表单。
    el("injectTarget").onclick = () => {
      form("alert");
      $("#content [name=ra]").value = r.ra;
      $("#content [name=dec]").value = r.dec;
    };
}
// 汇总本轮淘汰原因并展示候选评分和选择结果。
function decision(d) {
  if (!d) return notice("尚无决策记录");
  const counts = {};
  // 按未通过检查的原因统计目标数。
  Object.values(d.details).forEach((a) => {
    if (a.why) counts[a.why] = (counts[a.why] || 0) + 1;
  });
  open(
    "调度决策 · " + fmt(d.t),
    rowInfo(d) +
      "<p>起始方位 " +
      degree(d.pose[0]) +
      "　高度 " +
      degree(d.pose[1]) +
      "　云量 " +
      d.cloud +
      "%</p><p>" +
      Object.entries(counts)
        .map(([k, n]) => k + " " + n)
        .join("　") +
      '</p><p>普通源按上游顺序收集可观测候选。分项已乘权重，总分相同优先原序。</p><div class="scroll">' +
      scores(d) +
      '</div><div class="scroll">' +
      table(d, true) +
      "</div>",
    true,
  );
}
// 根据操作类型生成新建观测夜、注入告警或故障控制界面。
function form(op) {
  if (op === "decision") return decision(s.decision);
  if (replay || !cfg) return;
  if (op === "fault") {
    open(
      "设备与故障",
      "<p>单次失败在对应阶段触发，通信、天气和保护故障保持到手动解除。</p>" +
        Object.entries(label)
          .map(([k, v]) =>
            pair(
              v,
              '<button data-fault="' +
                k +
                '" class="' +
                (s.faults.includes(k) ? "danger" : "") +
                '">' +
                (k === "clear"
                  ? "恢复全部"
                  : s.faults.includes(k)
                    ? "解除"
                    : k === "expose" || k === "slew"
                      ? "触发一次"
                      : "模拟故障") +
                "</button>",
            ),
          )
          .join("") +
        "<hr>" +
        pair(
          "云量 " + s.cloud + "%",
          '<input aria-label="云量" type="range" min="0" max="100" value="' +
            s.cloud +
            '" id="cloud">',
        ),
    );
    // 将调整后的云量同步给模拟器。
    el("cloud").onchange = (e) =>
      command({ op: "cloud", value: e.target.value });
    return;
  }
  // 生成带默认值和范围限制的表单字段。
  const field = (k, title, v, min, max, type = "number") =>
    "<label>" +
    title +
    '<input name="' +
    k +
    '" type="' +
    type +
    '" value="' +
    v +
    '" ' +
    (min != null ? ' min="' + min + '" max="' + max + '" step="any"' : "") +
    (v !== "" ? " required" : "") +
    "></label>";
  const fresh = op === "new";
  open(
    fresh ? "新建模拟夜" : "手动注入 ToO",
    "<form>" +
      (fresh
        ? '<p>启动后将封存当前场次。旧场次可在回放中查看。</p><div class="pair">' +
          field("date", "模拟日期", "2026-12-14", null, null, "date") +
          field("hour", "开始时间 UTC+8", "20:00", null, null, "time") +
          field("hours", "时长（小时）", 10, 1, 16) +
          field("count", "随机目标数量", 100, 1, 300) +
          "</div>" +
          field(
            "batch",
            "数据库批次 ID（留空使用随机目标）",
            "",
            null,
            null,
            "text",
          ) +
          field("rate", "模拟倍率", 10, 1, 120) +
          '<h3>每模拟小时平均告警次数</h3><div class="compare">' +
          ["L0", "L1", "L2"]
            .map((k, i) => field(k, k, [0.3, 0.5, 1][i], 0, 12))
            .join("") +
          "</div>"
        : '<label>告警等级<select name="level"><option>L0</option><option>L1</option><option>L2</option></select></label><p>留空时随机生成坐标。指定坐标也需要满足观测条件。</p>' +
          field("ra", "赤经 RA（度）", "", 0, 359.999999) +
          field("dec", "赤纬 DEC（度）", "", -90, 90)) +
      '<button class="accent">' +
      (fresh ? "生成任务并启动" : "注入告警") +
      "</button></form>",
  );
  // 收集弹窗表单参数并提交对应操作。
  $("#content form").onsubmit = async (e) => {
    e.preventDefault();
    const data = Object.fromEntries(new FormData(e.target));
    if (!fresh && !!data.ra !== !!data.dec) {
      alert("请同时填写赤经和赤纬");
      return;
    }
    e.submitter.disabled = true;
    e.submitter.textContent = "处理中…";
    await command({ op, ...data });
    if (el("panel").open) e.submitter.disabled = false;
  };
}
// 统一处理动态生成的按钮、任务和事件记录的点击操作。
document.addEventListener("click", (e) => {
  const item = e.target.closest(
    "[data-id],[data-modal],[data-event],[data-fault]",
  );
  if (!item || !s) return;
  const d = item.dataset;
  if (d.id) showTarget(d.id);
  if (d.modal) form(d.modal);
  if (d.fault) command({ op: "fault", value: d.fault });
  if (d.event != null) {
    const ev = s.past[+d.event];
    if (ev.kind === "decision") decision(ev);
    else if (ev.id || ev.job || ev.r)
      showTarget(ev.id || ev.job?.r.id || ev.r.id);
  }
});

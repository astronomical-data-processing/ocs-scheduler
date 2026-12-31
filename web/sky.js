// 用 Three.js 构建地平式望远镜和天球，根据实时或回放时刻还原指向。
import * as T from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
export const colors = {
  normal: "#63aaff",
  L0: "#ff586f",
  L1: "#ffae58",
  L2: "#c08afa",
  done: "#4ee1b2",
};
const rad = Math.PI / 180,
  { sin, cos, atan2, sqrt } = Math;
// 将方位角、高度角和距离换算为场景中的三维向量。
const vec = (az, h, d = 1) =>
  new T.Vector3(
    d * sin(az * rad) * cos(h * rad),
    d * sin(h * rad),
    -d * cos(az * rad) * cos(h * rad),
  );
// 按模拟秒数在相邻的分钟采样之间插值。
export function grid(cfg, t) {
  const x = Math.max(0, Math.min(cfg.sky.length - 1.001, t / 60)),
    i = Math.floor(x);
  // 日月方位角跨越零度时沿较短方向插值。
  return cfg.sky[i].map((a, k) => {
    let b = cfg.sky[i + 1][k] - a;
    return a + (x - i) * ([9, 11].includes(k) ? ((b + 540) % 360) - 180 : b);
  });
}
// 用当前天空基向量将赤经赤纬换算为地平坐标。
export function point(row, r) {
  const a = r.ra * rad,
    b = r.dec * rad,
    u = cos(a) * cos(b),
    v = sin(a) * cos(b),
    w = sin(b);
  const [x, y, z] = [0, 1, 2].map(
    (i) => u * row[i] + v * row[i + 3] + w * row[i + 6],
  );
  return [(atan2(y, x) / rad + 360) % 360, atan2(z, sqrt(x * x + y * y)) / rad];
}
// 按转轴加减速曲线计算已转过的角度。
function travel(d, t, v, a) {
  if (!d) return 0;
  const ramp = Math.min(v / a, sqrt(Math.abs(d) / a)),
    total = ramp + Math.abs(d) / (a * ramp),
    x = Math.max(0, Math.min(t, total - t));
  const dist = x < ramp ? (a * x * x) / 2 : v * (x - ramp / 2);
  return Math.sign(d) * (t < total / 2 ? dist : Math.abs(d) - dist);
}
// 从任务进度求出望远镜此刻的方位角和高度角。
export function pose(state, t) {
  const j = state.job;
  if (!j) return state.pose;
  const m = j.motion,
    s = t - j.start;
  if (s >= m.slew) return point(grid(state.cfg, t), j.r);
  return [
    (m.origin[0] + travel(m.delta[0], s, 5, 2) + 360) % 360,
    m.origin[1] + travel(m.delta[1], s, 3, 1),
  ];
}
// 初始化望远镜、天球图层和相机，绑定选源交互及逐帧更新。
export function scene(host, get, select) {
  const canvas = host.querySelector("canvas"),
    renderer = new T.WebGLRenderer({ canvas, antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  const scene = new T.Scene(),
    camera = new T.PerspectiveCamera(46, 1, 0.04, 160);
  const controls = new OrbitControls(camera, canvas);
  controls.enableDamping = true;
  controls.enablePan = false;
  controls.minDistance = 3.7;
  controls.maxDistance = 108;
  controls.maxPolarAngle = 2.8;
  // 恢复默认相机位置和观察中心。
  const reset = () => {
    camera.position.set(5.7, 4.5, 8);
    controls.target.set(0, 2.4, 0);
    controls.update();
  };
  reset();
  // 容器尺寸变化时同步渲染分辨率和相机投影。
  const resize = new ResizeObserver(() => {
    camera.aspect = host.clientWidth / host.clientHeight;
    camera.updateProjectionMatrix();
    renderer.setSize(host.clientWidth, host.clientHeight, false);
  });
  resize.observe(host);
  // 在指定父节点下创建可整体变换的对象组。
  const group = (parent = scene) => {
    let g = new T.Group();
    parent.add(g);
    return g;
  };
  const layers = Array.from({ length: 10 }, () => group());
  const [
    stars,
    horizon,
    equator,
    regular,
    alerts,
    current,
    done,
    limits,
    bodies,
    track,
  ] = layers;
  const cyan = 0x4df9df,
    navy = 0x182f48,
    white = 0xe0eaf6,
    dark = 0x08111f;
  // 组合几何体和材质，并将网格放入指定位置。
  const add = (p, g, m, x = 0, y = 0, z = 0) => {
    let o = new T.Mesh(g, m);
    p.add(o);
    o.position.set(x, y, z);
    return o;
  };
  // 创建受场景光照影响的机械部件材质。
  const mat = (color) =>
    new T.MeshStandardMaterial({ color, metalness: 0.38, roughness: 0.42 });
  // 创建不受光照影响的纯色材质。
  const basic = (color) => new T.MeshBasicMaterial({ color });
  // 用圆柱体构造镜筒或转轴等部件。
  const cyl = (p, r, h, c, x, y, z) =>
    add(
      p,
      new T.CylinderGeometry(r, r, h, 64),
      c === cyan ? basic(c) : mat(c),
      x,
      y,
      z,
    );
  // 用长方体构造支架等机械部件。
  const box = (p, w, h, d, c, x, y, z) =>
    add(p, new T.BoxGeometry(w, h, d), mat(c), x, y, z);
  // 按点列绘制指定颜色和透明度的折线。
  function line(p, points, col, opacity = 0.6) {
    let l = new T.Line(
      new T.BufferGeometry().setFromPoints(points),
      new T.LineBasicMaterial({ color: col, transparent: true, opacity }),
    );
    p.add(l);
    return l;
  }
  // 把文字绘制到纹理上，生成始终面向相机的标签。
  function text(p, label, color, size = 1.5) {
    const cv = document.createElement("canvas");
    cv.width = 320;
    cv.height = 90;
    const ctx = cv.getContext("2d");
    ctx.fillStyle = color;
    ctx.font = "bold 51px monospace";
    ctx.textAlign = "center";
    ctx.fillText(label, 160, 64);
    const tex = new T.CanvasTexture(cv);
    tex.colorSpace = T.SRGBColorSpace;
    const s = new T.Sprite(
      new T.SpriteMaterial({ map: tex, transparent: true, depthWrite: false }),
    );
    s.scale.set(size * 3.5, size, 1);
    p.add(s);
    return s;
  }
  // 每隔三度采样一圈，生成闭合曲线的顶点。
  const arc = (fn) => Array.from({ length: 121 }, (_, i) => fn(i * 3));
  // 在指定高度绘制水平圆环。
  const ring = (p, r, y, c, o = 0.6) =>
    line(
      p,
      arc((a) => vec(a, 0, r).setY(y)),
      c,
      o,
    );
  scene.add(new T.HemisphereLight(0xc7e6ff, 0x445271, 1.7));
  for (let [x, y, z, c, i] of [
    [5, 7, 4, 0xffffff, 3],
    [-6, 3, -5, 0x4ba6ff, 5],
    [-4, 2, 4, 0x72eafa, 1],
  ]) {
    let l = new T.DirectionalLight(c, i);
    l.position.set(x, y, z);
    scene.add(l);
  }
  const origin = new T.Vector3(0, 2.45, 0),
    mount = group(),
    tube = group(mount);
  tube.position.copy(origin);
  cyl(scene, 3.24, 0.18, navy, 0, -0.19, 0);
  cyl(scene, 3.15, 0.09, 0x14283d, 0, -0.06, 0);
  for (let r of [1.6, 2.65, 3.1]) ring(scene, r, 0, cyan, 0.45);
  for (let a = 0; a < 360; a += 3)
    line(
      scene,
      [vec(a, 0, 2.7), vec(a, 0, a % 30 ? 2.86 : 3.05)],
      0x80baca,
      0.75,
    );
  for (let i = 0; i < 4; i++)
    text(horizon, ["N", "E", "S", "W"][i], "#83e9ff", 0.49)
      .position.copy(vec(i * 90, 0, 3.48))
      .setY(0.12);
  for (let [y, r, h, c] of [
    [0.11, 1.38, 0.22, dark],
    [0.25, 1.23, 0.13, white],
    [0.55, 1, 0.55, navy],
    [0.81, 1.12, 0.06, cyan],
    [0.94, 1.16, 0.2, white],
    [1.1, 1.07, 0.14, dark],
  ])
    cyl(mount, r, h, c, 0, y, 0);
  for (let side of [-1, 1]) {
    box(mount, 0.3, 1.45, 0.66, white, side * 0.89, 1.8, 0);
    box(mount, 0.32, 0.85, 0.36, navy, side * 0.9, 1.73, 0);
    for (let [x, r, c] of [
      [0.86, 0.45, navy],
      [1.04, 0.37, white],
      [1.11, 0.27, dark],
      [1.19, 0.17, cyan],
    ])
      cyl(mount, r, 0.16, c, side * x, 2.45, 0).rotation.z = Math.PI / 2;
  }
  for (let [z, r, h, c] of [
    [0.39, 0.615, 1.45, white],
    [1.04, 0.69, 0.35, navy],
    [1.29, 0.46, 0.19, dark],
    [1.5, 0.26, 0.35, white],
    [1.69, 0.27, 0.06, cyan],
    [-0.31, 0.69, 0.15, navy],
    [-0.46, 0.67, 0.06, cyan],
    [-1.47, 0.68, 0.22, white],
    [-1.61, 0.69, 0.09, navy],
    [-1.66, 0.59, 0.02, dark],
  ])
    cyl(tube, r, h, c, 0, 0, z).rotation.x = Math.PI / 2;
  for (let i = 0; i < 8; i++) {
    const a = (i * Math.PI) / 4;
    const rod = cyl(
      tube,
      0.03,
      1.23,
      0x758ea4,
      0.6 * cos(a),
      0.6 * sin(a),
      -0.95,
    );
    rod.rotation.x = Math.PI / 2;
    const leg = box(
      tube,
      0.035,
      0.59,
      0.03,
      navy,
      0.29 * cos(a),
      0.29 * sin(a),
      -1.69,
    );
    leg.rotation.z = a - Math.PI / 2;
  }
  cyl(tube, 0.14, 0.08, navy, 0, 0, -1.7).rotation.x = Math.PI / 2;
  box(tube, 0.18, 0.22, 0.82, navy, 0, 0.67, 0.43);
  const R = 32;
  for (const l of layers) l.position.copy(origin);
  for (let a = 0; a < 360; a += 15)
    line(
      horizon,
      Array.from({ length: 61 }, (_, i) => vec(a, i * 1.5, R)),
      0x559bd0,
      0.23,
    );
  for (let h = 0; h < 90; h += 15)
    line(
      horizon,
      arc((a) => vec(a, h, R)),
      0x5fbbdc,
      h ? 0.24 : 0.8,
    );
  for (let h of [30, 85])
    line(
      limits,
      arc((a) => vec(a, h, R - 0.5)),
      0xebb670,
      0.68,
    );
  for (let d = -60; d <= 60; d += 30)
    line(
      equator,
      arc((a) => vec(a, d, R - 0.2)),
      0x9977fa,
      0.24,
    );
  for (let a = 0; a < 180; a += 30)
    line(
      equator,
      arc((d) => vec(a, d, R - 0.2)),
      0x9977fa,
      0.24,
    );
  equator.visible = false;
  const pts = [];
  for (let i = 0; i < 6000; i++)
    pts.push(
      vec(Math.random() * 360, Math.asin(Math.random() * 2 - 1) / rad, 38),
    );
  stars.add(
    new T.Points(
      new T.BufferGeometry().setFromPoints(pts),
      new T.PointsMaterial({
        color: 0xbbdaff,
        size: 0.065,
        transparent: true,
        opacity: 0.85,
      }),
    ),
  );
  const ray = line(current, [new T.Vector3(), vec(0, 0, R)], cyan, 0.95);
  const aim = add(current, new T.RingGeometry(0.45, 0.51, 40), basic(cyan));
  let name = null;
  const sun = add(bodies, new T.SphereGeometry(0.48), basic(0xffcd69)),
    moon = add(bodies, new T.SphereGeometry(0.38), basic(0xf0efff));
  const zone = line(
    bodies,
    arc((a) => vec(a, 55, R)),
    0xd7c7a6,
    0.4,
  );
  const pins = new Map(),
    sphere = new T.SphereGeometry(0.21, 12, 10);
  const mats = Object.fromEntries(
    Object.entries(colors).map(([k, v]) => [k, basic(v)]),
  );
  const path = line(track, [new T.Vector3(), new T.Vector3()], 0xffc581, 0.8);
  let follow = false,
    previous = "",
    down,
    globe = false;
  // 记录按下位置，用于区分单击和拖动视角。
  canvas.onpointerdown = (e) => (down = [e.clientX, e.clientY]);
  // 用射线检测点击的天球目标，打开对应详情。
  canvas.onclick = (e) => {
    if (!down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 5)
      return;
    const b = canvas.getBoundingClientRect(),
      caster = new T.Raycaster();
    caster.setFromCamera(
      {
        x: ((e.clientX - b.left) * 2) / b.width - 1,
        y: 1 - ((e.clientY - b.top) * 2) / b.height,
      },
      camera,
    );
    const hit = caster.intersectObjects(
      [...pins.values()].filter((p) => p.parent?.visible),
      false,
    )[0];
    if (hit) select(hit.object.name);
  };
  host.querySelector("#layers").innerHTML = [
    "恒星背景",
    "地平坐标网格",
    "赤道坐标网格",
    "普通观测目标",
    "ToO 目标",
    "当前目标与指向线",
    "已观测目标",
    "可观测区域",
    "太阳、月球与月距",
    "历史指向轨迹",
  ]
    .map(
      (s, i) =>
        '<label><input type="checkbox" ' +
        (layers[i].visible ? "checked" : "") +
        ' value="' +
        i +
        '">' +
        s +
        "</label>",
    )
    .join("");
  // 根据复选框切换单个天球图层的可见性。
  host.querySelector("#layers").onchange = (e) =>
    (layers[e.target.value].visible = e.target.checked);
  // 展开或收起图层控制面板。
  host.querySelector("#layerBtn").onclick = () => {
    const l = host.querySelector("#layers");
    l.hidden = !l.hidden;
  };
  // 切换天球全景视角并退出跟随模式。
  host.querySelector("#globe").onclick = (e) => {
    globe = !globe;
    e.target.classList.toggle("on", globe);
    follow = false;
    host.querySelector("#follow").classList.remove("on");
    if (globe) {
      camera.position.set(28, 55, 66);
      controls.target.copy(origin);
      controls.update();
    } else reset();
  };
  // 退出全景和跟随模式并恢复默认视角。
  host.querySelector("#reset").onclick = () => {
    globe = false;
    host.querySelector("#globe").classList.remove("on");
    follow = false;
    host.querySelector("#follow").classList.remove("on");
    reset();
  };
  // 切换望远镜跟随视角并退出全景模式。
  host.querySelector("#follow").onclick = (e) => {
    globe = false;
    host.querySelector("#globe").classList.remove("on");
    follow = !follow;
    e.target.classList.toggle("on", follow);
  };
  let lastUpdate = 0;
  // 按当前页面时间更新机架、天体位置和相机，再绘制场景。
  renderer.setAnimationLoop((ms) => {
    const s = get();
    if (!s) return;
    const t = s.time(),
      row = grid(s.cfg, t),
      [a, h] = pose(s, t);
    mount.rotation.y = -a * rad;
    tube.rotation.x = h * rad;
    if (follow) {
      camera.position
        .copy(vec(a + 180, -h * 0.35, 7))
        .add(origin)
        .setY(3);
      controls.target.copy(origin).add(vec(a, h, 1.7));
    }
    controls.update();
    ray.frustumCulled = false;
    ray.geometry.setFromPoints([new T.Vector3(), vec(a, h, R)]);
    const targetLabel = host.querySelector("#targetLabel");
    targetLabel.hidden = true;
    if (s.job) {
      const r = s.job.r;
      aim.visible = true;
      aim.position.copy(vec(...point(row, r), R));
      aim.quaternion.copy(camera.quaternion);
      if (name?.name !== r.id) {
        if (name) {
          name.removeFromParent();
          name.material.map.dispose();
          name.material.dispose();
        }
        name = text(current, r.id, "#64ffdf", 1.1);
        name.name = r.id;
      }
      name.visible = true;
      name.position.copy(aim.position);
      name.position.y += 1;
      const screen = aim.position.clone().add(origin).project(camera);
      if (
        Math.max(Math.abs(screen.x), Math.abs(screen.y)) > 0.96 ||
        screen.z > 1
      ) {
        const scale = Math.max(Math.abs(screen.x), Math.abs(screen.y)) || 1,
          sign = screen.z > 1 ? -1 : 1;
        targetLabel.hidden = !current.visible;
        targetLabel.textContent = "◎  " + r.id;
        targetLabel.style.left = 50 + ((sign * screen.x) / scale) * 39 + "%";
        targetLabel.style.top = 50 - ((sign * screen.y) / scale) * 34 + "%";
      }
    } else {
      aim.visible = false;
      if (name) name.visible = false;
    }
    if (ms - lastUpdate > 130) {
      lastUpdate = ms;
      const basis = [0, 3, 6].map(
        (i) => new T.Vector3(row[i + 1], row[i + 2], -row[i]),
      );
      const mat = new T.Matrix4().makeBasis(
        basis[1],
        basis[2],
        basis[0].clone().negate(),
      );
      stars.quaternion.setFromRotationMatrix(mat);
      equator.quaternion.copy(stars.quaternion);
      sun.position.copy(vec(row[9], row[10], R));
      moon.position.copy(vec(row[11], row[12], R));
      zone.quaternion.setFromUnitVectors(
        new T.Vector3(0, 1, 0),
        moon.position.clone().normalize(),
      );
      for (let p of pins.values()) p.removeFromParent();
      for (const r of s.items) {
        const k = s.done.has(r.id) ? "done" : r.level,
          l = k === "normal" ? regular : k === "done" ? done : alerts;
        if (!pins.has(r.id)) {
          const pin = add(l, sphere, mats[k]);
          pin.name = r.id;
          pins.set(r.id, pin);
        }
        const p = pins.get(r.id);
        l.add(p);
        p.material = mats[k];
        p.position.copy(vec(...point(row, r), R));
        p.scale.setScalar((l === alerts ? 1.8 : 1) * (globe ? 2.5 : 1));
      }
      const key = s.run + "-" + s.jobs.length + "-" + s.finished.length;
      if (previous !== key) {
        previous = key;
        const hist = [];
        for (const j of s.jobs.slice(-40)) {
          const end = s.ends.get(j.dispatch) ?? t;
          for (let k = 0; k <= 18; k++)
            hist.push(
              vec(
                ...pose({ ...s, job: j }, j.start + ((end - j.start) * k) / 18),
                R - 0.4,
              ),
            );
        }
        path.geometry.dispose();
        path.geometry = new T.BufferGeometry().setFromPoints(hist);
      }
    }
    renderer.render(scene, camera);
  });
}

// SVG のグラフ（積み上げ棒・折れ線）。色は style.css の CSS 変数を使う。
import { LOCALE, T } from "./i18n.js";
import { el, hideTip, num, showTip } from "./util.js";

const NS = "http://www.w3.org/2000/svg";
export function sv(tag, attrs = {}, ...kids) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  e.append(...kids);
  return e;
}

export function niceMax(v) {
  if (v <= 4) return 4;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
  return 10 * p;
}
export function shortNum(n) {
  if (n >= 1e6) return `${+(n / 1e6).toFixed(1)}M`;
  if (n >= 1e4) return `${+(n / 1e3).toFixed(0)}k`;
  if (n >= 1e3) return `${+(n / 1e3).toFixed(1)}k`;
  return String(+n.toFixed(2));
}
function topRounded(x, y, w, h, r) {
  r = Math.min(r, w / 2, h);
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}

// 日ごとの行: [日付, ログ行数, 操作, ページ・静的, 400 以上・探査, 内部, 外部IP数, 5xx, 遅い, 応答ms合計]
export const A = { LINES: 1, APP: 2, PAGE: 3, MISS: 4, INT: 5, IPS: 6, E5: 7, SLOW: 8, MS: 9 };
export const ASER = [
  { k: A.APP, name: T("操作（API など）"), cls: "s-app" },
  { k: A.PAGE, name: T("ページ表示・静的ファイル"), cls: "s-page" },
  { k: A.MISS, name: T("400 以上・探査"), cls: "s-miss" },
];
const LSER = [{ k: A.LINES, name: T("ログ行数"), cls: "s-lines" }];

// 積み上げ棒。mode: "access"（操作/ページ/探査）か "lines"（ログ行数）。onPick(日付) で棒のクリックを受ける
export function barChart(rows, { mini = false, mode = "access", onPick = null } = {}) {
  const W = mini ? 210 : 760, H = mini ? 30 : 190;
  const pad = mini ? { l: 0, r: 0, t: 2, b: 0 } : { l: 44, r: 8, t: 10, b: 22 };
  const n = rows.length, iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;
  const slot = iw / n, bw = Math.max(2, slot - (mini ? 1.5 : 3));
  const sers = mode === "lines" ? LSER : ASER;
  const max = niceMax(Math.max(1, ...rows.map((r) => sers.reduce((a, s) => a + r[s.k], 0))));
  const y = (v) => pad.t + ih - (v / max) * ih;
  const svg = sv("svg", { viewBox: `0 0 ${W} ${H}`, class: mini ? "vz vz-mini" : "vz", role: "img" });
  if (!mini) {
    for (const f of [0, 0.5, 1]) {
      const yy = y(max * f);
      svg.append(sv("line", { x1: pad.l, x2: W - pad.r, y1: yy, y2: yy, class: f ? "vz-grid" : "vz-base" }));
      svg.append(sv("text", { x: pad.l - 6, y: yy + 3.5, class: "vz-ax", "text-anchor": "end" }, shortNum(max * f)));
    }
    rows.forEach((r, i) => {
      if (i % 7 === (n - 1) % 7) {
        svg.append(sv("text", { x: pad.l + i * slot + slot / 2, y: H - 6, class: "vz-ax", "text-anchor": "middle" },
          r[0].slice(5).replace("-", "/")));
      }
    });
  }
  rows.forEach((r, i) => {
    const x = pad.l + i * slot + (slot - bw) / 2;
    let acc = 0;
    const segs = sers.map((s) => ({ s, v: r[s.k] })).filter((o) => o.v > 0);
    segs.forEach((o, j) => {
      const y0 = y(acc), gap = j > 0 ? 2 : 0;
      acc += o.v;
      const h = Math.max(0.8, y0 - y(acc) - gap);
      const top = y0 - h - gap;
      svg.append(j === segs.length - 1 ? sv("path", { d: topRounded(x, top, bw, h, mini ? 1.5 : 4), class: o.s.cls })
        : sv("rect", { x, y: top, width: bw, height: h, class: o.s.cls }));
    });
    const hit = sv("rect", { x: pad.l + i * slot, y: 0, width: slot, height: H, class: onPick ? "vz-hit pick" : "vz-hit" });
    hit.addEventListener("mousemove", (ev) => {
      const tip = [[r[0], ""]];
      for (const s of sers) tip.push([s.name, num(r[s.k]), s.cls]);
      if (mode === "access") tip.push([T("ログ行数"), num(r[A.LINES])]);
      if (r[A.IPS]) tip.push([T("外部 IP"), num(r[A.IPS])]);
      if (r[A.E5]) tip.push(["5xx", num(r[A.E5])]);
      if (onPick) tip.push([T("クリックでこの日のログ"), ""]);
      showTip(ev, tip);
    });
    hit.addEventListener("mouseleave", hideTip);
    if (onPick) hit.addEventListener("click", () => { hideTip(); onPick(r[0]); });
    svg.append(hit);
  });
  return svg;
}

export function legendEl(mode) {
  const sers = mode === "lines" ? [{ name: T("ログ行数（アクセスはログに出ていません）"), cls: "s-lines" }] : ASER;
  return el("div", { className: "vz-legend" }, ...sers.map((s) => el("span", {}, el("i", { className: `vt-key ${s.cls}` }), s.name)));
}

export function tableEl(rows, mode) {
  const cols = mode === "lines" ? [[T("ログ行数"), A.LINES]]
    : [[T("操作"), A.APP], [T("ページ・静的"), A.PAGE], [T("400 以上・探査"), A.MISS], [T("ログ行数"), A.LINES], [T("外部 IP"), A.IPS]];
  const t = el("table", { className: "tbl" },
    el("tr", {}, el("th", { textContent: T("日付") }), ...cols.map(([c]) => el("th", { textContent: c }))));
  for (const r of [...rows].reverse()) {
    t.append(el("tr", {}, el("td", { textContent: r[0] }), ...cols.map(([, k]) => el("td", { className: "num", textContent: num(r[k]) }))));
  }
  return el("details", { className: "vz-table" }, el("summary", { textContent: T("表で見る") }), t);
}

// 折れ線（1 系列）。points: [[unix秒, 値]]。fmt で値の表示を変える。max を固定すると 0〜max の軸になる
export function lineChart(points, { title = "", fmt = (v) => shortNum(v), max = null, mini = false, unit = "" } = {}) {
  const W = mini ? 200 : 480, H = mini ? 34 : 160;
  const pad = mini ? { l: 0, r: 0, t: 3, b: 3 } : { l: 62, r: 12, t: 10, b: 22 };
  const svg = sv("svg", { viewBox: `0 0 ${W} ${H}`, class: mini ? "vz vz-spark" : "vz vz-line", role: "img" });
  if (points.length < 2) {
    if (!mini) svg.append(sv("text", { x: W / 2, y: H / 2, class: "vz-ax", "text-anchor": "middle" }, T("記録がまだありません")));
    return wrapLine(svg, title, mini);
  }
  const t0 = points[0][0], t1 = points[points.length - 1][0];
  const top = max ?? niceMax(Math.max(...points.map((p) => p[1])) * 1.1 || 1);
  const x = (t) => pad.l + ((t - t0) / Math.max(1, t1 - t0)) * (W - pad.l - pad.r);
  const y = (v) => pad.t + (1 - Math.min(v, top) / top) * (H - pad.t - pad.b);
  if (!mini) {
    for (const f of [0, 0.5, 1]) {
      svg.append(sv("line", { x1: pad.l, x2: W - pad.r, y1: y(top * f), y2: y(top * f), class: f ? "vz-grid" : "vz-base" }));
      svg.append(sv("text", { x: pad.l - 5, y: y(top * f) + 3.5, class: "vz-ax", "text-anchor": "end" }, fmt(top * f)));
    }
    const days = Math.round((t1 - t0) / 86400);
    for (const f of [0, 1]) {
      const t = f ? t1 : t0;
      svg.append(sv("text", { x: x(t), y: H - 5, class: "vz-ax", "text-anchor": f ? "end" : "start" },
        new Date(t * 1000).toLocaleString(LOCALE, days >= 2 ? { month: "numeric", day: "numeric" } : { hour: "2-digit", minute: "2-digit" })));
    }
  }
  // 計測が 3 時間以上空いたところは線を切る
  let d = "";
  points.forEach((p, i) => { d += `${i && p[0] - points[i - 1][0] < 3 * 3600 ? "L" : "M"}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`; });
  svg.append(sv("path", { d, class: "vz-ln" }));
  if (!mini) {
    const cross = sv("line", { y1: pad.t, y2: H - pad.b, class: "vz-cross", visibility: "hidden" });
    const dot = sv("circle", { r: 4, class: "vz-dot", visibility: "hidden" });
    const hit = sv("rect", { x: pad.l, y: 0, width: W - pad.l - pad.r, height: H, class: "vz-hit" });
    hit.addEventListener("mousemove", (ev) => {
      const box = svg.getBoundingClientRect();
      const tx = t0 + ((ev.clientX - box.left) / box.width * W - pad.l) / (W - pad.l - pad.r) * (t1 - t0);
      let best = points[0];
      for (const p of points) if (Math.abs(p[0] - tx) < Math.abs(best[0] - tx)) best = p;
      for (const e of [cross, dot]) e.setAttribute("visibility", "visible");
      cross.setAttribute("x1", x(best[0])); cross.setAttribute("x2", x(best[0]));
      dot.setAttribute("cx", x(best[0])); dot.setAttribute("cy", y(best[1]));
      showTip(ev, [[new Date(best[0] * 1000).toLocaleString(LOCALE, { hour12: false }), ""], [title, fmt(best[1]) + unit, "s-app"]]);
    });
    hit.addEventListener("mouseleave", () => { hideTip(); for (const e of [cross, dot]) e.setAttribute("visibility", "hidden"); });
    svg.append(cross, dot, hit);
  }
  return wrapLine(svg, title, mini);
}

function wrapLine(svg, title, mini) {
  if (mini) return svg;
  return el("div", { className: "vz-card line-card" }, el("div", { className: "vz-title", textContent: title }), svg);
}

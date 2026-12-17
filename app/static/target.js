// 1 つの対象（コンテナ・サービス・ログファイル）の画面: ログ・アクセス・資源・説明のタブ。
import { $, $$, api, bytes, el, fmtTime, helpBox, num } from "./util.js";
import { A, barChart, legendEl, lineChart, tableEl } from "./charts.js";
import { findItem, go, targetHash } from "./state.js";
import { mdToHtml } from "./md.js";
import * as chat from "./chat.js";

const MAX_KEEP = 20000;
const ERR = /\b(error|err|fatal|critical|panic|exception|traceback|failed|failure)\b/i;
const WARN = /\b(warn|warning)\b/i;
// docker --timestamps: 2026-01-31T03:04:05.123456789Z / journalctl short-iso: 2026-01-31T11:04:05+0800
const TS = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?(Z|[+-]\d{2}:?\d{2})?\s/;
const PATTERN_RULES = [
  [/https?:\/\/[^\s"'<>]+/g, "<url>"],
  [/(\/[\w.%~-]+){2,}/g, "<path>"],
  [/\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi, "<uuid>"],
  [/\b\d{1,3}(\.\d{1,3}){3}(:\d+)?\b/g, "<ip>"],
  [/\b[0-9a-f]{12,}\b/gi, "<hex>"],
  [/"[^"]{24,}"/g, '"…"'],
  [/\d+(\.\d+)?/g, "N"],
];

let cur = null;      // { hid, kind, target, item, host, tab }
let es = null;
let allLines = [];
let token = 0;
const picked = new Set();      // AI に注目させる行（クリックで選ぶ）
const lineOf = new WeakMap();  // 表示した行の要素 → 元の行

export function show(parts, q) {
  const [hid, kind, target, tabIn = "log"] = parts;
  const tab = kind !== "docker" && (tabIn === "access" || tabIn === "metrics") ? "log" : tabIn;
  const f = findItem(hid, kind, target);
  if (!f) {
    $("#title").textContent = "この対象は一覧にありません（再調査で増えることがあります）";
    return;
  }
  const key = `${hid}|${kind}|${target}`;
  const range = q.get("since") ? { since: q.get("since"), until: q.get("until") || "" } : null;
  const changed = !cur || `${cur.hid}|${cur.kind}|${cur.target}` !== key;
  cur = { hid, kind, target, item: f.it, host: f.h, tab };
  const t = $("#title");
  t.textContent = f.it.label;
  t.append(el("small", { textContent: `${f.h.host}${f.it.image ? " · " + f.it.image : ""}` }));
  for (const a of $$("#tabs a")) {
    a.href = targetHash(hid, kind, target, a.dataset.tab);
    a.classList.toggle("on", a.dataset.tab === tab);
    a.hidden = (a.dataset.tab === "access" || a.dataset.tab === "metrics") && kind !== "docker";
  }
  for (const p of $$("#view-target .pane")) p.classList.toggle("on", p.id === `pane-${tab}`);
  if (range) setRange(range);
  chat.setTarget(key);
  if (tab === "log" && (changed || range || !allLines.length)) start();
  if (tab !== "log") stopFollow();
  if (tab === "access") loadAccess();
  if (tab === "metrics") loadMetrics();
  if (tab === "doc") loadDoc();
}

export function hide() { stopFollow(); }
export const current = () => cur;

// ---------------------------------------------------------------- ログ
function setStatus(text, cls = "") {
  const s = $("#status");
  s.textContent = text;
  s.className = cls;
}

function localInput(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return "";
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}
function isoFromInput(v) {
  if (!v) return "";
  const d = new Date(v);
  if (isNaN(d)) return "";
  const off = -d.getTimezoneOffset();
  const p = (n) => String(Math.floor(Math.abs(n))).padStart(2, "0");
  return `${v}${off >= 0 ? "+" : "-"}${p(off / 60)}:${p(off % 60)}`;
}
function setRange({ since, until }) {
  $("#range").value = "custom";
  $("#custom-range").hidden = false;
  $("#since").value = localInput(since);
  $("#until").value = until ? localInput(until) : "";
  $("#lines").value = "5000";
}

function params() {
  const p = { host: cur.hid, kind: cur.kind, target: cur.target, lines: $("#lines").value };
  const r = $("#range").value;
  if (r === "custom") {
    const s = isoFromInput($("#since").value), u = isoFromInput($("#until").value);
    if (s) p.since = s;
    if (u) p.until = u;
  } else if (r) p.since = r;
  return new URLSearchParams(p);
}

function stopFollow() { if (es) { es.close(); es = null; } }

function start() {
  if (!cur) return;
  stopFollow();
  allLines = [];
  picked.clear();
  renderAll();
  if ($("#follow").checked) startFollow(); else fetchLogs();
}

async function fetchLogs() {
  const my = ++token;
  setStatus("読み込み中…");
  const j = await api("/api/logs?" + params());
  if (my !== token) return;
  if (!j.ok) { setStatus(j.error, "bad"); return; }
  allLines = j.lines;
  renderAll();
  scrollBottom();
  let msg = `${j.lines.length} 行（${j.elapsed} 秒）・${new Date().toLocaleTimeString("ja-JP", { hour12: false })} 取得`;
  if (j.rc !== 0) msg += `・rc=${j.rc} ${j.stderr || ""}`;
  if (!j.lines.length) msg += "・この範囲にログはありません";
  setStatus(msg, j.rc !== 0 ? "bad" : "");
}

function startFollow() {
  const my = ++token;
  setStatus("接続中…");
  es = new EventSource("/api/follow?" + params());
  let first = true;
  es.onmessage = (e) => {
    if (my !== token) return;
    appendLines(JSON.parse(e.data), first);
    first = false;
    setStatus(`追いかけ中・${allLines.length} 行・最終受信 ${new Date().toLocaleTimeString("ja-JP", { hour12: false })}`, "live");
  };
  es.addEventListener("open", () => { if (my === token) setStatus("追いかけ中（新しい行を待っています）", "live"); });
  const finish = (cls) => (e) => { if (my !== token) return; stopFollow(); $("#follow").checked = false; setStatus(JSON.parse(e.data), cls); };
  es.addEventListener("fail", finish("bad"));
  es.addEventListener("end", finish(""));
  es.onerror = () => {
    if (my !== token || !es) return;
    stopFollow();
    $("#follow").checked = false;
    setStatus("接続が切れました（サーバーが止まっている可能性があります）", "bad");
  };
}

function matches(line) {
  const f = $("#filter").value.trim().toLowerCase();
  if (f && !line.toLowerCase().includes(f)) return false;
  return !$("#onlyerr").checked || ERR.test(line) || WARN.test(line);
}

function splitTs(line) {
  const m = TS.exec(line);
  if (!m) return [null, line];
  let shown = m[1].replace("T", " ");
  if ($("#localtime").checked && m[3]) {
    const d = new Date(m[1] + (m[3] === "Z" ? "Z" : m[3].replace(/^([+-]\d{2})(\d{2})$/, "$1:$2")));
    if (!isNaN(d)) shown = d.toLocaleString("sv-SE", { hour12: false });
  }
  return [shown, line.slice(m[0].length)];
}

function prettyJson(rest) {
  const i = rest.indexOf("{");
  if (i < 0 || !rest.trimEnd().endsWith("}")) return null;
  try { return rest.slice(0, i) + JSON.stringify(JSON.parse(rest.slice(i)), null, 2); } catch { return null; }
}

function lineEl(line) {
  const div = el("div", { className: "l" });
  const [ts, rest] = splitTs(line);
  if (ts) div.append(el("span", { className: "ts", textContent: ts }));
  const body = ($("#pretty").checked && prettyJson(rest)) || rest;
  const cls = ERR.test(rest) ? "e" : WARN.test(rest) ? "w" : "";
  div.append(cls ? el("span", { className: cls, textContent: body }) : body);
  if (body !== rest) div.classList.add("json");
  if (picked.has(line)) div.classList.add("pick");
  lineOf.set(div, line);
  return div;
}

export function template(line) {
  let s = splitTs(line)[1];
  for (const [rx, rep] of PATTERN_RULES) s = s.replace(rx, rep);
  return s.trim().slice(0, 300);
}

function renderPatterns(lines) {
  const m = new Map();
  for (const l of lines) {
    const t = template(l);
    const e = m.get(t);
    if (e) { e.n++; e.last = l; } else m.set(t, { n: 1, first: l, last: l });
  }
  const rows = [...m.entries()].sort((a, b) => b[1].n - a[1].n).slice(0, 300);
  const t = el("table", { className: "tbl pat" },
    el("tr", {}, ...["件数", "型（数字・ID・IP を伏せたもの）", "最後の時刻"].map((x) => el("th", { textContent: x }))));
  for (const [tp, e] of rows) {
    const tr = el("tr", { title: "クリックでこの型の行だけに絞り込みます" },
      el("td", { className: "num", textContent: num(e.n) }),
      el("td", { className: ERR.test(tp) ? "e" : WARN.test(tp) ? "w" : "", textContent: tp }),
      el("td", { className: "ts", textContent: splitTs(e.last)[0] || "" }));
    tr.addEventListener("click", () => {
      $("#patterns").checked = false;
      $("#filter").value = splitTs(e.first)[1].replace(/\d.*$/, "").trim().slice(0, 60) || tp.slice(0, 60);
      renderAll();
    });
    t.append(tr);
  }
  return el("div", { className: "patwrap" }, el("div", { className: "muted", textContent: `${num(lines.length)} 行 → ${num(m.size)} 種類` }), t);
}

function renderAll() {
  const log = $("#log");
  log.textContent = "";
  if (!cur) return;
  const shown = allLines.filter(matches);
  if ($("#patterns").checked) { log.append(renderPatterns(shown)); return; }
  const frag = document.createDocumentFragment();
  for (const line of shown) frag.append(lineEl(line));
  if (!shown.length && allLines.length) frag.append(el("div", { className: "empty", textContent: "絞り込みに一致する行がありません" }));
  log.append(frag);
  ctxSoon();
}

// AI の欄の「送る文脈」を更新する（追いかけ中は行が届くたびに呼ばれるので、まとめて 1 回にする）
let ctxFrame = 0;
const ctxSoon = () => { if (!ctxFrame) ctxFrame = requestAnimationFrame(() => { ctxFrame = 0; chat.contextChanged(); }); };

// AI の回答の根拠の行へ移動して光らせる。true / "filtered"（絞り込みで隠れている）/ false（表示に無い）
function reveal(raw) {
  if (!allLines.includes(raw)) return false;
  if (!matches(raw)) return "filtered";
  if ($("#patterns").checked) { $("#patterns").checked = false; renderAll(); }
  const d = $$("#log .l").find((x) => lineOf.get(x) === raw);
  if (!d) return false;
  d.scrollIntoView({ block: "center" });
  d.classList.toggle("flash", false);
  void d.offsetWidth;   // アニメーションをやり直す
  d.classList.add("flash");
  return true;
}

const scrollBottom = () => { const l = $("#log"); l.scrollTop = l.scrollHeight; };
const nearBottom = () => { const l = $("#log"); return l.scrollHeight - l.scrollTop - l.clientHeight < 60; };

function appendLines(arr, forceScroll) {
  const stick = forceScroll || nearBottom();
  allLines.push(...arr);
  if (allLines.length > MAX_KEEP || $("#patterns").checked) {
    allLines = allLines.slice(-MAX_KEEP);
    renderAll();
  } else {
    const log = $("#log");
    log.querySelector(".empty")?.remove();
    const frag = document.createDocumentFragment();
    for (const line of arr) if (matches(line)) frag.append(lineEl(line));
    log.append(frag);
    ctxSoon();
  }
  if (stick) scrollBottom();
}

// AI の欄に渡す: 表示中（絞り込み後）の行と、選んだ行
function logContext() {
  if (!cur) return null;
  const r = $("#range");
  const range = r.value === "custom" ? `${$("#since").value || "?"} 〜 ${$("#until").value || "現在"}`
    : `${r.selectedOptions[0].textContent}（最大 ${$("#lines").value} 行）`;
  const f = [$("#filter").value.trim() && `文字列「${$("#filter").value.trim()}」を含む行`, $("#onlyerr").checked && "ERROR/WARN の行だけ"].filter(Boolean);
  return { hid: cur.hid, kind: cur.kind, target: cur.target, label: cur.item.label, vm: cur.host.host, lines: allLines.filter(matches),
    selected: allLines.filter((l) => picked.has(l)).filter((l, i, a) => a.indexOf(l) === i), range, filter: f.join("・") };
}

export function bindLogControls() {
  chat.init({ context: logContext, reveal, clearPicks: () => { picked.clear(); for (const d of $$("#log .l.pick")) d.classList.remove("pick"); } });
  $("#log").addEventListener("click", (e) => {
    const d = e.target.closest(".l");
    if (!d || !lineOf.has(d) || String(window.getSelection() || "")) return;   // 文字を選んでいるときは選択にしない
    const line = lineOf.get(d);
    if (picked.has(line)) picked.delete(line); else picked.add(line);
    for (const x of $$("#log .l")) if (lineOf.get(x) === line) x.classList.toggle("pick", picked.has(line));
    chat.contextChanged();
  });
  let timer;
  $("#filter").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(renderAll, 150); });
  for (const id of ["#onlyerr", "#localtime", "#patterns", "#pretty"]) $(id).addEventListener("change", renderAll);
  $("#wrap").addEventListener("change", (e) => $("#log").classList.toggle("wrap", e.target.checked));
  $("#range").addEventListener("change", () => {
    const custom = $("#range").value === "custom";
    $("#custom-range").hidden = !custom;
    if (custom && !$("#since").value) $("#since").value = localInput(new Date(Date.now() - 86400e3).toISOString());
    if ($("#range").value && $("#follow").checked) $("#follow").checked = $("#range").value !== "custom" || !$("#until").value;
    start();
  });
  for (const id of ["#since", "#until"]) $(id).addEventListener("change", start);
  for (const id of ["#lines", "#follow"]) $(id).addEventListener("change", start);
  $("#reload").addEventListener("click", start);
  window.addEventListener("beforeunload", stopFollow);
}

// ---------------------------------------------------------------- アクセス
function kpis(list) {
  return el("div", { className: "vz-kpis" }, ...list.map(([label, v, sub]) =>
    el("div", { className: "vz-kpi" }, el("span", { textContent: label }), el("b", { textContent: v }), sub ? el("small", { textContent: sub }) : null)));
}
const sum = (rows, k, last) => (last ? rows.slice(-last) : rows).reduce((a, r) => a + r[k], 0);
const daysWith = (rows, k, last) => (last ? rows.slice(-last) : rows).filter((r) => r[k] > 0).length;

function pickDay(tzMin) {
  const sign = tzMin >= 0 ? "+" : "-", a = Math.abs(tzMin);
  const off = `${sign}${String(Math.floor(a / 60)).padStart(2, "0")}:${String(a % 60).padStart(2, "0")}`;
  return (day) => {
    const next = new Date(Date.parse(`${day}T00:00:00Z`) + 86400e3).toISOString().slice(0, 10);
    go(targetHash(cur.hid, cur.kind, cur.target, "log", { since: `${day}T00:00:00${off}`, until: `${next}T00:00:00${off}` }));
  };
}

export function qualityKpis(q) {
  if (!q || !q.req7) return null;
  return [["5xx（7 日）", q.e5xx7 ? `${num(q.e5xx7)}（${q.rate5xx}%）` : "0"], ["平均応答（7 日）", q.avg_ms == null ? "-" : `${num(q.avg_ms)} ms`],
    ["1 秒以上（7 日）", num(q.slow7)]];
}

async function loadAccess() {
  const box = $("#access");
  const key = `${cur.hid}|${cur.target}`;
  box.textContent = "";
  box.append(el("div", { className: "none", textContent: "読み込み中…" }));
  const j = await api("/api/access?" + new URLSearchParams({ host: cur.hid, target: cur.target }));
  if (`${cur.hid}|${cur.target}` !== key) return;
  box.textContent = "";
  if (!j.ok) { box.append(el("div", { className: "none", textContent: j.error })); return; }
  const rows = j.series, mode = j.req_seen ? "access" : "lines";
  const onPick = pickDay(j.tz_offset_min ?? 0);
  box.append(el("h2", { className: "vz-h", textContent: j.name }),
    el("div", { className: "meta", textContent: `システム: ${j.title}${j.project && j.title !== j.project ? `（compose: ${j.project}）` : ""}` +
      `・${(j.routes || []).join(", ") || "ドメインなし"}・集計: ${fmtTime(j.updated)}（${j.first_day} 以降のログ）` }));
  if (j.req_seen) {
    const last = [...rows].reverse().find((r) => r[A.APP] > 0);
    box.append(kpis([["操作（30 日）", num(sum(rows, A.APP)), `操作のあった日 ${daysWith(rows, A.APP)} 日`],
      ["操作（直近 14 日）", num(sum(rows, A.APP, 14)), `${daysWith(rows, A.APP, 14)} 日`],
      ["ページ表示・静的（30 日）", num(sum(rows, A.PAGE))], ["エラー・探査（30 日）", num(sum(rows, A.MISS))],
      ["最後の操作", last ? last[0] : "なし"]]));
  } else {
    box.append(kpis([["ログ行数（30 日）", num(sum(rows, A.LINES))], ["ログのあった日", `${daysWith(rows, A.LINES)} 日`]]));
  }
  const firstLog = rows.find((r) => r[A.LINES] > 0);
  if (firstLog && firstLog[0] > rows[0][0]) {
    box.append(el("p", { className: "muted", textContent:
      `このコンテナのログは ${firstLog[0]} 以降しか残っていません（作り直しや再起動でログが消えるため）。それより前の日は 0 ではなく「不明」です。` }));
  }
  box.append(el("div", { className: "vz-card" },
    el("div", { className: "vz-title", textContent: mode === "access" ? "日別のアクセス（過去 30 日・ログから推定）" : "日別のログ行数（過去 30 日）" }),
    legendEl(mode), barChart(rows, { mode, onPick }), tableEl(rows, mode)));
  for (const d of j.domains || []) {
    const first = d.series.find((r) => r[A.LINES] > 0);
    const qk = qualityKpis(d.quality);
    box.append(el("div", { className: "vz-card" },
      el("div", { className: "vz-title", textContent: `ドメイン ${d.host}（traefik のアクセスログ・${first ? first[0] : "-"} 以降）` }),
      qk ? kpis(qk) : null, legendEl("access"), barChart(d.series, { mode: "access" }), tableEl(d.series, "access")));
    if (d.top && d.top.length) box.append(topTable(`${d.host} でよく呼ばれた操作（型）`, d.top));
  }
  if (!j.req_seen && !(j.domains || []).length) {
    box.append(el("p", { className: "muted", textContent:
      "このコンテナはアクセスをログに出していないため、アクセス数は分かりません。同じシステムのほかのコンテナや「利用状況」の画面で、システム単位の判定を見てください。" }));
  }
  if (j.top && j.top.length) box.append(el("h3", { className: "sec", textContent: "よく呼ばれた操作" }), topTable("操作（数字・ID は伏せた型）", j.top));
  box.append(accessHelp());
}

function topTable(title, rows) {
  const t = el("table", { className: "tbl" }, el("tr", {}, el("th", { textContent: title }), el("th", { textContent: "件数" })));
  for (const [p, c] of rows) t.append(el("tr", {}, el("td", { textContent: p }), el("td", { className: "num", textContent: num(c) })));
  return t;
}

export function accessHelp() {
  return helpBox("数え方", [
    "VM で docker logs を読み、アクセスの書式（\"GET /x HTTP/1.1\" 200、GET /x 200 1.2 ms など）の行を日ごとに数えます。ログ本文は持ち出しません。",
    "操作 = 400 未満で、画面・静的ファイル・探査・ヘルスチェックのどれでもない要求（API の呼び出しなど）。実際に使われている目安です。",
    "ページ表示・静的 = / や .js .css 画像など。人の閲覧とボットの両方を含みます。エラー・探査 = 400 以上、または .env や .php などを探す要求。",
    "/health・/metrics・127.0.0.1 からの要求・OPTIONS / HEAD は数えません。日付はビューアのタイムゾーン（LV_TZ）です。",
    "traefik のアクセスログを有効にした VM では、ドメインごとの件数・5xx・応答時間も数えます（有効にした日から）。",
    "棒をクリックすると、その日のログを開きます（docker logs が残っている範囲）。",
  ]);
}

// ---------------------------------------------------------------- 資源
async function loadMetrics() {
  const box = $("#metrics");
  box.textContent = "";
  const j = await api("/api/metrics?" + new URLSearchParams({ host: cur.hid, container: cur.target, days: 7 }));
  if (!j.ok) { box.append(el("div", { className: "none", textContent: j.error })); return; }
  const pts = j.points || [];
  box.append(el("h2", { className: "vz-h", textContent: `${cur.target} の資源（過去 7 日・${pts.length} 回の計測）` }));
  if (!pts.length) {
    box.append(el("p", { className: "muted", textContent: "まだ計測していません。計測は 1 時間ごとに自動で行います（概要の画面の「今すぐ計測」でも実行できます）。" }));
    return;
  }
  const g = (j.trends.growth || []).find((x) => x.container === cur.target);
  if (g) box.append(el("p", { className: "warnline", textContent: `メモリが増え続けています: ${g.days} 日で +${bytes(g.rise)}（1 日 +${bytes(g.per_day)}）` }));
  box.append(el("div", { className: "line-grid" },
    lineChart(pts.map((p) => [p[0], p[2]]), { title: "メモリ使用量", fmt: bytes }),
    lineChart(pts.map((p) => [p[0], p[1]]), { title: "CPU 使用率（%・1 CPU = 100）", fmt: (v) => `${+v.toFixed(1)}` })));
}

// ---------------------------------------------------------------- 説明（生成済みの文書）
async function loadDoc() {
  const box = $("#docview");
  box.textContent = "";
  const project = cur.item.project;
  if (!project || !(cur.host.docs || []).includes(project)) {
    box.append(el("div", { className: "none", textContent: "このシステムの説明文書はありません（docs/<VM の id>/<compose 名>/ に置いた文書を表示します）。" }));
    return;
  }
  const j = await api("/api/doc?" + new URLSearchParams({ host: cur.hid, project }));
  if (!j.ok) { box.append(el("div", { className: "none", textContent: j.error })); return; }
  box.append(el("div", { className: "meta", textContent: `システム: ${j.project || project}・作成: ${fmtTime(j.generated_at)}` }));
  for (const md of [j.code, j.features]) {
    if (!md) continue;
    const body = el("div", { className: "md" });
    body.innerHTML = mdToHtml(md);
    box.append(body);
  }
}

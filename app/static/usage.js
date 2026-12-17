// 利用状況（システム単位の判定）と、探査元 IP の一覧。
import { T } from "./i18n.js";
import { $, api, el, fmtTime, num, poller } from "./util.js";
import { ASER, barChart } from "./charts.js";
import { goContainer, hostIp } from "./state.js";
import { accessHelp } from "./target.js";

const VCLS = { used: "v-used", rare: "v-rare", idle: "v-idle", unknown: "v-unknown", stopped: "v-stopped", infra: "v-infra" };
const VNAME = { used: T("利用あり"), rare: T("たまに利用"), idle: T("利用の跡なし"), unknown: T("判定できない"), stopped: T("停止中"), infra: T("基盤（traefik）") };
let data = null;
let visible = false;
const poll = poller(pollStatus);

export async function show() { visible = true; await load(); }
export function hide() { visible = false; }

async function load() {
  const j = await api("/api/access/summary");
  if (!j.ok) { $("#usage").textContent = j.error; return; }
  data = j;
  if (data.status.running) poll.start();
  if (visible) render();
}

async function pollStatus() {
  const st = await api("/api/access/status");
  if (!st.ok) return;
  if (data) data.status = st;
  if (!st.running) { poll.stop(); await load(); return; }
  if (visible) renderTop();
}

async function run() {
  const r = await api("/api/access/run", { method: "POST" });
  if (!r.ok) { alert(r.error); return; }
  data.status.running = true;
  poll.start();
  renderTop();
}

function renderTop() {
  const box = $("#us-top");
  if (!box) return;
  box.textContent = "";
  const st = data.status || {};
  const ups = Object.values(data.hosts).map((h) => h.updated).filter(Boolean).sort();
  const btn = el("button", { textContent: st.running ? T("集計中…") : T("今すぐ集計"), disabled: !!st.running });
  btn.addEventListener("click", run);
  box.append(el("h2", { textContent: ups.length ? T("集計: {0}", fmtTime(ups[ups.length - 1])) : T("まだ集計していません") }), btn,
    el("span", { className: "muted", textContent: T("自動: 健康診断のあとに毎日。2 回目からは前日以降の差分だけを読みます。") }));
  if (st.running) box.append(el("div", { className: "prog" }, ...Object.entries(st.progress || {}).map(([hid, v]) => el("span", { textContent: `${hostIp(hid)}: ${v}` }))));
  if (st.last_error) box.append(el("div", { className: "ng", textContent: T("前回のエラー: {0}", st.last_error) }));
}

function render() {
  const box = $("#usage");
  box.textContent = "";
  box.append(el("div", { id: "us-top", className: "top" }));
  renderTop();
  const all = [];
  for (const h of Object.values(data.hosts)) for (const p of h.projects || []) all.push(p);
  if (!all.length) {
    box.append(el("div", { className: "none", textContent: T("まだ集計していません。「今すぐ集計」を押してください（初回は 30 日分を読むので数分かかります）。") }), accessHelp());
    return;
  }
  const cnt = {};
  for (const p of all) cnt[p.verdict] = (cnt[p.verdict] || 0) + 1;
  box.append(el("div", { className: "vz-kpis" }, ...Object.keys(VNAME).filter((k) => cnt[k]).map((k) =>
    el("div", { className: "vz-kpi" }, el("span", {}, el("span", { className: `verdict ${VCLS[k]}`, textContent: VNAME[k] })), el("b", { textContent: T("{0} システム", cnt[k]) })))));
  box.append(el("div", { className: "vz-legend" }, el("span", { className: "muted", textContent: T("グラフ（過去 30 日）:") }),
    ...ASER.map((s) => el("span", {}, el("i", { className: `vt-key ${s.cls}` }), s.name)),
    el("span", {}, el("i", { className: "vt-key s-lines" }), T("ログ行数（アクセスをログに出さないシステム）"))));
  for (const [hid, h] of Object.entries(data.hosts)) {
    box.append(el("h3", { className: "sec", textContent: `${h.ip}${h.error ? T("：") + h.error : ""}` }));
    if (h.projects) box.append(projectTable(hid, h.projects));
  }
  box.append(el("h3", { className: "sec", textContent: T("探査元 IP") }), el("div", { id: "probers" }));
  loadProbers();
  box.append(accessHelp());
}

function projectTable(hid, projects) {
  const t = el("table", { className: "tbl us-table" }, el("tr", {}, ...[T("判定"), T("システム"), T("ドメイン"), T("操作 30 日"), T("操作日数 / 14 日"), T("5xx・応答（7 日）"), T("最後の操作"), T("過去 30 日")]
    .map((x) => el("th", { textContent: x }))));
  for (const p of projects) {
    const mode = p.observed && !["stopped", "infra"].includes(p.verdict) ? "access" : "lines";
    const note = p.verdict_label.replace(/^[^（]*/, "");
    const q = p.quality;
    const tr = el("tr", { className: "us-row" },
      el("td", { title: p.verdict_label }, el("span", { className: `verdict ${VCLS[p.verdict]}`, textContent: VNAME[p.verdict] }),
        note ? el("small", { className: "us-note", textContent: note }) : null),
      el("td", {}, el("b", { textContent: p.title }), p.project && p.project !== p.title ? el("span", { className: "gproj", textContent: p.project }) : null,
        p.traefik_from ? el("small", { className: "us-note", textContent: T("traefik の記録: {0} 以降", p.traefik_from) }) : null),
      el("td", { className: "us-dom", textContent: p.routes.join(", ") || "-" }),
      el("td", { className: "num", textContent: mode === "access" ? num(p.app30) : "-" }),
      el("td", { className: "num", textContent: mode === "access" ? T("{0} 日", p.act14) : "-" }),
      el("td", { className: "num", textContent: q && q.req7 ? T("{0}%・{1}", q.rate5xx, q.avg_ms == null ? "-" : num(q.avg_ms) + " ms") : "-" }),
      el("td", { textContent: p.last_app || "-" }),
      el("td", { className: "us-chart" }, barChart(p.series, { mini: true, mode })));
    const sub = el("tr", { className: "us-sub", hidden: true }, el("td", { colSpan: 8 }, el("div", { className: "us-ctrs" },
      ...p.containers.map((c) => {
        const a = el("a", { textContent: c.name, title: T("このコンテナのアクセスを開く") });
        a.addEventListener("click", () => goContainer(hid, c.name, "access"));
        return el("span", {}, a, el("small", { textContent: T(" {0}・{1}・ログ {2} 行", c.status, c.req_seen ? T("操作 {0}", num(c.app30)) : T("アクセスをログに出さない"), num(c.lines30)) }));
      }))));
    tr.addEventListener("click", (e) => { if (e.target.tagName !== "A") sub.hidden = !sub.hidden; });
    t.append(tr, sub);
  }
  return t;
}

async function loadProbers() {
  const box = $("#probers");
  const j = await api("/api/probers");
  if (!j.ok || !j.rows.length) { box.append(el("p", { className: "muted", textContent: j.ok ? T("まだ記録がありません（次の集計から数えます）") : j.error })); return; }
  box.append(el("p", { className: "muted", textContent: T("探査（.env・.php などを探す要求）や 400 以上のエラーになる要求を送ってきた外部 IP。{0} 以降の集計分。複数の VM に来ている IP を上に並べます。", j.since) }));
  const t = el("table", { className: "tbl" }, el("tr", {}, ...["IP", T("件数"), T("来ている VM")].map((x) => el("th", { textContent: x }))));
  for (const r of j.rows.slice(0, 40)) {
    t.append(el("tr", {}, el("td", { textContent: r.ip }), el("td", { className: "num", textContent: num(r.count) }),
      el("td", { textContent: r.vms.join(", ") })));
  }
  box.append(t);
}

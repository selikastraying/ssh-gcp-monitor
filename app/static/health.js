// 健康診断の画面。
import { T } from "./i18n.js";
import { $, api, dur, el, fmtTime, gb, helpBox, num, poller, tag } from "./util.js";
import { gcpHash, go, goContainer, hostIp } from "./state.js";

export const SEV = { high: T("要対応"), mid: T("要確認"), low: T("参考") };
const CAT = { compromise: T("侵入の跡"), oom: T("メモリ不足"), auth: T("ログイン失敗"), app: T("アプリ"), probe: T("探査"), notfound: "404" };
let data = null;
let runId = "";
let visible = false;
const poll = poller(pollStatus);

export async function show() { visible = true; await load(); }
export function hide() { visible = false; }

export async function load() {
  const j = await api("/api/health?" + new URLSearchParams({ run: runId }));
  if (!j.ok) { if (visible) $("#health").textContent = j.error; return; }
  data = j;
  renderBadge();
  if (data.status.running) poll.start();
  if (visible) render();
}

async function pollStatus() {
  const st = await api("/api/health/status");
  if (!st.ok) return;
  if (data) data.status = Object.assign(data.status || {}, st);
  if (!st.running) { poll.stop(); runId = ""; await load(); return; }
  if (visible) renderTop();
}

async function run() {
  const r = await api("/api/health/run", { method: "POST" });
  if (!r.ok) { alert(r.error); return; }
  runId = "";
  data.status.running = true;
  poll.start();
  renderTop();
}

async function ack(f, remove) {
  let note = "";
  if (!remove) {
    note = prompt(T("「{0}」を既知として扱います。次回からは「既知」の欄にまとまります。\nメモ（任意。理由など）:", f.title), "");
    if (note === null) return;
  }
  await api("/api/health/ack", { method: "POST", body: { key: f.key, note, remove } });
  await load();
}

function renderBadge() {
  const b = $("#health-badge");
  b.textContent = "";
  const open = ((data && data.run) || { findings: [] }).findings.filter((f) => !f.ack);
  for (const sev of ["high", "mid"]) {
    const n = open.filter((f) => f.sev === sev).length;
    if (n) b.append(el("span", { className: `sev sev-${sev}`, textContent: `${SEV[sev]} ${n}` }));
  }
}

// 結果の ID（20261216-122202、ビューアのタイムゾーン）を日時の表示にする
const runLabel = (id) => String(id).replace(/^(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)$/, "$1/$2/$3 $4:$5");

function renderTop() {
  const box = $("#hc-top");
  if (!box) return;
  box.textContent = "";
  const st = data.status || {}, r = data.run;
  box.append(el("h2", { textContent: r ? T("結果: {0}", fmtTime(r.run_at)) : T("まだ実行していません") }));
  if (r) box.append(el("span", { className: "muted", textContent: r.previous ? T("比較対象: 前回 {0}", runLabel(r.previous)) : T("初回（次回から「新規」が付きます）") }));
  const btn = el("button", { textContent: st.running ? T("実行中…") : T("今すぐ実行"), disabled: !!st.running });
  btn.addEventListener("click", run);
  box.append(btn);
  if (st.runs && st.runs.length > 1) {
    const sel = el("select");
    for (const id of st.runs) sel.append(el("option", { value: id, textContent: runLabel(id), selected: r && id === r.run_id }));
    sel.addEventListener("change", () => { runId = sel.value; load(); });
    box.append(el("label", { className: "muted" }, T("過去の結果 "), sel));
  }
  box.append(el("span", { className: "muted", textContent: T("自動実行: {0}・通知: {1}", st.schedule || "-", st.notify && st.notify.enabled ? st.notify.kind : T("なし")) }));
  if (st.running) {
    box.append(el("div", { className: "prog" }, ...Object.entries(st.progress || {}).map(([hid, v]) =>
      el("span", { textContent: `${hid === "domains" ? T("ドメイン") : hostIp(hid)}: ${v}` }))));
  }
  if (st.last_error) box.append(el("div", { className: "ng", textContent: T("前回の実行エラー: {0}", st.last_error) }));
}

export function findingEl(f, { compact = false } = {}) {
  const d = el("div", { className: `fd ${f.sev}${f.ack ? " acked" : ""}` });
  const where = el("span", { className: "fd-where" }, `${f.host_label || hostIp(f.host)} / `);
  if (String(f.host).startsWith("gcp:")) {   // Google Cloud の資源: 対象の画面（ログ・詳細）を開く
    if (f.kind && f.kind !== "-") {
      const a = el("a", { textContent: f.target, title: T("この資源を開く") });
      a.addEventListener("click", () => go(gcpHash(f.host.slice(4), f.kind, f.target)));
      where.append(a);
    } else where.append(T("プロジェクト全体"));
  } else if (f.target && !["-", "/"].includes(f.target) && !f.target.includes(".")) {
    const a = el("a", { textContent: f.target, title: T("このコンテナのログを開く") });
    a.addEventListener("click", () => goContainer(f.host, f.target));
    where.append(a);
  } else where.append(["-", "/"].includes(f.target) ? T("VM 全体") : f.target);
  const head = el("div", { className: "fd-h" }, el("span", { className: `sev sev-${f.sev}`, textContent: SEV[f.sev] }),
    f.new ? el("span", { className: "newb", textContent: T("新規") }) : null, el("span", { className: "fd-t", textContent: f.title }), where);
  if (!compact) {
    const b = el("button", { className: "fd-ack", textContent: f.ack ? T("既知を解除") : T("既知にする"),
      title: f.ack ? "" : T("対応済み・問題なしと判断したものを、次回から既知の欄にまとめます") });
    b.addEventListener("click", () => ack(f, !!f.ack));
    head.append(b);
  }
  d.append(head);
  if (compact) return d;
  if (f.detail) d.append(el("div", { className: "fd-d", textContent: f.detail }));
  if (f.evidence && f.evidence.length) d.append(el("div", { className: "fd-ev", textContent: f.evidence.join("\n") }));
  if (f.ack) d.append(el("div", { className: "fd-note", textContent: T("既知（{0}）{1}", fmtTime(f.ack.at), f.ack.note ? T("：") + f.ack.note : "") }));
  return d;
}

function containerTable(hid, h) {
  const t = el("table", { className: "tbl" }, el("tr", {}, ...[T("コンテナ"), T("状態"), "↻", T("メモリ"), T("ログ/24h"), T("エラー行の内訳"), T("公開ポート"), T("最後のログ")]
    .map((x) => el("th", { textContent: x }))));
  const rows = [...(h.containers || [])].sort((a, b) =>
    (a.status !== "running") - (b.status !== "running") || (b.err || 0) - (a.err || 0) || (b.lines || 0) - (a.lines || 0));
  for (const c of rows) {
    const a = el("a", { textContent: c.name, title: (c.top || []).slice(0, 8).map(([tp, n]) => `${n}× ${tp}`).join("\n") || T("エラー行なし") });
    a.addEventListener("click", () => goContainer(hid, c.name));
    const cats = el("td");
    for (const k of Object.keys(CAT)) if (c.cats && c.cats[k]) cats.append(el("span", { className: `cat cat-${k}`, textContent: `${CAT[k]} ${num(c.cats[k])}` }));
    t.append(el("tr", { className: c.status === "running" ? "" : "stopped" },
      el("td", {}, c.status === "running" ? a : c.name),
      el("td", { textContent: c.status === "running" ? (c.health && c.health !== "healthy" ? c.health : T("稼働")) : c.status }),
      el("td", { className: "num", textContent: c.restart_count || "" }),
      el("td", { className: "num", textContent: c.mem ? gb(c.mem) : "" }),
      el("td", { className: "num", textContent: c.status === "running" ? num(c.lines) : "" }),
      cats, el("td", { textContent: (c.public || []).join(", ") }),
      el("td", { textContent: c.lines === 0 && c.last_at ? fmtTime(c.last_at) : "" })));
  }
  return t;
}

const DNS = { ok: [T("VM を向いている"), "good"], cdn: [T("CDN 経由"), "info"], other: [T("別の IP"), "warn"], none: [T("未登録"), "bad"] };
export function domainTable(rows) {
  const t = el("table", { className: "tbl" }, el("tr", {}, ...[T("ドメイン"), "VM", "DNS", T("証明書"), "HTTPS", T("応答")].map((x) => el("th", { textContent: x }))));
  for (const d of rows) {
    const [dl, dc] = DNS[d.dns] || [d.dns || "-", ""];
    const cert = d.cert_error ? tag(T("無効"), "bad", d.cert_error) : d.cert_days == null ? "-" :
      tag(T("あと {0} 日", d.cert_days), d.cert_days < 7 ? "bad" : d.cert_days < 21 ? "warn" : "good", d.cert_expires);
    const http = d.http_error ? tag(T("つながらない"), "bad", d.http_error) : d.http_status ? tag(String(d.http_status), d.http_status >= 500 ? "bad" : d.http_status >= 400 ? "warn" : "good") : "-";
    t.append(el("tr", {}, el("td", { textContent: d.domain }), el("td", { textContent: `${hostIp(d.host)} / ${d.container}` }),
      el("td", {}, tag(dl, dc, (d.ips || []).join(", "))), el("td", {}, cert), el("td", {}, http),
      el("td", { className: "num", textContent: d.ms != null ? `${num(d.ms)} ms` : "" })));
  }
  return t;
}

function hostCard(hid, s, h, fs, g) {
  const head = el("h4", {}, s.ip);
  for (const sev of ["high", "mid"]) {
    const n = fs.filter((f) => f.sev === sev).length;
    if (n) head.append(el("span", { className: `sev sev-${sev}`, textContent: `${SEV[sev]} ${n}` }));
  }
  const card = el("div", { className: "card" }, head);
  if (String(hid).startsWith("gcp:")) return gcpCard(card, g || {});
  if (!h || h.error) { card.append(el("div", { className: "ng", textContent: (h && h.error) || s.error || T("結果なし") })); return card; }
  const kv = el("div", { className: "kv" });
  const dp = h.disk && h.disk.size ? Math.round(h.disk.used * 100 / h.disk.size) : null;
  const sp = h.mem && h.mem.swap_total ? Math.round(h.mem.swap_used * 100 / h.mem.swap_total) : null;
  const line = (label, val, cls) => kv.append(`${label} `, el("b", { className: cls || "", textContent: val }), el("br"));
  line(T("ディスク"), dp == null ? "-" : T("{0}%（空き {1}）", dp, gb(h.disk.free)), dp >= 90 ? "bad" : dp >= 80 ? "warn" : "");
  line(T("メモリ空き"), `${gb(h.mem.avail)} / ${gb(h.mem.total)}`, h.mem.avail / h.mem.total < 0.1 ? "bad" : "");
  line("swap", sp == null ? T("なし") : T("{0}%（{1}）", sp, gb(h.mem.swap_used)), sp >= 80 ? "warn" : "");
  line(T("負荷"), T("{0}（{1} CPU）", (h.load || []).join(" / "), h.cpus));
  line(T("コンテナ"), T("稼働 {0} / 全 {1}", (h.containers || []).filter((c) => c.status === "running").length, (h.containers || []).length));
  line(T("連続稼働"), dur(h.uptime_s));
  card.append(kv);
  return card;
}

// Google Cloud の 1 プロジェクトのカード: 資源の数・読めない API・直近 24 時間のエラー行
const GK = { gce: "Compute Engine", run: "Cloud Run", sql: "Cloud SQL", gcs: "Cloud Storage" };
function gcpCard(card, g) {
  if (g.error) { card.append(el("div", { className: "ng", textContent: g.error })); return card; }
  const kv = el("div", { className: "kv" });
  const line = (label, val, cls) => kv.append(`${label} `, el("b", { className: cls || "", textContent: val }), el("br"));
  for (const [k, title] of Object.entries(GK)) if ((g.count || {})[k]) line(title, String(g.count[k]));
  if (!Object.keys(g.count || {}).length) line(T("資源"), T("なし"));
  line(T("エラー行（24 時間）"), num(g.err_lines || 0), g.err_lines ? "warn" : "");
  if ((g.unreadable || []).length) line(T("読めない API"), String(g.unreadable.length), "warn");
  card.append(kv);
  return card;
}

function render() {
  const box = $("#health");
  box.textContent = "";
  box.append(el("div", { id: "hc-top", className: "top" }));
  renderTop();
  const r = data.run;
  if (!r) {
    box.append(el("p", { className: "muted", textContent: T("「今すぐ実行」を押すと、登録済みの VM に読み取り専用の診断を流します（1〜2 分）。") }), help());
    return;
  }
  const open = r.findings.filter((f) => !f.ack), acked = r.findings.filter((f) => f.ack);
  box.append(el("div", { className: "cards" }, ...Object.entries(r.summary).map(([hid, s]) =>
    hostCard(hid, s, r.hosts[hid], open.filter((f) => f.host === hid), (r.gcp || {})[hid.slice(4)]))));
  for (const sev of ["high", "mid"]) {
    const fs = open.filter((f) => f.sev === sev);
    box.append(el("h3", { className: "sec", textContent: T("{0}（{1}）", SEV[sev], fs.length) }));
    if (!fs.length) box.append(el("p", { className: "muted", textContent: T("ありません") }));
    for (const rule of new Set(fs.map((f) => f.rule))) {
      if (r.hints && r.hints[rule]) box.append(el("p", { className: "fd-hint", textContent: T("対処: {0}", r.hints[rule]) }));
    }
    for (const f of fs) box.append(findingEl(f));
  }
  if (r.resolved && r.resolved.length) {
    box.append(el("h3", { className: "sec", textContent: T("前回からなくなったもの（{0}）", r.resolved.length) }));
    for (const f of r.resolved) box.append(el("div", { className: "fd" }, el("div", { className: "fd-h" },
      el("span", { className: "sev sev-low", textContent: T("解消?") }), el("span", { className: "fd-t", textContent: f.title }),
      el("span", { className: "fd-where", textContent: `${f.host_label || hostIp(f.host)} / ${f.target}` }))));
  }
  const low = open.filter((f) => f.sev === "low");
  box.append(el("details", {}, el("summary", { className: "sec", textContent: T("参考（{0}）：エラーの多いコンテナ・直接公開しているポート・不要なイメージなど", low.length) }),
    ...low.map((f) => findingEl(f))));
  if (acked.length) box.append(el("details", {}, el("summary", { className: "sec", textContent: T("既知として扱っているもの（{0}）", acked.length) }), ...acked.map((f) => findingEl(f))));
  if (r.domains && r.domains.length) {
    box.append(el("h3", { className: "sec", textContent: T("公開ドメイン（{0}）", r.domains.length) }), domainTable(r.domains));
  }
  box.append(el("h3", { className: "sec", textContent: T("コンテナ別（過去 24 時間）") }));
  for (const [hid, h] of Object.entries(r.hosts)) {
    if (h.error) continue;
    const d = el("details", { className: "hc-host" }, el("summary", { textContent: T("{0}（{1} 個・診断 {2} 秒）", hostIp(hid), (h.containers || []).length, h.elapsed) }));
    if (h.swap_procs && h.swap_procs.length) {
      d.append(el("p", { className: "muted", textContent: T("swap を多く使っているもの: ") + h.swap_procs.map((p) => `${p.container || p.proc} ${gb(p.swap)}`).join("、") }));
    }
    for (const e of h.errors || []) d.append(el("p", { className: "ng", textContent: e }));
    d.append(containerTable(hid, h));
    box.append(d);
  }
  box.append(help());
}

function help() {
  return helpBox(T("この診断について"), [
    T("VM には読み取りのコマンドだけを流し、何も変えません。ログ本文は持ち出さず、件数だけを数えます。"),
    T("「error」の語の数ではなく、種類（侵入・ログイン失敗・アプリのエラー・探査）で判定します。"),
    T("前回から新しく出た指摘に「新規」が付きます。問題ないものは「既知にする」で下にまとめます。"),
    T("公開ポートは VM の設定で判定します。クラウドのファイアウォールで閉じていれば外からは届きません。"),
  ]);
}

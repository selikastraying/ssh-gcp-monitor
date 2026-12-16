// 健康診断の画面。
import { $, api, dur, el, fmtTime, gb, helpBox, num, poller, tag } from "./util.js";
import { goContainer, hostIp } from "./state.js";

export const SEV = { high: "要対応", mid: "要確認", low: "参考" };
const CAT = { compromise: "侵入の跡", oom: "メモリ不足", auth: "ログイン失敗", app: "アプリ", probe: "探査", notfound: "404" };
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
    note = prompt(`「${f.title}」を既知として扱います。次回からは「既知」の欄にまとまります。\nメモ（任意。理由など）:`, "");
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

function renderTop() {
  const box = $("#hc-top");
  if (!box) return;
  box.textContent = "";
  const st = data.status || {}, r = data.run;
  box.append(el("h2", { textContent: r ? `結果: ${fmtTime(r.run_at)}` : "まだ実行していません" }));
  if (r) box.append(el("span", { className: "muted", textContent: r.previous ? `比較対象: 前回 ${r.previous}` : "初回（次回から「新規」が付きます）" }));
  const btn = el("button", { textContent: st.running ? "実行中…" : "今すぐ実行", disabled: !!st.running });
  btn.addEventListener("click", run);
  box.append(btn);
  if (st.runs && st.runs.length > 1) {
    const sel = el("select");
    for (const id of st.runs) sel.append(el("option", { value: id, textContent: id, selected: r && id === r.run_id }));
    sel.addEventListener("change", () => { runId = sel.value; load(); });
    box.append(el("label", { className: "muted" }, "過去の結果 ", sel));
  }
  box.append(el("span", { className: "muted", textContent: `自動実行: ${st.schedule || "-"}・通知: ${st.notify && st.notify.enabled ? st.notify.kind : "なし"}` }));
  if (st.running) {
    box.append(el("div", { className: "prog" }, ...Object.entries(st.progress || {}).map(([hid, v]) =>
      el("span", { textContent: `${hid === "domains" ? "ドメイン" : hostIp(hid)}: ${v}` }))));
  }
  if (st.last_error) box.append(el("div", { className: "ng", textContent: `前回の実行エラー: ${st.last_error}` }));
}

export function findingEl(f, { compact = false } = {}) {
  const d = el("div", { className: `fd ${f.sev}${f.ack ? " acked" : ""}` });
  const where = el("span", { className: "fd-where" }, `${hostIp(f.host)} / `);
  if (f.target && !["-", "/"].includes(f.target) && !f.target.includes(".")) {
    const a = el("a", { textContent: f.target, title: "このコンテナのログを開く" });
    a.addEventListener("click", () => goContainer(f.host, f.target));
    where.append(a);
  } else where.append(["-", "/"].includes(f.target) ? "VM 全体" : f.target);
  const head = el("div", { className: "fd-h" }, el("span", { className: `sev sev-${f.sev}`, textContent: SEV[f.sev] }),
    f.new ? el("span", { className: "newb", textContent: "新規" }) : null, el("span", { className: "fd-t", textContent: f.title }), where);
  if (!compact) {
    const b = el("button", { className: "fd-ack", textContent: f.ack ? "既知を解除" : "既知にする",
      title: f.ack ? "" : "対応済み・問題なしと判断したものを、次回から既知の欄にまとめます" });
    b.addEventListener("click", () => ack(f, !!f.ack));
    head.append(b);
  }
  d.append(head);
  if (compact) return d;
  if (f.detail) d.append(el("div", { className: "fd-d", textContent: f.detail }));
  if (f.evidence && f.evidence.length) d.append(el("div", { className: "fd-ev", textContent: f.evidence.join("\n") }));
  if (f.ack) d.append(el("div", { className: "fd-note", textContent: `既知（${fmtTime(f.ack.at)}）${f.ack.note ? "：" + f.ack.note : ""}` }));
  return d;
}

function containerTable(hid, h) {
  const t = el("table", { className: "tbl" }, el("tr", {}, ...["コンテナ", "状態", "↻", "メモリ", "ログ/24h", "エラー行の内訳", "公開ポート", "最後のログ"]
    .map((x) => el("th", { textContent: x }))));
  const rows = [...(h.containers || [])].sort((a, b) =>
    (a.status !== "running") - (b.status !== "running") || (b.err || 0) - (a.err || 0) || (b.lines || 0) - (a.lines || 0));
  for (const c of rows) {
    const a = el("a", { textContent: c.name, title: (c.top || []).slice(0, 8).map(([tp, n]) => `${n}× ${tp}`).join("\n") || "エラー行なし" });
    a.addEventListener("click", () => goContainer(hid, c.name));
    const cats = el("td");
    for (const k of Object.keys(CAT)) if (c.cats && c.cats[k]) cats.append(el("span", { className: `cat cat-${k}`, textContent: `${CAT[k]} ${num(c.cats[k])}` }));
    t.append(el("tr", { className: c.status === "running" ? "" : "stopped" },
      el("td", {}, c.status === "running" ? a : c.name),
      el("td", { textContent: c.status === "running" ? (c.health && c.health !== "healthy" ? c.health : "稼働") : c.status }),
      el("td", { className: "num", textContent: c.restart_count || "" }),
      el("td", { className: "num", textContent: c.mem ? gb(c.mem) : "" }),
      el("td", { className: "num", textContent: c.status === "running" ? num(c.lines) : "" }),
      cats, el("td", { textContent: (c.public || []).join(", ") }),
      el("td", { textContent: c.lines === 0 && c.last_at ? fmtTime(c.last_at) : "" })));
  }
  return t;
}

const DNS = { ok: ["VM を向いている", "good"], cdn: ["CDN 経由", "info"], other: ["別の IP", "warn"], none: ["未登録", "bad"] };
export function domainTable(rows) {
  const t = el("table", { className: "tbl" }, el("tr", {}, ...["ドメイン", "VM", "DNS", "証明書", "HTTPS", "応答"].map((x) => el("th", { textContent: x }))));
  for (const d of rows) {
    const [dl, dc] = DNS[d.dns] || [d.dns || "-", ""];
    const cert = d.cert_error ? tag("無効", "bad", d.cert_error) : d.cert_days == null ? "-" :
      tag(`あと ${d.cert_days} 日`, d.cert_days < 7 ? "bad" : d.cert_days < 21 ? "warn" : "good", d.cert_expires);
    const http = d.http_error ? tag("つながらない", "bad", d.http_error) : d.http_status ? tag(String(d.http_status), d.http_status >= 500 ? "bad" : d.http_status >= 400 ? "warn" : "good") : "-";
    t.append(el("tr", {}, el("td", { textContent: d.domain }), el("td", { textContent: `${hostIp(d.host)} / ${d.container}` }),
      el("td", {}, tag(dl, dc, (d.ips || []).join(", "))), el("td", {}, cert), el("td", {}, http),
      el("td", { className: "num", textContent: d.ms != null ? `${num(d.ms)} ms` : "" })));
  }
  return t;
}

function hostCard(hid, s, h, fs) {
  const head = el("h4", {}, s.ip);
  for (const sev of ["high", "mid"]) {
    const n = fs.filter((f) => f.sev === sev).length;
    if (n) head.append(el("span", { className: `sev sev-${sev}`, textContent: `${SEV[sev]} ${n}` }));
  }
  const card = el("div", { className: "card" }, head);
  if (!h || h.error) { card.append(el("div", { className: "ng", textContent: (h && h.error) || s.error || "結果なし" })); return card; }
  const kv = el("div", { className: "kv" });
  const dp = h.disk && h.disk.size ? Math.round(h.disk.used * 100 / h.disk.size) : null;
  const sp = h.mem && h.mem.swap_total ? Math.round(h.mem.swap_used * 100 / h.mem.swap_total) : null;
  const line = (label, val, cls) => kv.append(`${label} `, el("b", { className: cls || "", textContent: val }), el("br"));
  line("ディスク", dp == null ? "-" : `${dp}%（空き ${gb(h.disk.free)}）`, dp >= 90 ? "bad" : dp >= 80 ? "warn" : "");
  line("メモリ空き", `${gb(h.mem.avail)} / ${gb(h.mem.total)}`, h.mem.avail / h.mem.total < 0.1 ? "bad" : "");
  line("swap", sp == null ? "なし" : `${sp}%（${gb(h.mem.swap_used)}）`, sp >= 80 ? "warn" : "");
  line("負荷", `${(h.load || []).join(" / ")}（${h.cpus} CPU）`);
  line("コンテナ", `稼働 ${(h.containers || []).filter((c) => c.status === "running").length} / 全 ${(h.containers || []).length}`);
  line("連続稼働", dur(h.uptime_s));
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
    box.append(el("p", { className: "muted", textContent: "「今すぐ実行」を押すと、登録済みの VM に読み取り専用の診断を流します（1〜2 分）。" }), help());
    return;
  }
  const open = r.findings.filter((f) => !f.ack), acked = r.findings.filter((f) => f.ack);
  box.append(el("div", { className: "cards" }, ...Object.entries(r.summary).map(([hid, s]) =>
    hostCard(hid, s, r.hosts[hid], open.filter((f) => f.host === hid)))));
  for (const sev of ["high", "mid"]) {
    const fs = open.filter((f) => f.sev === sev);
    box.append(el("h3", { className: "sec", textContent: `${SEV[sev]}（${fs.length}）` }));
    if (!fs.length) box.append(el("p", { className: "muted", textContent: "ありません" }));
    for (const f of fs) box.append(findingEl(f));
  }
  if (r.resolved && r.resolved.length) {
    box.append(el("h3", { className: "sec", textContent: `前回からなくなったもの（${r.resolved.length}）` }));
    for (const f of r.resolved) box.append(el("div", { className: "fd" }, el("div", { className: "fd-h" },
      el("span", { className: "sev sev-low", textContent: "解消?" }), el("span", { className: "fd-t", textContent: f.title }),
      el("span", { className: "fd-where", textContent: `${hostIp(f.host)} / ${f.target}` }))));
  }
  const low = open.filter((f) => f.sev === "low");
  box.append(el("details", {}, el("summary", { className: "sec", textContent: `参考（${low.length}）：エラーの多いコンテナ・直接公開しているポート・不要なイメージなど` }),
    ...low.map((f) => findingEl(f))));
  if (acked.length) box.append(el("details", {}, el("summary", { className: "sec", textContent: `既知として扱っているもの（${acked.length}）` }), ...acked.map((f) => findingEl(f))));
  if (r.domains && r.domains.length) {
    box.append(el("h3", { className: "sec", textContent: `公開ドメイン（${r.domains.length}）` }), domainTable(r.domains));
  }
  box.append(el("h3", { className: "sec", textContent: "コンテナ別（過去 24 時間）" }));
  for (const [hid, h] of Object.entries(r.hosts)) {
    if (h.error) continue;
    const d = el("details", { className: "hc-host" }, el("summary", { textContent: `${hostIp(hid)}（${(h.containers || []).length} 個・診断 ${h.elapsed} 秒）` }));
    if (h.swap_procs && h.swap_procs.length) {
      d.append(el("p", { className: "muted", textContent: "swap を多く使っているもの: " + h.swap_procs.map((p) => `${p.container || p.proc} ${gb(p.swap)}`).join("、") }));
    }
    for (const e of h.errors || []) d.append(el("p", { className: "ng", textContent: e }));
    d.append(containerTable(hid, h));
    box.append(d);
  }
  box.append(help());
}

function help() {
  return helpBox("この診断について", [
    "VM には SSH で読み取りコマンドだけを流します（docker ps / inspect / stats / logs --since 24h、/proc、df）。何も変更しません。",
    "ログ本文は VM の外に持ち出しません。エラー行は数字・メール・長い文字列・token= などの値を伏せた「型」にして、件数だけを数えます。",
    "「error」という語の数ではなく、種類で判定します。404 やボットの探査はノイズとして分け、侵入の跡・ログイン失敗・アプリのエラーを区別します。",
    "公開ドメインは、このビューアから DNS・証明書・HTTPS の応答を確かめます。メモリが増え続けるコンテナとディスクの見込みは、1 時間ごとの計測から判定します。",
    "前回の結果と比べて、新しく出た指摘に「新規」を付けます。対応済み・問題なしのものは「既知にする」で下の欄にまとめられます。",
    "公開ポートは VM の設定（0.0.0.0）で判定しています。クラウドのファイアウォールで閉じていれば外からは届きません。",
  ]);
}

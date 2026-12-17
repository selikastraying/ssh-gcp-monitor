// Google Cloud の資源の「詳細」タブ（対象の画面の中に描く）: 設定・指摘・シリアル出力・バックアップ・中身・起動と停止。
import { T } from "./i18n.js";
import { $, api, bytes, el, fmtTime, showDialog, closeDialog, tag } from "./util.js";
import { G, gcpHash, gkind, go, loadInv } from "./state.js";

let project = "", key = "", name = "";

// 資源の状態 → [表示, 色]。左の一覧でも使う（色が "" なら止まっている）
export function gStatus(k, r) {
  if (k === "vms") return [r.status, r.status === "RUNNING" ? "good" : r.status === "TERMINATED" ? "" : "warn"];
  if (k === "run") return r.ready === "CONDITION_SUCCEEDED" ? [T("正常"), "good"] : [r.ready || "-", "warn"];
  if (k === "sql") {
    const running = r.state === "RUNNABLE" && r.activation === "ALWAYS";
    return [running ? T("稼働") : r.activation === "NEVER" ? T("停止") : r.state, running ? "good" : ""];
  }
  return null;
}

const gkind_code = () => ({ vms: "gce", run: "run", sql: "sql", buckets: "gcs" })[key];

function btn(text, fn, cls = "") {
  const b = el("button", { className: `sm ${cls}`, textContent: text });
  b.addEventListener("click", fn);
  return b;
}

function table(head, rows) {
  return el("table", { className: "tbl" }, el("tr", {}, ...head.map((h) => el("th", { textContent: h }))), ...rows);
}

// [項目, 値（文字列か要素）]
function props(r) {
  const ip = (a) => (a || []).join(", ") || "-";
  if (key === "vms") return [[T("ゾーン"), r.zone], [T("種類"), r.machine + (r.preemptible ? T("（Spot）") : "")], [T("外部 IP"), ip(r.external_ip)], [T("内部 IP"), ip(r.internal_ip)]];
  if (key === "run") return [[T("リージョン"), r.region],
    ["URL", r.url ? el("a", { href: r.url, target: "_blank", rel: "noopener noreferrer", textContent: r.url }) : "-"],
    [T("公開"), r.public == null ? "-" : tag(r.public ? T("認証なし") : T("認証あり"), r.public ? "warn" : "good")],
    [T("イメージ"), r.image || "-"], [T("更新"), fmtTime(r.updated)]];
  if (key === "sql") return [[T("リージョン"), r.region], [T("種類"), T("{0}・{1}", r.version, r.tier)], [T("公開 IP"), ip(r.public_ip)],
    [T("接続を許可"), r.open_to_world ? tag("0.0.0.0/0", "bad") : ip(r.authorized_networks)],
    [T("バックアップ"), tag(r.backups ? T("自動") : T("なし"), r.backups ? "good" : "warn")]];
  return [[T("場所"), r.location], [T("クラス"), r.class],
    [T("公開"), r.public == null ? "-" : tag(r.public ? T("誰でも読める") : T("非公開"), r.public ? "bad" : "good")],
    [T("公開の防止"), r.prevention === "enforced" ? T("強制") : T("継承")], [T("均一なアクセス"), r.uniform ? T("有効") : T("無効")]];
}

export function renderDetail(box, proj, kindCode, r) {
  const kind = gkind(kindCode);
  [project, key, name] = [proj, kind[0], r.name];
  const inv = G.inv[project];
  const SEVN = { high: [T("要対応"), "bad"], mid: [T("要確認"), "warn"], low: [T("参考"), "info"] };
  const s = gStatus(key, r);
  box.textContent = "";
  box.append(el("div", { className: "top" }, el("b", { textContent: kind[2] }), s ? tag(s[0], s[1]) : null));

  const fs = ((inv && inv.findings) || []).filter((f) => f.target === r.name || f.target === `gs://${r.name}`);
  for (const f of fs) {
    box.append(el("div", { className: `fd ${f.sev}` }, el("div", { className: "fd-h" }, tag(...SEVN[f.sev]), el("span", { className: "fd-t", textContent: f.title }))));
  }
  box.append(el("table", { className: "tbl kv" }, ...props(r).map(([k, v]) =>
    el("tr", {}, el("th", { textContent: k }), el("td", {}, v == null || v === "" ? "-" : v)))));

  const ro = G.status.readonly;
  const acts = [];
  if (key === "vms") {
    acts.push(btn(T("シリアル出力"), () => openSerial(r)));
    if (!ro) acts.push(...(r.status === "RUNNING" ? [btn(T("停止"), () => action("vm", "stop", r.zone), "danger"), btn(T("リセット"), () => action("vm", "reset", r.zone), "danger")]
      : r.status === "TERMINATED" ? [btn(T("起動"), () => action("vm", "start", r.zone))] : []));
  } else if (key === "sql") {
    acts.push(btn(T("バックアップ"), () => openBackups()));
    if (!ro) acts.push(...(s[1] === "good" ? [btn(T("停止"), () => action("sql", "stop"), "danger"), btn(T("再起動"), () => action("sql", "restart"), "danger")]
      : [btn(T("起動"), () => action("sql", "start"))]));
  } else if (key === "buckets") {
    acts.push(btn(T("中を見る"), () => browse("")));
  }
  acts.push(btn(T("再読み込み"), async () => { await loadInv(project, true); go(location.hash); }));
  box.append(el("div", { className: "row acts" }, ...acts), el("div", { id: "gcp-out" }));
  if (key === "buckets") browse("");   // バケットはログの代わりに中身を出す
}

function output(title, content) {
  const box = $("#gcp-out");
  if (!box) return;
  box.textContent = "";
  box.append(el("div", { className: "vz-card" }, el("div", { className: "top" }, el("b", { textContent: title })), content));
}

function logBox(lines) {
  const pre = el("div", { className: "logbox" });
  if (!lines.length) pre.append(el("div", { className: "empty", textContent: T("この期間のログはありません") }));
  for (const l of lines) pre.append(el("div", { className: /\b(ERROR|CRITICAL|ALERT|EMERGENCY)\b/.test(l) ? "l e" : /\bWARNING\b/.test(l) ? "l w" : "l", textContent: l }));
  return pre;
}

async function openSerial(v) {
  output(T("{0} のシリアル出力", v.name), el("div", { className: "none", textContent: T("読み込み中…") }));
  const r = await api("/api/gcp/serial?" + new URLSearchParams({ project, zone: v.zone, name: v.name }));
  output(T("{0} のシリアル出力（起動時のメッセージなど・最後の 2000 行）", v.name), r.ok ? logBox(r.lines) : el("p", { className: "ng", textContent: r.error }));
}

async function openBackups() {
  const r = await api("/api/gcp/backups?" + new URLSearchParams({ project, name }));
  output(T("{0} のバックアップ（最新 20 件）", name), !r.ok ? el("p", { className: "ng", textContent: r.error }) :
    table([T("開始"), T("終了"), T("種類"), T("状態"), T("エラー")], r.backups.map((b) => el("tr", {}, el("td", { textContent: fmtTime(b.start) }),
      el("td", { textContent: fmtTime(b.end) }), el("td", { textContent: b.type }),
      el("td", {}, tag(b.status, b.status === "SUCCESSFUL" ? "good" : "warn")), el("td", { textContent: b.error || "" })))));
}

async function browse(prefix) {
  const bucket = name;
  output(`gs://${bucket}/${prefix}`, el("div", { className: "none", textContent: T("読み込み中…") }));
  const r = await api("/api/gcp/objects?" + new URLSearchParams({ bucket, prefix }));
  if (!r.ok) { output(`gs://${bucket}/${prefix}`, el("p", { className: "ng", textContent: r.error })); return; }
  const rows = [];
  if (prefix) {
    const up = prefix.replace(/[^/]+\/$/, "");
    rows.push(el("tr", {}, el("td", {}, el("a", { textContent: "../", onclick: () => browse(up) })), el("td"), el("td"), el("td")));
  }
  for (const p of r.prefixes) rows.push(el("tr", {}, el("td", {}, el("a", { textContent: p.slice(prefix.length), onclick: () => browse(p) })), el("td"), el("td"), el("td")));
  for (const o of r.items) {
    rows.push(el("tr", {}, el("td", { textContent: o.name.slice(prefix.length) }), el("td", { className: "num", textContent: bytes(o.size) }),
      el("td", { textContent: o.type || "" }), el("td", { textContent: fmtTime(o.updated) })));
  }
  output(`gs://${bucket}/${prefix}`, el("div", {}, table([T("名前"), T("大きさ"), T("種類"), T("更新")], rows),
    r.truncated ? el("p", { className: "muted", textContent: T("300 件を超えるため、先頭だけを表示しています") }) : null));
}

const VERB = { start: T("起動"), stop: T("停止"), reset: T("強制再起動（リセット）"), restart: T("再起動") };
function action(kind, act, zone = "") {
  const input = el("input", { type: "text", placeholder: name, autocomplete: "off" });
  const msg = el("p", { className: "ng" });
  const ok = el("button", { textContent: T("{0}する", VERB[act]), className: "danger", disabled: true, value: "" });
  input.addEventListener("input", () => { ok.disabled = input.value !== name; });
  ok.addEventListener("click", async (e) => {
    e.preventDefault();
    ok.disabled = true;
    const r = await api("/api/gcp/action", { method: "POST", body: { project, kind, action: act, name, zone, confirm: input.value } });
    if (!r.ok) { msg.textContent = r.error; ok.disabled = false; return; }
    closeDialog();
    alert(T("受け付けました（{0}）。反映まで数十秒〜数分かかります。", r.status || T("処理中")));
    await loadInv(project, true);
    go(gcpHash(project, gkind_code(), name));
  });
  const what = kind === "vm" ? "VM" : T("Cloud SQL インスタンス");
  showDialog(T("{0}「{1}」を{2}します", what, name, VERB[act]), el("div", {},
    el("p", { textContent: T("プロジェクト {0} の {1}「{2}」を{3}します。", project, what, name, VERB[act]) +
      (act === "start" ? T("起動すると課金が始まります。") : T("使っている人やサービスがあれば、止まります。")) }),
    el("p", { textContent: T("確認のため、名前をそのまま入力してください:") }), input, msg),
  [el("button", { textContent: T("やめる"), value: "cancel" }), ok]);
  input.focus();
}

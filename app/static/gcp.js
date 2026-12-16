// Google Cloud の画面: ログイン状態、プロジェクトの資源（VM・Cloud Run・Cloud SQL・Storage）、ログ、起動・停止。
import { $, api, bytes, el, fmtTime, helpBox, showDialog, closeDialog, tag } from "./util.js";
import { go } from "./state.js";

let st = null;
let project = "";
let projects = null;
let inv = null;

export async function show(parts, q) {
  project = parts[0] || localStorage.getItem("lv-gcp-project") || "";
  const box = $("#gcp");
  box.textContent = "";
  box.append(el("div", { className: "none", textContent: "読み込み中…" }));
  const s = await api("/api/gcp/status");
  st = s.ok ? s : { signed_in: false, error: s.error };
  box.textContent = "";
  if (q.get("login_error")) box.append(el("p", { className: "ng", textContent: `ログインに失敗しました（HTTP ${q.get("login_error")}）。サーバーのログに詳細があります。` }));
  box.append(header());
  if (!st.signed_in) { box.append(signIn()); return; }
  if (!projects) {
    const p = await api("/api/gcp/projects");
    if (!p.ok) { box.append(el("p", { className: "ng", textContent: p.error })); return; }
    projects = p.projects;
  }
  box.append(projectPicker());
  if (!projects.length) { box.append(el("p", { className: "muted", textContent: "このアカウントで見られるプロジェクトがありません。" })); return; }
  if (!projects.some((p) => p.id === project)) project = projects[0].id;
  localStorage.setItem("lv-gcp-project", project);
  const body = el("div", {}, el("div", { className: "none", textContent: "資源を読み込み中…（API ごとに数秒）" }));
  box.append(body);
  const r = await api("/api/gcp/inventory?" + new URLSearchParams({ project }));
  body.textContent = "";
  if (!r.ok) { body.append(el("p", { className: "ng", textContent: r.error })); return; }
  inv = r;
  renderInventory(body);
}
export function hide() {}

function header() {
  const h = el("div", { className: "top" }, el("h2", { textContent: "Google Cloud" }));
  if (st.signed_in) {
    h.append(el("span", { className: "muted", textContent: `${st.email || "ログイン済み"}（${st.source === "adc" ? "gcloud の ADC" : "画面からのログイン"}）` }));
    if (st.readonly) h.append(tag("読み取り専用", "info"));
    if (st.source === "oauth") {
      const b = el("button", { textContent: "ログアウト" });
      b.addEventListener("click", async () => { await api("/api/gcp/logout", { method: "POST" }); projects = null; go("#gcp"); });
      h.append(b);
    }
  }
  return h;
}

function signIn() {
  const d = el("div", { className: "signin" });
  if (st.error) d.append(el("p", { className: "ng", textContent: st.error }));
  if (st.oauth_available) {
    d.append(el("a", { className: "btn primary", href: "/api/gcp/login", textContent: "Google でログイン" }),
      el("p", { className: "muted", textContent: "Google のログイン画面に移ります。許可すると、このビューアがあなたの権限で資源を一覧できるようになります（トークンはこの機械の data/gcp/ にだけ保存）。" }));
  }
  d.append(helpBox("ログインの方法", [
    "方法 1（かんたん）: ターミナルで python3 hostctl.py gcp login を実行し、ブラウザで Google にログインします。gcloud CLI が必要です。",
    "方法 2: Google Cloud コンソールで OAuth クライアント（種類「デスクトップ アプリ」）を作り、.env の LV_GCP_CLIENT_ID と LV_GCP_CLIENT_SECRET に書いて再起動すると、ここに「Google でログイン」が出ます。",
    "どちらも、あなたのアカウントの権限で動きます。見えるのは、あなたが閲覧できるプロジェクトと資源だけです。",
  ]));
  return d;
}

function projectPicker() {
  const sel = el("select", {}, ...projects.map((p) => el("option", { value: p.id, textContent: p.name && p.name !== p.id ? `${p.name}（${p.id}）` : p.id, selected: p.id === project })));
  sel.addEventListener("change", () => go(`#gcp/${encodeURIComponent(sel.value)}`));
  return el("div", { className: "row" }, el("label", {}, "プロジェクト ", sel));
}

function section(title, key, build) {
  const s = el("section", { className: "gsec" }, el("h3", { className: "sec", textContent: title }));
  const err = inv.errors[key];
  if (err) {
    s.append(el("p", { className: err.disabled ? "muted" : "ng", textContent: err.error +
      (err.disabled ? `（コンソールの「API とサービス」で有効にすると表示されます）` : "") }));
  } else if (!inv[key] || !inv[key].length) {
    s.append(el("p", { className: "muted", textContent: "ありません" }));
  } else s.append(build(inv[key]));
  return s;
}

function table(head, rows) {
  return el("table", { className: "tbl" }, el("tr", {}, ...head.map((h) => el("th", { textContent: h }))), ...rows);
}

function btn(text, fn, cls = "") {
  const b = el("button", { className: `sm ${cls}`, textContent: text });
  b.addEventListener("click", fn);
  return b;
}

function renderInventory(body) {
  const SEVN = { high: ["要対応", "bad"], mid: ["要確認", "warn"], low: ["参考", "info"] };
  if (inv.findings.length) {
    body.append(el("h3", { className: "sec", textContent: `指摘（${inv.findings.length}）` }),
      ...inv.findings.map((f) => el("div", { className: `fd ${f.sev}` }, el("div", { className: "fd-h" },
        tag(...SEVN[f.sev]), el("span", { className: "fd-t", textContent: f.title }), el("span", { className: "fd-where", textContent: f.target })))));
  }
  const ro = st.readonly;
  body.append(section("Compute Engine（VM）", "vms", (rows) => table(["名前", "ゾーン", "状態", "種類", "外部 IP", "内部 IP", ""],
    rows.map((v) => el("tr", {}, el("td", { textContent: v.name }), el("td", { textContent: v.zone }),
      el("td", {}, tag(v.status, v.status === "RUNNING" ? "good" : v.status === "TERMINATED" ? "" : "warn")),
      el("td", { textContent: v.machine + (v.preemptible ? "（Spot）" : "") }), el("td", { textContent: v.external_ip.join(", ") || "-" }),
      el("td", { textContent: v.internal_ip.join(", ") }),
      el("td", { className: "acts" }, btn("ログ", () => openLogs("vm", v.name, v.id)), btn("シリアル出力", () => openSerial(v)),
        ...(ro ? [] : v.status === "RUNNING" ? [btn("停止", () => action("vm", "stop", v.name, v.zone), "danger"), btn("リセット", () => action("vm", "reset", v.name, v.zone), "danger")]
          : v.status === "TERMINATED" ? [btn("起動", () => action("vm", "start", v.name, v.zone))] : [])))))));

  body.append(section("Cloud Run", "run", (rows) => table(["サービス", "リージョン", "状態", "URL", "公開", "イメージ", "更新", ""],
    rows.map((s) => el("tr", {}, el("td", { textContent: s.name }), el("td", { textContent: s.region }),
      el("td", {}, tag(s.ready === "CONDITION_SUCCEEDED" ? "正常" : (s.ready || "-"), s.ready === "CONDITION_SUCCEEDED" ? "good" : "warn")),
      el("td", {}, s.url ? el("a", { href: s.url, target: "_blank", rel: "noopener noreferrer", textContent: s.url.replace(/^https:\/\//, "") }) : "-"),
      el("td", {}, s.public == null ? "-" : tag(s.public ? "認証なし" : "認証あり", s.public ? "warn" : "good")),
      el("td", { className: "clip", textContent: (s.image || "").split("/").pop(), title: s.image || "" }),
      el("td", { textContent: fmtTime(s.updated) }),
      el("td", { className: "acts" }, btn("ログ", () => openLogs("run", s.name)), btn("エラーだけ", () => openLogs("run", s.name, "", "ERROR"))))))));

  body.append(section("Cloud SQL", "sql", (rows) => table(["インスタンス", "リージョン", "種類", "状態", "公開 IP", "接続を許可", "バックアップ", ""],
    rows.map((s) => {
      const running = s.state === "RUNNABLE" && s.activation === "ALWAYS";
      return el("tr", {}, el("td", { textContent: s.name }), el("td", { textContent: s.region }), el("td", { textContent: `${s.version}・${s.tier}` }),
        el("td", {}, tag(running ? "稼働" : s.activation === "NEVER" ? "停止" : s.state, running ? "good" : "")),
        el("td", { textContent: s.public_ip.join(", ") || "-" }),
        el("td", {}, s.open_to_world ? tag("0.0.0.0/0", "bad") : s.authorized_networks.join(", ") || "-"),
        el("td", {}, tag(s.backups ? "自動" : "なし", s.backups ? "good" : "warn")),
        el("td", { className: "acts" }, btn("ログ", () => openLogs("sql", s.name)), btn("バックアップ", () => openBackups(s.name)),
          ...(ro ? [] : running ? [btn("停止", () => action("sql", "stop", s.name), "danger"), btn("再起動", () => action("sql", "restart", s.name), "danger")]
            : [btn("起動", () => action("sql", "start", s.name))])));
    }))));

  body.append(section("Cloud Storage", "buckets", (rows) => table(["バケット", "場所", "クラス", "公開", "公開の防止", "均一なアクセス", ""],
    rows.map((b) => el("tr", {}, el("td", { textContent: b.name }), el("td", { textContent: b.location }), el("td", { textContent: b.class }),
      el("td", {}, b.public == null ? "-" : tag(b.public ? "誰でも読める" : "非公開", b.public ? "bad" : "good")),
      el("td", { textContent: b.prevention === "enforced" ? "強制" : "継承" }), el("td", { textContent: b.uniform ? "有効" : "無効" }),
      el("td", { className: "acts" }, btn("中を見る", () => browse(b.name, ""))))))));

  body.append(el("div", { id: "gcp-out" }));
  const audit = el("details", {}, el("summary", { className: "sec", textContent: "このビューアから行った操作の記録" }));
  audit.addEventListener("toggle", async () => {
    if (!audit.open || audit.dataset.loaded) return;
    audit.dataset.loaded = "1";
    const a = await api("/api/gcp/audit");
    audit.append(a.ok && a.entries.length ? table(["日時", "プロジェクト", "対象", "操作", "結果"], a.entries.map((e) => el("tr", {},
      el("td", { textContent: fmtTime(e.at) }), el("td", { textContent: e.project }), el("td", { textContent: `${e.kind}/${e.name}` }),
      el("td", { textContent: e.action }), el("td", {}, tag(e.ok ? "受付" : "失敗", e.ok ? "good" : "bad", e.error || e.operation || "")))))
      : el("p", { className: "muted", textContent: a.ok ? "まだありません" : a.error }));
  });
  body.append(audit, helpBox("この画面について", [
    "一覧はログインしたアカウントの権限で、各 API から読み取ります。API が無効なプロジェクトでは、その欄にそう表示します。",
    "起動・停止・再起動は、資源の名前を入力して確かめてから実行し、data/gcp/audit.jsonl に記録します。課金や利用者への影響に注意してください。",
    "Cloud SQL の停止・起動は「起動ポリシー」（activationPolicy）の変更です。停止中は接続できませんが、ストレージの料金はかかります。",
  ]));
}

function output(title, content) {
  const box = $("#gcp-out");
  box.textContent = "";
  box.append(el("div", { className: "vz-card" }, el("div", { className: "top" }, el("b", { textContent: title }), btn("閉じる", () => { box.textContent = ""; })), content));
  box.scrollIntoView({ behavior: "smooth", block: "start" });
}

function logBox(lines) {
  const pre = el("div", { className: "logbox" });
  if (!lines.length) pre.append(el("div", { className: "empty", textContent: "この期間のログはありません" }));
  for (const l of lines) pre.append(el("div", { className: /\b(ERROR|CRITICAL|ALERT|EMERGENCY)\b/.test(l) ? "l e" : /\bWARNING\b/.test(l) ? "l w" : "l", textContent: l }));
  return pre;
}

async function openLogs(kind, name, id = "", severity = "") {
  output(`${name} のログ（直近 24 時間・Cloud Logging）`, el("div", { className: "none", textContent: "読み込み中…" }));
  const r = await api("/api/gcp/logs?" + new URLSearchParams({ project, kind, name, id, severity, hours: 24 }));
  output(`${name} のログ（直近 24 時間${severity ? "・" + severity + " 以上" : ""}・${r.ok ? r.lines.length : 0} 件）`,
    r.ok ? logBox(r.lines) : el("p", { className: "ng", textContent: r.error }));
}

async function openSerial(v) {
  output(`${v.name} のシリアル出力`, el("div", { className: "none", textContent: "読み込み中…" }));
  const r = await api("/api/gcp/serial?" + new URLSearchParams({ project, zone: v.zone, name: v.name }));
  output(`${v.name} のシリアル出力（起動時のメッセージなど・最後の 2000 行）`, r.ok ? logBox(r.lines) : el("p", { className: "ng", textContent: r.error }));
}

async function openBackups(name) {
  const r = await api("/api/gcp/backups?" + new URLSearchParams({ project, name }));
  output(`${name} のバックアップ（最新 20 件）`, !r.ok ? el("p", { className: "ng", textContent: r.error }) :
    table(["開始", "終了", "種類", "状態", "エラー"], r.backups.map((b) => el("tr", {}, el("td", { textContent: fmtTime(b.start) }),
      el("td", { textContent: fmtTime(b.end) }), el("td", { textContent: b.type }),
      el("td", {}, tag(b.status, b.status === "SUCCESSFUL" ? "good" : "warn")), el("td", { textContent: b.error || "" })))));
}

async function browse(bucket, prefix) {
  const r = await api("/api/gcp/objects?" + new URLSearchParams({ bucket, prefix }));
  if (!r.ok) { output(`gs://${bucket}/${prefix}`, el("p", { className: "ng", textContent: r.error })); return; }
  const rows = [];
  if (prefix) {
    const up = prefix.replace(/[^/]+\/$/, "");
    rows.push(el("tr", {}, el("td", {}, el("a", { textContent: "../", onclick: () => browse(bucket, up) })), el("td"), el("td"), el("td")));
  }
  for (const p of r.prefixes) rows.push(el("tr", {}, el("td", {}, el("a", { textContent: p.slice(prefix.length), onclick: () => browse(bucket, p) })), el("td"), el("td"), el("td")));
  for (const o of r.items) {
    rows.push(el("tr", {}, el("td", { textContent: o.name.slice(prefix.length) }), el("td", { className: "num", textContent: bytes(o.size) }),
      el("td", { textContent: o.type || "" }), el("td", { textContent: fmtTime(o.updated) })));
  }
  output(`gs://${bucket}/${prefix}`, el("div", {}, table(["名前", "大きさ", "種類", "更新"], rows),
    r.truncated ? el("p", { className: "muted", textContent: "300 件を超えるため、先頭だけを表示しています" }) : null));
}

const VERB = { start: "起動", stop: "停止", reset: "強制再起動（リセット）", restart: "再起動" };
function action(kind, act, name, zone = "") {
  const input = el("input", { type: "text", placeholder: name, autocomplete: "off" });
  const msg = el("p", { className: "ng" });
  const ok = el("button", { textContent: `${VERB[act]}する`, className: "danger", disabled: true, value: "" });
  input.addEventListener("input", () => { ok.disabled = input.value !== name; });
  ok.addEventListener("click", async (e) => {
    e.preventDefault();
    ok.disabled = true;
    const r = await api("/api/gcp/action", { method: "POST", body: { project, kind, action: act, name, zone, confirm: input.value } });
    if (!r.ok) { msg.textContent = r.error; ok.disabled = false; return; }
    closeDialog();
    alert(`受け付けました（${r.status || "処理中"}）。反映まで数十秒〜数分かかります。`);
    go(`#gcp/${encodeURIComponent(project)}`);
  });
  const what = kind === "vm" ? "VM" : "Cloud SQL インスタンス";
  showDialog(`${what}「${name}」を${VERB[act]}します`, el("div", {},
    el("p", { textContent: `プロジェクト ${project} の ${what}「${name}」を${VERB[act]}します。` +
      (act === "start" ? "起動すると課金が始まります。" : "使っている人やサービスがあれば、止まります。") }),
    el("p", { textContent: "確認のため、名前をそのまま入力してください:" }), input, msg),
  [el("button", { textContent: "やめる", value: "cancel" }), ok]);
  input.focus();
}

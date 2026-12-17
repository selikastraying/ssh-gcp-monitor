// Google Cloud の画面: 接続の状況（ログイン・権限・見えるプロジェクト）。資源は左の一覧のプロジェクトから開く。
import { T } from "./i18n.js";
import { $, api, el, fmtTime, helpBox, tag } from "./util.js";
import { G, go, loadGcp } from "./state.js";

let st = null;

export async function show(parts, q) {
  const box = $("#gcp");
  box.textContent = "";
  box.append(el("div", { className: "none", textContent: T("読み込み中…") }));
  await loadGcp(true);
  window.dispatchEvent(new Event("lv-gcp"));   // 左の一覧のプロジェクトを作り直す
  st = G.status;
  box.textContent = "";
  if (q.get("login_error")) box.append(el("p", { className: "ng", textContent: T("ログインに失敗しました（HTTP {0}）。サーバーのログに詳細があります。", q.get("login_error")) }));
  box.append(el("div", { className: "top" }, el("h2", { textContent: "Google Cloud" }),
    tag(st.signed_in ? T("接続済み") : T("未接続"), st.signed_in ? "good" : "")));
  if (!st.signed_in) { box.append(signIn()); return; }
  box.append(status());
  box.append(audit(), helpBox(T("この画面について"), [
    T("資源は左の一覧のプロジェクトを開くと、種類ごとに表示されます。"),
    T("一覧はログインしたアカウントの権限で読み取ります。"),
    T("起動・停止は名前を入力して確かめてから実行し、記録を残します。課金と利用者への影響に注意してください。"),
    T("Cloud SQL を止めても、ストレージの料金はかかります。"),
  ]));
}
export function hide() {}

function status() {
  const rows = [
    [T("アカウント"), st.email || T("ログイン済み")],
    [T("ログインの方法"), st.source === "adc" ? T("gcloud の ADC") : T("画面からのログイン")],
    [T("操作"), st.readonly ? tag(T("読み取り専用"), "info") : tag(T("起動・停止もできる"), "warn")],
    [T("見えるプロジェクト"), G.projectsError ? el("span", { className: "ng", textContent: G.projectsError })
      : T("{0} 個（左の一覧に表示）", (G.projects || []).length)],
  ];
  const t = el("table", { className: "tbl kv" }, ...rows.map(([k, v]) => el("tr", {}, el("th", { textContent: k }), el("td", {}, v))));
  const acts = el("div", { className: "row" });
  const re = el("button", { textContent: T("再読み込み") });
  re.addEventListener("click", () => go("#gcp"));
  acts.append(re);
  if (st.source === "oauth") {
    const b = el("button", { textContent: T("ログアウト") });
    b.addEventListener("click", async () => { await api("/api/gcp/logout", { method: "POST" }); go("#gcp"); });
    acts.append(b);
  }
  return el("div", {}, t, acts);
}

function audit() {
  const d = el("details", {}, el("summary", { className: "sec", textContent: T("このビューアから行った操作の記録") }));
  d.addEventListener("toggle", async () => {
    if (!d.open || d.dataset.loaded) return;
    d.dataset.loaded = "1";
    const a = await api("/api/gcp/audit");
    d.append(a.ok && a.entries.length ? el("table", { className: "tbl" },
      el("tr", {}, ...[T("日時"), T("プロジェクト"), T("対象"), T("操作"), T("結果")].map((h) => el("th", { textContent: h }))),
      ...a.entries.map((e) => el("tr", {},
        el("td", { textContent: fmtTime(e.at) }), el("td", { textContent: e.project }), el("td", { textContent: `${e.kind}/${e.name}` }),
        el("td", { textContent: e.action }), el("td", {}, tag(e.ok ? T("受付") : T("失敗"), e.ok ? "good" : "bad", e.error || e.operation || "")))))
      : el("p", { className: "muted", textContent: a.ok ? T("まだありません") : a.error }));
  });
  return d;
}

function signIn() {
  const d = el("div", { className: "signin" });
  if (st.error) d.append(el("p", { className: "ng", textContent: st.error }));
  if (st.oauth_available) {
    d.append(el("a", { className: "btn primary", href: "/api/gcp/login", textContent: T("Google でログイン") }),
      el("p", { className: "muted", textContent: T("あなたの権限で資源を一覧します（トークンはこの機械にだけ保存）。") }));
  }
  d.append(helpBox(T("ログインの方法"), [
    T("ターミナルで python3 hostctl.py gcp login を実行します（gcloud CLI が必要）。"),
    T("または OAuth クライアントを .env に設定すると、ここに「Google でログイン」が出ます（README を参照）。"),
    T("見えるのは、あなたが閲覧できるプロジェクトと資源だけです。"),
  ], { open: true }));
  return d;
}


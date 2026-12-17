// トップ（概要）: VM ごとのカード、資源の推移、公開ドメインの状態。
import { T } from "./i18n.js";
import { $, api, el, fmtTime, gb, helpBox, poller } from "./util.js";
import { lineChart } from "./charts.js";
import { go } from "./state.js";
import { domainTable } from "./health.js";

const pct = (v) => `${Math.round(v)}%`;
let visible = false;
const poll = poller(async () => {
  const st = await api("/api/metrics/status");
  if (st.ok && !st.running) { poll.stop(); if (visible) render(); }
});

export async function show() { visible = true; await render(); }
export function hide() { visible = false; }

async function render() {
  const j = await api("/api/overview");
  const box = $("#overview");
  box.textContent = "";
  if (!j.ok) { box.append(el("div", { className: "none", textContent: j.error })); return; }
  if (!j.hosts.length) {
    box.append(el("h2", { textContent: T("まだ VM が登録されていません") }),
      el("p", { textContent: T("python3 hostctl.py add <IP> --key <鍵のパス> --user <ユーザー> で追加します（README を参照）。") }));
    return;
  }
  const btn = el("button", { textContent: j.metrics.running ? T("計測中…") : T("今すぐ計測"), disabled: !!j.metrics.running,
    title: T("各 VM の CPU・メモリ・ディスクとコンテナごとの使用量を 1 回測ります（通常は 1 時間ごとに自動）") });
  btn.addEventListener("click", async () => {
    const r = await api("/api/metrics/run", { method: "POST" });
    if (!r.ok) { alert(r.error); return; }
    btn.disabled = true; btn.textContent = T("計測中…"); poll.start();
  });
  box.append(el("div", { className: "top" }, el("h2", { textContent: T("概要") }),
    el("span", { className: "muted", textContent: j.run_at ? T("健康診断: {0}", fmtTime(j.run_at)) : T("健康診断: まだ実行していません") }), btn,
    j.metrics.last_error ? el("span", { className: "ng", textContent: T("計測のエラー: {0}", j.metrics.last_error) }) : null));

  box.append(el("div", { className: "cards" }, ...j.hosts.map(card)));

  box.append(el("h3", { className: "sec", textContent: T("資源の推移（過去 7 日）") }));
  for (const h of j.hosts) {
    const d = el("details", { className: "hc-host" }, el("summary", { textContent: h.ip }));
    d.addEventListener("toggle", async () => {
      if (!d.open || d.dataset.loaded) return;
      d.dataset.loaded = "1";
      const m = await api("/api/metrics?" + new URLSearchParams({ host: h.id, days: 7 }));
      if (!m.ok) { d.append(el("p", { className: "ng", textContent: m.error })); return; }
      const pts = m.host || [];
      d.append(el("div", { className: "line-grid" },
        lineChart(pts.map((p) => [p[0], p[1]]), { title: T("CPU 使用率"), fmt: pct, max: 100 }),
        lineChart(pts.map((p) => [p[0], p[2]]), { title: T("メモリ使用率"), fmt: pct, max: 100 }),
        lineChart(pts.map((p) => [p[0], p[3]]), { title: T("swap 使用率"), fmt: pct, max: 100 }),
        lineChart(pts.map((p) => [p[0], p[4]]), { title: T("ディスク使用率"), fmt: pct, max: 100 })));
      const g = m.trends.growth || [];
      if (g.length) d.append(el("p", { className: "warnline", textContent: T("メモリが増え続けているコンテナ: ") + g.map((x) => T("{0}（+{1}）", x.container, gb(x.rise))).join("、") }));
      if (m.trends.disk) d.append(el("p", { className: "warnline", textContent: T("ディスクはこのままだと約 {0} 日で満杯になります", Math.round(m.trends.disk.days_left)) }));
    });
    box.append(d);
  }

  if (j.domains.length) box.append(el("h3", { className: "sec", textContent: T("公開ドメイン（健康診断の時点）") }), domainTable(j.domains));
  box.append(helpBox(T("この画面について"), [
    T("カードの数字は最新の健康診断、細い線は直近 2 日のメモリ使用率です。カードを押すと健康診断を開きます。"),
    T("通知: {0}", j.notify.enabled ? T("{0}（{1}の新しい指摘）", j.notify.kind, j.notify.min === "high" ? T("要対応") : T("要確認以上")) : T("未設定")),
    T("Ctrl+K（Mac は ⌘K）で、名前からコンテナへ移動できます。"),
  ]));
  if (j.notify.enabled) {
    const t = el("button", { textContent: T("通知のテストを送る") });
    t.addEventListener("click", async () => { const r = await api("/api/notify/test", { method: "POST" }); alert(r.ok ? T("送りました") : r.error); });
    box.append(t);
  }
}

function card(h) {
  const c = el("a", { className: "card link", href: "#health" });
  const head = el("h4", {}, h.ip);
  if (h.high) head.append(el("span", { className: "sev sev-high", textContent: T("要対応 {0}", h.high) }));
  if (h.mid) head.append(el("span", { className: "sev sev-mid", textContent: T("要確認 {0}", h.mid) }));
  if (h.new) head.append(el("span", { className: "newb", textContent: T("新規 {0}", h.new) }));
  c.append(head);
  if (h.error) { c.append(el("div", { className: "ng", textContent: h.error })); return c; }
  const kv = el("div", { className: "kv" });
  const line = (label, val, cls) => kv.append(`${label} `, el("b", { className: cls || "", textContent: val }), el("br"));
  if (h.disk && h.disk.size) {
    const dp = Math.round(h.disk.used * 100 / h.disk.size);
    line(T("ディスク"), `${dp}%`, dp >= 90 ? "bad" : dp >= 80 ? "warn" : "");
  }
  if (h.mem && h.mem.total) {
    line(T("メモリ空き"), `${gb(h.mem.avail)} / ${gb(h.mem.total)}`, h.mem.avail / h.mem.total < 0.1 ? "bad" : "");
    if (h.mem.swap_total) {
      const sp = Math.round(h.mem.swap_used * 100 / h.mem.swap_total);
      line("swap", `${sp}%`, sp >= 80 ? "warn" : "");
    }
  }
  if (h.containers) line(T("コンテナ"), T("稼働 {0} / 全 {1}", h.running, h.containers));
  c.append(kv);
  if (h.spark && h.spark.length > 1) c.append(el("div", { className: "spark", title: T("メモリ使用率（直近 2 日）") }, lineChart(h.spark.map((p) => [p[0], p[2]]), { mini: true, max: 100 })));
  for (const t of h.top) c.append(el("div", { className: "card-top", textContent: T("・{0}", t) }));
  c.addEventListener("click", (e) => { e.preventDefault(); go("#health"); });
  return c;
}

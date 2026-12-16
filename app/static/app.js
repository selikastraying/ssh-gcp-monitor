// 入口: 左の一覧、画面の切り替え（URL の #）、再調査、テーマ、Ctrl+K の移動。
import { $, $$, api, el, fmtTime, showDialog } from "./util.js";
import { S, go, hostIp, loadHosts, parseHash, targetHash } from "./state.js";
import * as overview from "./overview.js";
import * as health from "./health.js";
import * as usage from "./usage.js";
import * as gcp from "./gcp.js";
import * as target from "./target.js";

const ROLE = { app: "APP", db: "DB", proxy: "PROXY", host: "SVC", file: "FILE" };
const VIEWS = { overview, health, usage, gcp, t: target };
let active = null;

function route() {
  const { view, parts, q } = parseHash();
  const name = VIEWS[view] ? view : "overview";
  if (active && active !== VIEWS[name]) active.hide();
  active = VIEWS[name];
  for (const v of $$(".view")) v.classList.toggle("on", v.id === `view-${name === "t" ? "target" : name}`);
  for (const a of $$("#nav a")) a.classList.toggle("on", a.dataset.view === name);
  active.show(parts, q);
  renderTree();
}

// ---------------------------------------------------------------- 左の一覧
function renderTree() {
  const q = $("#q").value.trim().toLowerCase();
  const cur = target.current();
  const onTarget = parseHash().view === "t";
  const tree = $("#tree");
  tree.textContent = "";
  for (const h of S.hosts) {
    const count = h.groups.reduce((n, g) => n + g.items.length, 0);
    const det = el("details", { className: "host", open: true },
      el("summary", {}, el("span", { textContent: h.host }),
        el("span", { className: "hmeta", textContent: `${count} 件`, title: `調査: ${fmtTime(h.discovered_at)}` })));
    if (h.error) det.append(el("div", { className: "err", textContent: h.error }));
    let shown = 0;
    for (const g of h.groups) {
      const items = g.items.filter((it) => !q ||
        `${h.host} ${h.label} ${g.name} ${g.title || ""} ${it.label} ${it.image || ""}`.toLowerCase().includes(q));
      if (!items.length) continue;
      const gd = el("div", { className: "group" }, g.title
        ? el("div", { className: "gname", title: `compose: ${g.project}` }, el("span", { className: "gtitle", textContent: g.title }), el("span", { className: "gproj", textContent: g.project }))
        : el("div", { className: "gname", textContent: g.name }));
      for (const it of items) {
        const row = el("a", { className: "item", href: targetHash(h.id, it.kind, it.target, onTarget && cur && (it.kind === "docker" || ["log", "doc"].includes(cur.tab)) ? cur.tab : "log") },
          el("span", { className: `badge b-${it.role}`, textContent: ROLE[it.role] }), el("span", { className: "iname", textContent: it.label }),
          it.restart_count ? el("span", { className: "rc", textContent: `↻${it.restart_count}` }) : null);
        row.title = [it.image, (it.ports || []).join("  "), it.started_at ? `起動: ${fmtTime(it.started_at)}` : "",
          it.restart_count ? `再起動回数: ${it.restart_count}` : ""].filter(Boolean).join("\n");
        if (onTarget && cur && cur.hid === h.id && cur.kind === it.kind && cur.target === it.target) row.classList.add("sel");
        gd.append(row);
        shown++;
      }
      det.append(gd);
    }
    if (q && !shown && !h.error) continue;
    tree.append(det);
  }
}

async function rediscover() {
  const btn = $("#rediscover");
  btn.disabled = true;
  showDialog("再調査中…", el("p", { textContent: "登録済みの VM に読み取り専用の調査を実行しています（1 台 5〜15 秒）。" }));
  const j = await api("/api/discover?host=all", { method: "POST" });
  btn.disabled = false;
  if (!j.ok) { showDialog("再調査できませんでした", el("p", { className: "ng", textContent: j.error })); return; }
  const frag = document.createDocumentFragment();
  for (const r of j.results) {
    if (!r.ok) { frag.append(el("h3", { className: "ng", textContent: `✕ ${hostIp(r.host)}` }), el("p", { className: "ng", textContent: r.error })); continue; }
    frag.append(el("h3", { className: "ok", textContent: `✓ ${hostIp(r.host)}：コンテナ ${r.containers} 個（${r.seconds} 秒）` }));
    const ul = el("ul");
    if (!r.changes.length) ul.append(el("li", { textContent: `前回（${fmtTime(r.previous_at)}）から変化なし` }));
    for (const c of r.changes) ul.append(el("li", { textContent: c }));
    for (const e of r.remote_errors || []) ul.append(el("li", { className: "ng", textContent: `調査中のエラー: ${e}` }));
    frag.append(ul);
  }
  showDialog("再調査の結果", frag);
  await loadHosts();
  renderTree();
}

// ---------------------------------------------------------------- Ctrl+K で移動
function paletteItems() {
  const items = [["🏠 概要", "#overview"], ["🩺 健康診断", "#health"], ["📊 利用状況", "#usage"], ["☁️ Google Cloud", "#gcp"]];
  for (const h of S.hosts) for (const g of h.groups) for (const it of g.items) {
    items.push([`${it.label}　${h.host}${g.title ? " · " + g.title : ""}`, targetHash(h.id, it.kind, it.target, "log")]);
  }
  return items;
}

function openPalette() {
  const d = $("#palette"), input = $("#pal-q"), list = $("#pal-list");
  const all = paletteItems();
  let sel = 0, shown = [];
  const draw = () => {
    const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
    shown = all.filter(([t]) => words.every((w) => t.toLowerCase().includes(w))).slice(0, 30);
    sel = Math.min(sel, Math.max(0, shown.length - 1));
    list.textContent = "";
    shown.forEach(([t, href], i) => {
      const a = el("a", { href, className: i === sel ? "on" : "", textContent: t });
      a.addEventListener("click", () => d.close());
      list.append(a);
    });
  };
  input.value = "";
  input.oninput = () => { sel = 0; draw(); };
  input.onkeydown = (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      sel = (sel + (e.key === "ArrowDown" ? 1 : -1) + shown.length) % Math.max(1, shown.length);
      draw();
    }
    if (e.key === "Enter" && shown[sel]) { e.preventDefault(); d.close(); go(shown[sel][1]); }
  };
  draw();
  d.showModal();
  input.focus();
}

// ---------------------------------------------------------------- テーマ
function renderThemeBtn() {
  $("#theme-btn").textContent = document.documentElement.dataset.theme === "dark" ? "☀️ ライト" : "🌙 ダーク";
}
$("#theme-btn").addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("lv-theme", next);
  renderThemeBtn();
});

$("#q").addEventListener("input", renderTree);
$("#rediscover").addEventListener("click", rediscover);
$("#palette").addEventListener("click", (e) => { if (e.target.id === "palette") $("#palette").close(); });
document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openPalette(); }
});
window.addEventListener("hashchange", route);
target.bindLogControls();
renderThemeBtn();
await loadHosts();
route();
health.load();

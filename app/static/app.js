// 入口: 左の一覧、画面の切り替え（URL の #）、再調査、テーマ、Ctrl+K の移動。
import { LANGS, T, lang, setLang, translateDom } from "./i18n.js";
import { $, $$, api, el, fmtTime, showDialog } from "./util.js";
import { G, GKINDS, S, gcpHash, go, hostIp, loadGcp, loadHosts, loadInv, parseHash, targetHash } from "./state.js";
import * as overview from "./overview.js";
import * as health from "./health.js";
import * as usage from "./usage.js";
import * as gcp from "./gcp.js";
import { gStatus } from "./gres.js";
import * as target from "./target.js";

const ROLE = { app: "APP", db: "DB", proxy: "PROXY", host: "SVC", file: "FILE" };
// 札の意味（凡例の代わりに title で出す）
const ROLE_TIP = { app: T("アプリのコンテナ"), db: T("データベースのコンテナ"), proxy: T("リバースプロキシ"), host: T("ホストのサービス（systemd）"), file: T("ログファイル") };
const VIEWS = { overview, health, usage, gcp, t: target };
let active = null;

function route() {
  const { view, parts, q } = parseHash();
  if (view === "g" && parts.length >= 3) {   // 以前の URL（#g/<プロジェクト>/<一覧のキー>/<名前>）
    const k = GKINDS.find((x) => x[0] === parts[1]);
    if (k) { location.replace(gcpHash(parts[0], k[1], parts[2])); return; }
  }
  const name = VIEWS[view] ? view : "overview";
  if (active && active !== VIEWS[name]) active.hide();
  active = VIEWS[name];
  for (const v of $$(".view")) v.classList.toggle("on", v.id === `view-${name === "t" ? "target" : name}`);
  for (const a of $$("#nav a")) a.classList.toggle("on", a.dataset.view === name);
  active.show(parts, q);
  renderTree();
}

// ---------------------------------------------------------------- 左の一覧
// VM と Google Cloud のプロジェクトを同じ階層に並べる。どれも既定で閉じ、利用者が開いたものだけを覚える
const OPEN_KEY = "lv-tree-open";
const opened = new Set(JSON.parse(localStorage.getItem(OPEN_KEY) || "[]"));
function node(key, forceOpen, summary, onOpen) {
  const det = el("details", { className: "host", open: forceOpen || opened.has(key) }, summary);
  summary.addEventListener("click", () => {
    const willOpen = !det.open;
    if (willOpen) opened.add(key); else opened.delete(key);
    localStorage.setItem(OPEN_KEY, JSON.stringify([...opened]));
    if (willOpen && onOpen) onOpen();
  });
  return det;
}

function renderTree() {
  const q = $("#q").value.trim().toLowerCase();
  const cur = target.current();
  const { view, parts } = parseHash();
  const onTarget = view === "t";
  const tree = $("#tree");
  tree.textContent = "";
  for (const h of S.hosts) {
    const count = h.groups.reduce((n, g) => n + g.items.length, 0);
    const hasSel = onTarget && cur && cur.hid === h.id;
    const det = node(`h:${h.id}`, !!q || hasSel,
      el("summary", {}, el("span", { textContent: h.host }),
        el("span", { className: "hmeta", textContent: T("{0} 件", count), title: T("調査: {0}", fmtTime(h.discovered_at)) })));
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
          el("span", { className: `badge b-${it.role}`, textContent: ROLE[it.role], title: ROLE_TIP[it.role] || "" }), el("span", { className: "iname", textContent: it.label }),
          it.restart_count ? el("span", { className: "rc", textContent: `↻${it.restart_count}`, title: T("再起動回数: {0}", it.restart_count) }) : null);
        row.title = [it.image, (it.ports || []).join("  "), it.started_at ? T("起動: {0}", fmtTime(it.started_at)) : "",
          it.restart_count ? T("再起動回数: {0}", it.restart_count) : ""].filter(Boolean).join("\n");
        if (onTarget && cur && cur.hid === h.id && cur.kind === it.kind && cur.target === it.target) row.classList.add("sel");
        gd.append(row);
        shown++;
      }
      det.append(gd);
    }
    if (q && !shown && !h.error) continue;
    tree.append(det);
  }
  if (G.status && G.status.signed_in) for (const p of G.projects || []) gcpNode(tree, p, q, onTarget && cur && cur.hid === `gcp:${p.id}` ? cur : null);
}

// Google Cloud のプロジェクト 1 つ（資源は開いたときに読む）
function gcpNode(tree, p, q, sel) {
  const inv = G.inv[p.id];
  const count = inv && inv.ok ? GKINDS.reduce((n, [k]) => n + (inv[k] || []).length, 0) : null;
  const hasSel = !!sel;
  const label = p.name && p.name !== p.id ? p.name : p.id;
  const det = node(`p:${p.id}`, (!!q && !!inv) || hasSel,
    el("summary", { title: p.id }, el("span", { textContent: `☁ ${label}` }),
      el("span", { className: "hmeta", textContent: count == null ? "GCP" : T("{0} 件", count) })),
    () => { if (!inv) loadInv(p.id).then(renderTree); });
  if (!inv) {
    if (q && !`${p.id} ${label}`.toLowerCase().includes(q)) return;
    det.append(el("div", { className: "gname", textContent: G.loading[p.id] ? T("読み込み中…") : T("開くと資源を読み込みます") }));
    if (det.open || hasSel) loadInv(p.id).then(renderTree);   // 同じプロジェクトの読み込みは 1 回にまとまる
    tree.append(det);
    return;
  }
  if (!inv.ok) det.append(el("div", { className: "err", textContent: inv.error }));
  let shown = 0;
  for (const [k, kind, title, badge] of GKINDS) {
    const err = inv.ok && inv.errors[k];
    const items = (inv[k] || []).filter((r) => !q || `${p.id} ${label} ${title} ${r.name}`.toLowerCase().includes(q));
    if (!items.length && (q || !err)) continue;
    const gd = el("div", { className: "group" }, el("div", { className: "gname", textContent: title }));
    if (err) gd.append(el("div", { className: "gerr", textContent: err.disabled ? T("API が無効です") : T("読めません（権限なし）"), title: err.error }));
    for (const r of items) {
      const s = gStatus(k, r);
      const row = el("a", { className: "item" + (s && !s[1] ? " stopped" : ""), href: gcpHash(p.id, kind, r.name), title: s ? s[0] : "" },
        el("span", { className: `badge b-g${k}`, textContent: badge }), el("span", { className: "iname", textContent: r.name }));
      if (hasSel && sel.kind === kind && sel.target === r.name) row.classList.add("sel");
      gd.append(row);
      shown++;
    }
    det.append(gd);
  }
  if (q && !shown) return;
  tree.append(det);
}

async function rediscover() {
  const btn = $("#rediscover");
  btn.disabled = true;
  showDialog(T("再調査中…"), el("p", { textContent: T("登録済みの VM に読み取り専用の調査を実行しています（1 台 5〜15 秒）。") }));
  const j = await api("/api/discover?host=all", { method: "POST" });
  btn.disabled = false;
  if (!j.ok) { showDialog(T("再調査できませんでした"), el("p", { className: "ng", textContent: j.error })); return; }
  const frag = document.createDocumentFragment();
  for (const r of j.results) {
    if (!r.ok) { frag.append(el("h3", { className: "ng", textContent: `✕ ${hostIp(r.host)}` }), el("p", { className: "ng", textContent: r.error })); continue; }
    frag.append(el("h3", { className: "ok", textContent: T("✓ {0}：コンテナ {1} 個（{2} 秒）", hostIp(r.host), r.containers, r.seconds) }));
    const ul = el("ul");
    if (!r.changes.length) ul.append(el("li", { textContent: T("前回（{0}）から変化なし", fmtTime(r.previous_at)) }));
    for (const c of r.changes) ul.append(el("li", { textContent: c }));
    for (const e of r.remote_errors || []) ul.append(el("li", { className: "ng", textContent: T("調査中のエラー: {0}", e) }));
    frag.append(ul);
  }
  showDialog(T("再調査の結果"), frag);
  await loadHosts();
  renderTree();
}

// ---------------------------------------------------------------- Ctrl+K で移動
function paletteItems() {
  const items = [[T("🏠 概要"), "#overview"], [T("🩺 健康診断"), "#health"], [T("📊 利用状況"), "#usage"], ["☁️ Google Cloud", "#gcp"]];
  for (const h of S.hosts) for (const g of h.groups) for (const it of g.items) {
    items.push([`${it.label}　${h.host}${g.title ? " · " + g.title : ""}`, targetHash(h.id, it.kind, it.target, "log")]);
  }
  for (const [pid, inv] of Object.entries(G.inv)) if (inv.ok) for (const [k, kind, title] of GKINDS) for (const r of inv[k] || []) {
    items.push([`${r.name}　☁ ${pid} · ${title}`, gcpHash(pid, kind, r.name)]);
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
  $("#theme-btn").textContent = document.documentElement.dataset.theme === "dark" ? T("☀️ ライト") : T("🌙 ダーク");
}
translateDom();
{
  const sel = $("#lang-sel");
  for (const [k, v] of Object.entries(LANGS)) sel.append(el("option", { value: k, textContent: v, selected: k === lang }));
  sel.addEventListener("change", () => setLang(sel.value));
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
window.addEventListener("lv-gcp", renderTree);
target.bindLogControls();
renderThemeBtn();
await loadHosts();
route();
loadGcp().then(renderTree);
health.load();

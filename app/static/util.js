// 画面全体で使う小さな部品。
import { LOCALE, T } from "./i18n.js";
export const $ = (s, root = document) => root.querySelector(s);
export const $$ = (s, root = document) => [...root.querySelectorAll(s)];

export function el(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  Object.assign(e, props);
  e.append(...kids.filter((k) => k !== null && k !== undefined && k !== false));
  return e;
}

export function fmtTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleString(LOCALE, { hour12: false });
}
export const num = (n) => (n == null ? "-" : Number(n).toLocaleString(LOCALE));
export const gb = (n) => (n == null ? "-" : `${(n / 1e9).toFixed(1)} GB`);
export function bytes(n) {
  if (n == null) return "-";
  for (const [u, v] of [["GB", 1e9], ["MB", 1e6], ["KB", 1e3]]) if (n >= v) return `${(n / v).toFixed(1)} ${u}`;
  return `${n} B`;
}
export function dur(s) {
  if (s == null) return "-";
  const d = Math.floor(s / 86400);
  return d ? T("{0} 日", d) : T("{0} 時間", Math.floor(s / 3600));
}

// JSON を返す API を呼ぶ。失敗時は { ok:false, error } を返す（例外にしない）
export async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: {} };
  if (opts.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.body);
  }
  try {
    const r = await fetch(path, init);
    const j = await r.json().catch(() => ({}));
    if (!r.ok) return Object.assign({ ok: false, status: r.status, error: j.error || `HTTP ${r.status}` }, j, { ok: false });
    return Object.assign(Array.isArray(j) ? { items: j } : j, { ok: true });
  } catch (e) {
    return { ok: false, error: T("通信に失敗しました: {0}", e) };
  }
}

export function showDialog(title, body, buttons) {
  const d = $("#dlg");
  $("#dlg-title").textContent = title;
  const b = $("#dlg-body");
  b.textContent = "";
  b.append(body);
  const f = $("#dlg-buttons");
  f.textContent = "";
  for (const btn of buttons || [el("button", { textContent: T("閉じる"), value: "close" })]) f.append(btn);
  if (!d.open) d.showModal();
  return d;
}
export const closeDialog = () => $("#dlg").close();

export function showTip(ev, rows) {
  const t = $("#vtip");
  t.textContent = "";
  for (const [a, b, cls] of rows) {
    t.append(el("div", { className: "vt-row" }, cls ? el("span", { className: `vt-key ${cls}` }) : null,
      el("span", { textContent: a }), el("b", { textContent: b })));
  }
  t.hidden = false;
  t.style.left = `${Math.min(ev.clientX + 14, window.innerWidth - t.offsetWidth - 8)}px`;
  t.style.top = `${Math.min(ev.clientY + 14, window.innerHeight - t.offsetHeight - 8)}px`;
}
export const hideTip = () => { $("#vtip").hidden = true; };

// 説明欄。既定で畳む（open: true で開いておく）
export function helpBox(title, items, { open = false } = {}) {
  return el("details", { className: "help", open }, el("summary", { textContent: title }),
    el("ul", {}, ...items.map((t) => el("li", { textContent: t }))));
}

export function poller(fn, ms = 3000) {
  let t = null;
  return {
    start() { if (!t) t = setInterval(fn, ms); },
    stop() { clearInterval(t); t = null; },
    get on() { return !!t; },
  };
}

// 状態を色だけでなく文字でも示す小さな札
export const tag = (text, cls, title) => el("span", { className: `tag ${cls || ""}`, textContent: text, title: title || "" });

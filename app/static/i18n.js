// 表示言語（日本語・繁體中文・English）。原文の日本語をキーにした辞書 /static/i18n/<言語>.json を読む。
// T("…{0}…", 値) で訳す。HTML の固定の文字は translateDom() でまとめて置き換える。
// 選んだ言語は localStorage と Cookie（lv_lang）に入れ、サーバーはその言語で応答の文を訳す。
export const LANGS = { ja: "日本語", "zh-TW": "繁體中文", en: "English" };
const KEY = "lv-lang";

function norm(v) {
  v = String(v || "").toLowerCase();
  if (v.startsWith("zh")) return "zh-TW";
  if (v.startsWith("en")) return "en";
  if (v.startsWith("ja")) return "ja";
  return "";
}

function pick() {
  let saved = "";
  try { saved = norm(localStorage.getItem(KEY)); } catch { /* 使えないブラウザ */ }
  if (saved) return saved;
  for (const l of navigator.languages || [navigator.language]) { const n = norm(l); if (n) return n; }
  return "en";
}

export const lang = pick();
// 日付・数の書式
export const LOCALE = { ja: "ja-JP", "zh-TW": "zh-TW", en: "en-US" }[lang];
document.cookie = `lv_lang=${lang}; path=/; SameSite=Strict; max-age=31536000`;
document.documentElement.lang = lang;

let dict = {};
if (lang !== "ja") {
  try {
    const r = await fetch(`/static/i18n/${lang}.json`);
    if (r.ok) dict = await r.json();
  } catch { /* 読めなければ日本語のまま */ }
}

export function T(s, ...args) {
  const r = dict[s] ?? s;
  return args.length ? r.replace(/\{(\d+)\}/g, (m, i) => (+i < args.length ? String(args[+i]) : m)) : r;
}

export function setLang(v) {
  try { localStorage.setItem(KEY, v); } catch { /* 使えないブラウザ */ }
  document.cookie = `lv_lang=${v}; path=/; SameSite=Strict; max-age=31536000`;
  location.reload();
}

// HTML に書いてある日本語（文字と title・placeholder・aria-label）を訳す
export function translateDom(root = document) {
  if (lang === "ja") return;
  const w = document.createTreeWalker(root.body || root, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) {
    const s = n.nodeValue, k = s.trim();
    if (k && dict[k] != null) n.nodeValue = s.replace(k, dict[k]);
  }
  for (const e of (root.body || root).querySelectorAll("[title],[placeholder],[aria-label],[data-empty]")) {
    for (const a of ["title", "placeholder", "aria-label", "data-empty"]) {
      const v = e.getAttribute(a);
      if (v && dict[v] != null) e.setAttribute(a, dict[v]);
    }
  }
  document.title = T(document.title);
}

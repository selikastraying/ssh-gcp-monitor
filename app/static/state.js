// 画面の間で共有する状態と、URL の # での画面移動。
import { T } from "./i18n.js";
import { api } from "./util.js";

export const S = { hosts: [] };

export async function loadHosts() {
  const r = await api("/api/hosts");
  S.hosts = r.ok ? r.items : [];
  return r;
}

export const hostById = (id) => S.hosts.find((h) => h.id === id);
export const hostIp = (id) => (hostById(id) || {}).host || id;

export function findItem(hid, kind, target) {
  const h = hostById(hid);
  if (!h) return null;
  for (const g of h.groups) for (const it of g.items) if (it.kind === kind && it.target === target) return { h, g, it };
  return null;
}

// #t/<VM>/<kind>/<target>/<タブ>?since=..&until=..
export function targetHash(hid, kind, target, tab = "log", q = null) {
  const base = `#t/${encodeURIComponent(hid)}/${kind}/${encodeURIComponent(target)}/${tab}`;
  return q ? `${base}?${new URLSearchParams(q)}` : base;
}

export function parseHash() {
  const raw = location.hash.slice(1);
  const [path, query] = raw.split("?");
  const parts = path.split("/").map(decodeURIComponent);
  return { view: parts[0] || "overview", parts: parts.slice(1), q: new URLSearchParams(query || "") };
}

export const go = (hash) => { if (location.hash !== hash) location.hash = hash; else window.dispatchEvent(new HashChangeEvent("hashchange")); };

// 停止中のコンテナは一覧（ログを読める対象）に出ないため、移動できないことがある
export function goContainer(hid, name, tab = "log", q = null) {
  if (!findItem(hid, "docker", name)) {
    alert(T("「{0}」はログを読める対象の一覧にありません（停止中のコンテナは出ません。再調査で増えることがあります）", name));
    return;
  }
  go(targetHash(hid, "docker", name, tab, q));
}

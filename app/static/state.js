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
export const hostIp = (id) => String(id).startsWith("gcp:") ? `☁ ${projectName(id.slice(4))}` : (hostById(id) || {}).host || id;

export function findItem(hid, kind, target) {
  if (String(hid).startsWith("gcp:")) return findGcpItem(hid.slice(4), kind, target);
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

// ---------------------------------------------------------------- Google Cloud（左の一覧と資源の画面で共有）
// G.status: ログインの状態、G.projects: 見えるプロジェクト、G.inv[project]: 資源の一覧（開いたときに読む）
export const G = { status: null, projects: null, projectsError: "", inv: {}, loading: {} };
// [一覧のキー, 対象の種類（URL の kind）, 分類の名前, 札]
export const GKINDS = [["vms", "gce", T("Compute Engine（VM）"), "VM"], ["run", "run", "Cloud Run", "RUN"], ["sql", "sql", "Cloud SQL", "SQL"], ["buckets", "gcs", "Cloud Storage", "GCS"]];
export const gkind = (kind) => GKINDS.find((k) => k[1] === kind);

export async function loadGcp(force = false) {
  if (G.status && !force) return G;
  const s = await api("/api/gcp/status");
  G.status = s.ok ? s : { signed_in: false, error: s.error };
  G.projects = null; G.projectsError = ""; G.inv = {}; G.loading = {};
  if (G.status.signed_in) {
    const p = await api("/api/gcp/projects");
    G.projects = p.ok ? p.projects : [];
    G.projectsError = p.ok ? "" : p.error;
  }
  return G;
}

// 1 つのプロジェクトの資源を読む（同時に呼ばれても 1 回だけ）
export function loadInv(project, force = false) {
  if (G.inv[project] && !force) return Promise.resolve(G.inv[project]);
  if (!G.loading[project] || force) {
    G.loading[project] = api("/api/gcp/inventory?" + new URLSearchParams({ project })).then((r) => {
      G.inv[project] = r;
      delete G.loading[project];
      return r;
    });
  }
  return G.loading[project];
}

export const projectName = (id) => {
  const p = (G.projects || []).find((x) => x.id === id);
  return p && p.name && p.name !== id ? p.name : id;
};

// Google Cloud の資源も VM の対象と同じ画面で開く: #t/gcp:<プロジェクト>/<gce|run|sql|gcs>/<名前>/<タブ>
export const gcpHash = (project, kind, name) => targetHash(`gcp:${project}`, kind, name, kind === "gcs" ? "doc" : "log");

// 読み込み済みの一覧から、VM の対象と同じ形 { h, g, it } を作る（未読み込みなら null）
function findGcpItem(project, kind, name) {
  const inv = G.inv[project], k = gkind(kind);
  if (!inv || !inv.ok || !k) return null;
  const r = (inv[k[0]] || []).find((x) => x.name === name);
  if (!r) return null;
  return { h: { id: `gcp:${project}`, host: `☁ ${projectName(project)}`, gcp: project },
    g: { name: k[2] }, it: { kind, target: name, label: name, image: r.image || r.machine || r.version || r.location || "", gcp: r, project } };
}

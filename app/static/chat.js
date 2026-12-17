// ログ画面の右の欄: 表示中のログと選んだ行を添えて AI に質問する。会話はシステムごとにこのタブ（sessionStorage）に持つ。
// - 送る文脈（対象・期間・行数・選んだ行）は自動で付け、欄に表示する。送った中身は「AI に送った内容」で開ける。
// - 回答の根拠の引用 [L12] はサーバーが送った行と照合し、確認できた引用と「未確認」を札で示す。札をクリックするとその行へ移動する。
// - 回答の「ログで確認できたこと」と「推測」は見た目を分ける。最後の回答は再生成・質問の手直しができる。
import { $, api, el } from "./util.js";
import { mdToHtml } from "./md.js";

const STORE = "lv-chat";
const OPEN = "lv-chat-open";
const KEEP = 40;          // 1 つのシステムで残す発言の数
const KEEP_PREVIEW = 3;   // 送った中身（最大数万文字）を残す、直近の質問の数
const CITE = /\[([LS])(\d{1,4})\]/g;
const ERRLINE = /\b(error|err|fatal|critical|panic|exception|traceback|failed|failure|warn|warning)\b/i;
const PROVIDER = { anthropic: "Anthropic", "openai-compatible": "OpenAI 互換" };
const QUICK = {
  explain: ["このログを説明", "このログで何が起きているかを説明してください。主な出来事、正常か異常か、気になる点をまとめてください。"],
  cause: ["エラーの原因は？", "このログのエラー・警告について、考えられる原因を挙げてください。確かめる方法（読み取りでできるもの）も添えてください。エラーが無ければそう答えてください。"],
  picked: ["選んだ行の意味は？", "選んだ行が何を意味しているか、その前後で何が起きているかを説明してください。問題があるかどうかも教えてください。"],
};

let st = { enabled: false, provider: "none", how: [] };
let key = null;                       // いま表示しているシステム（VM|kind|target）
let host = {};                        // target.js から: context / clearPicks / reveal
let busy = null;                      // { ctrl, key }
let flashTimer = null;
const opened = new Set();        // 「AI に送った内容」を開いている発言の id

// ---------------------------------------------------------------- 保存
function loadAll() {
  try { return JSON.parse(sessionStorage.getItem(STORE) || "{}"); } catch { return {}; }
}
function convo(k) { return loadAll()[k] || []; }
function saveConvo(k, msgs) {
  const all = loadAll();
  const keep = msgs.slice(-KEEP);
  let users = 0;
  for (let i = keep.length - 1; i >= 0; i--) {   // 古い質問の「送った中身」は捨てる（容量のため）
    if (keep[i].role === "user" && keep[i].sent && ++users > KEEP_PREVIEW) delete keep[i].sent.preview;
  }
  if (keep.length) all[k] = keep; else delete all[k];
  try { sessionStorage.setItem(STORE, JSON.stringify(all)); } catch { /* 容量超過: ほかのシステムの会話を捨てる */
    sessionStorage.setItem(STORE, JSON.stringify({ [k]: keep.slice(-10) }));
  }
}

// ---------------------------------------------------------------- 表示: 見出しと送る文脈
function renderHead() {
  const m = $("#chat-model"), note = $("#chat-note");
  note.textContent = "";
  note.className = "chat-note";
  if (st.enabled) {
    m.textContent = `${PROVIDER[st.provider] || st.provider} · ${st.model}`;
    m.className = "tag info";
    note.append(el("span", { textContent: "質問すると、下の「送る文脈」のログ（秘密情報らしい値は伏せ字）が " }),
      el("b", { textContent: st.host || "?" }),
      el("span", { textContent: st.local ? " に送られます（この機械・社内のネットワーク）。AI は読むだけで、VM を操作しません。"
        : " に送られます（外部のサービス）。伏せ字は完全ではありません。AI は読むだけで、VM を操作しません。" }));
    if (!st.local) note.classList.add("ext");
  } else {
    m.textContent = st.provider === "none" ? "未設定" : `${PROVIDER[st.provider] || st.provider} · 設定に誤り`;
    m.className = "tag";
    note.classList.add("off");
    note.append(el("b", { textContent: st.error ? `AI を使えません: ${st.error}` : "AI は無効です（LV_AI=none）。ログは外部に送られません。" }),
      el("ul", {}, ...(st.how || []).map((t) => el("li", { textContent: t }))));
  }
  for (const id of ["#chat-q", "#chat-send", "#chat-explain", "#chat-cause", "#chat-picked"]) $(id).disabled = !st.enabled;
}

// 次に送る文脈（自動で付けるもの）を表示する。ログの読み込み・絞り込み・行の選択のたびに呼ばれる
export function contextChanged() {
  const box = $("#chat-ctx");
  box.textContent = "";
  const ctx = host.context ? host.context() : null;
  if (!ctx) return;
  const cap = st.max_lines || 400;
  const n = ctx.lines.length;
  box.append(el("span", { className: "ctx-k", textContent: "送る文脈" }),
    el("span", { textContent: `${ctx.label}（${ctx.vm}）・${ctx.range}${ctx.filter ? `・絞り込み: ${ctx.filter}` : ""}・` +
      `表示中 ${n.toLocaleString("ja-JP")} 行${n > cap ? `（新しい側の最大 ${cap} 行）` : ""}` }));
  const k = ctx.selected.length;
  if (k) {
    const b = el("button", { className: "sm", textContent: "選択を外す" });
    b.addEventListener("click", () => { host.clearPicks(); contextChanged(); });
    box.append(el("span", { className: "ctx-sel", textContent: `・選んだ行 ${k} 行` }), b);
  } else {
    box.append(el("span", { className: "muted", textContent: "（ログの行をクリックすると、その行に注目させられます）" }));
  }
  $("#chat-picked").hidden = !k;
}

function flash(text) {
  const f = $("#chat-flash");
  f.textContent = text;
  f.hidden = false;
  clearTimeout(flashTimer);
  flashTimer = setTimeout(() => { f.hidden = true; }, 4000);
}

// ---------------------------------------------------------------- 表示: 発言
function sentSummary(s) {
  return `${s.target}・${s.range}・ログ ${s.lines} 行${s.lines < s.total ? `（表示中 ${s.total} 行の新しい側）` : ""}` +
    `${s.selected ? `・選んだ行 ${s.selected} 行` : ""}・伏せ字済み${s.history ? `・前の会話 ${s.history} 件` : ""}`;
}

function userEl(m) {
  const d = el("div", { className: "msg user" }, el("div", { className: "msg-body", textContent: m.label || m.content }));
  if (m.sent) {
    const det = el("details", { className: "sent", open: opened.has(m.id) },
      el("summary", { textContent: `AI に送った内容: ${sentSummary(m.sent)}` }));
    const fill = () => {
      if (!det.open || det.querySelector("pre")) return;
      det.append(m.sent.preview
        ? el("pre", { className: "sent-pre", textContent: m.sent.preview })
        : el("div", { className: "muted", textContent: "（古い質問なので、送った中身は残していません）" }));
    };
    det.addEventListener("toggle", () => { if (det.open) opened.add(m.id); else opened.delete(m.id); fill(); });
    fill();
    d.append(det);
  } else if (m.note) {
    d.append(el("div", { className: "msg-note", textContent: m.note }));
  }
  return d;
}

// 見出しで「ログで確認できたこと」「推測」「次に確かめること」を見分け、続く段落に印を付ける
function markSections(body) {
  let mode = "";
  for (const n of [...body.children]) {
    if (/^H[1-4]$/.test(n.tagName)) {
      const t = n.textContent;
      mode = /推測|推定|仮説/.test(t) ? "guess" : /確認できた|事実|分かったこと/.test(t) ? "fact" : /次に|確かめ/.test(t) ? "next" : "";
      if (mode) n.classList.add(`h-${mode}`);
      continue;
    }
    if (mode) n.classList.add(`sec-${mode}`);
    else if (n.tagName === "P" && /^\s*結論/.test(n.textContent)) n.classList.add("conclusion");
  }
}

// [L12] を、照合の結果を示す札に置き換える（出てきた順にサーバーの照合結果と対応させる）
function markCites(body, m) {
  const nodes = [];
  const walk = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
  let count = 0;
  for (let t = walk.nextNode(); t; t = walk.nextNode()) {
    const hits = t.nodeValue.match(CITE);
    if (hits) { nodes.push(t); count += hits.length; }
  }
  const list = m.cites || null;
  const byOrder = list && list.length === count;
  const worst = {};
  for (const c of list || []) if (!(c.ref in worst) || worst[c.ref].ok) worst[c.ref] = c;
  let i = 0;
  for (const t of nodes) {
    const frag = document.createDocumentFragment();
    let last = 0;
    for (const mm of t.nodeValue.matchAll(CITE)) {
      frag.append(t.nodeValue.slice(last, mm.index));
      const ref = mm[1] + Number(mm[2]);
      const res = list ? (byOrder ? list[i] : worst[ref]) : null;
      i++;
      const state = !list ? (m.pending ? "wait" : "none") : res && res.ok ? "ok" : "bad";
      const label = { ok: `${ref} ✓`, bad: `${ref} 未確認`, wait: `${ref} …`, none: ref }[state];
      const chip = el("button", { className: `cite ${state}`, textContent: label, type: "button",
        title: { ok: `${res?.why || ""}。クリックでログのこの行へ移動`, bad: `${res?.why || "照合できません"}（AI の書いた引用が、送ったログで確認できません）`,
          wait: "回答の後で、送ったログと照合します", none: "照合していません（停止・失敗した回答）" }[state] });
      chip.addEventListener("click", () => jump(m, ref));
      frag.append(chip);
      last = mm.index + mm[0].length;
    }
    frag.append(t.nodeValue.slice(last));
    t.replaceWith(frag);
  }
  return count;
}

function jump(m, ref) {
  const raw = (m.refs || {})[ref];
  if (raw == null) { flash(`${ref} は送ったログにありません。`); return; }
  const r = host.reveal(raw);
  if (r === "filtered") flash(`${ref} の行は、いまの絞り込みで隠れています。絞り込みを外してください。`);
  else if (!r) flash(`${ref} の行は、いまの表示にありません（再読込・期間の変更で入れ替わった可能性があります）。`);
}

function aiEl(m, isLast) {
  const body = el("div", { className: "msg-body md" });
  if (m.content) {
    body.innerHTML = mdToHtml(m.content);
    markSections(body);
  } else if (m.pending) body.append(el("span", { className: "muted", textContent: "考えています…" }));
  const d = el("div", { className: `msg ai${m.error ? " bad" : ""}` }, body);
  const n = m.content ? markCites(body, m) : 0;
  if (m.cites && m.content) {
    const bad = m.cites.filter((c) => !c.ok).length;
    d.append(el("div", { className: `cite-sum${bad || !n ? " warn" : ""}`, textContent: !m.cites.length
      ? "根拠の行の引用がありません。内容はログで確かめてください。"
      : `根拠の引用 ${m.cites.length} 件: 送ったログと一致 ${m.cites.length - bad} 件${bad ? `・未確認 ${bad} 件（AI の書き誤りの可能性）` : ""}` }));
  }
  if (m.error) d.append(el("div", { className: "msg-err", textContent: m.error }));
  if (m.note) d.append(el("div", { className: "msg-note", textContent: m.note }));
  if (isLast && !busy && st.enabled) {
    const regen = el("button", { className: "sm", textContent: "↻ 再生成", title: "同じ質問を、いまの表示中のログでもう一度送ります" });
    const edit = el("button", { className: "sm", textContent: "✎ 質問を直す", title: "この質問と回答を消し、質問を入力欄に戻します" });
    regen.addEventListener("click", () => retry(false));
    edit.addEventListener("click", () => retry(true));
    d.append(el("div", { className: "msg-acts" }, regen, edit));
  }
  return d;
}

function render() {
  const box = $("#chat-log");
  const stick = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  const top = box.scrollTop;
  box.textContent = "";
  const msgs = key ? convo(key) : [];
  if (!msgs.length) {
    box.append(el("div", { className: "chat-empty", textContent: st.enabled
      ? "表示中のログについて質問できます。下の「このログを説明」「エラーの原因は？」から始められます。回答の [L12] の札を押すと、根拠の行に移動します。会話はシステムごとに、このタブを閉じるまで残ります。"
      : "AI を有効にすると、ここで質問できます。" }));
  }
  msgs.forEach((m, i) => box.append(m.role === "user" ? userEl(m) : aiEl(m, i === msgs.length - 1)));
  box.scrollTop = stick || busy ? box.scrollHeight : top;
  const sending = !!busy && busy.key === key;
  $("#chat-send").textContent = sending ? "停止" : "送信";
  $("#chat-send").disabled = !st.enabled || (!!busy && !sending);
}

export function setTarget(k) {
  if (k === key) return;
  key = k;
  render();
  contextChanged();
}

// ---------------------------------------------------------------- 送信
// 行数が多いとき: エラーを尋ねるならエラー・警告の行とその前後を優先し、それ以外は新しい側を残す
function pickLines(lines, cap, preferErrors) {
  if (lines.length <= cap) return { lines, how: "" };
  if (preferErrors) {
    const keep = new Set();
    for (let i = lines.length - 1; i >= 0 && keep.size < cap; i--) {
      if (!ERRLINE.test(lines[i])) continue;
      for (let j = Math.max(0, i - 2); j <= Math.min(lines.length - 1, i + 2); j++) keep.add(j);
    }
    if (keep.size) {
      const idx = [...keep].sort((a, b) => a - b).slice(-cap);
      return { lines: idx.map((i) => lines[i]), how: "エラー・警告の行とその前後" };
    }
  }
  return { lines: lines.slice(-cap), how: "" };
}

// 最後の質問をやり直す: 再生成（同じ質問を送り直す）か、手直し（入力欄に戻す）
function retry(toEdit) {
  if (busy || !key) return;
  const msgs = convo(key);
  const ui = msgs.map((m) => m.role).lastIndexOf("user");
  if (ui < 0) return;
  const u = msgs[ui];
  saveConvo(key, msgs.slice(0, ui));
  render();
  if (toEdit) {
    const q = $("#chat-q");
    q.value = u.content;
    q.focus();
  } else {
    send(u.label, u.content, !!u.preferErrors);
  }
}

async function send(label, question, preferErrors = false) {
  if (!st.enabled || busy || !key) return;
  const ctx = host.context();
  const myKey = key;
  const msgs = convo(myKey);
  if (!ctx || !ctx.lines.length && !ctx.selected.length) {
    msgs.push({ role: "user", label, content: question }, { role: "assistant", content: "", error: "表示中のログがありません（読み込みを待つか、絞り込みを外してください）。" });
    saveConvo(myKey, msgs);
    render();
    return;
  }
  const picked = pickLines(ctx.lines, st.max_lines, preferErrors);
  const history = msgs.filter((m) => !m.error && m.content).map((m) => ({ role: m.role, content: m.content }));
  const user = { role: "user", id: `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`, label, content: question, preferErrors,
    note: `ログ ${picked.lines.length} 行${ctx.selected.length ? `・選んだ行 ${ctx.selected.length} 行` : ""}を送信中…` };
  const ans = { role: "assistant", content: "", pending: true };
  msgs.push(user, ans);
  saveConvo(myKey, msgs);
  const ctrl = new AbortController();
  busy = { ctrl, key: myKey };
  render();

  let frame = 0;
  let used = { provider: st.provider, model: st.model };
  let sent = null;
  const update = () => {
    saveConvo(myKey, msgs);
    if (key === myKey && !frame) frame = requestAnimationFrame(() => { frame = 0; render(); });
  };
  const fail = (text) => { ans.error = text; };
  try {
    const r = await fetch("/api/ai/chat", {
      method: "POST", headers: { "Content-Type": "application/json" }, signal: ctrl.signal,
      body: JSON.stringify({ host: ctx.hid, kind: ctx.kind, target: ctx.target, question, history,
        lines: picked.lines, total_lines: ctx.lines.length, selected: ctx.selected,
        context: { range: ctx.range, filter: ctx.filter, note: picked.how ? `ログが多いため${picked.how}を送っています` : "" } }),
    });
    if (!r.ok || !(r.headers.get("Content-Type") || "").startsWith("text/event-stream")) {
      const j = await r.json().catch(() => ({}));
      if (r.status === 503) refreshStatus();
      fail(`${j.error || `HTTP ${r.status}`}${(j.how || []).length ? "\n" + j.how.join("\n") : ""}`);
    } else {
      await readSse(r.body, (event, data) => {
        if (event === "meta") {
          used = data;
          sent = data.sent;
          if (data.provider !== st.provider || data.model !== st.model) refreshStatus();   // サーバーの設定が変わっていた
          user.sent = { target: `${ctx.label}（${ctx.vm}）`, range: ctx.range, lines: sent.lines, total: sent.total,
            selected: sent.selected, history: sent.history, preview: data.preview };
          delete user.note;
        } else if (event === "text") {
          ans.content += data;
        } else if (event === "done") {
          const tok = data.output_tokens != null ? `・出力 ${data.output_tokens} トークン` : "";
          ans.note = `${PROVIDER[used.provider] || used.provider} · ${data.served_model || used.model}・${data.elapsed} 秒${tok}`;
          ans.cites = data.cites || [];
          // 引用の番号 → 画面のログの元の行（クリックで移動するため）
          ans.refs = {};
          for (const c of ans.cites) {
            const n = Number(c.ref.slice(1));
            const raw = c.ref[0] === "L" ? picked.lines[sent.offset + n - 1] : ctx.selected[sent.sel_offset + n - 1];
            if (raw != null) ans.refs[c.ref] = raw;
          }
          if (data.note) ans.error = data.note;
        } else if (event === "fail") {
          fail(data);
        }
        update();
      });
      if (!ans.content && !ans.error) fail("応答が途中で切れました（何も受け取っていません）。");
    }
  } catch (e) {
    if (e.name === "AbortError") ans.note = "（停止しました。根拠の照合はしていません）";
    else fail(`通信に失敗しました: ${e}`);
  } finally {
    ans.pending = false;
    if (user.note) user.note = user.note.replace("送信中…", "送ろうとしました");
    busy = null;
    saveConvo(myKey, msgs);
    render();
  }
}

// fetch の本文（SSE）を event ごとに渡す
async function readSse(stream, onEvent) {
  const reader = stream.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const chunk = buf.slice(0, i);
      buf = buf.slice(i + 2);
      let event = "message";
      const data = [];
      for (const line of chunk.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
      }
      if (data.length) onEvent(event, JSON.parse(data.join("\n")));
    }
  }
}

// ---------------------------------------------------------------- 初期化
function setOpen(open) {
  $("#pane-log").classList.toggle("chat-off", !open);
  $("#chat-toggle").classList.toggle("on", open);
  localStorage.setItem(OPEN, open ? "1" : "0");
}

async function refreshStatus() {
  const j = await api("/api/ai/status");
  st = j.ok ? j : { enabled: false, provider: "?", error: j.error, how: [] };
  renderHead();
  render();
  contextChanged();
}

// opts: context() → 表示中の文脈、clearPicks() → 行の選択を外す、reveal(元の行) → その行へ移動（true / "filtered" / false）
export async function init(opts) {
  host = opts;
  setOpen(localStorage.getItem(OPEN) !== "0");
  $("#chat-toggle").addEventListener("click", () => setOpen($("#pane-log").classList.contains("chat-off")));
  const q = $("#chat-q");
  const submit = () => {
    const text = q.value.trim();
    if (!text) return;
    q.value = "";
    send(text.length > 200 ? text.slice(0, 200) + "…" : text, text);
  };
  $("#chat-send").addEventListener("click", () => { if (busy) busy.ctrl.abort(); else submit(); });
  q.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); if (!busy) submit(); }
  });
  $("#chat-explain").addEventListener("click", () => send(...QUICK.explain));
  $("#chat-cause").addEventListener("click", () => send(...QUICK.cause, true));
  $("#chat-picked").addEventListener("click", () => send(...QUICK.picked));
  $("#chat-clear").addEventListener("click", () => {
    if (!key || busy) return;
    saveConvo(key, []);
    render();
  });
  await refreshStatus();
}

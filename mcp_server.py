#!/usr/bin/env python3
"""
VM ログビューアの MCP サーバー（stdio・標準ライブラリだけ）。

VM には直接つながず、動いているビューア（既定 http://127.0.0.1:8765）の API を呼ぶ。
VM は読み取りだけ。Google Cloud の起動・停止（gcp_action）だけが書き込みで、資源名の確認を必要とする。
ログは返す前に、パスワード・トークン・鍵らしい値を伏せ字にする。

登録: python3 hostctl.py mcp --register claude
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "app"))
from redact import redact  # noqa: E402

BASE = os.environ.get("LV_URL", f"http://127.0.0.1:{os.environ.get('LV_PORT', '8765')}").rstrip("/")
LINE_CHOICES = (100, 500, 2000, 5000)
MAX_TEXT = 60_000
ERR_RE = re.compile(r"(?i)\b(error|err|fatal|panic|exception|traceback|critical|crit|failed|failure|denied|refused|"
                    r"timeout|timed out|oom|killed|warn|warning)\b|level=(error|warn|fatal)|\"level\":\"(error|warn|fatal)\"")
SEV_JA = {"high": "要対応", "mid": "要確認", "low": "参考"}

INSTRUCTIONS = """VM ログビューア（読み取り専用）を通して、登録済み VM の Docker コンテナ・systemd・/var/log のログ、
健康診断の結果、資源の推移、ドメインの状態、ログから推定した利用状況を読むツールです。
ユーザーが Google Cloud にログインしていれば、その権限で見えるプロジェクトの VM・Cloud Run・Cloud SQL・Cloud Storage も読めます。
- VM は IP で呼びます（id や hostname でも指定できます）。まず list_vms で対象の名前を確かめてください。
- 調べる順番の目安: 全体の様子は health_report → 気になる対象を read_logs（grep / errors_only / since で絞る）。
  使われているかどうかは usage_summary → container_access。メモリやディスクの増え方は metrics。
- VM を変更する手段はありません。
- gcp_action（起動・停止・再起動）はユーザーのクラウドを変更します。ユーザーが対象と操作をはっきり指示し、
  実行前に確認したときだけ使ってください。自分の判断では使いません。
- ログの秘密情報らしい値は伏せ字にしてありますが、残っていた場合も回答に書き写さないでください。"""


class ToolError(Exception):
    pass


# ---------------------------------------------------------------- ビューア API

def api(path, params=None, method="GET", timeout=90, body=None):
    url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    data = json.dumps(body).encode() if body is not None else (b"" if method == "POST" else None)
    req = urllib.request.Request(url, method=method, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            msg = json.loads(raw).get("error") or raw
        except json.JSONDecodeError:
            msg = raw
        raise ToolError(f"ビューアがエラーを返しました（HTTP {e.code} {path}）: {msg[:500]}") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise ToolError(f"ビューアに接続できません（{BASE}）: {getattr(e, 'reason', e)}。"
                        "vm_log_viewer フォルダで docker compose up -d を実行してください") from None


def hosts():
    return api("/api/hosts")


def resolve_vm(vm, hs=None):
    hs = hs or hosts()
    v = (vm or "").strip().lower()
    for h in hs:
        if v in (h["id"].lower(), h["host"].lower(), (h.get("label") or "").lower(), (h.get("hostname") or "").lower()):
            return h
    raise ToolError(f"VM が見つかりません: {vm!r}。登録済み: " + ", ".join(f"{h['host']}（{h['id']}）" for h in hs))


def items_of(h):
    for g in h.get("groups", []):
        for it in g["items"]:
            yield g, it


def ip_of(hid, hs):
    return next((h["host"] for h in hs if h["id"] == hid), hid)


def num(n):
    return f"{n:,}"


# ---------------------------------------------------------------- ツール

def t_list_vms(vm=None):
    hs = hosts()
    targets = [resolve_vm(vm, hs)] if vm else hs
    out = []
    for h in targets:
        head = f"■ {h['host']}（id: {h['id']}、hostname: {h.get('hostname') or '-'}、調査: {h.get('discovered_at') or '未調査'}）"
        out.append(head)
        if h.get("error"):
            out.append(f"  {h['error']}")
            continue
        for g in h["groups"]:
            name = g["name"]
            if g.get("title") and g["title"] != g.get("project"):
                name = f"{g['title']}（compose: {g['project']}）"
            if vm:
                out.append(f"  [{name}]")
                for it in g["items"]:
                    extra = []
                    if it.get("image"):
                        extra.append(it["image"])
                    if it.get("restart_count"):
                        extra.append(f"再起動 {it['restart_count']} 回")
                    if it.get("ports"):
                        extra.append("ports " + ",".join(it["ports"][:6]))
                    out.append(f"    - {it['target']}（{it['kind']}・{it['role']}）" + (" " + " / ".join(extra) if extra else ""))
            else:
                out.append(f"  [{name}] " + ", ".join(it["target"] for it in g["items"]))
    if not vm:
        out.append("\n（read_logs の target には上の名前をそのまま使います。詳細は list_vms に vm を指定）")
    return "\n".join(out)


def t_read_logs(vm, target, lines=500, grep=None, errors_only=False, max_lines=200, since=None, until=None):
    hs = hosts()
    h = resolve_vm(vm, hs)
    found = [(g, it) for g, it in items_of(h) if it["target"] == target]
    if not found:
        near = [it["target"] for _, it in items_of(h) if target.lower() in it["target"].lower()]
        raise ToolError(f"{h['host']} に {target!r} はありません。" + (f"候補: {', '.join(near[:10])}" if near else "list_vms で名前を確かめてください"))
    kind = found[0][1]["kind"]
    want = max(1, int(lines))
    n = next((c for c in LINE_CHOICES if c >= want), LINE_CHOICES[-1])
    q = {"host": h["id"], "kind": kind, "target": target, "lines": n}
    q.update({k: v for k, v in (("since", since), ("until", until)) if v})
    d = api("/api/logs", q, timeout=60)
    got = d.get("lines") or []
    sel = got
    conds = []
    if grep:
        try:
            rx = re.compile(grep, re.I)
        except re.error as e:
            raise ToolError(f"grep の正規表現が不正: {grep!r}（{e}）") from None
        sel = [l for l in sel if rx.search(l)]
        conds.append(f"grep={grep!r}")
    if errors_only:
        sel = [l for l in sel if ERR_RE.search(l)]
        conds.append("errors_only")
    cap = max(1, min(int(max_lines), 1000))
    shown = sel[-cap:]
    rng = f"{since or '最初'} 〜 {until or '現在'} の" if since or until else "直近"
    head = (f"{h['host']} / {target}（{kind}）: {rng} {n} 行を取得 → {len(got)} 行"
            + (f"、条件（{', '.join(conds)}）に合う行 {len(sel)}" if conds else "")
            + (f"、そのうち最後の {len(shown)} 行を表示" if len(shown) < len(sel) else ""))
    if d.get("rc") not in (0, None):
        head += f"\n（リモートの終了コード {d['rc']}: {redact(d.get('stderr') or '')[-300:]}）"
    body = "\n".join(redact(l)[:2000] for l in shown)
    return head + "\n" + (body or "（該当する行はありません）")


def t_health_report(vm=None, include_acked=False):
    d = api("/api/health")
    run = d.get("run")
    st = d.get("status") or {}
    if not run:
        return "健康診断の結果がまだありません。refresh（what=health）で実行できます。"
    hs = hosts()
    only = resolve_vm(vm, hs)["id"] if vm else None
    out = [f"健康診断 {run['run_at']}（{st.get('schedule', '')}、実行中: {'はい' if st.get('running') else 'いいえ'}）"]
    out.append("■ VM の資源")
    for hid, x in run["hosts"].items():
        if only and hid != only:
            continue
        if x.get("error"):
            out.append(f"  {ip_of(hid, hs)}: 取得失敗 {x['error']}")
            continue
        dk, m = x.get("disk") or {}, x.get("mem") or {}
        disk = f"ディスク {dk['used'] / dk['size']:.0%}（空き {dk['free'] / 1e9:.0f} GB）" if dk.get("size") else "ディスク -"
        mem = f"メモリ空き {m.get('avail', 0) / 1e9:.1f}/{m.get('total', 0) / 1e9:.1f} GB" if m else "メモリ -"
        swap = (f"swap {m['swap_used'] / m['swap_total']:.0%}（{m['swap_used'] / 1e9:.1f} GB）" if m.get("swap_total") else "swap なし")
        out.append(f"  {ip_of(hid, hs)}: {disk}、{mem}、{swap}、load {x.get('load')}、CPU {x.get('cpus')}、"
                   f"OOM（7 日）{x.get('kernel_oom_7d')}、稼働 {int((x.get('uptime_s') or 0) / 86400)} 日")
        if x.get("swap_procs"):
            out.append("    swap を多く使うプロセス: " + "、".join(
                f"{p.get('container') or p.get('proc')}（{p.get('proc')}）{(p.get('swap') or 0) / 1e9:.1f} GB" for p in x["swap_procs"][:5]))
    fs = [f for f in run["findings"] if (not only or f["host"] == only) and (include_acked or not f.get("ack"))]
    acked = sum(1 for f in run["findings"] if f.get("ack") and (not only or f["host"] == only))
    out.append(f"■ 指摘 {len(fs)} 件" + (f"（既知として隠した {acked} 件は include_acked=true で表示）" if acked and not include_acked else ""))
    for sev in ("high", "mid", "low"):
        for f in [f for f in fs if f["sev"] == sev]:
            line = f"  [{SEV_JA.get(sev, sev)}]{'[新規]' if f.get('new') else ''} {f.get('host_label') or ip_of(f['host'], hs)} / {f.get('target') or '-'}: {f['title']}"
            out.append(line)
            if f.get("detail"):
                out.append(f"      {redact(f['detail'])[:400]}")
            for ev in (f.get("evidence") or [])[:2]:
                out.append(f"      例: {redact(str(ev))[:300]}")
            if f.get("ack"):
                out.append(f"      既知: {f['ack']}")
    if run.get("resolved"):
        out.append(f"■ 前回から解消 {len(run['resolved'])} 件")
    return "\n".join(out)


def t_usage_summary(vm=None):
    d = api("/api/access/summary")
    hs = hosts()
    only = resolve_vm(vm, hs)["id"] if vm else None
    out = ["ログから推定した利用状況（過去 30 日。操作 = API など実際の利用、ページ = 画面表示・静的ファイル）"]
    for hid, h in d["hosts"].items():
        if only and hid != only:
            continue
        out.append(f"■ {h.get('ip') or ip_of(hid, hs)}（集計 {h.get('updated') or '-'}）")
        for p in h.get("projects", []):
            name = p["title"] + (f"（compose: {p['project']}）" if p.get("project") and p["project"] != p["title"] else "")
            dom = f" ドメイン {', '.join(p['routes'][:4])}" if p.get("routes") else ""
            out.append(f"  [{p['verdict_label']}] {name}: 操作 {num(p.get('app30', 0))}、ページ {num(p.get('page30', 0))}、"
                       f"直近 14 日で操作のあった日 {p.get('act14', 0)}、最後の操作 {p.get('last_app') or '-'}{dom}")
    st = d.get("status") or {}
    if st.get("running"):
        out.append("（いま集計中です）")
    return "\n".join(out)


def _series_lines(series, days):
    rows = [r for r in series[-days:] if any(r[1:])]
    if not rows:
        return ["  （記録なし）"]
    out = []
    for r in rows:
        line = f"  {r[0]}: ログ {num(r[1])}、操作 {num(r[2])}、ページ {num(r[3])}、エラー・探査 {num(r[4])}、内部 {num(r[5])}、IP {r[6]}"
        if len(r) >= 10 and any(r[1:4]):
            line += f"、5xx {num(r[7])}、1 秒以上 {num(r[8])}"
        out.append(line)
    return out


def t_container_access(vm, container, days=30):
    h = resolve_vm(vm)
    d = api("/api/access", {"host": h["id"], "target": container})
    days = max(1, min(int(days), 90))
    out = [f"{h['host']} / {d['name']}（{d.get('title') or d.get('project') or '-'}）日別（記録のある日だけ、直近 {days} 日）"]
    if not d.get("req_seen"):
        out.append("  ※ このコンテナはアクセスをログに出さないため、ログの行数しか分かりません")
    out += _series_lines(d["series"], days)
    if d.get("top"):
        out.append("よく呼ばれた操作: " + "、".join(f"{p}（{num(c)}）" for p, c in d["top"][:10]))
    for dm in d.get("domains") or []:
        out.append(f"ドメイン {dm['host']}（traefik のアクセスログ）:")
        qa = dm.get("quality") or {}
        if qa.get("req7"):
            out.append(f"  直近 7 日: 要求 {num(qa['req7'])}、5xx {num(qa.get('e5xx7', 0))}（{qa.get('rate5xx', 0):.1%}）、"
                       f"平均応答 {num(qa.get('avg_ms') or 0)} ms、1 秒以上 {num(qa.get('slow7', 0))}")
        out += _series_lines(dm["series"], days)
        if dm.get("top"):
            out.append("  よく呼ばれた操作: " + "、".join(f"{p}（{num(c)}）" for p, c in dm["top"][:10]))
    return "\n".join(out)


def t_code_doc(vm, project):
    h = resolve_vm(vm)
    try:
        d = api("/api/doc", {"host": h["id"], "project": project})
    except ToolError as e:
        if "404" in str(e):
            return f"{h['host']} の {project} のコード説明はまだ生成されていません。"
        raise
    text = f"# {project}（{h['host']}）\n\n## コードの説明\n{d.get('code', '')}\n\n## システムの機能\n{d.get('features', '')}"
    return text


def _wait(status_path, wait):
    t0 = time.time()
    while time.time() - t0 < wait:
        st = api(status_path)
        if not st.get("running"):
            return st, True
        time.sleep(3)
    return api(status_path), False


def t_refresh(what, vm=None, wait_seconds=120):
    wait = max(0, min(int(wait_seconds), 600))
    if what == "discover":
        hid = resolve_vm(vm)["id"] if vm else "all"
        r = api("/api/discover", {"host": hid}, method="POST", timeout=300)["results"]
        hs = hosts()
        return "\n".join(f"{ip_of(x['host'], hs)}: " + (f"OK コンテナ {x.get('containers')} 個、変化 {len(x.get('changes') or [])} 件"
                                                       + ("".join(f"\n  - {c}" for c in (x.get('changes') or [])[:20]))
                                                       if x.get("ok") else f"失敗 {x.get('error')}") for x in r)
    paths = {"health": ("/api/health/run", "/api/health/status", "health_report"),
             "usage": ("/api/access/run", "/api/access/status", "usage_summary"),
             "metrics": ("/api/metrics/run", "/api/metrics/status", "metrics")}
    if what not in paths:
        raise ToolError(f"what は health / usage / metrics / discover のどれか: {what!r}")
    run, stp, nxt = paths[what]
    try:
        api(run, method="POST")
        msg = "開始しました"
    except ToolError as e:
        if "409" not in str(e):
            raise
        msg = "すでに実行中でした"
    st, done = _wait(stp, wait)
    prog = st.get("progress") or {}
    hs = hosts()
    lines = [f"{what}: {msg}。" + ("完了しました。" if done else f"{wait} 秒たってもまだ実行中です（後でもう一度確認してください）。")]
    lines += [f"  {ip_of(k, hs)}: {v}" for k, v in prog.items()]
    if st.get("last_error"):
        lines.append(f"  エラー: {st['last_error']}")
    if done:
        lines.append(f"結果は {nxt} で見られます。")
    return "\n".join(lines)


def t_metrics(vm, container=None, days=7):
    h = resolve_vm(vm)
    days = max(1, min(int(days), 30))
    q = {"host": h["id"], "days": days}
    if container:
        q["container"] = container
    d = api("/api/metrics", q)
    out = []
    if container:
        pts = d.get("points") or []
        out.append(f"{h['host']} / {container} の資源（過去 {days} 日・{len(pts)} 回の計測）")
        if pts:
            cpu = [p[1] for p in pts]
            mem = [p[2] for p in pts]
            out.append(f"  CPU %: 平均 {sum(cpu) / len(cpu):.1f}、最大 {max(cpu):.1f}")
            out.append(f"  メモリ: 最初 {mem[0] / 1e6:,.0f} MB → 最後 {mem[-1] / 1e6:,.0f} MB（最大 {max(mem) / 1e6:,.0f} MB）")
    else:
        pts = d.get("host") or []
        out.append(f"{h['host']} の資源（過去 {days} 日・{len(pts)} 回の計測、{d.get('interval_min')} 分ごと）")
        for i, label in ((1, "CPU %"), (2, "メモリ %"), (3, "swap %"), (4, "ディスク %")):
            v = [p[i] for p in pts if p[i] is not None]
            if v:
                out.append(f"  {label}: 最初 {v[0]:.1f} → 最後 {v[-1]:.1f}（最小 {min(v):.1f}、最大 {max(v):.1f}）")
    tr = d.get("trends") or {}
    for g in tr.get("growth") or []:
        out.append(f"  ⚠ {g['container']} のメモリが増え続けています: 1 日あたり {g['per_day'] / 1e6:,.0f} MB、"
                   f"{g['days']} 日で {g['rise'] / 1e9:.1f} GB 増、いま {g['now'] / 1e9:.1f} GB")
    dk = tr.get("disk")
    if dk:
        out.append(f"  ディスクの見通し: いま {dk['pct']:.0f}%、1 日あたり +{dk['per_day']} ポイント、約 {dk['days_left']} 日で満杯")
    if len(out) == 1:
        out.append("  （まだ計測がありません。refresh（what=metrics）で計測できます）")
    return "\n".join(out)


def t_domains(vm=None):
    d = api("/api/health")
    run = d.get("run") or {}
    hs = hosts()
    only = resolve_vm(vm, hs)["id"] if vm else None
    rows = [x for x in run.get("domains") or [] if not only or x.get("host") == only]
    if not rows:
        return "ドメインの確認結果がありません（健康診断のときに確認します。refresh（what=health））。"
    dns = {"ok": "この VM", "other": "別の IP", "cdn": "CDN 経由", "none": "名前解決できない"}
    out = [f"ドメインの状態（健康診断 {run.get('run_at')}）"]
    for x in sorted(rows, key=lambda x: (x.get("cert_days") is None, x.get("cert_days") or 0)):
        cert = f"証明書あと {x['cert_days']} 日" if x.get("cert_days") is not None else "証明書 -"
        http = f"HTTPS {x.get('http_status') or '失敗'}" + (f"（{x['ms']} ms）" if x.get("ms") else "")
        out.append(f"  {x['domain']}: DNS {dns.get(x.get('dns'), x.get('dns'))}、{cert}、{http}"
                   f"（{ip_of(x.get('host'), hs)} / {x.get('container') or '-'}）")
    return "\n".join(out)


def t_probers():
    d = api("/api/probers")
    rows = d.get("rows") or []
    if not rows:
        return "探査（存在しないパスへの要求）の記録がありません。"
    out = [f"複数の VM を探っている IP（{d.get('since')} 以降の traefik ログ、上位 {min(len(rows), 30)}）"]
    for r in rows[:30]:
        out.append(f"  {r['ip']}: {num(r['count'])} 回、VM {len(r['vms'])} 台（{', '.join(r['vms'])}）")
    return "\n".join(out)


def _gcp_ready():
    st = api("/api/gcp/status")
    if not st.get("signed_in"):
        raise ToolError("Google Cloud にログインしていません。ユーザーにターミナルで python3 hostctl.py gcp login を実行してもらってください"
                        + (f"（{st['error']}）" if st.get("error") else ""))
    return st


def t_gcp_projects():
    st = _gcp_ready()
    ps = api("/api/gcp/projects", timeout=60)["projects"]
    out = [f"見えるプロジェクト {len(ps)} 件（{'読み取り専用' if st.get('readonly') else '操作可'}）"]
    out += [f"  {p['id']}（{p.get('name') or '-'}）" for p in ps]
    return "\n".join(out)


def t_gcp_inventory(project):
    _gcp_ready()
    d = api("/api/gcp/inventory", {"project": project}, timeout=120)
    out = [f"■ {project}"]
    sev = {"high": "要対応", "mid": "要確認", "low": "参考"}
    for f in d.get("findings") or []:
        out.append(f"  [{sev.get(f['sev'], f['sev'])}] {f['target']}: {f['title']}")
    sec = (("vms", "Compute Engine VM", lambda v: f"{v['name']}（{v['zone']}・{v['machine']}）{v['status']} 外部 IP {', '.join(v['external_ip']) or 'なし'}"),
           ("run", "Cloud Run", lambda r: f"{r['name']}（{r['region']}）{'準備完了' if r.get('ready') else '未準備'}・{'公開' if r.get('public') else '認証あり'} {r.get('url') or ''}"),
           ("sql", "Cloud SQL", lambda s: f"{s['name']}（{s.get('version')}・{s.get('tier')}）{s.get('state')}/{s.get('activation')} バックアップ {'有効' if s.get('backups') else '無効'}"),
           ("buckets", "Cloud Storage", lambda b: f"gs://{b['name']}（{b.get('location')}・{b.get('class')}）{'公開' if b.get('public') else '非公開'}"))
    errs = d.get("errors") or {}
    for key, title, fmt in sec:
        if key in errs:
            out.append(f"[{title}] 取得できません: {errs[key].get('message') or errs[key]}")
            continue
        rows = d.get(key) or []
        out.append(f"[{title}] {len(rows)} 件")
        out += ["  " + fmt(x) for x in rows]
    return "\n".join(out)


def t_gcp_logs(project, kind, name, instance_id=None, severity=None, hours=24, max_lines=200):
    _gcp_ready()
    q = {"project": project, "kind": kind, "name": name, "hours": max(1, min(int(hours), 720))}
    if instance_id:
        q["id"] = instance_id
    if severity:
        q["severity"] = severity
    if kind == "vm" and not instance_id:
        raise ToolError("kind=vm のときは instance_id（gcp_inventory には出ないため、VM の数値 ID）が必要です")
    lines = api("/api/gcp/logs", q, timeout=90)["lines"]
    cap = max(1, min(int(max_lines), 1000))
    shown = lines[-cap:]
    head = f"{project} / {kind} {name}: 過去 {q['hours']} 時間 {len(lines)} 行" + (f"、最後の {len(shown)} 行" if len(shown) < len(lines) else "")
    return head + "\n" + ("\n".join(redact(l)[:2000] for l in shown) or "（該当するログはありません）")


def t_gcp_action(project, kind, action, name, confirm, zone=None):
    _gcp_ready()
    d = api("/api/gcp/action", method="POST", timeout=120,
            body={"project": project, "kind": kind, "action": action, "name": name, "zone": zone or "", "confirm": confirm})
    return f"{project} / {kind} {name} の {action} を要求しました（operation {d.get('operation')}、状態 {d.get('status')}）。完了は gcp_inventory で確かめてください。"


VM = {"type": "string", "description": "VM の IP（例 203.0.113.10）。id や hostname でも可"}
PROJECT = {"type": "string", "description": "Google Cloud のプロジェクト ID（gcp_projects の値）"}
TOOLS = [
    ("list_vms", t_list_vms, "登録済みの VM と、ログを読める対象（コンテナ・systemd サービス・ログファイル）の一覧。"
     "vm を指定するとイメージ・再起動回数・公開ポートも出す。",
     {"vm": VM}, [], True),
    ("read_logs", t_read_logs, "VM 上の 1 つの対象（コンテナ名・systemd のユニット名・/var/log のパス）の直近のログを読む。"
     "grep（正規表現・大文字小文字を区別しない）や errors_only でエラー・警告らしい行だけに絞れる。秘密情報らしい値は伏せ字。",
     {"vm": VM, "target": {"type": "string", "description": "list_vms に出る名前そのまま（例 web-app、docker.service、/var/log/syslog）"},
      "lines": {"type": "integer", "description": "VM から取る行数（100/500/2000/5000 に切り上げ）。既定 500", "default": 500},
      "grep": {"type": "string", "description": "この正規表現に合う行だけ返す"},
      "errors_only": {"type": "boolean", "description": "error・fatal・exception・warn などを含む行だけ返す", "default": False},
      "max_lines": {"type": "integer", "description": "返す最大行数（最後の N 行）。既定 200、最大 1000", "default": 200},
      "since": {"type": "string", "description": "この時刻以降（例 2h、3d、2026-01-31T09:00+09:00）。docker と journal だけ"},
      "until": {"type": "string", "description": "この時刻まで（since と同じ形式）。docker と journal だけ"}},
     ["vm", "target"], True),
    ("health_report", t_health_report, "最新の健康診断（毎日自動）: VM ごとのディスク・メモリ・swap・OOM と、要対応・要確認の指摘の一覧。",
     {"vm": VM, "include_acked": {"type": "boolean", "description": "「既知」にした指摘も出す", "default": False}}, [], True),
    ("usage_summary", t_usage_summary, "ログ（アプリと traefik のアクセスログ）から推定した、compose（システム）ごとの利用状況と判定（利用あり・たまに利用・利用の跡なし など）。",
     {"vm": VM}, [], True),
    ("container_access", t_container_access, "1 つのコンテナの日別アクセス件数（操作・ページ・エラー/探査・IP 数）、よく呼ばれた操作、traefik のドメイン別件数。",
     {"vm": VM, "container": {"type": "string", "description": "コンテナ名"},
      "days": {"type": "integer", "description": "直近何日分（最大 90）。既定 30", "default": 30}}, ["vm", "container"], True),
    ("metrics", t_metrics, "VM（または 1 つのコンテナ）の CPU・メモリ・swap・ディスクの推移（定期計測）と、メモリの増え続け・ディスクの残り日数の見通し。",
     {"vm": VM, "container": {"type": "string", "description": "コンテナ名（省略すると VM 全体）"},
      "days": {"type": "integer", "description": "直近何日分（最大 30）。既定 7", "default": 7}}, ["vm"], True),
    ("domains", t_domains, "traefik などに設定されたドメインの DNS（この VM を向いているか）・証明書の残り日数・HTTPS の応答。",
     {"vm": VM}, [], True),
    ("probers", t_probers, "複数の VM に、存在しないパス（.env や wp-admin など）を探りに来ている IP の一覧。", {}, [], True),
    ("gcp_projects", t_gcp_projects, "ログインした Google アカウントで見える Google Cloud のプロジェクト一覧。", {}, [], True),
    ("gcp_inventory", t_gcp_inventory, "1 つのプロジェクトの Compute Engine VM・Cloud Run・Cloud SQL・Cloud Storage の一覧と、公開しすぎ・バックアップなしなどの指摘。",
     {"project": PROJECT}, ["project"], True),
    ("gcp_logs", t_gcp_logs, "Cloud Logging から、Cloud Run サービス・Cloud SQL インスタンス・VM のログを読む。",
     {"project": PROJECT, "kind": {"type": "string", "enum": ["run", "sql", "vm"]},
      "name": {"type": "string", "description": "サービス名・インスタンス名"},
      "instance_id": {"type": "string", "description": "kind=vm のときの VM の数値 ID"},
      "severity": {"type": "string", "enum": ["WARNING", "ERROR"], "description": "この重大度以上だけ"},
      "hours": {"type": "integer", "default": 24}, "max_lines": {"type": "integer", "default": 200}},
     ["project", "kind", "name"], True),
    ("gcp_action", t_gcp_action, "Google Cloud の VM を起動・停止・強制再起動（start/stop/reset）、Cloud SQL を起動・停止・再起動（start/stop/restart）する。"
     "ユーザーのクラウドを変更する。ユーザーが対象と操作を明示し、実行を確認したときだけ使う。confirm には資源の名前をそのまま入れる。",
     {"project": PROJECT, "kind": {"type": "string", "enum": ["vm", "sql"]},
      "action": {"type": "string", "enum": ["start", "stop", "reset", "restart"]},
      "name": {"type": "string"}, "zone": {"type": "string", "description": "kind=vm のときのゾーン"},
      "confirm": {"type": "string", "description": "確認のため name と同じ文字列"}},
     ["project", "kind", "action", "name", "confirm"], False),
    ("code_doc", t_code_doc, "ビューアで生成済みの、compose プロジェクトのコード説明と機能説明（Markdown）。",
     {"vm": VM, "project": {"type": "string", "description": "compose のプロジェクト名（list_vms の compose: の値）"}}, ["vm", "project"], True),
    ("refresh", t_refresh, "ビューアに再収集させる（VM へは読み取りの SSH だけ）。health = 健康診断、usage = アクセス集計、"
     "metrics = 資源の計測、discover = 対象一覧の再調査（コンテナが増減したとき）。完了まで最大 wait_seconds 秒待つ。",
     {"what": {"type": "string", "enum": ["health", "usage", "metrics", "discover"]}, "vm": dict(VM, description="discover だけで使う。省略時は全 VM"),
      "wait_seconds": {"type": "integer", "default": 120}}, ["what"], False),
]
BY_NAME = {t[0]: t for t in TOOLS}


def tool_list():
    out = []
    for name, _, desc, props, req, ro in TOOLS:
        gcp = name.startswith("gcp_")
        out.append({"name": name, "description": desc,
                    "inputSchema": {"type": "object", "properties": props, "required": req, "additionalProperties": False},
                    "annotations": {"readOnlyHint": ro, "destructiveHint": name == "gcp_action",
                                    "idempotentHint": name != "gcp_action", "openWorldHint": gcp}})
    return out


def call_tool(name, args):
    if name not in BY_NAME:
        return {"content": [{"type": "text", "text": f"不明なツール: {name}"}], "isError": True}
    _, fn, _, props, req, _ = BY_NAME[name]
    args = {k: v for k, v in (args or {}).items() if k in props and v is not None}
    miss = [r for r in req if r not in args]
    if miss:
        return {"content": [{"type": "text", "text": f"必須の引数がありません: {miss}"}], "isError": True}
    try:
        text = fn(**args)
        err = False
    except ToolError as e:
        text, err = str(e), True
    except Exception as e:  # noqa: BLE001
        text, err = f"{type(e).__name__}: {e}", True
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + f"\n…（{len(text) - MAX_TEXT} 文字を省略。grep や max_lines で絞ってください）"
    return {"content": [{"type": "text", "text": text}], "isError": err}


# ---------------------------------------------------------------- JSON-RPC（stdio）

def handle(msg):
    mid, method = msg.get("id"), msg.get("method")
    if method == "initialize":
        ver = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
        res = {"protocolVersion": ver, "capabilities": {"tools": {"listChanged": False}},
               "serverInfo": {"name": "vm-log-viewer", "version": "1.0.0"}, "instructions": INSTRUCTIONS}
    elif method == "ping":
        res = {}
    elif method == "tools/list":
        res = {"tools": tool_list()}
    elif method == "tools/call":
        p = msg.get("params") or {}
        res = call_tool(p.get("name"), p.get("arguments"))
    elif mid is None:
        return None
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return None if mid is None else {"jsonrpc": "2.0", "id": mid, "result": res}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as e:
            out = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {e}"}}
        else:
            batch = msg if isinstance(msg, list) else [msg]
            res = [r for r in (handle(m) for m in batch) if r]
            out = (res if isinstance(msg, list) else res[0]) if res else None
        if out:
            sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()

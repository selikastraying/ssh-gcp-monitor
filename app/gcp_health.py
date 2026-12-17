"""
健康診断の Google Cloud の分。ログインしているときだけ、見えるプロジェクトを読み取りだけで調べる。

1 プロジェクトにつき: 資源の一覧（4 API）、直近 24 時間のエラーらしいログ（Cloud Logging）、
Compute Engine のメモリ・ディスク使用率（Cloud Monitoring。Ops Agent がある VM だけ）。
指摘は VM の健康診断と同じ形（host は "gcp:<プロジェクト>"、target は資源の名前、kind は gce / run / sql / gcs）。
"""
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import gcp
from common import log

MAX_PROJECTS = 30
LOG_LIMIT = 2000
TOP = 15
# VM 側（health_remote.py）と同じ伏せ方で、エラー行を「型」にする
MASKS = [
    (re.compile(r"(token|key|secret|password|passwd|authorization|bearer|cookie)([=:\" ]+)[^ &\",;]+", re.I), r"\1\2***"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "<EMAIL>"),
    (re.compile(r"\?[^ \"']*"), "?<Q>"),
    (re.compile(r"[A-Za-z0-9_\-]{24,}"), "<LONG>"),
    (re.compile(r"[0-9a-fA-F]{8,}"), "<H>"),
    (re.compile(r"[0-9]+"), "N"),
]
# syslog の先頭（"Dec 17 05:44:30 host prog[123]: "）は型にしない
SYSLOG_HEAD = re.compile(r"^(\w{3} +\d+ [\d:]+ \S+ |\d{4}-\d\d-\d\dT[\d:.+\-Z]+ \S+ )")
KIND_TITLE = {"gce": "Compute Engine", "run": "Cloud Run", "sql": "Cloud SQL", "gcs": "Cloud Storage"}


def mask(line):
    line = SYSLOG_HEAD.sub("", line)
    for rx, rep in MASKS:
        line = rx.sub(rep, line)
    return line[:170]


def scan_project(p):
    """1 プロジェクト分の結果（指摘の判断に使う生の値）。"""
    pid = p["id"]
    out = {"name": p.get("name") or pid, "resources": {}, "errors": {}, "warnings": []}
    try:
        inv = gcp.inventory(pid)
    except gcp.GcpError as e:
        out["error"] = str(e)
        return out
    gcp._inv_cache[pid] = (time.time(), inv)   # ログ画面の確認にも使う
    out["errors"] = inv["errors"]   # {一覧のキー: {"error":, "disabled": API が無効なら True}}
    for key, kind in (("vms", "gce"), ("run", "run"), ("sql", "sql"), ("buckets", "gcs")):
        for r in inv.get(key) or []:
            out["resources"][f"{kind}/{r['name']}"] = {"kind": kind, "name": r["name"], "state": _state(kind, r)}
    out["config"] = inv["findings"]
    # 資源ごとに、直近 24 時間のエラーらしいログを読んで「型」に数える（多いものは新しい側 2000 件まで）
    for key, kind in (("vms", "gce"), ("run", "run"), ("sql", "sql")):
        for r in inv.get(key) or []:
            if kind == "gce" and r.get("status") != "RUNNING":
                continue
            try:
                es = gcp.error_entries(pid, kind, r, limit=LOG_LIMIT)
            except gcp.GcpError as e:
                out["warnings"].append(f"Cloud Logging（{r['name']}）: {gcp.api_error(e).get('error')}")
                if e.status in (401, 403, 429):
                    break   # 同じ理由で続けても読めない
                continue
            if es:
                out["resources"][f"{kind}/{r['name']}"]["log"] = count_templates(es, truncated=len(es) >= LOG_LIMIT)
    if inv.get("vms"):
        try:
            latest = gcp.gce_latest(pid)
            ids = {v["id"]: v["name"] for v in inv["vms"]}
            for iid, vals in latest.items():
                if iid in ids:
                    out["resources"][f"gce/{ids[iid]}"]["usage"] = vals
        except gcp.GcpError as e:
            out["warnings"].append(f"Cloud Monitoring: {gcp.api_error(e).get('error')}")
    return out


def count_templates(es, truncated=False):
    """ログの一覧 → {"err": 行数, "top": [[型, 件数]...], "cats": {種類: [[型, 件数]...]}, "cat_n": {種類: 件数}}。
    スタックトレースなどの続きの行（空白で始まる行）は数えるが型にしない（VM 側と同じ）。"""
    c = Counter()
    err = 0
    for e in es:
        text = gcp.entry_text(e)
        err += 1
        if text[:1] in (" ", "\t") or not text.strip():
            continue
        c[mask(text)] += 1
    cats, cat_n = {}, Counter()
    for t, n in c.items():
        k = category(t)
        cats.setdefault(k, Counter())[t] += n
        cat_n[k] += n
    return {"err": err, "truncated": truncated, "top": c.most_common(TOP), "kinds": len(c),
            "cats": {k: v.most_common(5) for k, v in cats.items()}, "cat_n": dict(cat_n)}


def _state(kind, r):
    if kind == "gce":
        return r.get("status")
    if kind == "run":
        return "READY" if r.get("ready") == "CONDITION_SUCCEEDED" else (r.get("ready") or "UNKNOWN")
    if kind == "sql":
        return "STOPPED" if r.get("activation") == "NEVER" else r.get("state")
    return None


def judge(pid, cur, prev):
    """1 プロジェクト分の指摘。prev は前回の同じプロジェクトの結果（無ければ None）。"""
    hid = f"gcp:{pid}"
    F = []

    def add(sev, rule, kind, name, title, detail="", evidence=None):
        F.append({"sev": sev, "rule": rule, "host": hid, "host_label": f"☁ {cur['name']}", "kind": kind, "target": name,
                  "title": title, "detail": detail, "evidence": evidence or [], "key": f"{hid}|{rule}|{kind}/{name}"})

    if cur.get("error"):
        add("mid", "gcp_unreadable", "-", "-", "プロジェクトを読めませんでした", cur["error"])
        return F
    for w in cur.get("warnings") or []:
        add("low", "collect", "-", "-", "診断中の警告", w)
    # 一覧の設定の指摘（公開しすぎ・バックアップなし など）
    rules = {"バケットが誰でも読める": "gcs_public", "0.0.0.0/0": "sql_open", "自動バックアップ": "sql_backup",
             "外部 IP": "gce_external_ip", "認証なし": "run_public"}
    for f in cur.get("config") or []:
        t = f["target"]
        kind = "gcs" if t.startswith("gs://") else next((r["kind"] for r in cur["resources"].values() if r["name"] == t), "-")
        rule = next((v for k, v in rules.items() if k in f["title"]), "gcp_config")
        add(f["sev"], rule, kind, t[5:] if t.startswith("gs://") else t, f["title"])
    pres = (prev or {}).get("resources") or {}
    for key, r in cur["resources"].items():
        kind, name = r["kind"], r["name"]
        p = pres.get(key)
        if kind == "run" and r["state"] not in ("READY", None):
            add("mid", "run_not_ready", kind, name, f"Cloud Run が正常な状態ではありません（{r['state']}）")
        if kind == "sql" and r["state"] not in ("RUNNABLE", "STOPPED", None):
            add("mid", "sql_state", kind, name, f"Cloud SQL の状態: {r['state']}")
        if p and p.get("state") == "RUNNING" and r["state"] == "TERMINATED" and kind == "gce":
            add("low", "gce_stopped", kind, name, "前回は動いていた VM が停止しています")
        u = r.get("usage") or {}
        if u.get("disk") is not None and u["disk"] >= 80:
            add("high" if u["disk"] >= 90 else "mid", "disk", kind, name, f"ディスク使用率 {u['disk']}%（{u.get('disk_device') or '-'}）")
        if u.get("mem") is not None and u["mem"] >= 90:
            add("mid", "mem", kind, name, f"メモリ使用率 {u['mem']}%")
        lg = r.get("log")
        if not lg:
            continue
        cats, cat_n = lg.get("cats") or {}, lg.get("cat_n") or {}
        more = "以上" if lg.get("truncated") else ""
        ev = lambda rows, n=5: [f"{c}× {t}" for t, c in rows[:n]]   # noqa: E731
        if cats.get("compromise"):
            add("high", "compromise", kind, name, f"侵入の跡: 外部から実行されたコマンドの結果がログに出ています（1 日 {cat_n.get('compromise', 0)} 件{more}）",
                "公開を外し、この資源から読めた秘密情報を無効化してください。", ev(cats["compromise"]))
        if cats.get("oom"):
            add("mid", "oom_hint", kind, name, f"メモリ不足で処理が強制終了された跡（1 日 {cat_n.get('oom', 0)} 件{more}）", "", ev(cats["oom"], 3))
        auths = cat_n.get("auth", 0)
        if auths >= 20:
            add("mid", "auth_fail", kind, name, f"ログイン失敗が 1 日 {auths} 件{more}",
                "総当たりの可能性があります。公開範囲とパスワードを確認してください。", ev(cats["auth"], 3))
        app = cats.get("app") or []
        if p and p.get("log"):
            prev_t = {t for t, _ in p["log"].get("top") or []}
            new = [(t, c) for t, c in lg.get("top") or [] if t not in prev_t and category(t) == "app"]
            if new:
                add("mid", "new_error", kind, name, f"新しい種類のエラー {len(new)} 件", "前回の上位には無かった型です。", ev(new))
        tot = cat_n.get("app", 0)
        if tot >= 5:
            add("low", "app_error", kind, name, f"アプリのエラー行 1 日 {tot:,} 件{more}（{lg.get('kinds', 0)} 種類）", "", ev(app))
    return F


def category(t):
    from health import category as c   # health が gcp_health を読むので、ここで読む
    return c(t)


def run_all(prev_gcp, progress=lambda k, v: None):
    """ログインしていなければ {}。返り値 {project: 結果}。"""
    try:
        if not gcp.status().get("signed_in"):
            return {}
        ps = gcp.projects()[:MAX_PROJECTS]
    except gcp.GcpError as e:
        log("health", f"Google Cloud のプロジェクト一覧に失敗: {e}")
        return {"-": {"name": "Google Cloud", "error": str(e), "resources": {}}}

    def one(p):
        progress(f"gcp:{p['id']}", "実行中")
        r = scan_project(p)
        progress(f"gcp:{p['id']}", "失敗" if r.get("error") else "完了")
        return p["id"], r
    with ThreadPoolExecutor(max_workers=4) as ex:
        return dict(ex.map(one, ps))

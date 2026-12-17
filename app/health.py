"""
健康診断（読み取り専用・AI 不使用）。各 VM に health_remote.py を流し、ルールで判定して data/health/<run_id>.json に保存する。
公開ドメインの確認（domains.py）と資源の傾向（metrics.py）も合わせ、前回から新しく出た指摘は通知する（notify.py）。

  python3 app/health.py          1 回実行して要約を表示
  python3 app/health.py --show   最新の結果を表示
"""
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import access
import domains
import gcp_health
import metrics
import notify
from common import Job, data_path, load_hosts, log, now_iso, read_json, run_remote, write_json

HEALTH_DIR = data_path("health")
ACK_PATH = os.path.join(HEALTH_DIR, "acks.json")
KEEP_RUNS = 60
HOST_TIMEOUT = 1200
JOB = Job("健康診断")

SEV_ORDER = {"high": 0, "mid": 1, "low": 2}
DEV_SERVER = re.compile(r"\bvite\b(?!.*\bbuild\b)|\bnext dev\b|webpack(-dev-server| serve)|react-scripts start|\bng serve\b|"
                        r"\bnuxt dev\b|\bastro dev\b|\bflask run\b|manage\.py runserver|uvicorn .*--reload", re.I)
DB_IMAGE = re.compile(r"mysql|mariadb|postgres|mongo|redis|minio|chroma|elastic", re.I)
PROXY_IMAGE = re.compile(r"traefik|nginx|caddy|haproxy", re.I)
RISKY_PORTS = {"22": "SSH", "3389": "RDP", "5900": "VNC", "3306": "MySQL", "5432": "PostgreSQL",
               "6379": "Redis", "27017": "MongoDB", "9000": "MinIO API", "9001": "MinIO 管理画面",
               "8080": "管理画面（traefik ダッシュボード等）", "9200": "Elasticsearch", "8000": "Chroma/API"}
RISKY_IMAGES = {"grafana": "Grafana", "portainer": "Portainer", "pgadmin": "pgAdmin",
                "phpmyadmin": "phpMyAdmin", "adminer": "Adminer", "kibana": "Kibana"}
CAT_RULES = [
    ("compromise", re.compile(r"uid=N\(\w+\) gid=N|execSync\(|child_process|/proc/self/environ|base64 -d \| /bin/|"
                              r"===== /etc/|root:x:N:N:", re.I)),
    ("oom", re.compile(r"SIGKILL|out of memory|heap out of memory|OOMKilled", re.I)),
    ("auth", re.compile(r"failed to authenticate|password authentication failed|invalid password|authentication failed|"
                        r"too many consecutive|login failed|unauthorized", re.I)),
    ("probe", re.compile(r"unsupported frontend protocol|no PostgreSQL user name|Server Reference ID|Server Action|"
                         r"client hello|phpinfo|wp-login|/\.env|/\.git|invalid HTTP|bad request version|"
                         r"__vite-browser-external|import\.meta\.glob|/@fs/", re.I)),
    ("notfound", re.compile(r"NotFoundError|\b404\b|No such file or directory|favicon", re.I)),
]


# 指摘の種類ごとの対処（画面と MCP で、種類ごとに 1 回だけ出す）
HINTS = {
    "public_port": "クラウドのファイアウォール（セキュリティリスト・セキュリティグループなど）で閉じているかを確認し、不要なら 127.0.0.1 に限定してください。",
}

def category(tmpl):
    return next((name for name, rx in CAT_RULES if rx.search(tmpl)), "app")


def gb(n):
    return f"{(n or 0) / 1e9:.1f} GB"


def parse_ts(s):
    if not s or s.startswith("0001"):
        return None
    try:
        return datetime.fromisoformat(s[:19]).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# ---------------------------------------------------------------- 保存
def list_runs():
    if not os.path.isdir(HEALTH_DIR):
        return []
    return sorted((f[:-5] for f in os.listdir(HEALTH_DIR) if re.match(r"^\d{8}-\d{6}\.json$", f)), reverse=True)


def load_run(run_id):
    if not re.match(r"^\d{8}-\d{6}$", run_id or ""):
        return None
    return read_json(os.path.join(HEALTH_DIR, f"{run_id}.json"))


def latest():
    rid = next(iter(list_runs()), None)
    return load_run(rid) if rid else None


def load_acks():
    return read_json(ACK_PATH, {})


def save_ack(key, note, remove=False):
    acks = load_acks()
    if remove:
        acks.pop(key, None)
    else:
        acks[key] = {"note": (note or "")[:300], "at": now_iso()}
    write_json(ACK_PATH, acks, indent=1)


# ---------------------------------------------------------------- 判定
def judge(hid, cur, prev):
    """1 台分の結果から指摘の一覧を作る。prev は前回の同じ VM の結果。"""
    F = []

    def add(sev, rule, target, title, detail="", evidence=None):
        F.append({"sev": sev, "rule": rule, "host": hid, "target": target, "title": title, "detail": detail,
                  "evidence": evidence or [], "key": f"{hid}|{rule}|{target}"})

    if cur.get("error"):
        add("high", "unreachable", "-", "VM の診断に失敗しました", cur["error"])
        return F
    for e in cur.get("errors") or []:
        add("low", "collect", "-", "診断中の警告", e)

    disk = cur.get("disk") or {}
    if disk.get("size"):
        pct = round(disk["used"] * 100 / disk["size"])
        if pct >= 80:
            add("high" if pct >= 90 else "mid", "disk", "/", f"ディスク使用率 {pct}%（空き {gb(disk['free'])}）")
    mem = cur.get("mem") or {}
    if mem.get("total") and mem["avail"] / mem["total"] < 0.1:
        add("high", "mem", "-", f"メモリの空きが少ない（{gb(mem['avail'])} / {gb(mem['total'])}）")
    if mem.get("swap_total") and mem["swap_used"] / mem["swap_total"] >= 0.8:
        procs = [f"{p.get('container') or p['proc']}（{p['proc']}）: {gb(p['swap'])}" for p in cur.get("swap_procs") or []]
        add("mid", "swap", "-", f"swap がほぼ満杯（{gb(mem['swap_used'])} / {gb(mem['swap_total'])}）",
            "これ以上メモリが必要になると OOM で強制終了が起きます。swap を多く使っているもの:", procs[:5])
    if cur.get("kernel_oom_7d"):
        add("high", "kernel_oom", "-", f"7 日間にカーネルの OOM による強制終了 {cur['kernel_oom_7d']} 回")
    img = next((d for d in cur.get("docker_df") or [] if d["type"] == "Images"), None)
    if img and img["reclaimable"] >= 30e9:
        add("low", "images", "-", f"使われていない Docker イメージ {gb(img['reclaimable'])}",
            "`docker image prune -a` で消せます（消す前に必要なものがないか確認）")

    pcs = {c["name"]: c for c in (prev or {}).get("containers") or []}
    running_projects = {c["project"] for c in cur.get("containers") or [] if c["status"] == "running" and c.get("project")}
    now = parse_ts(cur.get("collected_at")) or datetime.now(timezone.utc)

    for c in cur.get("containers") or []:
        n = c["name"]
        p = pcs.get(n)
        if c["status"] != "running":
            fin = parse_ts(c.get("finished_at"))
            if c.get("oom_killed"):
                add("high", "oom", n, "メモリ不足で強制終了して止まっています", f"終了 {c.get('finished_at', '')[:19]}")
            elif c.get("project") in running_projects:
                add("mid", "stopped_in_project", n, f"同じシステム（{c['project']}）のほかのコンテナは動いているのに停止中",
                    f"終了 {str(c.get('finished_at'))[:19]}・終了コード {c.get('exit_code')}・再起動設定 {c.get('restart_policy') or '-'}")
            elif fin and now - fin < timedelta(days=2) and c.get("exit_code") not in (0, None):
                add("mid", "crashed", n, f"最近異常終了しました（終了コード {c.get('exit_code')}）", f"終了 {c['finished_at'][:19]}")
            continue

        risky = []
        for pt in c.get("ports") or []:
            if pt["host_ip"] not in ("0.0.0.0", "::", ""):
                continue
            cport = pt["container"].split("/")[0]
            if PROXY_IMAGE.search(c.get("image") or "") and cport in ("80", "443"):
                continue
            why = RISKY_PORTS.get(cport) or next((v for k, v in RISKY_IMAGES.items() if k in (c.get("image") or "").lower()), None)
            if DB_IMAGE.search(c.get("image") or "") and not why:
                why = "データベース"
            risky.append((f"{pt['host_port']}→{pt['container']}" + (f"（{why}）" if why else ""), bool(why)))
        risky = list(dict.fromkeys(risky))
        hi = [e for e, w in risky if w]
        lo = [e for e, w in risky if not w]
        lg = c.get("log") or {}
        cats = {}
        for t, cnt in lg.get("top") or []:
            cats.setdefault(category(t), []).append((t, cnt))
        probes = sum(cnt for _, cnt in cats.get("probe", []))
        auths = sum(cnt for _, cnt in cats.get("auth", []))
        if hi:
            ev = ([f"このコンテナのログに外部からの探査らしき行が 1 日 {probes} 件"] if probes else []) + \
                 ([f"ログイン失敗 1 日 {auths} 件"] if auths else [])
            add("high", "public_port", n, "管理用・DB 用のポートがインターネット側（0.0.0.0）に公開されています",
                "ポート: " + "、".join(hi), ev)
        if lo:
            add("low", "public_port_app", n, "アプリのポートを直接公開しています", "ポート: " + "、".join(lo))

        devp = [x for x in (c.get("procs") or [c.get("cmd") or ""]) if DEV_SERVER.search(x)]
        if devp and (c.get("routes") or hi or lo):
            add("high", "dev_server", n, "開発用サーバー（dev モード）が外部に公開されています",
                f"動いているプロセス: {devp[0]}。開発用サーバーは外部公開を想定しておらず、ソースやエラーの詳細を外に見せます。"
                "build したものを本番用の方法で配信してください。",
                [f"公開: {r}" for r in (c.get("routes") or [])] + [f"ポート: {e}" for e in hi + lo])
        if c.get("health") == "unhealthy":
            add("mid", "unhealthy", n, "ヘルスチェックが失敗しています", f"最後の結果: {c.get('health_output') or '（出力なし）'}")
        st = c.get("stats") or {}
        if st.get("mem_limit") and st.get("mem") and st["mem_limit"] < (mem.get("total") or 0) * 0.95 \
                and st["mem"] / st["mem_limit"] >= 0.85:
            add("mid", "mem_limit", n, f"メモリ上限の {round(st['mem'] * 100 / st['mem_limit'])}% を使用（{gb(st['mem'])} / {gb(st['mem_limit'])}）")

        if p:
            if (c.get("restart_count") or 0) > (p.get("restart_count") or 0):
                add("mid", "restarted", n, f"前回から自動再起動しました（再起動回数 {p.get('restart_count')} → {c.get('restart_count')}）",
                    f"起動 {str(c.get('started_at'))[:19]}")
            elif c.get("started_at") != p.get("started_at"):
                add("low", "recreated", n, "前回から起動し直されています（手動の再起動・再ビルドの可能性）",
                    f"起動 {str(p.get('started_at'))[:19]} → {str(c.get('started_at'))[:19]}")
            pl = (p.get("log") or {}).get("lines", 0)
            cl = lg.get("lines", 0)
            if pl >= 100 and cl == 0:
                add("mid", "silent", n, f"ログが止まりました（前回 1 日 {pl:,} 行 → 今回 0 行）", f"最後のログ: {lg.get('last_at') or '不明'}")
            elif max(pl, cl) >= 5000 and min(pl, cl) > 0 and (cl / pl >= 3 or pl / cl >= 3):
                add("low", "volume", n, f"ログの量が大きく変わりました（1 日 {pl:,} 行 → {cl:,} 行）")
        elif prev is not None:
            add("low", "new_container", n, "前回はなかったコンテナです", f"イメージ {c.get('image')}")

        comp = cats.get("compromise", [])
        if comp:
            add("high", "compromise", n, f"侵入の跡: 外部から実行されたコマンドの結果がログに出ています（1 日 {sum(x for _, x in comp)} 件）",
                "コンテナを止めるか公開を外し、このコンテナから読めた秘密情報（環境変数・.env）を無効化してください。",
                [f"{cnt}× {t}" for t, cnt in comp[:5]])
        oomh = cats.get("oom", [])
        if oomh:
            add("mid", "oom_hint", n, f"メモリ不足で処理が強制終了された跡（1 日 {sum(x for _, x in oomh)} 件）", "",
                [f"{cnt}× {t}" for t, cnt in oomh[:3]])
        if auths >= 20:
            add("high" if hi or lo else "mid", "auth_fail", n, f"ログイン失敗が 1 日 {auths} 件",
                "総当たりの可能性があります。公開範囲とパスワードを確認してください。",
                [f"{cnt}× {t}" for t, cnt in cats.get("auth", [])[:3]])
        app_err = cats.get("app", [])
        if p:
            prev_t = {t for t, _ in (p.get("log") or {}).get("top") or []}
            new = [(t, cnt) for t, cnt in app_err if t not in prev_t]
            if new:
                add("mid", "new_error", n, f"新しい種類のエラー {len(new)} 件", "前回の上位には無かった型です。",
                    [f"{cnt}× {t}" for t, cnt in new[:5]])
        tot = sum(cnt for _, cnt in app_err)
        if tot >= 5:
            add("low", "app_error", n, f"アプリのエラー行 1 日 {tot:,} 件（{len(app_err)} 種類）", "",
                [f"{cnt}× {t}" for t, cnt in app_err[:5]])

    tr = metrics.trends(hid)
    for g in tr["growth"]:
        add("mid", "mem_growth", g["container"], f"メモリが増え続けています（{g['days']} 日で +{gb(g['rise'])}、いま {gb(g['now'])}）",
            f"1 日あたり +{gb(g['per_day'])}。メモリリークや、キャッシュが上限なく増えている可能性があります。"
            "増え続けると swap を使い切り、OOM で強制終了されます。")
    if tr["disk"] and tr["disk"]["days_left"] < 30:
        d = tr["disk"]
        add("high" if d["days_left"] < 7 else "mid", "disk_trend", "/",
            f"このままだとディスクが約 {d['days_left']:.0f} 日で満杯になります（いま {d['pct']}%、1 日 +{d['per_day']}%）")
    return F


def summarize_containers(data):
    rows = []
    for c in data.get("containers") or []:
        lg = c.get("log") or {}
        cats = {}
        for t, cnt in lg.get("top") or []:
            cats[category(t)] = cats.get(category(t), 0) + cnt
        st = c.get("stats") or {}
        rows.append({"name": c["name"], "project": c.get("project"), "status": c["status"], "health": c.get("health"),
                     "started_at": c.get("started_at"), "restart_count": c.get("restart_count"),
                     "mem": st.get("mem"), "cpu": st.get("cpu"), "lines": lg.get("lines"), "err": lg.get("err"),
                     "warn": lg.get("warn"), "cats": cats, "last_at": lg.get("last_at"),
                     "public": sorted({p["host_port"] for p in c.get("ports") or [] if p["host_ip"] in ("0.0.0.0", "::", "")}),
                     "top": lg.get("top") or []})
    return rows


# ---------------------------------------------------------------- 実行
def run_host(hid, h):
    t0 = time.time()
    JOB.progress(hid, "実行中")
    data, err = run_remote(h, "health_remote.py", timeout=HOST_TIMEOUT)
    if err:
        JOB.progress(hid, "失敗")
        return {"error": err}
    if not isinstance(data.get("containers"), list) or not data.get("disk"):
        JOB.progress(hid, "失敗")
        return {"error": f"結果が空です: keys={sorted(data)} errors={data.get('errors')}"}
    data["elapsed"] = round(time.time() - t0, 1)
    JOB.progress(hid, f"完了（{data['elapsed']} 秒）")
    return data


def _domain_targets(hosts, results):
    out = []
    for hid, data in results.items():
        for c in data.get("containers") or []:
            if c["status"] == "running":
                out += [(d, hid, hosts[hid]["host"], c["name"]) for d in domains.hosts_from_rules(c.get("routes"))]
    return out


def run_all(hosts):
    def work():
        prev = latest()
        with ThreadPoolExecutor(max_workers=len(hosts) or 1) as ex:
            futs = {hid: ex.submit(run_host, hid, h) for hid, h in hosts.items()}
            results = {hid: f.result() for hid, f in futs.items()}
        findings = []
        for hid, data in results.items():
            pdata = (prev or {}).get("hosts", {}).get(hid)
            findings += judge(hid, data, None if not pdata or pdata.get("error") else pdata)
        JOB.progress("domains", "ドメインを確認中")
        doms = domains.check_all(_domain_targets(hosts, results))

        def add(hid, sev, rule, target, title, detail=""):
            findings.append({"sev": sev, "rule": rule, "host": hid, "target": target, "title": title, "detail": detail,
                             "evidence": [], "key": f"{hid}|{rule}|{target}"})
        domains.findings(doms, add, access.domain_hits)
        access.domain_findings(hosts, add)
        JOB.progress("domains", f"完了（{len(doms)} 件）")
        # Google Cloud（ログインしているときだけ）
        pg = (prev or {}).get("gcp") or {}
        gres = gcp_health.run_all(pg, JOB.progress)
        for pid, d in gres.items():
            pp = pg.get(pid)
            findings += gcp_health.judge(pid, d, None if not pp or pp.get("error") else pp)
        prev_keys = {f["key"] for f in (prev or {}).get("findings", [])}
        for f in findings:
            f["new"] = bool(prev) and f["key"] not in prev_keys
        keys = {f["key"] for f in findings}
        gone = [f for f in (prev or {}).get("findings", []) if f["key"] not in keys and f["sev"] in ("high", "mid")]
        findings.sort(key=lambda f: (SEV_ORDER[f["sev"]], not f["new"], f["host"], str(f["target"])))
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        run = {"run_id": run_id, "run_at": now_iso(), "previous": (prev or {}).get("run_id"),
               "summary": {hid: {"ip": hosts[hid]["host"], "label": hosts[hid]["host"], "error": d.get("error"), "elapsed": d.get("elapsed")}
                           for hid, d in results.items()},
               "findings": findings, "resolved": gone, "hosts": results, "domains": doms, "gcp": gres}
        for pid, d in gres.items():
            run["summary"][f"gcp:{pid}"] = {"ip": f"☁ {d.get('name') or pid}", "label": d.get("name") or pid, "gcp": True, "error": d.get("error")}
        write_json(os.path.join(HEALTH_DIR, f"{run_id}.json"), run)
        for old in list_runs()[KEEP_RUNS:]:
            os.remove(os.path.join(HEALTH_DIR, f"{old}.json"))
        try:
            notify.on_run(run, load_acks(), lambda hid: hosts.get(hid, {}).get("host") or run["summary"].get(hid, {}).get("ip", hid))
        except Exception as e:  # noqa: BLE001
            log("health", f"通知に失敗: {e}")
        log("health", f"run {run_id}: findings={len(findings)} domains={len(doms)}")
        return run
    return JOB.run(hosts, work)


def _short(f):
    """以前の結果の detail に付いていた対処の文（HINTS と同じもの）を外す。"""
    h = HINTS.get(f.get("rule"))
    d = f.get("detail") or ""
    return dict(f, detail=d[:-len(h) - 1]) if h and d.endswith("。" + h) else f


def view(run):
    acks = load_acks()
    out = {k: run.get(k) for k in ("run_id", "run_at", "previous", "summary", "resolved", "domains")}
    out["findings"] = [dict(_short(f), ack=acks.get(f["key"])) for f in run["findings"]]
    # 同じ種類の指摘に共通の対処は、指摘ごとではなく 1 回だけ出す
    out["hints"] = {r: HINTS[r] for r in dict.fromkeys(f["rule"] for f in run["findings"]) if r in HINTS}
    out["gcp"] = {pid: gcp_summary(d) for pid, d in (run.get("gcp") or {}).items()}
    out["hosts"] = {}
    for hid, d in run["hosts"].items():
        if d.get("error"):
            out["hosts"][hid] = {"error": d["error"]}
            continue
        out["hosts"][hid] = {k: d.get(k) for k in ("hostname", "uptime_s", "load", "cpus", "disk", "mem", "kernel_oom_7d",
                                                    "docker_df", "swap_procs", "errors", "elapsed")}
        out["hosts"][hid]["containers"] = summarize_containers(d)
    return out


def gcp_summary(d):
    """健康診断の画面のカード用: Google Cloud の 1 プロジェクトの数字。"""
    if d.get("error"):
        return {"name": d.get("name"), "error": d["error"]}
    rs = list((d.get("resources") or {}).values())
    by = {}
    for r in rs:
        by[r["kind"]] = by.get(r["kind"], 0) + 1
    # API が無効なだけ（使っていない）のものは数えず、権限が無くて読めないものだけ
    unreadable = [k for k, v in (d.get("errors") or {}).items() if v and not (isinstance(v, dict) and v.get("disabled"))]
    return {"name": d.get("name"), "count": by, "unreadable": unreadable,
            "running": sum(1 for r in rs if r["state"] in ("RUNNING", "READY", "RUNNABLE")),
            "err_lines": sum((r.get("log") or {}).get("err", 0) for r in rs), "warnings": d.get("warnings") or []}


def status():
    return dict(JOB.status(), runs=list_runs()[:KEEP_RUNS])


def start_scheduler(get_hosts, hour, after=None):
    """毎日 hour 時（LV_TZ）に実行し、続けて after を実行する。"""
    def loop():
        while True:
            now = datetime.now()
            nxt = now.replace(hour=hour, minute=0, second=0, microsecond=0)
            if nxt <= now:
                nxt += timedelta(days=1)
            time.sleep(max(30, (nxt - now).total_seconds()))
            for fn in (lambda: run_all(get_hosts()), after):
                if fn:
                    try:
                        fn()
                    except Exception as e:  # noqa: BLE001
                        log("health", f"定期実行に失敗: {e}")
    threading.Thread(target=loop, daemon=True).start()


def print_summary(run):
    print(f"# 健康診断 {run['run_id']}（前回 {run['previous'] or 'なし'}）")
    for hid, s in run["summary"].items():
        print(f"- {s['ip']}: {'失敗 ' + s['error'] if s['error'] else '完了 ' + str(s['elapsed']) + ' 秒'}")
    for f in run["findings"]:
        print(f"[{f['sev']}]{' 新' if f.get('new') else ''} {f['host']} / {f['target']}: {f['title']}")


if __name__ == "__main__":
    if "--show" in sys.argv:
        r = latest()
        print_summary(r) if r else print("まだ結果がありません")
    else:
        print_summary(run_all(load_hosts()))

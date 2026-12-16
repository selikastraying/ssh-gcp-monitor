"""
アクセス集計（読み取り専用・ログから推定）。各 VM に access_remote.py を流し、コンテナと traefik のドメインごとの
日別件数を data/access/<id>.json に貯める。2 回目からは前回の最終日の前日以降だけを取り直す。

  python3 app/access.py          1 回実行してシステムごとの判定を表示
  python3 app/access.py --show   保存済みの結果から判定だけ表示
"""
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from common import TZ_MIN, Job, data_path, load_hosts, load_names, log, now_iso, read_json, run_remote, today, write_json

FIRST_DAYS = 30
SHOW_DAYS = 30
KEEP_DAYS = 90
HOST_TIMEOUT = 1500
# 日ごとの値の並び（access_remote.py と同じ）。ドメインは後ろに 5xx・遅い応答・応答時間の合計が続く
F_LINES, F_APP, F_PAGE, F_MISS, F_INT, F_IPS, F_5XX, F_SLOW, F_MS = range(9)
WIDTH = 9
INFRA_IMAGE = ("traefik", "nginx-proxy", "caddy", "haproxy")
VERDICT_ORDER = {"used": 0, "rare": 1, "idle": 2, "unknown": 3, "stopped": 4, "infra": 5}
JOB = Job("アクセス集計")


def day_list(n=SHOW_DAYS):
    t = today()
    return [(t - timedelta(days=i)).isoformat() for i in range(n - 1, -1, -1)]


def cache_path(hid):
    return data_path("access", f"{hid}.json")


def load_cache(hid):
    return read_json(cache_path(hid))


def project_title(names, hid, project):
    if not project:
        return "（compose 外）"
    return (names.get(hid) or {}).get(project) or project


def _merge_days(old, new, cut, keep_from):
    days = {d: v for d, v in (old or {}).items() if keep_from <= d < cut}
    days.update(new or {})
    return days


def run_host(hid, h):
    t0 = time.time()
    cache = load_cache(hid) or {"containers": {}}
    last = cache.get("last_day")
    since = (datetime.strptime(last, "%Y-%m-%d").date() - timedelta(days=1)) if last else today() - timedelta(days=FIRST_DAYS - 1)
    JOB.progress(hid, f"実行中（{since.isoformat()} 以降）")
    data, err = run_remote(h, "access_remote.py", since.isoformat(), timeout=HOST_TIMEOUT, env=f"LV_TZ_OFFSET_MIN={TZ_MIN}")
    if err:
        JOB.progress(hid, "失敗")
        return err
    got = data.get("containers")
    if not isinstance(got, dict) or not got:
        JOB.progress(hid, "失敗")
        return f"結果が空です: containers={str(got)[:100]} errors={data.get('errors')}"

    cut = since.isoformat()
    keep_from = (today() - timedelta(days=KEEP_DAYS)).isoformat()
    old = cache.get("containers", {})
    merged = {}
    for name in set(old) | set(got):
        o, n = old.get(name) or {}, got.get(name)
        if n:
            c = {k: n.get(k) for k in ("project", "service", "status", "image", "finished_at", "routes", "top", "truncated")}
            c["req_seen"] = bool(n.get("req_seen") or o.get("req_seen"))
            c["removed"] = False
        else:
            c = dict(o, removed=True)
        c["days"] = _merge_days(o.get("days"), (n or {}).get("days"), cut, keep_from)
        merged[name] = c
    doms, od, gd = {}, cache.get("domains") or {}, data.get("domains") or {}
    for host in set(od) | set(gd):
        o, n = od.get(host) or {}, gd.get(host)
        doms[host] = {"days": _merge_days(o.get("days"), (n or {}).get("days"), cut, keep_from),
                      "top": (n or o).get("top") or [], "via": (n or o).get("via")}
    out = {"host": hid, "ip": h["host"], "updated": now_iso(), "since": cut,
           "first_day": min([d for c in merged.values() for d in c["days"]] or [cut]),
           "last_day": today().isoformat(), "errors": data.get("errors") or [], "containers": merged, "domains": doms,
           "probers": data.get("probers") or []}
    write_json(cache_path(hid), out)
    JOB.progress(hid, f"完了（{round(time.time() - t0, 1)} 秒・{len(got)} 個）")
    return None


def run_all(hosts):
    def work():
        with ThreadPoolExecutor(max_workers=len(hosts) or 1) as ex:
            errs = {hid: f.result() for hid, f in {hid: ex.submit(run_host, hid, h) for hid, h in hosts.items()}.items()}
        errs = {k: v for k, v in errs.items() if v}
        if errs:
            JOB.state["last_error"] = "; ".join(f"{hosts[k]['host']}: {v}" for k, v in errs.items())
        log("access", f"done errors={errs}")
        return errs
    return JOB.run(hosts, work)


def status():
    return JOB.status()


# ---------------------------------------------------------------- 判定
def series(days, keys=None):
    """[日付, 行数, 操作, ページ, 探査, 内部, IP数, 5xx, 遅い, 応答ms合計] の並び。古い記録は 0 で埋める。"""
    return [[d] + (list(days.get(d) or []) + [0] * WIDTH)[:WIDTH] for d in (keys or day_list())]


def is_infra(c):
    return any(x in (c.get("image") or "").lower() for x in INFRA_IMAGE)


def first_index(ser, f):
    return next((i for i, r in enumerate(ser) if r[1 + f] > 0), None)


def verdict(ser, obs_from, all_stopped, infra, req_seen):
    """システム単位の判定。obs_from はアクセスを観測できている最初の日の位置（None = 観測できていない）。"""
    if infra:
        return "infra", "基盤（リバースプロキシ）"
    if all_stopped:
        return "stopped", "停止中"
    app30 = sum(r[1 + F_APP] for r in ser)
    fa = first_index(ser, F_APP)
    if fa is not None and (obs_from is None or fa < obs_from):
        obs_from = first_index(ser, F_LINES)
    if obs_from is None:
        if not req_seen:
            return "unknown", "判定できない（アクセスをログに出さない）"
        return "unknown", "判定できない（画面のコンテナがアクセスをログに出さない）"
    obs = len(ser) - obs_from
    note = f"（記録は {obs} 日分のみ）" if obs < 14 else ""
    window = min(14, obs)
    act = sum(1 for r in ser[-window:] if r[1 + F_APP] > 0)
    if app30 > 0:
        return ("used", "利用あり" + note) if act >= max(1, round(window * 0.3)) else ("rare", "たまに利用" + note)
    if obs < 3:
        return "unknown", f"記録を集め始めたところ（{obs} 日分）"
    return "idle", "利用の跡なし（探査・ページ表示のみ）" + note


def quality(ser):
    """ドメインの 5xx 率と平均応答時間（直近 7 日）。"""
    last = ser[-7:]
    served = sum(r[1 + F_APP] + r[1 + F_PAGE] for r in last)
    total = sum(r[1 + F_LINES] for r in last)
    e5 = sum(r[1 + F_5XX] for r in last)
    return {"req7": total, "e5xx7": e5, "rate5xx": round(100 * e5 / total, 2) if total else None,
            "avg_ms": round(sum(r[1 + F_MS] for r in last) / served) if served else None,
            "slow7": sum(r[1 + F_SLOW] for r in last)}


def domain_hits(hid, domain, days=3):
    """traefik がこのドメインで直近 days 日に受けた件数。記録がない（traefik のログが無効など）なら None。"""
    cache = load_cache(hid) or {}
    if not cache.get("domains"):
        return None
    dm = cache["domains"].get(domain)
    if not dm:
        return 0
    return sum(r[1 + F_LINES] for r in series(dm["days"], day_list(days)))


def domain_findings(hosts, add):
    """traefik の記録から、5xx の多いドメインと応答の遅いドメインを指摘する（直近 7 日）。"""
    for hid in hosts:
        for host, dm in ((load_cache(hid) or {}).get("domains") or {}).items():
            if host.startswith("("):
                continue
            q = quality(series(dm["days"]))
            if q["e5xx7"] >= 20 and (q["rate5xx"] or 0) >= 2:
                add(hid, "mid", "http_5xx_rate", host, f"{host} の 5xx が 7 日で {q['e5xx7']:,} 件（{q['rate5xx']}%）",
                    "traefik のアクセスログより。アプリのエラーかバックエンドの停止を確認してください。")
            if q["avg_ms"] and q["avg_ms"] >= 1500 and q["req7"] >= 100:
                add(hid, "low", "http_slow", host, f"{host} の平均応答 {q['avg_ms']:,} ms（7 日・1 秒以上 {q['slow7']:,} 件）")


def _combine(a, b, fn):
    return [[x[0]] + [fn(p, q) for p, q in zip(x[1:], y[1:])] for x, y in zip(a, b)]


def summary(hosts):
    names = load_names()
    keys = day_list()
    out = {}
    for hid, h in hosts.items():
        cache = load_cache(hid)
        if not cache:
            out[hid] = {"ip": h["host"], "error": "まだ集計していません"}
            continue
        projs = {}
        for name, c in cache["containers"].items():
            if not c.get("removed"):
                projs.setdefault(c.get("project") or "", []).append((name, c))
        plist = []
        for proj, items in projs.items():
            ser = [[d] + [0] * WIDTH for d in keys]
            for _, c in items:
                ser = _combine(ser, series(c["days"], keys), max)
            req_seen = any(c.get("req_seen") for _, c in items)
            all_stopped = all(c.get("status") != "running" for _, c in items)
            infra = bool(proj) and all(is_infra(c) for _, c in items)
            running = [c for _, c in items if c.get("status") == "running" and not is_infra(c)]
            entry = [c for c in running if c.get("routes")] or running
            obs_from = first_index(ser, F_LINES) if entry and all(c.get("req_seen") for c in entry) else None
            routes = sorted({r for _, c in items for r in (c.get("routes") or [])})
            dom_ser, dom_from = None, None
            if not infra:
                for host in routes:
                    dm = (cache.get("domains") or {}).get(host)
                    if not dm or not dm.get("days"):
                        continue
                    ds = series(dm["days"], keys)
                    dom_ser = ds if dom_ser is None else _combine(dom_ser, ds, lambda x, y: x + y)
                    fi = first_index(ds, F_LINES)
                    if fi is not None:
                        dom_from = fi if dom_from is None else min(dom_from, fi)
            if dom_ser:
                ser = _combine(ser, dom_ser, max)
                if dom_from is not None:
                    obs_from = dom_from if obs_from is None else min(obs_from, dom_from)
            code, label = verdict(ser, obs_from, all_stopped, infra, req_seen)
            plist.append({
                "project": proj or None, "title": project_title(names, hid, proj), "verdict": code, "verdict_label": label,
                "routes": routes, "observed": obs_from is not None or code in ("used", "rare"),
                "traefik_from": keys[dom_from] if dom_from is not None else None,
                "quality": quality(dom_ser) if dom_ser else None,
                "containers": [{"name": n, "status": c.get("status"), "req_seen": bool(c.get("req_seen")),
                                "app30": sum(v[F_APP] for d, v in c["days"].items() if d >= keys[0]),
                                "lines30": sum(v[F_LINES] for d, v in c["days"].items() if d >= keys[0])}
                               for n, c in sorted(items)],
                "app30": sum(r[1 + F_APP] for r in ser), "page30": sum(r[1 + F_PAGE] for r in ser),
                "miss30": sum(r[1 + F_MISS] for r in ser), "act14": sum(1 for r in ser[-14:] if r[1 + F_APP] > 0),
                "last_app": next((r[0] for r in reversed(ser) if r[1 + F_APP] > 0), None), "series": ser,
            })
        plist.sort(key=lambda p: (VERDICT_ORDER[p["verdict"]], p["title"].lower()))
        out[hid] = {"ip": h["host"], "updated": cache.get("updated"), "first_day": cache.get("first_day"),
                    "errors": cache.get("errors") or [], "projects": plist}
    return {"days": keys, "hosts": out}


def probers(hosts):
    """探査やエラーになる要求を送ってきた外部 IP（前回の集計で読んだ範囲）。複数の VM に来ている IP を上に。"""
    agg, since = {}, set()
    for hid, h in hosts.items():
        cache = load_cache(hid) or {}
        if cache.get("since"):
            since.add(cache["since"])
        for ip, cnt in cache.get("probers") or []:
            a = agg.setdefault(ip, {"ip": ip, "count": 0, "vms": []})
            a["count"] += cnt
            a["vms"].append(h["host"])
    rows = sorted(agg.values(), key=lambda a: (-len(a["vms"]), -a["count"]))
    return {"since": min(since) if since else None, "rows": rows[:100]}


def container(hid, name):
    cache = load_cache(hid)
    c = (cache or {}).get("containers", {}).get(name)
    if not c:
        return None
    doms = []
    names = c.get("routes") or []
    if is_infra(c):   # リバースプロキシ自身は、中継したドメインをすべて出す
        names = sorted(h for h, dm in (cache.get("domains") or {}).items() if dm.get("via") == name and not h.startswith("("))
    for h in names:
        dm = (cache.get("domains") or {}).get(h)
        if dm and dm.get("days"):
            ser = series(dm["days"])
            doms.append({"host": h, "series": ser, "top": dm.get("top") or [], "quality": quality(ser)})
    return {"name": name, "project": c.get("project"), "title": project_title(load_names(), hid, c.get("project")),
            "status": c.get("status"), "routes": c.get("routes") or [], "req_seen": bool(c.get("req_seen")),
            "top": c.get("top") or [], "truncated": c.get("truncated"), "updated": cache.get("updated"),
            "first_day": cache.get("first_day"), "series": series(c["days"]), "domains": doms}


def print_summary(s):
    for h in s["hosts"].values():
        print(f"\n## {h['ip']}  {h.get('error') or ''}")
        for p in h.get("projects", []):
            print(f"  [{p['verdict_label']}] {p['title']}  操作30日={p['app30']} 操作のあった日(14日)={p['act14']} "
                  f"最終操作={p['last_app'] or '-'}  {', '.join(p['routes'])[:60]}")


if __name__ == "__main__":
    hs = load_hosts()
    if "--show" not in sys.argv:
        print(run_all(hs))
    print_summary(summary(hs))

"""資源の推移。一定間隔で各 VM を計測し、data/metrics/<id>.json に貯める。増え続けるものを見つける。"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from common import Job, data_path, log, read_json, run_remote, write_json

INTERVAL_MIN = int(os.environ.get("LV_METRICS_MINUTES", "60"))
HOST_DAYS = 30
CONTAINER_DAYS = 14
# host の点: [時刻, CPU%, load1, メモリ使用%, swap 使用バイト, ディスク使用%, メモリ総量, swap 総量]
H_TS, H_CPU, H_LOAD, H_MEM, H_SWAP, H_DISK, H_MEMTOT, H_SWAPTOT = range(8)
JOB = Job("資源の計測")


def path(hid):
    return data_path("metrics", f"{hid}.json")


def load(hid):
    return read_json(path(hid), {"host": [], "containers": {}})


def sample(hid, h):
    data, err = run_remote(h, "metrics_remote.py", timeout=150)
    if err:
        JOB.progress(hid, "失敗")
        return err
    x = data.get("host") or {}
    if not x.get("mem_total") or not x.get("disk_size"):
        JOB.progress(hid, "失敗")
        return f"計測結果が空です: host={x}"
    ts = data["ts"]
    m = load(hid)
    m["host"].append([ts, x["cpu"], x["load1"], round(100 * (1 - x["mem_avail"] / x["mem_total"]), 1), x["swap_used"],
                      round(100 * x["disk_used"] / x["disk_size"], 1), x["mem_total"], x["swap_total"]])
    m["host"] = [p for p in m["host"] if p[0] >= ts - HOST_DAYS * 86400]
    for name, (cpu, mem) in (data.get("containers") or {}).items():
        m["containers"].setdefault(name, []).append([ts, cpu, mem])
    cut = ts - CONTAINER_DAYS * 86400
    m["containers"] = {k: [p for p in v if p[0] >= cut] for k, v in m["containers"].items()}
    m["containers"] = {k: v for k, v in m["containers"].items() if v}
    write_json(path(hid), m)
    JOB.progress(hid, f"完了（コンテナ {len(data.get('containers') or {})} 個）")
    return None


def sample_all(hosts):
    def work():
        with ThreadPoolExecutor(max_workers=len(hosts) or 1) as ex:
            errs = {hid: f.result() for hid, f in {hid: ex.submit(sample, hid, h) for hid, h in hosts.items()}.items()}
        errs = {k: v for k, v in errs.items() if v}
        if errs:
            JOB.state["last_error"] = "; ".join(f"{hosts[k]['host']}: {v}" for k, v in errs.items())
        return errs
    return JOB.run(hosts, work)


def start_scheduler(get_hosts):
    if INTERVAL_MIN <= 0:
        return

    def loop():
        time.sleep(60)
        while True:
            t0 = time.time()
            try:
                sample_all(get_hosts())
            except Exception as e:  # noqa: BLE001
                log("metrics", f"計測に失敗: {e}")
            time.sleep(max(60, INTERVAL_MIN * 60 - (time.time() - t0)))
    threading.Thread(target=loop, daemon=True).start()


def _fit(points):
    """[(日, 値)] の一次回帰。(傾き/日, 決定係数)。"""
    n = len(points)
    if n < 3:
        return 0.0, 0.0
    mx = sum(p[0] for p in points) / n
    my = sum(p[1] for p in points) / n
    sxx = sum((p[0] - mx) ** 2 for p in points)
    sxy = sum((p[0] - mx) * (p[1] - my) for p in points)
    syy = sum((p[1] - my) ** 2 for p in points)
    if sxx == 0 or syy == 0:
        return 0.0, 0.0
    return sxy / sxx, (sxy * sxy) / (sxx * syy)


def trends(hid, days=7):
    """増え続けるコンテナのメモリと、ディスクが満杯になるまでの見込み。"""
    m = load(hid)
    now = time.time()
    cut = now - days * 86400
    growth = []
    for name, pts in m["containers"].items():
        pts = [p for p in pts if p[0] >= cut]
        if len(pts) < 24 or pts[-1][0] - pts[0][0] < 2 * 86400:
            continue
        slope, r2 = _fit([((p[0] - cut) / 86400, p[2]) for p in pts])
        rise = pts[-1][2] - min(p[2] for p in pts)
        if slope >= 150e6 and r2 >= 0.7 and rise >= 1e9:
            growth.append({"container": name, "per_day": slope, "rise": rise, "now": pts[-1][2], "r2": round(r2, 2),
                           "days": round((pts[-1][0] - pts[0][0]) / 86400, 1)})
    disk = None
    hp = [p for p in m["host"] if p[0] >= cut]
    if len(hp) >= 24 and hp[-1][0] - hp[0][0] >= 2 * 86400:
        slope, r2 = _fit([((p[0] - cut) / 86400, p[H_DISK]) for p in hp])
        if slope > 0.2 and r2 >= 0.6:
            disk = {"pct": hp[-1][H_DISK], "per_day": round(slope, 2), "days_left": round((100 - hp[-1][H_DISK]) / slope, 1)}
    return {"growth": sorted(growth, key=lambda g: -g["per_day"]), "disk": disk}


def view(hid, container=None, days=7):
    m = load(hid)
    cut = time.time() - days * 86400
    if container:
        return {"container": container, "points": [p for p in m["containers"].get(container, []) if p[0] >= cut]}
    return {"host": [[p[H_TS], p[H_CPU], p[H_MEM], round(100 * p[H_SWAP] / p[H_SWAPTOT], 1) if p[H_SWAPTOT] else 0, p[H_DISK]]
                     for p in m["host"] if p[0] >= cut],
            "status": JOB.status(), "interval_min": INTERVAL_MIN}


def last_host(hid):
    m = load(hid)
    return m["host"][-1] if m["host"] else None

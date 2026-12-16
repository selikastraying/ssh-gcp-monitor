"""
VM 上で `python3 -` として実行する読み取り専用の計測。CPU・メモリ・swap・ディスクと、
コンテナごとの CPU・メモリを 1 回分だけ測って JSON で出す。
"""
import json
import os
import re
import subprocess
import time


def cpu_times():
    with open("/proc/stat") as f:
        v = [int(x) for x in f.readline().split()[1:]]
    idle = v[3] + (v[4] if len(v) > 4 else 0)
    return sum(v), idle


def meminfo():
    d = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            d[k] = int(v.split()[0]) * 1024
    return d


def size_bytes(s):
    m = re.match(r"([\d.]+)\s*([kKMGT]?i?B)", s or "")
    if not m:
        return 0
    mult = {"B": 1, "kB": 1e3, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12,
            "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3, "TiB": 1024 ** 4}.get(m.group(2), 1)
    return int(float(m.group(1)) * mult)


t1, i1 = cpu_times()
time.sleep(1)
t2, i2 = cpu_times()
mi = meminfo()
st = os.statvfs("/")
with open("/proc/loadavg") as f:
    load1 = float(f.read().split()[0])
out = {
    "ts": int(time.time()),
    "host": {
        "cpu": round(100.0 * (1 - (i2 - i1) / max(1, t2 - t1)), 1),
        "load1": load1, "cpus": os.cpu_count(),
        "mem_total": mi.get("MemTotal", 0), "mem_avail": mi.get("MemAvailable", 0),
        "swap_total": mi.get("SwapTotal", 0), "swap_used": mi.get("SwapTotal", 0) - mi.get("SwapFree", 0),
        "disk_size": st.f_blocks * st.f_frsize, "disk_used": (st.f_blocks - st.f_bfree) * st.f_frsize,
    },
    "containers": {},
}
try:
    p = subprocess.run("docker stats --no-stream --format '{{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}'", shell=True,
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True, timeout=90)
    for line in p.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            cpu = float(parts[1].rstrip("%") or 0) if parts[1].rstrip("%").replace(".", "", 1).isdigit() else 0.0
            out["containers"][parts[0]] = [round(cpu, 1), size_bytes(parts[2].split(" / ")[0])]
except Exception:  # noqa: BLE001
    pass
print(json.dumps(out))

"""
VM 上で `python3 -` として実行する読み取り専用の健康診断。何も書き込まず、何も起動・停止しない。結果を JSON で出す。
- ログは VM の外に出さない。出すのは件数と、エラー行を「型」にしたもの（数字・メール・長い文字列・
  クエリ文字列・token= などの値を伏せたもの）だけ。
- Python 3.8 でも動くように書く（標準ライブラリのみ）。
"""
import json
import os
import re
import socket
import subprocess
import time
from collections import Counter

LOG_SINCE = "24h"
LOG_TIMEOUT = 240           # 1 コンテナあたりのログ読み取りの上限（秒）
MAX_TEMPLATES = 4000        # 1 コンテナで覚える型の上限（メモリ保護）
TOP_TEMPLATES = 15

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\r")
ERR = re.compile(r"error|exception|fatal|traceback|unhandled|econnrefused|etimedout|econnreset|panic|segfault|"
                 r"out of memory|killed|failed to authenticate|authentication failed|rejects connection", re.I)
WARN = re.compile(r"warn|deprecat", re.I)
MASKS = [
    (re.compile(r"(token|key|secret|password|passwd|authorization|bearer|cookie)([=:\" ]+)[^ &\",;]+", re.I), r"\1\2***"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "<EMAIL>"),
    (re.compile(r"\?[^ \"']*"), "?<Q>"),
    (re.compile(r"[A-Za-z0-9_\-]{24,}"), "<LONG>"),
    (re.compile(r"[0-9a-fA-F]{8,}"), "<H>"),
    (re.compile(r"[0-9]+"), "N"),
]


def run(cmd, timeout=30):
    try:
        p = subprocess.run(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except Exception as e:  # noqa: BLE001
        return -1, "", str(e)


def mask(line):
    for rx, rep in MASKS:
        line = rx.sub(rep, line)
    return line[:170]


def meminfo():
    d = {}
    try:
        with open("/proc/meminfo") as f:
            for l in f:
                k, v = l.split(":", 1)
                d[k] = int(v.split()[0]) * 1024
    except OSError:
        pass
    return d


def size_bytes(s):
    m = re.match(r"([\d.]+)\s*([kKMGT]?i?B)", s or "")
    if not m:
        return 0
    mult = {"B": 1, "kB": 1e3, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12,
            "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3, "TiB": 1024 ** 4}.get(m.group(2), 1)
    return int(float(m.group(1)) * mult)


out = {"hostname": socket.gethostname(), "errors": [], "collected_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
t0 = time.time()

# ---------------------------------------------------------------- ホスト
try:
    with open("/proc/uptime") as f:
        out["uptime_s"] = int(float(f.read().split()[0]))
    with open("/proc/loadavg") as f:
        out["load"] = [float(x) for x in f.read().split()[:3]]
except OSError as e:
    out["errors"].append("proc: %s" % e)
out["cpus"] = os.cpu_count()
st = os.statvfs("/")
out["disk"] = {"size": st.f_blocks * st.f_frsize, "free": st.f_bavail * st.f_frsize,
               "used": (st.f_blocks - st.f_bfree) * st.f_frsize}
mi = meminfo()
out["mem"] = {"total": mi.get("MemTotal", 0), "avail": mi.get("MemAvailable", 0),
              "swap_total": mi.get("SwapTotal", 0), "swap_used": mi.get("SwapTotal", 0) - mi.get("SwapFree", 0)}
rc, o, e = run("journalctl -k --no-pager --since '-7 days' 2>/dev/null | grep -ci 'killed process'")
out["kernel_oom_7d"] = int(o.strip()) if o.strip().isdigit() else None

rc, o, e = run("docker system df --format '{{json .}}'", timeout=60)
out["docker_df"] = []
for l in o.splitlines():
    try:
        j = json.loads(l)
    except ValueError:
        continue
    out["docker_df"].append({"type": j.get("Type"), "size": size_bytes(j.get("Size")),
                             "reclaimable": size_bytes(j.get("Reclaimable"))})

# ---------------------------------------------------------------- コンテナ
rc, o, e = run("docker ps -aq --no-trunc")
if rc != 0:
    out["errors"].append("docker ps: rc=%s %s" % (rc, e.strip()[:200]))
ids = o.split()
insp = []
if ids:
    rc, o, e = run("docker inspect " + " ".join(ids), timeout=60)
    if rc == 0:
        insp = json.loads(o)
    else:
        out["errors"].append("docker inspect: rc=%s %s" % (rc, e.strip()[:200]))

stats = {}
rc, o, e = run("docker stats --no-stream --format '{{json .}}'", timeout=90)
for l in o.splitlines():
    try:
        j = json.loads(l)
    except ValueError:
        continue
    used, _, limit = (j.get("MemUsage") or "").partition(" / ")
    stats[j.get("Name")] = {"cpu": j.get("CPUPerc"), "mem": size_bytes(used), "mem_limit": size_bytes(limit)}

# swap を多く使っているプロセス（コンテナ名に対応づける）
id2name = {c["Id"][:12]: c["Name"].lstrip("/") for c in insp}
swap = []
for pid in os.listdir("/proc"):
    if not pid.isdigit():
        continue
    try:
        with open("/proc/%s/status" % pid) as f:
            s = f.read()
        m = re.search(r"VmSwap:\s+(\d+) kB", s)
        if not m or int(m.group(1)) < 300 * 1024:
            continue
        name = re.search(r"Name:\s+(\S+)", s).group(1)
        with open("/proc/%s/cgroup" % pid) as f:
            cg = f.read()
        m2 = re.search(r"([0-9a-f]{64})", cg)
        swap.append({"pid": int(pid), "proc": name, "swap": int(m.group(1)) * 1024,
                     "container": id2name.get(m2.group(1)[:12]) if m2 else None})
    except (OSError, AttributeError):
        continue
out["swap_procs"] = sorted(swap, key=lambda x: -x["swap"])[:8]

containers = []
for c in insp:
    name = c["Name"].lstrip("/")
    s = c.get("State") or {}
    labels = (c.get("Config") or {}).get("Labels") or {}
    ports = []
    for cport, binds in ((c.get("NetworkSettings") or {}).get("Ports") or {}).items():
        for b in binds or []:
            ports.append({"container": cport, "host_ip": b.get("HostIp") or "0.0.0.0", "host_port": b.get("HostPort")})
    health = s.get("Health") or {}
    hlog = health.get("Log") or []
    cfg = c.get("Config") or {}
    cmd = " ".join((cfg.get("Entrypoint") or []) + (cfg.get("Cmd") or []))
    routes = sorted({v for k, v in labels.items() if k.startswith("traefik.http.routers.") and k.endswith(".rule")})
    item = {
        "name": name, "image": cfg.get("Image"), "cmd": mask(cmd)[:160], "routes": [r[:160] for r in routes],
        "project": labels.get("com.docker.compose.project"), "service": labels.get("com.docker.compose.service"),
        "status": s.get("Status"), "exit_code": s.get("ExitCode"), "oom_killed": s.get("OOMKilled"),
        "started_at": s.get("StartedAt"), "finished_at": s.get("FinishedAt"),
        "restart_count": c.get("RestartCount"),
        "restart_policy": ((c.get("HostConfig") or {}).get("RestartPolicy") or {}).get("Name"),
        "health": health.get("Status"),
        "health_output": mask((hlog[-1].get("Output") or "").strip().replace("\n", " ")) if hlog else None,
        "ports": ports, "stats": stats.get(name),
    }
    # 起動コマンドが dev/serve/start などのときは、実際に動いているプロセスも見る（npm run dev が node index.js のこともある）
    if item["status"] == "running" and re.search(r"\b(dev|serve|start|watch)\b", cmd):
        rc, o, e = run("docker top %s -eo pid,args" % json.dumps(name))   # docker top は PID 列が必須
        item["procs"] = [mask(l.strip().split(None, 1)[-1])[:140] for l in o.splitlines()[1:9] if l.strip()]
        if rc != 0:
            out["errors"].append("%s: docker top rc=%s %s" % (name, rc, e.strip()[:150]))
    containers.append(item)

for item in containers:
    if item["status"] != "running":
        continue
    name = item["name"]
    lines = errs = warns = 0
    tmpl = Counter()
    other = 0
    t1 = time.time()
    try:
        p = subprocess.Popen("exec timeout %d nice -n 19 docker logs --since %s %s 2>&1"
                             % (LOG_TIMEOUT, LOG_SINCE, json.dumps(name)), shell=True, stdout=subprocess.PIPE)
        for raw in p.stdout:
            lines += 1
            line = ANSI.sub("", raw.decode("utf-8", "replace").rstrip("\n"))
            if WARN.search(line):
                warns += 1
            if not ERR.search(line) or (line.startswith("{") and '"DownstreamStatus"' in line):
                continue   # traefik のアクセスログ（JSON）はエラー行として数えない（アクセス集計で扱う）
            errs += 1
            if line[:1] in (" ", "\t"):       # スタックトレースや続きの行は型にしない
                continue
            key = mask(line)
            if key in tmpl or len(tmpl) < MAX_TEMPLATES:
                tmpl[key] += 1
            else:
                other += 1
        p.wait()
        if p.returncode == 124:
            out["errors"].append("%s: ログ読み取りが %d 秒で打ち切られました（途中までの件数）" % (name, LOG_TIMEOUT))
    except Exception as e:  # noqa: BLE001
        out["errors"].append("%s: docker logs %s" % (name, e))
    item["log"] = {"lines": lines, "err": errs, "warn": warns, "kinds": len(tmpl), "other": other,
                   "top": tmpl.most_common(TOP_TEMPLATES), "seconds": round(time.time() - t1, 1)}
    if lines == 0:
        rc, o, e = run("docker logs --tail 1 -t %s 2>&1 | cut -c1-30" % json.dumps(name))
        m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", o.strip())
        item["log"]["last_at"] = m.group(1) + "Z" if m else None

out["containers"] = containers
out["seconds"] = round(time.time() - t0, 1)
print(json.dumps(out, ensure_ascii=False))

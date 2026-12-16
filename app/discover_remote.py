"""
VM 上で `python3 -` として実行する読み取り専用の調査。ログを読める対象（コンテナ・systemd サービス・
ログファイル）の一覧を JSON で出す。環境変数やコマンドライン全文など、秘密を含みうるものは出さない。
"""
import json
import os
import re
import shutil
import socket
import subprocess


def run(cmd, timeout=30):
    try:
        p = subprocess.run(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except Exception as e:  # noqa: BLE001
        return -1, "", str(e)


out = {"hostname": socket.gethostname(), "errors": [], "containers": [], "services": [], "log_files": []}

if shutil.which("docker"):
    rc, o, e = run("docker ps -q --no-trunc")
    if rc != 0:
        out["errors"].append("docker ps: rc=%s %s" % (rc, e.strip()[:200]))
    ids = o.split()
    if ids:
        rc, o, e = run("docker inspect " + " ".join(ids), timeout=60)
        if rc != 0:
            out["errors"].append("docker inspect: rc=%s %s" % (rc, e.strip()[:200]))
        else:
            for c in json.loads(o):
                labels = c["Config"].get("Labels") or {}
                ports = set()
                for k, v in (c["NetworkSettings"].get("Ports") or {}).items():
                    for b in v or []:
                        ports.add("%s:%s->%s" % (b.get("HostIp"), b.get("HostPort"), k))
                out["containers"].append({
                    "name": c["Name"].lstrip("/"),
                    "image": c["Config"]["Image"],
                    "started_at": c["State"]["StartedAt"],
                    "restart_count": c.get("RestartCount", 0),
                    "status": c["State"]["Status"],
                    "compose_project": labels.get("com.docker.compose.project"),
                    "compose_service": labels.get("com.docker.compose.service"),
                    "ports": sorted(ports),
                })

rc, o, _ = run("systemctl list-units --type=service --state=running --no-legend --plain")
for line in o.splitlines():
    parts = line.split()
    if parts:
        out["services"].append({"unit": parts[0]})

candidates = ["/var/log/syslog", "/var/log/auth.log", "/var/log/kern.log", "/var/log/messages", "/var/log/secure"]
for d in ("/var/log/nginx", "/var/log/apache2", "/var/log/mysql", "/var/log/postgresql", "/var/log/redis"):
    if os.path.isdir(d):
        candidates += [os.path.join(d, f) for f in sorted(os.listdir(d)) if not re.search(r"\.(gz|\d+)$", f)]
for fp in candidates:
    if os.path.isfile(fp) and os.access(fp, os.R_OK):
        out["log_files"].append({"path": fp, "size": os.path.getsize(fp)})

print(json.dumps(out, ensure_ascii=False))

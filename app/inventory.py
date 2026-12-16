"""VM の調査結果（ログを読める対象の一覧）と、ログを読むコマンドの組み立て。"""
import re
import shlex
import threading
import time
from datetime import datetime, timezone

from common import data_path, load_names, now_iso, read_json, run_remote, write_json

LINE_CHOICES = (100, 500, 2000, 5000)
FOLLOW_SECONDS = 1800
FETCH_TIMEOUT = 40
DB_RE = re.compile(r"mysql|mariadb|postgres|mongo|redis|minio|chroma|elastic", re.I)
PROXY_RE = re.compile(r"traefik|nginx|caddy|haproxy", re.I)
REL_RE = re.compile(r"^(\d{1,3})([mhd])$")
ISO_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?(Z|[+-]\d\d:\d\d)$")
STD_SERVICES = {
    "accounts-daemon", "atd", "containerd", "cron", "crond", "dbus", "dbus-broker", "getty@tty1", "irqbalance", "iscsid",
    "multipathd", "networkd-dispatcher", "polkit", "rpcbind", "rsyslog", "serial-getty@ttyS0", "ssh", "sshd",
    "systemd-journald", "systemd-logind", "systemd-networkd", "systemd-resolved", "systemd-timesyncd",
    "systemd-udevd", "udisks2", "unattended-upgrades", "unified-monitoring-agent", "snapd", "packagekit",
    "ModemManager", "chrony", "chronyd", "qemu-guest-agent", "fwupd", "thermald", "upower", "wpa_supplicant",
    "iptables", "netfilter-persistent", "apparmor", "haveged", "rngd", "lvm2-lvmetad", "mdmonitor",
    "kerneloops", "whoopsie", "avahi-daemon", "colord", "cups", "cups-browsed", "rtkit-daemon", "auditd",
    "switcheroo-control", "power-profiles-daemon", "sssd", "nscd", "google-guest-agent", "google-osconfig-agent",
    "amazon-ssm-agent", "walinuxagent", "systemd-homed", "systemd-userdbd", "gssproxy", "tuned", "firewalld",
}
_discover_lock = threading.Lock()


def inv_path(hid):
    return data_path("inventory", f"{hid}.json")


def load_inventory(hid):
    return read_json(inv_path(hid))


def role_of(image):
    return "db" if DB_RE.search(image) else "proxy" if PROXY_RE.search(image) else "app"


def systems_for(hid, inv):
    """画面に出す一覧（compose ごとのグループ）と、ログ取得を許可する (kind, target) の集合。"""
    names = load_names().get(hid) or {}
    groups, allowed = {}, set()
    for c in inv.get("containers", []):
        proj = c.get("compose_project")
        groups.setdefault(proj or "（compose 外）", []).append({
            "kind": "docker", "target": c["name"], "label": c["name"], "role": role_of(c["image"]),
            "project": proj, "service": c.get("compose_service"), "image": c["image"],
            "started_at": c["started_at"], "restart_count": c["restart_count"],
            "ports": [p for p in c.get("ports", []) if not p.startswith(":::")],
        })
        allowed.add(("docker", c["name"]))
    out = []
    for name, items in sorted(groups.items(), key=lambda kv: kv[0].lower()):
        proj = items[0]["project"]
        out.append({"name": name, "project": proj, "title": names.get(proj) if proj else None,
                    "items": sorted(items, key=lambda i: (i["role"] != "app", i["label"]))})

    svc = []
    for s in inv.get("services", []):
        unit = s["unit"]
        base = unit[:-8] if unit.endswith(".service") else unit
        if base in STD_SERVICES or unit.startswith(("user@", "snap.", "getty@")) or "oracle-cloud-agent" in unit:
            continue
        label = "Docker エンジン（docker）" if base == "docker" else base
        svc.append({"kind": "journal", "target": unit, "label": label, "role": "host"})
        allowed.add(("journal", unit))
    if svc:
        out.append({"name": "ホストのサービス（systemd）", "items": svc})

    files = []
    for f in inv.get("log_files", []):
        if f.get("readable", True) and f["path"].startswith("/var/log/"):
            files.append({"kind": "file", "target": f["path"], "label": f["path"], "role": "file", "size": f.get("size")})
            allowed.add(("file", f["path"]))
    if files:
        out.append({"name": "ログファイル", "items": files})
    return out, allowed


def diff_inventory(old, new):
    changes = []
    oc = {c["name"]: c for c in (old or {}).get("containers", [])}
    nc = {c["name"]: c for c in new.get("containers", [])}
    for name in sorted(nc.keys() - oc.keys()):
        changes.append(f"新しいコンテナ: {name}（起動 {nc[name]['started_at'][:19]}）")
    for name in sorted(oc.keys() - nc.keys()):
        changes.append(f"なくなったコンテナ: {name}")
    for name in sorted(nc.keys() & oc.keys()):
        a, b = oc[name], nc[name]
        if a["started_at"] != b["started_at"]:
            changes.append(f"起動時刻が変化: {name}（{a['started_at'][:19]} → {b['started_at'][:19]}）")
        if a["restart_count"] != b["restart_count"]:
            changes.append(f"再起動回数が変化: {name}（{a['restart_count']} → {b['restart_count']}）")
    return changes


def discover(hid, h):
    t0 = time.time()
    new, err = run_remote(h, "discover_remote.py", timeout=120)
    if err:
        return {"host": hid, "ok": False, "error": err}
    new["discovered_at"] = now_iso()
    old = load_inventory(hid)
    changes = diff_inventory(old, new)
    write_json(inv_path(hid), new, indent=1)
    return {"host": hid, "ok": True, "containers": len(new.get("containers", [])), "changes": changes,
            "remote_errors": new.get("errors", []), "seconds": round(time.time() - t0, 1),
            "previous_at": (old or {}).get("discovered_at")}


def discover_many(hosts, ids):
    if not _discover_lock.acquire(blocking=False):
        raise RuntimeError("再調査を実行中です")
    try:
        out = []
        for hid in ids:
            try:
                out.append(discover(hid, hosts[hid]))
            except Exception as e:  # noqa: BLE001
                out.append({"host": hid, "ok": False, "error": f"{type(e).__name__}: {e}"})
        return out
    finally:
        _discover_lock.release()


def parse_time(value):
    """'1h' '30m' '7d' または ISO 8601（タイムゾーン付き）を受け付ける。不正なら ValueError。"""
    if not value:
        return None
    if REL_RE.match(value):
        return value
    if ISO_RE.match(value):
        return re.sub(r"T(\d\d:\d\d)(?=Z|[+-])", r"T\1:00", value)   # 秒を省略した形を補う
    raise ValueError(f"時刻の形式が不正: {value!r}（例 1h、24h、7d、2026-01-31T09:00+09:00）")


def _docker_time(v):
    m = REL_RE.match(v)
    if m and m.group(2) == "d":
        return f"{int(m.group(1)) * 24}h"
    return v


def _journal_time(v):
    m = REL_RE.match(v)
    if m:
        unit = {"m": "min", "h": "h", "d": "d"}[m.group(2)]
        return f"-{m.group(1)}{unit}"
    dt = datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%d %H:%M:%S UTC")


def core_cmd(kind, target, lines, follow, since=None, until=None):
    """(コマンド, 後ろにつなぐ絞り込み or None)。"""
    n = int(lines)
    q = shlex.quote(target)
    if kind == "docker":
        rng = f" --since {shlex.quote(_docker_time(since))}" if since else ""
        if until and not follow:
            # docker 20.10 では --tail と --until を同時に使うと空になるため、tail で絞る
            return f"docker logs --timestamps{rng} --until {shlex.quote(_docker_time(until))} {q}", f"tail -n {n}"
        return f"docker logs --timestamps --tail {n}{rng}{' -f' if follow else ''} {q}", None
    if kind == "journal":
        rng = (f" --since {shlex.quote(_journal_time(since))}" if since else "") + \
              (f" --until {shlex.quote(_journal_time(until))}" if until and not follow else "")
        return f"journalctl --no-pager -o short-iso -u {q} -n {n}{rng}{' -f' if follow else ''}", None
    if kind == "file":
        return f"tail -n {n}{' -F' if follow else ''} {q}", None
    raise ValueError(kind)


def remote_cmd(kind, target, lines, follow, since=None, until=None):
    core, post = core_cmd(kind, target, lines, follow, since, until)
    if not follow:
        return f"timeout {FETCH_TIMEOUT - 5} {core} 2>&1 </dev/null" + (f" | {post}" if post else "")
    # 標準入力が閉じたら（ブラウザ側が切れたら）リモートの追いかけも止める
    return (f"exec 3<&0; timeout {FOLLOW_SECONDS} {core} 2>&1 </dev/null & p=$!; "
            f"{{ cat >/dev/null; kill $p; }} <&3 >/dev/null 2>&1 & exec 3<&-; wait $p")

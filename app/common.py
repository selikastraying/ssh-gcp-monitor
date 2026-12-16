"""設定・SSH・保存など、各モジュールで共有する処理。"""
import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(APP_DIR)
CONFIG_DIR = os.environ.get("LV_CONFIG_DIR", os.path.join(ROOT, "config"))
DATA_DIR = os.environ.get("LV_DATA", os.path.join(ROOT, "data"))
SSH_DIR = os.path.expanduser(os.environ.get("LV_SSH_DIR", "~/.ssh"))
CONTROL_DIR = os.environ.get("LV_CONTROL_DIR", "/tmp")
HOSTS_PATH = os.path.join(CONFIG_DIR, "hosts.json")
NAMES_PATH = os.path.join(CONFIG_DIR, "projects.json")

TZ_MIN = int(os.environ.get("LV_TZ_OFFSET_MIN") or datetime.now().astimezone().utcoffset().total_seconds() // 60)
TZ = timezone(timedelta(minutes=TZ_MIN))


def data_path(*parts):
    return os.path.join(DATA_DIR, *parts)


def log(scope, msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {scope}: {msg}", file=sys.stderr, flush=True)


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today():
    return datetime.now(TZ).date()


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path, obj, indent=None, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=indent)
    if mode:
        os.chmod(tmp, mode)
    os.replace(tmp, path)


def load_hosts():
    return {h["id"]: h for h in read_json(HOSTS_PATH, [])}


def load_names():
    return read_json(NAMES_PATH, {})


def ssh_argv(h):
    return [
        "ssh", "-F", "/dev/null", "-T",
        "-i", os.path.join(SSH_DIR, h["key"]), "-o", "IdentitiesOnly=yes",
        "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile={os.path.join(SSH_DIR, 'known_hosts')}",
        "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=30",
        "-o", "ControlMaster=auto", "-o", f"ControlPath={CONTROL_DIR}/lv-%C", "-o", "ControlPersist=300",
        f"{h.get('user', 'ubuntu')}@{h['host']}",
    ]


def run_remote(h, script_name, args="", timeout=600, env=""):
    """app/<script_name> を VM で `python3 -` として実行し、標準出力の JSON を返す。失敗時は (None, エラー文)。"""
    with open(os.path.join(APP_DIR, script_name), "rb") as f:
        script = f.read()
    cmd = f"{env + ' ' if env else ''}python3 - {args}".strip()
    try:
        p = subprocess.run(ssh_argv(h) + [cmd], input=script, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, f"{timeout} 秒以内に終わりませんでした"
    raw = p.stdout.decode("utf-8", "replace")
    if p.returncode != 0 or not raw.strip():
        return None, f"rc={p.returncode} stdout={raw[:200]!r} stderr={p.stderr.decode('utf-8', 'replace')[-400:]!r}"
    try:
        return json.loads(raw), None
    except json.JSONDecodeError as e:
        return None, f"JSON を読めません: {e} stdout={raw[:300]!r}"


class Job:
    """同時に 1 つだけ走る収集処理の状態（画面に進み具合を出す）。"""

    def __init__(self, name):
        self.name = name
        self.lock = threading.Lock()
        self.state = {"running": False, "started": None, "progress": {}, "last_error": None}

    def run(self, hosts, fn):
        if not self.lock.acquire(blocking=False):
            raise RuntimeError(f"{self.name}を実行中です")
        try:
            self.state.update(running=True, started=now_iso(), progress={hid: "待機" for hid in hosts}, last_error=None)
            return fn()
        except Exception as e:  # noqa: BLE001
            self.state["last_error"] = f"{type(e).__name__}: {e}"
            raise
        finally:
            self.state["running"] = False
            self.lock.release()

    def progress(self, hid, text):
        self.state["progress"][hid] = text

    def status(self):
        return dict(self.state)

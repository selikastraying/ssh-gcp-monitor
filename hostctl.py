#!/usr/bin/env python3
"""
VM ログビューアのセットアップと VM の追加・削除（ビューアを動かす機械で実行する。
IP と SSH 鍵があれば、どの Linux ホストでも追加できる）

  python3 hostctl.py setup                                          初回: 前提の確認・フォルダ作成・ビルドと起動
  python3 hostctl.py mcp [--register claude]                        AI ツールに MCP サーバーを登録する方法を表示（または登録）
  python3 hostctl.py check  <IP> --key <鍵のパス> [--user ubuntu]   接続と前提条件だけ確かめる（何も書き換えない）
  python3 hostctl.py add    <IP> --key <鍵のパス> [--user ubuntu] [--id ID] [--label 表示名]
  python3 hostctl.py remove <id または IP>
  python3 hostctl.py list
  python3 hostctl.py sync                                           hosts.json から鍵のマウントを作り直して再起動
  python3 hostctl.py gcp login [--readonly] | off | status          Google Cloud（gcloud の ADC）でログインしてビューアに渡す

add が行うこと:
  1. ホスト鍵が ~/.ssh/known_hosts に無ければ取得して指紋を表示し、確認してから追記する（初回接続の確認）
  2. ビューアと同じ設定（BatchMode・ホスト鍵の厳密確認）で接続し、python3・docker・journalctl を使えるか確かめる
  3. config/hosts.json に追加し、docker-compose.override.yml（鍵を読み取り専用で渡す設定）を作り直す
  4. ビューアを作り直して起動し、その VM を調査する（コンテナ・サービス・ログファイルの一覧を作る）
VM 側には何も書き込まない。鍵はコピーせず、その 1 ファイルだけをコンテナに読み取り専用で渡す。
"""
import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "app"))
import i18n  # noqa: E402
from i18n import T  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
HOSTS = os.path.join(ROOT, "config", "hosts.json")
GCP_CONF = os.path.join(ROOT, "config", "gcp.json")
GCP_SCOPES = "openid,https://www.googleapis.com/auth/userinfo.email,https://www.googleapis.com/auth/cloud-platform"
OVERRIDE = os.path.join(ROOT, "docker-compose.override.yml")
HOME = os.path.expanduser("~")
KNOWN = os.path.join(HOME, ".ssh", "known_hosts")
URL = os.environ.get("LV_URL", f"http://127.0.0.1:{os.environ.get('LV_PORT', '8765')}")
ID_RE = re.compile(r"^[\w.\-]{1,64}$")
HOST_RE = re.compile(r"^[A-Za-z0-9.\-:]{1,253}$")

REMOTE_CHECK = r"""
echo "hostname=$(hostname)"
echo "os=$(. /etc/os-release 2>/dev/null; echo "$PRETTY_NAME")"
if command -v python3 >/dev/null; then echo "python3=$(python3 -V 2>&1)"; else echo "python3="; fi
if docker ps -q >/dev/null 2>&1; then echo "docker=ok $(docker ps -q | wc -l)"; elif command -v docker >/dev/null; then echo "docker=noperm"; else echo "docker=none"; fi
if journalctl -n 1 --no-pager >/dev/null 2>&1; then echo "journal=ok"; else echo "journal=ng"; fi
"""


def die(msg):
    print(T("エラー: {0}", msg), file=sys.stderr)
    sys.exit(1)


def load():
    try:
        with open(HOSTS, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return []


def save(hosts):
    """1 行 1 VM の形で書く（手で読みやすいように）"""
    body = ",\n".join("  " + json.dumps(h, ensure_ascii=False) for h in hosts)
    os.makedirs(os.path.dirname(HOSTS), exist_ok=True)
    tmp = HOSTS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("[\n" + body + "\n]\n")
    os.replace(tmp, HOSTS)


def key_path_of(h):
    return os.path.expanduser(h.get("key_path") or os.path.join("~/.ssh", h["key"]))


def short_path(p):
    p = os.path.abspath(p)
    return "~/" + os.path.relpath(p, HOME) if p.startswith(HOME + os.sep) else p


def gcp_conf():
    try:
        with open(GCP_CONF, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def host_side(path):
    return "${HOME}/" + os.path.relpath(path, HOME) if path.startswith(HOME + os.sep) else path


def write_override(hosts):
    """hosts.json に載っている鍵だけを読み取り専用でコンテナの /ssh/<名前> に、ADC を /gcloud/adc.json に渡す設定を作る。"""
    seen = {}
    for h in hosts:
        src = key_path_of(h)
        if seen.get(h["key"], src) != src:
            die(T("鍵の名前 {0} が別のファイル（{1} と {2}）で重なっています。--key のファイル名を変えてください", h['key'], seen[h['key']], src))
        seen[h["key"]] = src
    lines = [T("# 自動生成（hostctl.py）。手で編集しない。config/hosts.json に載っている鍵だけを読み取り専用で渡す"),
             "services:", "  vm-log-viewer:"]
    adc = gcp_conf().get("adc")
    mounts = [f"{host_side(src)}:/ssh/{name}:ro" for name, src in sorted(seen.items())]
    if adc and os.path.isfile(adc):
        mounts.append(f"{host_side(adc)}:/gcloud/adc.json:ro")
    lines.append("    volumes:" if mounts else "    {}")
    lines += ["      - " + json.dumps(m) for m in mounts]
    with open(OVERRIDE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def ssh_base(ip, key, user):
    return ["ssh", "-F", "/dev/null", "-T", "-i", key, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={KNOWN}", "-o", "ConnectTimeout=10",
            f"{user}@{ip}"]


def prepare_dirs():
    """Docker が root で作ってしまう前に、データ用のフォルダと known_hosts を自分の権限で用意する。"""
    for d in ("config", "data", "docs"):
        os.makedirs(os.path.join(ROOT, d), exist_ok=True)
    os.makedirs(os.path.dirname(KNOWN), mode=0o700, exist_ok=True)
    if not os.path.exists(KNOWN):
        open(KNOWN, "a").close()
        os.chmod(KNOWN, 0o600)
    if os.path.isdir(KNOWN):
        die(T("{0} がフォルダになっています（以前 Docker が作った可能性）。中身を確認してから削除し、もう一度実行してください", KNOWN))


def ensure_known(ip, trust):
    if subprocess.run(["ssh-keygen", "-F", ip, "-f", KNOWN], capture_output=True).returncode == 0:
        print(T("・ホスト鍵: known_hosts に登録済み"))
        return
    p = subprocess.run(["ssh-keyscan", "-T", "10", ip], capture_output=True, text=True)
    keys = [l for l in p.stdout.splitlines() if l and not l.startswith("#")]
    if not keys:
        die(T("{0} からホスト鍵を取得できません（rc={1} stderr={2}）。IP と 22 番ポートを確認してください", ip, p.returncode, repr(p.stderr.strip()[-300:])))
    with tempfile.NamedTemporaryFile("w", delete=False) as t:
        t.write("\n".join(keys) + "\n")
    fp = subprocess.run(["ssh-keygen", "-lf", t.name], capture_output=True, text=True).stdout.strip()
    os.unlink(t.name)
    print(T("・{0} は初めての接続です。ホスト鍵の指紋:\n", ip) + "\n".join("    " + l for l in fp.splitlines()))
    if not trust:
        if not sys.stdin.isatty():
            die(T("確認が必要です。指紋をクラウドのコンソール等で確かめてから --trust-new を付けて実行してください"))
        ans = input(T("  この指紋で正しいですか（クラウドのコンソールで確認できます）[y/N]: ")).strip().lower()
        if ans not in ("y", "yes"):
            die(T("中止しました（known_hosts は変更していません）"))
    with open(KNOWN, "a", encoding="utf-8") as f:
        f.write("\n".join(keys) + "\n")
    print(T("・ホスト鍵を {0} に追記しました", short_path(KNOWN)))


def check(ip, key, user):
    """接続して前提条件を調べる。戻り値は dict。致命的な問題は die。"""
    if not HOST_RE.match(ip):
        die(T("IP（ホスト名）が不正: {0}", repr(ip)))
    if not os.path.isfile(key):
        die(T("鍵が見つかりません: {0}", key))
    mode = os.stat(key).st_mode & 0o777
    if mode & 0o077:
        die(T("鍵のパーミッションが緩すぎます（{0}）。ssh が拒否するので chmod 600 {1} を実行してください", oct(mode), shlex.quote(key)))
    p = subprocess.run(ssh_base(ip, key, user) + ["bash -s"], input=REMOTE_CHECK, capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        die(T("SSH で接続できません（rc={0}）: {1}", p.returncode, p.stderr.strip()[-400:]))
    info = dict(l.split("=", 1) for l in p.stdout.splitlines() if "=" in l)
    print(T("・接続: OK（{0}@{1}、hostname={2}、{3}）", user, ip, info.get('hostname'), info.get('os')))
    if not info.get("python3"):
        die(T("VM に python3 がありません。調査・健康診断・アクセス集計は python3 で動くため、追加できません"))
    print(T("・python3: {0}", info['python3']))
    d = info.get("docker", "none")
    if d.startswith("ok"):
        print(T("・docker: 使える（動いているコンテナ {0} 個）", d.split()[1]))
    elif d == "noperm":
        print(T("・docker: 権限なし（警告）。{0} を docker グループに入れないとコンテナのログは読めません", user))
    else:
        print(T("・docker: なし（systemd とログファイルだけを表示します）"))
    print(T("・journalctl: {0}", T('使える') if info.get('journal') == 'ok' else T('使えない（警告。systemd のログは読めません）')))
    return info


def api(path, method="GET", timeout=180):
    req = urllib.request.Request(URL + path, method=method, data=b"" if method == "POST" else None,
                                 headers={"Cookie": "lv_lang=" + i18n.get()})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def restart_viewer(build=False, force=False):
    prepare_dirs()
    if not os.path.exists(OVERRIDE):
        write_override(load())
    print(T("・ビューアを{0}います（docker compose up -d{1}）…", T('ビルドして') if build else T('作り直して'), ' --build' if build else ''))
    p = subprocess.run(["docker", "compose", "up", "-d"] + (["--build"] if build else []) + (["--force-recreate"] if force else []),
                       cwd=ROOT, capture_output=True, text=True)
    if p.returncode != 0:
        die(T("docker compose up に失敗（rc={0}）: {1}", p.returncode, p.stderr.strip()[-600:]))
    for _ in range(60):
        try:
            api("/api/hosts", timeout=5)
            return
        except Exception:  # noqa: BLE001
            time.sleep(1)
    die(T("ビューアが 60 秒以内に応答しません（{0}）。docker compose logs を確認してください", URL))


def cmd_setup(a):
    print(T("・前提の確認"))
    bad = []
    for cmd, why in (("docker", T("Docker（Docker Desktop・colima など）")), ("ssh", T("OpenSSH クライアント")), ("ssh-keygen", "OpenSSH"),
                     ("ssh-keyscan", "OpenSSH")):
        print(f"    {cmd}: {shutil.which(cmd) or T('見つかりません')}")
        if not shutil.which(cmd):
            bad.append(why)
    if sys.version_info < (3, 8):
        bad.append(T("Python 3.8 以上（いまは {0}）", sys.version.split()[0]))
    if shutil.which("docker"):
        p = subprocess.run(["docker", "compose", "version"], capture_output=True, text=True)
        print(f"    docker compose: {p.stdout.strip() or p.stderr.strip()[:200]}")
        if p.returncode != 0:
            bad.append(T("Docker Compose v2（docker compose）"))
        elif subprocess.run(["docker", "info"], capture_output=True).returncode != 0:
            bad.append(T("動いている Docker エンジン"))
    print(T("    gcloud（Google Cloud を使う場合だけ）: {0}", find_gcloud() or T('見つかりません')))
    if bad:
        die(T("足りないもの: ") + "、".join(bad) + T("。./bootstrap.sh で確認し、./bootstrap.sh --install で入れて起動できます"))
    prepare_dirs()
    write_override(load())
    restart_viewer(build=True)
    n = len(load())
    print(T("\nセットアップ完了: {0} を開いてください（登録済みの VM {1} 台）。", URL, n))
    if not n:
        print(T("次は VM を追加します: python3 hostctl.py add <IP> --key <SSH 秘密鍵のパス> [--user ubuntu]"))
    print(T("AI ツールから使うには: python3 hostctl.py mcp"))


def cmd_mcp(a):
    py = shutil.which("python3") or sys.executable  # バージョン付きの実体より、更新で変わらないパスを使う
    srv = os.path.join(ROOT, "mcp_server.py")
    if a.register == "claude":
        if not shutil.which("claude"):
            die(T("claude コマンドが見つかりません（Claude Code をインストールしてください）"))
        subprocess.run(["claude", "mcp", "remove", "--scope", "user", "vm-log-viewer"], capture_output=True)
        env = ["-e", "LV_LANG=" + i18n.norm(os.environ["LV_LANG"])] if i18n.norm(os.environ.get("LV_LANG")) else []
        p = subprocess.run(["claude", "mcp", "add", "--scope", "user"] + env + ["vm-log-viewer", "--", py, srv], capture_output=True, text=True)
        if p.returncode != 0:
            die(T("登録に失敗（rc={0}）: {1}", p.returncode, (p.stderr or p.stdout).strip()[-400:]))
        print(p.stdout.strip())
        print(T("登録しました。Claude Code の新しいセッションから使えます（いま開いているセッションには読み込まれません）。"))
        return
    conf = {"mcpServers": {"vm-log-viewer": {"command": py, "args": [srv]}}}
    print(T("■ Claude Code（ユーザー全体に登録）\n  claude mcp add --scope user vm-log-viewer -- {0} {1}\n  （python3 hostctl.py mcp --register claude でも同じ）\n", shlex.quote(py), shlex.quote(srv)))
    print(T("■ Claude Desktop・Cursor・Gemini CLI など（各ツールの MCP 設定 JSON の mcpServers に追加）\n")
          + json.dumps(conf, ensure_ascii=False, indent=2) + "\n")
    print(T("■ Codex CLI（~/.codex/config.toml）\n  [mcp_servers.vm-log-viewer]\n  command = {0}\n  args = [{1}]\n", json.dumps(py), json.dumps(srv)))
    print(T("ビューア（{0}）が動いている必要があります。ポートを変えたときは環境変数 LV_URL を渡してください。", URL))


def cmd_check(a):
    key = os.path.abspath(os.path.expanduser(a.key))
    ensure_known(a.ip, a.trust_new)
    check(a.ip, key, a.user)
    print(T("前提条件は満たしています（add で追加できます）"))


def cmd_add(a):
    hosts = load()
    if any(h["host"] == a.ip for h in hosts):
        die(T("{0} は追加済みです（python3 hostctl.py list）", a.ip))
    key = os.path.abspath(os.path.expanduser(a.key))
    ensure_known(a.ip, a.trust_new)
    info = check(a.ip, key, a.user)
    hid = a.id or re.sub(r"[^\w.\-]", "_", info.get("hostname") or a.ip)[:64]
    if not ID_RE.match(hid):
        die(T("id が不正: {0}（英数字・_・.・- だけ）", repr(hid)))
    if any(h["id"] == hid for h in hosts):
        hid = f"{hid}_{a.ip.replace('.', '_').replace(':', '_')}"
    name = os.path.basename(key)
    for h in hosts:
        if h["key"] == name and key_path_of(h) != key:
            name = f"{hid}_{name}"   # 同じファイル名の別の鍵と重ならないように
    entry = {"id": hid, "label": a.label or info.get("hostname") or a.ip, "host": a.ip, "user": a.user,
             "key": name, "key_path": short_path(key)}
    hosts.append(entry)
    write_override(hosts)
    save(hosts)
    print(T("・config/hosts.json に追加: {0}", json.dumps(entry, ensure_ascii=False)))
    prepare_dirs()
    restart_viewer()
    print(T("・VM を調査しています…"))
    r = api(f"/api/discover?host={hid}", method="POST")["results"][0]
    if not r.get("ok"):
        die(T("調査に失敗: {0}", r.get('error')))
    print(T("・調査完了: コンテナ {0} 個（{1} 秒）", r.get('containers'), r.get('seconds')))
    print(T("\n{0} を追加しました。画面（{1}）を再読み込みすると表示されます。健康診断と利用状況は次の定期実行から含まれます。すぐ見るときは各画面の「今すぐ実行／集計」を押してください。", a.ip, URL))


def cmd_remove(a):
    hosts = load()
    left = [h for h in hosts if a.target not in (h["id"], h["host"])]
    if len(left) == len(hosts):
        die(T("見つかりません: {0}", repr(a.target)))
    gone = [h for h in hosts if h not in left][0]
    write_override(left)
    save(left)
    print(T("・config/hosts.json から削除: {0}（id: {1}）", gone['host'], gone['id']))
    restart_viewer()
    print(T("削除しました。過去の調査・健康診断・集計（data/）と known_hosts はそのまま残しています"))


def cmd_list(a):
    for h in load():
        k = key_path_of(h)
        print(T("{0} id={1} user={2} 鍵={3}{4}", format(h['host'], "16"), format(h['id'], "28"), format(h.get('user', 'ubuntu'), "8"), short_path(k), '' if os.path.isfile(k) else T('（見つかりません）')))


def cmd_sync(a):
    prepare_dirs()
    write_override(load())
    print(T("・{0} を作り直しました", os.path.basename(OVERRIDE)))
    restart_viewer()
    print(T("完了"))


def find_gcloud():
    g = shutil.which("gcloud")
    alt = os.path.join(HOME, "google-cloud-sdk", "bin", "gcloud")
    return g or (alt if os.access(alt, os.X_OK) else None)


def gcloud():
    g = find_gcloud()
    if not g:
        die(T("gcloud が見つかりません。./bootstrap.sh --install --gcloud で入れられます"))
    return g


def headless():
    if os.environ.get("SSH_CONNECTION"):
        return True
    return sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def adc_path(g):
    p = subprocess.run([g, "info", "--format=value(config.paths.global_config_dir)"], capture_output=True, text=True)
    d = p.stdout.strip() or os.path.join(HOME, ".config", "gcloud")
    return os.path.join(d, "application_default_credentials.json")


def cmd_gcp(a):
    conf = gcp_conf()
    if a.action == "status":
        adc = conf.get("adc")
        print(T("ADC: {0}{1}・読み取り専用: {2}", short_path(adc) if adc else T('未設定'), '' if not adc or os.path.isfile(adc) else T('（ファイルがありません）'), T('はい') if conf.get('readonly') else T('いいえ')))
        try:
            st = api("/api/gcp/status", timeout=30)
            print(T("ビューア: {0}（{1}）{2}", T('ログイン済み') if st.get('signed_in') else T('未ログイン'), st.get('source') or '-', st.get('error') or ''))
        except Exception as e:  # noqa: BLE001
            print(T("ビューアに接続できません: {0}", e))
        return
    if a.action == "off":
        if os.path.exists(GCP_CONF):
            os.remove(GCP_CONF)
        write_override(load())
        restart_viewer(force=True)
        print(T("Google Cloud の ADC をビューアに渡すのをやめました（gcloud 側のログインはそのままです）"))
        return
    g = gcloud()
    # gcloud の ADC は cloud-platform が必須（read-only だけでは断られる）。--readonly はビューア側で起動・停止を拒否する
    scopes = GCP_SCOPES
    cmd = [g, "auth", "application-default", "login", f"--scopes={scopes}"]
    if headless():
        if not sys.stdin.isatty():
            die(T("ブラウザの無い機械では、表示される URL を手元のブラウザで開き、表示されたコードを貼り付けます。ご自身のターミナルで実行してください: python3 hostctl.py gcp login{0}", ' --readonly' if a.readonly else ''))
        cmd.append("--no-launch-browser")
        print(T("・表示される URL を手元のブラウザで開いてログインし、表示されたコードをここに貼り付けてください"))
    else:
        print(T("・ブラウザで Google にログインしてください（gcloud auth application-default login）"))
    p = subprocess.run(cmd)
    if p.returncode != 0:
        die(T("ログインに失敗しました（rc={0}）", p.returncode))
    adc = adc_path(g)
    if not os.path.isfile(adc):
        die(T("ADC のファイルが見つかりません: {0}", short_path(adc)))
    os.makedirs(os.path.dirname(GCP_CONF), exist_ok=True)
    with open(GCP_CONF, "w", encoding="utf-8") as f:
        json.dump({"adc": adc, "readonly": bool(a.readonly)}, f, ensure_ascii=False, indent=1)
    write_override(load())
    restart_viewer(force=True)
    st = api("/api/gcp/status", timeout=30)
    if not st.get("signed_in"):
        die(T("ビューアからログインを確認できません: {0}", st.get('error')))
    print(T("\nGoogle Cloud にログインしました。画面の「Google Cloud」を開いてください（{0}/#gcp）。", URL))


def reexec_with_docker_group():
    """docker グループに入れた直後（ログインし直す前）は、sg で docker グループを付けて自分を実行し直す。"""
    if not sys.platform.startswith("linux") or os.environ.get("LV_SG") or not shutil.which("sg") or not shutil.which("docker"):
        return
    p = subprocess.run(["docker", "info"], capture_output=True, text=True)
    if p.returncode == 0 or "permission denied" not in p.stderr.lower():
        return
    try:
        import grp
        import pwd
        user = pwd.getpwuid(os.getuid()).pw_name
        if user not in grp.getgrnam("docker").gr_mem:
            return
    except (KeyError, ImportError):
        return
    os.environ["LV_SG"] = "1"
    os.execvp("sg", ["sg", "docker", "-c", shlex.join([sys.executable] + sys.argv)])


def main():
    sys.stdout.reconfigure(line_buffering=True)   # エラー（stderr）と表示の順序がずれないように
    ap = argparse.ArgumentParser(description=T("VM ログビューアのセットアップと VM の追加・削除"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup")
    s = sub.add_parser("mcp")
    s.add_argument("--register", choices=["claude"], help=T("claude: Claude Code に登録する"))
    for n in ("check", "add"):
        s = sub.add_parser(n)
        s.add_argument("ip")
        s.add_argument("--key", required=True, help=T("SSH 秘密鍵のパス"))
        s.add_argument("--user", default="ubuntu")
        s.add_argument("--trust-new", action="store_true", help=T("初回のホスト鍵を確認なしで登録する（指紋を別の手段で確認済みのとき）"))
        if n == "add":
            s.add_argument("--id")
            s.add_argument("--label")
    s = sub.add_parser("remove")
    s.add_argument("target")
    sub.add_parser("list")
    sub.add_parser("sync")
    s = sub.add_parser("gcp")
    s.add_argument("action", choices=["login", "off", "status"])
    s.add_argument("--readonly", action="store_true", help=T("ビューアからの起動・停止を無効にする（読み取りだけ）"))
    a = ap.parse_args()
    if a.cmd in ("setup", "add", "remove", "sync", "gcp"):
        reexec_with_docker_group()
    {"setup": cmd_setup, "mcp": cmd_mcp, "check": cmd_check, "add": cmd_add, "remove": cmd_remove, "list": cmd_list,
     "sync": cmd_sync, "gcp": cmd_gcp}[a.cmd](a)


if __name__ == "__main__":
    main()

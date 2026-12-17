"""
VM ログビューア（読み取り専用）の HTTP サーバー。標準ライブラリだけで動く。

- config/hosts.json の VM に SSH で入り、決められた読み取りコマンドだけを実行する。
  ログを読めるのは、調査結果（data/inventory）に載っているコンテナ・systemd サービス・ログファイルだけ。
- Google Cloud はログインしたユーザーの権限で一覧し、起動・停止は名前の入力で確認してから行う（gcp.py）。
- AI への質問（任意、ai.py）は、伏せ字にしたログを利用者が設定したプロバイダに送り、応答を SSE で流す。
"""
import json
import os
import queue
import re
import subprocess
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import access
import ai
import gcp
import health
import inventory as inv
import i18n
import metrics
import notify
from common import APP_DIR, ROOT, TZ_MIN, load_hosts, log, read_json, ssh_argv

STATIC_DIR = os.path.join(APP_DIR, "static")
DOCS_DIR = os.environ.get("LV_DOCS", os.path.join(ROOT, "docs"))
BIND = os.environ.get("LV_BIND", "127.0.0.1")
PORT = int(os.environ.get("LV_PORT", "8765"))
ALLOWED_HOSTS = set(os.environ.get("LV_ALLOWED_HOSTS", f"127.0.0.1:{PORT},localhost:{PORT}").split(","))
HEALTH_HOUR = os.environ.get("LV_HEALTH_HOUR", "9").strip()
SESSIONS_PER_HOST = 6          # sshd の MaxSessions（既定 10）より少なくする
HEARTBEAT = 5                  # ブラウザが閉じたことをこの秒数以内に検知する
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\r")
STATIC_RE = re.compile(r"^([a-z0-9_-]+\.(js|css)|i18n/(en|zh-TW)\.json)$")
# 応答を訳すとき触らないキー（ログの本文・ログから作った型・外部の API の文）
RAW_KEYS = frozenset({"lines", "stderr", "top", "sample", "samples", "message"})
SAFE_RE = re.compile(r"[^A-Za-z0-9_.@-]+")
NAME_RE = re.compile(r"^[\w.\-]{1,128}$")
GCP_ID_RE = re.compile(r"^[a-z][a-z0-9:.\-]{1,62}$")
CTYPES = {"js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8", "json": "application/json; charset=utf-8"}

_sems, _sems_lock = {}, threading.Lock()


def host_sem(hid):
    with _sems_lock:
        return _sems.setdefault(hid, threading.BoundedSemaphore(SESSIONS_PER_HOST))


def clean(line):
    return ANSI_RE.sub("", line)


def background(fn):
    def job():
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            log("server", f"バックグラウンドの処理に失敗: {e}")
    threading.Thread(target=job, daemon=True).start()


def load_doc(hid, project):
    d = os.path.join(DOCS_DIR, SAFE_RE.sub("_", hid), SAFE_RE.sub("_", project))
    meta = read_json(os.path.join(d, "meta.json"))
    if meta is None:
        return None
    for k in ("code", "features"):
        try:
            with open(os.path.join(d, f"{k}.md"), encoding="utf-8") as f:
                meta[k] = f.read()
        except FileNotFoundError:
            meta[k] = ""
    return meta


def host_list():
    res = []
    for hid, h in load_hosts().items():
        data = inv.load_inventory(hid)
        item = {"id": hid, "label": h.get("label") or h["host"], "host": h["host"], "groups": []}
        if data is None:
            item["error"] = "未調査（再調査を押してください）"
        else:
            item["groups"], _ = inv.systems_for(hid, data)
            item["discovered_at"] = data.get("discovered_at")
            item["hostname"] = data.get("hostname")
            d = os.path.join(DOCS_DIR, SAFE_RE.sub("_", hid))
            item["docs"] = sorted(x for x in os.listdir(d) if os.path.isfile(os.path.join(d, x, "meta.json"))) \
                if os.path.isdir(d) else []
        res.append(item)
    return res


def overview():
    """トップ画面用: VM ごとの最新の値と指摘の件数、ドメインの状態。"""
    hosts = load_hosts()
    run = health.latest()
    acks = health.load_acks()
    rows = []
    for hid, h in hosts.items():
        hd = ((run or {}).get("hosts") or {}).get(hid) or {}
        fs = [f for f in (run or {}).get("findings", []) if f["host"] == hid and f["key"] not in acks]
        last = metrics.last_host(hid)
        cs = hd.get("containers") or []
        rows.append({"id": hid, "ip": h["host"], "error": hd.get("error"),
                     "high": sum(f["sev"] == "high" for f in fs), "mid": sum(f["sev"] == "mid" for f in fs),
                     "new": sum(bool(f.get("new")) and f["sev"] != "low" for f in fs),
                     "top": list(dict.fromkeys(f"{f['target']}: {i18n.tr(f['title'])}" if f["target"] not in ("-", "/") else i18n.tr(f["title"])
                                       for f in fs if f["sev"] == "high"))[:3],
                     "disk": hd.get("disk"), "mem": hd.get("mem"), "cpus": hd.get("cpus"), "load": hd.get("load"),
                     "running": sum(c["status"] == "running" for c in cs), "containers": len(cs),
                     "sample": last, "spark": metrics.view(hid, days=2)["host"]})
    return {"run_at": (run or {}).get("run_at"), "hosts": rows, "domains": (run or {}).get("domains") or [],
            "metrics": metrics.JOB.status(), "notify": notify.status(), "gcp": {"signed_in": bool(gcp._creds()[0])}}


class Handler(BaseHTTPRequestHandler):
    server_version = "vm-log-viewer"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    # --- 共通
    def _guard(self):
        """DNS リバインディングと、ほかのサイトからの呼び出しを拒否する。"""
        if self.headers.get("Host", "") not in ALLOWED_HOSTS:
            self._json(403, {"error": "Host not allowed"})
            return False
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc not in ALLOWED_HOSTS:
            self._json(403, {"error": "Origin not allowed"})
            return False
        return True

    def _lang(self):
        """この要求の表示言語（画面の i18n.js が Cookie lv_lang に入れる）。"""
        c = SimpleCookie()
        try:
            c.load(self.headers.get("Cookie", ""))
        except CookieError:
            pass
        i18n.use(c["lv_lang"].value if "lv_lang" in c else None)

    def _json(self, code, obj):
        if not self.path.startswith("/api/doc"):
            obj = i18n.localize(obj, skip=RAW_KEYS)
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, url):
        self.send_response(302)
        self.send_header("Location", url)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _static(self, name, ctype):
        with open(os.path.join(STATIC_DIR, name), "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _body(self, limit=100_000):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError(f"本文が大きすぎます: {n}")
        return json.loads(self.rfile.read(n)) if n else {}

    def _target(self, qs):
        """クエリを検証して (VM の設定, kind, target, 行数, since, until) を返す。不正なら (None, エラー文)。"""
        hosts = load_hosts()
        hid, kind, target = qs.get("host", [""])[0], qs.get("kind", [""])[0], qs.get("target", [""])[0]
        try:
            lines = int(qs.get("lines", ["500"])[0])
            since = inv.parse_time(qs.get("since", [""])[0])
            until = inv.parse_time(qs.get("until", [""])[0])
        except ValueError as e:
            return None, str(e)
        if hid.startswith("gcp:"):   # Google Cloud の資源（Compute Engine・Cloud Run・Cloud SQL）
            err = self._gcp_check(hid, kind, target)
            if err:
                return None, err
            if lines not in inv.LINE_CHOICES:
                return None, f"行数は {inv.LINE_CHOICES} のどれか: {lines!r}"
            return ({"id": hid, "gcp": hid[4:]}, kind, target, lines, since, until), None
        if hid not in hosts:
            return None, f"不明な VM: {hid!r}"
        if lines not in inv.LINE_CHOICES:
            return None, f"行数は {inv.LINE_CHOICES} のどれか: {lines!r}"
        if (since or until) and kind == "file":
            return None, "ログファイルは期間を指定できません（末尾の行数だけ）"
        data = inv.load_inventory(hid)
        if data is None:
            return None, f"{hid} は未調査です（再調査してください）"
        _, allowed = inv.systems_for(hid, data)
        if (kind, target) not in allowed:
            return None, f"一覧にない対象: kind={kind!r} target={target!r}（再調査すると増えることがあります）"
        return (hosts[hid], kind, target, lines, since, until), None

    def _gcp_check(self, hid, kind, target):
        """Google Cloud の資源を指す host=gcp:<プロジェクト>・kind・target を確かめる。問題があればエラー文。"""
        project = hid[4:]
        if not GCP_ID_RE.match(project) or kind not in ("gce", "run", "sql") or not re.match(r"^[\w.\-]{1,222}$", target or ""):
            return f"不正な対象: host={hid!r} kind={kind!r} target={target!r}"
        if not gcp.status().get("signed_in"):
            return "Google Cloud にログインしていません"
        try:
            if not gcp.resource(project, kind, target):
                return f"一覧にない対象: kind={kind!r} target={target!r}"
        except gcp.GcpError as e:
            return gcp.api_error(e).get("error")
        return None

    # --- ルーティング
    def do_GET(self):
        if not self._guard():
            return
        self._lang()
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        p = u.path
        try:
            if p in ("/", "/index.html"):
                return self._static("index.html", "text/html; charset=utf-8")
            if p.startswith("/static/"):
                name = p[len("/static/"):]
                if STATIC_RE.match(name) and os.path.isfile(os.path.join(STATIC_DIR, name)):
                    return self._static(name, CTYPES[name.rsplit(".", 1)[-1]])
                return self._json(404, {"error": "not found"})
            if p.startswith("/api/gcp/"):
                return self.gcp_get(p[len("/api/gcp/"):], qs)
            routes = {
                "/api/ai/status": lambda: self._json(200, ai.status()),
                "/api/hosts": lambda: self._json(200, host_list()),
                "/api/overview": lambda: self._json(200, overview()),
                "/api/logs": lambda: self.api_logs(qs),
                "/api/follow": lambda: self.api_follow(qs),
                "/api/doc": lambda: self.api_doc(qs),
                "/api/health": lambda: self.api_health(qs),
                "/api/health/status": lambda: self._json(200, health.status()),
                "/api/access/summary": lambda: self._json(200, dict(access.summary(load_hosts()), status=access.status())),
                "/api/access/status": lambda: self._json(200, access.status()),
                "/api/access": lambda: self.api_access(qs),
                "/api/probers": lambda: self._json(200, access.probers(load_hosts())),
                "/api/metrics": lambda: self.api_metrics(qs),
                "/api/metrics/status": lambda: self._json(200, metrics.JOB.status()),
            }
            if p in routes:
                return routes[p]()
            self._json(404, {"error": "not found"})
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        if not self._guard():
            return
        self._lang()
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        p = u.path
        try:
            body = self._body(2_000_000 if p == "/api/ai/chat" else 100_000)
        except (ValueError, json.JSONDecodeError) as e:
            return self._json(400, {"error": f"JSON を読めません: {e}"})
        if p.startswith("/api/gcp/"):
            return self.gcp_post(p[len("/api/gcp/"):], body)
        routes = {
            "/api/discover": lambda: self.api_discover(qs),
            "/api/health/run": lambda: self.start_job(health.JOB, lambda: health.run_all(load_hosts())),
            "/api/health/ack": lambda: self.api_health_ack(body),
            "/api/access/run": lambda: self.start_job(access.JOB, lambda: access.run_all(load_hosts())),
            "/api/metrics/run": lambda: self.start_job(metrics.JOB, lambda: metrics.sample_all(load_hosts())),
            "/api/notify/test": self.api_notify_test,
            "/api/ai/chat": lambda: self.api_ai_chat(body),
        }
        if p in routes:
            return routes[p]()
        self._json(404, {"error": "not found"})

    # --- VM のログ
    def api_logs(self, qs):
        t, err = self._target(qs)
        if err:
            return self._json(400, {"error": err})
        h, kind, target, lines, since, until = t
        if h.get("gcp"):
            t0 = time.time()
            try:
                out = gcp.log_lines(h["gcp"], kind, target, lines, since, until)
            except gcp.GcpError as e:
                return self._json(e.status if 400 <= e.status < 600 else 500, {"error": gcp.api_error(e).get("error")})
            log("logs", f"{h['id']} {kind}:{target} n={lines} since={since} until={until} -> {len(out)}")
            return self._json(200, {"lines": out, "rc": 0, "elapsed": round(time.time() - t0, 2)})
        sem = host_sem(h["id"])
        if not sem.acquire(timeout=10):
            return self._json(429, {"error": "この VM への接続が混み合っています。少し待ってから再読込してください"})
        t0 = time.time()
        try:
            p = subprocess.run(ssh_argv(h) + [inv.remote_cmd(kind, target, lines, False, since, until)],
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=inv.FETCH_TIMEOUT)
        except subprocess.TimeoutExpired:
            return self._json(504, {"error": f"{inv.FETCH_TIMEOUT} 秒以内に応答がありませんでした"})
        finally:
            sem.release()
        out = [clean(l) for l in p.stdout.decode("utf-8", "replace").splitlines()]
        res = {"lines": out, "rc": p.returncode, "elapsed": round(time.time() - t0, 2)}
        if p.returncode != 0:
            res["stderr"] = p.stderr.decode("utf-8", "replace")[-500:]
        log("logs", f"{h['id']} {kind}:{target} n={lines} since={since} until={until} -> {len(out)} rc={p.returncode}")
        self._json(200, res)

    def _sse(self, event, data):
        msg = (f"event: {event}\n" if event else "") + f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
        self.wfile.write(msg.encode())
        self.wfile.flush()

    def api_follow(self, qs):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        t, err = self._target(qs)
        if err:
            return self._sse("fail", i18n.tr(err))
        h, kind, target, lines, since, _ = t
        if h.get("gcp"):
            return self._sse("fail", i18n.tr("Google Cloud のログは追いかけられません（「更新」で読み直してください）"))
        sem = host_sem(h["id"])
        if not sem.acquire(blocking=False):
            return self._sse("fail", i18n.tr(f"この VM への同時接続が上限（{SESSIONS_PER_HOST}）です。ほかのタブの追いかけを止めてください"))
        p = subprocess.Popen(ssh_argv(h) + [inv.remote_cmd(kind, target, lines, True, since)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        q = queue.Queue()

        def reader():
            for raw in iter(p.stdout.readline, b""):
                q.put(clean(raw.decode("utf-8", "replace").rstrip("\n")))
            q.put(None)
        threading.Thread(target=reader, daemon=True).start()
        deadline = time.time() + inv.FOLLOW_SECONDS + 10
        try:
            done = False
            while not done:
                if time.time() > deadline:
                    self._sse("end", i18n.tr(f"{inv.FOLLOW_SECONDS // 60} 分たったので自動停止しました"))
                    break
                try:
                    batch = [q.get(timeout=HEARTBEAT)]
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")   # ブラウザが閉じていればここで例外になる
                    self.wfile.flush()
                    continue
                while len(batch) < 500:
                    try:
                        batch.append(q.get_nowait())
                    except queue.Empty:
                        break
                if None in batch:
                    batch = [x for x in batch if x is not None]
                    done = True
                if batch:
                    self._sse(None, batch)
            else:
                self._sse("end", i18n.tr(f"リモート側で終了しました（rc={p.poll()}）"))
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            try:
                p.stdin.close()   # リモートの cat が EOF を受け取り、追いかけが止まる
            except OSError:
                pass
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
            sem.release()

    def api_discover(self, qs):
        hosts = load_hosts()
        which = qs.get("host", ["all"])[0]
        ids = list(hosts) if which == "all" else [which]
        if any(i not in hosts for i in ids):
            return self._json(400, {"error": f"不明な VM: {which!r}"})
        try:
            results = inv.discover_many(hosts, ids)
        except RuntimeError as e:
            return self._json(409, {"error": str(e)})
        self._json(200, {"results": results})

    def api_doc(self, qs):
        hid, project = qs.get("host", [""])[0], qs.get("project", [""])[0]
        if hid not in load_hosts() or not NAME_RE.match(project):
            return self._json(400, {"error": f"host={hid!r} project={project!r}"})
        doc = load_doc(hid, project)
        if not doc:
            return self._json(404, {"error": "このシステムの説明文書はありません"})
        self._json(200, doc)

    # --- 健康診断・集計・計測
    def start_job(self, job, fn):
        if job.status()["running"]:
            return self._json(409, {"error": f"{job.name}を実行中です"})
        background(fn)
        self._json(202, {"started": True})

    def api_health(self, qs):
        rid = qs.get("run", [""])[0] or next(iter(health.list_runs()), "")
        run = health.load_run(rid) if rid else None
        st = dict(health.status(), schedule=f"毎日 {HEALTH_HOUR}:00" if HEALTH_HOUR.isdigit() else "自動実行なし",
                  notify=notify.status())
        self._json(200, {"run": health.view(run) if run else None, "status": st})

    def api_health_ack(self, body):
        key = str(body.get("key") or "")
        if not re.match(r"^[\w.\-]+\|[\w\-]+\|[^|]{1,200}$", key):
            return self._json(400, {"error": f"key が不正: {key!r}"})
        health.save_ack(key, str(body.get("note") or ""), remove=bool(body.get("remove")))
        self._json(200, {"ok": True})

    def api_access(self, qs):
        hid, target = qs.get("host", [""])[0], qs.get("target", [""])[0]
        if hid not in load_hosts() or not NAME_RE.match(target):
            return self._json(400, {"error": "host または target が不正です"})
        c = access.container(hid, target)
        if not c:
            return self._json(404, {"error": "まだ集計していません（利用状況の画面で「今すぐ集計」を押してください）"})
        self._json(200, dict(c, job=access.status(), tz_offset_min=TZ_MIN))

    def api_metrics(self, qs):
        hid, container = qs.get("host", [""])[0], qs.get("container", [""])[0]
        try:
            days = min(30, max(1, int(qs.get("days", ["7"])[0])))
        except ValueError:
            days = 7
        if hid not in load_hosts() or (container and not NAME_RE.match(container)):
            return self._json(400, {"error": "host または container が不正です"})
        self._json(200, dict(metrics.view(hid, container or None, days), trends=metrics.trends(hid)))

    def api_notify_test(self):
        try:
            code = notify.send(i18n.T("VM ログビューア: 通知のテスト"), [i18n.T("この通知が届けば、健康診断の新しい指摘が届きます。")])
        except Exception as e:  # noqa: BLE001
            return self._json(400, {"error": f"{type(e).__name__}: {e}"})
        self._json(200, {"ok": True, "status": code})

    # --- AI への質問
    def api_ai_chat(self, body):
        st = ai.status()
        if not st["enabled"]:
            return self._json(503, {"error": f"AI は未設定です{'（' + st['error'] + '）' if st.get('error') else ''}",
                                    "provider": st["provider"], "how": st.get("how", [])})
        if not isinstance(body, dict):
            return self._json(400, {"error": "JSON のオブジェクトで送ってください"})
        hid, kind, target = (str(body.get(k) or "") for k in ("host", "kind", "target"))
        if hid.startswith("gcp:"):
            err = self._gcp_check(hid, kind, target)
            if err:
                return self._json(400, {"error": err})
            item = {"label": target, "image": (gcp.resource(hid[4:], kind, target) or {}).get("image") or ""}
            where = f"Google Cloud {hid[4:]}"
        else:
            hosts = load_hosts()
            data = inv.load_inventory(hid) if hid in hosts else None
            if data is None or (kind, target) not in inv.systems_for(hid, data)[1]:
                return self._json(400, {"error": f"一覧にない対象: host={hid!r} kind={kind!r} target={target!r}"})
            item = next((it for g in inv.systems_for(hid, data)[0] for it in g["items"]
                         if it["kind"] == kind and it["target"] == target), {})
            where = hosts[hid]["host"]
        ctx = {k: str(v)[:200] for k, v in (body.get("context") or {}).items() if k in ("range", "filter", "note")} \
            if isinstance(body.get("context"), dict) else {}
        body["context"] = dict(ctx, vm=where, system=item.get("label") or target, kind=kind, image=item.get("image") or "")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        gen = ai.stream(body)
        try:
            for kind_, value in gen:
                self._sse(kind_, value if kind_ == "text" else i18n.localize(value, skip=RAW_KEYS | {"preview"}))
        except ai.AiError as e:
            self._sse("fail", i18n.tr(str(e)))
        except (BrokenPipeError, ConnectionResetError):
            pass   # 画面で「停止」された
        except Exception as e:  # noqa: BLE001  通信の途中の切断・時間切れなど
            log("ai", f"失敗: {type(e).__name__}")
            try:
                self._sse("fail", f"{type(e).__name__}: {ai.redact(str(e))[:300]}")
            except OSError:
                pass
        finally:
            gen.close()

    # --- Google Cloud
    def _gcp(self, fn):
        try:
            return self._json(200, fn())
        except gcp.GcpError as e:
            return self._json(e.status if 400 <= e.status < 600 else 500, dict(gcp.api_error(e), reason=e.reason))

    def gcp_get(self, sub, qs):
        q = {k: v[0] for k, v in qs.items()}
        proj = q.get("project", "")
        if proj and not GCP_ID_RE.match(proj):
            return self._json(400, {"error": f"project が不正: {proj!r}"})
        if sub == "status":
            return self._json(200, gcp.status())
        if sub == "login":
            try:
                return self._redirect(gcp.login_url(f"http://{self.headers['Host']}/api/gcp/callback"))
            except gcp.GcpError as e:
                return self._json(400, {"error": str(e)})
        if sub == "callback":
            try:
                if q.get("error"):
                    raise gcp.GcpError(400, f"ログインが取り消されました: {q['error']}")
                gcp.finish_login(q.get("state"), q.get("code", ""))
            except gcp.GcpError as e:
                log("gcp", f"ログインに失敗: {e}")
                return self._redirect("/#gcp?login_error=" + re.sub(r"[^\w-]", "_", str(e.status)))
            return self._redirect("/#gcp")
        handlers = {
            "projects": lambda: {"projects": gcp.projects()},
            "inventory": lambda: gcp.inventory(proj),
            "logs": lambda: {"lines": gcp.logs(proj, q.get("kind", ""), q.get("name", ""), q.get("id", ""),
                                               q.get("severity", ""), int(q.get("hours", "24")))},
            "serial": lambda: {"lines": gcp.serial(proj, q.get("zone", ""), q.get("name", ""))},
            "objects": lambda: gcp.objects(q.get("bucket", ""), q.get("prefix", "")),
            "backups": lambda: {"backups": gcp.sql_backups(proj, q.get("name", ""))},
            "audit": lambda: {"entries": gcp.audit_tail()},
            "metrics": lambda: gcp.gce_metrics(proj, q.get("name", ""), max(1, min(30, int(q.get("days", "7") or 7)))),
        }
        if sub not in handlers:
            return self._json(404, {"error": "not found"})
        for k in ("name", "zone", "bucket", "id"):
            if q.get(k) and not re.match(r"^[\w.\-]{1,222}$", q[k]):
                return self._json(400, {"error": f"{k} が不正: {q[k]!r}"})
        if q.get("kind") and q["kind"] not in gcp.LOG_FILTERS:
            return self._json(400, {"error": f"kind が不正: {q['kind']!r}"})
        if q.get("severity") and q["severity"] not in ("", "WARNING", "ERROR"):
            return self._json(400, {"error": "severity は WARNING か ERROR"})
        return self._gcp(handlers[sub])

    def gcp_post(self, sub, body):
        if sub == "logout":
            gcp.logout()
            return self._json(200, {"ok": True})
        if sub == "action":
            b = {k: str(body.get(k) or "") for k in ("project", "kind", "action", "name", "zone", "confirm")}
            if not GCP_ID_RE.match(b["project"]) or not re.match(r"^[\w.\-]{1,100}$", b["name"]) or \
                    (b["zone"] and not re.match(r"^[a-z0-9\-]{1,63}$", b["zone"])):
                return self._json(400, {"error": "project・name・zone のどれかが不正です"})
            return self._gcp(lambda: gcp.act(**b))
        self._json(404, {"error": "not found"})


def main():
    srv = ThreadingHTTPServer((BIND, PORT), Handler)
    srv.daemon_threads = True
    log("server", f"VM ログビューア: http://127.0.0.1:{PORT}（bind {BIND}）")
    if HEALTH_HOUR.isdigit() and 0 <= int(HEALTH_HOUR) <= 23:
        health.start_scheduler(load_hosts, int(HEALTH_HOUR), after=lambda: access.run_all(load_hosts()))
    metrics.start_scheduler(load_hosts)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

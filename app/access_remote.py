"""
VM 上で `python3 - <開始日 YYYY-MM-DD> [コンテナ名 ...]` として実行する（読み取り専用）。
各コンテナの docker logs を開始日（ビューアのタイムゾーン）から読み、アクセスらしい行を日ごとに数えて JSON で返す。
ログの中身そのものは返さない（パスは数字や ID を伏せた型だけ、上位のみ）。Python 3.8 で動くこと。

日ごとの値: [ログ行数, 操作, ページ・静的, 400 以上・探査, 内部, 外部 IP の数]
  traefik のドメイン別だけ、続けて [5xx の数, 1 秒以上かかった数, 操作とページの応答時間の合計 ms]
  操作        : 400 未満で、ページ・静的・内部・探査のどれでもない要求（API など。実際の利用に近い）
  ページ・静的 : / や .js .css 画像など（人の閲覧とボットの両方を含む）
  400 以上・探査 : 400 以上、または .env / wp- / .php などの探査パス（/mcp・/sse は 2xx なら操作）
  内部        : /health /metrics、127.0.0.1 からの要求、OPTIONS / HEAD（数えない）
"""
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(minutes=int(os.environ.get("LV_TZ_OFFSET_MIN", "0"))))
PER_CONTAINER_TIMEOUT = 240

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
M = r"(?P<m>GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|CONNECT|PROPFIND)"
REQ = [
    # combined / uvicorn / werkzeug / gunicorn / nginx: "GET /x HTTP/1.1" 200
    re.compile(r'"' + M + r' (?P<p>\S+)(?: [^"]*)?" (?P<s>\d{3})\b'),
    # morgan dev / tiny / short: GET /x 200 1.234 ms
    re.compile(r'(?:^|\s)' + M + r' (?P<p>\S+) (?:HTTP/[\d.]+ )?(?P<s>\d{3})\b[^"\n]{0,40}?\bms\b'),
    # logfmt（grafana など）: method=GET path=/x status=200
    re.compile(r'method=' + M + r' path=(?P<p>\S+) status=(?P<s>\d{3})'),
    # gin: | 200 | 1ms | 1.2.3.4 | GET "/x"
    re.compile(r'\|\s*(?P<s>\d{3})\s*\|.*\|\s*' + M + r'\s+"(?P<p>[^"]+)"'),
    # http-proxy-middleware（前端から API への中継。状態コードなし）
    re.compile(r'\[HPM\] ' + M + r' (?P<p>\S+) ~>'),
]
MCP_PATH = re.compile(r"^/(mcp|sse)/?$", re.I)
PROBE = re.compile(
    r"\.(env|git|aws|ssh|svn|ds_store|htaccess|htpasswd)\b|wp-|wordpress|\.php\b|phpmyadmin|/cgi-bin|/boaform|/hnap|"
    r"/actuator|/solr|xmlrpc|/vendor/|/server-status|/owa/|/autodiscover|/_ignition|/telescope|/manager/html|"
    r"/\.vscode|/sftp|/config\.(json|ya?ml|js)$|/geoserver|/remote/login|/global-protect|/sslvpn|"
    r"/dana-na|/druid|/jenkins|/nacos|/backup|\.(sql|bak|zip|tar|gz|rar|7z|old)$|/administrator|"
    r"\.(asp|aspx|jsp|cgi|do|action)$|/shell|/eval|/setup\.cgi|/goform|/systembc|/developmentserver|/ecp/|/containers/json|"
    r"/v\d/\.env|/debug/|/\.well-known/(?!acme)|/api/v1/pods|/version$|/info\.php|/console/?$|"
    r"phpinfo|/_profiler|/_environment|/(env|info|trace|metrics\.json)$|credential|service-account|adminsdk|secret|"
    r"/\.(?!well-known)|id_(rsa|dsa|ecdsa|ed25519)|tfstate|web\.config|server-info|session/properties|/livewire/|"
    r"/(wp|wordpress|joomla|drupal|magento|laravel|symfony|struts|weblogic|jmx-console|invoker)\b|"
    r"/api(/v\d+)?/(debug|config|keys|env|settings|swagger|api-docs|graphql|auto_login|login/auto_login|actuator)\b|"
    r"/v\d/api-docs|/swagger|/api-docs", re.I)
# 画面用でない拡張子のファイルを直接取りに来る要求（SPA は何にでも 200 を返すので、状態コードでは区別できない）
FILE_EXT = re.compile(r"/[^/]+\.[A-Za-z0-9]{1,8}$")
# ドメインで直接公開している画面のコンテナでは、API らしいパス以外の GET は「ページ表示」として扱う
API_PATH = re.compile(r"/(api|graphql|rpc|trpc|socket\.io|ws|v\d+)(/|$)|/_next/data/", re.I)
STATIC = re.compile(
    r"^/(favicon\.ico|robots\.txt|sitemap\.xml|manifest\.json|site\.webmanifest|apple-touch-icon[^/]*)?$|"
    r"\.(js|mjs|css|map|png|jpe?g|gif|svg|ico|webp|avif|woff2?|ttf|eot|txt|xml|webmanifest|mp4|webm|mp3|pdf)$|"
    r"^/(_next|static|assets|build|public|images?|img|fonts?|media|icons?)/", re.I)
HEALTH = re.compile(r"^/(health|healthz|healthcheck|ping|metrics|status|ready|readyz|livez|api/health|api/healthz)/?$|"
                    r"^/\.well-known/acme-challenge/", re.I)
INTERNAL_SRC = re.compile(r"(?<![\d.])127\.0\.0\.1(?![\d])|\[::1\]|\b(kube-probe|Prometheus|Go-http-client/1\.1\" \"?-)\b")
IPV4 = re.compile(r"(?<![\d.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\d.])")
NORM = [(re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I), ":uuid"),
        (re.compile(r"/[0-9a-f]{16,}", re.I), "/:hex"), (re.compile(r"/[A-Za-z0-9_\-]{24,}"), "/:id"),
        (re.compile(r"/\d+"), "/:n"), (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+"), ":email")]


def public_ip(line):
    for m in IPV4.finditer(line):
        a, b = int(m.group(1)), int(m.group(2))
        if a in (10, 127, 0) or a >= 224 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168) or (a == 169 and b == 254) \
                or (a == 100 and 64 <= b <= 127):
            continue
        if max(int(x) for x in m.groups()) > 255:
            continue
        return m.group(0)
    return None


def norm_path(p):
    for rx, rep in NORM:
        p = rx.sub(rep, p)
    return p[:80]


def classify_parts(method, p, s, routed=False, internal=False):
    """1 件の要求を (区分, 型にしたパス) に分ける。routed = ドメインで公開している画面のコンテナ（または traefik 経由）。"""
    if not p.startswith("/"):
        return "miss", "(絶対 URL・不正な要求)"
    path = p.split("?", 1)[0].split("#", 1)[0]
    if HEALTH.search(path) or internal or method in ("OPTIONS", "HEAD"):
        return "internal", norm_path(path)
    if PROBE.search(path) or (s is not None and s >= 400):
        return "miss", norm_path(path)
    if MCP_PATH.search(path):   # MCP の正規の利用（2xx）。存在しないときの 404 は上の 400 以上で探査になる
        return "app", method + " " + norm_path(path)
    if STATIC.search(path):
        return "page", norm_path(path)
    if FILE_EXT.search(path):
        return "miss", norm_path(path)
    if routed and method == "GET" and not API_PATH.search(path):
        return "page", norm_path(path)
    return "app", method + " " + norm_path(path)


def classify(line, routed=False):
    """アクセス行なら (区分, 型にしたパス) を返す。そうでなければ None。"""
    for rx in REQ:
        m = rx.search(line)
        if not m:
            continue
        s = m.groupdict().get("s")
        return classify_parts(m.group("m"), m.group("p"), int(s) if s else None, routed, bool(INTERNAL_SRC.search(line)))
    return None


def traefik_entry(body):
    """traefik の JSON アクセスログ 1 行を (ドメイン, 区分, パス, 外部 IP, 状態コード, 応答 ms) にする。"""
    if not body.startswith("{") or '"RequestHost"' not in body:
        return None
    try:
        d = json.loads(body)
    except ValueError:
        return None
    host = (d.get("RequestHost") or "").lower().split(":")[0]
    if not d.get("RouterName"):
        host = "(ルーターなし・IP 直打ちなど)"
    client = d.get("ClientHost") or ""
    internal = client.startswith("127.") or client == "::1"
    st = d.get("DownstreamStatus")
    kind, path = classify_parts(d.get("RequestMethod") or "GET", d.get("RequestPath") or "/", int(st) if st else None,
                                True, internal)
    ms = int((d.get("Duration") or 0) / 1e6)
    return host, kind, path, public_ip(client) if client else None, int(st) if st else 0, ms


IDX = {"app": 1, "page": 2, "miss": 3, "internal": 4}


def scan(name, since_utc, routed=False):
    days, ips, top = {}, {}, {}
    doms = {}   # traefik のとき: ドメイン → {"days": {}, "ips": {}, "top": {}}
    probers = {}  # 探査・エラーを送ってきた外部 IP → 件数
    seen_req = False
    t0 = time.time()
    cmd = ["timeout", str(PER_CONTAINER_TIMEOUT), "nice", "-n", "19", "docker", "logs", "-t", "--since",
           since_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), name]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    hour_cache = {}
    for raw in p.stdout:
        line = raw.decode("utf-8", "replace")
        key = line[:13]  # 2026-12-15T03
        day = hour_cache.get(key)
        if day is None:
            try:
                day = (datetime.strptime(key, "%Y-%m-%dT%H").replace(tzinfo=timezone.utc).astimezone(TZ)).strftime("%Y-%m-%d")
            except ValueError:
                continue  # 時刻のない行（docker logs -t では通常出ない）
            hour_cache[key] = day
        d = days.get(day)
        if d is None:
            d = days[day] = [0, 0, 0, 0, 0, 0]
        d[0] += 1
        body = ANSI.sub("", line.split(" ", 1)[1] if " " in line else "").strip()
        te = traefik_entry(body)
        if te:
            host, kind, path, ip, st, ms = te
            dm = doms.setdefault(host, {"days": {}, "ips": {}, "top": {}})
            dd = dm["days"].setdefault(day, [0, 0, 0, 0, 0, 0, 0, 0, 0])
            dd[0] += 1
            dd[IDX[kind]] += 1
            if st >= 500:
                dd[6] += 1
            if kind in ("app", "page") and st != 101:   # 101 は WebSocket（長くつながるので時間に入れない）
                dd[7] += ms >= 1000
                dd[8] += min(ms, 30000)
            if kind == "miss" and ip:
                probers[ip] = probers.get(ip, 0) + 1
            if kind == "app":
                dm["top"][path] = dm["top"].get(path, 0) + 1
            if kind in ("app", "page") and ip:
                dm["ips"].setdefault(day, set()).add(ip)
            continue
        c = classify(body, routed)
        if not c:
            continue
        seen_req = True
        kind, path = c
        d[IDX[kind]] += 1
        if kind == "app":
            top[path] = top.get(path, 0) + 1
        ip = public_ip(body)
        if ip and kind in ("app", "page"):
            ips.setdefault(day, set()).add(ip)
        elif ip and kind == "miss":
            probers[ip] = probers.get(ip, 0) + 1
    rc = p.wait()
    for day, s in ips.items():
        days[day][5] = len(s)
    domains = {}
    for host, dm in doms.items():
        for day, s in dm["ips"].items():
            dm["days"][day][5] = len(s)
        domains[host] = {"days": dm["days"], "top": sorted(dm["top"].items(), key=lambda kv: -kv[1])[:8]}
    return {"days": days, "req_seen": seen_req, "top": sorted(top.items(), key=lambda kv: -kv[1])[:8],
            "truncated": rc == 124, "elapsed": round(time.time() - t0, 1), "domains": domains, "probers": probers}


def main():
    since_day = sys.argv[1]
    only = set(sys.argv[2:])
    since_utc = datetime.strptime(since_day, "%Y-%m-%d").replace(tzinfo=TZ).astimezone(timezone.utc)
    ids = subprocess.run(["docker", "ps", "-aq"], capture_output=True, text=True).stdout.split()
    meta = {}
    if ids:
        fmt = ('{{.Name}}\t{{index .Config.Labels "com.docker.compose.project"}}\t'
               '{{index .Config.Labels "com.docker.compose.service"}}\t{{.State.Status}}\t{{.Config.Image}}\t'
               '{{.State.FinishedAt}}\t{{range $k,$v := .Config.Labels}}{{$k}}={{$v}}\x1f{{end}}')
        out = subprocess.run(["docker", "inspect", "--format", fmt] + ids, capture_output=True, text=True).stdout
        for l in out.splitlines():
            parts = l.split("\t")
            if len(parts) < 7:
                continue
            name = parts[0].lstrip("/")
            routes = []
            for kv in parts[6].split("\x1f"):
                k, _, v = kv.partition("=")
                if k.startswith("traefik.http.routers.") and k.endswith(".rule"):
                    routes += re.findall(r"`([^`]+)`", " ".join(re.findall(r"Host\(([^)]*)\)", v)))
            meta[name] = {"project": parts[1] or None, "service": parts[2] or None, "status": parts[3],
                          "image": parts[4], "finished_at": parts[5], "routes": sorted(set(r.lower() for r in routes))}
    names = [n for n in meta if not only or n in only]
    res, errors = {}, []
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {n: ex.submit(scan, n, since_utc, bool(meta[n]["routes"])) for n in names}
        for n, f in futs.items():
            try:
                res[n] = dict(meta[n], **f.result())
            except Exception as e:  # noqa: BLE001
                errors.append("%s: %s" % (n, e))
    domains, probers = {}, {}
    for n, c in res.items():
        for ip, cnt in (c.pop("probers", None) or {}).items():
            probers[ip] = probers.get(ip, 0) + cnt
        for host, dm in (c.pop("domains", None) or {}).items():
            domains[host] = dict(dm, via=n)
    json.dump({"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "since": since_day,
               "containers": res, "domains": domains, "errors": errors,
               "probers": sorted(probers.items(), key=lambda kv: -kv[1])[:30]}, sys.stdout, ensure_ascii=False)


main()

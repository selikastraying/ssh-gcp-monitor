"""
Google Cloud の資源（Compute Engine・Cloud Run・Cloud SQL・Cloud Storage）を、ログインしたユーザーの権限で一覧・操作する。

認証は 2 通り（どちらもユーザー本人の権限。サービスアカウントの鍵は使わない）:
  1. gcloud の ADC（`hostctl.py gcp login` が作り、読み取り専用で渡す）: LV_GCP_ADC
  2. 画面から Google にログイン（OAuth・PKCE）: LV_GCP_CLIENT_ID / LV_GCP_CLIENT_SECRET（デスクトップ アプリの OAuth クライアント）
操作（起動・停止など）は名前の入力で確認し、data/gcp/audit.jsonl に記録する。LV_GCP_READONLY=1 で操作を無効にする。
"""
import base64
import calendar
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from common import CONFIG_DIR, data_path, now_iso, read_json, write_json

ADC_PATH = os.environ.get("LV_GCP_ADC", "")
CLIENT_ID = os.environ.get("LV_GCP_CLIENT_ID", "").strip()
CLIENT_SECRET = os.environ.get("LV_GCP_CLIENT_SECRET", "").strip()
READONLY = os.environ.get("LV_GCP_READONLY", "").strip() in ("1", "true", "yes") or \
    bool((read_json(os.path.join(CONFIG_DIR, "gcp.json")) or {}).get("readonly"))
TOKEN_PATH = data_path("gcp", "token.json")
AUDIT_PATH = data_path("gcp", "audit.jsonl")
TOKEN_URL = "https://oauth2.googleapis.com/token"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
SCOPES = ["openid", "https://www.googleapis.com/auth/userinfo.email",
          "https://www.googleapis.com/auth/cloud-platform" + (".read-only" if READONLY else "")]
CRM = "https://cloudresourcemanager.googleapis.com/v1"
COMPUTE = "https://compute.googleapis.com/compute/v1"
RUN = "https://run.googleapis.com/v2"
SQL = "https://sqladmin.googleapis.com/v1"
GCS = "https://storage.googleapis.com/storage/v1"
LOGGING = "https://logging.googleapis.com/v2"
MONITORING = "https://monitoring.googleapis.com/v3"

_lock = threading.Lock()
_access = {"token": None, "exp": 0, "source": None}
_pending = {}   # state → {"verifier", "redirect", "t"}


class GcpError(Exception):
    def __init__(self, status, message, reason=None):
        super().__init__(message)
        self.status, self.reason = status, reason


# ---------------------------------------------------------------- 認証
def _creds():
    """使う資格情報（refresh token を持つ authorized_user 形式）と、その出どころ。"""
    tok = read_json(TOKEN_PATH)
    if tok and tok.get("refresh_token"):
        return tok, "oauth"
    if ADC_PATH and os.path.isfile(ADC_PATH):
        adc = read_json(ADC_PATH) or {}
        if adc.get("type") == "authorized_user" and adc.get("refresh_token"):
            return adc, "adc"
    return None, None


def status():
    c, src = _creds()
    out = {"signed_in": bool(c), "source": src, "oauth_available": bool(CLIENT_ID and CLIENT_SECRET),
           "adc_configured": bool(ADC_PATH and os.path.isfile(ADC_PATH)), "readonly": READONLY}
    if c:
        try:
            out["email"] = whoami()
        except GcpError as e:
            out.update(signed_in=False, error=str(e))
    return out


def _post_form(url, fields):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        raise GcpError(e.code, f"トークンの取得に失敗しました: HTTP {e.code} {body[:300]}")


def token():
    with _lock:
        if _access["token"] and _access["exp"] - 60 > time.time():
            return _access["token"]
        c, src = _creds()
        if not c:
            raise GcpError(401, "Google Cloud にログインしていません")
        try:
            r = _post_form(TOKEN_URL, {"client_id": c["client_id"], "client_secret": c["client_secret"],
                                       "refresh_token": c["refresh_token"], "grant_type": "refresh_token"})
        except GcpError as e:
            if "invalid_grant" in str(e):
                how = "`python3 hostctl.py gcp login`" if src == "adc" else "画面の「Google でログイン」"
                raise GcpError(401, f"Google のログインが期限切れか取り消されています（invalid_grant）。{how} で再ログインしてください")
            raise
        if not r.get("access_token"):
            raise GcpError(401, f"トークンが空です: keys={sorted(r)}")
        _access.update(token=r["access_token"], exp=time.time() + int(r.get("expires_in", 3600)), source=src)
        return _access["token"]


def login_url(redirect_uri):
    if not (CLIENT_ID and CLIENT_SECRET):
        raise GcpError(400, "OAuth クライアントが設定されていません（.env の LV_GCP_CLIENT_ID / LV_GCP_CLIENT_SECRET）")
    verifier = secrets.token_urlsafe(64)
    state = secrets.token_urlsafe(24)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    now = time.time()
    for k in [k for k, v in _pending.items() if now - v["t"] > 600]:
        _pending.pop(k, None)
    _pending[state] = {"verifier": verifier, "redirect": redirect_uri, "t": now}
    q = {"client_id": CLIENT_ID, "redirect_uri": redirect_uri, "response_type": "code", "scope": " ".join(SCOPES),
         "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
         "access_type": "offline", "prompt": "consent"}
    return AUTH_URL + "?" + urllib.parse.urlencode(q)


def finish_login(state, code):
    p = _pending.pop(state or "", None)
    if not p or time.time() - p["t"] > 600:
        raise GcpError(400, "ログインの手続きが見つからないか、期限が切れました。もう一度ログインしてください")
    r = _post_form(TOKEN_URL, {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "code": code,
                               "code_verifier": p["verifier"], "redirect_uri": p["redirect"],
                               "grant_type": "authorization_code"})
    if not r.get("refresh_token"):
        raise GcpError(400, f"refresh token が返りませんでした: keys={sorted(r)}")
    write_json(TOKEN_PATH, {"type": "authorized_user", "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
                            "refresh_token": r["refresh_token"], "scope": r.get("scope"), "created": now_iso()}, mode=0o600)
    with _lock:
        _access.update(token=r.get("access_token"), exp=time.time() + int(r.get("expires_in", 3600)), source="oauth")


def logout():
    tok = read_json(TOKEN_PATH)
    if tok and tok.get("refresh_token"):
        try:
            _post_form(REVOKE_URL, {"token": tok["refresh_token"]})
        except GcpError:
            pass
        os.remove(TOKEN_PATH)
    with _lock:
        _access.update(token=None, exp=0, source=None)


# ---------------------------------------------------------------- API 呼び出し
def call(method, url, body=None, params=None, quota_project=None):
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    headers = {"Authorization": f"Bearer {token()}", "Accept": "application/json"}
    if quota_project:
        headers["x-goog-user-project"] = quota_project
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            err = json.loads(raw).get("error") or {}
        except ValueError:
            err = {"message": raw[:300]}
        if isinstance(err, str):
            err = {"message": err}
        reason = next((d.get("reason") for d in err.get("details") or [] if d.get("reason")), None) or \
            next((x.get("reason") for x in err.get("errors") or [] if x.get("reason")), None)
        raise GcpError(e.code, err.get("message") or f"HTTP {e.code}", reason)
    except urllib.error.URLError as e:
        raise GcpError(502, f"接続できません: {e.reason}")


def pages(url, key, params=None, limit=20):
    params = dict(params or {})
    out = []
    for _ in range(limit):
        r = call("GET", url, params=params)
        out += r.get(key) or []
        if not r.get("nextPageToken"):
            break
        params["pageToken"] = r["nextPageToken"]
    return out


def api_error(e):
    """画面に出す短い説明。API が無効な場合は有効にする場所を示す。"""
    if e.reason in ("SERVICE_DISABLED", "accessNotConfigured"):
        return {"disabled": True, "error": "この API はプロジェクトで有効になっていません"}
    if e.status == 403:
        return {"error": f"権限がありません: {e}"}
    return {"error": str(e)}


def whoami():
    return call("GET", "https://openidconnect.googleapis.com/v1/userinfo").get("email")


def projects():
    rows = pages(f"{CRM}/projects", "projects", {"filter": "lifecycleState:ACTIVE"})
    return sorted(({"id": p["projectId"], "name": p.get("name"), "number": p.get("projectNumber")} for p in rows),
                  key=lambda p: p["id"])


def _last(url):
    return (url or "").rsplit("/", 1)[-1]


def instances(project):
    r = call("GET", f"{COMPUTE}/projects/{project}/aggregated/instances", params={"maxResults": 500})
    out = []
    for zone, v in (r.get("items") or {}).items():
        for i in v.get("instances") or []:
            nics = i.get("networkInterfaces") or []
            ext = [ac.get("natIP") for n in nics for ac in n.get("accessConfigs") or [] if ac.get("natIP")]
            out.append({"name": i["name"], "id": i["id"], "zone": _last(zone), "status": i["status"],
                        "machine": _last(i.get("machineType")), "internal_ip": [n.get("networkIP") for n in nics],
                        "external_ip": ext, "created": i.get("creationTimestamp"),
                        "preemptible": (i.get("scheduling") or {}).get("preemptible", False)})
    return sorted(out, key=lambda x: (x["zone"], x["name"]))


def run_services(project):
    rows = pages(f"{RUN}/projects/{project}/locations/-/services", "services")
    out = []
    for s in rows:
        name = s["name"]
        cond = {c.get("type"): c for c in s.get("conditions") or []}
        ready = (s.get("terminalCondition") or cond.get("Ready") or {}).get("state")
        try:
            pol = call("GET", f"{RUN}/{name}:getIamPolicy")
            public = any("allUsers" in b.get("members", []) and b.get("role") == "roles/run.invoker"
                         for b in pol.get("bindings") or [])
        except GcpError:
            public = None
        out.append({"name": _last(name), "region": name.split("/")[3], "url": s.get("uri"), "ready": ready,
                    "ingress": s.get("ingress"), "public": public, "updated": s.get("updateTime"),
                    "image": ((s.get("template") or {}).get("containers") or [{}])[0].get("image"),
                    "revision": _last(s.get("latestReadyRevision"))})
    return sorted(out, key=lambda x: (x["region"], x["name"]))


def sql_instances(project):
    rows = call("GET", f"{SQL}/projects/{project}/instances").get("items") or []
    out = []
    for i in rows:
        st = i.get("settings") or {}
        ipc = st.get("ipConfiguration") or {}
        nets = [n.get("value") for n in ipc.get("authorizedNetworks") or []]
        out.append({"name": i["name"], "region": i.get("region"), "version": i.get("databaseVersion"),
                    "state": i.get("state"), "activation": st.get("activationPolicy"), "tier": st.get("tier"),
                    "public_ip": [a["ipAddress"] for a in i.get("ipAddresses") or [] if a.get("type") == "PRIMARY"],
                    "authorized_networks": nets, "open_to_world": "0.0.0.0/0" in nets,
                    "require_ssl": ipc.get("requireSsl") or ipc.get("sslMode") in ("ENCRYPTED_ONLY", "TRUSTED_CLIENT_CERTIFICATE_REQUIRED"),
                    "backups": (st.get("backupConfiguration") or {}).get("enabled", False),
                    "disk_gb": st.get("dataDiskSizeGb")})
    return out


def sql_backups(project, instance):
    rows = call("GET", f"{SQL}/projects/{project}/instances/{instance}/backupRuns", params={"maxResults": 20}).get("items") or []
    return [{"id": b.get("id"), "status": b.get("status"), "type": b.get("type"), "start": b.get("startTime"),
             "end": b.get("endTime"), "error": (b.get("error") or {}).get("message")} for b in rows]


def buckets(project):
    rows = pages(f"{GCS}/b", "items", {"project": project, "maxResults": 500})
    out = []
    for b in rows:
        iam = b.get("iamConfiguration") or {}
        pap = iam.get("publicAccessPrevention")
        try:
            pol = call("GET", f"{GCS}/b/{urllib.parse.quote(b['name'])}/iam")
            public = any(m in ("allUsers", "allAuthenticatedUsers") for bd in pol.get("bindings") or [] for m in bd.get("members", []))
        except GcpError:
            public = None
        out.append({"name": b["name"], "location": b.get("location"), "class": b.get("storageClass"),
                    "created": b.get("timeCreated"), "public": public, "prevention": pap,
                    "uniform": (iam.get("uniformBucketLevelAccess") or {}).get("enabled", False),
                    "versioning": (b.get("versioning") or {}).get("enabled", False)})
    return sorted(out, key=lambda x: x["name"])


def objects(bucket, prefix=""):
    r = call("GET", f"{GCS}/b/{urllib.parse.quote(bucket)}/o",
             params={"prefix": prefix, "delimiter": "/", "maxResults": 300,
                     "fields": "prefixes,items(name,size,updated,contentType),nextPageToken"})
    return {"prefixes": r.get("prefixes") or [], "truncated": bool(r.get("nextPageToken")),
            "items": [{"name": o["name"], "size": int(o.get("size") or 0), "updated": o.get("updated"),
                       "type": o.get("contentType")} for o in r.get("items") or []]}


LOG_FILTERS = {
    "run": 'resource.type="cloud_run_revision" AND resource.labels.service_name="{name}"',
    "sql": 'resource.type="cloudsql_database" AND resource.labels.database_id="{project}:{name}"',
    "vm": 'resource.type="gce_instance" AND resource.labels.instance_id="{id}"',
}


def logs(project, kind, name, ident="", severity="", hours=24, limit=300):
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours * 3600))
    flt = LOG_FILTERS[kind].format(name=name, project=project, id=ident) + f' AND timestamp>="{since}"'
    if severity:
        flt += f" AND severity>={severity}"
    body = {"resourceNames": [f"projects/{project}"], "filter": flt, "orderBy": "timestamp desc", "pageSize": limit}
    # gcloud の ADC は quota project が無いと gcloud 共有の割り当てで数えられ、すぐ quota exceeded になる。
    # 対象のプロジェクトを quota project にし、その権限（serviceusage.services.use）が無ければ付けずに呼び直す
    try:
        r = call("POST", f"{LOGGING}/entries:list", body, quota_project=project)
    except GcpError as e:
        if e.status not in (400, 403):
            raise
        r = call("POST", f"{LOGGING}/entries:list", body)
    return [f'{e.get("timestamp", "")[:23]} {e.get("severity", "DEFAULT"):<8} {entry_text(e)}' for e in reversed(r.get("entries") or [])]


def entry_text(e):
    """ログの 1 件から本文を取り出す（textPayload・jsonPayload.message・HTTP 要求・監査ログの順）。"""
    msg = e.get("textPayload")
    if msg is None and e.get("jsonPayload") is not None:
        jp = e["jsonPayload"]
        msg = jp.get("message") or jp.get("msg") or json.dumps(jp, ensure_ascii=False)
    if msg is None and e.get("httpRequest"):
        h = e["httpRequest"]
        msg = f'{h.get("requestMethod")} {h.get("requestUrl")} {h.get("status")} {h.get("latency", "")}'
    if msg is None and e.get("protoPayload"):
        msg = (e["protoPayload"].get("methodName") or "") + " " + str(e["protoPayload"].get("status") or "")
    return str(msg or "").replace("\n", " ⏎ ")[:4000]


# ---------------------------------------------------------------- ログ画面・健康診断から使う（読み取りだけ）
# 左の一覧の種類 → Cloud Logging の資源の条件
KIND_KEYS = {"gce": "vms", "run": "run", "sql": "sql", "gcs": "buckets"}
_inv_cache = {}   # project → (取得時刻, inventory)


def inventory_cached(project, ttl=300):
    t, v = _inv_cache.get(project, (0, None))
    if v is None or time.time() - t > ttl:
        v = inventory(project)
        _inv_cache[project] = (time.time(), v)
    return v


def resource(project, kind, name):
    """一覧にある資源なら、その辞書を返す（無ければ None）。"""
    key = KIND_KEYS.get(kind)
    if not key:
        return None
    return next((r for r in inventory_cached(project).get(key) or [] if r["name"] == name), None)


def resource_filter(project, kind, r):
    if kind == "gce":
        return f'resource.type="gce_instance" AND resource.labels.instance_id="{r["id"]}"'
    if kind == "run":
        return f'resource.type="cloud_run_revision" AND resource.labels.service_name="{r["name"]}"'
    if kind == "sql":
        return f'resource.type="cloudsql_database" AND resource.labels.database_id="{project}:{r["name"]}"'
    raise GcpError(400, "この種類の資源にはログがありません")


def _iso(v, default_hours=None):
    """'2h' '3d' '30m' や ISO 8601 を、Cloud Logging に渡せる RFC 3339 にする。"""
    if not v:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - default_hours * 3600)) if default_hours else None
    m = re.match(r"^(\d+)([mhd])$", v)
    if m:
        sec = int(m.group(1)) * {"m": 60, "h": 3600, "d": 86400}[m.group(2)]
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - sec))
    return v


def entries(project, flt, limit=1000, order="desc"):
    """entries:list をページ送りしながら最大 limit 件取る。対象のプロジェクトを quota project にする（無理なら付けない）。"""
    body = {"resourceNames": [f"projects/{project}"], "filter": flt, "orderBy": f"timestamp {order}",
            "pageSize": min(1000, limit)}
    out, qp = [], project
    while len(out) < limit:
        try:
            r = call("POST", f"{LOGGING}/entries:list", body, quota_project=qp)
        except GcpError as e:
            if qp and e.status in (400, 403):
                qp = None
                continue
            raise
        out += r.get("entries") or []
        if not r.get("nextPageToken"):
            break
        body["pageToken"] = r["nextPageToken"]
    return out[:limit]


def log_lines(project, kind, name, lines=500, since=None, until=None):
    """ログ画面用: 新しい側から lines 件を、古い順の「時刻 重大度 本文」の行で返す。期間の指定が無ければ 7 日。"""
    r = resource(project, kind, name)
    if not r:
        raise GcpError(404, f"一覧にない資源: {kind}/{name}")
    flt = resource_filter(project, kind, r) + f' AND timestamp>="{_iso(since, 24 * 7)}"'
    if until:
        flt += f' AND timestamp<"{_iso(until)}"'
    es = entries(project, flt, limit=lines)
    return [f'{e.get("timestamp", "")} {e.get("severity", "DEFAULT"):<8} {entry_text(e)}' for e in reversed(es)]


# 本文から探すエラーの語（syslog は重大度が DEFAULT のままなので、本文で見る）
ERROR_WORDS = r"(?i)(error|exception|fatal|traceback|panic|segfault|out of memory|oom-kill|killed process|failed password|authentication failed|invalid user)"


def error_entries(project, kind, r, hours=24, limit=2000):
    """健康診断用: 1 つの資源の直近のエラーらしいログ（新しい側から最大 limit 件）。"""
    flt = (resource_filter(project, kind, r) + f' AND timestamp>="{_iso(None, hours)}" AND (severity>=ERROR OR '
           f'(severity<=INFO AND (textPayload=~"{ERROR_WORDS}" OR jsonPayload.message=~"{ERROR_WORDS}")))')
    return entries(project, flt, limit=limit)


def entry_resource(project, e):
    """ログの 1 件が、どの資源（種類, 名前）のものか。"""
    res = e.get("resource") or {}
    lab = res.get("labels") or {}
    t = res.get("type")
    if t == "gce_instance":
        return "gce", (e.get("labels") or {}).get("compute.googleapis.com/resource_name") or lab.get("instance_id")
    if t == "cloud_run_revision":
        return "run", lab.get("service_name")
    if t == "cloudsql_database":
        return "sql", (lab.get("database_id") or "").split(":", 1)[-1]
    return None, None


# Cloud Monitoring の指標（Compute Engine）。メモリとディスクは Ops Agent が入っている VM だけ
GCE_METRICS = [
    ("cpu", "compute.googleapis.com/instance/cpu/utilization", "", 100.0),
    ("mem", "agent.googleapis.com/memory/percent_used", ' AND metric.labels.state="used"', 1.0),
    ("disk", "agent.googleapis.com/disk/percent_used", ' AND metric.labels.state="used"', 1.0),
]
# snap などの読み取り専用の loop デバイスは常に 100% なので数えない
SKIP_DEVICE = re.compile(r"^/dev/loop|^tmpfs|^overlay|^shm|^/dev/sr")


def _series(project, mtype, extra, start, end, align_sec, reducer="REDUCE_MEAN", group=None):
    params = {"filter": f'metric.type="{mtype}"{extra}', "interval.startTime": start, "interval.endTime": end,
              "aggregation.alignmentPeriod": f"{align_sec}s", "aggregation.perSeriesAligner": "ALIGN_MEAN"}
    if group:
        params["aggregation.crossSeriesReducer"] = reducer
        params["aggregation.groupByFields"] = group
    out, token = [], None
    for _ in range(10):
        if token:
            params["pageToken"] = token
        try:
            r = call("GET", f"{MONITORING}/projects/{project}/timeSeries", params=params, quota_project=project)
        except GcpError as e:
            if e.status not in (400, 403):
                raise
            r = call("GET", f"{MONITORING}/projects/{project}/timeSeries", params=params)
        out += r.get("timeSeries") or []
        token = r.get("nextPageToken")
        if not token:
            break
    return out


def _pt_value(p):
    v = p.get("value") or {}
    return v.get("doubleValue", v.get("int64Value"))


def gce_metrics(project, name, days=7):
    """資源のタブ用: 1 台の CPU・メモリ・ディスク使用率（%）の推移。[[UNIX 秒, 値], ...]（古い順）"""
    r = resource(project, "gce", name)
    if not r:
        raise GcpError(404, f"一覧にない資源: gce/{name}")
    end = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    start = _iso(f"{days}d")
    align = 3600 if days > 2 else 600
    out = {}
    for key, mtype, extra, scale in GCE_METRICS:
        ts = _series(project, mtype, extra + f' AND resource.labels.instance_id="{r["id"]}"', start, end, align,
                     reducer="REDUCE_MAX", group=None if key == "disk" else "resource.labels.instance_id")
        pts = {}
        for s in ts:
            if SKIP_DEVICE.match(((s.get("metric") or {}).get("labels") or {}).get("device", "")):
                continue
            for p in s.get("points") or []:
                t = (p.get("interval") or {}).get("endTime", "")
                v = _pt_value(p)
                if v is None:
                    continue
                sec = _parse_rfc3339(t)
                pts[sec] = max(pts.get(sec, 0), round(float(v) * scale, 1))
        out[key] = sorted(pts.items())
    return out


def gce_latest(project, hours=1):
    """健康診断用: プロジェクトの全 VM のいまのメモリ使用率とディスク使用率（%。最も使っているデバイス）。
    {instance_id: {"mem":, "disk":, "disk_device":}}"""
    end = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    start = _iso(f"{hours}h")
    out = {}
    for key, mtype, extra, scale in GCE_METRICS[1:]:
        for s in _series(project, mtype, extra, start, end, hours * 3600, reducer="REDUCE_MAX",
                         group=None if key == "disk" else "resource.labels.instance_id"):
            iid = ((s.get("resource") or {}).get("labels") or {}).get("instance_id")
            dev = ((s.get("metric") or {}).get("labels") or {}).get("device", "")
            pts = s.get("points") or []
            if not iid or not pts or _pt_value(pts[0]) is None or SKIP_DEVICE.match(dev):
                continue
            v = round(float(_pt_value(pts[0])) * scale, 1)
            cur = out.setdefault(iid, {})
            if v >= cur.get(key, -1):
                cur[key] = v
                if key == "disk":
                    cur["disk_device"] = dev
    return out


def _parse_rfc3339(t):
    try:
        return calendar.timegm(time.strptime(t[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0


def serial(project, zone, name):
    r = call("GET", f"{COMPUTE}/projects/{project}/zones/{zone}/instances/{name}/serialPort", params={"port": 1})
    return (r.get("contents") or "").splitlines()[-2000:]


# ---------------------------------------------------------------- 操作（起動・停止など）
ACTIONS = {
    ("vm", "start"): "起動", ("vm", "stop"): "停止", ("vm", "reset"): "強制再起動",
    ("sql", "start"): "起動", ("sql", "stop"): "停止", ("sql", "restart"): "再起動",
}


def audit(entry):
    os.makedirs(os.path.dirname(AUDIT_PATH), exist_ok=True)
    with open(AUDIT_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def audit_tail(n=50):
    try:
        with open(AUDIT_PATH, encoding="utf-8") as f:
            return [json.loads(l) for l in f.readlines()[-n:]][::-1]
    except FileNotFoundError:
        return []


def act(project, kind, action, name, zone="", confirm=""):
    """確認の文字列（資源の名前）が一致したときだけ実行する。戻り値は API の operation。"""
    if READONLY:
        raise GcpError(403, "読み取り専用モードです（LV_GCP_READONLY）")
    if (kind, action) not in ACTIONS:
        raise GcpError(400, f"できない操作: {kind}/{action}")
    if confirm != name:
        raise GcpError(400, f"確認のため、資源の名前「{name}」をそのまま入力してください")
    entry = {"at": now_iso(), "project": project, "kind": kind, "action": action, "name": name, "zone": zone}
    try:
        if kind == "vm":
            op = call("POST", f"{COMPUTE}/projects/{project}/zones/{zone}/instances/{name}/{action}")
        elif action == "restart":
            op = call("POST", f"{SQL}/projects/{project}/instances/{name}/restart")
        else:
            op = call("PATCH", f"{SQL}/projects/{project}/instances/{name}",
                      {"settings": {"activationPolicy": "ALWAYS" if action == "start" else "NEVER"}})
    except GcpError as e:
        audit(dict(entry, ok=False, error=str(e)))
        raise
    audit(dict(entry, ok=True, operation=op.get("name")))
    return {"operation": op.get("name"), "status": op.get("status")}


def findings(project, inv):
    """一覧の結果から、公開しすぎ・止め忘れの可能性を指摘する。"""
    out = []
    for b in inv.get("buckets") or []:
        if b.get("public"):
            out.append({"sev": "high", "target": f"gs://{b['name']}", "title": "バケットが誰でも読める設定です（allUsers）"})
    for s in inv.get("sql") or []:
        if s.get("open_to_world"):
            out.append({"sev": "high", "target": s["name"], "title": "Cloud SQL が 0.0.0.0/0 からの接続を許可しています"})
        if s.get("state") == "RUNNABLE" and not s.get("backups"):
            out.append({"sev": "mid", "target": s["name"], "title": "Cloud SQL の自動バックアップが無効です"})
    for v in inv.get("vms") or []:
        if v["status"] == "RUNNING" and v.get("external_ip"):
            out.append({"sev": "low", "target": v["name"], "title": f"外部 IP を持つ VM（{', '.join(v['external_ip'])}）"})
    for r in inv.get("run") or []:
        if r.get("public"):
            out.append({"sev": "low", "target": r["name"], "title": "Cloud Run が認証なしで呼べます（allUsers）"})
    return out


def inventory(project):
    """4 種類の資源をまとめて取る。API ごとの失敗は、その欄にエラーとして入れる。"""
    out, errs = {}, {}
    for key, fn in (("vms", instances), ("run", run_services), ("sql", sql_instances), ("buckets", buckets)):
        try:
            out[key] = fn(project)
        except GcpError as e:
            out[key] = None
            errs[key] = api_error(e)
    out["errors"] = errs
    out["findings"] = findings(project, out)
    return out

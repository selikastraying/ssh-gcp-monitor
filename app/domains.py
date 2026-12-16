"""公開しているドメインを外から確かめる（DNS の向き先・証明書の期限・HTTP の応答）。読み取りのみ。"""
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

HOST_RULE = re.compile(r"Host\(([^)]*)\)")
NAME_RE = re.compile(r"^[a-z0-9.-]+\.[a-z]{2,}$")
CDN_HEADERS = ("cf-ray", "x-amz-cf-id", "x-served-by", "x-vercel-id", "x-akamai-transformed", "x-fastly-request-id")


def hosts_from_rules(rules):
    out = set()
    for r in rules or []:
        for inner in HOST_RULE.findall(r):
            out.update(h.lower() for h in re.findall(r"`([^`]+)`", inner))
    return sorted(h for h in out if NAME_RE.match(h))


def _resolve(name):
    try:
        return sorted({a[4][0] for a in socket.getaddrinfo(name, 443, proto=socket.IPPROTO_TCP)})
    except socket.gaierror:
        return []


def _cert(name):
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((name, 443), timeout=8) as s, ctx.wrap_socket(s, server_hostname=name) as t:
            na = t.getpeercert().get("notAfter")
        exp = datetime.fromtimestamp(ssl.cert_time_to_seconds(na), timezone.utc)
        return {"cert_expires": exp.isoformat(timespec="seconds"),
                "cert_days": int((exp - datetime.now(timezone.utc)).total_seconds() // 86400)}
    except ssl.SSLCertVerificationError as e:
        return {"cert_error": e.verify_message or str(e)}
    except (OSError, ssl.SSLError) as e:
        return {"cert_error": f"TLS で接続できません: {e}"}


def _http(name):
    req = urllib.request.Request(f"https://{name}/", headers={"User-Agent": "vm-log-viewer-check"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            status, headers = r.status, r.headers
    except urllib.error.HTTPError as e:
        status, headers = e.code, e.headers
    except Exception as e:  # noqa: BLE001
        return {"http_error": str(getattr(e, "reason", e))[:200], "ms": int((time.time() - t0) * 1000)}
    server = (headers.get("server") or "").lower()
    cdn = any(h in headers for h in CDN_HEADERS) or server in ("cloudflare", "cloudfront", "vercel")
    return {"http_status": status, "ms": int((time.time() - t0) * 1000), "cdn": cdn, "server": headers.get("server")}


def check(name, vm_ip):
    r = {"domain": name, "ips": _resolve(name)}
    if not r["ips"]:
        r["dns"] = "none"
        return r
    r["dns"] = "ok" if vm_ip in r["ips"] else "other"
    r.update(_cert(name))
    r.update(_http(name))
    if r["dns"] == "other" and r.get("cdn"):
        r["dns"] = "cdn"
    return r


def check_all(targets):
    """targets: [(domain, vm_id, vm_ip, container)]。同じドメインは 1 回だけ確かめる。"""
    seen = {}
    for d, hid, ip, c in targets:
        seen.setdefault(d, (hid, ip, c))
    with ThreadPoolExecutor(max_workers=16) as ex:
        futs = {d: ex.submit(check, d, ip) for d, (hid, ip, c) in seen.items()}
        out = []
        for d, f in futs.items():
            hid, ip, c = seen[d]
            try:
                r = f.result()
            except Exception as e:  # noqa: BLE001
                r = {"domain": d, "error": f"{type(e).__name__}: {e}"}
            out.append(dict(r, host=hid, container=c))
    return sorted(out, key=lambda r: (r["host"], r["domain"]))


def findings(results, add, hits):
    """hits(vm_id, domain) は traefik が直近 3 日に受けた件数（記録が無ければ None）。"""
    for r in results:
        d, hid = r["domain"], r["host"]
        if r.get("dns") == "none":
            add(hid, "mid", "dns_none", d, f"{d} が DNS に登録されていません", "使っていないドメインなら、traefik のルートを外せます。")
            continue
        if r.get("dns") in ("other", "cdn"):
            n = hits(hid, d)
            if r["dns"] == "other" or n == 0:
                add(hid, "mid", "dns_other", d, f"{d} へのアクセスがこの VM に届いていません",
                    f"DNS の答え: {', '.join(r['ips'])}" + ("（CDN 経由）" if r["dns"] == "cdn" else "") +
                    ("、traefik の直近 3 日の受信 0 件" if n == 0 else "") +
                    "。移転済みなら、この VM のコンテナとルートは不要かもしれません。")
                continue
        if r.get("cert_error"):
            add(hid, "high", "cert_invalid", d, f"{d} の証明書が無効です", r["cert_error"])
        elif r.get("cert_days") is not None and r["cert_days"] < 21:
            add(hid, "high" if r["cert_days"] < 7 else "mid", "cert_expiring", d,
                f"{d} の証明書があと {r['cert_days']} 日で切れます", f"期限 {r['cert_expires']}。自動更新が失敗していないか traefik のログを確認してください。")
        if r.get("http_error"):
            add(hid, "mid", "http_down", d, f"{d} に HTTPS でつながりません", r["http_error"])
        elif (r.get("http_status") or 0) >= 500:
            add(hid, "mid", "http_5xx", d, f"{d} がエラー {r['http_status']} を返しています", f"応答 {r.get('ms')} ms")

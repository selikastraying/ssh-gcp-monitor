"""健康診断で新しく出た指摘を知らせる（Slack・Discord・ntfy・任意の Webhook）。"""
import base64
import json
import os
import urllib.request

URL = os.environ.get("LV_NOTIFY_URL", "").strip()
KIND = os.environ.get("LV_NOTIFY_KIND", "").strip().lower()
MIN_SEV = os.environ.get("LV_NOTIFY_MIN", "mid").strip().lower()
SEV_JA = {"high": "要対応", "mid": "要確認", "low": "参考"}
ORDER = {"high": 0, "mid": 1, "low": 2}


def kind():
    if KIND:
        return KIND
    if "hooks.slack.com" in URL:
        return "slack"
    if "discord.com/api/webhooks" in URL or "discordapp.com/api/webhooks" in URL:
        return "discord"
    if "ntfy" in URL:
        return "ntfy"
    return "json"


def status():
    return {"enabled": bool(URL), "kind": kind() if URL else None, "min": MIN_SEV}


def send(title, lines, priority="default"):
    if not URL:
        raise RuntimeError("通知先が設定されていません（.env の LV_NOTIFY_URL）")
    text = "\n".join(lines)
    k = kind()
    headers = {"User-Agent": "vm-log-viewer"}
    if k == "ntfy":
        body = text.encode()
        enc = base64.b64encode(title.encode()).decode()   # ヘッダーに日本語を入れるため RFC 2047 で包む
        headers.update({"Title": f"=?UTF-8?B?{enc}?=", "Priority": priority, "Tags": "warning"})
    else:
        payload = {"slack": {"text": f"*{title}*\n{text}"}, "discord": {"content": f"**{title}**\n{text}"[:1900]}}.get(
            k, {"title": title, "text": text})
        body = json.dumps(payload, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(URL, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.status


def on_run(run, acks, ip_of):
    """新しく出た指摘（既知を除く）と、解消したものの件数を送る。送ったら件数を返す。"""
    if not URL or not run.get("previous"):
        return 0
    limit = ORDER.get(MIN_SEV, 1)
    new = [f for f in run["findings"] if f.get("new") and ORDER[f["sev"]] <= limit and f["key"] not in acks]
    if not new:
        return 0
    counts = "・".join(f"{SEV_JA[s]} {sum(1 for f in new if f['sev'] == s)} 件" for s in ("high", "mid") if any(f["sev"] == s for f in new))
    lines = [f"[{SEV_JA[f['sev']]}] {ip_of(f['host'])} / {f['target']}: {f['title']}" for f in new[:15]]
    if len(new) > 15:
        lines.append(f"…ほか {len(new) - 15} 件")
    if run.get("resolved"):
        lines.append(f"前回から解消: {len(run['resolved'])} 件")
    send(f"VM ログビューア: 新しい指摘 {counts}", lines, "high" if any(f["sev"] == "high" for f in new) else "default")
    return len(new)

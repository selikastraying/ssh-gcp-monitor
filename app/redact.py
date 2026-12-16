"""ログや設定の文字列から、秘密情報らしい値を伏せ字にする。"""
import re

_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "***PRIVATE KEY***"),
    (re.compile(r"\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}"), "***bcrypt***"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "***jwt***"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{16,}"), r"\1 ***"),
    (re.compile(r"(?i)(://[^/\s:@]+:)[^@\s/]+@"), r"\1***@"),
    (re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|sk-ant-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|"
                r"ghp_[A-Za-z0-9]{30,}|xox[abpr]-[A-Za-z0-9-]{10,}|ya29\.[A-Za-z0-9_-]{20,}|1//[A-Za-z0-9_-]{20,})"),
     "***key***"),
]
_KEYS = (r"(?i)((?:password|passwd|pwd|pass(?![a-z])|secret|token|api[_-]?key|apikey|private[_-]?key|access[_-]?key|"
         r"client[_-]?secret|auth[_-]?key|encryption[_-]?key|session[_-]?secret|jwt[_-]?secret)"
         r"[A-Za-z0-9_-]*[\"']?\s*[:=]\s*)")
_KV_QUOTED = re.compile(_KEYS + r"([\"'])(?!\$\{)([^\"'\n]{3,})\2")
_KV_PLAIN = re.compile(_KEYS + r"(?![\"'$])([^\s\"'#,;{}()]{3,})")


def redact(text):
    for rx, rep in _PATTERNS:
        text = rx.sub(rep, text)
    text = _KV_QUOTED.sub(r"\1\2***\2", text)
    return _KV_PLAIN.sub(r"\1***", text)

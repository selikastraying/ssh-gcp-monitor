"""表示言語（日本語・繁體中文・English）。

原文の日本語をキーにした辞書 app/static/i18n/<言語>.json を、画面（i18n.js）と共有する。
- T(原文, *値): 原文の {0} {1} … に値を入れ、選んだ言語に訳す（CLI・MCP が使う）。
- tr(文字列): できあがった日本語の文字列を、辞書の原文と照合して訳す。サーバーは保存済みの結果
  （健康診断の指摘など）も日本語で持つので、API の応答を返すときにこれで訳す。
- localize(obj): JSON の値を tr で訳す。ログの本文などは skip のキーで避ける。
言語は、要求ごとに use()（Cookie lv_lang）で選び、なければ環境変数 LV_LANG、LANG の順に決める。
Python 3.8 でも動く書き方にする（hostctl.py が手元の python3 で読み込む）。
"""
import contextvars
import json
import os
import re

LANGS = ("ja", "zh-TW", "en")
DICT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "i18n")
JP = re.compile(r"[぀-ヿ㐀-鿿]")
PH = re.compile(r"\{(\d+)\}")
SPLIT = "（。、"
PAREN = re.compile(r"(.*?)（(.+)）", re.S)

_cur = contextvars.ContextVar("lv_lang", default=None)
_dicts = {}
_tmpls = {}


def norm(v):
    """'zh-TW'・'zh_CN.UTF-8'・'en-US' などを LANGS のどれかにする。分からなければ None。"""
    v = (v or "").strip().lower().replace("_", "-")
    if v.startswith("zh"):
        return "zh-TW"
    if v.startswith("en"):
        return "en"
    if v.startswith("ja"):
        return "ja"
    return None


def default_lang():
    return norm(os.environ.get("LV_LANG")) or norm(os.environ.get("LC_ALL")) or norm(os.environ.get("LANG")) or "ja"


def get():
    return _cur.get() or default_lang()


def use(lang):
    """この要求（スレッド）の言語を決める。"""
    _cur.set(norm(lang) or default_lang())


def _dict(lang):
    if lang not in _dicts:
        try:
            with open(os.path.join(DICT_DIR, lang + ".json"), encoding="utf-8") as f:
                _dicts[lang] = json.load(f)
        except (OSError, ValueError):
            _dicts[lang] = {}
    return _dicts[lang]


def _fill(s, args):
    return PH.sub(lambda m: str(args[int(m.group(1))]) if int(m.group(1)) < len(args) else m.group(0), s)


def T(s, *args, lang=None):
    """原文 s を訳して {0} {1} … に args を入れる。"""
    lang = lang or get()
    if lang != "ja":
        s = _dict(lang).get(s, s)
    return _fill(s, args) if args else s


def _templates(lang):
    """{n} を含む原文を、照合用の正規表現にしたもの。文字の多い（具体的な）ものを先に試す。
    {n} 以外の漢字・かなが 2 文字未満の原文（「{0}（{1}）」など）は、何にでも合うので使わない。"""
    if lang not in _tmpls:
        out = []
        for src, dst in _dict(lang).items():
            if not PH.search(src):
                continue
            lit = PH.split(src)[0::2]
            if len(JP.findall("".join(lit))) < 2:
                continue
            order = [int(n) for n in PH.findall(src)]
            if len(set(order)) != len(order):
                continue
            rx = re.compile("".join(re.escape(x) + ("(.*?)" if i < len(order) else "") for i, x in enumerate(lit)), re.S)
            hint = max(lit, key=len)
            out.append((len("".join(lit)), hint, rx, order, dst))
        out.sort(key=lambda x: -x[0])
        _tmpls[lang] = out
    return _tmpls[lang]


def tr(s, lang=None, _depth=0):
    """日本語の文字列 s を、辞書の原文（{n} 入りも含む）と照合して訳す。合わなければそのまま返す。"""
    lang = lang or get()
    if lang == "ja" or not isinstance(s, str) or not s:
        return s
    if not JP.search(s):
        return _en_punct(s) if lang == "en" else s
    d = _dict(lang)
    if s in d:
        return d[s]
    for _, hint, rx, order, dst in _templates(lang):
        if hint not in s:
            continue
        m = rx.fullmatch(s)
        if not m:
            continue
        args = {}
        for n, g in zip(order, m.groups()):
            args[n] = tr(g, lang, _depth + 1) if _depth < 3 else g
        return _fill(dst, [args.get(i, "") for i in range(max(order) + 1)])
    if "\n" in s:
        return "\n".join(tr(x, lang, _depth) for x in s.split("\n"))
    if _depth < 3 and "、" in s:
        # 「、」で並べた項目（「3306→3306/tcp（MySQL）、9001→9001/tcp（MinIO 管理画面）」など）: 全部の項目が訳せたときだけつなぐ
        src = s.split("、")
        parts = [tr(x, lang, _depth + 1) for x in src]
        if all(_done(x, y) for x, y in zip(src, parts)):
            return (", " if lang == "en" else "、").join(parts)
    if _depth < 3:
        # つなぎ合わせた文（「利用あり」＋「（記録は 3 日分のみ）」など）: 「（」「。」「、」の前で分け、両側が訳せればつなぐ
        for i, c in enumerate(s):
            if i == 0 or c not in SPLIT:
                continue
            left, right = s[:i], s[i:]
            rt = tr(right, lang, _depth + 1)
            if rt == right:
                continue
            lt = tr(left, lang, _depth + 1)
            if lt == left and JP.search(left):
                continue
            sep = " " if lang == "en" and c == "（" and not lt.endswith(" ") and not rt.startswith(" ") else ""
            return lt + sep + rt
    m = PAREN.fullmatch(s)
    if m and _depth < 5:
        # 末尾の括弧（「（MinIO 管理画面）」「8080/tcp（管理画面（traefik ダッシュボード等））」）: 中身と前が訳せれば括弧ごと訳す
        head, inner = tr(m.group(1), lang, _depth + 1), tr(m.group(2), lang, _depth + 1)
        if _done(m.group(1), head) and _done(m.group(2), inner):
            if lang == "en":
                return head + (" " if head and not head.endswith(" ") else "") + "(" + inner + ")"
            return head + "（" + inner + "）"
    return s


def _done(src, out):
    """訳せたか。日本語を含まない部分はそのままでよい（繁體中文の訳は漢字を含むので、残った文字では判定しない）。"""
    return out != src or not JP.search(src)


def _en_punct(s):
    """日本語の残っていない文の全角の括弧・読点を、英語の書き方にする（「8000/tcp（Chroma/API）」→「8000/tcp (Chroma/API)」）。"""
    if "（" not in s and "）" not in s and "、" not in s:
        return s
    s = re.sub(r"(?<=[^\s(（])（", " (", s)
    return s.replace("（", "(").replace("）", ")").replace("、", ", ")


def localize(obj, lang=None, skip=frozenset()):
    """JSON（dict・list・str）の値を訳す。skip に入っているキーの下は触らない（ログの本文など）。"""
    lang = lang or get()
    if lang == "ja":
        return obj
    if isinstance(obj, str):
        return tr(obj, lang)
    if isinstance(obj, list):
        return [localize(x, lang, skip) for x in obj]
    if isinstance(obj, dict):
        return {k: (v if k in skip else localize(v, lang, skip)) for k, v in obj.items()}
    return obj

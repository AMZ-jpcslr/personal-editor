#!/usr/bin/env python3
"""原稿の決定論的検証と、個人ルールの追記。結果は JSON で標準出力に返す。

終了コード: 0 = errors なし、1 = errors あり、2 = 検証そのものを実行できなかった。
"""
from __future__ import annotations

import re
import sqlite3
import sys
import unicodedata
from contextlib import closing
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
from common import EditorError  # noqa: E402

RULES_PATH = Path(__file__).resolve().parent.parent / "assets" / "default-rules.json"
COUNT_MODES = ("plain", "with_spaces", "form_lf", "form_crlf")
MAX_FINDINGS_PER_CODE = 30
STYLE_LABELS = {"desu_masu": "です・ます", "da_dearu": "だ・である"}


# ---------------------------------------------------------------- 文字数

def strip_markdown(text: str) -> str:
    """Markdown の記号だけを取り除く。コードブロックは中身を残し、フェンス行を消す。"""
    text = text[common.frontmatter_end(text):]
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    lines = text.split("\n")
    fenced = common.fenced_lines(lines)
    tables = common.table_lines(lines)
    out = []
    for line, in_code, in_table in zip(lines, fenced, tables):
        if in_code:
            if not common.FENCE_RE.match(line):
                out.append(line)
            continue
        if in_table:
            if common.TABLE_SEPARATOR_RE.match(line):
                continue
            line = re.sub(r"\s*(?<!\\)\|\s*", " ", line).strip()
        if re.match(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$", line) or re.match(r"^={3,}\s*$", line):
            continue
        line = re.sub(r"^\s{0,3}(?:>\s?)+", "", line)
        line = re.sub(r"^\s{0,3}#{1,6}\s+(.*?)(?:\s+#+)?\s*$", r"\1", line)
        line = re.sub(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+(?:\[[ xX]\]\s+)?", "", line)
        line = re.sub(r"!\[([^\]]*)\]\([^)]*\)", "", line)
        line = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", line)
        line = re.sub(r"\[\^[^\]]+\]:?", "", line)
        line = re.sub(r"</?[a-zA-Z][^<>]*>", "", line)
        line = re.sub(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", r"\2", line)
        line = re.sub(r"(\*{1,3})(?=\S)(.+?)(?<=\S)\1", r"\2", line)
        line = re.sub(r"(?<!\w)(_{1,3})(?=\S)(.+?)(?<=\S)\1(?!\w)", r"\2", line)
        line = re.sub(r"~~(.+?)~~", r"\1", line)
        out.append(re.sub(r"\\([\\`*_{}\[\]()#+\-.!|>~])", r"\1", line))
    return "\n".join(out)


def count_characters(text: str, *, markdown: bool = True) -> dict[str, int]:
    """4 種類の文字数を返す。.txt は記号も本文とみなすので markdown=False で数える。"""
    body = strip_markdown(text) if markdown else text
    body = unicodedata.normalize("NFC", re.sub("[\ufeff\u200b]", "", body)).strip("\n")
    newlines = body.count("\n")
    return {
        "plain": len(re.sub(r"\s", "", body)),
        "with_spaces": len(body) - newlines,
        "form_lf": len(body),
        "form_crlf": len(body) + newlines,
    }


_WORD_CHARS = "A-Za-z0-9À-ÖØ-öø-ɏ"
_ENGLISH_WORD_RE = re.compile(
    rf"[{_WORD_CHARS}]+(?:(?:['’\u2010\u2011-]|(?<=\d)[.,](?=\d))[{_WORD_CHARS}]+)*")


def count_words(text: str, *, markdown: bool = True) -> int:
    """英数字の語数。don't、state-of-the-art、1,200 はそれぞれ 1 語と数える。日本語は数えない。"""
    body = strip_markdown(text) if markdown else text
    return len(_ENGLISH_WORD_RE.findall(unicodedata.normalize("NFC", body)))


# ---------------------------------------------------------------- セクション別の上限

_LIMIT_RE = re.compile(r"<!--\s*max-chars\s*[:：]\s*(.*?)\s*-->", re.I)


def parse_section_limits(text: str) -> tuple[str, list[dict], list[dict]]:
    """見出しに付いた <!-- max-chars: N --> を読む。

    (指定コメントを除いた本文, 上限つきセクション, 見出しに結び付かない指定) を返す。
    コメントだけの行は、改行も文字数に入らないよう行ごと除く。
    """
    if not _LIMIT_RE.search(text):
        return text, [], []
    lines = text.split("\n")
    skip = common.fenced_lines(lines)
    for i in range(text.count("\n", 0, common.frontmatter_end(text))):
        skip[i] = True
    # 複数行のコメントで隠した見出しは、区切りとして扱わない
    visible = re.sub(r"<!--.*?-->", lambda m: common.blank(m.group(0)) if "\n" in m.group(0) else m.group(0),
                     text, flags=re.S)
    visible = re.sub(r"`[^`\n]+`", lambda m: common.blank(m.group(0)), visible).split("\n")
    headings, limits, unused = [], {}, []
    pending = None  # 直前の見出し。間に本文が入ったら結び付けない
    kept: list[str | None] = list(lines)
    for i, line in enumerate(visible):
        if skip[i]:
            pending = None
            continue
        directive = _LIMIT_RE.search(line)
        heading = common.HEADING_RE.match(_LIMIT_RE.sub("", line).rstrip())
        if heading:
            headings.append((i, len(heading.group(1)), heading.group(2)))
            pending = i if len(heading.group(1)) <= 3 else None
        if directive:
            value = directive.group(1)
            attached = pending is not None and pending not in limits and (
                heading or not line[:directive.start()].strip())
            if attached and re.fullmatch(r"[0-9]+", value) and int(value) > 0:
                limits[pending] = int(value)
            else:
                unused.append({"line": i + 1, "found": directive.group(0)})
            rest = _LIMIT_RE.sub("", lines[i])
            kept[i] = rest.rstrip() if rest.strip() else None
        if not heading and line.strip():
            pending = None

    sections = []
    for index, (start, level, title) in enumerate(headings):
        if start in limits:
            end = next((s for s, other, _ in headings[index + 1:] if other <= level), len(lines))
            body = "\n".join(l for l in kept[start + 1:end] if l is not None)
            sections.append({"heading": title, "line": start + 1, "max_chars": limits[start], "body": body})
    return "\n".join(l for l in kept if l is not None), sections, unused


def check_sections(sections: list[dict], unused: list[dict], count_mode: str, markdown: bool,
                   report: Report) -> list[dict]:
    results = []
    for section in sections:
        # 先頭の改行は数えない。本文冒頭の --- が frontmatter と誤認されるのを防ぐために付ける
        count = count_characters("\n" + section["body"], markdown=markdown)[count_mode]
        excess = count - section["max_chars"]
        results.append({"heading": section["heading"], "line": section["line"], "count": count,
                        "max_chars": section["max_chars"], "remaining": -excess, "count_mode": count_mode})
        if excess > 0:
            report.add("error", "SECTION_MAX_CHARS_EXCEEDED",
                       f"「{section['heading']}」は {count_mode} で {count} 字。"
                       f"上限 {section['max_chars']} 字を {excess} 字超えています",
                       line=section["line"], heading=section["heading"], count=count,
                       max_chars=section["max_chars"], excess=excess)
    for item in unused:
        report.add("warning", "SECTION_LIMIT_IGNORED",
                   "この上限は検証していません。# 〜 ### の見出しの行末か直後の行に、"
                   "<!-- max-chars: 400 --> のように整数で書きます", **item)
    return results


# ---------------------------------------------------------------- 規則

def load_rules() -> dict:
    rules = common.read_json(RULES_PATH, {})
    custom = load_custom_rules()
    preferred = {v["preferred"] for v in custom["variants"]}
    overridden = {w for v in custom["variants"] for w in v["variants"]}
    # 個人ルールと逆向きの既定ルールは適用しない
    defaults = [dict(rule, variants=[w for w in rule["variants"] if w not in preferred])
                for rule in rules["variants"] if rule["preferred"] not in overridden]
    rules["variants"] = [dict(r, source="default") for r in defaults if r["variants"]]
    rules["variants"] += [dict(r, source="custom") for r in custom["variants"]]
    rules["custom_ng_words"] = custom["ng_words"]
    rules["facts"] = custom["facts"]
    return rules


def load_custom_rules() -> dict:
    custom = common.read_json(common.custom_rules_path(), {})
    custom.setdefault("version", 1)
    for key, required in (("variants", ("preferred", "variants")), ("ng_words", ("word",)),
                          ("facts", ("label", "value"))):
        entries = custom.setdefault(key, [])
        if not isinstance(entries, list) or any(
                not isinstance(e, dict) or any(not e.get(name) for name in required) for e in entries):
            raise EditorError("BROKEN_RULES", f"custom-rules.json の {key} の形式が不正です")
    return custom


def word_pattern(word: str) -> str:
    """英数字とカタカナの語が、より長い別の語の一部に一致するのを防ぐ。"""
    pattern = re.escape(word)
    if word[0].isascii() and word[0].isalnum():
        pattern = r"(?<![A-Za-z0-9_])" + pattern
    if word[-1].isascii() and word[-1].isalnum():
        pattern += r"(?![A-Za-z0-9_])"
    elif re.match(r"[ァ-ヺ]", word[-1]):
        pattern += r"(?![ァ-ヺー])"
    return pattern


class Report:
    def __init__(self):
        self.errors: list[dict] = []
        self.warnings: list[dict] = []
        self.totals: dict[str, int] = {}

    def add(self, severity: str, code: str, message: str, **details) -> None:
        self.totals[code] = self.totals.get(code, 0) + 1
        if self.totals[code] <= MAX_FINDINGS_PER_CODE:
            target = self.errors if severity == "error" else self.warnings
            target.append({"code": code, **details, "message": message})


def line_of(text: str, position: int) -> int:
    return text.count("\n", 0, position) + 1


def context(text: str, start: int, end: int) -> str:
    left = text.rfind("\n", 0, start) + 1
    right = text.find("\n", end)
    right = len(text) if right < 0 else right
    return re.sub(r"\s+", " ", text[max(left, start - 15):min(right, end + 15)]).strip()


# ---------------------------------------------------------------- 表記ゆれ

def check_variants(prose: str, rules: dict, mode: str, report: Report) -> None:
    for rule in rules["variants"]:
        if rule.get("modes") and mode not in rule["modes"]:
            continue
        preferred = rule["preferred"]
        covered = [m.span() for m in re.finditer(re.escape(preferred), prose)]
        for variant in rule["variants"]:
            for match in re.finditer(word_pattern(variant), prose):
                if any(s <= match.start() and match.end() <= e and (s, e) != match.span() for s, e in covered):
                    continue  # 「ユーザー」の中の「ユーザ」など
                report.add("warning", "VARIANT", f"「{variant}」は「{preferred}」に統一します",
                           line=line_of(prose, match.start()), found=variant, preferred=preferred,
                           rule=rule["source"], context=context(prose, *match.span()))


def _loose_key(word: str) -> str:
    """長音・小書き・「ェイ/ェー」の違いを吸収したカタカナの比較キー。"""
    word = word.translate(str.maketrans("ァィゥェォ", "アイウエオ"))
    word = re.sub(r"(?<=[エケセテネヘメレゲゼデベペ])イ", "", word)
    return word.replace("ー", "")


def _katakana_groups(prose: str) -> list[set[str]]:
    words = set(re.findall(r"[ァ-ヺー]+", prose))
    groups: dict[str, set[str]] = {}
    for word in words:
        if len(_loose_key(word)) >= 5:
            groups.setdefault(_loose_key(word), set()).add(word)
        stem = word.rstrip("ー")
        if len(stem) >= 3:
            groups.setdefault("末尾:" + stem, set()).add(word)
            # 「ユーザ」と「ユーザーガイド」のように、片方が複合語の先頭にある場合
            if word == stem and any(w.startswith(stem + "ー") for w in words):
                groups["末尾:" + stem].add(stem + "ー")
    return [g for g in groups.values() if len(g) > 1]


_OKURI_RE = re.compile(r"(?=([一-龯])([りいちしきみびぎえけせてねべめれげっ][っりしせわ]?)([一-龯]))")
_I_VERBS = "買問扱追言払洗救競願誘使拾"


def _okurigana_groups(prose: str, rules: dict) -> list[set[str]]:
    """「取り組み／取組み」「申し込み／申込み」のように、間の送り仮名だけが違う組を探す。"""
    groups = []
    seen = set()
    for match in _OKURI_RE.finditer(prose):
        first, kana, last = match.groups()
        if (first, kana, last) in seen or (kana[0] == "い" and first not in _I_VERBS):
            continue
        seen.add((first, kana, last))
        short = first + last
        pattern = re.escape(short) + ("(?=[せわ])" if short in rules["okurigana_exclude"] else "")
        if re.search(rf"(?<![一-龯]){pattern}", prose):
            groups.append({first + kana + last, short})
    for words in rules["okurigana_groups"]:
        present = {w for w in words if w in prose}
        if len(present) > 1:
            groups.append(present)
    # 「変わる／変る」「表わす／表す」
    for kanji, tail in {m.groups() for m in re.finditer(r"([一-龯])わ([るすしっりれせ])", prose)}:
        if re.search(rf"(?<![一-龯]){kanji}{tail}", prose):
            groups.append({f"{kanji}わ{tail}", f"{kanji}{tail}"})
    return groups


def check_document_variants(prose: str, rules: dict, report: Report) -> None:
    done = set()
    for group in _katakana_groups(prose) + _okurigana_groups(prose, rules):
        key = frozenset(group)
        if key in done:
            continue
        done.add(key)
        forms = []
        for word in sorted(group):
            pattern = re.escape(word)
            if re.fullmatch(r"[ァ-ヺー]+", word):
                pattern = r"(?<![ァ-ヺー])" + pattern + ("" if word.endswith("ー") else r"(?![ァ-ヺー])")
            lines = [line_of(prose, m.start()) for m in re.finditer(pattern, prose)]
            if lines:
                forms.append({"form": word, "count": len(lines), "lines": sorted(set(lines))[:20]})
        if len(forms) > 1:
            names = "・".join(f"「{f['form']}」{f['count']}件" for f in forms)
            report.add("warning", "VARIANT_IN_DOCUMENT", f"同じ文書内で表記が揺れています: {names}",
                       line=min(f["lines"][0] for f in forms), forms=forms)


# ---------------------------------------------------------------- 文体と NG ワード

def check_style(masked: str, rules: dict, mode: str, style: str, report: Report) -> dict:
    sentences = common.prose_sentences(masked)
    stats = common.summarize_sentences(sentences)
    settings = rules["style"][mode]
    polite, plain = stats["desu_masu"], stats["da_dearu"]
    if style != "auto":
        expected = style
    elif settings["expected"]:
        expected = settings["expected"]
    else:
        expected = settings["tie"] if polite == plain else "desu_masu" if polite > plain else "da_dearu"
    stats["expected"] = expected
    deviating = [s for s in sentences if s["style"] and s["style"] != expected]
    if deviating and stats[expected] == 0:
        report.add("error" if settings["mixed_severity"] == "error" else "warning", "STYLE_UNEXPECTED",
                   f"全体が「{STYLE_LABELS[deviating[0]['style']]}」調です。{mode} では"
                   f"「{STYLE_LABELS[expected]}」調を想定しています", line=deviating[0]["line"],
                   sentences=len(deviating))
        return stats
    for sentence in deviating:
        report.add(settings["mixed_severity"], "STYLE_MIXED",
                   f"「{STYLE_LABELS[expected]}」調の文書に「{STYLE_LABELS[sentence['style']]}」調が混ざっています",
                   line=sentence["line"], context=sentence["text"][-40:])
    return stats


def check_ng_words(prose: str, rules: dict, mode: str, report: Report) -> None:
    # 発言の引用に含まれる口語は、既定ルールでは対象にしない
    unquoted = re.sub(r"「[^「」\n]*」|『[^『』\n]*』", lambda m: common.blank(m.group(0)), prose)
    for rule in rules["ng_words"][mode]:
        for match in re.finditer(rule["pattern"], unquoted, re.M):
            found = match.group(0).strip("\n。、")
            position = match.start() + match.group(0).find(found)
            report.add(rule["severity"], "NG_WORD", rule["message"], line=line_of(prose, position),
                       found=found, rule="default", context=context(prose, position, match.end()))
    for rule in rules["custom_ng_words"]:
        if rule.get("mode") and rule["mode"] != mode:
            continue
        suggestion = f"。「{rule['suggest']}」を検討します" if rule.get("suggest") else ""
        for match in re.finditer(word_pattern(rule["word"]), prose):
            report.add(rule.get("severity", "error"), "NG_WORD", f"使わないと決めた語です{suggestion}",
                       line=line_of(prose, match.start()), found=rule["word"], rule="custom",
                       context=context(prose, *match.span()))


# ---------------------------------------------------------------- 手本との文体ギャップ

SENTENCE_LENGTH_GAP = 12
KANJI_RATIO_GAP = 0.08
_KANJI_RE = re.compile(f"[{common._KANJI}]")
_COUNTED_RE = re.compile(f"[{common._KANJI}ぁ-ゖァ-ヺーA-Za-z0-9]")


def kanji_counts(text: str) -> tuple[int, int]:
    """(漢字の数, 漢字・かな・英数字の数)。索引の本文は見出しを含まないので、原稿側も見出しを除く。"""
    lines = common.mask_structure(text).split("\n")
    body = unicodedata.normalize("NFKC", "\n".join(l for l in lines if not common.HEADING_RE.match(l)))
    return len(_KANJI_RE.findall(body)), len(_COUNTED_RE.findall(body))


def load_anchor_chunks(mode: str) -> list[sqlite3.Row]:
    """該当モードの手本を索引から読む。読み取り専用で開き、ファイルは作らない。

    config.json の変更が索引に未反映でも、モードとスコープは現在の登録内容で判定する。
    """
    if not common.index_path().exists():
        return []
    try:
        sources = common.load_config()["sources"]
        uri = common.index_path().resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT d.path, d.inferred_mode, c.text, c.sentences, c.avg_sentence_length "
                "FROM chunks c JOIN documents d ON d.id = c.document_id WHERE d.role = 'style-anchor'").fetchall()
    except (EditorError, sqlite3.Error, ValueError):
        return []  # 参考情報なので、索引が読めなくても検証は続ける
    usable = {}
    for path, inferred in {(r["path"], r["inferred_mode"]) for r in rows}:
        source = common.covering_source(path, "style-anchor", sources)
        usable[path] = (
            source is not None
            and (inferred if source["mode"] == "auto" else source["mode"]) == mode
            and not (mode == "article" and common.effective_scope(path, sources) == "confidential"))
    return [r for r in rows if usable[r["path"]]]


def compare_with_anchors(text: str, style: dict, mode: str) -> dict | None:
    rows = load_anchor_chunks(mode)
    sentences = sum(r["sentences"] for r in rows)
    kanji, total = kanji_counts(text)
    anchor_kanji, anchor_total = map(sum, zip(*(kanji_counts(r["text"]) for r in rows))) if rows else (0, 0)
    if not (sentences and anchor_total and style["sentences"] and total):
        return None
    draft_length = style["avg_sentence_length"]
    anchor_length = round(sum(r["avg_sentence_length"] * r["sentences"] for r in rows) / sentences, 1)
    draft_ratio, anchor_ratio = round(kanji / total, 3), round(anchor_kanji / anchor_total, 3)
    length_gap, ratio_gap = round(draft_length - anchor_length, 1), round(draft_ratio - anchor_ratio, 3)
    notes = []
    if abs(length_gap) >= SENTENCE_LENGTH_GAP:
        notes.append(f"平均文長が手本より {abs(length_gap)} 字" + (
            "長めです。長い文を区切るか検討します" if length_gap > 0
            else "短めです。細切れの文をつなげるか検討します"))
    if abs(ratio_gap) >= KANJI_RATIO_GAP:
        notes.append(f"漢字の比率が手本より {abs(ratio_gap):.3f} " + (
            "高めです。漢語を和語やかな書きに開くか検討します" if ratio_gap > 0
            else "低めです。かな書きが続く箇所を漢字や漢語にするか検討します"))
    return {"anchor_documents": len({r["path"] for r in rows}),
            "draft_avg_sentence_length": draft_length, "anchor_avg_sentence_length": anchor_length,
            "draft_kanji_ratio": draft_ratio, "anchor_kanji_ratio": anchor_ratio, "notes": notes}


# ---------------------------------------------------------------- 数値照合

MULTIPLIERS = {"千": 10**3, "万": 10**4, "百万": 10**6, "千万": 10**7, "億": 10**8, "兆": 10**12,
               "thousand": 10**3, "million": 10**6, "billion": 10**9}
UNIT_GROUPS = [
    ("%", "パーセント"), ("ポイント", "pt"), ("円", "JPY"), ("ドル", "USD"), ("ユーロ",), ("割",), ("倍",),
    ("件",), ("人", "名"), ("社",), ("個",), ("台",), ("回",), ("本",), ("冊",), ("校",), ("店舗", "店"),
    ("世帯",), ("種類", "種"), ("ページ", "頁"), ("文字", "字"), ("行",), ("例",), ("点",), ("つ",), ("歳", "才"),
    ("箇所", "か所", "カ所", "ヶ所"), ("時間",), ("分",), ("秒",), ("ミリ秒", "ms"), ("年間",), ("日間",),
    ("週間",), ("か月", "ヶ月", "カ月", "ヵ月", "箇月", "ケ月"), ("kg",), ("mg",), ("g",), ("km",), ("cm",),
    ("mm",), ("m2", "平方メートル"), ("m",), ("kwh",), ("kw",), ("w",), ("ghz",), ("mhz",), ("hz",),
    ("tb",), ("gb",), ("mb",), ("kb",), ("℃", "°c", "度"),
]
UNITS = {normalized: group[0] for group in UNIT_GROUPS
         for normalized in (unicodedata.normalize("NFKC", u).lower() for u in group)}
STRONG_UNITS = {"%", "ポイント", "円", "ドル", "ユーロ", "割", "倍", "件", "人", "社"}  # 1 桁でも照合する単位

_NUM = r"(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?"
_MULT = "|".join(sorted(MULTIPLIERS, key=len, reverse=True))
_UNIT = "|".join(re.escape(u) + (r"(?![a-z])" if u.isascii() and u.isalpha() else "")
                 for u in sorted(UNITS, key=len, reverse=True))
QUANTITY_RE = re.compile(
    rf"(?P<sign>[-−▲△])?(?P<prefix>[¥$€]\s?)?(?P<number>{_NUM}(?:\s?(?:{_MULT})(?:{_NUM}(?:{_MULT}))*(?:{_NUM})?)?)"
    rf"\s?(?P<unit>{_UNIT})?")
_PART_RE = re.compile(rf"({_NUM})\s?({_MULT})?")

# 数値ではなく番号・日付・名称として読むもの
_DATES = [
    r"(?:19|20)\d{2}\s*年度?(?:\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?)?(?!間)",
    r"(?:令和|平成|昭和|大正|明治)\s*(?:\d{1,2}|元)\s*年度?(?:\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?)?",
    r"(?<![\d.])(?:19|20)\d{2}[-/.]\d{1,2}(?:[-/.]\d{1,2})?(?![\d.])",
    r"(?<!\d)\d{1,2}\s*月\s*\d{1,2}\s*日", r"(?<!\d)\d{1,2}/\d{1,2}(?!\d)", r"(?<!\d)\d{1,2}\s*[月日](?!間)",
    r"(?<!\d)\d{1,2}\s*年(?:度|目|後|前|生)?(?!間)", r"(?<!\d)\d{1,2}:\d{2}(?::\d{2})?(?!\d)",
    r"(?<!\d)\d{1,2}\s*時(?!間)(?:\s*\d{1,2}\s*分)?",
]
_LABELS = [
    r"(?:図表|(?<![意地企合])図|(?<![代発公])表|(?<![株形公様方])式|第|付録|別紙|様式|(?<![受発])注)\s*[(]?\d+(?:[.\-–]\d+)*[)]?",
    r"(?<![a-z])(?:fig(?:ure|s)?|tables?|tab|eqs?|equation|sections?|sec|chapters?|ch|appendix|no|vol|pp?|step)\b\.?\s*"
    r"[(]?\d+(?:[.\-–]\d+)*[)]?",
    r"\[\^?\d+(?:\s*[,\-–]\s*\d+)*\]",
    r"\d+(?:\.\d+)*\s*[章節項](?!目)",
]
_NAMES = [
    r"(?<![a-z])(?:python|java|node(?:\.js)?|ios|android|windows|macos|ubuntu|postgresql|mysql|sqlite|cuda|iso|jis|ieee|rfc|"
    r""
    r"ver(?:sion)?\.?|バージョン)\s*\d+(?:\.\d+)*",
    r"(?<![a-z])(?!(?:usd|jpy|eur)\d)[a-z][a-z_]*-?\d[\d.]*(?:-\d+)*",
    r"(?<![\d.])\d+(?:\.\d+){2,}", r"(?<!\d)\d{2,}(?:-\d{2,}){2,}(?!\d)", r"〒\s*\d{3}-\d{4}",
]
_NOT_QUANTITY = re.compile("|".join(_DATES + _LABELS + _NAMES))
_HEADING_NUMBER = re.compile(r"^(\s*#{1,6}\s*)[(]?\d+(?:[.\-]\d+)*[.)]?(?=\s|\D)")
_LIST_NUMBER = re.compile(r"^\s*(?:[-*+・]\s+)?(?:\d{1,3}[.)](?=\s|\D)(?!\d)|[(]\d{1,3}[)])")
_SECTION_NUMBER = re.compile(rf"^\s*\d{{1,2}}(?:\.\d{{1,2}})+\.?\s+(?!\||{_UNIT}|{_MULT})(?=\D)")
# 正規化すると隣の数字とつながる丸数字と指数（①120件、10⁵）
_DETACHED_DIGITS = re.compile(r"[①-⑳⑴-⒇]|(?<=\d)[⁰¹²³⁴-⁹⁻]+")
_MARKER = re.compile(r"\[要確認[^\]\n]*\]|【要確認[^】\n]*】")


def parse_value(number: str) -> tuple[Decimal, Decimal]:
    """(単位の万・億を展開した値, 最初の数字そのもの) を返す。"""
    parts = _PART_RE.findall(number)
    total = sum((Decimal(n.replace(",", "")) * MULTIPLIERS.get(m, 1) for n, m in parts), Decimal(0))
    return total, Decimal(parts[0][0].replace(",", ""))


def extract_quantities(text: str, *, draft: bool) -> list[dict]:
    """本文から数量を取り出す。日付・番号・図表番号・製品名の数字は除く。

    draft=True は照合対象の抽出で、is_quantitative が「数量」と判断したものだけを返す。
    """
    found = []
    for line_number, raw in enumerate(text.split("\n"), 1):
        line = _MARKER.sub(" ", raw)
        line = _DETACHED_DIGITS.sub(" ", line)
        line = unicodedata.normalize("NFKC", line).lower().replace("\\%", "%")
        for pattern in (_HEADING_NUMBER, _LIST_NUMBER, _SECTION_NUMBER):
            line = pattern.sub(lambda m: " " * len(m.group(0)), line, count=1)
        line = _NOT_QUANTITY.sub(lambda m: "\x00" * len(m.group(0)), line)
        items = []
        for match in QUANTITY_RE.finditer(line):
            sign = match.group("sign") or ""
            start, end = match.span()
            if sign == "-" and items and re.fullmatch(r"\s*", line[items[-1]["span"][1]:start]):
                # 「10-20%」や「10 - 20%」のハイフンは範囲区切りであり負符号ではない
                sign = ""
                start += 1
            elif sign == "-" and start > 0 and line[start - 1].isascii() and line[start - 1].isalnum():
                sign = ""
                start += 1
            prefix = (match.group("prefix") or "").strip()
            unit = {"¥": "円", "$": "ドル", "€": "ユーロ"}.get(prefix) or UNITS.get(match.group("unit") or "")
            value, mantissa = parse_value(match.group("number"))
            if sign:
                value = -value
                mantissa = -mantissa
            items.append({"line": line_number, "text": line[start:end].strip(), "value": value,
                          "mantissa": mantissa, "unit": unit, "scaled": abs(value) != abs(mantissa),
                          "span": (start, end)})
        for left, right in zip(items, items[1:]):  # 「10〜20%」の 10 にも単位を与える
            between = line[left["span"][1]:right["span"][0]]
            if left["unit"] is None and re.fullmatch(r"\s*[~〜–\-]\s*", between):
                left["unit"] = right["unit"]
                if right["scaled"] and not left["scaled"] and right["mantissa"]:
                    left["value"] *= abs(right["value"] / right["mantissa"])
                    left["scaled"] = True
        for item in items:
            if draft and not is_quantitative(item):
                continue
            found.append(item)
    return found


def is_quantitative(item: dict) -> bool:
    value, text = item["value"], item["text"]
    digits = len(re.sub(r"\D", "", text))
    if item["unit"] is None and not item["scaled"]:
        if re.fullmatch(r"(?:19|20)\d{2}", text):
            return False  # 年号とみなす
        return "." in text or digits >= 3
    if digits == 1 and not item["scaled"] and value == value.to_integral_value():
        return item["unit"] in STRONG_UNITS
    return True


def quantity_matches(item: dict, evidence: dict) -> bool:
    if item["unit"] and evidence["unit"] and item["unit"] != evidence["unit"]:
        return False
    if item["value"] == evidence["value"]:
        return True
    # 表の見出し側に「万円」などがある場合、本文側の数字だけを比べる
    return evidence["unit"] is None and not evidence["scaled"] and item["mantissa"] == evidence["value"]


def check_numbers(text: str, sources: list[Path], rules: dict, report: Report) -> dict:
    pool = []
    for path in sources:
        if not path.is_file():
            raise EditorError("SOURCE_NOT_FOUND", f"根拠ファイルが見つかりません: {path}")
        raw = common.extract_text(path)
        for item in extract_quantities(common.mask_structure(raw, keep_data=True), draft=False):
            pool.append(dict(item, origin=f"{path.name}:{item['line']}"))
    for fact in rules["facts"]:
        for item in extract_quantities(str(fact["value"]), draft=False):
            pool.append(dict(item, origin=f"custom-rules.json: {fact['label']}"))
    quantities = extract_quantities(common.mask_structure(text, keep_data=True), draft=True)
    unverified = 0
    for item in quantities:
        if any(quantity_matches(item, evidence) for evidence in pool):
            continue
        unverified += 1
        near = [e for e in pool if e["unit"] == item["unit"] and item["unit"]]
        near.sort(key=lambda e: abs(e["value"] - item["value"]))
        report.add("warning", "UNVERIFIED_NUMBER", f"「{item['text']}」は根拠資料に見つかりません",
                   line=item["line"], found=item["text"],
                   candidates=[{"text": e["text"], "origin": e["origin"]} for e in near[:3]])
    return {"checked": len(quantities), "unverified": unverified,
            "sources": [str(p) for p in sources], "facts": len(rules["facts"])}


# ---------------------------------------------------------------- 検証の実行

def check(args) -> dict:
    path = Path(args.file).expanduser()
    if not path.is_file():
        raise EditorError("NOT_FOUND", f"原稿が見つかりません: {path}")
    text = common.extract_text(path)
    rules = load_rules()
    report = Report()
    count_mode = args.count_mode or ("form_lf" if args.mode == "application" else "plain")
    markdown = path.suffix.lower() != ".txt"
    countable, sections, unused_limits = parse_section_limits(text)
    counts = count_characters(countable, markdown=markdown)
    count = counts[count_mode]
    words = count_words(countable, markdown=markdown)
    metrics: dict = {"characters": counts, "count_mode": count_mode, "count": count, "words": words}
    if args.max_chars:
        excess = count - args.max_chars
        metrics.update(max_chars=args.max_chars, remaining=-excess)
        if excess > 0:
            ratio = excess / count
            advice = ("15% 以上の削減が必要です。語句ではなく構成から見直します" if ratio >= 0.15
                      else "修飾語と重複から削ります。数値・固有名詞・評価根拠は残します")
            report.add("error", "MAX_CHARS_EXCEEDED",
                       f"{count_mode} で {count} 字。上限 {args.max_chars} 字を {excess} 字超えています。{advice}",
                       count=count, max_chars=args.max_chars, excess=excess, reduction_ratio=round(ratio, 3))

    if args.max_words:
        excess = words - args.max_words
        metrics.update(max_words=args.max_words, words_remaining=-excess)
        if excess > 0:
            report.add("error", "MAX_WORDS_EXCEEDED",
                       f"{words} 語。上限 {args.max_words} 語を {excess} 語超えています",
                       words=words, max_words=args.max_words, excess=excess)
    section_results = check_sections(sections, unused_limits, count_mode, markdown, report)
    if section_results:
        metrics["sections"] = section_results

    prose = common.mask_structure(text)
    metrics["style"] = check_style(prose, rules, args.mode, args.style, report)
    comparison = compare_with_anchors(text, metrics["style"], args.mode)
    if comparison:
        metrics["style_comparison"] = comparison
    check_ng_words(prose, rules, args.mode, report)
    check_variants(prose, rules, args.mode, report)
    check_document_variants(prose, rules, report)
    # 表・引用・数式の中も提出物の一部なので、文体検査とは違って対象に含める
    visible = common.mask_structure(text, keep_data=True)
    markers = list(_MARKER.finditer(visible))
    metrics["needs_confirmation"] = len(markers)
    for marker in markers:
        report.add("warning", "NEEDS_CONFIRMATION", "未確認の事項が残っています",
                   line=line_of(visible, marker.start()), found=marker.group(0))
    if args.source or (rules["facts"] and (args.mode != "article" or args.check_facts)):
        metrics["numbers"] = check_numbers(text, [Path(s).expanduser() for s in args.source], rules, report)
    truncated = {c: n for c, n in report.totals.items() if n > MAX_FINDINGS_PER_CODE}
    if truncated:
        metrics["truncated_findings"] = truncated
    return {"status": "fail" if report.errors else "pass", "file": str(path), "mode": args.mode,
            "metrics": metrics, "errors": report.errors, "warnings": report.warnings}


# ---------------------------------------------------------------- 個人ルールの追記・確認・削除

def require(args, *names) -> None:
    missing = [f"--{n}" for n in names if not getattr(args, n)]
    if missing:
        raise EditorError("USAGE", f"--type {args.type} には {' と '.join(missing)} が必要です")


def add_rule(args) -> dict:
    custom = load_custom_rules()
    replaced = None
    if args.type == "variant":
        require(args, "preferred", "variant")
        variants = list(dict.fromkeys(args.variant))
        if args.preferred in variants or not all(v.strip() for v in variants):
            raise EditorError("USAGE", "--variant には --preferred と異なる表記を指定してください")
        reversed_rules = [r for r in custom["variants"]
                          if r["preferred"] in variants or args.preferred in r["variants"]]
        if reversed_rules:
            replaced = reversed_rules
            custom["variants"] = [r for r in custom["variants"] if r not in reversed_rules]
        existing = next((r for r in custom["variants"] if r["preferred"] == args.preferred), None)
        if existing:
            existing["variants"] = list(dict.fromkeys(existing["variants"] + variants))
            entry = existing
        else:
            entry = {"preferred": args.preferred, "variants": variants}
            custom["variants"].append(entry)
    elif args.type == "ng_word":
        require(args, "word")
        entry = {"word": args.word, "severity": args.severity}
        entry.update({k: v for k, v in (("mode", args.mode), ("suggest", args.suggest)) if v})
        same = [r for r in custom["ng_words"] if (r["word"], r.get("mode")) == (args.word, args.mode)]
        replaced = same or None
        custom["ng_words"] = [r for r in custom["ng_words"] if r not in same] + [entry]
    else:
        require(args, "label", "value")
        if not extract_quantities(args.value, draft=False):
            raise EditorError("USAGE", "--value から数値を読み取れません（例: \"1,200万円\"）")
        entry = {"label": args.label, "value": args.value}
        if args.note:
            entry["note"] = args.note
        same = [r for r in custom["facts"] if r["label"] == args.label]
        replaced = same or None
        custom["facts"] = [r for r in custom["facts"] if r not in same] + [entry]
    common.write_json(common.custom_rules_path(), custom)
    return {"status": "ok", "type": args.type, "rule": entry, "replaced": replaced,
            "file": str(common.custom_rules_path())}


RULE_KEYS = {"variant": "variants", "ng_word": "ng_words", "fact": "facts"}


def list_rules(args) -> dict:
    custom = load_custom_rules()
    keys = [RULE_KEYS[args.type]] if args.type else list(RULE_KEYS.values())
    return {"status": "ok", "file": str(common.custom_rules_path()), **{key: custom[key] for key in keys}}


def remove_rule(args) -> dict:
    custom = load_custom_rules()
    key = RULE_KEYS[args.type]
    if args.type == "variant":
        require(args, "preferred")
        removed = [r for r in custom[key] if r["preferred"] == args.preferred
                   and set(args.variant) <= set(r["variants"])]
    elif args.type == "ng_word":
        require(args, "word")
        removed = [r for r in custom[key] if r["word"] == args.word
                   and (args.mode is None or r.get("mode") == args.mode)]
    else:
        require(args, "label")
        removed = [r for r in custom[key] if r["label"] == args.label]
    if not removed:
        raise EditorError("NOT_FOUND", "該当する個人ルールがありません。list-rules で登録内容を確認してください")
    if args.type == "variant" and args.variant:  # 指定された表記だけを外す
        trimmed = [dict(r, variants=[v for v in r["variants"] if v not in args.variant]) if r in removed else r
                   for r in custom[key]]
        custom[key] = [r for r in trimmed if r["variants"]]
        removed = [dict(r, variants=[v for v in r["variants"] if v in args.variant]) for r in removed]
    else:
        custom[key] = [r for r in custom[key] if r not in removed]
    common.write_json(common.custom_rules_path(), custom)
    return {"status": "ok", "type": args.type, "removed": removed, "file": str(common.custom_rules_path())}


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise ValueError(value)
    return number


def main(argv: list[str]) -> int:
    if argv and argv[0].startswith("--") and argv[0] != "--help":
        argv = ["check", *argv]  # `linter.py --file ...` でも動かす
    parser = common.JsonArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True, parser_class=common.JsonArgumentParser)
    c = commands.add_parser("check", help="原稿を検証する")
    c.add_argument("--file", required=True)
    c.add_argument("--mode", required=True, choices=common.MODES)
    c.add_argument("--max-chars", type=positive_int)
    c.add_argument("--max-words", type=positive_int, help="英数字の語数の上限（英文要旨など）")
    c.add_argument("--count-mode", choices=COUNT_MODES)
    c.add_argument("--source", nargs="+", action="extend", default=[], metavar="FACT_FILE")
    c.add_argument("--style", choices=("auto", "desu_masu", "da_dearu"), default="auto",
                   help="期待する文体を固定する（既定はモード別の設定）")
    c.add_argument("--check-facts", action="store_true",
                   help="article モードでも --source なしで custom-rules.json の facts と数値を照合する")
    r = commands.add_parser("add-rule", help="個人ルールを custom-rules.json に追記する")
    r.add_argument("--type", required=True, choices=("variant", "ng_word", "fact"))
    r.add_argument("--preferred", help="variant: 統一先の表記")
    r.add_argument("--variant", action="append", default=[], help="variant: 使わない表記。複数指定可")
    r.add_argument("--word", help="ng_word: 使わない語")
    r.add_argument("--suggest", help="ng_word: 言い換え")
    r.add_argument("--mode", choices=common.MODES, help="ng_word: このモードだけに適用する")
    r.add_argument("--severity", choices=("error", "warning"), default="error", help="ng_word: 重さ")
    r.add_argument("--label", help="fact: 項目名")
    r.add_argument("--value", help="fact: 確定した数値（単位つき）")
    r.add_argument("--note", help="fact: 出典や時点")
    listing = commands.add_parser("list-rules", help="登録済みの個人ルールを表示する")
    listing.add_argument("--type", choices=tuple(RULE_KEYS))
    d = commands.add_parser("remove-rule", help="個人ルールを削除する")
    d.add_argument("--type", required=True, choices=tuple(RULE_KEYS))
    d.add_argument("--preferred", help="variant: 統一先の表記")
    d.add_argument("--variant", action="append", default=[], help="variant: この表記だけを外す。複数指定可")
    d.add_argument("--word", help="ng_word: 対象の語")
    d.add_argument("--mode", choices=common.MODES, help="ng_word: このモード専用のルールだけを消す")
    d.add_argument("--label", help="fact: 項目名")
    args = parser.parse_args(argv)
    commands_for_rules = {"add-rule": add_rule, "list-rules": list_rules, "remove-rule": remove_rule}
    if args.command in commands_for_rules:
        common.emit(commands_for_rules[args.command](args))
        return 0
    result = check(args)
    common.emit(result)
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    common.run_cli(main)

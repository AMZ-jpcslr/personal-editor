"""personal-editor の共通処理。

パス解決、設定の読み書き、日本語トークナイザ、文書抽出、文体統計、索引DBの共通操作を持つ。
標準ライブラリだけで動き、ネットワークには接続しない。
"""
from __future__ import annotations

import argparse
import csv
import fnmatch
import hashlib
import importlib.util
import io
import json
import os
import posixpath
import re
import sqlite3
import stat
import sys
import tempfile
import unicodedata
import zipfile
import zlib
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree

MODES = ("article", "paper", "application")
ROLES = ("knowledge", "style-anchor")
SCOPES = ("public", "private", "confidential")  # 右ほど厳しい

TEXT_SUFFIXES = {".md", ".txt", ".tex"}
SUPPORTED_SUFFIXES = TEXT_SUFFIXES | {".docx", ".xlsx", ".pdf"}
EXCLUDED_NAMES = {".git", "node_modules", "__pycache__", ".venv", "venv"}
MAX_FILE_BYTES = 50 * 1024 * 1024
SCHEMA_VERSION = "1"


class EditorError(Exception):
    """利用者に JSON で返すエラー。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------- 入出力

def force_utf8() -> None:
    """Windows のコンソールやパイプでも UTF-8 で出力する。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        except (AttributeError, ValueError):
            pass


def emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


class JsonArgumentParser(argparse.ArgumentParser):
    """引数の誤りも JSON で返す。"""

    def error(self, message):
        raise EditorError("USAGE", f"{message} / {self.format_usage().strip()}")


def run_cli(main) -> None:
    """main(argv) を実行し、想定内の失敗を JSON と終了コード 2 に変換する。"""
    force_utf8()
    try:
        code = main(sys.argv[1:])
    except EditorError as exc:
        emit({"status": "error", "code": exc.code, "message": exc.message})
        code = 2
    except (OSError, sqlite3.Error) as exc:
        emit({"status": "error", "code": type(exc).__name__, "message": str(exc)})
        code = 2
    sys.exit(code)


# ---------------------------------------------------------------- 保存先と設定

def data_home() -> Path:
    raw = os.environ.get("PERSONAL_EDITOR_HOME")
    return Path(raw).expanduser().absolute() if raw else Path.home() / ".personal-editor"


def config_path() -> Path:
    return data_home() / "config.json"


def index_path() -> Path:
    return data_home() / "index.sqlite3"


def custom_rules_path() -> Path:
    return data_home() / "custom-rules.json"


def ensure_home() -> Path:
    home = data_home()
    if not home.exists():
        home.mkdir(parents=True, mode=0o700)
    return home


def read_json(path: Path, default):
    if not path.exists():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise EditorError("BROKEN_JSON", f"{path} を JSON として読めません: {exc}") from exc
    if not isinstance(data, type(default)):
        raise EditorError("BROKEN_JSON", f"{path} の形式が想定と異なります")
    return data


def write_json(path: Path, data) -> None:
    """一時ファイルに書いてから置き換える。途中で落ちても元の内容は残る。"""
    ensure_home()
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def load_config() -> dict:
    config = read_json(config_path(), {})
    config.setdefault("version", 1)
    sources = config.setdefault("sources", [])
    for source in sources:
        if (source.get("role") not in ROLES or source.get("scope") not in SCOPES
                or source.get("mode") not in MODES + ("auto",) or not source.get("path")):
            raise EditorError("BROKEN_CONFIG", f"config.json のソース設定が不正です: {source}")
        source.setdefault("exclude_patterns", [])
    return config


def sources_fingerprint(sources: list[dict]) -> str:
    canonical = json.dumps(sources, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 走査対象の判定

def norm(path) -> str:
    return os.path.normcase(str(path))


def is_inside(path, root) -> bool:
    child, parent = norm(path), norm(root)
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def is_blocked_name(name: str) -> bool:
    return name.startswith((".", "~$")) or name.lower() in EXCLUDED_NAMES


def has_hidden_attribute(path) -> bool:
    try:
        attributes = getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 2))


def matches_exclude(relative: str, patterns: list[str]) -> bool:
    relative = relative.replace(os.sep, "/")
    parts = relative.split("/")
    for pattern in patterns:
        cleaned = pattern.replace("\\", "/").rstrip("/")
        prefixes = ("/".join(parts[:i + 1]) for i in range(len(parts)))
        if any(fnmatch.fnmatch(p, cleaned) for p in parts) or any(
                fnmatch.fnmatch(p, cleaned) for p in prefixes):
            return True
    return False


def covering_source(path: str, role: str, sources: list[dict]) -> dict | None:
    """path を受け持つソースを返す。入れ子なら最も具体的な登録を優先する。"""
    candidates = [s for s in sources if s["role"] == role and is_inside(path, s["path"])]
    if not candidates:
        return None
    source = max(candidates, key=lambda s: len(s["path"]))
    relative = os.path.relpath(path, source["path"])
    if relative != "." and matches_exclude(relative, source["exclude_patterns"]):
        return None
    return source


def effective_scope(path: str, sources: list[dict]) -> str:
    """同じ文書が両方の役割で登録されているときは、厳しい方のスコープを使う。"""
    found = [covering_source(path, role, sources) for role in ROLES]
    return max((s["scope"] for s in found if s), key=SCOPES.index)


# ---------------------------------------------------------------- トークナイザ

_KANJI = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003134f々〆"
_KATAKANA = "ァ-ヺー"
_WORD_RE = re.compile(
    rf"(?P<latin>[a-z0-9_+-]*[a-z0-9][a-z0-9_+-]*)|(?P<ja>[{_KANJI}{_KATAKANA}]+)")
_SCRIPT_RE = re.compile(rf"[{_KANJI}]+|[{_KATAKANA}]+")
_HIRAGANA_RE = re.compile(r"[ぁ-ゖー]+")
HIRAGANA_STOPWORDS = {
    "こと", "ため", "して", "いる", "する", "ある", "なる", "れる", "られ", "この", "その", "あの",
    "どの", "それ", "これ", "あれ", "から", "まで", "より", "など", "ので", "のに", "には", "では",
    "とは", "ます", "です", "ました", "でした", "ない", "なく", "よう", "もの", "とき", "ところ",
    "について", "における", "において", "によって", "により", "という", "として", "ください",
    "しています", "している", "します", "した", "また", "および", "ただし", "どう", "なに",
}


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


def base_words(text: str) -> list[str]:
    """2-gram を含まない検索語。英数字語と、漢字・カタカナの連続語。"""
    words = []
    for match in _WORD_RE.finditer(normalize(text)):
        if match.group("latin"):
            word = match.group("latin").strip("-")
            words.append(word)
            parts = [p for p in re.split(r"[-_]", word) if p]
            if len(parts) > 1:
                words.extend(parts)
        else:
            run = match.group("ja")
            words.append(run)
            scripts = _SCRIPT_RE.findall(run)
            if len(scripts) > 1:
                words.extend(scripts)
    return words


def tokenize(text: str) -> list[str]:
    """索引用トークン。ひらがなは生成しないので「こと」「して」等のノイズが出ない。"""
    tokens = []
    for word in base_words(text):
        tokens.append(word)
        if not word.isascii() and len(word) > 2:
            tokens.extend(word[i:i + 2] for i in range(len(word) - 1))
    return tokens


def kana_tokens(text: str) -> list[str]:
    """ひらがな語専用列のトークン。検索側がひらがな語を明示したときだけ使う。"""
    tokens = []
    for run in _HIRAGANA_RE.findall(normalize(text)):
        if len(run) >= 2:
            tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
            tokens.append("0")  # 別の語をまたいだ連続一致を防ぐ区切り
    return tokens


def kana_query_words(text: str) -> list[str]:
    """空白などで区切られた、ひらがなだけの検索語（例: がん、いじめ）。"""
    words = re.split(r"[\s、。,.・/]+", normalize(text))
    return [w for w in words
            if len(w) >= 2 and _HIRAGANA_RE.fullmatch(w) and w not in HIRAGANA_STOPWORDS]


def fts_query(text: str) -> str:
    clauses = [f'{{body heading}} : "{t}"' for t in dict.fromkeys(tokenize(text))]
    for word in kana_query_words(text):
        grams = " ".join(word[i:i + 2] for i in range(len(word) - 1))
        clauses.append(f'kana : "{grams}"')
    return " OR ".join(clauses)


# ---------------------------------------------------------------- 文書抽出

def decode_text(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    for encoding in ("utf-8-sig", "cp932", "euc_jp"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise EditorError("UNKNOWN_ENCODING", "文字コードを判別できません（UTF-8 への変換が必要）")


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _blank_lines(match: re.Match) -> str:
    return "\n" * match.group(0).count("\n")


def _latex_table(match: re.Match) -> str:
    rows = []
    for line in match.group(0).split("\n"):
        line = re.sub(r"\\(begin|end)\{[^}]*\}(\{[^}]*\})?", "", line)
        line = re.sub(r"\\(hline|toprule|midrule|bottomrule)|\\\\", "", line).strip()
        rows.append("| " + re.sub(r"(?<!\\)&", "|", line) + " |" if line else "")
    return "\n".join(rows)


def _latex_quote(match: re.Match) -> str:
    return "\n".join("> " + line for line in match.group(0).split("\n"))


def strip_latex(text: str) -> str:
    """LaTeX を Markdown 風の平文にする。行番号は元の文書と一致する。"""
    text = re.sub(r"(?<!\\)%.*", "", text)
    text = re.sub(r"\A.*?\\begin\{document\}", _blank_lines, text, flags=re.S)
    text = re.sub(r"\\end\{document\}.*\Z", _blank_lines, text, flags=re.S)
    text = re.sub(r"\\begin\{(verbatim|lstlisting|minted|equation|align|gather|multline|eqnarray|"
                  r"tikzpicture|thebibliography)(\*?)\}.*?\\end\{\1\2\}", _blank_lines, text, flags=re.S)
    text = re.sub(r"\\begin\{(tabular\w?\*?)\}.*?\\end\{\1\}", _latex_table, text, flags=re.S)
    text = re.sub(r"\\begin\{(quote|quotation)\}.*?\\end\{\1\}", _latex_quote, text, flags=re.S)
    text = re.sub(r"\\begin\{abstract\}", "# Abstract", text)
    for command, marks in (("chapter", "#"), ("section", "#"), ("subsection", "##"),
                           ("subsubsection", "###")):
        text = re.sub(rf"\\{command}\*?(?:\[[^\]]*\])?\{{([^{{}}]*)\}}", rf"{marks} \1", text)
    text = re.sub(r"\\item(?:\[[^\]]*\])?\s*", "- ", text)
    text = re.sub(r"\\(begin|end)\{[^}]*\}(\[[^\]]*\])?", "", text)
    text = re.sub(r"\\(cite\w*|ref|eqref|autoref|label|pageref|includegraphics|bibliography\w*|"
                  r"input|include|vspace|hspace|url)\*?(\[[^\]]*\])*\{[^{}]*\}", "", text)
    text = re.sub(r"\\href\{[^{}]*\}", "", text)
    for _ in range(4):  # \frac と入れ子コマンドを内側から外す
        text = re.sub(r"\\(?:[dtc]?frac)\{([^{}]*)\}\{([^{}]*)\}", r"\1/\2", text)
        text = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]\n]*\])?\{([^{}]*)\}\{([^{}]*)\}", r"\1 \2", text)
        text = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]\n]*\])?\{([^{}]*)\}", r"\1", text)
    text = re.sub(r"\\([%&#_{}$])", r"\1", text)
    text = re.sub(r"\\\\(\[[^\]]*\])?", "", text)
    text = re.sub(r"\\[a-zA-Z]+\*?", "", text)
    return text.replace("~", " ").replace("{", "").replace("}", "")


# 壊れた ZIP / XML、暗号化、未対応の圧縮形式
_ARCHIVE_ERRORS = (zipfile.BadZipFile, zlib.error, ElementTree.ParseError, RuntimeError, EOFError)
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


def _xml_part(archive: zipfile.ZipFile, name: str):
    """docx / xlsx 内の XML を安全に読む。部品がなければ None を返す。"""
    try:
        info = archive.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_FILE_BYTES:
        raise EditorError("TOO_LARGE", f"{name} が大きすぎます")
    raw = archive.read(info)
    compact = raw.replace(b"\0", b"")  # UTF-16 で書かれた宣言も見つける
    if b"<!DOCTYPE" in compact or b"<!ENTITY" in compact:
        raise EditorError("UNSAFE_XML", f"DTD を含むファイルは読み込みません: {name}")
    return ElementTree.fromstring(raw)


def _docx_heading_levels(styles) -> dict[str, int]:
    levels = {}
    if styles is None:
        return levels
    for style in styles.iter(f"{_W}style"):
        name = style.find(f"{_W}name")
        match = re.fullmatch(r"heading ([1-9])", (name.get(f"{_W}val") or "").lower()
                             if name is not None else "")
        if match:
            levels[style.get(f"{_W}styleId")] = int(match.group(1))
    return levels


def _docx_paragraphs(element, levels: dict[str, int], out: list[str]) -> None:
    if element.tag == _MC_FALLBACK:
        return
    if element.tag != f"{_W}p":
        for child in element:
            _docx_paragraphs(child, levels, out)
        return
    buffer: list[str] = []
    nested = []

    def collect(node):
        for child in node:
            if child.tag == _MC_FALLBACK:
                continue
            if child.tag == f"{_W}p":  # テキストボックス内の段落
                nested.append(child)
            elif child.tag == f"{_W}t":
                buffer.append(child.text or "")
            elif child.tag == f"{_W}tab":
                buffer.append("\t")
            elif child.tag in (f"{_W}br", f"{_W}cr"):
                buffer.append("\n")
            elif child.tag != f"{_W}pPr":
                collect(child)

    collect(element)
    text = "".join(buffer)
    style = element.find(f"{_W}pPr/{_W}pStyle")
    style_id = style.get(f"{_W}val") if style is not None else ""
    fallback = re.fullmatch(r"[Hh]eading([1-9])", style_id or "")
    level = levels.get(style_id) or (int(fallback.group(1)) if fallback else 0)
    out.append("#" * min(level, 6) + " " + text if level and text.strip() else text)
    for child in nested:
        _docx_paragraphs(child, levels, out)


def extract_docx(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as archive:
            document = _xml_part(archive, "word/document.xml")
            if document is None:
                raise EditorError("BROKEN_DOCX", "word/document.xml がありません")
            levels = _docx_heading_levels(_xml_part(archive, "word/styles.xml"))
    except _ARCHIVE_ERRORS as exc:
        raise EditorError("BROKEN_DOCX", f"docx を読めません: {exc}") from exc
    out: list[str] = []
    _docx_paragraphs(document, levels, out)
    return "\n".join(out)


def _local(name: str) -> str:
    """名前空間を除いた要素名・属性名。通常版と Strict 版の xlsx を同じ処理で読むために使う。"""
    return name.rsplit("}", 1)[-1]


def _children(element, name: str) -> list:
    return [child for child in element if _local(child.tag) == name]


def _xlsx_string(element) -> str:
    """<si> / <is> の文字列。リッチテキストは連結し、ふりがな（rPh）は本文ではないので除く。"""
    texts = []
    for child in element:
        if _local(child.tag) == "t":
            texts.append(child.text or "")
        elif _local(child.tag) == "r":
            texts.extend(t.text or "" for t in _children(child, "t"))
    return "".join(texts)


_XLSX_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?(?:[Ee][-+]?\d+)?")
_PERCENT_FORMATS = {"9", "10"}
# 27〜58 は日本語版 Excel の組み込み日付書式（和暦や「yyyy年m月d日」）。32・33 は時刻なので除く
_DATE_FORMATS = {"14", "15", "16", "17", "22", *map(str, (*range(27, 32), *range(34, 37), *range(50, 59)))}


def _xlsx_format_kind(format_id: str, custom: dict[str, str]) -> str | None:
    """表示形式を percent / date / None（そのままの数値）に分類する。"""
    if format_id not in custom:
        return "percent" if format_id in _PERCENT_FORMATS else "date" if format_id in _DATE_FORMATS else None
    # 文字列、エスケープ、幅合わせ、[h] や [$-411] や [Red] を除き、書式記号だけを残す
    code = re.sub(r'"[^"]*"|\\.|[_*].|\[[^\]]*\]', "", custom[format_id]).lower()
    if "%" in code:
        return "percent"
    code = re.sub(r"general|s\.0+", "", code)
    return "date" if re.search(r"[yd]|ge", code) and not re.search(r"[0#?]", code) else None


def _xlsx_formats(archive: zipfile.ZipFile) -> list[str | None]:
    """セルの s 属性（cellXfs の番号）に対応する表示形式の種類。"""
    styles = _xml_part(archive, "xl/styles.xml")
    if styles is None:
        return []
    custom = {f.get("numFmtId"): f.get("formatCode") or ""
              for group in _children(styles, "numFmts") for f in _children(group, "numFmt")}
    return [_xlsx_format_kind(xf.get("numFmtId") or "0", custom)
            for group in _children(styles, "cellXfs") for xf in _children(group, "xf")]


def _xlsx_date(serial: float, date1904: bool) -> str | None:
    """シリアル値を YYYY-MM-DD にする。日付とみなせない値には None を返す。

    1900 年方式の 60 以下は、Excel が実在しない 1900-02-29 を数えるため正しく変換できず、
    実際には日数や時刻であることが多いので変換しない。
    """
    if serial < (1 if date1904 else 61):
        return None
    epoch = date(1904, 1, 1) if date1904 else date(1899, 12, 30)
    try:
        return (epoch + timedelta(days=int(serial))).isoformat()
    except OverflowError:
        return None


def _xlsx_number(value: str, kind: str | None, date1904: bool) -> str:
    """数値セルを、表示形式が % なら「18.5%」、日付なら「2025-04-01」にする。

    0.29 が 0.28999999999999998 と保存される誤差は、Excel の有効桁数 15 桁で丸めて戻す。
    """
    if not _XLSX_NUMBER_RE.fullmatch(value):
        return value
    if kind == "date" and (converted := _xlsx_date(float(value), date1904)):
        return converted
    if kind != "percent" and value.lstrip("-").isdigit():
        return value
    number = Decimal(format(float(value), ".15g"))
    text = format(number * 100 if kind == "percent" else number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text + "%" if kind == "percent" else text


def _xlsx_cell(cell, shared: list[str], formats: list[str | None], date1904: bool) -> str:
    kind = cell.get("t")
    if kind == "inlineStr":
        text = "".join(_xlsx_string(item) for item in _children(cell, "is"))
    else:
        text = "".join(v.text or "" for v in _children(cell, "v")).strip()
        if kind == "s" and text:
            text = shared[int(text)]
        elif kind in (None, "n"):
            style = cell.get("s") or "0"
            known = style.isdecimal() and int(style) < len(formats)
            text = _xlsx_number(text, formats[int(style)] if known else None, date1904)
    return re.sub(r"\s+", " ", text).strip()


def _xlsx_uses_1904(archive: zipfile.ZipFile) -> bool:
    workbook = _xml_part(archive, "xl/workbook.xml")
    properties = [] if workbook is None else _children(workbook, "workbookPr")
    return any((p.get("date1904") or "").lower() in ("1", "true") for p in properties)


def _xlsx_sheets(archive: zipfile.ZipFile) -> list[tuple[str, str]]:
    """(シート名, 部品のパス) をブックの並び順で返す。対応が取れなければファイル名順にする。"""
    names = set(archive.namelist())
    workbook = _xml_part(archive, "xl/workbook.xml")
    relations = _xml_part(archive, "xl/_rels/workbook.xml.rels")
    sheets = []
    if workbook is not None and relations is not None:
        targets = {r.get("Id"): posixpath.normpath(posixpath.join("/xl", r.get("Target") or "")).lstrip("/")
                   for r in relations if (r.get("Type") or "").endswith("/worksheet")}
        for sheet in (e for e in workbook.iter() if _local(e.tag) == "sheet"):
            relation = next((v for k, v in sheet.attrib.items() if k.endswith("}id")), None)
            if targets.get(relation) in names:
                sheets.append((sheet.get("name") or "", targets[relation]))
    if sheets:
        return sheets
    found = [n for n in names if re.fullmatch(r"xl/worksheets/sheet\d*\.xml", n)]
    found.sort(key=lambda n: int(re.search(r"(\d*)\.xml$", n).group(1) or 0))
    return [(posixpath.basename(n)[:-4], n) for n in found]


def extract_xlsx(path: Path) -> str:
    """各シートを「# シート名」とし、値のある行を「 | 」区切りで並べる。% と日付は表示に合わせる。"""
    out: list[str] = []
    try:
        with zipfile.ZipFile(path) as archive:
            strings = _xml_part(archive, "xl/sharedStrings.xml")
            shared = [] if strings is None else [_xlsx_string(si) for si in _children(strings, "si")]
            formats, date1904 = _xlsx_formats(archive), _xlsx_uses_1904(archive)
            sheets = _xlsx_sheets(archive)
            if not sheets:
                raise EditorError("BROKEN_XLSX", "ワークシートがありません")
            for name, part in sheets:
                out.append(f"# {name}")
                rows = (e for e in _xml_part(archive, part).iter() if _local(e.tag) == "row")
                for row in rows:
                    cells = [text for c in _children(row, "c") if (text := _xlsx_cell(c, shared, formats, date1904))]
                    if cells:
                        out.append(" | ".join(cells))
                out.append("")
    except _ARCHIVE_ERRORS + (ValueError, IndexError) as exc:
        raise EditorError("BROKEN_XLSX", f"xlsx を読めません: {exc}") from exc
    return "\n".join(out)


def pdf_available() -> bool:
    return importlib.util.find_spec("pypdf") is not None


def extract_pdf(path: Path) -> str:
    if not pdf_available():
        raise EditorError("PDF_UNSUPPORTED", "PDF の読み込みには任意ライブラリ pypdf が必要です")
    pypdf = importlib.import_module("pypdf")
    try:
        return "\n\n".join(page.extract_text() or "" for page in pypdf.PdfReader(str(path)).pages)
    except Exception as exc:  # pypdf は壊れた PDF で多様な例外を出す
        raise EditorError("BROKEN_PDF", f"PDF を読めません: {exc}") from exc


def _flatten_json(value, out: list[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, (dict, list)):
                out.append(str(key))
                _flatten_json(item, out)
            else:
                out.append(f"{key}: {item}")
    elif isinstance(value, list):
        for item in value:
            _flatten_json(item, out)
    else:
        out.append(str(value))


def extract_text(path: Path) -> str:
    """対応形式の文書から本文を取り出す。元ファイルは変更しない。"""
    suffix = path.suffix.lower()
    if path.stat().st_size > MAX_FILE_BYTES:
        raise EditorError("TOO_LARGE", "ファイルが 50MB を超えています")
    if suffix == ".docx":
        return extract_docx(path)
    if suffix == ".xlsx":
        return extract_xlsx(path)
    if suffix == ".pdf":
        return normalize_newlines(extract_pdf(path))
    text = normalize_newlines(decode_text(path.read_bytes()))
    if suffix == ".tex":
        return strip_latex(text)
    if suffix in (".csv", ".tsv"):
        rows = csv.reader(io.StringIO(text), delimiter="\t" if suffix == ".tsv" else ",")
        return "\n".join(" | ".join(row) for row in rows)
    if suffix == ".json":
        out: list[str] = []
        try:
            _flatten_json(json.loads(text), out)
        except ValueError as exc:
            raise EditorError("BROKEN_JSON", f"{path} を JSON として読めません") from exc
        return "\n".join(out)
    return text


# ---------------------------------------------------------------- 構造マスクと文体

FENCE_RE = re.compile(r"^\s{0,3}(?:>\s*)?(`{3,}|~{3,})")
HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
BULLET_RE = re.compile(r"^\s*(?:[-*+•・●○■□◆◇]|\d{1,3}[.)．）]|[(（]\d{1,3}[)）]|[①-⑳])\s*(?=\S)")
TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
URL_RE = re.compile(r"(?:https?|ftp)://[^\s<>「」『』（）、。]+|www\.[^\s<>「」『』（）、。]+"
                    r"|(?<![\w.])[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\b10\.\d{4,}/[^\s、。]+")
MATH_RE = re.compile(r"\$\$.*?\$\$|\\\[.*?\\\]|\\\(.*?\\\)|(?<![\\$])\$(?![\s$])[^$\n]*?(?<![\s\\])\$(?![\d$])", re.S)


def blank(text: str) -> str:
    """改行を残して空白に置き換える。長さと行番号は変わらない。"""
    return re.sub(r"[^\n]", " ", text)


def frontmatter_end(text: str) -> int:
    match = re.match(r"\ufeff?---[ \t]*\n.*?\n(?:---|\.\.\.)[ \t]*(?:\n|\Z)", text, re.S)
    return match.end() if match else 0


def fenced_lines(lines: list[str]) -> list[bool]:
    """各行がフェンスドコードブロック（フェンス行を含む）に属するか。"""
    flags, fence = [], None
    for line in lines:
        match = FENCE_RE.match(line)
        if fence is None:
            fence = match.group(1) if match else None
            flags.append(fence is not None)
        else:
            flags.append(True)
            if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) \
                    and not line[match.end():].strip():
                fence = None
    return flags


def table_lines(lines: list[str]) -> list[bool]:
    flags = [line.strip().startswith("|") and line.count("|") >= 2 for line in lines]
    for i, line in enumerate(lines):
        if "|" in line and TABLE_SEPARATOR_RE.match(line) and i > 0 and "|" in lines[i - 1]:
            flags[i - 1] = flags[i] = True
            j = i + 1
            while j < len(lines) and "|" in lines[j]:
                flags[j] = True
                j += 1
    return flags


def mask_structure(text: str, *, keep_data: bool = False) -> str:
    """本文以外を空白にする。keep_data=True は表・引用・数式を残す（数値照合用）。"""
    end = frontmatter_end(text)
    text = blank(text[:end]) + text[end:]
    lines = text.split("\n")
    lines = [blank(l) if fenced else l for l, fenced in zip(lines, fenced_lines(lines))]
    if not keep_data:
        lines = [blank(l) if table or l.lstrip().startswith(">") else l
                 for l, table in zip(lines, table_lines(lines))]
    text = "\n".join(lines)
    text = re.sub(r"<!--.*?-->", lambda m: blank(m.group(0)), text, flags=re.S)
    text = re.sub(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", lambda m: blank(m.group(0)), text)
    if not keep_data:
        text = MATH_RE.sub(lambda m: blank(m.group(0)), text)
    text = re.sub(r"(?<=\]\()[^()\s]+(?=[^()]*\))", lambda m: blank(m.group(0)), text)
    return URL_RE.sub(lambda m: blank(m.group(0)), text)


_POLITE_RE = re.compile(
    r"(?:です|ます|でした|ました|ません|でしょう|ましょう|ください|下さい|ございます)"
    r"(?:か|ね|よ|よね|が|けど|けれど|けれども|から|ので|し)?$")
_J = _KANJI
_PLAIN_RE = re.compile(
    rf"(?:(?<!ま)(?<!た)(?<!く)だ|である|だろう|であろう"
    rf"|(?:な|た|よ|し|良|高|低|多|長|短|強|弱|深|近|遠|早|速|安|きつ|大き|小さ)い"
    rf"|[ぁ-ん{_J}]る"
    rf"|(?:思|行|行な|い|言|扱|伴|違|使|担|補|合|もら|しま|従|問|失|願|払|買|会)う"
    rf"|(?:[{_J}]|[たらがなやこ])す"
    rf"|(?:い|行|開|動|働|描|書|導|基づ|続|除|お|置|向|着|引|築|抱|歩|ゆ|気づ)く"
    rf"|(?:持|立|も|保|放|待|打|勝|役だ)つ"
    rf"|(?:[{_J}]|こ)む|[{_J}]ぶ|死ぬ|(?:[{_J}]|つな)ぐ"
    rf"|[っいしれてきえりけせめべみびにじちぎげんね{_J}]た|[んい]だ)"
    r"(?:か|ね|よ|が|から)?$")
_NOT_PLAIN_ENDINGS = ("違い", "狙い", "願い", "扱い", "使い", "問い", "あなた", "また", "いまだ", "した方")
_SENTENCE_RE = re.compile(r"[^。！？!?]+[。！？!?]*")
_ENDING_NOISE = (  # 上から順に、変化がなくなるまで文末から取り除く
    re.compile(r"[\s。！？!?*_~…・]+$"),
    re.compile(r"\[\^?[\w,\- –]+\]$|[（(][^（）()]*[）)]$"),
    re.compile(r"[」』）)\]】\"”’']+$"),
)


def classify_ending(sentence: str) -> str | None:
    """文末を desu_masu / da_dearu / None（体言止めなど）に分類する。"""
    body, previous = sentence, None
    while body != previous:
        previous = body
        for noise in _ENDING_NOISE:
            body, changed = noise.subn("", body)
            if changed:
                break
    if _POLITE_RE.search(body):
        return "desu_masu"
    if _PLAIN_RE.search(body) and not body.endswith(_NOT_PLAIN_ENDINGS):
        return "da_dearu"
    return None


def prose_sentences(masked: str) -> list[dict]:
    """マスク済み本文を文に分け、行番号・文体・長さを返す。

    見出しは除外する。箇条書きは「。」で終わる文だけを対象にする。
    段落内の改行は文の途中とみなす。
    """
    lines = []
    for line in masked.split("\n"):
        if HEADING_RE.match(line) or re.match(r"^\s*(={3,}|-{3,}|\*{3,})\s*$", line):
            line = blank(line)
        elif BULLET_RE.match(line):
            line = BULLET_RE.sub(lambda m: blank(m.group(0)), line, count=1)
            line = "\x00" + line[1:] if re.search(r"[。！？!?][」』）)*_\s]*$", line) else blank(line)
        lines.append(line)
    text = "\n".join(lines)
    # 会話や引用の中の文体は地の文と別に扱う
    text = re.sub(r"「[^「」\n]*」|『[^『』\n]*』", lambda m: blank(m.group(0)), text)
    result = []
    for block in re.finditer(r"(?:(?!\n[ \t　]*\n|\n?\x00).)+", text, re.S):
        for match in _SENTENCE_RE.finditer(block.group(0)):
            sentence = match.group(0).replace("\x00", "")
            compact = re.sub(r"\s", "", sentence)
            if not re.search(r"\w", compact):
                continue
            end = block.start() + match.start() + len(match.group(0).rstrip())
            result.append({"line": text.count("\n", 0, end) + 1, "text": compact,
                           "style": classify_ending(re.sub(r"\n", "", sentence)),
                           "length": len(compact)})
    return result


def style_stats(text: str) -> dict:
    return summarize_sentences(prose_sentences(mask_structure(text)))


def summarize_sentences(sentences: list[dict]) -> dict:
    total = len(sentences)
    return {
        "desu_masu": sum(s["style"] == "desu_masu" for s in sentences),
        "da_dearu": sum(s["style"] == "da_dearu" for s in sentences),
        "sentences": total,
        "avg_sentence_length": round(sum(s["length"] for s in sentences) / total, 1) if total else 0.0,
    }


# ---------------------------------------------------------------- 索引DB

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY, path TEXT NOT NULL, role TEXT NOT NULL,
  mode TEXT NOT NULL, inferred_mode TEXT NOT NULL, scope TEXT NOT NULL,
  mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL, mtime TEXT NOT NULL, sha256 TEXT NOT NULL,
  UNIQUE (path, role));
CREATE TABLE IF NOT EXISTS chunks (
  id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id),
  seq INTEGER NOT NULL, heading TEXT NOT NULL, text TEXT NOT NULL,
  desu_masu INTEGER NOT NULL, da_dearu INTEGER NOT NULL,
  sentences INTEGER NOT NULL, avg_sentence_length REAL NOT NULL);
CREATE INDEX IF NOT EXISTS chunks_document ON chunks(document_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
  body, heading, kana, tokenize = "unicode61 remove_diacritics 0 tokenchars '_+-'");
"""


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))


def open_index(*, rebuild: bool = False) -> sqlite3.Connection:
    ensure_home()
    try:
        conn = sqlite3.connect(index_path(), timeout=15)
        conn.row_factory = sqlite3.Row
        has_meta = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'meta'").fetchone()
        if rebuild or (has_meta and get_meta(conn, "schema_version") != SCHEMA_VERSION):
            for table in ("chunks_fts", "chunks", "documents", "meta"):
                conn.execute(f"DROP TABLE IF EXISTS {table}")
        conn.executescript(_SCHEMA)
        set_meta(conn, "schema_version", SCHEMA_VERSION)
        conn.commit()
    except sqlite3.DatabaseError as exc:
        raise EditorError("INDEX_ERROR", f"索引DB {index_path()} を開けません: {exc}。"
                          "壊れている場合は、このファイルを削除して build をやり直してください") from exc
    return conn


def delete_document(conn: sqlite3.Connection, document_id: int) -> None:
    conn.execute("DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks WHERE document_id = ?)",
                 (document_id,))
    conn.execute("DELETE FROM chunks WHERE document_id = ?", (document_id,))
    conn.execute("DELETE FROM documents WHERE id = ?", (document_id,))


def reconcile(conn: sqlite3.Connection, sources: list[dict]) -> int:
    """登録内容の変更（スコープ変更・登録解除）を、build を待たずに索引へ反映する。

    これがないと confidential に変えた直後の検索で、古いスコープのまま文書が出てしまう。
    """
    changed = 0
    for row in conn.execute("SELECT id, path, role, mode, inferred_mode, scope FROM documents").fetchall():
        source = covering_source(row["path"], row["role"], sources)
        if source is None:
            delete_document(conn, row["id"])
            changed += 1
            continue
        mode = row["inferred_mode"] if source["mode"] == "auto" else source["mode"]
        scope = effective_scope(row["path"], sources)
        if (mode, scope) != (row["mode"], row["scope"]):
            conn.execute("UPDATE documents SET mode = ?, scope = ? WHERE id = ?", (mode, scope, row["id"]))
            changed += 1
    set_meta(conn, "reconciled_sources", sources_fingerprint(sources))
    conn.commit()
    return changed


def iso_time(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp).astimezone().isoformat(timespec="seconds")

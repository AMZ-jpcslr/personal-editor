#!/usr/bin/env python3
"""ソースの登録と、差分更新つきの索引作成。結果は JSON で標準出力に返す。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import unicodedata
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
from common import EditorError  # noqa: E402

CHUNK_MIN = 400
CHUNK_MAX = 800
MAX_SENSITIVE_SAMPLES = 5
# 登録パスに含まれていたら、既定スコープのままでよいか注意を促す語。
# "nda" は calendar や agenda に一致しないよう、独立した語だけを対象にする
SENSITIVE_PATH_RE = re.compile(
    r"(?i:confidential|secret(?!ar))|(?<![A-Za-z])(?:(?i:nda)(?![A-Za-z])|NDA)"
    r"|機密|社外秘|申請|科研費|補助金|決算|見積")


# ---------------------------------------------------------------- チャンク化

def split_long(paragraph: str) -> list[str]:
    """CHUNK_MAX を超える段落を、文の境界（なければ文字数）で分ける。"""
    pieces, current = [], ""
    for sentence in re.findall(r"[^。！？!?\n]*[。！？!?\n]+|[^。！？!?\n]+", paragraph):
        while len(sentence) > CHUNK_MAX:
            if current:
                pieces.append(current)
                current = ""
            pieces.append(sentence[:CHUNK_MAX])
            sentence = sentence[CHUNK_MAX:]
        if len(current) + len(sentence) > CHUNK_MAX:
            pieces.append(current)
            current = ""
        current += sentence
    return pieces + [current] if current.strip() else pieces


def split_paragraphs(body: str) -> list[str]:
    paragraphs = [p.strip("\n") for p in re.split(r"\n[ \t　]*\n", body) if p.strip()]
    return [piece for p in paragraphs for piece in ([p] if len(p) <= CHUNK_MAX else split_long(p))]


def chunk_text(text: str) -> list[dict]:
    """見出し境界で区切り、長い節は段落境界で 400〜800 字を目安に分ける。"""
    end = common.frontmatter_end(text)
    title = re.search(r"^title:\s*[\"']?(.+?)[\"']?\s*$", text[:end], re.M)
    lines = text[end:].split("\n")
    fenced = common.fenced_lines(lines)
    root = [title.group(1)] if title else []
    sections, trail, body = [], {}, []
    heading = " > ".join(root)
    for line, in_code in zip(lines, fenced):
        match = None if in_code else common.HEADING_RE.match(line)
        if match and len(match.group(1)) <= 3:
            sections.append((heading, "\n".join(body)))
            level = len(match.group(1))
            trail = {k: v for k, v in trail.items() if k < level}
            trail[level] = match.group(2)
            heading = " > ".join(root + [trail[k] for k in sorted(trail)])
            body = []
        else:
            body.append(line)
    sections.append((heading, "\n".join(body)))

    chunks = []
    for heading, section in sections:
        current = ""
        for paragraph in split_paragraphs(section):
            joined = f"{current}\n\n{paragraph}" if current else paragraph
            if current and (len(joined) > CHUNK_MAX
                            or (len(current) >= CHUNK_MIN and len(paragraph) >= CHUNK_MIN)):
                chunks.append({"heading": heading, "text": current})
                current = paragraph
            else:
                current = joined
        if current:
            chunks.append({"heading": heading, "text": current})
    return chunks


def infer_mode(path: Path, text: str) -> str:
    """--mode auto のソースで、ファイルごとにモードを推定する。"""
    head = path.stem + "\n" + "\n".join(text.strip().split("\n")[:15])
    if re.search(r"申請|補助金|助成|公募|科研費|事業計画|企画書|提案書|grant|proposal", head, re.I):
        return "application"
    if path.suffix.lower() == ".tex" or re.search(r"論文|要旨|抄録|技術報告|テクニカルレポート|abstract", head, re.I):
        return "paper"
    return "article"


# ---------------------------------------------------------------- 走査

def scan_source(source: dict, warnings: list[dict]) -> list[Path]:
    root = Path(source["path"])
    if not root.exists():
        warnings.append({"code": "SOURCE_MISSING", "path": source["path"],
                         "message": "登録先が見つかりません。索引からは除かれます"})
        return []
    if common.norm(os.path.realpath(root)) != common.norm(root):
        warnings.append({"code": "SOURCE_REDIRECTED", "path": source["path"],
                         "message": "登録先がリンクに置き換わっているため走査しません"})
        return []
    if root.is_file():
        return [root]
    found, links = [], 0
    data_home = os.path.realpath(common.data_home())
    for current, dirs, files in os.walk(root, followlinks=False):
        kept = []
        for name in sorted(dirs):
            full = os.path.join(current, name)
            relative = os.path.relpath(full, root)
            if (common.is_blocked_name(name) or common.has_hidden_attribute(full)
                    or common.matches_exclude(relative, source["exclude_patterns"])
                    or common.norm(full) == common.norm(data_home)):
                continue
            # シンボリックリンクや Windows のジャンクションはたどらない
            if common.norm(os.path.realpath(full)) != common.norm(full):
                links += 1
                continue
            kept.append(name)
        dirs[:] = kept
        for name in sorted(files):
            full = os.path.join(current, name)
            if (Path(name).suffix.lower() not in common.SUPPORTED_SUFFIXES
                    or common.is_blocked_name(name) or common.has_hidden_attribute(full)
                    or common.matches_exclude(os.path.relpath(full, root), source["exclude_patterns"])):
                continue
            if os.path.islink(full):
                links += 1
                continue
            found.append(Path(full))
    if links:
        warnings.append({"code": "SYMLINK_SKIPPED", "path": source["path"], "count": links,
                         "message": "リンクは登録範囲の外を指せるため走査していません"})
    return found


# ---------------------------------------------------------------- 索引作成

def insert_document(conn, path: Path, role: str, source: dict, scope: str, text: str, info, digest: str) -> int:
    inferred = infer_mode(path, text)
    mode = inferred if source["mode"] == "auto" else source["mode"]
    document_id = conn.execute(
        "INSERT INTO documents (path, role, mode, inferred_mode, scope, mtime_ns, size, mtime, sha256)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (str(path), role, mode, inferred, scope, info.st_mtime_ns, info.st_size,
         common.iso_time(info.st_mtime), digest)).lastrowid
    chunks = chunk_text(text)
    for seq, chunk in enumerate(chunks):
        stats = common.style_stats(chunk["text"])
        chunk_id = conn.execute(
            "INSERT INTO chunks (document_id, seq, heading, text, desu_masu, da_dearu, sentences,"
            " avg_sentence_length) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (document_id, seq, chunk["heading"], chunk["text"], stats["desu_masu"], stats["da_dearu"],
             stats["sentences"], stats["avg_sentence_length"])).lastrowid
        conn.execute("INSERT INTO chunks_fts (rowid, body, heading, kana) VALUES (?, ?, ?, ?)",
                     (chunk_id, " ".join(common.tokenize(chunk["text"])),
                      " ".join(common.tokenize(f"{path.stem} {chunk['heading']}")),
                      " ".join(common.kana_tokens(f"{chunk['heading']}\n{chunk['text']}"))))
    return len(chunks)


def is_sensitive_inside(path: str, source: dict, sources: list[dict]) -> bool:
    """フォルダ登録の配下にあり、confidential ではないのに機密らしい名前を持つ文書か。

    単一ファイルの登録は add-source の DEFAULT_SCOPE_NOTICE で判定済みなので対象にしない。
    """
    if common.norm(path) == common.norm(source["path"]):
        return False
    relative = unicodedata.normalize("NFKC", os.path.relpath(path, source["path"]))
    return bool(SENSITIVE_PATH_RE.search(relative)) and common.effective_scope(path, sources) != "confidential"


def scan_targets(sources: list[dict], warnings: list[dict]):
    """索引の対象になる (キー, パス, ソース) を、役割ごとに重複なく返す。"""
    seen = set()
    for source in sources:
        for path in scan_source(source, warnings):
            key = (str(path), source["role"])
            if key in seen or common.covering_source(key[0], key[1], sources) is not source:
                continue
            seen.add(key)
            yield key, path, source


def pending_changes(conn, sources: list[dict]) -> dict:
    """前回の build 以降に、登録先で追加・更新・削除されたファイルの数を返す。索引は変えない。

    読めなかったファイルは、内容が変わるまで数えない（build しても解消しないため）。
    """
    known = {(row["path"], row["role"]): (row["mtime_ns"], row["size"])
             for row in conn.execute("SELECT path, role, mtime_ns, size FROM documents")}
    unreadable = {tuple(item) for item in json.loads(common.get_meta(conn, "unreadable") or "[]")}
    changes = {"added": 0, "updated": 0, "removed": 0}
    seen = set()
    for key, path, _ in scan_targets(sources, []):
        seen.add(key)
        try:
            info = path.stat()
        except OSError:
            continue
        stamp = (info.st_mtime_ns, info.st_size)
        if known.get(key) == stamp or (*key, *stamp) in unreadable:
            continue
        if path.suffix.lower() == ".pdf" and not common.pdf_available():
            continue
        changes["updated" if key in known else "added"] += 1
    changes["removed"] = len(known.keys() - seen)
    return changes


def build(rebuild: bool) -> dict:
    sources = common.load_config()["sources"]
    if not sources:
        raise EditorError("NO_SOURCES", "ソースが未登録です。先に add-source を実行してください")
    started = time.monotonic()
    counts = dict.fromkeys(("added", "updated", "unchanged", "removed", "failed"), 0)
    warnings: list[dict] = []
    pdf_skipped = 0
    sensitive: set[str] = set()  # 複数の役割で走査された文書も 1 件と数える
    with closing(common.open_index(rebuild=rebuild)) as conn:
        counts["removed"] += len(conn.execute("SELECT id FROM documents").fetchall())
        common.reconcile(conn, sources)
        known = {(row["path"], row["role"]): row for row in conn.execute("SELECT * FROM documents")}
        counts["removed"] -= len(known)
        seen, unreadable = set(), []
        for key, path, source in scan_targets(sources, warnings):
            role = key[1]
            seen.add(key)
            info = None
            if is_sensitive_inside(key[0], source, sources):
                sensitive.add(key[0])
            row = known.get(key)
            try:
                info = path.stat()
                if row and (row["mtime_ns"], row["size"]) == (info.st_mtime_ns, info.st_size):
                    counts["unchanged"] += 1
                    continue
                if path.suffix.lower() == ".pdf" and not common.pdf_available():
                    pdf_skipped += 1
                    continue
                if info.st_size > common.MAX_FILE_BYTES:
                    raise EditorError("TOO_LARGE", "ファイルが 50MB を超えています")
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                if row and row["sha256"] == digest:
                    conn.execute("UPDATE documents SET mtime_ns = ?, mtime = ? WHERE id = ?",
                                 (info.st_mtime_ns, common.iso_time(info.st_mtime), row["id"]))
                    counts["unchanged"] += 1
                    continue
                text = common.extract_text(path)
            except (EditorError, OSError) as exc:
                counts["failed"] += 1
                if info:
                    unreadable.append([*key, info.st_mtime_ns, info.st_size])
                warnings.append({"code": getattr(exc, "code", "READ_ERROR"), "path": str(path),
                                 "message": str(exc)})
                continue
            if row:
                common.delete_document(conn, row["id"])
            scope = common.effective_scope(key[0], sources)
            if not insert_document(conn, path, role, source, scope, text, info, digest):
                warnings.append({"code": "EMPTY_TEXT", "path": str(path),
                                 "message": "本文を取り出せませんでした"})
            counts["updated" if row else "added"] += 1
        for key, row in known.items():
            if key not in seen:
                common.delete_document(conn, row["id"])
                counts["removed"] += 1
        common.set_meta(conn, "built_sources", common.sources_fingerprint(sources))
        common.set_meta(conn, "unreadable", json.dumps(unreadable, ensure_ascii=False))
        common.set_meta(conn, "built_at", common.iso_time(time.time()))
        conn.commit()
        documents = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    if pdf_skipped:
        warnings.append({"code": "PDF_SKIPPED", "count": pdf_skipped,
                         "message": "pypdf が未導入のため PDF を飛ばしました。"
                                    "必要なら `python -m pip install pypdf` の後に build してください（任意）"})
    if sensitive:
        warnings.append({"code": "SENSITIVE_FILES_FOUND", "count": len(sensitive),
                         "samples": sorted(sensitive)[:MAX_SENSITIVE_SAMPLES],
                         "message": "公開記事の検索対象に含まれるフォルダ内に、機密・申請系のファイル名が見つかりました。"
                                    "記事検索から外す場合は、該当のファイルやサブフォルダを --scope confidential で"
                                    "追加登録（または --exclude で除外）してください"})
    return {"status": "ok", "rebuild": rebuild, **counts, "documents": documents, "chunks": chunks,
            "elapsed_seconds": round(time.monotonic() - started, 2), "warnings": warnings}


# ---------------------------------------------------------------- ソース管理

def save_sources(config: dict) -> None:
    common.write_json(common.config_path(), config)
    if common.index_path().exists():
        with closing(common.open_index()) as conn:
            common.reconcile(conn, config["sources"])


def default_scope(path: Path, sources: list[dict]) -> str:
    """--scope 省略時のスコープ。confidential で登録済みの範囲は、黙って緩めずに引き継ぐ。"""
    covering = [s for s in sources if common.is_inside(path, s["path"])]
    return "confidential" if any(s["scope"] == "confidential" for s in covering) else "private"


def default_scope_warnings(path: Path, scope: str) -> list[dict]:
    if scope == "confidential":
        return [{"code": "CONFIDENTIAL_KEPT", "path": str(path),
                 "message": "このパスは confidential で登録済みの範囲にあるため、confidential のままにしました。"
                            "変える場合は --scope を明示してください"}]
    found = SENSITIVE_PATH_RE.search(unicodedata.normalize("NFKC", str(path)))
    if not found:
        return []
    return [{"code": "DEFAULT_SCOPE_NOTICE", "path": str(path), "matched": found.group(0),
             "message": "既定の private で登録しました。公開記事の検索対象に含まれます。除外したい場合は、"
                        "同じパスを --scope confidential で登録し直すと上書きできます"}]


def add_source(args) -> dict:
    path = Path(os.path.realpath(Path(args.path).expanduser()))
    if not path.exists():
        raise EditorError("NOT_FOUND", f"パスが見つかりません: {path}")
    if common.is_blocked_name(path.name) or common.has_hidden_attribute(path):
        raise EditorError("BLOCKED_PATH", f"隠しフォルダや除外対象は登録できません: {path}")
    if common.is_inside(path, os.path.realpath(common.data_home())):
        raise EditorError("BLOCKED_PATH", "personal-editor のデータ保存先は登録できません")
    if path.is_file() and path.suffix.lower() not in common.SUPPORTED_SUFFIXES:
        raise EditorError("UNSUPPORTED", f"未対応の形式です: {path.suffix or path.name}")
    config = common.load_config()
    scope = args.scope or default_scope(path, config["sources"])
    source = {"path": str(path), "role": args.role, "mode": args.mode, "scope": scope,
              "exclude_patterns": args.exclude}
    warnings = default_scope_warnings(path, scope) if args.scope is None else []
    previous = [s for s in config["sources"] if common.norm(s["path"]) == common.norm(path)]
    config["sources"] = [s for s in config["sources"] if s not in previous] + [source]
    save_sources(config)
    result = {"status": "ok", "source": source, "replaced": previous[0] if previous else None,
              "warnings": warnings}
    if args.build:
        result["build"] = build(rebuild=False)
    else:
        result["next_action"] = "indexer.py build"
    return result


def remove_source(args) -> dict:
    wanted = {common.norm(os.path.realpath(Path(args.path).expanduser())), common.norm(args.path)}
    config = common.load_config()
    removed = [s for s in config["sources"] if common.norm(s["path"]) in wanted]
    if not removed:
        raise EditorError("NOT_REGISTERED", f"登録されていないパスです: {args.path}")
    config["sources"] = [s for s in config["sources"] if s not in removed]
    save_sources(config)
    return {"status": "ok", "removed": removed, "remaining": len(config["sources"])}


def main(argv: list[str]) -> int:
    parser = common.JsonArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True, parser_class=common.JsonArgumentParser)
    add = commands.add_parser("add-source", help="ファイルまたはフォルダを登録する（同じパスなら上書き）")
    add.add_argument("--path", required=True)
    add.add_argument("--role", default="knowledge", choices=common.ROLES)
    add.add_argument("--mode", default="auto", choices=common.MODES + ("auto",))
    # 省略と明示的な private を区別するため、既定値は add_source で決める
    add.add_argument("--scope", choices=common.SCOPES, help="省略時は private")
    add.add_argument("--exclude", action="append", default=[], metavar="PATTERN",
                     help="除外パターン（例: 'drafts/*'）。複数指定可")
    add.add_argument("--build", action="store_true", help="登録に続けて索引も更新する")
    remove = commands.add_parser("remove-source", help="登録を解除し、索引からも除く")
    remove.add_argument("--path", required=True)
    commands.add_parser("list-sources", help="登録済みソースを表示する")
    build_parser = commands.add_parser("build", help="差分だけ索引を更新する")
    build_parser.add_argument("--rebuild", action="store_true", help="索引を作り直す")
    args = parser.parse_args(argv)
    if args.command == "add-source":
        result = add_source(args)
    elif args.command == "remove-source":
        result = remove_source(args)
    elif args.command == "list-sources":
        result = {"status": "ok", "config": str(common.config_path()),
                  "sources": common.load_config()["sources"]}
    else:
        result = build(args.rebuild)
    common.emit(result)
    return 0


if __name__ == "__main__":
    common.run_cli(main)

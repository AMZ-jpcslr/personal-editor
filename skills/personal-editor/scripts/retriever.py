#!/usr/bin/env python3
"""索引の状態確認、BM25 検索、文体アンカーの取得。結果は JSON で標準出力に返す。"""
from __future__ import annotations

import os
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import indexer  # noqa: E402
from common import EditorError  # noqa: E402

MAX_ANCHORS = 3
_JOINED = "FROM chunks c JOIN documents d ON d.id = c.document_id"


def open_synced():
    """索引を開き、登録内容（特にスコープ）の変更が未反映なら先に反映する。"""
    sources = common.load_config()["sources"]
    conn = common.open_index()
    if common.get_meta(conn, "reconciled_sources") != common.sources_fingerprint(sources):
        common.reconcile(conn, sources)
    return conn, sources


def status() -> dict:
    sources = common.load_config()["sources"]
    result = {
        "status": "ok", "initialized": False, "data_home": str(common.data_home()),
        "sources": len(sources), "documents": 0, "chunks": 0, "documents_by_role": {},
        "style_anchors": dict.fromkeys(common.MODES, 0), "has_style_anchor": False,
        "needs_build": bool(sources), "last_built_at": None, "pdf_supported": common.pdf_available(),
    }
    if common.index_path().exists():
        conn, _ = open_synced()
        with closing(conn):
            result["documents"] = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
            result["chunks"] = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            result["documents_by_role"] = dict(map(tuple, conn.execute(
                "SELECT role, COUNT(*) FROM documents GROUP BY role")))
            result["style_anchors"].update(dict(map(tuple, conn.execute(
                "SELECT mode, COUNT(*) FROM documents WHERE role = 'style-anchor' GROUP BY mode"))))
            result["last_built_at"] = common.get_meta(conn, "built_at")
            result["needs_build"] = bool(sources) and (
                common.get_meta(conn, "built_sources") != common.sources_fingerprint(sources))
            if sources:
                result["changes"] = indexer.pending_changes(conn, sources)
                result["needs_build"] = result["needs_build"] or any(result["changes"].values())
    result["has_style_anchor"] = any(result["style_anchors"].values())
    result["initialized"] = bool(sources) and result["documents"] > 0
    if not sources:
        result["next_action"] = (
            "渡された文章だけで済む依頼（文字数の調整、誤字脱字の修正など）なら、質問せずに進める。"
            "過去文書が役立つ依頼なら、パス（任意）を利用者に確認し、指定があれば add-source --path <PATH> --build を"
            "実行する。未登録のまま進めてもよい")
    elif result["needs_build"] or not result["documents"]:
        result["next_action"] = "indexer.py build を実行する"
    return result


def allowed_scopes(mode: str, scope: str | None) -> list[str]:
    if scope == "all":
        return list(common.SCOPES)
    if scope:
        return [scope]
    if mode == "article":
        return ["public", "private"]
    return list(common.SCOPES)


def placeholders(values) -> str:
    return ", ".join("?" * len(values))


def search(conn, text: str, scopes: list[str], top_k: int) -> list[dict]:
    match = common.fts_query(text)
    if not match:
        return []
    rows = conn.execute(
        "SELECT d.path, c.heading, d.mode, d.scope, d.mtime, c.text, bm25(chunks_fts, 1.0, 2.0, 1.0) AS rank "
        "FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.rowid JOIN documents d ON d.id = c.document_id "
        f"WHERE chunks_fts MATCH ? AND d.role = 'knowledge' AND d.scope IN ({placeholders(scopes)}) "
        "ORDER BY rank, c.id LIMIT ?", (match, *scopes, top_k)).fetchall()
    words = list(dict.fromkeys(common.base_words(text) + common.kana_query_words(text)))
    hits = []
    for row in rows:
        haystack = common.normalize(f"{Path(row['path']).stem}\n{row['heading']}\n{row['text']}")
        hits.append({"path": row["path"], "heading": row["heading"], "mode": row["mode"],
                     "scope": row["scope"], "mtime": row["mtime"], "score": round(-row["rank"], 8),
                     "matched_terms": [w for w in words if w in haystack], "excerpt": row["text"]})
    return hits


def aggregate_style(rows) -> dict:
    sentences = sum(r["sentences"] for r in rows)
    polite, plain = sum(r["desu_masu"] for r in rows), sum(r["da_dearu"] for r in rows)
    length = sum(r["avg_sentence_length"] * r["sentences"] for r in rows)
    return {"desu_masu": polite, "da_dearu": plain, "sentences": sentences,
            "avg_sentence_length": round(length / sentences, 1) if sentences else 0.0,
            "dominant_style": None if polite == plain else "desu_masu" if polite > plain else "da_dearu"}


def style_anchors(conn, mode: str, scopes: list[str]) -> dict:
    modes = list(common.MODES) if mode == "any" else [mode]

    def rows_for(role: str, scope_list) -> list:
        return conn.execute(
            f"SELECT d.path, d.mode, d.scope, d.mtime, c.* {_JOINED} WHERE d.role = ? "
            f"AND d.mode IN ({placeholders(modes)}) AND d.scope IN ({placeholders(scope_list)}) "
            "ORDER BY d.path, c.seq", (role, *modes, *scope_list)).fetchall()

    rows = rows_for("style-anchor", scopes)
    if not rows:
        fallback = rows_for("knowledge", scopes)
        return {"anchor_missing": True,
                "excluded_by_scope": len({r["path"] for r in rows_for("style-anchor", common.SCOPES)}),
                "samples": [], "stats_source": "knowledge" if fallback else None,
                "stats": aggregate_style(fallback) if fallback else None}
    by_path: dict[str, list] = {}
    for row in rows:
        by_path.setdefault(row["path"], []).append(row)
    samples = []
    for path, chunks in list(by_path.items())[:MAX_ANCHORS]:
        best = max(chunks, key=lambda r: (r["sentences"], -r["seq"]))  # 地の文が最も多い箇所
        samples.append({"path": path, "heading": best["heading"], "mode": best["mode"],
                        "scope": best["scope"], "mtime": best["mtime"],
                        "stats": aggregate_style(chunks), "excerpt": best["text"]})
    return {"anchor_missing": False, "samples": samples, "stats_source": "style-anchor",
            "stats": aggregate_style(rows)}


def outdated_paths(conn, paths) -> list[str]:
    """索引を作った後に、変更・移動・削除された文書のパスを返す。"""
    outdated = []
    for path in dict.fromkeys(paths):
        row = conn.execute("SELECT mtime_ns, size FROM documents WHERE path = ?", (path,)).fetchone()
        try:
            info = os.stat(path)
        except OSError:
            outdated.append(path)
            continue
        if (row["mtime_ns"], row["size"]) != (info.st_mtime_ns, info.st_size):
            outdated.append(path)
    return outdated


def query(args) -> dict:
    if not common.index_path().exists():
        raise EditorError("NOT_INITIALIZED", "索引がありません。add-source と build を先に実行してください")
    scopes = allowed_scopes(args.mode, args.scope)
    conn, sources = open_synced()
    with closing(conn):
        hits = search(conn, args.text, scopes, args.top_k)
        result = {"status": "ok", "query": args.text, "mode": args.mode, "scopes_searched": scopes,
                  "confidential_excluded": "confidential" not in scopes, "hits": hits}
        if args.include_style_anchors:
            result["style_anchors"] = style_anchors(conn, args.mode, scopes)
        warnings = []
        if common.get_meta(conn, "built_sources") != common.sources_fingerprint(sources):
            warnings.append({"code": "NEEDS_BUILD", "message": "登録内容が変わっています。build を実行してください"})
        samples = result.get("style_anchors", {}).get("samples", [])
        outdated = outdated_paths(conn, [item["path"] for item in hits + samples])
        if outdated:
            warnings.append({"code": "INDEX_OUTDATED", "paths": outdated,
                             "message": "索引を作った後に変更・移動・削除された文書です。抜粋を使わず、"
                                        "build を実行してから検索し直してください"})
        if any(hit["scope"] == "confidential" for hit in hits):
            warnings.append({"code": "CONFIDENTIAL_INCLUDED",
                             "message": "機密文書の抜粋を含みます。公開する文章には使わないでください"})
        result["warnings"] = warnings
    return result


def positive_int(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 50:
        raise ValueError(value)
    return number


def main(argv: list[str]) -> int:
    parser = common.JsonArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True, parser_class=common.JsonArgumentParser)
    commands.add_parser("status", help="初期化状態と索引の件数を返す")
    q = commands.add_parser("query", help="過去文書を検索する")
    q.add_argument("--text", required=True)
    q.add_argument("--mode", default="any", choices=common.MODES + ("any",),
                   help="これから書く文書のモード。article は confidential を既定で除外する")
    q.add_argument("--scope", choices=common.SCOPES + ("all",), help="指定したスコープだけを検索する")
    q.add_argument("--top-k", type=positive_int, default=5)
    q.add_argument("--include-style-anchors", action="store_true")
    args = parser.parse_args(argv)
    common.emit(status() if args.command == "status" else query(args))
    return 0


if __name__ == "__main__":
    common.run_cli(main)

"""personal-editor の自動テスト。

実行: python3 tests/test_personal_editor.py
必ず一時ディレクトリを PERSONAL_EDITOR_HOME に使い、利用者の ~/.personal-editor には触れない。
"""
import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import quoteattr

sys.dont_write_bytecode = True
SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS = SKILL_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS))
import common  # noqa: E402
import indexer  # noqa: E402
import linter  # noqa: E402

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def make_docx(path: Path, paragraphs) -> None:
    """(スタイルID, 本文) の並びから最小の docx を作る。"""
    body = "".join(
        f'<w:p>{f"<w:pPr><w:pStyle w:val={chr(34)}{style}{chr(34)}/></w:pPr>" if style else ""}'
        f"<w:r><w:t>{text}</w:t></w:r></w:p>" for style, text in paragraphs)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", f'<w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>')
        archive.writestr("word/styles.xml", f'<w:styles xmlns:w="{W}"><w:style w:styleId="1">'
                                            '<w:name w:val="heading 1"/></w:style></w:styles>')


def make_xlsx(path: Path, parts: dict | None = None) -> None:
    """共有文字列・数値・インライン文字列を含む 2 シートの xlsx を作る。parts で部品を差し替える。"""
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    contents = {
        "xl/workbook.xml": f'<workbook xmlns="{main}" xmlns:r="{office}"><sheets>'
                           '<sheet name="経費" sheetId="1" r:id="rId2"/><sheet name="実績" sheetId="2" r:id="rId1"/>'
                           '</sheets></workbook>',
        "xl/_rels/workbook.xml.rels":
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{office}/worksheet" Target="worksheets/sheet1.xml"/>'
            f'<Relationship Id="rId2" Type="{office}/worksheet" Target="/xl/worksheets/sheet2.xml"/></Relationships>',
        "xl/sharedStrings.xml": f'<sst xmlns="{main}"><si><t>費目</t></si><si><t>金額(万円)</t></si>'
                                '<si><r><t>観測</t></r><r><t>装置</t></r><rPh sb="0" eb="2"><t>カンソク</t></rPh></si></sst>',
        "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{main}"><sheetData><row><c t="inlineStr"><is><t>不良率</t></is></c>'
                                    '<c><f>1-0.71</f><v>0.28999999999999998</v></c></row></sheetData></worksheet>',
        "xl/worksheets/sheet2.xml": f'<worksheet xmlns="{main}"><sheetData><row><c t="s"><v>0</v></c><c t="s"><v>1</v></c>'
                                    '</row><row><c/></row><row><c t="s"><v>2</v></c><c/><c><v>1250</v></c></row>'
                                    '</sheetData></worksheet>',
        **(parts or {})}
    with zipfile.ZipFile(path, "w") as archive:
        for name, text in contents.items():
            if text is not None:
                archive.writestr(name, text)


class EditorTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(os.path.realpath(self._tmp.name))
        self.home = self.root / "home"
        self.docs = self.root / "docs"
        self.docs.mkdir()

    def write(self, name: str, text: str, encoding="utf-8") -> Path:
        path = self.docs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode(encoding))
        return path

    def run_script(self, script: str, *args, code=0) -> dict:
        env = {**os.environ, "PERSONAL_EDITOR_HOME": str(self.home), "PYTHONDONTWRITEBYTECODE": "1"}
        # 端末の文字コードが UTF-8 でなくても文字化けしないことを常に確かめる
        env["PYTHONIOENCODING"] = "ascii"
        done = subprocess.run([sys.executable, str(SCRIPTS / script), *map(str, args)],
                              capture_output=True, env=env)
        self.assertEqual(done.returncode, code, done.stdout.decode() + done.stderr.decode())
        return json.loads(done.stdout.decode("utf-8"))

    def add(self, path, role="knowledge", mode="auto", scope="private", *extra):
        return self.run_script("indexer.py", "add-source", "--path", path, "--role", role,
                               "--mode", mode, "--scope", scope, *extra)

    def build(self, *extra):
        return self.run_script("indexer.py", "build", *extra)

    def query(self, text, *extra):
        return self.run_script("retriever.py", "query", "--text", text, *extra)

    def lint(self, text, mode="article", *extra, code=None, name="draft.md"):
        path = self.root / name
        path.write_bytes(text.encode("utf-8"))
        env = {**os.environ, "PERSONAL_EDITOR_HOME": str(self.home), "PYTHONDONTWRITEBYTECODE": "1"}
        done = subprocess.run([sys.executable, str(SCRIPTS / "linter.py"), "check", "--file", str(path),
                               "--mode", mode, *map(str, extra)], capture_output=True, env=env)
        result = json.loads(done.stdout.decode("utf-8"))
        self.assertEqual(done.returncode, 1 if result.get("errors") else 0, result)
        if code is not None:
            self.assertEqual(done.returncode, code, result)
        return result

    @staticmethod
    def codes(findings):
        return [f["code"] for f in findings]


class TokenizerTest(unittest.TestCase):
    def test_hybrid_tokens(self):
        tokens = common.tokenize("ＧＰＴ-4で機械学習モデルを評価したこと。そのためにしている")
        for expected in ("gpt-4", "gpt", "機械学習モデル", "機械学習", "モデル", "学習", "評価"):
            self.assertIn(expected, tokens)
        for noise in ("こと", "ため", "して", "いる", "その"):
            self.assertNotIn(noise, tokens)

    def test_hiragana_query_words(self):
        self.assertEqual(common.kana_query_words("がん 検診 について"), ["がん"])


class IndexTest(EditorTestCase):
    def test_formats_are_indexed(self):
        self.write("a.md", "# 導入事例\n\n離職率を改善した取り組みの記録。")
        self.write("b.txt", "倉庫管理システムの刷新メモ。", encoding="cp932")
        self.write("c.tex", "\\documentclass{article}\n\\begin{document}\n\\section{評価実験}\n"
                            "\\textbf{音声認識}の誤り率は 12.5\\% であった。% 秘密コメント\n\\end{document}")
        make_docx(self.docs / "d.docx", [("1", "事業概要"), (None, "太陽光発電の遠隔監視を行う。")])
        self.add(self.docs)
        result = self.build()
        self.assertEqual((result["added"], result["documents"]), (4, 4))
        for text, name, heading in (("離職率", "a.md", "導入事例"), ("倉庫管理", "b.txt", ""),
                                    ("音声認識", "c.tex", "評価実験"), ("太陽光発電", "d.docx", "事業概要")):
            hit = self.query(text)["hits"][0]
            self.assertEqual((Path(hit["path"]).name, hit["heading"]), (name, heading))
            self.assertEqual(set(hit), {"path", "heading", "mode", "scope", "mtime", "score",
                                        "matched_terms", "excerpt"})
        tex = self.query("音声認識")["hits"][0]["excerpt"]
        self.assertIn("12.5%", tex)
        self.assertNotIn("秘密コメント", tex)

    def test_incremental_update_and_purge(self):
        first = self.write("a.md", "量子暗号の調査。")
        second = self.write("b.md", "稲作の記録。")
        self.add(self.docs)
        self.build()
        self.assertEqual(self.build()["unchanged"], 2)
        os.utime(first, ns=(1, 1))  # 更新日時だけの変化では作り直さない
        self.assertEqual(self.build()["updated"], 0)
        first.write_text("海洋観測の調査結果。", encoding="utf-8")
        second.unlink()
        result = self.build()
        self.assertEqual((result["updated"], result["removed"], result["documents"]), (1, 1, 1))
        self.assertEqual(self.query("量子暗号")["hits"], [])
        self.assertEqual(self.query("稲作")["hits"], [])
        self.assertEqual(len(self.query("海洋観測")["hits"]), 1)
        self.assertEqual(self.build("--rebuild")["added"], 1)

    def test_excluded_paths(self):
        self.write("ok.md", "共通語 本文")
        for name in (".git/x.md", "node_modules/x.md", "__pycache__/x.md", ".venv/x.md", ".env.md",
                     ".hidden/x.md", "drafts/x.md", "~$lock.md"):
            self.write(name, "共通語 除外")
        self.add(self.docs, "knowledge", "auto", "private", "--exclude", "drafts/*")
        self.assertEqual(self.build()["documents"], 1)

    def test_symlinks_cannot_escape(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "secret.md").write_text("社外秘の内容", encoding="utf-8")
        self.write("ok.md", "本文")
        link_dir = self.docs / "link"
        try:
            link_dir.symlink_to(outside, target_is_directory=True)
            (self.docs / "link.md").symlink_to(outside / "secret.md")
        except OSError:
            # Windows では、管理者権限が要らないディレクトリジャンクションで確かめる
            if not os.path.lexists(link_dir) and not self.make_junction(link_dir, outside):
                self.skipTest("この環境ではシンボリックリンクもジャンクションも作れない")
        self.assertTrue((link_dir / "secret.md").exists())  # リンク自体は有効
        self.add(self.docs)
        result = self.build()
        self.assertEqual(result["documents"], 1)
        self.assertIn("SYMLINK_SKIPPED", self.codes(result["warnings"]))
        self.assertEqual(self.query("社外秘")["hits"], [])

    def make_junction(self, link_dir: Path, target: Path) -> bool:
        if os.name != "nt":
            return False
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link_dir), str(target)], capture_output=True)
        if done.returncode != 0:
            return False
        # 一時フォルダの掃除より先に解除し、リンク先の中身が消されないようにする
        self.addCleanup(os.rmdir, link_dir)
        return True

    def test_pdf_is_skipped_without_pypdf(self):
        self.write("a.pdf", "%PDF-1.4")
        self.write("a.md", "本文")
        self.add(self.docs)
        # pypdf が入っている環境でも、未導入の状態を再現する
        with mock.patch.dict(os.environ, {"PERSONAL_EDITOR_HOME": str(self.home)}), \
                mock.patch.object(common, "pdf_available", return_value=False):
            result = indexer.build(rebuild=False)
        self.assertEqual((result["status"], result["documents"]), ("ok", 1))
        self.assertEqual([(w["code"], w["count"]) for w in result["warnings"]], [("PDF_SKIPPED", 1)])

    def test_broken_file_does_not_stop_build(self):
        self.write("broken.docx", "zip ではない")
        self.write("a.md", "本文")
        self.add(self.docs)
        result = self.build()
        self.assertEqual((result["added"], result["failed"]), (1, 1))

    def test_chunks(self):
        paragraph = "これは段落の本文である。" * 20  # 240 字
        text = "# 章\n\n" + "\n\n".join([paragraph] * 6) + "\n\n## 節\n\n短い本文。\n\n```\n# コード内\n```\n"
        chunks = indexer.chunk_text(text)
        self.assertTrue(all(len(c["text"]) <= indexer.CHUNK_MAX for c in chunks))
        self.assertEqual([c["heading"] for c in chunks], ["章", "章", "章 > 節"])
        self.assertGreaterEqual(len(chunks[0]["text"]), indexer.CHUNK_MIN)
        long_text = "あ" * 2000
        self.assertEqual("".join(c["text"] for c in indexer.chunk_text(long_text)), long_text)

    def test_source_management(self):
        path = self.write("a.md", "本文の内容")
        self.add(path)
        self.assertIsNotNone(self.add(path, "style-anchor", "article", "public")["replaced"])
        sources = self.run_script("indexer.py", "list-sources")["sources"]
        self.assertEqual([(s["role"], s["mode"], s["scope"]) for s in sources],
                         [("style-anchor", "article", "public")])
        self.build()
        self.run_script("indexer.py", "remove-source", "--path", path)
        self.assertEqual(self.run_script("retriever.py", "status")["documents"], 0)
        self.assertTrue(path.exists())

    def test_add_source_defaults(self):
        self.write("a.md", "本文")
        result = self.run_script("indexer.py", "add-source", "--path", self.docs)
        self.assertEqual((result["warnings"], result["next_action"]), ([], "indexer.py build"))
        self.assertNotIn("build", result)
        source = self.run_script("indexer.py", "list-sources")["sources"][0]
        self.assertEqual((source["role"], source["mode"], source["scope"]), ("knowledge", "auto", "private"))

    def test_add_source_with_build(self):
        self.write("a.md", "海洋観測の調査結果。")
        result = self.run_script("indexer.py", "add-source", "--path", self.docs, "--build")
        self.assertEqual((result["build"]["status"], result["build"]["added"]), ("ok", 1))
        self.assertNotIn("next_action", result)
        self.assertEqual(len(self.query("海洋観測")["hits"]), 1)
        self.assertFalse(self.run_script("retriever.py", "status")["needs_build"])

    def test_default_scope_notice(self):
        self.write("申請書/a.md", "本文")
        self.write("confidential_docs/sub/b.md", "本文")
        self.write("calendar/agenda.md", "本文")
        for name in ("申請書", "申請書/a.md", "confidential_docs/sub"):
            path = self.docs / name
            result = self.run_script("indexer.py", "add-source", "--path", path)
            self.assertEqual(self.codes(result["warnings"]), ["DEFAULT_SCOPE_NOTICE"], name)
            self.assertIn("--scope confidential", result["warnings"][0]["message"])
            self.assertEqual(result["source"]["scope"], "private")
            for scope in ("private", "confidential"):
                self.assertEqual(self.add(path, scope=scope)["warnings"], [], (name, scope))
            self.run_script("indexer.py", "remove-source", "--path", path)
        self.assertEqual(self.run_script("indexer.py", "add-source", "--path", self.docs / "calendar")["warnings"], [])

    def test_sensitive_files_inside_generic_folder(self):
        documents = self.docs / "Documents"
        for name in ("blog.md", "2025_申請書.md", "NDA_案件/memo.md", "calendar/agenda.md"):
            self.write(f"Documents/{name}", "新製品の開発計画" if name != "calendar/agenda.md" else "予定表")

        def notices(build_result):
            return [w for w in build_result["warnings"] if w["code"] == "SENSITIVE_FILES_FOUND"]

        expected = sorted([str(documents / "2025_申請書.md"), str(documents / "NDA_案件" / "memo.md")])
        result = self.run_script("indexer.py", "add-source", "--path", documents, "--build")
        self.assertEqual(result["warnings"], [])
        rebuilt = self.build()
        self.assertEqual(rebuilt["unchanged"], 4)
        for build_result in (result["build"], rebuilt):
            (notice,) = notices(build_result)
            self.assertEqual((notice["count"], notice["samples"]), (2, expected))

        # 文体の手本としても登録された文書を、二重に数えない
        self.add(documents / "NDA_案件", "style-anchor", "article", "private")
        self.assertEqual(notices(self.build())[0]["count"], 2)
        self.run_script("indexer.py", "remove-source", "--path", documents / "NDA_案件")

        for name, remaining in (("NDA_案件", 1), ("2025_申請書.md", 0)):
            result = self.run_script("indexer.py", "add-source", "--path", documents / name,
                                     "--scope", "confidential", "--build")
            self.assertEqual(sum(n["count"] for n in notices(result["build"])), remaining)
        hits = self.query("新製品", "--mode", "article")["hits"]
        self.assertEqual([Path(h["path"]).name for h in hits], ["blog.md"])
        self.assertEqual(len(self.query("新製品", "--mode", "article", "--scope", "all")["hits"]), 3)

    def test_sensitive_notice_ignores_registered_file_and_caps_samples(self):
        single = self.write("申請書.md", "本文")
        self.assertEqual(self.run_script("indexer.py", "add-source", "--path", single, "--build")
                         ["build"]["warnings"], [])
        for i in range(7):
            self.write(f"many/決算{i}.md", "本文")
        self.add(self.docs / "many", scope="public")
        (notice,) = self.build()["warnings"]
        self.assertEqual((notice["count"], len(notice["samples"])), (7, 5))

    def test_sensitive_path_words(self):
        for name in ("NDA", "nda_2024", "NDA資料", "my-secret", "機密", "社外秘", "科研費", "補助金", "決算", "見積"):
            self.assertTrue(indexer.SENSITIVE_PATH_RE.search(name), name)
        for name in ("calendar", "agenda", "panda", "secretary", "メモ"):
            self.assertFalse(indexer.SENSITIVE_PATH_RE.search(name), name)

    def test_omitted_scope_does_not_loosen_confidential(self):
        self.write("sub/a.md", "新製品の開発計画")
        self.add(self.docs, scope="confidential")
        for path in (self.docs, self.docs / "sub"):
            result = self.run_script("indexer.py", "add-source", "--path", path, "--build")
            self.assertEqual((result["source"]["scope"], self.codes(result["warnings"])),
                             ("confidential", ["CONFIDENTIAL_KEPT"]))
        self.assertEqual(self.query("新製品", "--mode", "article")["hits"], [])
        self.assertEqual(self.add(self.docs / "sub", scope="private")["source"]["scope"], "private")

    def test_errors_are_json(self):
        self.assertEqual(self.run_script("indexer.py", "build", code=2)["code"], "NO_SOURCES")
        self.assertEqual(self.run_script("indexer.py", "add-source", code=2)["code"], "USAGE")
        self.assertEqual(self.run_script("retriever.py", "query", "--text", "x", code=2)["code"],
                         "NOT_INITIALIZED")


class XlsxTest(EditorTestCase):
    def test_extraction(self):
        path = self.docs / "budget.xlsx"
        make_xlsx(path)
        # シートはブックの並び順。ふりがなは含めず、浮動小数点の保存誤差は戻す
        expected = "# 経費\n費目 | 金額(万円)\n観測装置 | 1250\n\n# 実績\n不良率 | 0.29\n"
        self.assertEqual(common.extract_xlsx(path), expected)
        make_xlsx(path, {"xl/_rels/workbook.xml.rels": None})
        self.assertEqual(common.extract_xlsx(path).split("\n")[0], "# sheet1")

    def test_index_and_number_check(self):
        make_xlsx(self.docs / "budget.xlsx")
        self.add(self.docs)
        self.assertEqual(self.build()["added"], 1)
        hit = self.query("観測装置")["hits"][0]
        self.assertEqual((Path(hit["path"]).name, hit["heading"]), ("budget.xlsx", "経費"))
        result = self.lint("観測装置は1,250万円、別の装置は1,520万円である。係数は0.29である。", "application",
                           "--source", self.docs / "budget.xlsx", code=0)
        self.assertEqual([w["found"] for w in result["warnings"] if w["code"] == "UNVERIFIED_NUMBER"],
                         ["1,520万円"])

    # (numFmtId, formatCode)。formatCode が None のものは組み込み書式
    FORMATS = [(0, None), (9, None), (10, None), (14, None), (31, None), (46, None),
               (164, "0.0%"), (165, 'yyyy"年"m"月"d"日"'), (166, '0.0"%"'), (167, "[h]:mm"),
               (168, '[$¥-411]#,##0;[Red]-[$¥-411]#,##0'), (169, '#,##0"day"'), (170, "[$-411]ge.m.d"),
               (171, "yyyy/m/d h:mm:ss.000"), (172, "General"), (173, "0.00E+00"), (174, r"0.0\%"), (175, "0%;[Red]-0%")]

    def make_formatted(self, rows, workbook_pr="", styles=None) -> Path:
        """rows は、(値, 書式番号) の並びを 1 行とする一覧。"""
        numfmts = "".join(f"<numFmt numFmtId={quoteattr(str(i))} formatCode={quoteattr(code)}/>"
                          for i, code in self.FORMATS if code)
        xfs = "".join(f'<xf numFmtId="{i}"/>' for i, _ in self.FORMATS)
        index = {i: n for n, (i, _) in enumerate(self.FORMATS)}
        cells = "".join("<row>" + "".join(f'<c s="{index[f]}"><v>{v}</v></c>' for v, f in row) + "</row>"
                        for row in rows)
        path = self.docs / "budget.xlsx"
        make_xlsx(path, {
            "xl/workbook.xml": f"<workbook>{workbook_pr}</workbook>", "xl/worksheets/sheet2.xml": None,
            "xl/worksheets/sheet1.xml": f"<worksheet><sheetData>{cells}</sheetData></worksheet>",
            # cellStyleXfs は s 属性の参照先ではない
            "xl/styles.xml": styles or f'<styleSheet><numFmts>{numfmts}</numFmts><cellStyleXfs>'
                                       f'<xf numFmtId="9"/></cellStyleXfs><cellXfs>{xfs}</cellXfs></styleSheet>'})
        return path

    def cells(self, *row, **options):
        return common.extract_xlsx(self.make_formatted([row], **options)).split("\n")[1].split(" | ")

    def test_percent_formats(self):
        self.assertEqual(self.cells((0.185, 9), (0.185, 10), (0.185, 164), (-0.05, 175), (1, 9), (0, 9)),
                         ["18.5%", "18.5%", "18.5%", "-5%", "100%", "0%"])
        self.assertEqual(self.cells(("0.28999999999999998", 164), ("1.4999999999999999E-2", 10), (0.18523, 164)),
                         ["29%", "1.5%", "18.523%"])
        # 引用符やエスケープの中の % は、値を 100 倍しない単なる文字
        self.assertEqual(self.cells((18.5, 166), (18.5, 174), (0.5, 0)), ["18.5", "18.5", "0.5"])

    def test_date_formats(self):
        self.assertEqual(self.cells(*((45748, f) for f in (14, 31, 165, 170, 171)), (45748.75, 14)),
                         ["2025-04-01"] * 6)
        for flag in ("1", "true"):
            self.assertEqual(self.cells((44286, 14), (1, 14), workbook_pr=f'<workbookPr date1904="{flag}"/>'),
                             ["2025-04-01", "1904-01-02"])
        self.assertEqual(self.cells((45748, 14), workbook_pr='<workbookPr date1904="0"/>'), ["2025-04-01"])

    def test_non_dates_stay_numeric(self):
        for format_id in (0, 46, 167, 168, 169, 172, 173):  # 時間幅、通貨、単位つき、標準、指数
            self.assertEqual(self.cells((45748, format_id)), ["45748"], format_id)
        self.assertEqual(self.cells((-5, 14), (0.5, 14), (60, 14), (99999999, 14), ("1E+300", 14))[:4],
                         ["-5", "0.5", "60", "99999999"])

    def test_missing_or_unsafe_styles(self):
        path = self.make_formatted([[(0.185, 9)]], styles="<styleSheet/>")
        self.assertIn("0.185", common.extract_xlsx(path))
        self.make_formatted([[(0.185, 9)]], styles='<!DOCTYPE x [<!ENTITY a "b">]><styleSheet/>')
        with self.assertRaises(common.EditorError) as caught:
            common.extract_xlsx(path)
        self.assertEqual(caught.exception.code, "UNSAFE_XML")

    def test_formatted_cells_as_evidence(self):
        path = self.make_formatted([[(0.185, 164), (45748, 14), (1250, 0)]])
        draft = "2025年4月1日の時点で、比率は18.5%、件数は1,250件である。"
        self.assertEqual(self.lint(draft, "application", "--source", path, code=0)["warnings"], [])
        # 日付のシリアル値は、根拠としても照合対象としても数量に数えない
        wrong = self.lint("費用は45,748円、比率は0.185%である。", "application", "--source", path, code=0)
        self.assertEqual([w["found"] for w in wrong["warnings"]], ["45,748円", "0.185%"])
        facts = self.write("facts.md", "18.5% と 1250")
        checked = self.run_script("linter.py", "check", "--file", path, "--mode", "application", "--source", facts)
        self.assertEqual((checked["metrics"]["numbers"]["checked"], checked["warnings"]), (2, []))

    def test_unsafe_and_broken_files(self):
        path = self.docs / "bad.xlsx"
        dtd = '<!DOCTYPE sst [<!ENTITY x SYSTEM "file:///etc/passwd">]><sst><si><t>&x;</t></si></sst>'
        header = '<?xml version="1.0" encoding="utf-16"?>'
        for name, content in (("xl/sharedStrings.xml", dtd), ("xl/worksheets/sheet2.xml", dtd),
                              ("xl/workbook.xml", dtd), ("xl/sharedStrings.xml", (header + dtd).encode("utf-16"))):
            make_xlsx(path, {name: content})
            with self.assertRaises(common.EditorError) as caught:
                common.extract_xlsx(path)
            self.assertEqual(caught.exception.code, "UNSAFE_XML", name)
        draft = self.write("a.md", "本文である。")
        self.assertEqual(self.run_script("linter.py", "check", "--file", draft, "--mode", "paper",
                                         "--source", path, code=2)["code"], "UNSAFE_XML")
        for broken in ({"xl/sharedStrings.xml": None}, {"xl/workbook.xml": "<workbook"}):
            make_xlsx(path, broken)
            with self.assertRaises(common.EditorError) as caught:
                common.extract_xlsx(path)
            self.assertEqual(caught.exception.code, "BROKEN_XLSX")
        path.write_bytes(b"not a zip")
        self.add(self.docs)
        result = self.build()
        self.assertEqual((result["failed"], result["warnings"][0]["code"]), (1, "BROKEN_XLSX"))
        with mock.patch.object(common, "MAX_FILE_BYTES", 10):
            make_xlsx(path)
            with self.assertRaises(common.EditorError) as caught:
                common.extract_xlsx(path)
            self.assertEqual(caught.exception.code, "TOO_LARGE")


class RetrieverTest(EditorTestCase):
    def test_status_does_not_create_files(self):
        result = self.run_script("retriever.py", "status")
        self.assertFalse(result["initialized"])
        self.assertIn("add-source --path <PATH> --build", result["next_action"])
        self.assertIn("未登録のまま進めてもよい", result["next_action"])
        self.assertIn("質問せずに進める", result["next_action"])
        self.assertFalse(self.home.exists())
        self.add(self.write("a.md", "本文"))
        self.assertTrue(self.run_script("retriever.py", "status")["needs_build"])
        self.build()
        result = self.run_script("retriever.py", "status")
        self.assertTrue(result["initialized"])
        self.assertFalse(result["needs_build"])
        self.assertEqual((result["sources"], result["documents"], result["has_style_anchor"]), (1, 1, False))

    def test_changed_files_are_detected_without_build(self):
        edited = self.write("edited.md", "検品工程の不良率は3.2%であった。")
        moved = self.write("moved.md", "倉庫の移転を検討した。")
        self.add(self.docs)
        self.build()
        status = self.run_script("retriever.py", "status")
        self.assertEqual((status["needs_build"], status["changes"]),
                         (False, {"added": 0, "updated": 0, "removed": 0}))
        self.assertEqual(self.query("不良率")["warnings"], [])

        edited.write_text("検品工程の不良率は1.75%であった。", encoding="utf-8")
        moved.rename(self.root / "moved.md")
        self.write("new.md", "溶接の実績をまとめた。")
        status = self.run_script("retriever.py", "status")
        self.assertEqual((status["needs_build"], status["changes"]),
                         (True, {"added": 1, "updated": 1, "removed": 1}))
        self.assertIn("build", status["next_action"])
        for text, path in (("不良率", edited), ("倉庫", moved)):
            warning = next(w for w in self.query(text)["warnings"] if w["code"] == "INDEX_OUTDATED")
            self.assertEqual(warning["paths"], [str(path)])

        self.build()
        self.assertFalse(self.run_script("retriever.py", "status")["needs_build"])
        result = self.query("不良率")
        self.assertIn("1.75%", result["hits"][0]["excerpt"])
        self.assertEqual(result["warnings"], [])
        self.assertEqual(self.query("倉庫")["hits"], [])
        self.assertEqual(len(self.query("溶接")["hits"]), 1)

    def test_outdated_style_anchor_is_reported(self):
        anchor = self.write("anchor.md", "短く書く。事実を先に置く。")
        self.add(anchor, "style-anchor", "article")
        self.build()
        anchor.write_text("長く書くこともある。順序は問わない。", encoding="utf-8")
        result = self.query("事実", "--mode", "article", "--include-style-anchors")
        self.assertEqual(self.codes(result["warnings"]), ["INDEX_OUTDATED"])

    def test_unreadable_file_does_not_request_build_forever(self):
        self.write("ok.md", "本文である。")
        broken = self.write("broken.docx", "壊れたファイル")
        self.add(self.docs)
        self.assertEqual(self.build()["failed"], 1)
        self.assertFalse(self.run_script("retriever.py", "status")["needs_build"])
        broken.write_bytes(b"still broken, but changed")
        self.assertEqual(self.run_script("retriever.py", "status")["changes"]["added"], 1)

    def test_japanese_ranking(self):
        topics = {
            "churn.md": "# 離職率の改善\n\n若手社員の離職率を 18% から 9% に下げた。面談制度と評価制度を見直した。",
            "solar.md": "# 太陽光発電\n\n発電量の予測モデルを作り、保守費用を下げた。",
            "cancer.md": "# 検診の記録\n\n地域でがん検診の受診率を調べた。",
            "rice.md": "# 稲作日誌\n\n田植えの時期と収穫量を記録した。社員旅行の話も書いた。",
            "speech.md": "# 音声認識\n\n雑音環境で Whisper を評価した。モデルの誤り率を比べた。",
        }
        for name, text in topics.items():
            self.write(name, text)
        self.add(self.docs)
        self.build()
        for text, expected in (("若手社員の離職を減らした施策", "churn.md"), ("発電予測", "solar.md"),
                               ("がん", "cancer.md"), ("収穫量について", "rice.md"),
                               ("whisper 誤り率", "speech.md")):
            hits = self.query(text)["hits"]
            self.assertEqual(Path(hits[0]["path"]).name, expected, text)
            self.assertEqual([h["score"] for h in hits], sorted((h["score"] for h in hits), reverse=True))
        self.assertEqual(self.query("こと ため している")["hits"], [])
        self.assertEqual(len(self.query("制度 モデル 記録", "--top-k", 2)["hits"]), 2)

    def test_confidential_scope(self):
        for scope in common.SCOPES:
            self.write(f"{scope}/memo.md", f"新製品の開発計画 {scope}")
            self.add(self.docs / scope, "knowledge", "application", scope)
        self.build()

        def scopes(*extra):
            return {h["scope"] for h in self.query("新製品 開発計画", *extra)["hits"]}

        self.assertEqual(scopes("--mode", "article"), {"public", "private"})
        self.assertEqual(scopes("--mode", "application"), set(common.SCOPES))
        self.assertEqual(scopes("--mode", "article", "--scope", "all"), set(common.SCOPES))
        self.assertEqual(scopes("--mode", "article", "--scope", "confidential"), {"confidential"})
        self.assertEqual(scopes("--scope", "public"), {"public"})

    def test_scope_change_applies_without_build(self):
        path = self.write("memo.md", "新製品の開発計画")
        self.add(path, scope="public")
        self.build()
        self.add(path, scope="confidential")
        self.assertEqual(self.query("新製品", "--mode", "article")["hits"], [])
        # config.json を直接編集した場合も同じ
        config = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        config["sources"][0]["scope"] = "public"
        (self.home / "config.json").write_text(json.dumps(config), encoding="utf-8")
        self.assertEqual(len(self.query("新製品", "--mode", "article")["hits"]), 1)

    def test_roles_are_separated(self):
        self.write("notes/memo.md", "観測装置の雑なメモである。値は 3.2 だ。")
        anchor = self.write("anchor.md", "観測装置の話を書きます。読みやすい文章です。短く切ります。")
        self.add(self.docs / "notes", "knowledge", "article")
        self.add(anchor, "style-anchor", "article")
        self.build()
        result = self.query("観測装置", "--mode", "article", "--include-style-anchors")
        self.assertEqual([Path(h["path"]).name for h in result["hits"]], ["memo.md"])
        anchors = result["style_anchors"]
        self.assertFalse(anchors["anchor_missing"])
        self.assertEqual([Path(s["path"]).name for s in anchors["samples"]], ["anchor.md"])
        self.assertEqual((anchors["stats"]["desu_masu"], anchors["stats"]["da_dearu"]), (3, 0))
        self.assertNotIn("style_anchors", self.query("観測装置"))

    def test_missing_anchor_falls_back_to_knowledge_stats(self):
        self.add(self.write("memo.md", "装置を調整した。結果は良好である。"), mode="paper")
        self.build()
        anchors = self.query("装置", "--mode", "paper", "--include-style-anchors")["style_anchors"]
        self.assertTrue(anchors["anchor_missing"])
        self.assertEqual((anchors["samples"], anchors["stats_source"]), ([], "knowledge"))
        self.assertEqual(anchors["stats"]["dominant_style"], "da_dearu")

    def test_anchor_inside_knowledge_folder(self):
        self.write("memo.md", "装置のメモ。")
        best = self.write("best.md", "装置を紹介します。")
        self.add(self.docs, "knowledge", "article", "private")
        self.add(best, "style-anchor", "article", "confidential")
        self.build()
        # 両方の役割で使えるが、スコープは厳しい方が適用される
        self.assertEqual(len(self.query("装置", "--mode", "article")["hits"]), 1)
        self.assertEqual(len(self.query("装置", "--mode", "article", "--scope", "all")["hits"]), 2)
        anchors = self.query("装置", "--mode", "article", "--include-style-anchors")["style_anchors"]
        self.assertEqual((anchors["anchor_missing"], anchors["excluded_by_scope"]), (True, 1))


class CharacterCountTest(EditorTestCase):
    def test_four_modes(self):
        text = "# 見出し\n\n**強調** と [リンク](https://example.com)。\n- 項目 A\n"
        # 記号を除くと「見出し」「」「強調 と リンク。」「項目 A」の 4 行。文字 13、空白 3、改行 3
        result = self.lint(text)
        self.assertEqual(result["metrics"]["characters"],
                         {"plain": 13, "with_spaces": 16, "form_lf": 19, "form_crlf": 22})

    def test_markdown_details(self):
        text = ("---\ntitle: 題\n---\n本文`code`\r\n```py\na = 1\n```\n| 列 | 値 |\n|---|---|\n| あ | 5 |\n"
                "snake_case と 2 * 3 * 4")
        self.assertEqual(linter.strip_markdown(common.normalize_newlines(text)),
                         "本文code\na = 1\n列 値\nあ 5\nsnake_case と 2 * 3 * 4")

    def test_txt_counts_symbols(self):
        self.assertEqual(self.lint("- 項目", name="form.txt")["metrics"]["characters"]["form_lf"], 4)

    def test_limits_and_defaults(self):
        text = "一行目である。\n二行目である。"  # 7 + 改行 + 7
        self.assertEqual(self.lint(text, "application", "--max-chars", 15, code=0)["metrics"]["count_mode"],
                         "form_lf")
        result = self.lint(text, "application", "--max-chars", 14, code=1)
        self.assertEqual(result["errors"][0]["code"], "MAX_CHARS_EXCEEDED")
        self.assertEqual((result["status"], result["errors"][0]["excess"]), ("fail", 1))
        self.lint(text, "application", "--max-chars", 15, "--count-mode", "form_crlf", code=1)
        self.assertEqual(self.lint(text, "paper", "--max-chars", 14, code=0)["metrics"]["count_mode"], "plain")

    def test_max_words(self):
        for text, expected in (("I don't like it. It’s a state-of-the-art tool.", 8), ("約1,200件と3.5倍", 2),
                               ("**Bold** [link](https://example.com/a-b) naïve", 3), ("日本語だけ", 0)):
            self.assertEqual(linter.count_words(text), expected, text)
        text = "We don't use a state-of-the-art model."
        result = self.lint(text, "paper", "--max-words", 6, code=0)
        self.assertEqual([result["metrics"][k] for k in ("words", "max_words", "words_remaining")], [6, 6, 0])
        error = self.lint(text, "paper", "--max-words", 5, code=1)["errors"][0]
        self.assertEqual((error["code"], error["words"], error["max_words"], error["excess"]),
                         ("MAX_WORDS_EXCEEDED", 6, 5, 1))
        metrics = self.lint(text, "paper")["metrics"]
        self.assertEqual(metrics["words"], 6)
        self.assertNotIn("max_words", metrics)

    def test_section_limits(self):
        text = """# 申請書

## 目的 <!-- max-chars: 7 -->
目的を述べる。

## 計画

<!--MAX-CHARS:12-->
計画を示す。
### 詳細
体制を示す。

```
## 例 <!-- max-chars: 1 -->
```

## 予算 <!-- max-chars: 5 -->
予算を示す。
"""
        result = self.lint(text, "application", code=1)
        self.assertEqual([(s["heading"], s["line"], s["count"], s["max_chars"], s["remaining"], s["count_mode"])
                          for s in result["metrics"]["sections"]],
                         [("目的", 3, 7, 7, 0, "form_lf"), ("計画", 6, 23, 12, -11, "form_lf"),
                          ("予算", 17, 6, 5, -1, "form_lf")])
        self.assertEqual([(e["code"], e["heading"], e["line"], e["excess"]) for e in result["errors"]],
                         [("SECTION_MAX_CHARS_EXCEEDED", "計画", 6, 11),
                          ("SECTION_MAX_CHARS_EXCEEDED", "予算", 17, 1)])
        self.assertNotIn("SECTION_LIMIT_IGNORED", self.codes(result["warnings"]))
        self.lint(text.replace(": 5 ", ": 6 ").replace(":12-", ":23-"), "application", code=0)

    def test_section_limit_comments_are_not_counted(self):
        plain = "## 目的\n本文である。\n"
        limited = "## 目的\n<!-- max-chars: 10 -->\n本文である。\n"
        for name in ("draft.md", "draft.txt"):
            before, after = (self.lint(t, "application", name=name, code=0)["metrics"] for t in (plain, limited))
            self.assertEqual(before["characters"], after["characters"])
            self.assertEqual(after["sections"][0]["count"], 6)
            self.assertNotIn("sections", before)

    def test_ineffective_section_limits_are_reported(self):
        text = "## 目的\n本文である。\n<!-- max-chars: 1 -->\n\n## 計画 <!-- max-chars: 1,000 -->\n本文である。\n"
        result = self.lint(text, "application", code=0)
        self.assertNotIn("sections", result["metrics"])
        self.assertEqual([w["line"] for w in result["warnings"] if w["code"] == "SECTION_LIMIT_IGNORED"], [3, 5])

    def test_check_can_be_omitted(self):
        path = self.write("a.md", "本文である。")
        self.assertEqual(self.run_script("linter.py", "--file", path, "--mode", "paper")["status"], "pass")


class StyleTest(EditorTestCase):
    def test_structures_do_not_cause_mixing(self):
        text = """---
summary: 要約です。
---
# 高速化しました

## 結果です。

提案手法を評価した。結果は良好である。

```
print("動きます。とても速いです。")
```

~~~
# コメントです。
~~~

> 使いやすいです。とても便利だと思います。

- 高速な処理
- 設定を変更します
1. 手順の確認

| 項目 | 説明 |
|---|---|
| A | 便利です。 |

利用者は「使いやすいです。」と回答した。値は `x です。` と $y$ である。
<!-- 後で直します。 -->
"""
        result = self.lint(text, "paper", code=0)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["metrics"]["style"]["desu_masu"], 0)

    def test_mixing_is_reported_with_line(self):
        text = "提案手法を示す。\n\n結果を\n報告します。\n\n有効である。"
        for mode in ("paper", "application"):
            errors = self.lint(text, mode, code=1)["errors"]
            self.assertEqual([(e["code"], e["line"]) for e in errors], [("STYLE_MIXED", 4)])
        result = self.lint(text, "article", code=0)
        self.assertIn("STYLE_MIXED", self.codes(result["warnings"]))

    def test_expected_style(self):
        polite = "提案します。計画は次のとおりです。"
        self.assertEqual(self.codes(self.lint(polite, "paper", code=1)["errors"]), ["STYLE_UNEXPECTED"])
        self.lint(polite, "application", code=0)
        self.lint(polite, "application", "--style", "da_dearu", code=1)

    def test_sentence_endings(self):
        for sentence, expected in (
                ("増加した。", "da_dearu"), ("と考えられる[1]。", "da_dearu"), ("示す。", "da_dearu"),
                ("少ない。", "da_dearu"), ("便利です（笑）。", "desu_masu"), ("でしょうか？", "desu_masu"),
                ("**重要です。**", "desu_masu"), ("今後の課題。", None), ("両者の違い。", None),
                ("担当はあなた。", None)):
            self.assertEqual(common.classify_ending(sentence), expected, sentence)

    def test_ng_words(self):
        text = "精度はとても高い。\n\n有効だと思う。\n\nでも、課題がある。\n\n赤ちゃんと暮らす多分野の研究である。"
        errors = self.lint(text, "paper", code=1)["errors"]
        self.assertEqual([(e["found"], e["line"]) for e in errors if e["code"] == "NG_WORD"],
                         [("とても", 1), ("でも", 5), ("と思う", 3)])
        self.lint(text, "article", code=0)

    def test_ai_slop_warnings_do_not_fail_build(self):
        article = "本記事では新機能を解説します。単なる道具ではなく、重要な役割を果たします。高速に処理することができます。"
        res = self.lint(article, "article", code=0)
        found = {w["found"] for w in res["warnings"] if w["code"] == "NG_WORD"}
        self.assertGreaterEqual(len(found), 4)
        app = "画期的な仕組みで相乗効果を生み出すことができる。"
        app_res = self.lint(app, "application", code=0)
        app_found = {w["found"] for w in app_res["warnings"] if w["code"] == "NG_WORD"}
        self.assertEqual(app_found, {"画期的", "相乗効果", "ことができる"})
        paper = "革新的な手法であり、多角的な視点で検証することができる。"
        paper_res = self.lint(paper, "paper", code=0)
        paper_found = {w["found"] for w in paper_res["warnings"] if w["code"] == "NG_WORD"}
        self.assertEqual(paper_found, {"革新的", "多角的な視点", "することができる"})


class StyleComparisonTest(EditorTestCase):
    ANCHOR = "# 朝の工場\n\n朝の音をきいています。とてもしずかです。\n"
    DRAFT = ("# 工場設備保全\n\n工場設備保全計画策定業務担当者一同は、設備稼働状況監視体制強化施策を"
             "全社横断的組織体制下で継続実施しています。\n")

    def comparison(self, mode="article", text=None):
        return self.lint(text or self.DRAFT, mode, code=0)["metrics"].get("style_comparison")

    def test_gap_is_reported_as_reference(self):
        anchor = self.write("anchor.md", self.ANCHOR)
        self.write("memo.md", self.DRAFT)
        self.add(self.docs, "knowledge", "article", "private")
        self.build()
        self.assertIsNone(self.comparison())  # knowledge だけでは比較しない
        self.add(anchor, "style-anchor", "article", "public")
        self.build()
        result = self.lint(self.DRAFT, "article", code=0)
        found = result["metrics"]["style_comparison"]
        self.assertEqual(set(found), {"anchor_documents", "draft_avg_sentence_length", "anchor_avg_sentence_length",
                                      "draft_kanji_ratio", "anchor_kanji_ratio", "notes"})
        self.assertEqual((found["anchor_documents"], found["anchor_avg_sentence_length"]), (1, 10.0))
        self.assertEqual(found["anchor_kanji_ratio"], round(2 / 18, 3))
        self.assertGreater(found["draft_kanji_ratio"], 0.7)
        self.assertEqual(len(found["notes"]), 2)
        self.assertIn("長め", found["notes"][0])
        self.assertIn("高め", found["notes"][1])
        self.assertEqual(result["errors"], [])
        self.assertEqual(self.comparison(text=self.ANCHOR)["notes"], [])
        self.assertIsNone(self.comparison("paper", "結果を示す。"))

    def test_confidential_anchor_is_excluded_from_article(self):
        anchor = self.write("anchor.md", self.ANCHOR)
        self.add(anchor, "style-anchor", "article", "confidential")
        self.build()
        self.assertIsNone(self.comparison())
        self.add(anchor, "style-anchor", "application", "confidential")
        self.assertIsNotNone(self.comparison("application"))
        # 索引に反映する前でも、config.json の現在のスコープに従う
        self.add(anchor, "style-anchor", "article", "public")
        self.assertIsNotNone(self.comparison())
        config = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        config["sources"][0]["scope"] = "confidential"
        (self.home / "config.json").write_text(json.dumps(config), encoding="utf-8")
        self.assertIsNone(self.comparison())

    def test_index_is_never_created_or_changed(self):
        self.assertIsNone(self.comparison())
        self.assertFalse(self.home.exists())
        self.home.mkdir()
        self.assertIsNone(self.comparison())
        self.assertEqual(list(self.home.iterdir()), [])
        self.add(self.write("anchor.md", self.ANCHOR), "style-anchor", "article", "public")
        self.build()
        before = {p.name: p.read_bytes() for p in self.home.iterdir()}
        self.assertIsNotNone(self.comparison())
        self.assertEqual({p.name: p.read_bytes() for p in self.home.iterdir()}, before)
        (self.home / "index.sqlite3").write_bytes(b"broken")
        self.assertIsNone(self.comparison())


class VariantTest(EditorTestCase):
    def test_dictionary(self):
        text = "ユーザが設定できる。\n\nユーザビリティとユーザー名。\n\nGithub に置くことが出来る。`ユーザ` は対象外。"
        found = [(w["found"], w["line"]) for w in self.lint(text)["warnings"] if w["code"] == "VARIANT"]
        self.assertEqual(sorted(found), [("Github", 5), ("ユーザ", 1), ("出来る", 5)])

    def test_variation_in_document_without_dictionary(self):
        # paper では長音の辞書を使わないので、文書内の揺れだけで検出される
        text = "ユーザーを募集した。\n\nユーザに説明した。\n\nデコーダーとデコーダを比べた。\n\n取り組みと取組みを整理した。"
        warnings = self.lint(text, "paper")["warnings"]
        self.assertEqual(set(self.codes(warnings)), {"VARIANT_IN_DOCUMENT"})
        forms = [{f["form"] for f in w["forms"]} for w in warnings]
        self.assertIn({"ユーザー", "ユーザ"}, forms)
        self.assertIn({"デコーダー", "デコーダ"}, forms)
        self.assertIn({"取り組", "取組"}, forms)

    def test_unrelated_words_are_not_variants(self):
        text = "ビルでビールを飲む。生物と生き物、高山と高い山、組合と組み合わせ、行うと行った。ユーザーとユーザビリティ。"
        self.assertNotIn("VARIANT_IN_DOCUMENT", self.codes(self.lint(text)["warnings"]))


class NumberTest(EditorTestCase):
    def numbers(self, draft, source, name="facts.md"):
        path = self.write(name, source)
        result = self.lint(draft, "application", "--source", path)
        return [w["found"] for w in result["warnings"] if w["code"] == "UNVERIFIED_NUMBER"]

    def test_transcription_errors(self):
        source = "離職率は 18.5% から 9.2% に低下。売上高は1,200万円、導入先は120社。"
        self.assertEqual(self.numbers("離職率は 18.5% から 9.2% に下がり、売上高は 12,000,000 円、120 社に導入した。",
                                      source), [])
        self.assertEqual(self.numbers("離職率は 18.5% から 2.9% に下がり、売上高は1,300万円、120件に導入した。",
                                      source), ["2.9%", "1,300万円", "120件"])

    def test_numbers_that_are_not_quantities(self):
        draft = """# 1.2 背景

## 3. 方法

2024年度に開始し、2023年4月15日に公開した。令和6年の計画を2025-03-31までに終える。
図1と表 12、Fig. 3.4、第10章、[1]、[12, 13]を参照する。課題は3つある。
1. Python 3.12 と GPT-4 を使う。
2. 10時30分に始める。ISO 9001 に従う。
詳細は https://example.com/12345 に記す。コードは `x = 999` とする。

```
total = 4567
```
"""
        self.assertEqual(self.numbers(draft, "根拠なし"), [])

    def test_tables_ranges_and_units(self):
        source = "項目,金額(万円),件数\nA,350,1200\n"
        self.assertEqual(self.numbers("A は350万円、1,200件である。", source, "facts.csv"), [])
        self.assertEqual(self.numbers("| 項目 | 値 |\n|---|---|\n| A | 351万円 |", source, "facts.csv"), ["351万円"])
        self.assertEqual(self.numbers("効果は10〜20%である。", "効果は 10%〜20% を見込む"), [])
        self.assertEqual(self.numbers("効果は15〜20%である。", "効果は 10%〜20% を見込む"), ["15"])
        self.assertEqual(self.numbers("1億2000万円を発表120件で得た。", "120,000,000円"), ["120件"])
        self.assertEqual(self.numbers("不良率は3.2%である。", "3.2,不良率(%)\n", "facts.csv"), [])
        self.assertEqual(self.numbers("①120件、②45件である。", "120件と45件"), [])
        self.assertEqual(self.numbers("5%増加した。100名が参加した。", "5% 増。参加者 100人"), [])

    def test_missing_source_is_not_a_pass(self):
        draft = self.write("a.md", "本文である。")
        result = self.run_script("linter.py", "check", "--file", draft, "--mode", "paper",
                                 "--source", self.root / "none.md", code=2)
        self.assertEqual(result["code"], "SOURCE_NOT_FOUND")

    def test_confirmation_markers(self):
        result = self.lint("売上は[要確認: 1,500万円か]である。", "application")
        self.assertEqual(result["metrics"]["needs_confirmation"], 1)

    def test_confirmation_markers_in_tables_and_quotes(self):
        text = ("事業の目的を示す。\n\n| 項目 | 値 |\n|---|---|\n| 検品漏れ率 | [要確認: 値] |\n\n"
                "> 引用元は【要確認: 出典】である。\n\n```\n[要確認: コード例]\n```\n")
        result = self.lint(text, "application")
        self.assertEqual(result["metrics"]["needs_confirmation"], 2)
        self.assertEqual([(w["line"], w["found"]) for w in result["warnings"] if w["code"] == "NEEDS_CONFIRMATION"],
                         [(5, "[要確認: 値]"), (7, "【要確認: 出典】")])

    def test_signed_numbers_and_ranges(self):
        self.assertEqual(self.numbers("前月比-5.2%である。", "前月比 +5.2%"), ["-5.2%"])
        self.assertEqual(self.numbers("営業利益は▲1,200万円、−1,200万円、-12,000,000円である。",
                                      "営業利益 -1,200万円"), [])
        self.assertEqual(self.numbers("営業利益は1,200万円である。", "営業利益 -1,200万円"), ["1,200万円"])
        self.assertEqual(self.numbers("改善幅は10-20%と10 - 20%である。", "改善幅は10%〜20%"), [])
        self.assertEqual(self.numbers("温度は-10〜-5%である。", "温度は-10%〜-5%"), [])

    def test_latex_fractions_do_not_concatenate_numbers(self):
        stripped = common.strip_latex(r"\frac{1}{2} と \binom{10}{2}")
        self.assertIn("1/2", stripped)
        self.assertNotIn("12", stripped)
        self.assertNotIn("102", stripped)
        tex = "\\begin{document}\n割合は $\\frac{1}{2}$ であり、達成率は 82.5\\% である。\n\\end{document}\n"
        source = self.write("facts.md", "達成率 82.5%")
        result = self.lint(tex, "paper", "--source", source, name="draft.tex")
        self.assertEqual([w["found"] for w in result["warnings"] if w["code"] == "UNVERIFIED_NUMBER"], [])


class AddRuleTest(EditorTestCase):
    def rule(self, *args, code=0):
        return self.run_script("linter.py", "add-rule", *args, code=code)

    def test_rules_apply_to_next_check(self):
        text = "弊社はお客さまを支援する。\n\n売上高は1,300万円である。"
        self.assertEqual(self.lint(text, "application", code=0)["warnings"], [])
        self.rule("--type", "variant", "--preferred", "お客様", "--variant", "お客さま")
        self.rule("--type", "ng_word", "--word", "弊社", "--suggest", "当社")
        self.rule("--type", "fact", "--label", "売上高", "--value", "1,200万円")
        saved = json.loads((self.home / "custom-rules.json").read_text(encoding="utf-8"))
        self.assertEqual([len(saved[k]) for k in ("variants", "ng_words", "facts")], [1, 1, 1])
        result = self.lint(text, "application", code=1)
        self.assertEqual([(e["code"], e["found"]) for e in result["errors"]], [("NG_WORD", "弊社")])
        self.assertEqual([(w["code"], w["found"]) for w in result["warnings"]],
                         [("VARIANT", "お客さま"), ("UNVERIFIED_NUMBER", "1,300万円")])
        self.assertEqual(result["warnings"][1]["candidates"][0]["text"], "1,200万円")
        # article モードでは --source / --check-facts なしで facts による数値警告ノイズを出さない
        article = self.lint("レスポンスは120msである。", "article", code=0)
        self.assertEqual(article["warnings"], [])
        article_checked = self.lint("売上高は1,300万円である。", "article", "--check-facts", code=0)
        self.assertEqual([(w["code"], w["found"]) for w in article_checked["warnings"]],
                         [("UNVERIFIED_NUMBER", "1,300万円")])

    def test_custom_rule_overrides_default(self):
        self.rule("--type", "variant", "--preferred", "ユーザ", "--variant", "ユーザー")
        warnings = self.lint("ユーザとユーザーガイド。")["warnings"]
        self.assertEqual([w["found"] for w in warnings if w["code"] == "VARIANT"], ["ユーザー"])
        replaced = self.rule("--type", "variant", "--preferred", "ユーザー", "--variant", "ユーザ")["replaced"]
        self.assertEqual(replaced[0]["preferred"], "ユーザ")

    def test_mode_specific_ng_word(self):
        self.rule("--type", "ng_word", "--word", "御社", "--mode", "application")
        self.lint("御社に提案する。", "article", code=0)
        self.lint("御社に提案する。", "application", code=1)

    def test_list_rules(self):
        empty = self.run_script("linter.py", "list-rules")
        self.assertEqual([empty[k] for k in ("status", "variants", "ng_words", "facts")], ["ok", [], [], []])
        self.assertFalse(self.home.exists())
        self.rule("--type", "ng_word", "--word", "弊社")
        self.rule("--type", "fact", "--label", "売上高", "--value", "1,200万円")
        listed = self.run_script("linter.py", "list-rules")
        self.assertEqual([len(listed[k]) for k in ("variants", "ng_words", "facts")], [0, 1, 1])
        self.assertEqual(listed["file"], str(self.home / "custom-rules.json"))
        only = self.run_script("linter.py", "list-rules", "--type", "fact")
        self.assertEqual(set(only), {"status", "file", "facts"})

    def test_remove_rule(self):
        def remove(*args, code=0):
            return self.run_script("linter.py", "remove-rule", *args, code=code)

        def listed(key):
            return self.run_script("linter.py", "list-rules")[key]

        self.assertEqual(remove("--type", "fact", "--label", "x", code=2)["code"], "NOT_FOUND")
        self.assertFalse(self.home.exists())
        self.rule("--type", "variant", "--preferred", "お客様", "--variant", "お客さま", "--variant", "御客様")
        self.rule("--type", "variant", "--preferred", "問い合わせ", "--variant", "問合せ")
        variant = ("--type", "variant", "--preferred", "お客様")
        self.assertEqual(remove(*variant, "--variant", "御客様")["removed"],
                         [{"preferred": "お客様", "variants": ["御客様"]}])
        self.assertEqual(remove(*variant, "--variant", "御客様", code=2)["code"], "NOT_FOUND")
        self.assertEqual(listed("variants")[0], {"preferred": "お客様", "variants": ["お客さま"]})
        remove(*variant, "--variant", "お客さま")  # 空になった項目は残さない
        self.assertEqual([r["preferred"] for r in listed("variants")], ["問い合わせ"])
        remove("--type", "variant", "--preferred", "問い合わせ")
        self.assertEqual(listed("variants"), [])

        for mode in ("application", "paper"):
            self.rule("--type", "ng_word", "--word", "弊社", "--mode", mode)
        self.rule("--type", "ng_word", "--word", "弊社")
        self.rule("--type", "ng_word", "--word", "御社")
        self.assertEqual(len(remove("--type", "ng_word", "--word", "弊社", "--mode", "paper")["removed"]), 1)
        self.assertEqual(len(remove("--type", "ng_word", "--word", "弊社")["removed"]), 2)
        self.assertEqual([r["word"] for r in listed("ng_words")], ["御社"])

        self.rule("--type", "fact", "--label", "売上高", "--value", "1,200万円")
        result = remove("--type", "fact", "--label", "売上高")
        self.assertEqual((result["type"], result["removed"][0]["value"]), ("fact", "1,200万円"))
        self.assertEqual(remove("--type", "fact", code=2)["code"], "USAGE")
        self.lint("弊社の売上は1,300万円である。", "application", code=0)

    def test_invalid_input_keeps_existing_file(self):
        self.rule("--type", "ng_word", code=2)
        self.rule("--type", "fact", "--label", "x", "--value", "多い", code=2)
        self.assertFalse((self.home / "custom-rules.json").exists())
        self.home.mkdir()
        (self.home / "custom-rules.json").write_text("{壊れた", encoding="utf-8")
        self.assertEqual(self.rule("--type", "ng_word", "--word", "x", code=2)["code"], "BROKEN_JSON")
        self.assertEqual((self.home / "custom-rules.json").read_text(encoding="utf-8"), "{壊れた")


class StaticTest(unittest.TestCase):
    def test_only_offline_standard_library(self):
        forbidden = {"urllib", "http", "socket", "requests", "ssl", "ftplib", "smtplib", "asyncio", "httpx",
                     "aiohttp", "socketserver", "xmlrpc", "webbrowser", "telnetlib", "poplib", "imaplib",
                     "subprocess", "multiprocessing"}
        local = {"common", "indexer", "retriever", "linter"}
        scripts = sorted(SCRIPTS.glob("*.py"))
        self.assertEqual({p.stem for p in scripts}, local)
        for path in scripts:
            names = set()
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    names |= {alias.name.split(".")[0] for alias in node.names}
                elif isinstance(node, ast.ImportFrom):
                    names.add((node.module or "").split(".")[0])
                elif isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) \
                        in ("import_module", "__import__", "exec", "eval"):
                    self.assertEqual([a.value for a in node.args], ["pypdf"], path.name)
            self.assertFalse(names & forbidden, path.name)
            self.assertLessEqual(names - local, set(sys.stdlib_module_names), path.name)

    def test_skill_layout(self):
        text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\nname: personal-editor\ndescription: "))
        self.assertLessEqual(len(text.split("\n")[2]), 1024)
        self.assertIn("過去文書について尋ねず、すぐ Step 1 へ進む", text)
        self.assertIn("毎回 `indexer.py build` を実行する", text)
        for mode in common.MODES:
            self.assertTrue((SKILL_DIR / "references" / f"mode-{mode}.md").is_file())
        for name in ("README.md", "CHANGELOG.md"):
            self.assertFalse((SKILL_DIR / name).exists())


if __name__ == "__main__":
    unittest.main()

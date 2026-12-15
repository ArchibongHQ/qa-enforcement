"""Reviewer edge tests for the QA Enforcement writing check.

Spec under review:
- scan_writing(root, patterns=None, paths=None, exclude=None) returns a list
  of dicts with file, line and pattern keys.
- Prose extensions .md .markdown .mdx .txt .rst .html .htm plus extensionless
  README / CHANGELOG / CONTRIBUTING / LICENSE are scanned; code files exempt.
- Markdown fenced code blocks and inline code exempt; HTML pre/code/script/
  style exempt; paths under fixtures/ or testdata/ exempt; test files exempt.
- Configurable regex patterns.
- CLI writing-scan exits 1 printing file:line on violation, 0 when clean.
- build_qa_report(..., writing=N) verdict is DO NOT SHIP when N > 0.
- build_test_plan mentions writing-scan.

The banned character is referenced only as chr(0x2014) in this file.
CLI assumption, following the existing subcommands in qa_enforcement.py:
writing-scan takes --root <dir>.
"""

import os, pathlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import qa_enforcement as qa  # noqa: E402

EM = chr(0x2014)
QA_PY = str(pathlib.Path(__file__).resolve().parent.parent / "qa_enforcement.py")


class WritingReviewerBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def scan(self, **kw):
        return qa.scan_writing(str(self.root), **kw)

    def files_lines(self, findings):
        return sorted((str(f["file"]), int(f["line"])) for f in findings)

    def assertFindingShape(self, findings):
        for f in findings:
            self.assertIsInstance(f, dict)
            for key in ("file", "line", "pattern"):
                self.assertIn(key, f)
            self.assertIsInstance(int(f["line"]), int)
            self.assertGreaterEqual(int(f["line"]), 1)


class TestScanWritingEdges(WritingReviewerBase):
    def test_nested_dirs_and_line_numbers_correct(self):
        self.write("docs/deep/deeper/guide.md",
                   "clean one\nclean two\nbad " + EM + " here\nclean\n"
                   "also bad " + EM + " again\n")
        self.write("top.md", "fine\n")
        findings = self.scan()
        self.assertFindingShape(findings)
        self.assertEqual([line for _, line in self.files_lines(findings)], [3, 5])
        self.assertTrue(all("guide.md" in name for name, _ in self.files_lines(findings)))

    def test_all_prose_extensions_and_extensionless_names(self):
        names = ["a.md", "b.markdown", "c.mdx", "d.txt", "e.rst",
                 "f.html", "g.htm", "README", "CHANGELOG",
                 "CONTRIBUTING", "LICENSE", "docs/README"]
        for name in names:
            body = ("<p>bad " + EM + "</p>\n") if name.endswith((".html", ".htm")) \
                else ("bad " + EM + " text\n")
            self.write(name, body)
        findings = self.scan()
        found = {Path(name).name for name, _ in self.files_lines(findings)}
        self.assertEqual(found, {Path(n).name for n in names})
        self.assertEqual(len(findings), len(names))

    def test_cover_letter_txt_and_template_md_are_scanned(self):
        self.write("cover-letter.txt", "Dear team " + EM + " I apply.\n")
        self.write("templates/welcome.md", "Hello " + EM + " welcome.\n")
        findings = self.scan()
        names = {Path(n).name for n, _ in self.files_lines(findings)}
        self.assertEqual(names, {"cover-letter.txt", "welcome.md"})

    def test_code_files_and_code_string_literals_allowed(self):
        self.write("app.py", 'MSG = "bad ' + EM + ' in a string"\n')
        self.write("app.js", 'const s = "bad ' + EM + '";\n')
        self.write("style.css", "/* bad " + EM + " */\n")
        self.write("data.json", '{"note": "bad ' + EM + '"}\n')
        self.write("run.sh", 'echo "bad ' + EM + '"\n')
        self.assertEqual(self.scan(), [])

    def test_markdown_fenced_and_inline_code_exempt_prose_after_flagged(self):
        self.write("doc.md",
                   "Intro `code " + EM + " inline` is fine.\n"
                   "```python\n"
                   'x = "fenced ' + EM + '"\n'
                   "```\n"
                   "~~~\n"
                   "tilde fenced " + EM + "\n"
                   "~~~\n"
                   "Real prose " + EM + " flagged.\n")
        findings = self.scan()
        self.assertEqual([line for _, line in self.files_lines(findings)], [8])

    def test_markdown_unclosed_fence_does_not_crash_or_flag_code(self):
        self.write("doc.md", "Clean intro.\n```\ncode " + EM + " to end of file\n")
        findings = self.scan()
        self.assertIsInstance(findings, list)
        self.assertEqual(findings, [])

    def test_html_copy_flagged_script_style_pre_code_exempt(self):
        self.write("page.html",
                   "<html><head><style>.x::after{content:'" + EM + "'}</style>\n"
                   "<script>var s = 'bad " + EM + "';</script></head>\n"
                   "<body><p>Visible copy " + EM + " flagged</p>\n"
                   "<pre>pre " + EM + " exempt</pre>\n"
                   "<code>code " + EM + " exempt</code>\n"
                   "<script>\nvar t = 'multi " + EM + "';\n</script>\n"
                   "<p>Second copy " + EM + " flagged</p></body></html>\n")
        findings = self.scan()
        self.assertEqual([line for _, line in self.files_lines(findings)], [3, 9])

    def test_fixtures_and_testdata_and_test_files_exempt(self):
        self.write("fixtures/sample.md", "bad " + EM + "\n")
        self.write("tests/fixtures/nested.md", "bad " + EM + "\n")
        self.write("testdata/sample.txt", "bad " + EM + "\n")
        self.write("a/testdata/deep/page.html", "<p>bad " + EM + "</p>\n")
        self.write("test_notes.md", "bad " + EM + "\n")
        self.write("notes_test.txt", "bad " + EM + "\n")
        self.write("real.md", "bad " + EM + "\n")
        findings = self.scan()
        names = [Path(n).name for n, _ in self.files_lines(findings)]
        self.assertEqual(names, ["real.md"])

    def test_symlink_escaping_root_is_not_followed(self):
        outside = Path(tempfile.mkdtemp())
        try:
            secret = outside / "outside.md"
            secret.write_text("outside bad " + EM + "\n", encoding="utf-8")
            try:
                (self.root / "linked.md").symlink_to(secret)
                (self.root / "linked-dir").symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            self.write("inside.md", "clean\n")
            findings = self.scan()
            self.assertEqual(findings, [])
        finally:
            for child in outside.iterdir():
                child.unlink()
            outside.rmdir()

    def test_binary_and_invalid_utf8_prose_file_does_not_crash(self):
        p = self.root / "binary.md"
        p.write_bytes(b"\x00\xff\xfe\x80 binary \x81\x82 no text\n" * 4)
        self.write("good.md", "bad " + EM + " still found\n")
        findings = self.scan()  # must not raise
        self.assertIsInstance(findings, list)
        names = {Path(n).name for n, _ in self.files_lines(findings)}
        self.assertIn("good.md", names)

    def test_unreadable_or_directory_named_like_prose_does_not_crash(self):
        (self.root / "folder.md").mkdir()
        p = self.write("locked.md", "bad " + EM + "\n")
        p.chmod(0)
        try:
            findings = self.scan()  # root may still read it; either way no crash
            self.assertIsInstance(findings, list)
        finally:
            p.chmod(0o644)

    def test_custom_pattern_config(self):
        self.write("doc.md", "This has TODO marker.\nClean line.\nFIXME later.\n")
        findings = self.scan(patterns=[r"\bTODO\b"])
        self.assertEqual([line for _, line in self.files_lines(findings)], [1])
        self.assertFindingShape(findings)
        self.assertIn("TODO", str(findings[0]["pattern"]))

    def test_multiple_patterns_each_reported_with_pattern_key(self):
        self.write("doc.md",
                   "bad " + EM + " dash\n"
                   "a TODO here\n"
                   "both " + EM + " and TODO on one line\n")
        findings = self.scan(patterns=[EM, r"\bTODO\b"])
        self.assertFindingShape(findings)
        lines = sorted(line for _, line in self.files_lines(findings))
        self.assertIn(1, lines)
        self.assertIn(2, lines)
        self.assertIn(3, lines)
        patterns_seen = {str(f["pattern"]) for f in findings}
        self.assertGreaterEqual(len(patterns_seen), 2)

    def test_paths_argument_restricts_scan(self):
        keep = self.write("keep.md", "bad " + EM + "\n")
        self.write("skip.md", "bad " + EM + "\n")
        findings = self.scan(paths=[str(keep)])
        names = [Path(n).name for n, _ in self.files_lines(findings)]
        self.assertEqual(names, ["keep.md"])

    def test_exclude_argument_skips_named_path(self):
        self.write("drafts/notes.md", "bad " + EM + "\n")
        self.write("final.md", "bad " + EM + "\n")
        findings = self.scan(exclude=["drafts"])
        names = [Path(n).name for n, _ in self.files_lines(findings)]
        self.assertEqual(names, ["final.md"])

    def test_clean_tree_and_empty_tree_return_no_findings(self):
        self.assertEqual(self.scan(), [])
        self.write("clean.md", "Plain hyphen - only.\nNo banned marks.\n")
        self.write("README", "Clean readme.\n")
        self.assertEqual(self.scan(), [])

    def test_crlf_no_trailing_newline_and_start_of_line(self):
        p = self.root / "crlf.txt"
        p.write_bytes(("clean\r\n" + EM + " at line start\r\nlast " + EM).encode("utf-8"))
        findings = self.scan()
        self.assertEqual([line for _, line in self.files_lines(findings)], [2, 3])

    def test_hidden_git_dir_not_scanned(self):
        self.write(".git/notes.md", "bad " + EM + "\n")
        self.write("visible.md", "clean\n")
        self.assertEqual(self.scan(), [])


class TestWritingCliAndReport(WritingReviewerBase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, QA_PY, *args],
            capture_output=True, text=True, timeout=60)

    def test_cli_writing_scan_violation_exits_1_with_file_line(self):
        self.write("docs/page.md", "clean\nbad " + EM + " here\n")
        proc = self.run_cli("writing-scan", "--root", str(self.root))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        out = proc.stdout + proc.stderr
        self.assertIn("page.md", out)
        self.assertRegex(out, r"page\.md[:\s]+2\b")

    def test_cli_writing_scan_clean_exits_0(self):
        self.write("docs/page.md", "all clean - plain hyphen\n")
        self.write("app.py", 'S = "code ' + EM + ' exempt"\n')
        proc = self.run_cli("writing-scan", "--root", str(self.root))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_build_qa_report_writing_positive_is_do_not_ship(self):
        text = qa.build_qa_report(suite={"passed": 10, "failed": 0},
                                  triage=[], gate="ok", drift="ok",
                                  writing=3)
        self.assertIn("DO NOT SHIP", text)

    def test_build_qa_report_writing_zero_keeps_ship(self):
        text = qa.build_qa_report(suite={"passed": 10, "failed": 0},
                                  triage=[], gate="ok", drift="ok",
                                  writing=0)
        self.assertIn("SHIP", text)
        self.assertNotIn("DO NOT SHIP", text)

    def test_build_test_plan_mentions_writing_scan(self):
        plan = qa.build_test_plan(["docs/guide.md"])
        self.assertIn("writing-scan", plan)


if __name__ == "__main__":
    unittest.main(verbosity=2)

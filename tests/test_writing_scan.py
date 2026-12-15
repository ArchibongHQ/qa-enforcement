import sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import qa_enforcement as qa

EM = chr(0x2014)  # banned character, named only by code point in tests
EN = chr(0x2013)  # en dash, also banned in prose


def tree(files):
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return tmp, root


class WritingScanTest(unittest.TestCase):
    def test_prose_violation_found_with_file_and_line(self):
        tmp, root = tree({"README.md": f"Clean line.\nBad {EM} line.\n"})
        with tmp:
            findings = qa.scan_writing(root)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["file"], "README.md")
        self.assertEqual(findings[0]["line"], 2)

    def test_code_file_exempt(self):
        tmp, root = tree({"src/app.py": f'x = "a {EM} b"\n',
                          "README.md": "Clean.\n"})
        with tmp:
            self.assertEqual(qa.scan_writing(root), [])

    def test_markdown_code_block_and_inline_code_exempt(self):
        text = f"Clean prose.\n\n```\ncode {EM} here\n```\n\nInline `x {EM} y` ok.\n"
        tmp, root = tree({"docs/guide.md": text})
        with tmp:
            self.assertEqual(qa.scan_writing(root), [])

    def test_html_copy_scanned_script_and_pre_exempt(self):
        html = (f"<p>Bad {EM} copy</p>\n<script>var s = '{EM}';</script>\n"
                f"<pre>{EM}</pre>\n")
        tmp, root = tree({"index.html": html})
        with tmp:
            findings = qa.scan_writing(root)
        self.assertEqual([f["line"] for f in findings], [1])

    def test_cover_letter_text_scanned(self):
        tmp, root = tree({"letters/cover.txt": f"Dear team {EM} hello.\n"})
        with tmp:
            self.assertEqual(len(qa.scan_writing(root)), 1)

    def test_fixtures_and_test_files_exempt(self):
        tmp, root = tree({"tests/fixtures/bad.md": f"seed {EM}\n",
                          "tests/test_gate.py": f'EM = "{EM}"\n',
                          "README.md": "Clean.\n"})
        with tmp:
            self.assertEqual(qa.scan_writing(root), [])

    def test_configurable_patterns(self):
        tmp, root = tree({"README.md": "Has BADWORD in prose.\n"})
        with tmp:
            self.assertEqual(qa.scan_writing(root), [])
            findings = qa.scan_writing(root, patterns=[r"BADWORD"])
        self.assertEqual(len(findings), 1)

    def test_extensionless_prose_scanned(self):
        tmp, root = tree({"CHANGELOG": f"v1 {EM} first\n"})
        with tmp:
            self.assertEqual(len(qa.scan_writing(root)), 1)

    def test_report_blocks_ship_on_writing(self):
        report = qa.build_qa_report(suite={"passed": 5, "failed": 0},
                                    writing=2)
        self.assertIn("DO NOT SHIP", report)
        self.assertIn("Writing", report)

    def test_en_dash_in_prose_found(self):
        # Regression: chr(8211) slipped through when only chr(8212)
        # was banned. A shell grep with a unicode escape also gave a
        # false zero on real files, so this test writes the actual
        # character to disk and requires the scan to fail on it.
        tmp, root = tree({"README.md": f"Range 22:00 {EN} 07:00.\n"})
        with tmp:
            findings = qa.scan_writing(root)
        self.assertEqual(len(findings), 1)

    def test_real_em_dash_character_fails_and_clean_passes(self):
        tmp, root = tree({"README.md": f"Bad {EM} line.\n"})
        with tmp:
            self.assertEqual(len(qa.scan_writing(root)), 1)
        tmp, root = tree({"README.md": "Clean line, plain words.\n"})
        with tmp:
            self.assertEqual(qa.scan_writing(root), [])

    def test_cli_exit_codes(self):
        import argparse, contextlib, io
        tmp, root = tree({"README.md": f"Bad {EM} line.\n"})
        with tmp, contextlib.redirect_stdout(io.StringIO()):
            code = qa.cmd_writing_scan(
                argparse.Namespace(root=str(root), paths=None))
        self.assertEqual(code, 1)
        tmp, root = tree({"README.md": "Clean.\n"})
        with tmp, contextlib.redirect_stdout(io.StringIO()):
            code = qa.cmd_writing_scan(
                argparse.Namespace(root=str(root), paths=None))
        self.assertEqual(code, 0)

    def test_plan_mentions_writing_scan(self):
        plan = qa.build_test_plan(["README.md"])
        self.assertIn("writing-scan", plan)


if __name__ == "__main__":
    unittest.main()

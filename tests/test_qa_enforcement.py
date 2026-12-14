import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import qa_enforcement as qa


def write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


class InitTests(unittest.TestCase):
    def test_init_creates_all_files(self):
        with tempfile.TemporaryDirectory() as d:
            summary = qa.scaffold(d)
            for rel in [
                "qa.toml",
                ".github/workflows/qa.yml",
                ".github/workflows/qa-nightly.yml",
                ".github/pull_request_template.md",
                ".pre-commit-config.yaml",
                "AGENT-QA.md",
                ".qa/qa_enforcement.py",
            ]:
                self.assertTrue((Path(d) / rel).is_file(), rel)
            # 6 scaffold files + the tool + its 6 templates under .qa/
            self.assertEqual(len(summary["created"]), 13)

    def test_init_is_idempotent_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as d:
            qa.scaffold(d)
            write(d, "qa.toml", "# my edits\n")
            summary = qa.scaffold(d)
            self.assertEqual((Path(d) / "qa.toml").read_text(), "# my edits\n")
            self.assertIn("qa.toml", summary["skipped"])
            self.assertEqual(summary["created"], [])

    def test_init_force_overwrites(self):
        with tempfile.TemporaryDirectory() as d:
            qa.scaffold(d)
            write(d, "qa.toml", "# my edits\n")
            summary = qa.scaffold(d, force=True)
            self.assertIn("qa.toml", summary["updated"])
            self.assertIn("[test]", (Path(d) / "qa.toml").read_text())

    def test_templates_carry_methodology(self):
        with tempfile.TemporaryDirectory() as d:
            qa.scaffold(d)
            pr = (Path(d) / ".github/pull_request_template.md").read_text()
            self.assertIn("Test-change-reason:", pr)
            self.assertIn("failing test first", pr.lower())
            yml = (Path(d) / ".github/workflows/qa.yml").read_text()
            self.assertIn("push:", yml)
            self.assertIn("pull_request:", yml)
            self.assertIn("flag-mode", yml)
            nightly = (Path(d) / ".github/workflows/qa-nightly.yml").read_text()
            self.assertIn("schedule:", nightly)
            self.assertIn("cron:", nightly)

    def test_cli_init_and_adopt_alias(self):
        with tempfile.TemporaryDirectory() as d:
            target = str(Path(d) / "repo")
            self.assertEqual(qa.main(["init", target]), 0)
            self.assertEqual(qa.main(["adopt", target]), 0)


class MergeGateTests(unittest.TestCase):
    HEAD = "abc123"

    def check(self, name="qa (off)", conclusion="success", status="completed", sha=None):
        return {"name": name, "status": status, "conclusion": conclusion,
                "head_sha": sha or self.HEAD}

    def test_accepts_all_green_on_head(self):
        ok, reasons = qa.evaluate_merge_gate(
            [self.check(), self.check("qa (on)")], self.HEAD)
        self.assertTrue(ok)
        self.assertEqual(reasons, [])

    def test_refuses_failed_check(self):
        ok, reasons = qa.evaluate_merge_gate(
            [self.check(conclusion="failure")], self.HEAD)
        self.assertFalse(ok)
        self.assertTrue(any("failure" in r for r in reasons))

    def test_refuses_pending_check(self):
        ok, _ = qa.evaluate_merge_gate(
            [self.check(status="in_progress", conclusion=None)], self.HEAD)
        self.assertFalse(ok)

    def test_refuses_stale_head_sha(self):
        ok, reasons = qa.evaluate_merge_gate(
            [self.check(sha="old999")], self.HEAD)
        self.assertFalse(ok)
        self.assertTrue(any("stale" in r or "head" in r for r in reasons))

    def test_refuses_no_checks(self):
        ok, _ = qa.evaluate_merge_gate([], self.HEAD)
        self.assertFalse(ok)

    def test_cli_local_mode(self):
        with tempfile.TemporaryDirectory() as d:
            f = write(d, "checks.json", json.dumps([self.check()]))
            self.assertEqual(qa.main(
                ["merge-gate", "--checks-file", str(f), "--head", self.HEAD]), 0)
            f.write_text(json.dumps([self.check(conclusion="failure")]))
            self.assertEqual(qa.main(
                ["merge-gate", "--checks-file", str(f), "--head", self.HEAD]), 1)


class DriftTests(unittest.TestCase):
    def _trees(self, d):
        live, repo = Path(d) / "live", Path(d) / "repo"
        for base in (live, repo):
            write(base, "src/app.py", "x = 1\n")
            write(base, "src/util.py", "y = 2\n")
        return live, repo

    def test_no_drift(self):
        with tempfile.TemporaryDirectory() as d:
            live, repo = self._trees(d)
            report = qa.compare_trees(live, repo, ["src"])
            self.assertEqual(report, {"differing": [], "missing": [], "extra": []})

    def test_differing_missing_extra(self):
        with tempfile.TemporaryDirectory() as d:
            live, repo = self._trees(d)
            write(live, "src/app.py", "x = 99\n")
            (live / "src/util.py").unlink()
            write(live, "src/extra.py", "z = 3\n")
            report = qa.compare_trees(live, repo, ["src"])
            self.assertEqual(report["differing"], ["src/app.py"])
            self.assertEqual(report["missing"], ["src/util.py"])
            self.assertEqual(report["extra"], ["src/extra.py"])

    def test_cli_drift_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            live, repo = self._trees(d)
            write(repo, "qa.toml", '[drift]\npaths = ["src"]\n')
            args = ["drift", "--live", str(live), "--repo", str(repo)]
            self.assertEqual(qa.main(args), 0)
            write(live, "src/app.py", "changed\n")
            self.assertEqual(qa.main(args), 1)


class TestMapTests(unittest.TestCase):
    def _project(self, d):
        write(d, "calc.py", "def add(a, b):\n    return a + b\n")
        write(d, "textutil.py", "def shout(s):\n    return s.upper()\n")
        write(d, "tests/test_calc.py",
              "import calc\n\ndef test_add():\n    assert calc.add(1, 2) == 3\n")
        # filename-convention only: no import of textutil
        write(d, "tests/test_textutil.py", "def test_shout():\n    assert True\n")

    def test_map_by_import_and_filename(self):
        with tempfile.TemporaryDirectory() as d:
            self._project(d)
            m = qa.build_test_map(d)
            self.assertEqual(m["modules"]["calc.py"], ["tests/test_calc.py"])
            self.assertEqual(m["modules"]["textutil.py"], ["tests/test_textutil.py"])
            self.assertEqual(m["tests"]["tests/test_calc.py"], ["calc.py"])

    def test_affected_selects_mapped_tests(self):
        with tempfile.TemporaryDirectory() as d:
            self._project(d)
            m = qa.build_test_map(d)
            self.assertEqual(qa.affected_tests(m, ["calc.py"]),
                             ["tests/test_calc.py"])
            self.assertEqual(qa.affected_tests(m, ["tests/test_calc.py"]),
                             ["tests/test_calc.py"])

    def test_affected_unmapped_source_falls_back_to_all(self):
        with tempfile.TemporaryDirectory() as d:
            self._project(d)
            m = qa.build_test_map(d)
            self.assertEqual(qa.affected_tests(m, ["unknown.py"]),
                             ["tests/test_calc.py", "tests/test_textutil.py"])

    def test_cli_test_map_writes_json(self):
        with tempfile.TemporaryDirectory() as d:
            self._project(d)
            self.assertEqual(qa.main(["test-map", "--root", d]), 0)
            data = json.loads((Path(d) / "qa-test-map.json").read_text())
            self.assertIn("calc.py", data["modules"])
            self.assertEqual(qa.main(
                ["affected", "--root", d, "--changed", "calc.py"]), 0)


class WeakenScanTests(unittest.TestCase):
    def diff(self, body, path="tests/test_calc.py"):
        return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
                f"@@ -1,3 +1,3 @@\n{body}")

    def kinds(self, text):
        return {f["kind"] for f in qa.scan_diff(text)}

    def test_clean_diff_has_no_findings(self):
        text = self.diff("+def test_new():\n+    assert add(1, 2) == 3\n")
        self.assertEqual(qa.scan_diff(text), [])

    def test_deleted_test_file(self):
        text = ("diff --git a/tests/test_old.py b/tests/test_old.py\n"
                "deleted file mode 100644\n--- a/tests/test_old.py\n+++ /dev/null\n"
                "-def test_old():\n-    assert True\n")
        self.assertIn("deleted-test-file", self.kinds(text))

    def test_removed_test_function(self):
        text = self.diff("-def test_add():\n-    assert add(1, 2) == 3\n")
        self.assertIn("removed-test", self.kinds(text))

    def test_removed_assertion(self):
        text = self.diff(" def test_add():\n-    self.assertEqual(add(1, 2), 3)\n")
        self.assertIn("removed-assertion", self.kinds(text))

    def test_loosened_assertion(self):
        text = self.diff("-    self.assertEqual(add(1, 2), 3)\n"
                         "+    self.assertTrue(add(1, 2))\n")
        self.assertIn("loosened-assertion", self.kinds(text))

    def test_added_skip_marker(self):
        text = self.diff("+@unittest.skip('later')\n def test_add():\n")
        self.assertIn("added-skip", self.kinds(text))
        text = self.diff("+@pytest.mark.xfail\n def test_add():\n")
        self.assertIn("added-skip", self.kinds(text))

    def test_cli_fails_without_reason_passes_with(self):
        with tempfile.TemporaryDirectory() as d:
            f = write(d, "change.diff", self.diff("-def test_add():\n"))
            self.assertEqual(qa.main(["weaken-scan", "--diff-file", str(f)]), 1)
            self.assertEqual(qa.main([
                "weaken-scan", "--diff-file", str(f),
                "--message", "Test-change-reason: covered by test_add_v2"]), 0)
            # empty reason does not count
            self.assertEqual(qa.main([
                "weaken-scan", "--diff-file", str(f),
                "--message", "Test-change-reason:"]), 1)


class CheckTests(unittest.TestCase):
    def test_check_runs_both_flag_settings(self):
        with tempfile.TemporaryDirectory() as d:
            script = write(d, "record.py",
                           "import os\n"
                           "open('flags.log', 'a').write("
                           "os.environ.get('QA_FLAG_NEW_UI', '?') + '\\n')\n")
            write(d, "qa.toml",
                  f'[test]\ncommand = ["{sys.executable}", "{script}"]\n'
                  '[flags]\nnames = ["new_ui"]\n')
            self.assertEqual(qa.main(["check", "--root", d]), 0)
            self.assertEqual((Path(d) / "flags.log").read_text().split(),
                             ["false", "true"])

    def test_check_without_flags_runs_once(self):
        with tempfile.TemporaryDirectory() as d:
            script = write(d, "record.py",
                           "open('runs.log', 'a').write('run\\n')\n")
            write(d, "qa.toml",
                  f'[test]\ncommand = ["{sys.executable}", "{script}"]\n')
            self.assertEqual(qa.main(["check", "--root", d]), 0)
            self.assertEqual((Path(d) / "runs.log").read_text().split(), ["run"])

    def test_check_reports_failure(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "qa.toml",
                  f'[test]\ncommand = ["{sys.executable}", "-c", "raise SystemExit(3)"]\n')
            self.assertEqual(qa.main(["check", "--root", d]), 1)

    def test_config_defaults(self):
        cfg = qa.load_config(None)
        self.assertIn("command", cfg["test"])
        self.assertEqual(cfg["flags"]["names"], [])


if __name__ == "__main__":
    unittest.main()

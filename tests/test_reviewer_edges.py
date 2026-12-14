"""Reviewer edge-case tests, written independently of the implementation.

Several tests encode behaviour the README / AGENT-QA.md promise (merge only
on green checks on the exact head commit; never weaken tests quietly) that
the current code does not deliver. Those tests fail on purpose until the
underlying bug is fixed; each is marked BUG in its docstring.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import qa_enforcement as qa


def write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def diff(body, path="tests/test_calc.py"):
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -1,3 +1,3 @@\n{body}")


class MergeGateEdgeTests(unittest.TestCase):
    HEAD = "abc123"

    def check(self, **kw):
        base = {"name": "qa", "status": "completed",
                "conclusion": "success", "head_sha": self.HEAD}
        base.update(kw)
        return base

    def test_gate_refuses_nonpassing_conclusions_and_pending_context(self):
        for conclusion in ("failure", "cancelled", "timed_out",
                           "action_required", "stale", "startup_failure"):
            with self.subTest(conclusion=conclusion):
                ok, _ = qa.evaluate_merge_gate(
                    [self.check(conclusion=conclusion)], self.HEAD)
                self.assertFalse(ok)
        # Status-context shape (state instead of status/conclusion).
        ok, _ = qa.evaluate_merge_gate(
            [{"context": "ci", "state": "pending", "head_sha": self.HEAD}],
            self.HEAD)
        self.assertFalse(ok)
        # One green + one stale is still a refusal.
        ok, _ = qa.evaluate_merge_gate(
            [self.check(), self.check(name="old", head_sha="old999")],
            self.HEAD)
        self.assertFalse(ok)

    def test_gate_refuses_check_without_head_sha(self):
        """BUG: a statusCheckRollup-style check carries no head_sha, so the
        stale-commit check is silently skipped and a green result from any
        commit merges. 'Exact head commit' must fail closed."""
        ok, reasons = qa.evaluate_merge_gate(
            [{"name": "qa", "status": "COMPLETED", "conclusion": "SUCCESS"}],
            "some-other-commit")
        self.assertFalse(ok, f"check with no head_sha passed: {reasons}")

    def test_gate_refuses_when_no_check_actually_ran(self):
        """BUG: 'skipped' counts as passing, so a PR whose only check was
        skipped (path filter, job condition) merges with nothing run."""
        ok, _ = qa.evaluate_merge_gate(
            [self.check(conclusion="skipped")], self.HEAD)
        self.assertFalse(ok)

    def test_merge_execute_pins_the_gated_head_commit(self):
        """BUG: --execute merges without --match-head-commit, so a commit
        pushed between the gate check and the merge is merged untested."""
        calls = []

        def fake_gh(*argv):
            calls.append(argv)
            if argv[:2] == ("pr", "view"):
                return json.dumps({"headRefOid": self.HEAD})
            if argv[0] == "api":
                return json.dumps({"check_runs": [self.check()]})
            return ""

        with mock.patch.object(qa, "_gh", fake_gh):
            rc = qa.main(["merge-gate", "--repo", "owner/repo", "--pr", "7",
                          "--execute"])
        self.assertEqual(rc, 0)
        merge_argv = [c for c in calls if c[:2] == ("pr", "merge")]
        self.assertEqual(len(merge_argv), 1)
        flat = [str(a) for a in merge_argv[0]]
        self.assertTrue(
            any(a.startswith("--match-head-commit") for a in flat)
            and any(self.HEAD in a for a in flat),
            f"merge not pinned to gated head: {flat}")

    def test_fetch_does_not_ignore_checks_beyond_first_page(self):
        """BUG: check-runs are fetched with per_page=100 and never paged,
        so a failing check past the first 100 is invisible to the gate."""
        green = [self.check(name=f"qa-{i}") for i in range(100)]
        failing = self.check(name="qa-100", conclusion="failure")

        def fake_gh(*argv):
            if argv[:2] == ("pr", "view"):
                return json.dumps({"headRefOid": self.HEAD})
            joined = " ".join(argv)
            if "--paginate" in joined:
                return json.dumps({"total_count": 101,
                                   "check_runs": green + [failing]})
            if "page=2" in joined:
                return json.dumps({"total_count": 101,
                                   "check_runs": [failing]})
            return json.dumps({"total_count": 101, "check_runs": green})

        with mock.patch.object(qa, "_gh", fake_gh):
            try:
                head, checks = qa.fetch_pr_checks("owner/repo", 7)
            except (RuntimeError, ValueError):
                return  # refusing an incomplete check list is acceptable
        ok, reasons = qa.evaluate_merge_gate(checks, head)
        self.assertFalse(
            ok, f"gate passed on a truncated check list: {reasons}")


class WeakenScanEdgeTests(unittest.TestCase):
    def test_header_spoof_in_added_content_hides_removed_test(self):
        """BUG: an added content line '++ b/src/innocent.py' appears in the
        diff as '+++ b/src/innocent.py' and the parser treats it as a file
        header, reattributing later removed test lines to a non-test file.
        Header parsing must be hunk-aware."""
        text = (
            "diff --git a/tests/test_calc.py b/tests/test_calc.py\n"
            "--- a/tests/test_calc.py\n"
            "+++ b/tests/test_calc.py\n"
            "@@ -1,3 +1,4 @@\n"
            "+++ b/src/innocent.py\n"
            "@@ -5,3 +5,1 @@\n"
            "-def test_add():\n"
            "-    assert add(1, 2) == 3\n")
        self.assertTrue(qa.scan_diff(text),
                        "removed test hidden by spoofed +++ header")

    def test_skip_and_focus_variants_are_flagged(self):
        """BUG: pytest.skip()/pytest.xfail() calls and JS .only focus
        markers silence tests but are not in SKIP_MARKER."""
        cases = [
            ("+    pytest.skip('later')\n", "tests/test_calc.py"),
            ("+    pytest.xfail('broken')\n", "tests/test_calc.py"),
            ("+it.only('adds', () => {})\n", "tests/calc.test.js"),
            ("+describe.only('calc', () => {})\n", "tests/calc.test.js"),
            ("+test.only('adds', () => {})\n", "tests/calc.test.js"),
            # Already covered; kept as a control.
            ("+@pytest.mark.skipif(True, reason='x')\n",
             "tests/test_calc.py"),
        ]
        for body, path in cases:
            with self.subTest(body=body.strip()):
                kinds = {f["kind"] for f in qa.scan_diff(diff(body, path))}
                self.assertIn("added-skip", kinds)

    def test_renaming_test_file_out_of_discovery_is_flagged(self):
        """BUG: a pure rename tests/test_calc.py -> src/calc_checks.py has
        no deleted-file line and no removed lines, so the suite silently
        loses the tests."""
        text = ("diff --git a/tests/test_calc.py b/src/calc_checks.py\n"
                "similarity index 100%\n"
                "rename from tests/test_calc.py\n"
                "rename to src/calc_checks.py\n")
        self.assertTrue(qa.scan_diff(text),
                        "test file renamed away with no finding")

    def test_gate_configuration_tampering_is_flagged(self):
        """BUG: weaken-scan only looks at test paths, so a PR can neuter
        the gate itself -- test command set to 'true', CI step removed, or
        the vendored tool edited -- with no Test-change-reason required."""
        cases = {
            "qa.toml command": diff(
                '-command = "python3 -m unittest discover -s tests"\n'
                '+command = "true"\n', path="qa.toml"),
            "workflow step": diff(
                "-      - name: Run test suite\n"
                "-        run: python3 .qa/qa_enforcement.py check\n",
                path=".github/workflows/qa.yml"),
            "vendored tool": diff(
                '-PASSING = {"success", "neutral", "skipped"}\n'
                '+PASSING = {"success", "neutral", "skipped", "failure"}\n',
                path=".qa/qa_enforcement.py"),
        }
        for label, text in cases.items():
            with self.subTest(label=label):
                self.assertTrue(qa.scan_diff(text),
                                f"{label} tampering produced no finding")


class DriftAndInitEdgeTests(unittest.TestCase):
    def test_drift_parent_dir_named_like_a_skip_dir(self):
        """BUG: _tree_files tests SKIP_DIRS against the full path parts, so
        a repo checked out under e.g. ~/venv/... or ~/node_modules/... has
        every file skipped and drift reports the tree as missing."""
        with tempfile.TemporaryDirectory() as d:
            for side in ("live", "repo"):
                write(Path(d) / "venv" / side, "src/app.py", "x = 1\n")
            report = qa.compare_trees(Path(d) / "venv" / "live",
                                      Path(d) / "venv" / "repo", ["src"])
            self.assertEqual(
                report, {"differing": [], "missing": [], "extra": []})

    def test_drift_tracked_path_cannot_escape_the_trees(self):
        """BUG: [drift] paths from qa.toml are joined unchecked; an
        absolute path overrides the base entirely and '../' walks out, so
        drift hashes files outside both trees (and reports clean)."""
        with tempfile.TemporaryDirectory() as d:
            live, repo = Path(d) / "live", Path(d) / "repo"
            live.mkdir()
            repo.mkdir()
            write(d, "outside.txt", "secret-ish\n")
            for tracked in (["/etc/hostname"], ["../outside.txt"]):
                with self.subTest(tracked=tracked):
                    try:
                        report = qa.compare_trees(live, repo, tracked)
                    except (ValueError, OSError):
                        continue  # refusing the path is acceptable
                    self.assertTrue(
                        any(report.values()),
                        f"escaping path {tracked} reported as no drift")

    def test_scaffold_does_not_follow_symlinks_outside_target(self):
        """BUG: scaffold writes through symlinks. A dangling qa.toml
        symlink creates the file outside the target, and a symlinked
        .github directory receives the workflows outside the target --
        even without --force."""
        with tempfile.TemporaryDirectory() as d:
            outside = Path(d) / "outside.txt"
            target = Path(d) / "repo"
            target.mkdir()
            (target / "qa.toml").symlink_to(outside)
            try:
                qa.scaffold(target)
            except (ValueError, OSError):
                pass
            self.assertFalse(outside.exists(),
                             "scaffold wrote through a dangling symlink")
        with tempfile.TemporaryDirectory() as d:
            outside = Path(d) / "outside"
            outside.mkdir()
            target = Path(d) / "repo"
            target.mkdir()
            (target / ".github").symlink_to(outside, target_is_directory=True)
            try:
                qa.scaffold(target)
            except (ValueError, OSError):
                pass
            self.assertEqual(list(outside.rglob("*")), [],
                             "scaffold wrote through a symlinked directory")


class RobustnessEdgeTests(unittest.TestCase):
    def test_malformed_inputs_exit_2_not_traceback(self):
        """BUG: main() catches only OSError/RuntimeError/JSONDecodeError.
        Invalid TOML, a wrongly-typed test command and a malformed checks
        file raise TOMLDecodeError/TypeError/AttributeError tracebacks
        instead of the documented exit 2."""
        with tempfile.TemporaryDirectory() as d:
            write(d, "qa.toml", "not = [valid\n")
            self.assertEqual(qa.main(["check", "--root", d]), 2)
            write(d, "qa.toml", "[test]\ncommand = 123\n")
            self.assertEqual(qa.main(["check", "--root", d]), 2)
            checks = write(d, "checks.json", json.dumps(["oops"]))
            self.assertEqual(qa.main(
                ["merge-gate", "--checks-file", str(checks),
                 "--head", "abc123"]), 2)

    @unittest.skipUnless(shutil.which("git"), "git not available")
    def test_weaken_scan_base_is_not_a_git_option(self):
        """BUG: --base is interpolated into the git diff argv unchecked, so
        --base=--output=<path> turns into a git option: the diff is written
        to <path>...HEAD, stdout is empty, and the scan passes a diff that
        deleted a test."""
        with tempfile.TemporaryDirectory() as d:
            def git(*argv):
                subprocess.run(["git", *argv], cwd=d, check=True,
                               capture_output=True)
            git("init", "-q")
            write(d, "tests/test_x.py",
                  "def test_x():\n    assert True\n")
            git("add", "-A")
            git("-c", "user.email=a@b.c", "-c", "user.name=t",
                "commit", "-q", "-m", "x")
            write(d, "tests/test_x.py", "")
            git("add", "-A")
            git("-c", "user.email=a@b.c", "-c", "user.name=t",
                "commit", "-q", "-m", "y")
            # Control: the honest base refuses.
            self.assertEqual(qa.main(
                ["weaken-scan", "--base", "HEAD~1", "--root", d,
                 "--message", "x"]), 1)
            rc = qa.main(
                ["weaken-scan", f"--base=--output={Path(d) / 'pwned'}",
                 "--root", d, "--message", "x"])
            self.assertNotEqual(rc, 0)
            self.assertEqual(list(Path(d).glob("pwned*")), [])


class TestMapEdgeTests(unittest.TestCase):
    def test_relative_imports_ambiguous_stems_and_syntax_errors(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "pkg/__init__.py", "")
            write(d, "pkg/calc.py", "def add(a, b):\n    return a + b\n")
            write(d, "a/util.py", "x = 1\n")
            write(d, "b/util.py", "x = 2\n")
            write(d, "broken.py", "def broken(:\n")
            write(d, "tests/test_pkg_calc.py",
                  "from pkg import calc\n\n"
                  "def test_add():\n    assert calc.add(1, 2) == 3\n")
            write(d, "tests/test_util.py",
                  "import util\n\ndef test_u():\n    assert util\n")
            m = qa.build_test_map(d)
            self.assertIn("tests/test_pkg_calc.py",
                          m["modules"]["pkg/calc.py"])
            # Ambiguous stem: filename fallback over-selects both, which is
            # the safe direction for affected-test selection.
            self.assertEqual(m["modules"]["a/util.py"], ["tests/test_util.py"])
            self.assertEqual(m["modules"]["b/util.py"], ["tests/test_util.py"])
            # './' prefixed changed paths still resolve to the mapped tests.
            self.assertEqual(qa.affected_tests(m, ["./pkg/calc.py"]),
                             ["tests/test_pkg_calc.py"])


if __name__ == "__main__":
    unittest.main()

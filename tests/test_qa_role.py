import json, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import qa_enforcement as qa

class PlanTest(unittest.TestCase):
    def test_risk_plan_from_changed(self):
        plan = qa.build_test_plan(["src/auth.py", "src/pay.py", "README.md"],
                                  {"src/auth.py": ["tests/test_auth.py"]})
        text = plan.lower()
        self.assertIn("auth", text); self.assertIn("high", text)
        self.assertIn("tests/test_auth.py", plan)
        self.assertIn("full suite", text)

class TriageTest(unittest.TestCase):
    def test_classifies(self):
        log = ("FAIL: test_login (t.T)\nAssertionError: 1 != 2\n"
               "ERROR: test_net (t.T)\nTimeoutError: timed out\n"
               "FAIL: test_old (t.T)\nAssertionError: 'v1' != 'v2' snapshot\n")
        out = qa.triage_log(log)
        kinds = {r["test"]: r["kind"] for r in out}
        self.assertEqual(kinds["test_login"], "real-bug-candidate")
        self.assertEqual(kinds["test_net"], "flaky-or-environment")
        self.assertIn(kinds["test_old"], ("stale-expectation-candidate", "real-bug-candidate"))

class ReportTest(unittest.TestCase):
    def test_report_sections(self):
        r = qa.build_qa_report(suite={"passed": 10, "failed": 1},
                               triage=[{"test": "test_x", "kind": "real-bug-candidate",
                                        "evidence": "AssertionError", "severity": "high",
                                        "next_action": "fix code"}],
                               gate="refused", drift="clean")
        for s in ("Verdict", "What broke", "Severity", "Next action"):
            self.assertIn(s, r)

    def test_no_em_dash_in_output_or_source(self):
        # Writing rule: the em dash character never appears in output
        # written for the user. chr(8212) avoids typing it here.
        r = qa.build_qa_report(suite={"passed": 0, "failed": 1},
                               triage=[{"test": "test_x", "kind": "real-bug-candidate",
                                        "evidence": "AssertionError", "severity": "high",
                                        "next_action": "fix code"}],
                               gate="refused", drift="clean")
        self.assertNotIn(chr(8212), r)
        source = (Path(__file__).resolve().parent.parent
                  / "qa_enforcement.py").read_text(encoding="utf-8")
        self.assertNotIn(chr(8212), source)

class VerifyFixTest(unittest.TestCase):
    def test_failing_then_passing(self):
        with tempfile.TemporaryDirectory() as d:
            marker = Path(d) / "fixed"
            cmd = f"{sys.executable} -c \"import pathlib,sys; sys.exit(0 if pathlib.Path(r'{marker}').exists() else 1)\""
            proof = qa.verify_fix(cmd, setup=lambda: marker.write_text("x"))
            self.assertTrue(proof["failed_before"]); self.assertTrue(proof["passed_after"])

if __name__ == "__main__":
    unittest.main()

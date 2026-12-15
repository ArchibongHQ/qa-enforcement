# Acceptance evidence

Run against a throwaway demo repo (a calculator module with one test),
15 Dec 2026. Commands and real outputs, trimmed only for length.

## 1. Seeded regression caught and triaged

`add` changed to subtract. Suite exit 1. Triage:

```
test_add: real-bug-candidate (severity high): treat as regression:
bisect to the change, failing test first, then fix
```

QA report produced:

```
# QA report
## Verdict: DO NOT SHIP
- Suite: 0 passed, 1 failed
- Merge gate: refused
## What broke
- test_add: real-bug-candidate. Severity: high
  Evidence: FAIL: test_add | AssertionError: -1 != 5
  Next action: treat as regression: bisect to the change, failing
  test first, then fix
```

## 2. Seeded test-weakening refused

Assertion deleted from the test. weaken-scan exit 1:

```
Weakened tests found:
  removed-assertion: tests/test_calc.py: self.assertEqual(add(2, 3), 5)
Refused: add a line 'Test-change-reason: <why>' ...
```

## 3. Risk-based plan

`plan --changed src/auth.py src/calc.py` rated the change HIGH risk,
named the high-risk file, and required affected tests, full suite
both flag settings, weaken-scan, baseline comparison, negative cases,
separate-reviewer tests, verify-fix proof and a QA report.

## 4. Own suite

48 tests, all passing, including 15 separate-reviewer edge tests that
initially failed against real bugs (gate tampering, skipped-only
checks, merge TOCTOU, diff-header spoofing, symlink escape, drift
escape, git option injection) and now pass after fixes.

## 5. Merge gate against a real red PR

A seeded-regression PR was opened on this repository. CI failed on
both flag settings and the gate refused the merge, naming each failed
check. The PR was closed unmerged. A green PR merged through
`merge-gate --execute`, pinned to the gated head commit.

## Writing enforcement proof (15 December 2026)

Seeded violation: a letter text file holding the banned character in
prose. `writing-scan` refused it, exit 1, naming file and line:
`docs/letter.txt:1`. Seeded code-only occurrence: the same character
in a Python string literal and in a markdown code fence. Scan passed,
exit 0, count zero. Test suite: 82 tests green, including 10 new
writing-scan tests written test-first and 23 separate-reviewer edge
tests (nested dirs, HTML script/pre/code exemption, symlink escape,
binary files, custom patterns, line numbers).

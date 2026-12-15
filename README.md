# QA Enforcement

QA Enforcement is a command-line tool and template set to help developers using AI coding agents stop regressions reaching their main branch with merge gates, drift checks and affected-test selection that run without paid GitHub features.

One Python file, standard library only, zero dependencies. It scaffolds CI
workflows, a pull request template, pre-commit hooks and agent rules into a
repository, and gives you the checks those files call.

## Why

AI coding agents write code fast, including code that quietly breaks what
already worked. The defence is not more review comments; it is a small set
of mechanical rules that hold no matter who or what wrote the change:

- **One road in.** Nothing reaches the main branch except through a merged
  pull request. No direct pushes, no side doors.
- **Merge only on green, without branch protection.** Branch protection is
  a paid feature on private repositories, so the merge gate does the job
  instead: it refuses to merge unless CI checks passed on the pull
  request's exact head commit, not an older commit, not a pending run.
- **The suite runs on every push and pull request**, twice: once with all
  feature flags off, once with all of them on (the flag matrix), so a flag
  cannot hide a broken code path.
- **A nightly full run** catches breakage that no push triggered, such as a
  dependency, a date or an external service, and fails loudly.
- **Test-first TDD.** New behaviour gets a test before the code. A bug fix
  starts with a failing test that reproduces the bug; only then the fix.
- **A separate reviewer writes tests.** The author never reviews only their
  own code; a second person or agent proposes and writes additional tests.
- **Unit tests are the bulk**, integration tests cover the seams, and
  websites get Playwright end-to-end tests for their core flows.
- **Full suite after a change.** If the suite is too slow for that loop,
  run the impact-selected tests while developing and the full suite before
  merge. The code-to-test map (`qa-test-map.json`) says which tests a
  changed file affects.
- **Never weaken tests to get green.** Deleting, skipping, xfailing or
  loosening a test requires a named reason in the pull request body,
  `Test-change-reason: <why>`, and CI refuses the change without one.
- **Writing is enforced like code.** `writing-scan` refuses banned
  patterns in prose surfaces (README, docs, markdown, text, HTML copy,
  templates, letters) with file and line. Default ban: the em dash
  character. Code, code blocks, string literals where needed, and
  test fixtures for the gate itself are exempt. Patterns, paths, and
  exclusions are configurable in `qa.toml`. It runs in CI, in
  pre-commit, inside `check`, and blocks ship in `report`, so a pull
  request that adds a banned pattern to prose cannot merge green.
- **Live must match the repo.** A drift check compares the deployed copy
  against the repository, file hash by file hash, so "merged" and "live"
  cannot silently disagree.

Honest limit: without branch protection, nothing physically stops a direct
push or a merge that bypasses the gate. This tool makes the right road the
easy, visible road and the bypass a deliberate, noticeable act. If your
plan includes branch protection, turn it on as well.

## Quick start

From this directory:

```bash
python3 qa_enforcement.py init /tmp/qa-demo
mkdir -p /tmp/qa-demo/tests /tmp/qa-demo/src
cat > /tmp/qa-demo/src/calc.py <<'EOF'
def add(a, b):
    return a + b
EOF
cat > /tmp/qa-demo/tests/test_calc.py <<'EOF'
import unittest

from src import calc


class AddTests(unittest.TestCase):
    def test_add(self):
        self.assertEqual(calc.add(1, 2), 3)
EOF
cd /tmp/qa-demo
python3 .qa/qa_enforcement.py check
python3 .qa/qa_enforcement.py test-map
python3 .qa/qa_enforcement.py affected --changed src/calc.py
mkdir -p /tmp/qa-live && cp -r src /tmp/qa-live/
python3 .qa/qa_enforcement.py drift --live /tmp/qa-live --repo .
```

`init` scaffolds `qa.toml`, `.github/workflows/qa.yml`,
`.github/workflows/qa-nightly.yml`, `.github/pull_request_template.md`,
`.pre-commit-config.yaml`, `AGENT-QA.md`, and the tool itself under `.qa/`
(so workflows and hooks need no install step). It is idempotent and never
overwrites a differing file unless you pass `--force`; `adopt` is the same
command for an existing repository. Edit `qa.toml` to set your real test
command, feature flags and drift paths, then commit and push.

## Commands

All commands exit `0` on success, `1` when a gate refuses or a check
fails, and `2` on usage or I/O errors.

| Command | What it does |
| --- | --- |
| `init [target] [--force]` | Scaffold the files above into a repo (alias: `adopt`). |
| `check [--root .] [--flag-mode both\|off\|on]` | Run the test command from `qa.toml`; with flags configured and mode `both`, run it flags-off then flags-on. |
| `merge-gate --repo owner/name --pr N [--execute]` | Refuse merge unless CI passed on the PR's exact head commit (via the `gh` CLI). `--execute` merges once the gate passes. |
| `merge-gate --checks-file checks.json --head SHA` | Same gate, offline, over saved check data (a check-runs list, a `gh api` check-runs object, or a `statusCheckRollup` list). |
| `drift --live DIR --repo .` | Compare the `[drift]` paths in `qa.toml` between the live copy and the repo by content hash; exit 1 on differing, missing or extra files. |
| `test-map [--root .]` | Write `qa-test-map.json`: which test files import or are named for which source modules (Python AST import scan, filename-convention fallback). |
| `affected --changed FILE...` | List tests impacted by the changed files. A changed test affects itself; an unmapped file conservatively affects every test. |
| `writing-scan [--root .] [--paths FILE...]` | Refuse banned patterns (default: em dash) in prose surfaces only; code, code blocks, HTML script/pre/code, test files and fixtures exempt. Exit 1 with file and line. |
| `weaken-scan [--diff-file F \| --base REF] [--message TEXT]` | Fail if a diff deletes a test file, removes a test or assertion, loosens an assertion, or adds a skip/xfail marker, unless the PR body or commit message contains `Test-change-reason: <why>`. |

## Configuration

`qa.toml` in the repository root:

```toml
[test]
command = "python3 -m unittest discover -s tests -v"  # or a list of arguments

[flags]
names = ["new_checkout"]  # exposed as QA_FLAG_NEW_CHECKOUT=true/false

[drift]
paths = ["src"]  # files or directories that must match the live copy

[writing]
enabled = true
banned_patterns = ["\\u2014", "\\u2013"]  # regexes; default bans the em dash and en dash characters
paths = []  # empty scans every prose surface
exclude = []
```

## Development

```bash
python3 -m unittest discover -s tests -v
```

Python 3.11 or newer (for `tomllib`). The `gh` CLI is needed only for
`merge-gate` against a real pull request; everything else runs offline.

## What the research changed

Built from two cited research passes in `docs/` (94 sources total:
58 web/papers, 36 community, Reddit direct was unreadable so community
material from it is labelled secondary). Practices adopted beyond the
core gates:

- **Baseline first.** Run the suite on a clean tree before an agent
  starts; only new failures are fed back, so pre-existing red is never
  "fixed" by weakening tests.
- **Freeze existing tests.** The implementer never edits, deletes, skips
  or loosens a test to get green. `weaken-scan` enforces this in CI;
  a genuine requirement change needs a named `Test-change-reason:`.
- **Affected tests plus a full-suite net.** The code-to-test map picks
  impacted tests for speed; the full suite still runs on every push,
  before merge, and nightly. Selection never replaces the net.
- **Flaky tests are quarantined, not retried into green.** Quarantine
  needs an owner and an expiry date, the test keeps running
  non-blocking, and the quarantine list has a cap. Retry-until-green
  is rejected: it hides real faults.
- **Separate reviewer writes new tests.** The reviewer never reviews
  its own code, judges the diff against the spec, and runs the tests
  itself rather than trusting a claim.
- **Scope allowlist per task.** Declare which files a change may touch;
  out-of-scope edits are flagged before correctness is reviewed.
- **Mutation and property-based testing as audits.** Nightly or
  changed-files mutation runs audit agent-written tests; property-based
  tests are preferred wherever a rule can be stated, because they are
  hard to game. Coverage percentage alone is rejected as a proxy.

Honest limit: without server-side branch protection, no script can
physically stop a deliberate bypass push. The gate makes the right
road the easy road and any bypass a deliberate, visible act; the
nightly run and drift check catch what slips through.

## The QA staff role, and honest limits

This is not a checklist pack. It performs the QA role end to end:
`plan` (risk-based test plan from the diff), `affected` + full suite +
flag matrix (regression hunt), `triage` (real bug vs flaky vs stale
expectation, with evidence), `weaken-scan` (test-quality review),
`verify-fix` (failing-then-passing proof), `writing-scan` (prose
banned-pattern gate, code exempt), `merge-gate` (merge only
on green, pinned to the exact commit, required checks named),
`drift` (live matches repo), `report` (QA-lead verdict: what broke,
severity, next action), nightly health. The agent skill in
`skills/qa-enforcement/SKILL.md` lets any coding agent run that role;
the CLI does the deterministic parts.

What it does not replace: human exploratory judgement on novel user
experience, product taste, or whether the right thing was built.
Acceptance evidence (seeded regression and seeded test-weakening
caught, QA report produced) is in `docs/ACCEPTANCE.md`.

# QA rules for coding agents

These rules apply to every change in this repository, whoever or whatever
writes it. They exist so regressions cannot reach the main branch quietly.

## The one road in

- Nothing lands on the main branch except through a merged pull request.
- A pull request merges only when CI checks passed on its exact head
  commit. Use `python3 .qa/qa_enforcement.py merge-gate` to verify; never
  merge on red, pending, missing, or stale checks.
- The suite runs on every push and pull request, with all feature flags
  off and again with all of them on, plus a full nightly run. A red
  nightly means the main branch is broken: fix it before merging more.

## How tests are written

1. Test-first: write the test, watch it fail, then write the code.
   A bug fix starts with a failing test that reproduces the bug.
2. A separate reviewer (not the author) proposes and writes additional
   tests. Nobody is the only reviewer of their own code.
3. Unit tests are the bulk; integration tests cover the seams; sites get
   Playwright end-to-end tests for core flows.
4. Run the full suite after a change. If the suite is slow, run the
   impact-selected tests during development and the full suite before merge:
   `python3 .qa/qa_enforcement.py affected --changed <files...>`.
5. Keep the code-to-test map current:
   `python3 .qa/qa_enforcement.py test-map` writes `qa-test-map.json`.
6. Never delete, skip, xfail, or weaken a test to get green. If a test
   change is genuinely right, name the reason in the pull request body on
   its own line: `Test-change-reason: <why>`. CI refuses otherwise.
7. Before calling anything deployed, check the live copy matches the repo:
   `python3 .qa/qa_enforcement.py drift --live <dir> --repo .`.

## Research-backed additions

- Baseline first: run the suite on a clean tree before starting; only
  new failures are yours to fix. Never fix pre-existing red by
  weakening a test.
- Existing tests are frozen for the implementer. If a requirement
  truly changed, stop and get a named `Test-change-reason:` approved.
- Declare a scope allowlist of files you may touch; flag out-of-scope
  edits before asking for review.
- Flaky test? Quarantine with owner and expiry, keep it running
  non-blocking. Never retry-until-green.
- Prefer property-based tests where a rule can be stated; treat
  coverage percentage as a weak, gameable signal.

## Writing enforcement

- Prose surfaces (README, docs, markdown, text, HTML copy, templates,
  letters) must pass `python3 .qa/qa_enforcement.py writing-scan`.
  It refuses banned patterns (default: the em dash character) with
  file and line. Code, code blocks, string literals where needed,
  and test fixtures for the gate itself are exempt.
- Configure patterns, paths, and exclusions in qa.toml [writing].
  Changing that config is a gate change and needs a named reason.

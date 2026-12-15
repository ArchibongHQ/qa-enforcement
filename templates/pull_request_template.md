## What changed and why

<!-- One or two sentences. Link the issue this closes, e.g. Closes #12. -->

## QA checklist

Every change reaches the main branch one way only: a merged pull request
with green checks on its exact head commit. Tick each point, or say why it
does not apply.

- [ ] 1. Test-first TDD: new behaviour has a test written before the code;
      a bug fix means a failing test first, reproducing the bug.
- [ ] 2. A separate reviewer (not the author, human or agent) reviewed this
      change and proposed or wrote additional tests; nobody reviews only
      their own code.
- [ ] 3. Test mix: unit tests are the bulk, integration tests cover the
      seams, and sites have Playwright end-to-end tests for core flows.
- [ ] 4. The full suite ran after this change; or, if the suite is slow,
      the impact-selected tests ran now and the full suite runs before merge.
- [ ] 5. The code-to-test map is current (`qa-test-map.json`) and the
      affected tests for the changed files were run.
- [ ] 6. The suite passes with all feature flags off and with all of them on.
- [ ] 8. Writing-scan passes: no banned pattern in prose surfaces
      (README, docs, text, HTML copy). Code is exempt.
- [ ] 7. No test was deleted, skipped, or weakened to get green, or the
      reason is named below.

## Test changes

<!-- If any test was deleted, skipped, xfailed, or its assertions loosened,
     the line below is required and must say why. CI enforces this. -->

Test-change-reason:

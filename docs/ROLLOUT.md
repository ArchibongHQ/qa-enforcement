# Rollout plan

QA Enforcement is meant for every project: past, ongoing and future.
Adopt one repository at a time, with the owner's go-ahead per repository,
because adoption changes how that repository merges and deploys.

## New projects

1. Start from the master README template.
2. Run `python3 qa_enforcement.py init .` before the first feature branch.
3. Edit `qa.toml`: real test command, feature-flag names, drift paths.
4. Commit the scaffold on a feature branch, open a PR, merge through the gate.

## Ongoing projects

1. Baseline first: run the existing suite on a clean tree and record the
   result. Pre-existing red is named, never silently "fixed" by weakening.
2. `init`, edit `qa.toml`, open the adoption PR. CI must go green on both
   flag settings before merge.
3. From that merge on: one road in (merged PR only), merge only on green
   through `merge-gate --execute`, nightly full run watched.

## Past / dormant projects

Adopt when the project is next touched, before the first change lands.
A dormant project with no CI gets the scaffold plus a baseline run;
failures found are recorded as issues, not hidden.

## Per-repository checklist

- [ ] Baseline suite result recorded
- [ ] `qa.toml` test command, flags and drift paths correct
- [ ] CI green on flags off and flags on
- [ ] Nightly workflow enabled and first run seen
- [ ] PR template in use; test-change reason field understood
- [ ] Live deployment path matches repo (drift check clean)
- [ ] Code-to-test map generated (`test-map`) and committed if useful

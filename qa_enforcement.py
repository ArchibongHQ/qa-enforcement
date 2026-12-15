#!/usr/bin/env python3
"""QA Enforcement: merge gates, drift checks and affected-test selection
that run without paid GitHub features. Standard library only.

Commands: init/adopt, merge-gate, drift, test-map, affected,
weaken-scan, check. See README.md for the rationale.
"""

import argparse
import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
# Templates live next to the script in a source checkout, and next to the
# copied tool (.qa/templates/) inside an adopted repo.
TEMPLATE_DIRS = [SCRIPT_DIR / "templates", SCRIPT_DIR.parent / "templates"]

# template filename -> path inside the target repo
SCAFFOLD = [
    ("qa.toml", "qa.toml"),
    ("qa.yml", ".github/workflows/qa.yml"),
    ("qa-nightly.yml", ".github/workflows/qa-nightly.yml"),
    ("pull_request_template.md", ".github/pull_request_template.md"),
    ("pre-commit-config.yaml", ".pre-commit-config.yaml"),
    ("AGENT-QA.md", "AGENT-QA.md"),
]

DEFAULT_CONFIG = {
    "test": {"command": "python3 -m unittest discover -s tests -v"},
    "flags": {"names": []},
    "drift": {"paths": []},
    # Writing enforcement: banned patterns in prose surfaces only.
    # Default bans the em dash character (named by code point so this
    # file stays clean). Code is exempt; see scan_writing.
    "writing": {"enabled": True, "banned_patterns": ["\\u2014", "\\u2013"],
                "paths": [], "exclude": []},
}

SKIP_DIRS = {".git", ".hg", ".svn", "__pycache__", ".qa", ".venv", "venv",
             "node_modules", ".tox", ".mypy_cache", ".pytest_cache"}


# ---------------------------------------------------------------- config

def load_config(path=None):
    """qa.toml parsed with tomllib, merged over defaults."""
    config = {k: dict(v) for k, v in DEFAULT_CONFIG.items()}
    if path is None:
        return config
    path = Path(path)
    if not path.is_file():
        return config
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    for section, values in data.items():
        if isinstance(values, dict):
            config.setdefault(section, {}).update(values)
        else:
            config[section] = values
    return config


def config_for_root(root):
    return load_config(Path(root) / "qa.toml")


# ------------------------------------------------------------------ init

def _template_text(name):
    for directory in TEMPLATE_DIRS:
        candidate = directory / name
        if candidate.is_file():
            return candidate.read_text()
    raise FileNotFoundError(f"template not found: {name}")


def scaffold(target, force=False):
    """Copy templates into target. Idempotent; never overwrites a
    differing file unless force. Returns {created, updated, skipped,
    unchanged} lists of repo-relative paths."""
    target = Path(target)
    summary = {"created": [], "updated": [], "skipped": [], "unchanged": []}
    items = [(name, rel, _template_text(name)) for name, rel in SCAFFOLD]
    # The tool itself plus its templates, so workflows, hooks and a later
    # re-run of init work in the adopted repo with no install step.
    items.append((None, ".qa/qa_enforcement.py", Path(__file__).read_text()))
    for name, _rel in SCAFFOLD:
        items.append((None, f".qa/templates/{name}", _template_text(name)))
    for _name, rel, text in items:
        dest = target / rel
        parents, acc = [], target
        for part in Path(rel).parts[:-1]:
            acc = acc / part; parents.append(acc)
        if dest.is_symlink() or any(q.is_symlink() for q in parents):
            summary["skipped"].append(rel); continue
        if dest.is_file():
            if dest.read_text() == text:
                summary["unchanged"].append(rel)
                continue
            if not force:
                summary["skipped"].append(rel)
                continue
            dest.write_text(text)
            summary["updated"].append(rel)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text)
            summary["created"].append(rel)
    return summary


def cmd_init(args):
    summary = scaffold(args.target, force=args.force)
    labels = {"created": "created  ", "updated": "updated  ",
              "skipped": "skipped (exists, use --force) ",
              "unchanged": "unchanged"}
    for key in ("created", "updated", "skipped", "unchanged"):
        for rel in summary[key]:
            print(f"{labels[key]} {rel}")
    print(f"QA Enforcement scaffolded into {args.target}. "
          "Next: edit qa.toml, commit, push.")
    return 0


# ------------------------------------------------------------ merge-gate

PASSING = {"success", "neutral"}
GATE_FILES = ("qa.toml", ".github/workflows/qa.yml", ".github/workflows/qa-nightly.yml", ".qa/qa_enforcement.py")


def normalize_checks(raw):
    """Accept a check-runs list, a gh api check-runs object, or a
    statusCheckRollup list; return [{name, status, conclusion, head_sha}]."""
    if isinstance(raw, dict):
        raw = raw.get("check_runs") or raw.get("statusCheckRollup") or []
    checks = []
    for item in raw:
        conclusion = item.get("conclusion")
        if conclusion is None and item.get("state"):  # status context
            conclusion = item["state"].lower()
        checks.append({
            "name": item.get("name") or item.get("context") or "(unnamed)",
            "status": (item.get("status") or "completed").lower(),
            "conclusion": conclusion.lower() if conclusion else None,
            "head_sha": item.get("head_sha") or item.get("headSha"),
        })
    return checks


def evaluate_merge_gate(checks, head_sha, required=None):
    """Pure gate: merge only if at least one check exists and every check
    completed successfully on the exact head commit.
    Returns (ok, [refusal reasons])."""
    checks = normalize_checks(checks)
    if not checks:
        return False, ["no CI checks found for the head commit"]
    reasons = []
    for name in (required or []):
        if not any(c["name"] == name or c["name"].startswith(name + " (") for c in checks):
            reasons.append(f"required check missing: {name}")
    if not any(c["conclusion"] == "success" for c in checks):
        reasons.append("no check actually ran successfully")
    for check in checks:
        if head_sha and check["head_sha"] != head_sha:
            reasons.append(
                f"{check['name']}: stale check for {check['head_sha']}, "
                f"head is {head_sha}")
        elif check["status"] != "completed":
            reasons.append(f"{check['name']}: still {check['status']}")
        elif check["conclusion"] not in PASSING:
            reasons.append(
                f"{check['name']}: conclusion is {check['conclusion']}")
    return not reasons, reasons


def _gh(*argv):
    result = subprocess.run(["gh", *argv], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"gh {' '.join(argv)} failed: {result.stderr.strip()}")
    return result.stdout


def fetch_pr_checks(repo, pr):
    """Thin gh wrapper: head SHA plus check-runs for that exact commit."""
    head = json.loads(_gh("pr", "view", str(pr), "--repo", repo,
                          "--json", "headRefOid"))["headRefOid"]
    out = _gh("api", f"repos/{repo}/commits/{head}/check-runs?per_page=100", "--paginate")
    runs, dec, idx = [], json.JSONDecoder(), 0
    while idx < len(out.strip()):
        obj, idx = dec.raw_decode(out, idx)
        runs.extend(obj.get("check_runs", []) if isinstance(obj, dict) else obj)
        while idx < len(out) and out[idx].isspace(): idx += 1
    return head, normalize_checks(runs)


def cmd_merge_gate(args):
    if args.checks_file:
        raw = json.loads(Path(args.checks_file).read_text())
        head, checks = args.head, normalize_checks(raw)
        if not head:
            print("merge-gate: --head is required with --checks-file",
                  file=sys.stderr)
            return 2
    elif args.repo and args.pr:
        head, checks = fetch_pr_checks(args.repo, args.pr)
    else:
        print("merge-gate: give --repo and --pr, or --checks-file and --head",
              file=sys.stderr)
        return 2
    ok, reasons = evaluate_merge_gate(checks, head, required=args.require)
    if not ok:
        print(f"MERGE REFUSED for head {head}:")
        for reason in reasons:
            print(f"  - {reason}")
        return 1
    print(f"Merge gate passed: {len(checks)} check(s) green on {head}.")
    if args.execute:
        if not (args.repo and args.pr):
            print("merge-gate: --execute needs --repo and --pr", file=sys.stderr)
            return 2
        print(_gh("pr", "merge", str(args.pr), "--repo", args.repo,
                  f"--{args.merge_method}", "--match-head-commit", head))
        print(f"Merged PR #{args.pr} in {args.repo}.")
    return 0


# ----------------------------------------------------------------- drift

def _hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _tree_files(base, rel):
    """Repo-relative posix paths of files under base/rel (file or dir)."""
    start = Path(base) / rel
    if start.is_file():
        return [Path(rel).as_posix()]
    if start.is_dir():
        return sorted(
            p.relative_to(base).as_posix()
            for p in start.rglob("*")
            if p.is_file() and not (set(p.relative_to(base).parts) & SKIP_DIRS))
    return []


def compare_trees(live, repo, tracked):
    """Compare tracked paths between live and repo dirs by content hash.
    missing = in repo, absent live; extra = live only."""
    live, repo = Path(live), Path(repo)
    differing, missing, extra = [], [], []
    for rel in tracked:
        if Path(rel).is_absolute() or ".." in Path(rel).parts:
            missing.append(Path(rel).as_posix()); continue
        repo_files = set(_tree_files(repo, rel))
        live_files = set(_tree_files(live, rel))
        if not repo_files and not live_files:
            missing.append(Path(rel).as_posix())
            continue
        missing.extend(sorted(repo_files - live_files))
        extra.extend(sorted(live_files - repo_files))
        for name in sorted(repo_files & live_files):
            if _hash(repo / name) != _hash(live / name):
                differing.append(name)
    return {"differing": differing, "missing": missing, "extra": extra}


def cmd_drift(args):
    tracked = config_for_root(args.repo)["drift"].get("paths", [])
    if not tracked:
        print("drift: no [drift] paths configured in qa.toml", file=sys.stderr)
        return 2
    report = compare_trees(args.live, args.repo, tracked)
    if not any(report.values()):
        print(f"No drift: live copy at {args.live} matches {args.repo} "
              f"for {tracked}.")
        return 0
    print("DRIFT DETECTED (live copy does not match the repo):")
    for key in ("differing", "missing", "extra"):
        for name in report[key]:
            print(f"  {key}: {name}")
    return 1


# -------------------------------------------------------------- test-map

def is_test_file(rel):
    name = Path(rel).name
    return (name.startswith("test_") or name.endswith("_test.py")
            or name == "conftest.py"
            or bool(re.search(r"\.(test|spec)\.[a-z]+$", name)))


def _python_files(root):
    root = Path(root)
    return sorted(
        p.relative_to(root).as_posix()
        for p in root.rglob("*.py")
        if not (set(p.relative_to(root).parts) & SKIP_DIRS)
        and not any(part.startswith(".") for part in p.relative_to(root).parts))


def _module_names(rel):
    parts = list(Path(rel).parts)
    parts[-1] = parts[-1][:-3]  # strip .py
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts), parts[-1] if parts else ""


def _imports_of(path, rel):
    """Dotted names imported by a Python file (AST scan, no execution)."""
    try:
        tree = ast.parse(Path(path).read_text())
    except (SyntaxError, UnicodeDecodeError):
        return []
    package = list(Path(rel).parts[:-1])
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[:len(package) - node.level + 1] if node.level else []
            module = ".".join(base + ([node.module] if node.module else []))
            if module:
                names.append(module)
                names.extend(f"{module}.{alias.name}" for alias in node.names)
    return names


def build_test_map(root):
    """Map source modules to the test files that import or are named for
    them. Returns {"modules": {src: [tests]}, "tests": {test: [srcs]}}."""
    root = Path(root)
    files = _python_files(root)
    sources = [f for f in files if not is_test_file(f)]
    tests = [f for f in files if is_test_file(f)]
    by_dotted, by_stem = {}, {}
    for src in sources:
        dotted, stem = _module_names(src)
        by_dotted[dotted] = src
        by_stem.setdefault(stem, []).append(src)

    def resolve(dotted):
        parts = dotted.split(".")
        for end in range(len(parts), 0, -1):
            candidate = ".".join(parts[:end])
            if candidate in by_dotted:
                return by_dotted[candidate]
        stem_matches = by_stem.get(parts[-1], [])
        return stem_matches[0] if len(stem_matches) == 1 else None

    modules = {src: set() for src in sources}
    test_sources = {}
    for test in tests:
        found = set()
        for dotted in _imports_of(root / test, test):
            src = resolve(dotted)
            if src and src != test:
                found.add(src)
        stem = Path(test).stem
        base = stem[5:] if stem.startswith("test_") else stem[:-5]
        for src in by_stem.get(base, []):  # filename-convention fallback
            found.add(src)
        test_sources[test] = sorted(found)
        for src in found:
            modules[src].add(test)
    return {
        "modules": {src: sorted(ts) for src, ts in sorted(modules.items())},
        "tests": dict(sorted(test_sources.items())),
    }


def affected_tests(test_map, changed):
    """Tests impacted by changed files. A changed test affects itself;
    an unmapped file conservatively affects every test."""
    all_tests = sorted(test_map.get("tests", {}))
    selected = set()
    for name in changed:
        name = Path(name).as_posix()
        if name in test_map.get("tests", {}):
            selected.add(name)
        elif test_map.get("modules", {}).get(name):
            selected.update(test_map["modules"][name])
        else:
            selected.update(all_tests)
    return sorted(selected)


def cmd_test_map(args):
    test_map = build_test_map(args.root)
    out = Path(args.out) if args.out else Path(args.root) / "qa-test-map.json"
    out.write_text(json.dumps(test_map, indent=2) + "\n")
    print(f"Wrote {out}: {len(test_map['modules'])} source module(s), "
          f"{len(test_map['tests'])} test file(s).")
    return 0


def cmd_affected(args):
    map_path = Path(args.root) / "qa-test-map.json"
    if map_path.is_file():
        test_map = json.loads(map_path.read_text())
    else:
        test_map = build_test_map(args.root)
    selected = affected_tests(test_map, args.changed)
    for name in selected:
        print(name)
    if not selected:
        print("No affected tests.", file=sys.stderr)
    return 0


# ----------------------------------------------------------- weaken-scan

SPECIFIC_ASSERT = re.compile(
    r"assert(Equal|AlmostEqual|In|NotIn|Raises|Greater|Less|Is|IsNot|"
    r"CountEqual|DictEqual|ListEqual)\b|assert .+==|expect\(.+\)\.to")
GENERIC_ASSERT = re.compile(r"assert(True|False)\b|assert [^=<>!]+$|expect\(.+\)\.toBeTruthy")
ANY_ASSERT = re.compile(r"\bassert\b|self\.assert\w+|expect\(")
REMOVED_TEST = re.compile(
    r"^\s*(async\s+)?def test_\w+|^\s*(it|test|describe)\s*\(")
SKIP_MARKER = re.compile(
    r"unittest\.skip|pytest\.(mark\.)?(skip|xfail)|@skip\b|skipTest|(it|test|describe)\.only\s*\(|"
    r"\b(xit|xdescribe)\s*\(|\b(it|test|describe)\.skip\s*\(")
REASON = re.compile(r"^Test-change-reason:\s*\S", re.MULTILINE)


def _is_test_path(path):
    parts = Path(path).parts
    return is_test_file(path) or any(p in ("tests", "test", "__tests__")
                                     for p in parts)


def scan_diff(diff_text):
    """Find weakened tests in a unified diff. Returns findings:
    [{kind, file, detail}] with kind in deleted-test-file, removed-test,
    removed-assertion, loosened-assertion, added-skip."""
    findings = []
    current = None
    in_hunk = False
    removed_specific, added_generic = {}, {}
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            in_hunk = False
            match = re.search(r" b/(.+)$", line)
            current = match.group(1) if match else None
            a_match = re.search(r"diff --git a/(.+?) b/", line)
            if a_match and current and _is_test_path(a_match.group(1)) and not _is_test_path(current):
                findings.append({"kind": "renamed-out-of-discovery", "file": a_match.group(1),
                                 "detail": f"renamed to {current}"})
            if current in GATE_FILES:
                findings.append({"kind": "gate-configuration-change", "file": current,
                                 "detail": "QA gate configuration changed; needs named reason"})
        elif line.startswith("@@"):
            in_hunk = True
        elif line.startswith("+++ ") and not in_hunk:
            path = line[4:].strip()
            if path != "/dev/null":
                current = path[2:] if path.startswith("b/") else path
        elif line.startswith("deleted file") and not in_hunk and current and _is_test_path(current):
            findings.append({"kind": "deleted-test-file", "file": current,
                             "detail": "test file deleted"})
        elif current and _is_test_path(current):
            if line.startswith("-") and not line.startswith("---"):
                body = line[1:]
                if REMOVED_TEST.search(body):
                    findings.append({"kind": "removed-test", "file": current,
                                     "detail": body.strip()})
                elif ANY_ASSERT.search(body):
                    findings.append({"kind": "removed-assertion",
                                     "file": current, "detail": body.strip()})
                if SPECIFIC_ASSERT.search(body):
                    removed_specific.setdefault(current, []).append(body.strip())
            elif line.startswith("+") and not line.startswith("+++"):
                body = line[1:]
                if SKIP_MARKER.search(body):
                    findings.append({"kind": "added-skip", "file": current,
                                     "detail": body.strip()})
                if GENERIC_ASSERT.search(body) and not SPECIFIC_ASSERT.search(body):
                    added_generic.setdefault(current, []).append(body.strip())
    for path in sorted(set(removed_specific) & set(added_generic)):
        findings.append({
            "kind": "loosened-assertion", "file": path,
            "detail": f"{removed_specific[path][0]}  ->  {added_generic[path][0]}"})
    return findings


def cmd_weaken_scan(args):
    if args.diff_file == "-":
        diff_text = sys.stdin.read()
    elif args.diff_file:
        diff_text = Path(args.diff_file).read_text()
    elif args.base:
        if args.base.startswith("-") or not re.fullmatch(r"[A-Za-z0-9._/~^@{}-]+", args.base):
            print("weaken-scan: invalid --base ref", file=sys.stderr); return 2
        diff_text = subprocess.run(
            ["git", "diff", f"{args.base}...HEAD"], cwd=args.root,
            capture_output=True, text=True, check=True).stdout
    else:
        diff_text = subprocess.run(
            ["git", "diff", "HEAD"], cwd=args.root,
            capture_output=True, text=True, check=True).stdout
    message = args.message or ""
    if args.message_file:
        message = Path(args.message_file).read_text()
    if not message:  # fall back to the latest commit message
        result = subprocess.run(["git", "log", "-1", "--format=%B"],
                                cwd=args.root, capture_output=True, text=True)
        message = result.stdout if result.returncode == 0 else ""
    findings = scan_diff(diff_text)
    if not findings:
        print("weaken-scan: no weakened tests found.")
        return 0
    print("Weakened tests found:")
    for finding in findings:
        print(f"  {finding['kind']}: {finding['file']}: {finding['detail']}")
    if REASON.search(message):
        print("Accepted: a Test-change-reason was given.")
        return 0
    print("Refused: add a line 'Test-change-reason: <why>' to the pull "
          "request body or commit message, or restore the tests.")
    return 1


# ---------------------------------------------------------- writing-scan
# Prose surfaces only: README, docs, markdown, text, HTML copy,
# templates, cover-letter and application text. Code files, code
# blocks, inline code, HTML script/style/pre/code, string literals in
# code, test files, and fixtures that intentionally hold the banned
# character for gate tests are all exempt.

PROSE_SUFFIXES = {".md", ".markdown", ".mdx", ".txt", ".text", ".rst",
                  ".html", ".htm"}
PROSE_NAMES = {"README", "CHANGELOG", "CONTRIBUTING", "LICENSE",
               "NOTICE", "AUTHORS"}
FIXTURE_DIRS = {"fixtures", "fixture", "testdata", "test_data",
                "__fixtures__"}
HTML_EXEMPT = re.compile(
    r"<(script|style|pre|code)\b[^>]*>.*?</\1\s*>",
    re.IGNORECASE | re.DOTALL)
INLINE_CODE = re.compile(r"(`+)(.+?)\1", re.DOTALL)


def _is_prose(rel):
    path = Path(rel)
    if set(path.parts) & FIXTURE_DIRS:
        return False
    if _is_test_path(rel):
        return False
    stem = path.stem.lower()
    if stem.startswith("test_") or stem.endswith("_test"):
        return False
    if path.suffix.lower() in PROSE_SUFFIXES:
        return True
    return path.name.split(".")[0].upper() in PROSE_NAMES and not path.suffix


def _prose_lines(rel, text):
    """Yield (line_number, prose_text) with code removed. Line numbers
    stay true to the file so findings point at the real line."""
    suffix = Path(rel).suffix.lower()
    if suffix in (".html", ".htm"):
        # Blank exempt blocks, keep newlines so line numbers hold.
        text = HTML_EXEMPT.sub(
            lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)
        for number, line in enumerate(text.splitlines(), 1):
            yield number, line
        return
    in_fence = False
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            marker = stripped[:3]
            if not in_fence:
                in_fence, fence = True, marker
            elif marker == fence:
                in_fence, fence = False, None
            continue
        if in_fence:
            continue
        yield number, INLINE_CODE.sub(" ", line)


def scan_writing(root, patterns=None, paths=None, exclude=None):
    """Scan prose surfaces under root for banned patterns (regexes).
    Returns [{file, line, pattern, excerpt}]. Excerpt has the banned
    match replaced so reports never reprint it."""
    root = Path(root)
    if patterns is None:
        patterns = config_for_root(root)["writing"].get(
            "banned_patterns", ["\\u2014", "\\u2013"])
    compiled = [re.compile(p) for p in patterns]
    exclude = exclude or []
    if paths:
        candidates = []
        for rel in paths:
            candidates.extend(_tree_files(root, rel))
    else:
        candidates = sorted(
            p.relative_to(root).as_posix()
            for p in root.rglob("*")
            if p.is_file() and not p.is_symlink()
            and not (set(p.relative_to(root).parts) & SKIP_DIRS))
    findings = []
    for rel in sorted(set(candidates)):
        if not _is_prose(rel):
            continue
        if any(rel == ex or rel.startswith(ex.rstrip("/") + "/")
               for ex in exclude):
            continue
        try:
            text = (root / rel).read_text(errors="strict")
        except (OSError, UnicodeDecodeError):
            continue  # binary or unreadable: not prose we can judge
        for number, line in _prose_lines(rel, text):
            for pattern in compiled:
                match = pattern.search(line)
                if match:
                    excerpt = pattern.sub("[banned]", line.strip())[:120]
                    findings.append({"file": rel, "line": number,
                                     "pattern": pattern.pattern,
                                     "excerpt": excerpt})
    return findings


def cmd_writing_scan(args):
    root = Path(args.root)
    config = config_for_root(root)["writing"]
    if not config.get("enabled", True):
        print("writing-scan: disabled in qa.toml [writing].")
        return 0
    findings = scan_writing(
        root,
        patterns=config.get("banned_patterns"),
        paths=args.paths or config.get("paths") or None,
        exclude=config.get("exclude"))
    if not findings:
        print("writing-scan: prose clean, banned pattern count zero.")
        return 0
    print(f"writing-scan: {len(findings)} banned pattern(s) in prose. "
          "Refused. Fix each line, then re-run:")
    for finding in findings:
        print(f"  {finding['file']}:{finding['line']}: "
              f"{finding['excerpt']}")
    return 1


# ----------------------------------------------------------------- check

def flag_env(names, mode):
    env = {"QA_FLAGS_MODE": mode}
    for name in names:
        key = "QA_FLAG_" + re.sub(r"[^A-Z0-9]", "_", name.upper())
        env[key] = "true" if mode == "on" else "false"
    return env


def run_check(root, flag_mode="both", runner=subprocess.run):
    """Run the configured test command once per flag setting.
    Returns 0 only if every run passed."""
    root = Path(root)
    config = config_for_root(root)
    command = config["test"]["command"]
    names = config["flags"].get("names", [])
    modes = ["off", "on"] if flag_mode == "both" and names else \
        [flag_mode if flag_mode in ("off", "on") else "off"]
    failures = 0
    for mode in modes:
        env = dict(os.environ, **flag_env(names, mode))
        env["PYTHONPATH"] = str(root.resolve()) + os.pathsep + env.get("PYTHONPATH", "")
        print(f"== check: flags {mode} ==")
        print(f"$ {command if isinstance(command, str) else ' '.join(command)}")
        result = runner(command, shell=isinstance(command, str),
                        cwd=root, env=env)
        if result.returncode != 0:
            failures += 1
            print(f"FAILED (flags {mode}, exit {result.returncode})")
        else:
            print(f"passed (flags {mode})")
    return 1 if failures else 0


def cmd_check(args):
    result = run_check(args.root, flag_mode=args.flag_mode)
    config = config_for_root(args.root)["writing"]
    if config.get("enabled", True):
        findings = scan_writing(args.root,
                                patterns=config.get("banned_patterns"),
                                paths=config.get("paths") or None,
                                exclude=config.get("exclude"))
        if findings:
            print(f"writing-scan: {len(findings)} banned pattern(s) in prose:")
            for f in findings:
                print(f"  {f['file']}:{f['line']}: {f['excerpt']}")
            result = 1
        else:
            print("writing-scan: prose clean.")
    return result


# ------------------------------------------------------------- QA role
# The active QA-staff functions: plan, triage, verify a fix, report.
# Deterministic parts live here; judgement calls are structured for the
# agent skill playbook (skills/qa-enforcement/SKILL.md) to execute.

HIGH_RISK = ("auth", "pay", "billing", "security", "crypto", "password",
             "token", "session", "migration", "schema", "delete", "money")

def build_test_plan(changed, test_map=None):
    """Risk-based test plan from changed files."""
    test_map = test_map or {}
    lines = ["# QA test plan", ""]
    risky = [c for c in changed if any(k in c.lower() for k in HIGH_RISK)]
    lines.append(f"Risk: {'HIGH' if risky else 'normal'} "
                 f"({len(changed)} changed file(s)"
                 + (f", high-risk: {', '.join(risky)}" if risky else "") + ")")
    lines += ["", "## Run first (affected tests)"]
    if test_map and "modules" not in test_map:  # accept {src: [tests]} shorthand
        test_map = {"modules": test_map,
                    "tests": {t: [] for ts in test_map.values() for t in ts}}
    affected = affected_tests(test_map, changed) if test_map else []
    lines += [f"- {t}" for t in affected] or ["- (no map yet: run test-map, then affected)"]
    lines += ["", "## Always",
              "- Full suite, flags off and flags on, before merge",
              "- weaken-scan on the diff",
              "- writing-scan on prose surfaces (banned patterns, code exempt)",
              "- Baseline comparison: only new failures count against this change"]
    if risky:
        lines += ["", "## High-risk additions",
                  "- Negative/abuse cases for the high-risk paths above",
                  "- Separate reviewer writes new tests; implementer tests are not proof",
                  "- Property-based tests where a rule can be stated"]
    lines += ["", "## Sign-off",
              "- Failing-then-passing proof for every bug fix (verify-fix)",
              "- QA report with verdict, severity and next action (report)"]
    return "\n".join(lines) + "\n"

def triage_log(log_text):
    """Classify failures: real bug vs flaky/environment vs stale expectation."""
    import re
    out, current = [], None
    for line in log_text.splitlines():
        m = re.match(r"(FAIL|ERROR):\s+(\S+)", line)
        if m:
            current = {"test": m.group(2), "evidence": line.strip()}
            out.append(current)
        elif current and ("Error" in line or "assert" in line.lower()):
            current["evidence"] += " | " + line.strip()
    for r in out:
        e = r["evidence"].lower()
        if any(k in e for k in ("timeout", "timed out", "connection", "network",
                                "temporarily", "rate limit", "429", "503")):
            r["kind"], r["severity"] = "flaky-or-environment", "medium"
            r["next_action"] = "re-run once in isolation; if it passes, quarantine with owner+expiry, never retry-until-green"
        elif "snapshot" in e or "golden" in e:
            r["kind"], r["severity"] = "stale-expectation-candidate", "medium"
            r["next_action"] = "human/agent reviewer confirms intended change, then update expectation with Test-change-reason"
        else:
            r["kind"], r["severity"] = "real-bug-candidate", "high"
            r["next_action"] = "treat as regression: bisect to the change, failing test first, then fix"
    return out

def verify_fix(command, setup=None, runner=subprocess.run):
    """Failing-then-passing proof: command must fail, setup applies fix, pass."""
    before = runner(command, shell=True, capture_output=True, text=True)
    if setup:
        setup()
    after = runner(command, shell=True, capture_output=True, text=True)
    return {"failed_before": before.returncode != 0,
            "passed_after": after.returncode == 0,
            "before_exit": before.returncode, "after_exit": after.returncode}

def build_qa_report(suite=None, triage=None, gate="unknown", drift="unknown", writing=0):
    suite, triage = suite or {}, triage or []
    failed = suite.get("failed", len(triage))
    verdict = "SHIP" if failed == 0 and gate != "refused" and not writing else "DO NOT SHIP"
    lines = ["# QA report", "", f"## Verdict: {verdict}", "",
             f"- Suite: {suite.get('passed', '?')} passed, {failed} failed",
             f"- Merge gate: {gate}", f"- Drift: {drift}",
             f"- Writing: {writing} banned pattern(s) in prose", "",
             "## What broke"]
    if triage:
        for r in triage:
            lines.append(f"- {r['test']}: {r['kind']}. Severity: {r.get('severity','?')}"
                         f"\n  Evidence: {r.get('evidence','')}"
                         f"\n  Next action: {r.get('next_action','')}")
    else:
        lines.append("- Nothing. Suite green.")
    lines += ["", "## Next action",
              "- Merge through the gate." if verdict == "SHIP"
              else "- Fix or quarantine per triage above; re-run full suite both flag settings; then re-report."]
    return "\n".join(lines) + "\n"

def cmd_plan(args):
    test_map = {}
    mp = Path(args.root) / "qa-test-map.json"
    if mp.exists():
        test_map = json.loads(mp.read_text())
    print(build_test_plan(args.changed, test_map), end="")
    return 0

def cmd_triage(args):
    text = Path(args.log).read_text() if args.log else sys.stdin.read()
    rows = triage_log(text)
    for r in rows:
        print(f"{r['test']}: {r['kind']} (severity {r['severity']}): {r['next_action']}")
    if not rows:
        print("No failures found in log.")
    return 1 if any(r["kind"] == "real-bug-candidate" for r in rows) else 0

def cmd_report(args):
    triage = triage_log(Path(args.log).read_text()) if args.log else []
    suite = {"passed": args.passed, "failed": args.failed} if args.failed is not None else {}
    writing = args.writing
    if writing is None and args.root:
        cfg = config_for_root(args.root)["writing"]
        writing = len(scan_writing(args.root,
                                   patterns=cfg.get("banned_patterns"),
                                   paths=cfg.get("paths") or None,
                                   exclude=cfg.get("exclude"))) \
            if cfg.get("enabled", True) else 0
    text = build_qa_report(suite, triage, gate=args.gate, drift=args.drift,
                           writing=writing or 0)
    if args.out:
        Path(args.out).write_text(text)
    print(text, end="")
    return 0 if "DO NOT SHIP" not in text else 1

def cmd_verify_fix(args):
    # Two-phase proof across a fix the caller applies between runs is the
    # skill's job; here: --before-cmd must fail, --after-cmd must pass.
    before = subprocess.run(args.before_cmd, shell=True, capture_output=True, text=True)
    after = subprocess.run(args.after_cmd, shell=True, capture_output=True, text=True)
    ok = before.returncode != 0 and after.returncode == 0
    print(f"before exit {before.returncode} (want non-zero), "
          f"after exit {after.returncode} (want 0): {'PROVEN' if ok else 'NOT PROVEN'}")
    return 0 if ok else 1

# ------------------------------------------------------------------- cli

def build_parser():
    parser = argparse.ArgumentParser(
        prog="qa_enforcement.py",
        description="Merge gates, drift checks and affected-test selection "
                    "without paid GitHub features.")
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("init", "adopt"):
        p = sub.add_parser(name, help="scaffold QA files into a repo")
        p.add_argument("target", nargs="?", default=".")
        p.add_argument("--force", action="store_true",
                       help="overwrite existing differing files")
        p.set_defaults(func=cmd_init)

    p = sub.add_parser("merge-gate",
                       help="refuse merge unless CI is green on the head commit")
    p.add_argument("--repo", help="owner/name, used with --pr via the gh CLI")
    p.add_argument("--pr", type=int)
    p.add_argument("--checks-file", help="local mode: JSON check data")
    p.add_argument("--head", help="head commit SHA for local mode")
    p.add_argument("--execute", action="store_true",
                   help="actually merge via gh once the gate passes")
    p.add_argument("--merge-method", choices=["merge", "squash", "rebase"],
                   default="merge")
    p.add_argument("--require", action="append", default=[],
                   help="required check name (repeatable)")
    p.set_defaults(func=cmd_merge_gate)

    p = sub.add_parser("drift", help="compare a live dir against the repo")
    p.add_argument("--live", required=True)
    p.add_argument("--repo", default=".")
    p.set_defaults(func=cmd_drift)

    p = sub.add_parser("test-map", help="write qa-test-map.json")
    p.add_argument("--root", default=".")
    p.add_argument("--out")
    p.set_defaults(func=cmd_test_map)

    p = sub.add_parser("affected", help="list tests impacted by changed files")
    p.add_argument("--root", default=".")
    p.add_argument("--changed", nargs="+", required=True)
    p.set_defaults(func=cmd_affected)

    p = sub.add_parser("weaken-scan",
                       help="fail if a diff weakens tests without a named reason")
    p.add_argument("--diff-file", help="unified diff file, or - for stdin")
    p.add_argument("--base", help="git ref to diff against HEAD")
    p.add_argument("--message", help="PR body / commit message text")
    p.add_argument("--message-file")
    p.add_argument("--root", default=".")
    p.set_defaults(func=cmd_weaken_scan)

    p = sub.add_parser("check", help="run the configured test command")
    p.add_argument("--root", default=".")
    p.add_argument("--flag-mode", choices=["both", "off", "on"], default="both")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("writing-scan",
                       help="refuse banned patterns in prose surfaces, code exempt")
    p.add_argument("--root", default=".")
    p.add_argument("--paths", nargs="+",
                   help="limit scan to these files or directories")
    p.set_defaults(func=cmd_writing_scan)

    p = sub.add_parser("plan", help="risk-based QA test plan from changed files")
    p.add_argument("--root", default=".")
    p.add_argument("--changed", nargs="+", required=True)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("triage", help="classify failures in a test log")
    p.add_argument("--log", help="log file, default stdin")
    p.set_defaults(func=cmd_triage)

    p = sub.add_parser("report", help="QA-lead report with verdict")
    p.add_argument("--log")
    p.add_argument("--passed", type=int)
    p.add_argument("--failed", type=int)
    p.add_argument("--gate", default="unknown")
    p.add_argument("--drift", default="unknown")
    p.add_argument("--writing", type=int,
                   help="banned prose pattern count; default scans --root")
    p.add_argument("--root", help="scan this root for writing findings")
    p.add_argument("--out")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("verify-fix", help="failing-then-passing proof")
    p.add_argument("--before-cmd", required=True)
    p.add_argument("--after-cmd", required=True)
    p.set_defaults(func=cmd_verify_fix)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (OSError, RuntimeError, json.JSONDecodeError, tomllib.TOMLDecodeError, TypeError, AttributeError, UnicodeDecodeError, subprocess.CalledProcessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

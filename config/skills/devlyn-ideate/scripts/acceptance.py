#!/usr/bin/env python3
"""Loop acceptance: derive a task result from its committed source and evidence.

`run` executes the declared checks on the committed candidate; the executor may
call it before review. `accept` derives the drain result: it binds the contract,
requires the owned committed source, reuses the intact outcomes of a wholly clean
runner result for the same source and contract, executes the rest, evaluates
file/diff guards, confirms the source is unchanged and checks review records. A
malformed executor record fails acceptance with its reason. An executor's summary
verdict is never evidence. Protocol: ../references/loop.md; submission and review
records: ../references/executor.md.
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import runpy
import subprocess
import sys
import tempfile
import unittest

SKILLS = Path(__file__).resolve().parents[2]
LOOP_DIR = ".devlyn/loop"
QUEUE = "docs/specs/queue.md"
SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
PARKED = "parked"  # The executor hands the task back for a fresh run; see sole_causes.
BLOCKERS = ("failed", "needs-review", PARKED)
INFRASTRUCTURE = "blocked-infrastructure"  # Earlier instructions offered it; see sole_causes.
REVIEW_KEYS = {"schema_version", "kind", "task", "engine", "model", "source_sha", "contract_sha256",
               "expected_sha256", "requirements", "findings"}
# findings, cleanup, handoff and summary are unread; allow them so earlier-template submissions validate.
SUBMISSION_KEYS = {"schema_version", "task", "source_sha", "runner_results", "reviews", "findings", "cleanup",
                   "handoff", "assumptions", "record", "blockers", "summary"}
PACKET_KEYS = {"task", "worktree", "branch", "inputs_sha", "allocation_base", "contract", "expected", "meta",
               "requirements", "review_requirements"}


class AcceptanceError(Exception):
    pass


@functools.lru_cache(maxsize=None)
def shared(name):
    return runpy.run_path(str(SKILLS / "_shared" / f"{name}.py"))


def git(work, *args, ok=(0,)):
    result = subprocess.run(["git", "-C", str(work), *args], capture_output=True)
    if result.returncode not in ok:
        raise AcceptanceError(f"git {' '.join(args[:2])}: {result.stderr.decode('utf-8', 'replace').strip()}")
    return result


def text(work, *args):
    return git(work, *args).stdout.decode("utf-8").strip()


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def read_json(path):
    try:
        return shared("expected-contract")["loads_strict_json"](Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise AcceptanceError(f"{path}: {exc}") from exc


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def write_json(path, value):
    atomic_write(path, (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"))


def load_packet(path):
    packet = read_json(path)
    if not isinstance(packet, dict) or PACKET_KEYS - set(packet):
        raise AcceptanceError(f"{path}: task packet lacks {sorted(PACKET_KEYS - set(packet if isinstance(packet, dict) else {}))}")
    helper = shared("harness-store")
    try:
        helper["verify_packet"](packet, path, SKILLS)
    except (helper["HarnessError"], OSError) as exc:
        raise AcceptanceError(str(exc)) from exc
    return packet


def contract_digests(packet):
    return {key: packet[key]["sha256"] for key in ("contract", "expected", "meta")}


def relative(work, path):
    return Path(path).resolve().relative_to(Path(work).resolve()).as_posix()


def evidence_file(work, path, under=LOOP_DIR):
    candidate = Path(path) if Path(path).is_absolute() else Path(work) / path
    resolved = candidate.resolve()
    if not resolved.is_relative_to((Path(work) / under).resolve()) or not resolved.is_file():
        raise AcceptanceError(f"evidence must be a file under {under} in the task worktree: {path}")
    return resolved


def bound_contract(packet):
    """Return the committed expected contract after checking every input against the packet digests."""
    work = Path(packet["worktree"])
    raw = {}
    for key in ("contract", "expected", "meta"):
        rel = relative(work, packet[key]["path"])
        raw[key] = git(work, "show", f"{packet['inputs_sha']}:{rel}").stdout
        if sha256(raw[key]) != packet[key]["sha256"]:
            raise AcceptanceError(f"{rel} at the inputs commit differs from the task packet")
    contract = shared("expected-contract")
    try:
        expected = contract["loads_strict_json"](raw["expected"].decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise AcceptanceError(f"expected contract: {exc}") from exc
    error = contract["validate_expected_shape"](expected)
    if error:
        raise AcceptanceError(f"expected contract: {error}")
    return expected


def source_problems(packet, source):
    """The candidate must be the owned task commit, descend from the inputs, leave them untouched and be clean."""
    work = Path(packet["worktree"])
    if not SHA_RE.fullmatch(source) or git(work, "cat-file", "-e", source + "^{commit}", ok=(0, 1, 128)).returncode:
        return [f"candidate {source!r} is not a commit"]
    problems = []
    head = git(work, "symbolic-ref", "-q", "HEAD", ok=(0, 1)).stdout.decode("utf-8").strip()
    branch = text(work, "rev-parse", "refs/heads/" + packet["branch"])
    if (source, head) != (branch, "refs/heads/" + packet["branch"]):
        problems.append(f"candidate {source} is not the owned task commit checked out on its branch (branch {branch}, HEAD {head or 'detached'})")
    if git(work, "merge-base", "--is-ancestor", packet["inputs_sha"], source, ok=(0, 1)).returncode:
        problems.append(f"candidate {source} does not descend from the committed inputs")
    else:
        package = relative(work, packet["meta"]["path"]).rpartition("/")[0] + "/"
        edits = [path for path in changed_paths(work, packet["inputs_sha"], source) if path == QUEUE or path.startswith(package)]
        if edits:
            problems.append("candidate edits loop inputs: " + ", ".join(edits))
    if dirty := git(work, "status", "--porcelain", "--untracked-files=all").stdout.decode("utf-8", "replace").splitlines():
        problems.append("worktree has uncommitted or untracked changes (undeclared source delta): " + ", ".join(line[3:] for line in dirty))
    return problems


def changed_paths(work, old, new):
    raw = git(work, "diff", "--name-only", "-z", "--no-renames", old, new).stdout
    return [path.decode("utf-8", "surrogateescape") for path in raw.split(b"\0") if path]


def evaluate(command, outcome, combined):
    if outcome["kind"] != "exit":
        return False, outcome["kind"]
    expected_exit = command.get("exit_code", 0)
    if outcome["exit_code"] != expected_exit:
        return False, f"exit {outcome['exit_code']}, expected {expected_exit}"
    missing = [value for value in command.get("stdout_contains", []) if value.encode("utf-8") not in combined]
    if missing:
        return False, f"output lacks {missing!r}"
    found = [value for value in command.get("stdout_not_contains", []) if value.encode("utf-8") in combined]
    if found:
        return False, f"output contains forbidden {found!r}"
    return True, None


def execute(work, command, index, run_dir):
    helper = shared("platform-support")
    timeout = shared("expected-contract")["verification_timeout_sec"](command)
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}  # A Python check would leave __pycache__/ in the source it checks.
    paths = {name: run_dir / f"cmd-{index}.{name}" for name in ("stdout", "stderr")}
    # The check writes live files; its evidence is a new copy made once its tree was ended. No process of the check
    # holds an evidence file, so none that teardown could not end changes what is hashed.
    live = {name: path.with_name(path.name + ".live") for name, path in paths.items()}
    try:
        with live["stdout"].open("xb", buffering=0) as out, live["stderr"].open("xb", buffering=0) as err:
            try:
                if "argv" in command:
                    argv = helper["native_argv"](command["argv"], cwd=work)
                elif os.name == "nt":  # cmd.exe as shell=True runs it, the command line passed verbatim.
                    comspec = os.environ.get("ComSpec") or os.path.join(os.environ.get("SystemRoot", ""), "System32", "cmd.exe")
                    if not os.path.isabs(comspec):  # A relative shell would resolve inside the worktree under check.
                        raise FileNotFoundError("shell not found: neither %ComSpec% nor %SystemRoot% is set")
                    argv = f'"{comspec}" /c "{command["cmd"]}"'
                else:
                    argv = ["/bin/sh", "-c", command["cmd"]]
                # Its own session or job, ended whole before its output is copied: a process the check leaves behind
                # could otherwise change the worktree under later checks.
                code = helper["run_process"](argv, subprocess.DEVNULL, timeout, on_timeout=None, cwd=work, env=env, stdout=out, stderr=err)
                outcome = ({"kind": "timeout", "timeout_sec": timeout} if code is None else {"kind": "exit", "exit_code": code}
                           if code >= 0 else {"kind": "signal", "signal": -code})
            except OSError as exc:
                err.write(str(exc).encode("utf-8"))
                outcome = {"kind": "spawn_error", "error": str(exc)}
    except SystemExit:  # A signal ended the run: the live files go too, and one that cannot does not change its exit.
        for path in live.values():
            try:
                path.unlink()
            except OSError as exc:
                print(f"cannot remove {path.name}: {exc}", file=sys.stderr)
        raise
    raw = {name: path.read_bytes() for name, path in live.items()}
    for path in live.values():
        try:
            path.unlink()
        except OSError as exc:  # On Windows, while a process still holds it open.
            error = f"cannot remove {path.name}: {exc}"
            raw["stderr"] += error.encode("utf-8")
            outcome = {"kind": "spawn_error", "error": error}
    record = {"index": index, "outcome": outcome}
    for name, data in raw.items():
        with paths[name].open("xb") as stream:
            stream.write(data)
        record[name] = {"path": relative(work, paths[name]), "sha256": sha256(data), "bytes": len(data)}
    record["passed"], record["reason"] = evaluate(command, outcome, raw["stdout"] + raw["stderr"])
    return record


def new_run_dir(work):
    runs = Path(work) / LOOP_DIR / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    number = 1 + max((int(path.name) for path in runs.iterdir() if path.name.isdigit()), default=0)
    run_dir = runs / str(number)
    run_dir.mkdir()
    return run_dir


def intact(work, record):
    try:
        return all(sha256(evidence_file(work, record[name]["path"]).read_bytes()) == record[name]["sha256"]
                   for name in ("stdout", "stderr"))
    except (AcceptanceError, KeyError, TypeError, OSError):
        return False


def reusable(packet, source, paths):
    """Passed outcomes of wholly clean runner results (no reasons, so no failed check or source change during
    the checks) for this exact source and contract, with intact raw streams."""
    work = Path(packet["worktree"])
    reused = {}
    for path in paths:
        result_path = evidence_file(work, path)
        result = read_json(result_path)
        if not isinstance(result, dict) or (result.get("kind"), result.get("task"), result.get("source_sha"), result.get("contract"),
                                            result.get("reasons")) != ("loop-checks", packet["task"], source, contract_digests(packet), []):
            continue
        records = result.get("commands")
        if not isinstance(records, list) or not all(isinstance(record, dict) and type(record.get("index")) is int for record in records):
            raise AcceptanceError(f"runner result {relative(work, result_path)} has malformed command records")
        for record in records:
            if record.get("passed") is True and intact(work, record):
                reused.setdefault(record["index"], dict(record, reused_from=relative(work, result_path)))
    return reused


def run_checks(packet, expected, reused):
    work = Path(packet["worktree"])
    records, run_dir = [], None
    for index, command in enumerate(expected.get("verification_commands", [])):
        if index in reused:
            records.append(reused[index])
            continue
        run_dir = run_dir or new_run_dir(work)
        records.append(execute(work, command, index, run_dir))
    for record, command in zip(records, expected.get("verification_commands", [])):
        record["command"] = {key: command[key] for key in ("cmd", "argv") if key in command}
        record["contract_refs"] = command.get("contract_refs", [])
    return records, run_dir


def guard_results(packet, expected, source):
    work, inputs = Path(packet["worktree"]), packet["inputs_sha"]
    contract = shared("expected-contract")
    diff = git(work, "diff", "--no-color", "--no-ext-diff", inputs, source).stdout.decode("utf-8", "surrogateescape")
    changed = set(changed_paths(work, inputs, source))
    results = []
    for index, pattern in enumerate(expected.get("forbidden_patterns", [])):
        try:
            matched = re.search(pattern["pattern"], contract["slice_diff_to_files"](diff, pattern.get("files") or [])) is not None
        except re.error as exc:
            raise AcceptanceError(f"forbidden_patterns/{index} is not a valid regex: {exc}") from exc
        results.append({"rule": f"forbidden_patterns/{index}", "subject": pattern["description"], "passed": not matched,
                        "blocking": pattern["severity"] == "disqualifier"})
    for path in expected.get("required_files", []):
        present = git(work, "cat-file", "-t", f"{source}:{path}", ok=(0, 1, 128)).stdout == b"blob\n"  # A directory is a tree.
        results.append({"rule": "required_files", "subject": path, "passed": present, "blocking": True})
    for path in expected.get("forbidden_files", []):
        results.append({"rule": "forbidden_files", "subject": path, "passed": path not in changed, "blocking": True})
    limit = expected.get("max_deps_added", 0)
    try:
        before = dependency_names(work, inputs)
    except ValueError as exc:
        subject, passed = (f"inputs package.json at {inputs} unreadable; limit cannot apply. "
                           f"Fix base: regular npm-valid file; start a new loop. {exc}"), False
    else:
        try:
            added = len(dependency_names(work, source) - before)
            subject, passed = f"{added} added, limit {limit}", added <= limit
        except ValueError as exc:
            subject, passed = f"candidate package.json at {source} is invalid; fix it in the candidate. {exc}", False
    results.append({"rule": "max_deps_added", "subject": subject, "passed": passed, "blocking": True})
    return results


def dependency_names(work, commit):
    """Package names under dependencies and devDependencies of the root package.json at `commit`; a missing file has none."""
    entry = git(work, "ls-tree", commit, "--", "package.json").stdout
    if not entry:
        return set()
    mode, kind, _ = entry.split(maxsplit=2)
    if mode not in (b"100644", b"100755") or kind != b"blob":
        kind = "symlink" if mode == b"120000" else "gitlink" if mode == b"160000" else kind.decode("ascii")
        if mode == b"120000":
            target = git(work, "show", f"{commit}:package.json").stdout.decode("utf-8", "backslashreplace")
            kind += f" to {target!r}"
        raise ValueError(f"{kind} (mode {mode.decode('ascii')}); expected a regular file")
    try:
        # Read as npm reads it: a leading BOM is ignored, a duplicate key's last value wins, a null section is empty and
        # NaN or Infinity is invalid.
        data = json.loads(git(work, "show", f"{commit}:package.json").stdout.decode("utf-8-sig"),
                          parse_constant=shared("expected-contract")["reject_json_constant"])
        sections = [data.get(key) or {} for key in ("dependencies", "devDependencies")] if isinstance(data, dict) else [None]
        if not all(isinstance(section, dict) for section in sections):
            raise ValueError("it must be an object whose dependencies and devDependencies are objects")
    except ValueError as exc:
        raise ValueError(f"package.json at {commit} is invalid: {exc}") from exc
    return {name for section in sections for name in section}


def covers_later(packet, record, source):
    """Whether a clean review also covers a later source: no binding finding of it was repaired, and the commits since then
    settle its other findings. That they do nothing else is the executor's statement, as each disposition is."""
    reviewed, findings = record["source_sha"], record["findings"]
    return (isinstance(reviewed, str) and SHA_RE.fullmatch(reviewed) is not None
            and all(f["disposition"] == "rejected" for f in findings if f["binding"])
            and any(f["disposition"] == "resolved" for f in findings if not f["binding"])
            and git(Path(packet["worktree"]), "merge-base", "--is-ancestor", reviewed, source, ok=(0, 1, 128)).returncode == 0)


def review_problem(packet, record, source):
    """(problem, malformed): a malformed record fails acceptance; a well-formed record bound elsewhere does not count.
    Keys acceptance does not read are ignored: every key a blocking decision reads is required."""
    if not isinstance(record, dict) or not REVIEW_KEYS <= set(record):
        return f"review record keys must include {sorted(REVIEW_KEYS)}", True
    if (record["schema_version"], record["kind"]) != (1, "devlyn-review"):
        return "review record is not a schema 1 devlyn-review", True
    if not all(isinstance(record[key], str) and record[key].strip() for key in ("engine", "model")):
        return "review record must name its engine and model", True
    if not isinstance(record["requirements"], list) or not all(req in packet["requirements"] for req in record["requirements"]):
        return "review requirements must name task requirement IDs", True
    findings = record["findings"]
    if not isinstance(findings, list) or not all(
            isinstance(f, dict) and {"id", "binding", "disposition"} <= set(f) and isinstance(f["id"], str)
            and isinstance(f["binding"], bool) and f["disposition"] in ("open", "resolved", "rejected")
            and (f["disposition"] != "rejected" or (isinstance(f.get("reason"), str) and f["reason"].strip()))
            for f in findings):
        return "findings need id, boolean binding and disposition open|resolved|rejected (rejected needs a reason)", True
    if record["task"] != packet["task"]:
        return f"review is for task {record['task']!r}, not {packet['task']}", False
    if record["source_sha"] != source and not covers_later(packet, record, source):
        return f"review is bound to source {record['source_sha']}, not {source}", False
    if (record["contract_sha256"], record["expected_sha256"]) != (packet["contract"]["sha256"], packet["expected"]["sha256"]):
        return "review is bound to a different contract", False
    return None, False


def review_results(packet, paths, source):
    work = Path(packet["worktree"])
    counted, ignored = [], []
    for path in paths:
        try:
            record_path = evidence_file(work, path, ".devlyn")
            raw = record_path.read_bytes()
            record = shared("expected-contract")["loads_strict_json"](raw.decode("utf-8"))
            problem, malformed = review_problem(packet, record, source)
        except (AcceptanceError, OSError, UnicodeError, ValueError) as exc:
            problem, malformed = str(exc), True
        if malformed:
            raise AcceptanceError(f"malformed review record {path}: {problem}")
        if problem:
            ignored.append({"path": str(path), "reason": problem})
            continue
        counted.append({"path": relative(work, record_path), "sha256": sha256(raw), "engine": record["engine"],
                        "model": record["model"], "source_sha": record["source_sha"], "requirements": record["requirements"],
                        "open_binding_findings": [f["id"] for f in record["findings"] if f["binding"] and f["disposition"] == "open"]})
    return counted, ignored


def check_submission(packet, submission):
    if not isinstance(submission, dict) or not {"schema_version", "task", "source_sha"} <= set(submission) <= SUBMISSION_KEYS:
        raise AcceptanceError(f"submission keys must include schema_version, task, source_sha and stay within {sorted(SUBMISSION_KEYS)}")
    if (submission["schema_version"], submission["task"]) != (1, packet["task"]) or not isinstance(submission["source_sha"], str):
        raise AcceptanceError("submission is not schema 1 for this task with a string source_sha")
    for key in ("runner_results", "reviews", "assumptions", "record"):
        value = submission.get(key, [])
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise AcceptanceError(f"submission {key} must be a list of strings")
    blockers = submission.get("blockers", [])
    if not isinstance(blockers, list) or not all(
            isinstance(b, dict) and {"kind", "detail"} <= set(b) and b["kind"] in (*BLOCKERS, INFRASTRUCTURE)
            and isinstance(b["detail"], str) and b["detail"].strip() for b in blockers):
        raise AcceptanceError(f"submission blockers must include {{kind, detail}} with kind in {sorted(BLOCKERS)}")


def sole_causes(packet, path, kind):
    """The details of an otherwise valid submission whose blockers are all of `kind`, else None. The drain runs the task
    again after an infrastructure or a parked one; with any other blocker it fails."""
    try:
        submission = read_json(path)
        blockers = submission.get("blockers") if isinstance(submission, dict) else None
        if not isinstance(blockers, list) or not blockers or not all(
                isinstance(b, dict) and b.get("kind") == kind for b in blockers):
            return None
        check_submission(packet, submission)
    except AcceptanceError:
        return None
    return [b["detail"] for b in blockers]


def result_shell(packet, kind, source):
    return {"schema_version": 1, "kind": kind, "task": packet["task"], "source_sha": source,
            "inputs_sha": packet["inputs_sha"], "allocation_base": packet["allocation_base"],
            "contract": contract_digests(packet), "commands": [], "guards": []}


def check_reasons(result):
    reasons = [f"failed: command {r['index']} ({', '.join(r['contract_refs']) or 'no refs'}) {r['reason']}"
               for r in result["commands"] if not r["passed"]]
    return reasons + [f"failed: guard {g['rule']} {g['subject']}" for g in result["guards"] if g["blocking"] and not g["passed"]]


def run(packet_path, source=None):
    """Executor-side runner: checks on the committed candidate, before review."""
    packet = load_packet(packet_path)
    work = Path(packet["worktree"])
    source = source or text(work, "rev-parse", "HEAD")
    expected = bound_contract(packet)
    problems = source_problems(packet, source)
    if problems:
        raise AcceptanceError("; ".join(problems))
    result = result_shell(packet, "loop-checks", source)
    result["commands"], run_dir = run_checks(packet, expected, {})
    result["guards"] = guard_results(packet, expected, source)
    result["reasons"] = check_reasons(result) + [f"failed: source changed during checks: {p}" for p in source_problems(packet, source)]
    path = (run_dir or new_run_dir(work)) / "result.json"
    write_json(path, result)
    return path, result


def accept(packet_path, submission_path, failure=None):
    """Drain-side derivation; writes .devlyn/loop/acceptance.json for task-complete custody. A drain-recorded
    `failure` (changed inputs, an unobservable interrupted execution) fails the task without its submission."""
    packet = load_packet(packet_path)
    work = Path(packet["worktree"])
    result = result_shell(packet, "loop", text(work, "rev-parse", "refs/heads/" + packet["branch"]))
    result.update(reviews=[], ignored_reviews=[], assumptions=[], reasons=[failure] if failure else [])
    try:
        if not failure:
            submission = read_json(submission_path)
            check_submission(packet, submission)
            result.update(assumptions=submission.get("assumptions", []), record=submission.get("record", []))
            if submission.get("blockers"):
                result["reasons"] = [f"{b['kind']}: {b['detail']}" for b in submission["blockers"]]
            else:
                derive(packet, submission, result)
    except AcceptanceError as exc:
        result["reasons"].append(f"failed: {exc}")
    result["verdict"] = "FAILED" if result["reasons"] else "ACCEPTED"
    result["evidence"] = sorted({r[name]["path"] for r in result["commands"] for name in ("stdout", "stderr")}
                                | {review["path"] for review in result["reviews"]})
    write_json(work / LOOP_DIR / "acceptance.json", result)
    return result


def derive(packet, submission, result):
    source = submission["source_sha"]
    expected = bound_contract(packet)
    problems = source_problems(packet, source)
    if problems:
        result["reasons"] += [f"failed: {problem}" for problem in problems]
        return
    result["source_sha"] = source
    result["commands"], _ = run_checks(packet, expected, reusable(packet, source, submission.get("runner_results", [])))
    result["guards"] = guard_results(packet, expected, source)
    result["reasons"] += check_reasons(result)
    result["reasons"] += [f"failed: source changed during checks: {p}" for p in source_problems(packet, source)]
    result["reviews"], result["ignored_reviews"] = review_results(packet, submission.get("reviews", []), source)
    covered = {req for review in result["reviews"] for req in review["requirements"]}
    missing = [req for req in packet["review_requirements"] if req not in covered]
    if missing:
        result["reasons"].append("failed: required review coverage missing for " + ", ".join(missing))
    unresolved = [finding for review in result["reviews"] for finding in review["open_binding_findings"]]
    if unresolved:
        result["reasons"].append("failed: unresolved binding review findings " + ", ".join(unresolved))


class AcceptanceTests(unittest.TestCase):
    def macho_header(self):
        cpu = {"arm64": 0x0100000c, "x86_64": 0x01000007}[platform.machine()]
        return bytes.fromhex("cffaedfe") + cpu.to_bytes(4, "little") + bytes(24)

    def setUp(self):
        if sys.platform != "darwin" and os.name != "nt":
            # Darwin argv tests emulate an unquarantined script; Linux has a different xattr namespace.
            import errno
            from unittest import mock
            self.enterContext(mock.patch.object(errno, "ENOATTR", errno.ENODATA, create=True))
            self.enterContext(mock.patch.object(os, "getxattr", side_effect=OSError(errno.ENOATTR, "attribute absent")))
        self.temp = tempfile.TemporaryDirectory(prefix="devlyn-acceptance ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.work = self.root / "work tree"
        # A commit's detached automatic maintenance would still write into .git while a test reads the tree.
        (self.root / "gitconfig").write_text("[maintenance]\n\tauto = false\n", encoding="utf-8")
        env = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(self.root / "gitconfig"), "GIT_AUTHOR_NAME": "Fixture",
               "GIT_AUTHOR_EMAIL": "fixture@example.invalid", "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"}
        self.saved = {key: os.environ.get(key) for key in env}
        os.environ.update(env)
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in self.saved.items()])
        subprocess.run(["git", "init", "-q", "--initial-branch=main", str(self.work)], check=True)
        self.write(".gitignore", ".devlyn/\n")
        self.commit("base")
        self.g("switch", "-q", "-c", "devlyn/l/t")
        self.commands = [
            {"argv": [sys.executable, "-c", "import pathlib; print(pathlib.Path('product.txt').read_text())"],
             "stdout_contains": ["ready"], "contract_refs": ["R1"]},
            {"cmd": "echo shell-ok", "stdout_contains": ["shell-ok"], "contract_refs": ["R1"]},
        ]

    def g(self, *args):
        return text(self.work, *args)

    def write(self, rel, data):
        path = self.work / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding="utf-8")

    def commit(self, message):
        self.g("add", "-A")
        self.g("commit", "-q", "-m", message)
        return self.g("rev-parse", "HEAD")

    def test_fixture_commit_starts_no_automatic_maintenance(self):
        # Its detached child would still write into .git while a test reads the tree or cleanup removes it.
        from unittest import mock
        trace = self.root / "trace.json"
        with mock.patch.dict(os.environ, GIT_TRACE2_EVENT=str(trace)):
            self.g("commit", "-q", "--allow-empty", "-m", "traced")
        children = [line for line in trace.read_text(encoding="utf-8").splitlines() if '"event":"child_start"' in line]
        self.assertEqual(children, [])

    def inputs(self, expected=None, review=()):
        base = self.g("rev-parse", "HEAD")
        files = {"docs/specs/l/meta.md": "# meta\n", "docs/specs/l/t/spec.md": "# task R1 R2\n",
                 "docs/specs/l/t/spec.expected.json": json.dumps(expected or {"verification_commands": self.commands}),
                 QUEUE: "- [ ] l.t [T](docs/specs/l/t/spec.md)\n"}
        for rel, data in files.items():
            self.write(rel, data)
        inputs = self.commit("inputs")
        digest = {rel: sha256((self.work / rel).read_bytes()) for rel in files}
        self.packet = {"task": "l.t", "worktree": str(self.work), "branch": "devlyn/l/t", "inputs_sha": inputs, "allocation_base": base,
                       "contract": {"path": str(self.work / "docs/specs/l/t/spec.md"), "sha256": digest["docs/specs/l/t/spec.md"]},
                       "expected": {"path": str(self.work / "docs/specs/l/t/spec.expected.json"), "sha256": digest["docs/specs/l/t/spec.expected.json"]},
                       "meta": {"path": str(self.work / "docs/specs/l/meta.md"), "sha256": digest["docs/specs/l/meta.md"]},
                       "requirements": ["R1", "R2"], "review_requirements": list(review)}
        self.packet_path = self.root / "packet.json"
        self.packet_path.write_text(json.dumps(self.packet), encoding="utf-8")

    def product(self, body="ready"):
        self.write("product.txt", body)
        return self.commit("product")

    def review(self, source, name="review.json", **changes):
        record = {"schema_version": 1, "kind": "devlyn-review", "task": "l.t", "engine": "codex", "model": "fixture-model",
                  "source_sha": source, "contract_sha256": self.packet["contract"]["sha256"],
                  "expected_sha256": self.packet["expected"]["sha256"], "requirements": ["R2"], "findings": [], **changes}
        self.write(f".devlyn/reviews/{name}", json.dumps(record))
        return f".devlyn/reviews/{name}"

    def submit(self, source, **fields):
        path = self.root / "submission.json"
        path.write_text(json.dumps({"schema_version": 1, "task": "l.t", "source_sha": source, **fields}), encoding="utf-8")
        return accept(self.packet_path, path)

    def test_accepts_owned_source_with_checks_and_bound_review(self):
        self.inputs(review=["R2"])
        source = self.product()
        result = self.submit(source, reviews=[self.review(source)])
        self.assertEqual((result["verdict"], result["reasons"]), ("ACCEPTED", []))
        self.assertEqual(json.loads((self.work / LOOP_DIR / "acceptance.json").read_text(encoding="utf-8"))["source_sha"], source)
        self.assertIn(".devlyn/reviews/review.json", result["evidence"])
        for path in result["evidence"]:
            self.assertTrue((self.work / path).is_file(), path)

    def test_command_assertions_timeout_and_spawn_failure(self):
        python = sys.executable
        self.inputs({"verification_commands": [
            {"argv": [python, "-c", "raise SystemExit(3)"], "contract_refs": ["R1"]},
            {"argv": [python, "-c", "print('nope')"], "stdout_contains": ["yes"], "contract_refs": ["R1"]},
            {"argv": [python, "-c", "print('secret')"], "stdout_not_contains": ["secret"], "contract_refs": ["R1"]},
            {"argv": [python, "-c", "import time; time.sleep(5)"], "timeout_sec": 1, "contract_refs": ["R2"]},
            {"argv": ["devlyn-missing-binary-for-test"], "contract_refs": ["R2"]},
        ]})
        result = self.submit(self.product())
        self.assertEqual(result["verdict"], "FAILED")
        self.assertEqual([r["outcome"]["kind"] for r in result["commands"]], ["exit", "exit", "exit", "timeout", "spawn_error"])
        self.assertEqual([bool(r["reason"]) for r in result["commands"]], [True] * 5)
        self.assertIn("exit 3, expected 0", " ".join(result["reasons"]))
        self.assertTrue(all((self.work / r["stdout"]["path"]).is_file() for r in result["commands"]))

    def writer_tree(self, name, *, ignore_term=False, escape=False):
        """argv of a leader that starts a child writing ticks to a file and to its stdout (ignoring SIGTERM, or in a
        session of its own, when asked) and returns once the first tick and a release file exist; the ticks and release
        paths."""
        ticks, release, stop = (self.root / f"{name}.{suffix}" for suffix in ("ticks", "release", "stop"))
        child = ("import pathlib, signal, sys, time\n"
                 + ("signal.signal(signal.SIGTERM, signal.SIG_IGN)\n" if ignore_term else "")
                 + "ticks, stop = map(pathlib.Path, sys.argv[1:])\nwhile not stop.exists():\n"
                 "    ticks.write_text(str(time.monotonic_ns()))\n    print('tick', flush=True)\n    time.sleep(0.02)\n")
        leader = ("import pathlib, subprocess, sys, time\n"
                  f"subprocess.Popen([sys.executable, '-c', *sys.argv[1:4]], start_new_session={escape})\n"
                  "ticks, release = map(pathlib.Path, sys.argv[2:5:2])\n"
                  "while not (ticks.exists() and release.exists()):\n    time.sleep(0.01)\n")
        self.addCleanup(self.stop_tree, ticks, stop, release)
        return [sys.executable, "-c", leader, child, str(ticks), str(stop), str(release)], ticks, release

    def stop_tree(self, ticks, *files):
        """End a tree a failed run left behind before the temporary directory goes: its leader returns on the release
        file, its child on the stop file."""
        import time
        for path in files:
            path.touch()
        deadline = time.monotonic() + 5
        while ticks.exists() and time.monotonic() < deadline:
            before = ticks.read_bytes()
            time.sleep(0.05)
            if ticks.read_bytes() == before:
                break

    def assert_ended(self, ticks, record=None):
        """The ticks have stopped and the stdout evidence, if any, still has its recorded hash."""
        import time
        before = ticks.read_bytes()
        time.sleep(0.3)
        self.assertEqual(ticks.read_bytes(), before, "a process the check started is still writing")
        if record:
            stdout = (self.work / record["stdout"]["path"]).read_bytes()
            self.assertEqual((sha256(stdout), b"tick" in stdout), (record["stdout"]["sha256"], True))

    @unittest.skipIf(os.name == "nt", "a POSIX session; test-windows-portability.py covers the Windows job")
    def test_a_check_ends_with_every_process_it_started(self):
        """C5. Prediction: a check whose leader leaves a child writing ticks to a file and to its stdout is recorded as it
        ended (a timeout, or exit 0 for a leader that returns at once), and once execute returns the child is gone: the
        ticks stop and the stdout evidence still has its recorded hash. The check's clock stands still until the first
        tick, so a slow interpreter start cannot time it out before the child writes. `exit 124` is an exit with code
        124. Before: a timeout killed only the leader and a normal exit nothing, so the child kept writing, and because
        it held the pipes the leader's prompt exit 0 was recorded as a timeout."""
        import time
        from types import SimpleNamespace
        from unittest import mock
        scope = shared("platform-support")["run_process"].__globals__
        run_dir = new_run_dir(self.work)
        for index, (mode, seconds, outcome) in enumerate((("hang", 1, {"kind": "timeout", "timeout_sec": 1}),
                                                           ("exit", 30, {"kind": "exit", "exit_code": 0}))):
            with self.subTest(mode=mode):
                argv, ticks, release = self.writer_tree(mode)
                if mode == "exit":
                    release.touch()
                ready = []

                def monotonic():
                    if not ready and ticks.exists():
                        ready.append(time.monotonic())
                    return time.monotonic() - ready[0] if ready else 0.0
                with mock.patch.dict(scope, time=SimpleNamespace(monotonic=monotonic, sleep=time.sleep)):
                    record = execute(self.work, {"argv": argv, "timeout_sec": seconds}, index, run_dir)
                self.assertEqual(record["outcome"], outcome)
                self.assert_ended(ticks, record)
        record = execute(self.work, {"cmd": "exit 124", "exit_code": 124}, 2, run_dir)
        self.assertEqual((record["outcome"], record["passed"]), ({"kind": "exit", "exit_code": 124}, True))

    @unittest.skipIf(os.name == "nt", "a POSIX session; test-windows-portability.py covers the Windows job")
    def test_a_check_returns_once_a_writer_that_ignores_sigterm_is_gone(self):
        """C5 review. Prediction: a leader that exits at once, leaving a child that ignores SIGTERM and keeps writing,
        is recorded as exit 0 only once that child is gone (the 5 s grace, then SIGKILL): its ticks and the stdout
        evidence are stable when execute returns, also when SIGKILL takes effect a moment after killpg returned (kill
        only queues it; modelled here by sending it 0.5 s late). Before: execute returned as soon as SIGKILL was sent,
        while the writer still ran."""
        import contextlib
        import signal
        import threading
        from unittest import mock
        real, timers = os.killpg, []

        def late_kill(pgid, sig):
            if sig != signal.SIGKILL:
                return real(pgid, sig)

            def kill():
                with contextlib.suppress(ProcessLookupError):
                    real(pgid, sig)
            timers.append(threading.Timer(0.5, kill))
            timers[-1].start()
        argv, ticks, release = self.writer_tree("survivor", ignore_term=True)
        release.touch()
        with mock.patch.object(os, "killpg", late_kill):
            record = execute(self.work, {"argv": argv, "timeout_sec": 30}, 0, new_run_dir(self.work))
        self.assertEqual(record["outcome"], {"kind": "exit", "exit_code": 0})
        self.assert_ended(ticks, record)
        for timer in timers:
            timer.join()

    @unittest.skipIf(os.name == "nt", "a POSIX session; a Windows job has no breakaway")
    def test_a_process_that_left_the_session_cannot_change_the_evidence(self):
        """C5 review 2. Prediction: a check whose child leaves the session by its own setsid and keeps writing to its
        inherited stdout is recorded as exit 0; when execute returns, the stdout evidence has its recorded hash and keeps
        it while that child still writes, and no live file is left. Before: the evidence was the file the check wrote
        to, so the escaped child's writes landed in it after it was hashed."""
        import time
        argv, ticks, release = self.writer_tree("escaped", escape=True)
        release.touch()
        run_dir = new_run_dir(self.work)
        record = execute(self.work, {"argv": argv, "timeout_sec": 30}, 0, run_dir)
        self.assertEqual(record["outcome"], {"kind": "exit", "exit_code": 0})
        evidence, written = self.work / record["stdout"]["path"], ticks.read_bytes()
        self.assertEqual(sha256(evidence.read_bytes()), record["stdout"]["sha256"])
        deadline = time.monotonic() + 30
        while ticks.read_bytes() == written:
            self.assertLess(time.monotonic(), deadline, "the escaped child stopped writing, so nothing was tested")
            time.sleep(0.01)
        self.assertEqual(sha256(evidence.read_bytes()), record["stdout"]["sha256"])
        self.assertEqual(sorted(path.name for path in run_dir.iterdir()), ["cmd-0.stderr", "cmd-0.stdout"])

    def test_a_live_file_that_cannot_be_removed_fails_its_check(self):
        """C5 review 2. Prediction, with removal refused as Windows refuses a file a process still holds open: the check
        fails with an error naming that live file, which its stderr evidence also carries. Before: the check wrote its
        evidence directly, with no live file to leave behind."""
        from unittest import mock
        unlink = Path.unlink

        def refuse(path, *args, **kwargs):
            if path.name.endswith(".stdout.live"):
                raise PermissionError(13, "fixture: in use by another process", str(path))
            return unlink(path, *args, **kwargs)
        with mock.patch.object(Path, "unlink", refuse):
            record = execute(self.work, {"argv": [sys.executable, "-c", "print('ok')"]}, 0, new_run_dir(self.work))
        self.assertEqual((record["outcome"]["kind"], record["passed"]), ("spawn_error", False))
        self.assertIn("cannot remove cmd-0.stdout.live", record["outcome"]["error"])
        self.assertIn(record["outcome"]["error"].encode("utf-8"), (self.work / record["stderr"]["path"]).read_bytes())

    @unittest.skipIf(os.name == "nt", "test-windows-portability.py covers teardown errors of the Windows job")
    def test_a_signal_ends_the_run_whatever_teardown_raises(self):
        """C5 review 2. Prediction: SIGTERM during a check's run ends it with 143 even when teardown then raises OSError,
        so execute returns no record and the run goes no further. Its live files are removed; one that cannot be is
        named on stderr and the exit stays 143. Before: the teardown error replaced the exit, and execute recorded it as
        a failed check and went on; then (review 2) both live files stayed in the run directory."""
        import contextlib
        import io
        import signal
        from unittest import mock
        scope = shared("platform-support")["run_process"].__globals__
        started, unlink = [], Path.unlink

        class InterruptedRun(subprocess.Popen):
            def wait(self, timeout=None):
                if self not in started:
                    started.append(self)
                    signal.raise_signal(signal.SIGTERM)
                return super().wait(timeout)

        def failing_teardown(child, job=None):
            raise OSError("fixture teardown failure")

        def refuse(path, *args, **kwargs):
            if path.name.endswith(".stdout.live"):
                raise PermissionError(13, "fixture: in use by another process", str(path))
            return unlink(path, *args, **kwargs)
        self.addCleanup(lambda: [(process.kill(), process.wait()) for process in started])
        for refused in (False, True):
            with self.subTest(refused=refused):
                run_dir, stderr = new_run_dir(self.work), io.StringIO()
                with mock.patch.object(subprocess, "Popen", InterruptedRun), mock.patch.dict(scope, terminate_tree=failing_teardown), \
                        mock.patch.object(Path, "unlink", refuse if refused else unlink), contextlib.redirect_stderr(stderr), \
                        self.assertRaises(SystemExit) as stop:
                    execute(self.work, {"argv": [sys.executable, "-c", "import time; time.sleep(30)"]}, 0, run_dir)
                self.assertEqual(stop.exception.code, 143)
                self.assertEqual(sorted(path.name for path in run_dir.iterdir()), ["cmd-0.stdout.live"] if refused else [])
                self.assertEqual("cannot remove cmd-0.stdout.live" in stderr.getvalue(), refused, stderr.getvalue())

    @unittest.skipIf(os.name == "nt", "POSIX signals; a Windows job ends its tree however the runner stops")
    def test_a_runner_stopped_by_a_signal_ends_the_check_tree(self):
        """C5 review. Prediction, with run_process driven in its own Python process: SIGHUP (a closed terminal) ends it
        with 129 and the tree with it; SIGHUP inherited as ignored (nohup) stays ignored and the run completes with 0;
        a second SIGTERM during the grace of a child that ignores SIGTERM waits for teardown, which still kills that
        child, and the run ends with 143. Before: SIGHUP's default action killed the runner and the tree ran on, and a
        second SIGTERM aborted teardown before SIGKILL."""
        import signal
        import time
        # The runner touches a marker as teardown starts, so the second SIGTERM lands within the surviving child's grace.
        runner = ("import pathlib, runpy, subprocess, sys\n"
                  "run_process = runpy.run_path(sys.argv[1])['run_process']\n"
                  "scope, marker = run_process.__globals__, pathlib.Path(sys.argv[2])\n"
                  "def teardown(*args, real=scope['terminate_tree']):\n    marker.touch()\n    return real(*args)\n"
                  "scope['terminate_tree'] = teardown\n"
                  "sys.exit(run_process(sys.argv[3:], subprocess.DEVNULL, 60))\n")

        def wait_for(path):
            while not path.exists():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
        for case in ("hangup", "ignored hangup", "second sigterm"):
            with self.subTest(case=case):
                argv, ticks, release = self.writer_tree(case.replace(" ", "-"), ignore_term=case == "second sigterm")
                tearing = self.root / f"{case.replace(' ', '-')}.teardown"
                previous = signal.signal(signal.SIGHUP, signal.SIG_IGN if case == "ignored hangup" else signal.SIG_DFL)
                try:
                    driver = subprocess.Popen([sys.executable, "-c", runner, str(SKILLS / "_shared/platform-support.py"), str(tearing),
                                               *argv], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
                finally:
                    signal.signal(signal.SIGHUP, previous)
                self.addCleanup(lambda driver=driver: (driver.kill(), driver.wait()))
                deadline = time.monotonic() + 30
                wait_for(ticks)
                if case == "second sigterm":
                    driver.send_signal(signal.SIGTERM)
                    wait_for(tearing)
                    driver.send_signal(signal.SIGTERM)
                    expected = 143
                else:
                    driver.send_signal(signal.SIGHUP)
                    expected = 129
                    if case == "ignored hangup":
                        time.sleep(0.3)
                        self.assertIsNone(driver.poll())
                        release.touch()
                        expected = 0
                self.assertEqual(driver.wait(timeout=30), expected)
                self.assert_ended(ticks)

    @unittest.skipIf(os.name == "nt", "test-windows-portability.py covers a signal while the Windows job starts")
    def test_a_signal_while_the_check_starts_ends_its_tree(self):
        """C5 review. Prediction: SIGTERM raised after the fork, before Popen returns (where CPython closes the child's
        pipe ends), waits until Popen is done, then ends the run with 143: a started session ends with it, and a child
        whose exec failed is reaped by Popen itself. Before: the handler raised inside Popen, so the started session was
        never ended and the failed child was left unreaped."""
        import signal
        from unittest import mock
        argv, ticks, _ = self.writer_tree("start")
        started = []

        class InterruptedStart(subprocess.Popen):
            def _close_pipe_fds(self, *args):
                super()._close_pipe_fds(*args)
                started.append(self)
                signal.raise_signal(signal.SIGTERM)
        self.addCleanup(lambda: [(process.kill(), process.wait()) for process in started])
        for count, target in enumerate((argv, ["devlyn-missing-binary-for-test"]), 1):
            with self.subTest(target=target[-1]):
                with mock.patch.object(subprocess, "Popen", InterruptedStart), self.assertRaises(SystemExit) as stop:
                    shared("platform-support")["run_process"](target, subprocess.DEVNULL, 60, stdout=subprocess.DEVNULL)
                self.assertEqual((stop.exception.code, len(started)), (143, count))
                self.assertIsNotNone(started[-1].returncode, "the started process was neither ended nor reaped")
        if ticks.exists():
            self.assert_ended(ticks)

    def test_a_signal_as_its_handler_is_installed_restores_every_handler(self):
        """C5 review 3. Prediction, with signal.signal delivering the signal right after it installs run_process's
        handler: the run ends with 128 + that signal, and every handled signal has the handler it had before the call,
        after the first installation and after a later one. Before: a handler was installed before its predecessor was
        saved, so a signal in between left it installed."""
        import signal
        from unittest import mock
        real = signal.signal
        handled = [signal.SIGTERM, signal.SIGINT, *([signal.SIGHUP] if os.name != "nt" else [])]
        before = {sig: signal.getsignal(sig) for sig in handled}
        self.addCleanup(lambda: [real(sig, handler) for sig, handler in before.items()])
        for target in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(signal=target.name):
                delivered = []

                def deliver(sig, handler):
                    previous = real(sig, handler)
                    if sig == target and not delivered:
                        delivered.append(sig)
                        handler(sig, None)
                    return previous
                with mock.patch.object(signal, "signal", deliver), self.assertRaises(SystemExit) as stop:
                    shared("platform-support")["run_process"]([sys.executable, "-c", "pass"], subprocess.DEVNULL, 60)
                self.assertEqual((stop.exception.code, delivered), (128 + target, [target]))
                self.assertEqual({sig: signal.getsignal(sig) for sig in handled}, before)

    @unittest.skipIf(os.name == "nt", "POSIX process groups")
    def test_teardown_ends_once_the_group_is_gone_and_raises_only_for_a_leader_it_cannot_signal(self):
        """C5 review. Prediction, with killpg and the clock mocked: a group gone after SIGTERM and two probes ends
        teardown at once, with no SIGKILL and none of the grace used; EPERM while the leader is alive (a leader this
        process may not signal) is raised; EPERM once the leader has exited leaves nothing to signal, so teardown ends
        after one SIGTERM; a group that still answers signal 0 after SIGTERM's grace and SIGKILL (dead but unreaped, or
        not signallable) gets about one more second, then teardown returns. Before: every EPERM read as gone, followed
        by an unbounded wait for the leader, and teardown always slept the full grace (first C5 commit); then (review 1)
        such a group raised OSError, failing a check whose processes were all dead."""
        import errno
        import signal
        from types import SimpleNamespace
        from unittest import mock
        scope = shared("platform-support")["terminate_tree"].__globals__
        clock, sent = [0.0], []

        class Leader:
            pid = 4242  # killpg is mocked: nothing is signalled.

            def __init__(self, code):
                self.code = code

            def poll(self):
                return self.code

            def wait(self, timeout=None):  # The first C5 teardown waited for the leader.
                return self.code

        def teardown(refusal, code, answers=0):  # The group answers `answers` signals, then killpg raises `refusal`, if any.
            def killpg(pgid, sig):
                sent.append(sig)
                if refusal and len(sent) > answers:
                    raise refusal
            sent.clear()
            fake = SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds))
            with mock.patch.object(os, "killpg", killpg), mock.patch.dict(scope, time=fake):
                scope["terminate_tree"](Leader(code))
        teardown(ProcessLookupError(errno.ESRCH, "No such process"), 0, answers=3)
        self.assertLess(clock[0], 0.1)
        self.assertEqual(sent, [signal.SIGTERM, 0, 0, 0])
        refused = PermissionError(errno.EPERM, "Operation not permitted")
        with self.assertRaises(PermissionError):
            teardown(refused, None)
        teardown(refused, 0)
        self.assertEqual(sent, [signal.SIGTERM])
        start = clock[0]
        teardown(None, 0)
        self.assertEqual((sent[0], sent.count(signal.SIGKILL), set(sent)), (signal.SIGTERM, 1, {signal.SIGTERM, 0, signal.SIGKILL}))
        self.assertAlmostEqual(clock[0] - start, 6, delta=0.1)

    def test_windows_shell_commands_reach_cmd_verbatim(self):
        """Windows mocked: a cmd check runs ComSpec, else SystemRoot's cmd.exe, as `/c "<cmd>"` with the command untouched,
        the line shell=True builds, so its quotes reach cmd.exe as written; a shell that is not absolute is a spawn error,
        never a search that could find one in the worktree."""
        import ntpath
        from types import SimpleNamespace
        from unittest import mock
        launched = []

        def run_process(argv, stdin, seconds, **popen):
            launched.append(argv)
            return 0
        cmd = 'echo "a b" & exit 0'
        for environ, shell in (({"ComSpec": r"C:\Windows\system32\cmd.exe", "SystemRoot": r"D:\Other"}, r"C:\Windows\system32\cmd.exe"),
                               ({"SystemRoot": r"C:\Windows"}, r"C:\Windows\System32\cmd.exe"), ({"ComSpec": "cmd.exe"}, None), ({}, None)):
            with self.subTest(environ=environ), mock.patch.dict(shared("platform-support"), run_process=run_process), \
                    mock.patch.dict(execute.__globals__, os=SimpleNamespace(name="nt", environ=environ, path=ntpath)):
                launched.clear()
                record = execute(self.work, {"cmd": cmd}, 0, new_run_dir(self.work))
                if shell:
                    self.assertEqual((launched, record["outcome"]), ([f'"{shell}" /c "{cmd}"'], {"kind": "exit", "exit_code": 0}))
                else:
                    self.assertEqual((launched, record["outcome"]["kind"]), ([], "spawn_error"))
                    self.assertIn("shell not found", record["outcome"]["error"])

    def test_only_infrastructure_blockers_wait_for_another_run(self):
        """C5. Prediction: an otherwise valid submission blocked only by infrastructure yields its details, so the drain
        retires it and runs the task again; with a product blocker as well, invalid fields or no readable file it yields
        none, and the mixed one still fails with both reasons. Before: any infrastructure blocker failed the task for good."""
        self.inputs()
        source = self.product()
        infrastructure = {"kind": "blocked-infrastructure", "detail": "registry unreachable"}
        mixed = [infrastructure, {"kind": "failed", "detail": "broken"}]
        path = self.root / "submission.json"

        def causes(**fields):
            path.write_text(json.dumps({"schema_version": 1, "task": "l.t", "source_sha": source, **fields}), encoding="utf-8")
            return sole_causes(self.packet, path, INFRASTRUCTURE)
        self.assertEqual(causes(blockers=[infrastructure, dict(infrastructure, detail="login expired")]),
                         ["registry unreachable", "login expired"])
        self.assertEqual([causes(blockers=mixed), causes(blockers=[infrastructure], reviews="x"), causes(),
                          sole_causes(self.packet, self.root / "missing.json", INFRASTRUCTURE)], [None] * 4)
        result = self.submit(source, blockers=mixed)
        self.assertEqual((result["verdict"], result["reasons"]), ("FAILED", ["blocked-infrastructure: registry unreachable", "failed: broken"]))

    def test_source_and_contract_binding(self):
        self.inputs()
        source = self.product()
        self.write("untracked.txt", "delta")
        self.assertIn("undeclared source delta", " ".join(self.submit(source)["reasons"]))
        (self.work / "untracked.txt").unlink()
        self.g("checkout", "-q", "--detach", source)
        self.assertIn("is not the owned task commit", " ".join(self.submit(source)["reasons"]))
        self.g("switch", "-q", "devlyn/l/t")
        self.assertIn("is not the owned task commit", " ".join(self.submit(self.packet["inputs_sha"])["reasons"]))
        self.write("docs/specs/l/t/spec.md", "# weakened\n")
        weakened = self.commit("weaken")
        self.assertIn("candidate edits loop inputs: docs/specs/l/t/spec.md", " ".join(self.submit(weakened)["reasons"]))
        self.packet["contract"]["sha256"] = "0" * 64
        self.packet_path.write_text(json.dumps(self.packet), encoding="utf-8")
        self.assertIn("differs from the task packet", " ".join(self.submit(weakened)["reasons"]))

    def test_review_binding_and_findings(self):
        self.inputs(review=["R2"])
        first = self.product()
        stale = self.review(first, "stale.json")
        source = self.product("ready again")
        for reviews, message in (
            ([stale], "required review coverage missing for R2"),
            ([self.review(source, "contract.json", expected_sha256="0" * 64)], "required review coverage missing for R2"),
            ([self.review(source, "rejected.json", findings=[{"id": "F1", "binding": True, "disposition": "rejected"}])], "malformed review record"),
            ([self.review(source, "open.json", findings=[{"id": "F2", "binding": True, "disposition": "open"}])], "unresolved binding review findings F2"),
        ):
            result = self.submit(source, reviews=reviews)
            self.assertEqual(result["verdict"], "FAILED")
            self.assertIn(message, " ".join(result["reasons"]))
        result = self.submit(source, reviews=[stale, self.review(source, findings=[{"id": "F3", "binding": False, "disposition": "open"}])])
        self.assertEqual(result["verdict"], "ACCEPTED")
        self.assertEqual([item["path"] for item in result["ignored_reviews"]], [stale])

    def test_a_clean_review_covers_the_later_commits_that_settle_its_minor_findings(self):
        """Prediction: a review without a binding repair counts for a later candidate whose record marks another finding
        resolved, and the result names the commit it read. It does not once a binding finding was repaired after it, nor
        when the candidate does not descend from the commit it read. Before: every later commit needed a new pass."""
        self.inputs(review=["R2"])
        reviewed = self.product()
        minor = {"id": "F1", "binding": False, "disposition": "resolved"}
        rejected = {"id": "F2", "binding": True, "disposition": "rejected", "reason": "not reachable"}
        source = self.product("ready again")
        result = self.submit(source, reviews=[self.review(reviewed, findings=[minor, rejected])])
        self.assertEqual((result["verdict"], [review["source_sha"] for review in result["reviews"]]), ("ACCEPTED", [reviewed]))
        repaired = self.review(reviewed, findings=[minor, dict(rejected, disposition="resolved")])
        self.assertIn("required review coverage missing for R2", " ".join(self.submit(source, reviews=[repaired])["reasons"]))
        self.g("reset", "-q", "--hard", reviewed + "^")
        other = self.product("ready elsewhere")
        self.assertIn("required review coverage missing for R2",
                      " ".join(self.submit(other, reviews=[self.review(reviewed, findings=[minor])])["reasons"]))

    def test_review_records_and_findings_ignore_other_keys(self):
        """E2. Prediction: a review record with an extra top-level key and extra keys in a finding (the optional
        `invariant` and `cases` of executor.md among them) counts, and an open binding finding carrying an extra key
        still fails acceptance with its id named. Before: both records failed as "malformed review record", so the
        outcome depended on which engine wrote the record."""
        self.inputs(review=["R2"])
        source = self.product()
        extra = {"evidence": ["checks pass"]}
        finding = {"id": "F1", "binding": True, "disposition": "resolved", **extra, "invariant": "one send per request",
                   "cases": ["resend after restart"]}
        counted = self.review(source, "extra.json", **extra, findings=[finding])
        result = self.submit(source, reviews=[counted])
        self.assertEqual((result["verdict"], [review["path"] for review in result["reviews"]]), ("ACCEPTED", [counted]))
        blocking = self.review(source, "open.json", findings=[{"id": "F2", "binding": True, "disposition": "open", **extra}])
        result = self.submit(source, reviews=[blocking])
        self.assertEqual((result["verdict"], result["reasons"]), ("FAILED", ["failed: unresolved binding review findings F2"]))

    def test_blockers_ignore_keys_beyond_kind_and_detail(self):
        """T6. Prediction: a needs-review blocker carrying a key beyond kind and detail records its question as the reason,
        as one without it does, so the report and queue row keep the question. Before: the extra key failed the submission
        "submission blockers must be {kind, detail} ...", and the question was lost."""
        self.inputs()
        result = self.submit(self.product(), blockers=[{"kind": "needs-review", "detail": "Which store wins?", "requirement": "R1"}])
        self.assertEqual((result["verdict"], result["reasons"]), ("FAILED", ["needs-review: Which store wins?"]))

    def test_python_checks_leave_no_bytecode_and_a_dirty_worktree_names_its_paths(self):
        """H7. Prediction: a check that imports a module committed in the task worktree, where nothing ignores
        __pycache__/, writes no bytecode there, so the runner and acceptance both pass; a file left untracked fails
        acceptance with its path named. Before: the import wrote __pycache__/ into the worktree, so the correct task failed
        "source changed during checks: worktree has uncommitted or untracked changes (undeclared source delta)", naming
        no path."""
        self.inputs({"verification_commands": [{"argv": [sys.executable, "-c", "import greeting; print(greeting.greet())"],
                                                "stdout_contains": ["hello"], "contract_refs": ["R1", "R2"]}]})
        self.write("greeting.py", "def greet():\n    return 'hello'\n")
        source = self.commit("product")
        _, checks = run(self.packet_path)
        result = self.submit(source)
        self.assertEqual((checks["reasons"], result["verdict"], result["reasons"], (self.work / "__pycache__").exists()), ([], "ACCEPTED", [], False))
        self.write("notes.txt", "left behind\n")
        self.assertEqual(self.submit(source)["reasons"], ["failed: worktree has uncommitted or untracked changes (undeclared source delta): notes.txt"])

    def test_runner_result_with_a_source_change_is_never_reused(self):
        mutate = [sys.executable, "-c", "import pathlib; p = pathlib.Path('product.txt'); p.write_text(p.read_text() + '!'); print('ok')"]
        self.inputs({"verification_commands": [{"argv": mutate, "stdout_contains": ["ok"], "contract_refs": ["R1", "R2"]}]})
        source = self.product()
        path, checks = run(self.packet_path)
        self.assertTrue(checks["commands"][0]["passed"])
        self.assertIn("failed: source changed during checks", " ".join(checks["reasons"]))
        self.g("checkout", "--", "product.txt")
        result = self.submit(source, runner_results=[relative(self.work, path)])
        self.assertEqual(result["verdict"], "FAILED")
        self.assertNotIn("reused_from", result["commands"][0])
        self.assertIn("failed: source changed during checks", " ".join(result["reasons"]))

    def test_malformed_executor_records_fail_with_a_named_reason(self):
        self.inputs(review=["R2"])
        source = self.product()
        malformed = self.review(source, "malformed.json", requirements=[{"id": "R2"}])
        result = self.submit(source, reviews=[malformed])
        self.assertEqual(result["verdict"], "FAILED")
        self.assertIn(f"malformed review record {malformed}", " ".join(result["reasons"]))
        path, _ = run(self.packet_path)
        checks = json.loads(path.read_text(encoding="utf-8"))
        del checks["commands"][0]["index"]
        path.write_text(json.dumps(checks), encoding="utf-8")
        result = self.submit(source, runner_results=[relative(self.work, path)], reviews=[self.review(source)])
        self.assertEqual(result["verdict"], "FAILED")
        self.assertIn("malformed command records", " ".join(result["reasons"]))
        blocked = self.submit(source, blockers=[{"kind": ["failed"], "detail": "unhashable kind"}])
        self.assertEqual(blocked["verdict"], "FAILED")
        self.assertIn("submission blockers must include", " ".join(blocked["reasons"]))

    def test_reuses_intact_runner_results_and_reexecutes_altered_evidence(self):
        counter = [sys.executable, "-c", "import pathlib; p = pathlib.Path('.devlyn/count'); p.parent.mkdir(exist_ok=True); "
                   "p.write_text(str(int(p.read_text()) + 1) if p.exists() else '1'); print('counted')"]
        self.inputs({"verification_commands": [{"argv": counter, "stdout_contains": ["counted"], "contract_refs": ["R1", "R2"]}]})
        source = self.product()
        path, checks = run(self.packet_path)
        self.assertEqual(checks["reasons"], [])
        runner = relative(self.work, path)
        self.assertEqual(self.submit(source, runner_results=[runner])["commands"][0]["reused_from"], runner)
        self.assertEqual((self.work / ".devlyn/count").read_text(), "1")
        (self.work / checks["commands"][0]["stdout"]["path"]).write_text("altered", encoding="utf-8")
        result = self.submit(source, runner_results=[runner])
        self.assertNotIn("reused_from", result["commands"][0])
        self.assertEqual(((self.work / ".devlyn/count").read_text(), result["verdict"]), ("2", "ACCEPTED"))

    @unittest.skipIf(os.name == "nt", "requires POSIX executable permissions and paths")
    def test_darwin_runs_shebang_programs_through_their_interpreter(self):
        """Prediction: Darwin's 512-byte shebang rules preserve argv and candidate spelling; unsafe rewrites
        preserve the original command and CPython's PATH search without a shell fallback."""
        from types import SimpleNamespace
        from unittest import mock
        resolve = shared("platform-support")["native_argv"]
        with tempfile.TemporaryDirectory(prefix="devlyn-shebang-") as temporary, \
                mock.patch.object(platform, "machine", return_value="arm64"), \
                mock.patch.dict(resolve.__globals__, {"sys": SimpleNamespace(platform="darwin")}):
            root = Path(temporary).resolve()
            interpreter = root / "interpreter"
            interpreter.write_bytes(self.macho_header()); interpreter.chmod(0o755)
            p = os.fsencode(interpreter)
            script = root / "s"
            cases = [
                ("1", b"#!" + p + b"\n", []),
                ("2", b"#!  " + p + b"  a   b\tc  \n", ["a", "b", "c"]),
                ("3", b"#!" + p + b" a#b c\n", ["a"]),
                ("4", b"#!" + p + b" a  # c\n", ["a"]),
                ("5", b"#!" + p + b" #", []),
                ("6", b"#!" + p + b" a\r\n", ["a\r"]),
                ("7", b"#!" + p + b"\r\n", None),
                ("8a", b"#!" + p, None), ("8b", b"#!" + p + b" a", None),
                ("9a", b"#!   \n", None), ("9b", b"#! #x\n", None),
                ("10", b"#!" + p + b" a\0b c\n", None),
                ("11", b"#!interpreter\n", None),
                ("14", b"#!/usr/bin/env P a b\n", ["/usr/bin/env", "P", "a", "b"]),
                ("15a", b"#!" + p + b" " * (509 - len(p)) + b"\n", []),
                ("15b", b"#!" + p + b" " * (510 - len(p)) + b"\n", None),
                ("17", b"plain text\n", None),
                ("blank-limit", b"#!" + b" " * 510 + b"\n", None),
            ]
            for vector, header, arguments in cases:
                with self.subTest(vector=vector):
                    if vector == "14" and sys.platform != "darwin":
                        self.skipTest("/usr/bin/env is a Mach-O image only on macOS")
                    script.write_bytes(header); script.chmod(0o755)
                    expected = [str(script), "X"] if arguments is None else [str(interpreter), *arguments, str(script), "X"]
                    if vector == "14":
                        expected = [*arguments, str(script), "X"]
                    self.assertEqual(resolve([str(script), "X"]), expected)

            script.write_bytes(b"#!" + p + b"\n")
            for mode, body in ((0o644, b"binary"), (0o755, b"#!/bin/sh\n"), (0o755, b"")):
                with self.subTest(vector="12/13", mode=mode, body=body):
                    interpreter.write_bytes(body); interpreter.chmod(mode)
                    self.assertEqual(resolve([str(script), "X"]), [str(script), "X"])
            interpreter.write_bytes(self.macho_header()); interpreter.chmod(0o755)
            for mode in (0o4755, 0o2755, 0o644):
                with self.subTest(vector="18/17", mode=mode):
                    script.chmod(mode)
                    if script.stat().st_mode & 0o7777 != mode:
                        self.skipTest("filesystem strips set-id bits")
                    self.assertEqual(resolve([str(script), "X"]), [str(script), "X"])
            script.chmod(0o755)
            folder = root / "D"; folder.mkdir()
            link = root / "link"; link.symlink_to(script)
            for candidate in (str(root) + "/D/../x//s", str(link), "./s"):
                with self.subTest(vector="16/23", candidate=candidate):
                    (root / "x").mkdir(exist_ok=True)
                    (root / "x/s").write_bytes(script.read_bytes()); (root / "x/s").chmod(0o755)
                    self.assertEqual(resolve([candidate, "X"], cwd=root), [str(interpreter), candidate, "X"])

            a, b = root / "a", root / "b"
            a.mkdir(); b.mkdir()
            second = b / "s"; second.write_bytes(script.read_bytes()); second.chmod(0o755)
            first = a / "s"; first.mkdir()
            with mock.patch.dict(os.environ, {"PATH": f"{a}:{b}"}):
                self.assertEqual(resolve(["s", "X"], cwd=root), [str(interpreter), str(second), "X"])
                first.rmdir(); first.write_bytes(script.read_bytes()); first.chmod(0o644)
                self.assertEqual(resolve(["s", "X"], cwd=root), [str(interpreter), str(second), "X"])
                first.write_bytes(b"#!/missing-interpreter\n"); first.chmod(0o755)
                self.assertEqual(resolve(["s", "X"], cwd=root), ["s", "X"])  # 19: CPython must retry b/s.
            for path, candidate in ((f"missing:{b}", str(second)), (f"missing::{b}", "s"), (f":{b}", "s"),
                                    (f"b:{b}", "b/s")):
                with self.subTest(vector="21", path=path), mock.patch.dict(os.environ, {"PATH": path}):
                    self.assertEqual(resolve(["s", "X"], cwd=root), [str(interpreter), candidate, "X"])
            for entry in ("/" + "x" * 1021, "/" + "é" * 511):
                with self.subTest(vector="22", entry=entry), mock.patch.dict(os.environ, {"PATH": f"{entry}:{b}"}):
                    self.assertEqual(resolve(["s", "X"], cwd=root), ["s", "X"])
            with mock.patch.dict(os.environ, {"PATH": str(b)}), mock.patch.object(os, "getcwd", return_value=str(root)):
                self.assertEqual(resolve(["./s", "X"]), [str(interpreter), "./s", "X"])
            with mock.patch.object(os, "getcwd", side_effect=OSError("cwd unavailable")):
                self.assertEqual(resolve(["s", "X"]), ["s", "X"])

    @unittest.skipIf(os.name == "nt", "requires POSIX executable permissions and paths")
    def test_darwin_interpreter_eligibility(self):
        """Prediction: only executable, regular, non-set-id Mach-O interpreters with a native CPU and subtype rewrite;
        capability bits are ignored, arm64e is accepted, and x86_64h and unknown subtypes are declined."""
        import shutil
        import stat
        from types import SimpleNamespace
        from unittest import mock
        helper = shared("platform-support")
        resolve = helper["native_argv"]
        prefix = helper["darwin_script_argv"]
        with tempfile.TemporaryDirectory(prefix="devlyn-interpreter-") as temporary, \
                mock.patch.object(platform, "machine", return_value="arm64"), \
                mock.patch.dict(resolve.__globals__, {"sys": SimpleNamespace(platform="darwin")}):
            root = Path(temporary).resolve()
            interpreter = root / "interpreter"
            script = root / "s"
            script.write_bytes(b"#!" + os.fsencode(interpreter) + b"\n"); script.chmod(0o755)
            interpreter.mkdir()
            self.assertIsNone(prefix(str(script), str(root)))
            interpreter.rmdir()
            for body in (b"plain text\n", b"", b"#!/bin/sh\n", b"\xcf\xfa\xed", b"\x7fELF"):
                with self.subTest(body=body):
                    interpreter.write_bytes(body); interpreter.chmod(0o755)
                    self.assertIsNone(prefix(str(script), str(root)))
                    self.assertEqual(resolve([str(script), "X"]), [str(script), "X"])
            for machine, cpu in (("arm64", 0x0100000c), ("x86_64", 0x01000007)):
                for magic in ("feedface", "feedfacf", "cefaedfe", "cffaedfe",
                              "cafebabe", "bebafeca", "cafebabf", "bfbafeca"):
                    order = "little" if magic in ("cefaedfe", "cffaedfe", "bebafeca", "bfbafeca") else "big"
                    fat = magic in ("cafebabe", "bebafeca", "cafebabf", "bfbafeca")
                    if fat:
                        size = 32 if magic in ("cafebabf", "bfbafeca") else 20
                    else:
                        size = 32 if magic in ("feedfacf", "cffaedfe") else 28
                    for image_cpu, subtype, accepted in ((0x01000007, 0, False), (0x01000007, 3, True), (0x01000007, 8, False),
                                                         (0x0100000c, 0, True), (0x0100000c, 1, True),
                                                         (0x0100000c, 0x80000002, True), (0x0100000c, 9, False)):
                        image = bytes.fromhex(magic)
                        if fat:
                            image += (1).to_bytes(4, order)
                        image += image_cpu.to_bytes(4, order) + subtype.to_bytes(4, order) + bytes(size - (8 if fat else 12))
                        for truncated in (False, True):
                            with self.subTest(machine=machine, magic=magic, cpu=image_cpu, subtype=subtype, truncated=truncated), \
                                    mock.patch.object(platform, "machine", return_value=machine):
                                interpreter.write_bytes(image[:-1] if truncated else image); interpreter.chmod(0o755)
                                compatible = cpu == image_cpu and accepted
                                expected = [str(interpreter), str(script)] if compatible and not truncated else None
                                self.assertEqual(prefix(str(script), str(root)), expected)
                                self.assertEqual(resolve([str(script), "X"]), [*expected, "X"] if expected else [str(script), "X"])
                    if fat:
                        # A later native slice must also be found in a universal image.
                        universal = bytes.fromhex(magic) + (2).to_bytes(4, order)
                        universal += b"".join(value.to_bytes(4, order) + subtype.to_bytes(4, order) + bytes(size - 8)
                                              for value, subtype in ((0x01000007, 3), (0x0100000c, 0)))
                        with mock.patch.object(platform, "machine", return_value=machine):
                            interpreter.write_bytes(universal)
                            self.assertEqual(prefix(str(script), str(root)), [str(interpreter), str(script)])
            interpreter.write_bytes(self.macho_header())
            interpreter.chmod(0o644)
            self.assertIsNone(prefix(str(script), str(root)))
            link = root / "link"; link.symlink_to(interpreter)
            for bit in (stat.S_ISUID, stat.S_ISGID):
                with self.subTest(set_id=oct(bit)):
                    interpreter.chmod(0o755 | bit)
                    if not interpreter.stat().st_mode & bit:
                        self.skipTest(f"filesystem or sandbox strips interpreter set-id bit {oct(bit)}")
                    for target in (interpreter, link):
                        script.write_bytes(b"#!" + os.fsencode(target) + b"\n")
                        self.assertIsNone(prefix(str(script), str(root)))
                        self.assertEqual(resolve([str(script), "X"]), [str(script), "X"])
            for kind in ("copy", "symlink"):
                with self.subTest(shell=kind):
                    if sys.platform != "darwin":
                        self.skipTest("/bin/sh is a Mach-O image only on macOS")
                    shell = root / kind
                    if kind == "copy":
                        shutil.copyfile("/bin/sh", shell); shell.chmod(0o755)
                    else:
                        shell.symlink_to("/bin/sh")
                    script.write_bytes(b"#!" + os.fsencode(shell) + b"\n")
                    self.assertEqual(prefix(str(script), str(root)), [str(shell), str(script)])
                    self.assertEqual(resolve([str(script), "X"]), [str(shell), str(script), "X"])

    @unittest.skipIf(os.name == "nt", "requires POSIX executable permissions and paths")
    def test_darwin_relative_candidates_and_path_errors(self):
        """Prediction: a cwd join exceeding PATH_MAX still rewrites; directory search errors stop PATH inspection."""
        import contextlib
        import errno
        from types import SimpleNamespace
        from unittest import mock
        helper = shared("platform-support")
        resolve = helper["native_argv"]
        prefix = helper["darwin_script_argv"]
        with tempfile.TemporaryDirectory(prefix="devlyn-relative-") as temporary, \
                mock.patch.object(platform, "machine", return_value="arm64"), \
                mock.patch.dict(resolve.__globals__, {"sys": SimpleNamespace(platform="darwin")}), \
                contextlib.ExitStack() as handles:
            root = Path(temporary).resolve()
            interpreter = root / "interpreter"
            interpreter.write_bytes(self.macho_header()); interpreter.chmod(0o755)
            body = b"#!" + os.fsencode(interpreter) + b"\n"
            directory = "d" * 100
            candidate = directory + "/s"
            cwd = str(root)
            fd = os.open(cwd, os.O_RDONLY | os.O_DIRECTORY)
            handles.callback(os.close, fd)
            for _ in range(10):
                os.mkdir(directory, dir_fd=fd)
                child_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
                handles.callback(os.close, child_fd)
                with os.fdopen(os.open("s", os.O_WRONLY | os.O_CREAT, 0o755, dir_fd=child_fd), "wb") as stream:
                    stream.write(body)
                with mock.patch.dict(os.environ, {"PATH": directory}):
                    self.assertEqual(prefix("s", cwd), [str(interpreter), candidate])
                    self.assertEqual(resolve(["s", "X"], cwd=cwd), [str(interpreter), candidate, "X"])
                self.assertEqual(prefix("./" + candidate, cwd), [str(interpreter), "./" + candidate])
                if len(os.fsencode(os.path.join(cwd, candidate))) > 1024:
                    break
                cwd = os.path.join(cwd, directory)
                fd = child_fd
            else:
                self.fail("fixture must exceed Darwin PATH_MAX")
            if sys.platform == "darwin":
                with self.assertRaises(OSError) as caught:
                    os.stat(os.path.join(cwd, candidate))
                self.assertEqual(caught.exception.errno, errno.ENAMETOOLONG)

            blocked = root / "blocked"; blocked.mkdir()
            first = blocked / "s"; first.write_bytes(body); first.chmod(0o755)
            second = root / "s"; second.write_bytes(body); second.chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": f"{blocked}:{root}"}):
                self.assertEqual(prefix("s", str(root)), [str(interpreter), str(first)])
                blocked.chmod(0o600)
                try:
                    if os.geteuid() == 0:
                        self.skipTest("root bypasses directory search permission")
                    with self.assertRaises(PermissionError):
                        first.stat()
                    self.assertIsNone(prefix("s", str(root)))
                    self.assertEqual(resolve(["s", "X"], cwd=root), ["s", "X"])
                finally:
                    blocked.chmod(0o700)
            # ENAMETOOLONG is not an absent candidate, even if a later PATH entry works.
            with mock.patch.dict(os.environ, {"PATH": f"{'x' * 256}:{root}"}):
                self.assertIsNone(prefix("s", str(root)))

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS quarantine attributes")
    def test_darwin_script_quarantine(self):
        """Prediction: quarantine presence (including empty values and symlink targets) and xattr errors decline."""
        import errno
        from types import SimpleNamespace
        from unittest import mock
        helper = shared("platform-support")
        resolve = helper["native_argv"]
        prefix = helper["darwin_script_argv"]
        with tempfile.TemporaryDirectory(prefix="devlyn-quarantine-") as temporary, \
                mock.patch.object(platform, "machine", return_value="arm64"), \
                mock.patch.dict(resolve.__globals__, {"sys": SimpleNamespace(platform="darwin")}):
            root = Path(temporary).resolve()
            interpreter = root / "interpreter"
            interpreter.write_bytes(self.macho_header()); interpreter.chmod(0o755)
            script = root / "s"
            script.write_bytes(b"#!" + os.fsencode(interpreter) + b"\n"); script.chmod(0o755)
            link = root / "link"; link.symlink_to(script)
            for value in (None, "0083;00000000;Test;", ""):
                if value is not None:
                    if hasattr(os, "setxattr"):
                        os.setxattr(script, "com.apple.quarantine", value.encode())
                    else:
                        subprocess.run(["/usr/bin/xattr", "-w", "com.apple.quarantine", value, str(script)], check=True)
                for target in (script, link):
                    with self.subTest(value=value, target=target.name):
                        expected = [str(interpreter), str(target)] if value is None else None
                        self.assertEqual(prefix(str(target), str(root)), expected)
                        self.assertEqual(resolve([str(target), "X"]), [*expected, "X"] if expected else [str(target), "X"])
            # Exercise the os.getxattr branch as well, including fail-closed errors.
            for error in (errno.ENOATTR, errno.EACCES, errno.ENOTSUP, errno.EIO):
                with self.subTest(error=error), \
                        mock.patch.object(os, "getxattr", create=True, side_effect=OSError(error, os.strerror(error))):
                    expected = [str(interpreter), str(script)] if error == errno.ENOATTR else None
                    self.assertEqual(prefix(str(script), str(root)), expected)
            with mock.patch.object(os, "getxattr", create=True, return_value=b""):
                self.assertIsNone(prefix(str(script), str(root)))

    @unittest.skipIf(os.name == "nt", "requires POSIX executable permissions and paths")
    def test_darwin_path_unset_uses_cpython_default(self):
        """Prediction: unset PATH searches os.get_exec_path() in order, including os.defpath."""
        from types import SimpleNamespace
        from unittest import mock
        resolve = shared("platform-support")["native_argv"]
        with tempfile.TemporaryDirectory(prefix="devlyn-default-path-") as temporary, \
                mock.patch.object(platform, "machine", return_value="arm64"), \
                mock.patch.dict(resolve.__globals__, {"sys": SimpleNamespace(platform="darwin")}), \
                mock.patch.dict(os.environ):
            os.environ.pop("PATH", None)
            root = Path(temporary).resolve()
            interpreter = root / "interpreter"
            interpreter.write_bytes(self.macho_header()); interpreter.chmod(0o755)
            for name in ("a", "b"):
                folder = root / name; folder.mkdir()
                script = folder / "s"
                script.write_bytes(b"#!" + os.fsencode(interpreter) + b"\n"); script.chmod(0o755)
            for default in (f"{root}/a:{root}/b", f"{root}/b:{root}/a"):
                with self.subTest(default=default), mock.patch.object(os, "defpath", default):
                    candidate = os.path.join(os.get_exec_path()[0], "s")
                    self.assertEqual(resolve(["s", "X"], cwd=root), [str(interpreter), candidate, "X"])

    def test_windows_runs_node_command_shims_without_cmd(self):
        """Windows resolution mocked: verification argv such as ["npm", "test"] runs the Node and script its command
        shim names, as cmd.exe would resolve it; any other batch file is refused with an actionable message."""
        from types import SimpleNamespace
        from unittest import mock
        npm_cmd = "\r\n".join((  # npm 10 and 11 ship this npm.cmd byte for byte.
            ":: Created by npm, please don't edit manually.", "@ECHO OFF", "", "SETLOCAL", "",
            'SET "NODE_EXE=%~dp0\\node.exe"', 'IF NOT EXIST "%NODE_EXE%" (', '  SET "NODE_EXE=node"', ")", "",
            'SET "NPM_PREFIX_JS=%~dp0\\node_modules\\npm\\bin\\npm-prefix.js"', 'SET "NPM_CLI_JS=%~dp0\\node_modules\\npm\\bin\\npm-cli.js"',
            'FOR /F "delims=" %%F IN (\'CALL "%NODE_EXE%" "%NPM_PREFIX_JS%"\') DO (',
            '  SET "NPM_PREFIX_NPM_CLI_JS=%%F\\node_modules\\npm\\bin\\npm-cli.js"', ")",
            'IF EXIST "%NPM_PREFIX_NPM_CLI_JS%" (', '  SET "NPM_CLI_JS=%NPM_PREFIX_NPM_CLI_JS%"', ")", "", '"%NODE_EXE%" "%NPM_CLI_JS%" %*', ""))
        cmd_shim = "\r\n".join((  # npm's cmd-shim 6 (npm install -g, node_modules/.bin).
            "@ECHO off", "GOTO start", ":find_dp0", "SET dp0=%~dp0", "EXIT /b", ":start", "SETLOCAL", "CALL :find_dp0", "",
            'IF EXIST "%dp0%\\node.exe" (', '  SET "_prog=%dp0%\\node.exe"', ") ELSE (", '  SET "_prog=node"',
            "  SET PATHEXT=%PATHEXT:;.JS;=;%", ")", "",
            'endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\\node_modules\\pnpm\\bin\\pnpm.cjs" %*', ""))
        corepack = "\r\n".join((  # @zkochan/cmd-shim, as corepack enable and pnpm write it.
            "@SETLOCAL", '@IF EXIST "%~dp0\\node.exe" (', '  "%~dp0\\node.exe"  "%~dp0\\node_modules\\corepack\\dist\\yarn.js" %*', ") ELSE (",
            "  @SET PATHEXT=%PATHEXT:;.JS;=;%", '  node  "%~dp0\\node_modules\\corepack\\dist\\yarn.js" %*', ")", ""))
        node_path = corepack.replace("@SETLOCAL\r\n", '@SETLOCAL\r\n@SET "NODE_PATH=C:\\proj\\node_modules\\.pnpm\\node_modules"\r\n')
        nodejs, tools, prefix = self.root / "nodejs", self.root / "tools", self.root / "prefix"
        node = nodejs / "node.exe"
        files = {nodejs / "npm.cmd": npm_cmd, node: "", tools / "pnpm.cmd": cmd_shim, tools / "yarn.cmd": corepack,
                 tools / "vitest.cmd": node_path, tools / "build.bat": "@echo off\r\necho built\r\n"}
        for path in (nodejs / "node_modules/npm/bin/npm-cli.js", nodejs / "node_modules/npm/bin/npm-prefix.js",
                     tools / "node_modules/pnpm/bin/pnpm.cjs", tools / "node_modules/corepack/dist/yarn.js"):
            files[path] = ""
        for path, body in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body.encode("utf-8"))
        found = {"npm": nodejs / "npm.cmd", "node.exe": node, **{path.stem: path for path in tools.glob("*.*")}}
        platform = shared("platform-support")
        lookups = []

        def npm_prefix(argv, cwd=None, **kwargs):  # what node npm-prefix.js prints, recorded with the directory it ran in
            lookups.append((argv, cwd))
            return SimpleNamespace(stdout=f"{prefix}\n")
        windows = {"os": SimpleNamespace(name="nt"), "sys": SimpleNamespace(platform="win32"),
                   "shutil": SimpleNamespace(which=lambda name: str(found[name]) if name in found else None),
                   "subprocess": SimpleNamespace(run=npm_prefix)}
        with mock.patch.dict(platform["native_argv"].__globals__, windows):
            resolve = platform["native_argv"]
            self.assertEqual(resolve(["npm", "test"]), [str(node), str(nodejs / "node_modules/npm/bin/npm-cli.js"), "test"])
            upgraded = prefix / "node_modules/npm/bin/npm-cli.js"  # npm install -g npm: npm.cmd defers to the global prefix's npm.
            upgraded.parent.mkdir(parents=True)
            upgraded.write_bytes(b"")
            self.assertEqual(resolve(["npm", "test"], cwd=self.root), [str(node), str(upgraded), "test"])
            self.assertEqual(lookups[-1], ([str(node), str(nodejs / "node_modules/npm/bin/npm-prefix.js")], self.root))
            self.assertEqual(resolve(["pnpm", "test"]), [str(node), str(tools / "node_modules/pnpm/bin/pnpm.cjs"), "test"])
            self.assertEqual(resolve(["yarn", "test"]), [str(node), str(tools / "node_modules/corepack/dist/yarn.js"), "test"])
            for name in ("vitest", "build"):
                with self.subTest(name=name), self.assertRaisesRegex(OSError, "use argv with an explicit interpreter"):
                    resolve([name, "run"])

    def test_guards_and_blockers(self):
        self.inputs({"verification_commands": self.commands, "required_files": ["missing.txt"], "forbidden_files": ["product.txt"],
                     "forbidden_patterns": [{"pattern": "rea+dy", "description": "no ready", "severity": "disqualifier"},
                                            {"pattern": "ready", "description": "warn only", "severity": "warning"}]})
        source = self.product()
        result = self.submit(source)
        failed = {g["rule"] for g in result["guards"] if not g["passed"]}
        self.assertEqual(failed, {"forbidden_patterns/0", "forbidden_patterns/1", "required_files", "forbidden_files"})
        self.assertNotIn("warn only", " ".join(result["reasons"]))
        blocked = self.submit(source, blockers=[{"kind": "needs-review", "detail": "Which store wins?"}])
        self.assertEqual((blocked["verdict"], blocked["reasons"], blocked["commands"]), ("FAILED", ["needs-review: Which store wins?"], []))

    def test_required_file_is_a_committed_file_not_a_directory(self):
        # Prediction: with required_files naming report.md and notes.md, a source that commits report.md as a directory
        # and notes.md as a file fails the required_files guard for report.md only. Before: the directory satisfied it.
        self.inputs({"verification_commands": self.commands, "required_files": ["report.md", "notes.md"]})
        self.write("report.md/part.md", "part\n")
        self.write("notes.md", "notes\n")
        source = self.product()
        result = self.submit(source)
        self.assertEqual([(g["subject"], g["passed"]) for g in result["guards"] if g["rule"] == "required_files"],
                         [("report.md", False), ("notes.md", True)])
        self.assertEqual(result["verdict"], "FAILED")

    def test_max_deps_added_counts_the_names_the_root_package_json_gains(self):
        """P4-3. Prediction: under the default limit 0 with a passing check, one dependency added to a one-line
        package.json (none at the inputs) counts 1 and fails acceptance; two appended to a multi-line one count 2; a name
        moved from dependencies to devDependencies counts 0 and is accepted; an invalid package.json fails the guard,
        naming it. A leading UTF-8 BOM, which npm and Node accept, is ignored: with one at both commits, one added
        counts 1. A duplicate key (its last value wins) and a null dependencies section, which npm also reads, count 0
        and are accepted; NaN, which npm rejects, fails the guard. Invalid inputs fail before an invalid candidate,
        naming inputs and the base repair/new loop action; invalid candidates name the candidate and its repair.
        The action survives the queue's 200-character first-reason collapse, with parser detail after it."""
        passing = {"verification_commands": [{"argv": [sys.executable, "-c", "pass"], "contract_refs": ["R1"]}]}

        def guard(inputs, source):
            if inputs is not None:
                self.write("package.json", json.dumps(inputs, indent=2))
            self.inputs(passing)
            self.write("package.json", source)
            commit = self.commit("product")
            result = self.submit(commit)
            return commit, result, next(g for g in result["guards"] if g["rule"] == "max_deps_added")

        with self.subTest("one-line add"):
            _, result, deps = guard(None, json.dumps({"name": "app", "dependencies": {"left-pad": "1.0.0"}}))
            self.assertEqual((deps["subject"], result["reasons"]), ("1 added, limit 0", ["failed: guard max_deps_added 1 added, limit 0"]))
        with self.subTest("multi-line add of 2"):
            _, _, deps = guard({"dependencies": {"a": "1"}}, json.dumps({"dependencies": {"a": "1", "b": "1", "c": "1"}}, indent=2))
            self.assertEqual((deps["subject"], deps["passed"]), ("2 added, limit 0", False))
        with self.subTest("move"):
            _, result, deps = guard({"dependencies": {"a": "1", "b": "1"}, "devDependencies": {"c": "1"}},
                                    json.dumps({"dependencies": {"b": "1"}, "devDependencies": {"a": "1", "c": "1"}}, indent=2))
            self.assertEqual((deps["subject"], result["verdict"]), ("0 added, limit 0", "ACCEPTED"))
        with self.subTest("invalid"):
            commit, result, deps = guard({"dependencies": {"a": "1"}}, '{"dependencies": {"a": "1",}}\n')
            self.assertEqual((deps["passed"], result["verdict"]), (False, "FAILED"))
            self.assertTrue(deps["subject"].startswith(f"candidate package.json at {commit} is invalid; fix it in the candidate."))
        with self.subTest("BOM"):
            self.write("package.json", "\ufeff" + json.dumps({"dependencies": {"a": "1"}}))
            _, _, deps = guard(None, "\ufeff" + json.dumps({"dependencies": {"a": "1", "b": "1"}}))
            self.assertEqual(deps["subject"], "1 added, limit 0")
        with self.subTest("duplicate key and null"):
            self.write("package.json", '{"dependencies": null, "scripts": {"a": "1"}, "scripts": {"b": "2"}}')
            _, result, deps = guard(None, '{"dependencies": {"a": "1"}, "dependencies": null}')
            self.assertEqual((deps["subject"], result["verdict"]), ("0 added, limit 0", "ACCEPTED"))
        with self.subTest("NaN"):
            commit, result, deps = guard({"dependencies": {"a": "1"}}, '{"config": {"threshold": NaN}}')
            self.assertEqual((deps["passed"], result["verdict"]), (False, "FAILED"))
            self.assertTrue(deps["subject"].startswith(f"candidate package.json at {commit} is invalid; fix it in the candidate."))
        with self.subTest("invalid inputs precede invalid candidate"):
            self.write("package.json", "{")
            _, result, deps = guard(None, "[")
            self.assertEqual((deps["passed"], result["verdict"]), (False, "FAILED"))
            self.assertTrue(deps["subject"].startswith(f"inputs package.json at {self.packet['inputs_sha']} unreadable; limit cannot apply."))
            one_line = runpy.run_path(str(Path(__file__).with_name("queue.py")))["one_line"]
            for size in (40, 64):
                reason = result["reasons"][0].replace(self.packet["inputs_sha"], "a" * size)
                self.assertIn("Fix base: regular npm-valid file; start a new loop", one_line(reason))

    @unittest.skipIf(os.name == "nt", "a symbolic link needs a privilege on Windows")
    def test_max_deps_added_rejects_symlinks(self):
        """Prediction: a candidate package.json symlink to a file named '{}' containing a dependency fails the guard,
        naming the candidate, symlink and target; before, the target text parsed as an empty object and passed limit 0.
        An ordinary candidate symlink also names its target and candidate repair. An inputs symlink fails first even
        when the candidate is invalid JSON, naming inputs and the base repair/new loop action."""
        passing = {"verification_commands": [{"argv": [sys.executable, "-c", "pass"], "contract_refs": ["R1"]}]}
        package = self.work / "package.json"
        one_line = runpy.run_path(str(Path(__file__).with_name("queue.py")))["one_line"]
        for side, target in (("candidate", "{}"), ("inputs", "deps.json"), ("candidate", "deps.json")):
            with self.subTest(side=side, target=target):
                package.unlink(missing_ok=True)
                self.write(target, json.dumps({"dependencies": {"hidden": "1"}}))
                if side == "inputs":
                    package.symlink_to(target)
                else:
                    self.write("package.json", "{}")
                self.inputs(passing)
                package.unlink()
                if side == "candidate":
                    package.symlink_to(target)
                else:
                    self.write("package.json", "[")
                source = self.commit("product")
                result = self.submit(source)
                deps = next(g for g in result["guards"] if g["rule"] == "max_deps_added")
                self.assertEqual((deps["passed"], result["verdict"]), (False, "FAILED"))
                commit = self.packet["inputs_sha"] if side == "inputs" else source
                self.assertTrue(deps["subject"].startswith(f"{side} package.json at {commit}"))
                self.assertIn(f"symlink to {target!r}", deps["subject"])
                action = "Fix base: regular npm-valid file; start a new loop" if side == "inputs" else "fix it in the candidate."
                self.assertIn(action, one_line(result["reasons"][0]))

    def test_max_deps_added_requires_regular_blobs(self):
        """Prediction: both regular blob modes count names; a tree or gitlink at package.json fails the guard with
        its kind and candidate repair, rather than escaping as an AcceptanceError without a guard subject."""
        self.write("package.json", '{"dependencies": {"a": "1"}}')
        self.inputs()
        inputs = self.packet["inputs_sha"]
        blob = self.g("rev-parse", f"{inputs}:package.json")
        tree = self.g("rev-parse", f"{inputs}^{{tree}}")
        for mode, kind, oid in (("100644", "blob", blob), ("100755", "blob", blob),
                                ("040000", "tree", tree), ("160000", "commit", inputs)):
            with self.subTest(mode=mode):
                made = subprocess.run(["git", "-C", str(self.work), "mktree"],
                                      input=f"{mode} {kind} {oid}\tpackage.json\n".encode(), capture_output=True, check=True)
                source = self.g("commit-tree", made.stdout.decode().strip(), "-p", inputs, "-m", "package kind")
                deps = next(g for g in guard_results(self.packet, {}, source) if g["rule"] == "max_deps_added")
                if kind == "blob":
                    self.assertEqual(dependency_names(self.work, source), {"a"})
                    self.assertEqual((deps["passed"], deps["subject"]), (True, "0 added, limit 0"))
                else:
                    self.assertFalse(deps["passed"])
                    self.assertTrue(deps["subject"].startswith(f"candidate package.json at {source} is invalid; fix it in the candidate."))
                    self.assertIn("gitlink" if kind == "commit" else kind, deps["subject"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    actions = parser.add_subparsers(dest="action")
    runner = actions.add_parser("run")
    runner.add_argument("--packet", required=True)
    runner.add_argument("--source")
    acceptance = actions.add_parser("accept")
    acceptance.add_argument("--packet", required=True)
    acceptance.add_argument("--submission", required=True)
    args = parser.parse_args()
    if args.self_test:
        result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromTestCase(AcceptanceTests))
        if result.wasSuccessful():
            print(f"acceptance self-test: PASS ({result.testsRun} tests)")
        return 0 if result.wasSuccessful() else 1
    if args.action is None:
        parser.error("run or accept is required")
    try:
        if args.action == "run":
            path, result = run(args.packet, args.source)
            output = {"status": "CHECKED", "result": str(path), "passed": not result["reasons"], "reasons": result["reasons"]}
        else:
            result = accept(args.packet, args.submission)
            output = {"status": result["verdict"], "result": str(Path(load_packet(args.packet)["worktree"]) / LOOP_DIR / "acceptance.json"),
                      "reasons": result["reasons"]}
        print(json.dumps(output, sort_keys=True))
        return 0
    except (AcceptanceError, OSError, KeyError, TypeError, ValueError) as exc:
        print(json.dumps({"status": "BLOCKED", "reason": str(exc)}, sort_keys=True))
        return 1


if __name__ == "__main__":
    shared("platform-support")["configure_utf8"]()
    sys.exit(main())

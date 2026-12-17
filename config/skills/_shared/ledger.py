#!/usr/bin/env python3
"""The finding ledger of principle 4's review loop (review-loop.md).

One JSON line per CRITICAL or HIGH finding, and one per review pass that has none, kept for each change in
`<git common dir>/devlyn-ledger/<change>.jsonl`: a removed worktree, a rebuild in a fresh context and a later retry
all read the same history, and no commit carries it. The rung a family's finding takes is counted from the ledger
(principle 4: a family that fails again is not patched again), never remembered, and `add` refuses a disposition
its rung does not allow.

  ledger.py add  [--repo DIR] --change NAME '<one JSON object>'
  ledger.py rung [--repo DIR] --change NAME --family ID --round N
  ledger.py --self-test
"""
from __future__ import annotations

import argparse
import datetime
import functools
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import quote, unquote

sys.dont_write_bytecode = True
SHARED = Path(__file__).resolve().parent
DIRECTORY = "devlyn-ledger"
WRITTEN_AT = "%Y-%m-%dT%H:%M:%SZ"
FAMILY = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")
SEVERITIES = ("CRITICAL", "HIGH")
# What a finding is about: another surface, entry point, layer or stored data that must agree; ordering, concurrency,
# restart, duplicate or interrupted steps; malformed, hostile or unusual-but-valid input; the rule computes the wrong
# result; a security hole; the change does not do what was asked; a build, type check, lint or test fails.
CATEGORIES = ("consumer", "interleaving", "edge-input", "logic", "security", "intent", "compiler")
FINDING_KEYS = {"round", "family", "severity", "category", "on_fix", "disposition", "invariant", "cases"}
ACTIONS = {
    1: "repair the invariant: every case, its one place, remove the cause, one test over all cases",
    2: "replace the mechanism with a closed one, keeping the promised behavior",
    3: "rebuild the slice alone in a fresh context from the request, the contract and this ledger",
    4: "park the slice: it does not ship; keep the rest moving, tell the user, retry it later from this ledger",
}
# The dispositions each rung allows: a parked slice is never repaired in its change, and nothing below the last
# rung is parked. A rejection is always allowed and needs its reason.
DISPOSITIONS = {rung: ("parked" if rung == 4 else "repaired", "rejected") for rung in ACTIONS}


class LedgerError(Exception):
    pass


@functools.cache
def strict_json():
    return runpy.run_path(str(SHARED / "expected-contract.py"))["loads_strict_json"]


def loads(text):
    return strict_json()(text)


def common_dir(repo):
    result = subprocess.run(["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True, encoding="utf-8")
    if result.returncode != 0:
        raise LedgerError(f"not a Git checkout: {repo}")
    return Path(result.stdout.strip())


def ledger_dir(repo):
    return common_dir(repo) / DIRECTORY


def ledger_path(repo, change):
    """A change keeps one ledger for its whole life, named by its first branch or a drained task's identity."""
    name = quote(change, safe="")
    if not change.strip() or len(name) > 200:
        raise LedgerError(f"change name must be 1 to 200 characters once encoded: {change!r}")
    return ledger_dir(repo) / f"{name}.jsonl"


def change_name(path):
    return unquote(Path(path).name.removesuffix(".jsonl"))


def text(value):
    return isinstance(value, str) and bool(value.strip())


def written_at(line):
    return datetime.datetime.strptime(line["at"], WRITTEN_AT).replace(tzinfo=datetime.timezone.utc)


def check_line(line, stored=False):
    """A clean pass `{round, clean: true}`, or a finding. The helper stamps `at`, and a finding's `rung`, when it
    stores the line, so a caller passes neither."""
    if not isinstance(line, dict) or not isinstance(line.get("round"), int) or isinstance(line["round"], bool) \
            or line["round"] < 1:
        raise LedgerError("a line needs a round, a whole number from 1")
    if stored:
        try:
            written_at(line)
        except (KeyError, TypeError, ValueError):
            raise LedgerError("a stored line carries the UTC time it was written") from None
    if "clean" in line:
        if set(line) != {"round", "clean"} | ({"at"} if stored else set()) or line["clean"] is not True:
            raise LedgerError('a clean pass is {"round": <n>, "clean": true}')
        return line
    if stored and line.get("rung") not in ACTIONS:
        raise LedgerError("a stored finding carries the rung 1 to 4 it was given")
    keys = set(line) - ({"at", "rung"} if stored else set())
    allowed = FINDING_KEYS | ({"reason"} if line.get("disposition") == "rejected" else set())
    if keys != allowed:
        missing, extra = sorted(allowed - keys), sorted(keys - allowed)
        raise LedgerError(f"a finding needs exactly {sorted(allowed)}; missing {missing}, unknown {extra}")
    if not (isinstance(line["family"], str) and FAMILY.fullmatch(line["family"])):
        raise LedgerError("family is an id of lowercase letters, digits and inner hyphens, at most 64 characters")
    if line["severity"] not in SEVERITIES:
        raise LedgerError(f"severity is one of {', '.join(SEVERITIES)}: the ledger holds only those")
    if line["category"] not in CATEGORIES:
        raise LedgerError(f"category is one of {', '.join(CATEGORIES)}")
    if not isinstance(line["on_fix"], bool):
        raise LedgerError("on_fix is true when the finding is in or beside the previous repair, else false")
    if line["disposition"] not in ("repaired", "rejected", "parked"):
        raise LedgerError("disposition is repaired, rejected or parked")
    if line["disposition"] == "rejected" and not text(line["reason"]):
        raise LedgerError("a rejected finding needs its reason")
    if not text(line["invariant"]):
        raise LedgerError("invariant is the one sentence the finding violates")
    if not (isinstance(line["cases"], list) and line["cases"] and all(text(case) for case in line["cases"])):
        raise LedgerError("cases lists every case found, each as text")
    return line


def read(path):
    """Every line of a ledger, each checked; a ledger that does not exist yet is empty."""
    try:
        # A line ends at "\n" only: JSON text may hold every other line separator as it is.
        *rows, rest = Path(path).read_bytes().decode("utf-8").split("\n")
    except FileNotFoundError:
        return []
    except UnicodeDecodeError as exc:
        raise LedgerError(f"{path}: {exc}") from exc
    if rest:
        raise LedgerError(f"{path} line {len(rows) + 1}: cut off before its newline")
    lines = []
    for number, row in enumerate(rows, 1):
        try:
            line = check_line(loads(row), stored=True)
        except (LedgerError, ValueError) as exc:
            raise LedgerError(f"{path} line {number}: {exc}") from exc
        lines.append(line)
    return lines


def rung(lines, family, round_):
    """1 for a family's first failing round, one more for each earlier round it failed again, at most 4.
    A rejected finding is not a failure of its family."""
    failed = {line["round"] for line in lines
              if line.get("family") == family and line["round"] < round_ and line["disposition"] != "rejected"}
    return min(len(failed) + 1, 4)


def add(repo, change, line):
    line = check_line(line)
    path = ledger_path(repo, change)
    lines = read(path)
    same_round = [old for old in lines if old["round"] == line["round"]]
    if "clean" in line and any("clean" not in old for old in same_round):
        raise LedgerError(f"round {line['round']} already has findings; it is not clean")
    if "clean" not in line:
        if any("clean" in old for old in same_round):
            raise LedgerError(f"round {line['round']} is recorded clean; it has no findings")
        if any(old.get("family") == line["family"] for old in same_round):
            raise LedgerError(f"family {line['family']} already has a finding in round {line['round']}: "
                              "one finding per invariant, so merge the cases into it")
        line["rung"] = rung(lines, line["family"], line["round"])
        if line["disposition"] not in DISPOSITIONS[line["rung"]]:
            raise LedgerError(f"family {line['family']} is at rung {line['rung']} ({ACTIONS[line['rung']]}); "
                              f"its disposition is {' or '.join(DISPOSITIONS[line['rung']])}")
    line["at"] = datetime.datetime.now(datetime.timezone.utc).strftime(WRITTEN_AT)
    path.parent.mkdir(exist_ok=True)
    data = (json.dumps(line, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    return line


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--self-test", action="store_true")
    actions = parser.add_subparsers(dest="action")
    for name in ("add", "rung"):
        action = actions.add_parser(name)
        action.add_argument("--repo", default=".")
        action.add_argument("--change", required=True)
    actions.choices["add"].add_argument("line", help="one JSON object: a finding, or {\"round\": <n>, \"clean\": true}")
    actions.choices["rung"].add_argument("--family", required=True)
    actions.choices["rung"].add_argument("--round", type=int, required=True)
    args = parser.parse_args(argv)
    if args.self_test:
        result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromTestCase(LedgerTests))
        if result.wasSuccessful():
            print(f"ledger self-test: PASS ({result.testsRun} tests)")
        return 0 if result.wasSuccessful() else 1
    if args.action is None:
        parser.error("add or rung is required")
    try:
        if args.action == "add":
            output = add(args.repo, args.change, loads(args.line))
        else:
            value = rung(read(ledger_path(args.repo, args.change)), args.family, args.round)
            output = {"family": args.family, "round": args.round, "rung": value, "action": ACTIONS[value]}
    except (LedgerError, ValueError) as exc:
        print(f"ledger: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(output, ensure_ascii=False, sort_keys=True))
    return 0


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp.name) / "repo"
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)

    def tearDown(self):
        self.temp.cleanup()

    def finding(self, round_, family="send-dedupe", disposition="repaired", **extra):
        line = {"round": round_, "family": family, "severity": "HIGH", "category": "interleaving", "on_fix": round_ > 1,
                "disposition": disposition, "invariant": "a send is delivered once", "cases": ["resend after restart"]}
        return {**line, **({"reason": "unreachable in normal use"} if disposition == "rejected" else {}), **extra}

    def test_rung_climbs_once_per_failing_round_and_stops_at_park(self):
        """Prediction: a family's findings in rounds 1, 2, 3, 4 and 5 take rungs 1, 2, 3, 4, 4; a rejected finding
        and another family's findings do not count. The disposition each rung allows is enforced at write."""
        add(self.repo, "feat/x", self.finding(1, "other-family"))
        rungs = [add(self.repo, "feat/x", self.finding(round_, disposition=disposition))["rung"]
                 for round_, disposition in ((1, "repaired"), (2, "rejected"), (3, "repaired"), (4, "repaired"),
                                             (5, "parked"), (6, "parked"))]
        self.assertEqual(rungs, [1, 2, 2, 3, 4, 4])
        lines = read(ledger_path(self.repo, "feat/x"))
        self.assertEqual([line["rung"] for line in lines if line["family"] == "send-dedupe"], rungs)
        # Violating control: counting the rejected round 2 as a failure would put round 3 at rung 3.
        self.assertEqual(rung([{**line, "disposition": "repaired"} for line in lines], "send-dedupe", 3), 3)

    def test_disposition_must_match_the_rung(self):
        """Prediction: parking below rung 4 and repairing at rung 4 are refused, naming the rung's action."""
        with self.assertRaisesRegex(LedgerError, "rung 1 .*repaired or rejected"):
            add(self.repo, "c", self.finding(1, disposition="parked"))
        for round_ in (1, 2, 3):
            add(self.repo, "c", self.finding(round_))
        with self.assertRaisesRegex(LedgerError, "rung 4 .*parked or rejected"):
            add(self.repo, "c", self.finding(4))
        self.assertEqual(add(self.repo, "c", self.finding(4, disposition="parked"))["rung"], 4)

    def test_one_finding_per_family_per_round_and_clean_rounds_are_exclusive(self):
        add(self.repo, "c", self.finding(1))
        with self.assertRaisesRegex(LedgerError, "merge the cases"):
            add(self.repo, "c", self.finding(1))
        with self.assertRaisesRegex(LedgerError, "not clean"):
            add(self.repo, "c", {"round": 1, "clean": True})
        add(self.repo, "c", {"round": 2, "clean": True})
        with self.assertRaisesRegex(LedgerError, "recorded clean"):
            add(self.repo, "c", self.finding(2, family="new-family"))

    def test_malformed_lines_are_refused_before_anything_is_written(self):
        bad = [{"round": 0, "clean": True}, {"round": True, "clean": True}, {"round": 1, "clean": False},
               self.finding(1, family="Bad Family"), self.finding(1, severity="MEDIUM"), self.finding(1, category="style"),
               self.finding(1, on_fix="no"), self.finding(1, cases=[]), self.finding(1, invariant=" "),
               {**self.finding(1, disposition="rejected"), "reason": ""}, self.finding(1, rung=1),
               {key: value for key, value in self.finding(1).items() if key != "cases"}]
        for line in bad:
            with self.subTest(line=line), self.assertRaises(LedgerError):
                add(self.repo, "c", line)
        self.assertFalse(ledger_dir(self.repo).exists())

    def test_a_line_ends_at_its_newline_only_and_any_other_damage_is_named(self):
        """Prediction: text holding other line separators reads back whole; a line cut off before its newline, a time
        in another form and bytes that are not UTF-8 are each refused as a LedgerError that names the ledger."""
        cases = ["paste a\u2028b", "a\u0085b", "a\u2029b", "a\r\nb", "이어\x1c쓰기"]
        stored = add(self.repo, "c", self.finding(1, cases=cases))
        path = ledger_path(self.repo, "c")
        self.assertEqual(read(path), [stored])
        self.assertEqual(add(self.repo, "c", self.finding(2))["rung"], 2)
        whole = path.read_bytes()
        for damage in (whole[:-1], whole.replace(stored["at"].encode(), b"yesterday"), whole + b"\xff\n"):
            with self.subTest(damage=damage[-40:]):
                path.write_bytes(damage)
                with self.assertRaisesRegex(LedgerError, "c.jsonl"):
                    read(path)

    def test_ledger_lives_in_the_common_git_dir_and_survives_a_removed_worktree(self):
        subprocess.run(["git", "-C", str(self.repo), "commit", "-q", "--allow-empty", "-m", "base"], check=True,
                       env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                            "GIT_COMMITTER_EMAIL": "t@t"})
        tree = Path(self.temp.name) / "tree"
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-q", str(tree)], check=True)
        add(tree, "feat/a b", self.finding(1))
        path = ledger_dir(self.repo) / "feat%2Fa%20b.jsonl"
        self.assertEqual(change_name(path), "feat/a b")
        subprocess.run(["git", "-C", str(self.repo), "worktree", "remove", str(tree)], check=True)
        self.assertEqual(rung(read(path), "send-dedupe", 2), 2)

    def test_command_line_prints_the_rung_and_refuses_with_a_reason(self):
        def run(*args):
            return subprocess.run([sys.executable, str(Path(__file__).resolve()), *args], capture_output=True,
                                  text=True, encoding="utf-8")
        self.assertEqual(run("add", "--repo", str(self.repo), "--change", "c", json.dumps(self.finding(1))).returncode, 0)
        out = run("rung", "--repo", str(self.repo), "--change", "c", "--family", "send-dedupe", "--round", "2")
        self.assertEqual(json.loads(out.stdout), {"family": "send-dedupe", "round": 2, "rung": 2, "action": ACTIONS[2]})
        refused = run("add", "--repo", str(self.repo), "--change", "c", '{"round": 1, "round": 2, "clean": true}')
        self.assertEqual((refused.returncode, refused.stdout), (1, ""))
        self.assertIn("ledger:", refused.stderr)
        damaged = ledger_path(self.repo, "c")
        with open(damaged, "a", encoding="utf-8") as handle:
            handle.write("{not json}\n")
        out = run("rung", "--repo", str(self.repo), "--change", "c", "--family", "send-dedupe", "--round", "2")
        self.assertEqual(out.returncode, 1)
        self.assertIn("line 2", out.stderr)


if __name__ == "__main__":
    sys.exit(main())

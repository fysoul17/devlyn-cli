#!/usr/bin/env python3
"""The weekly scorecard of a repository: how fast changes merge, how large they are, how much repair follows the
first commit and, where the review loop keeps a ledger (review-loop.md), how review converges.

  scorecard.py [--repo DIR] [--rev REV] [--since YYYY-MM-DD] [--until YYYY-MM-DD]
  scorecard.py --self-test

The window is whole local days, both ends included; the default is the seven days ending today. A merged change is a
first-parent commit of REV (default origin/HEAD, else HEAD) committed in the window: a merge commit, whose branch is
its second parent, or a squash merge whose subject ends in `(#N)`, whose commits GitHub keeps (`gh pr view`). Every
other first-parent commit is a direct commit. Counting follows the 2026-12 velocity baseline: hours run from the
earliest author date on the branch to the merge; code files leave out lockfiles, JSON, Markdown, snapshots and
images; a fix commit is one whose subject starts `fix:`, `fix(` or `fix!` after the branch's first commit. A number
that cannot be read is counted as unknown, never as zero.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
from pathlib import Path
import re
import runpy
import statistics
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
SHARED = Path(__file__).resolve().parent
NOT_CODE = re.compile(r"(?:\.lockb?|-lock\.yaml|\.json|\.md|\.snap|\.svg|\.png)$", re.I)
FIX = re.compile(r"fix[(:!]")
SQUASH = re.compile(r"\(#(\d+)\)$")
MERGE = re.compile(r"^Merge pull request #(\d+) ")


def git(repo, *args):
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if result.returncode != 0:
        raise ValueError(f"git {' '.join(args[:2])}: {result.stderr.decode('utf-8', 'replace').strip()}")
    return result.stdout.decode("utf-8", "replace")


def records(output, end="\n"):
    """Git ends every record, so only its own ending splits them: a subject or a path may hold any other separator."""
    return output.split(end)[:-1]


def default_rev(repo):
    probe = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", "origin/HEAD^{commit}"],
                           capture_output=True)
    return "origin/HEAD" if probe.returncode == 0 else "HEAD"


def moment(seconds):
    return datetime.datetime.fromtimestamp(int(seconds), datetime.timezone.utc)


def numstat(repo, base, head):
    """(all files, code files, code lines) of the change from base to head."""
    files = code = lines = 0
    for row in records(git(repo, "diff", "--numstat", "-z", "--no-renames", base, head), "\0"):
        added, deleted, path = row.split("\t", 2)
        files += 1
        if not NOT_CODE.search(path):
            code += 1
            lines += sum(int(n) for n in (added, deleted) if n != "-")
    return files, code, lines


def branch_commits(repo, base, head):
    """[(author time, subject, is merge)] of base..head, oldest first."""
    out = []
    for row in records(git(repo, "log", "--reverse", "--format=%P%x00%at%x00%s", f"{base}..{head}")):
        parents, authored, subject = row.split("\0", 2)
        out.append((moment(authored), subject, len(parents.split()) > 1))
    return out


def gh_commits(repo, number, run=subprocess.run):
    """A squash-merged PR's commits as GitHub keeps them, or None when gh cannot say."""
    try:
        result = run(["gh", "pr", "view", str(number), "--json", "commits"], cwd=str(repo), capture_output=True,
                     text=True, encoding="utf-8")
        if result.returncode != 0:
            return None
        return [(datetime.datetime.fromisoformat(c["authoredDate"].replace("Z", "+00:00")), c["messageHeadline"], False)
                for c in json.loads(result.stdout)["commits"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def pct(values, p):
    """Linear interpolation between closest ranks (statistics.quantiles' inclusive method)."""
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * p
    low = int(k)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (k - low)


def spread(values, digits=1):
    if not values:
        return {"median": None, "p90": None}
    rounded = lambda value: round(value, digits) if digits else round(value)
    return {"median": rounded(statistics.median(values)), "p90": rounded(pct(values, 0.9))}


def changes(repo, rev, start, end, pr_commits=gh_commits):
    merged, direct = [], 0
    for row in records(git(repo, "log", "--first-parent", "--format=%H%x00%P%x00%ct%x00%s", rev)):
        sha, parents, committed, subject = row.split("\0", 3)
        when = moment(committed)
        if not start <= when < end:
            continue
        parents = parents.split()
        squash = SQUASH.search(subject)
        if len(parents) > 1:
            commits = branch_commits(repo, parents[0], parents[1])
            number = MERGE.match(subject)
        elif squash and parents:
            commits = pr_commits(repo, int(squash.group(1)))
            number = squash
        else:
            direct += 1
            continue
        files, code, lines = numstat(repo, parents[0], sha)
        own = None if commits is None else [subject for _, subject, is_merge in commits if not is_merge]
        merged.append({"pr": int(number.group(1)) if number else None, "merged": when, "files": files, "code": code,
                       "lines": lines,
                       "hours": None if not commits else (when - min(t for t, _, _ in commits)).total_seconds() / 3600,
                       "fixes": None if own is None else sum(1 for s in own[1:] if FIX.match(s))})
    return merged, direct


def ledger_summary(repo, start, end):
    """Review convergence over the ledgers whose latest line falls in the window; None when the repository keeps none."""
    ledger = runpy.run_path(str(SHARED / "ledger.py"))
    directory = ledger["ledger_dir"](repo)
    if not directory.is_dir():
        return None
    counted, unreadable = [], []
    for path in sorted(directory.glob("*.jsonl")):
        try:
            lines = ledger["read"](path)
        except ledger["LedgerError"] as exc:
            unreadable.append({"change": ledger["change_name"](path), "reason": str(exc)})
            continue
        latest = max((ledger["written_at"](line) for line in lines), default=None)
        if latest and start <= latest < end:
            counted.append(lines)
    first = [lines for lines in counted if any(line["round"] == 1 for line in lines)]
    clean = [lines for lines in first if any(line["round"] == 1 and line.get("clean") for line in lines)]
    families, reopened, reached = 0, 0, {str(n): 0 for n in range(5)}
    for lines in counted:
        failing = {}
        for line in lines:
            if "family" in line and line["disposition"] != "rejected":
                failing.setdefault(line["family"], set()).add(line["round"])
        families += len({line["family"] for line in lines if "family" in line})
        reopened += sum(1 for rounds in failing.values() if len(rounds) > 1)
        reached[str(max((line["rung"] for line in lines if "family" in line and line["disposition"] != "rejected"),
                        default=0))] += 1
    rate = lambda part, whole: round(part / whole, 3) if whole else None
    return {"changes": len(counted), "unreadable": unreadable,
            "first_review_clean": {"clean": len(clean), "reviewed": len(first), "rate": rate(len(clean), len(first))},
            "families": {"total": families, "reopened": reopened, "rate": rate(reopened, families)},
            "rung_reached": reached}


def scorecard(repo, since, until, rev=None, tz=None, pr_commits=gh_commits):
    tz = tz or datetime.datetime.now().astimezone().tzinfo
    start = datetime.datetime.combine(since, datetime.time(), tz)
    end = datetime.datetime.combine(until + datetime.timedelta(days=1), datetime.time(), tz)
    rev = rev or default_rev(repo)
    merged, direct = changes(repo, rev, start, end, pr_commits)
    days = (until - since).days + 1
    hours = [c["hours"] for c in merged if c["hours"] is not None]
    fixes = [c["fixes"] for c in merged if c["fixes"] is not None]
    return {
        "repo": str(Path(repo).resolve()), "rev": rev, "since": since.isoformat(), "until": until.isoformat(),
        "days": days, "merged": len(merged), "merged_per_day": round(len(merged) / days, 1), "direct_commits": direct,
        "first_commit_to_merge_hours": {**spread(hours), "unknown": len(merged) - len(hours)},
        "code_files_per_merge": spread([c["code"] for c in merged]),
        "all_files_per_merge": spread([c["files"] for c in merged]),
        "code_lines_per_merge": spread([c["lines"] for c in merged], 0),
        "fix_commits_after_first": {
            "mean": round(statistics.mean(fixes), 2) if fixes else None,
            "merges_with_3_or_more": sum(1 for n in fixes if n >= 3), "unknown": len(merged) - len(fixes)},
        "ledger": ledger_summary(repo, start, end),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--rev")
    parser.add_argument("--since", type=datetime.date.fromisoformat)
    parser.add_argument("--until", type=datetime.date.fromisoformat)
    args = parser.parse_args(argv)
    if args.self_test:
        result = unittest.TextTestRunner(verbosity=1).run(
            unittest.defaultTestLoader.loadTestsFromTestCase(ScorecardTests))
        if result.wasSuccessful():
            print(f"scorecard self-test: PASS ({result.testsRun} tests)")
        return 0 if result.wasSuccessful() else 1
    until = args.until or datetime.date.today()
    since = args.since or until - datetime.timedelta(days=6)
    if since > until:
        parser.error("--since is after --until")
    try:
        print(json.dumps(scorecard(args.repo, since, until, args.rev), ensure_ascii=False, indent=2))
    except ValueError as exc:
        print(f"scorecard: {exc}", file=sys.stderr)
        return 1
    return 0


class ScorecardTests(unittest.TestCase):
    TZ = datetime.timezone(datetime.timedelta(hours=9))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp.name) / "repo"
        self.git("init", "-q", "-b", "main", str(self.repo), cwd=None)
        self.commit("chore: base", "2026-11-30T10:00:00+09:00", {"base.py": "0\n"})

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args, cwd=True, date=None):
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
               "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        if date:
            env |= {"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
        prefix = ["git", "-C", str(self.repo)] if cwd else ["git"]
        return subprocess.run(prefix + list(args), check=True, capture_output=True, text=True, env=env).stdout

    def commit(self, subject, date, files):
        for name, body in files.items():
            (self.repo / name).write_text(body, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", subject, date=date)

    def merge(self, branch, subject, date, commits):
        self.git("checkout", "-q", "-b", branch)
        for subject_, date_, files in commits:
            self.commit(subject_, date_, files)
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", subject, branch, date=date)

    def test_merges_squashes_and_direct_commits_in_the_window(self):
        """Prediction: two merges and two squashes in Dec 1-2 KST count (2 a day); a merge on Nov 30 and one on Dec 3
        do not. Hours run from the earliest author date to the merge, code leaves out lockfiles, JSON and Markdown,
        fix commits after the first are counted, and a squash whose commits gh cannot give is unknown, not zero."""
        self.merge("old", "Merge pull request #1 from o/old", "2026-11-30T23:59:00+09:00",
                   [("feat: old", "2026-11-30T20:00:00+09:00", {"old.py": "1\n"})])
        self.merge("a", "Merge pull request #2 from o/a", "2026-12-01T05:00:00+09:00",
                   [("feat: a", "2026-12-01T00:00:00+09:00", {"a.py": "1\n2\n", "package-lock.json": "{}\n"}),
                    ("fix: a1", "2026-12-01T01:00:00+09:00", {"a.py": "1\n3\n", "README.md": "x\n"}),
                    ("fix(a): a2", "2026-12-01T02:00:00+09:00", {"a.py": "4\n"}),
                    ("fix!: a3", "2026-12-01T03:00:00+09:00", {"b.ts": "5\n"}),
                    ("prefix fix: not one", "2026-12-01T04:00:00+09:00", {"c.rs": "6\n"})])
        self.merge("b", "Merge branch 'b'", "2026-12-02T12:00:00+09:00",
                   [("fix: b first", "2026-12-02T10:00:00+09:00", {"d.py": "7\n"})])
        self.commit("feat: squashed (#9)", "2026-12-02T13:00:00+09:00", {"e.py": "8\n", "e.snap": "9\n"})
        self.commit("feat: squashed, gh down (#10)", "2026-12-02T14:00:00+09:00", {"f.py": "8\n"})
        self.commit("chore: direct", "2026-12-02T15:00:00+09:00", {"g.py": "1\n"})
        self.merge("late", "Merge pull request #3 from o/late", "2026-12-03T00:00:00+09:00",
                   [("feat: late", "2026-12-02T23:00:00+09:00", {"h.py": "1\n"})])
        calls = []

        def pr_commits(repo, number):
            calls.append(number)
            return [(datetime.datetime(2026, 12, 2, 1, tzinfo=self.TZ), "feat: s", False),
                    (datetime.datetime(2026, 12, 2, 3, tzinfo=self.TZ), "fix: s", False)] if number == 9 else None
        card = scorecard(self.repo, datetime.date(2026, 12, 1), datetime.date(2026, 12, 2), "main", self.TZ, pr_commits)
        self.assertEqual(calls, [10, 9])
        self.assertEqual((card["days"], card["merged"], card["merged_per_day"], card["direct_commits"]), (2, 4, 2.0, 1))
        # Hours: a 5, b 2, squash 9 12 (from 01:00 to 13:00), squash 10 unknown.
        self.assertEqual(card["first_commit_to_merge_hours"], {"median": 5.0, "p90": 10.6, "unknown": 1})
        # Code files: a has a.py, b.ts, c.rs (lockfile and README left out), b d.py, 9 e.py (snapshot left out), 10 f.py.
        self.assertEqual(card["code_files_per_merge"], {"median": 1.0, "p90": 2.4})
        self.assertEqual(card["all_files_per_merge"], {"median": 1.5, "p90": 4.1})
        self.assertEqual(card["code_lines_per_merge"], {"median": 1, "p90": 2})
        # Fixes after the first: a 3 ("prefix fix:" is not one), b 0 (its only commit is the first), 9 1, 10 unknown.
        self.assertEqual(card["fix_commits_after_first"], {"mean": 1.33, "merges_with_3_or_more": 1, "unknown": 1})
        self.assertIsNone(card["ledger"])

    def test_any_subject_and_any_file_name_is_one_record(self):
        """Prediction: subjects holding other line separators still read as one commit each, and a Markdown or JSON
        file with a Korean name, which Git quotes, is still left out of code. A UTC commit, whose ISO date Git
        ends in Z, reads on every Python."""
        self.merge("odd", "Merge pull request #4 from o/odd\u2028x", "2026-12-01T05:00:00+09:00",
                   [("feat: a\u0085b", "2026-11-30T15:00:00Z", {"메모.md": "1\n", "설정.json": "{}\n"}),
                    ("fix: c\u2028d", "2026-12-01T01:00:00+09:00", {"코드.py": "1\n2\n"})])
        card = scorecard(self.repo, datetime.date(2026, 12, 1), datetime.date(2026, 12, 1), "main", self.TZ)
        self.assertEqual((card["merged"], card["first_commit_to_merge_hours"]["median"]), (1, 5.0))
        self.assertEqual([card[key]["median"] for key in ("all_files_per_merge", "code_files_per_merge",
                                                          "code_lines_per_merge")], [3, 1, 2])
        self.assertEqual(card["fix_commits_after_first"], {"mean": 1, "merges_with_3_or_more": 0, "unknown": 0})

    def test_ledger_metrics_cover_changes_last_written_in_the_window(self):
        """Prediction: of three ledgers written in the window, one clean first review of three, one family reopened
        of three (the rejected round does not reopen its family), rungs reached 0, 1 and 2; a ledger last
        written before the window is left out and a damaged one is named, not counted."""
        ledger = runpy.run_path(str(SHARED / "ledger.py"))
        directory = ledger["ledger_dir"](self.repo)
        directory.mkdir()

        def write(change, lines, at="2026-12-01T03:00:00Z"):
            path = ledger["ledger_path"](self.repo, change)
            path.write_text("".join(json.dumps({**line, "at": at}) + "\n" for line in lines), encoding="utf-8")

        def finding(round_, family, rung, disposition="repaired"):
            return {"round": round_, "family": family, "severity": "HIGH", "category": "logic", "on_fix": round_ > 1,
                    "disposition": disposition, "invariant": "i", "cases": ["c"], "rung": rung,
                    **({"reason": "r"} if disposition == "rejected" else {})}
        write("clean", [{"round": 1, "clean": True}])
        write("feat/two", [finding(1, "gate", 1), finding(1, "parser", 1), finding(2, "gate", 2),
                           {"round": 3, "clean": True}])
        write("rejected", [finding(1, "late", 1), finding(2, "late", 2, "rejected")])
        write("old", [finding(1, "old", 1)], at="2026-11-29T00:00:00Z")
        (directory / "damaged.jsonl").write_text("{}\n", encoding="utf-8")
        card = scorecard(self.repo, datetime.date(2026, 12, 1), datetime.date(2026, 12, 2), "main", self.TZ,
                         lambda *_: None)
        self.assertEqual(card["ledger"], {
            "changes": 3, "unreadable": [{"change": "damaged", "reason": card["ledger"]["unreadable"][0]["reason"]}],
            "first_review_clean": {"clean": 1, "reviewed": 3, "rate": 0.333},
            "families": {"total": 3, "reopened": 1, "rate": 0.333},
            "rung_reached": {"0": 1, "1": 1, "2": 1, "3": 0, "4": 0}})
        self.assertIn("line 1", card["ledger"]["unreadable"][0]["reason"])

    def test_gh_commits_reads_github_and_reports_failure_as_unknown(self):
        done = lambda code, out: subprocess.CompletedProcess([], code, out, "")
        body = json.dumps({"commits": [{"authoredDate": "2026-12-01T00:00:00Z", "messageHeadline": "fix: x"}]})
        self.assertEqual(gh_commits(self.repo, 5, lambda *a, **k: done(0, body)),
                         [(datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc), "fix: x", False)])
        for result in (lambda *a, **k: done(1, ""), lambda *a, **k: done(0, "{}"),
                       lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("gh"))):
            self.assertIsNone(gh_commits(self.repo, 5, result))


if __name__ == "__main__":
    sys.exit(main())

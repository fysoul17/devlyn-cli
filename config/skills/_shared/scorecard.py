#!/usr/bin/env python3
"""The weekly scorecard of a repository: how fast changes merge, how large they are, how much repair follows the first
commit and, from the record review-loop.md defines, how review converges.

  scorecard.py [--repo DIR] [--rev REV] [--since YYYY-MM-DD] [--until YYYY-MM-DD]
  scorecard.py --self-test

The window is whole local days, both ends included; the default is the seven days ending today. A merged change is a
first-parent commit of REV (default origin/HEAD, else HEAD) committed in the window that is a merge commit, whose branch
is its second parent, or the merge commit of a pull request GitHub squashed, whose commits `gh` gives. Every other
first-parent commit is a direct commit. Counting follows the 2026-12 velocity baseline: hours run from the earliest
author date on the branch to the merge; code files leave out lockfiles, JSON, Markdown, snapshots and images; a fix
commit is one whose subject starts `fix:`, `fix(` or `fix!` after the branch's first commit. A number that cannot be
read is counted as unknown, never as zero.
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
import time
import unittest

sys.dont_write_bytecode = True
NOT_CODE = re.compile(r"(?:\.lockb?|-lock\.yaml|\.json|\.md|\.snap|\.svg|\.png|\.jpe?g|\.gif|\.webp|\.avif|\.ico|\.icns|\.bmp|\.tiff?)$", re.I)
FIX = re.compile(r"fix[(:!]")
NUMBERED = re.compile(r"\(#\d+\)$")
REVIEW = re.compile(r"^Review \d+: (?:clean|\d[^(\n]*\((.*)\); (?:fixed|parked))\s*$", re.M)
LISTED, COMMITS = 1000, 100  # As many pull requests as one search gives, and commits as one `gh pr view` gives.


def git(repo, *args):
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if result.returncode != 0:
        raise ValueError(f"git {' '.join(args[:2])}: {result.stderr.decode('utf-8', 'replace').strip()}")
    return result.stdout.decode("utf-8", "replace")


def gh(repo, *args):
    """What gh prints, as JSON, or None when it cannot say."""
    try:
        result = subprocess.run(["gh", *args], cwd=str(repo), capture_output=True)
        return json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, ValueError):
        return None


def records(output, end="\n"):
    """Git ends every record, so only its own ending splits them: a subject or a path may hold any other separator."""
    return output.split(end)[:-1]


def commit_of(repo, rev):
    """The one commit `rev` names: an option, a range or a path names none."""
    commit = git(repo, "rev-parse", "--verify", "--end-of-options", rev + "^{commit}").strip()
    if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        raise ValueError(f"{rev!r} does not name one commit")
    return commit


def moment(seconds):
    return datetime.datetime.fromtimestamp(int(seconds), datetime.timezone.utc)


def midnight(day, tz=None):
    """The start of a local day, by the offset that day itself has."""
    start = datetime.datetime.combine(day, datetime.time())
    return start.replace(tzinfo=tz) if tz else start.astimezone()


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
    """[(author time, subject)] of base..head, oldest first, merges with the subject None."""
    out = []
    for row in records(git(repo, "log", "--reverse", "--format=%P%x00%at%x00%s", f"{base}..{head}")):
        parents, authored, subject = row.split("\0", 2)
        out.append((moment(authored), None if len(parents.split()) > 1 else subject))
    return out


def merged_prs(repo, since, until, gh):
    """{merge commit: pull request} GitHub merged around the window, or None when it cannot list them all."""
    day = datetime.timedelta(days=1)
    rows = gh(repo, "pr", "list", "--state", "merged", "--limit", str(LISTED), "--search", f"merged:{since - day}..{until + day}",
              "--json", "number,mergeCommit,body")
    return None if rows is None or len(rows) >= LISTED else {row["mergeCommit"]["oid"]: row for row in rows if row["mergeCommit"]}


def squashed_commits(repo, number, gh):
    """A squashed pull request's commits as branch_commits gives them, or None when GitHub does not give them all."""
    commits = (gh(repo, "pr", "view", str(number), "--json", "commits") or {}).get("commits")
    return [(datetime.datetime.fromisoformat(c["authoredDate"].replace("Z", "+00:00")), c["messageHeadline"])
            for c in commits] if commits and len(commits) < COMMITS else None


def pct(values, p):
    """Linear interpolation between closest ranks (statistics.quantiles' inclusive method)."""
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


def review_passes(text):
    """The rungs each recorded pass put a repair on, so an empty list for a pass that asked for none."""
    return [[int(rung) for rung in re.findall(r", rung ([1-4])\b", families)] for families in REVIEW.findall(text)]


def changes(repo, commit, start, end, prs, gh):
    merged, direct, reviews = [], 0, []
    for row in records(git(repo, "log", "-z", "--first-parent", "--format=%H%x1f%P%x1f%ct%x1f%B", commit), "\0"):
        sha, parents, committed, message = row.split("\x1f", 3)
        when, parents = moment(committed), parents.split()
        if not start <= when < end:
            continue
        pr = (prs or {}).get(sha)
        if passes := review_passes(pr["body"] if pr else message):
            reviews.append(passes)
        if len(parents) > 1:
            commits = branch_commits(repo, *parents[:2])
        elif parents and (pr or prs is None and NUMBERED.search(message.split("\n")[0])):
            commits = squashed_commits(repo, pr["number"], gh) if pr else None
        else:
            direct += 1
            continue
        files, code, lines = numstat(repo, parents[0], sha)
        merged.append({"files": files, "code": code, "lines": lines,
                       "hours": (when - min(t for t, _ in commits)).total_seconds() / 3600 if commits else None,
                       "fixes": sum(1 for s in [s for _, s in commits if s is not None][1:] if FIX.match(s)) if commits else None})
    return merged, direct, reviews


def scorecard(repo, since, until, rev=None, tz=None, gh=gh):
    try:
        commit = commit_of(repo, rev or "origin/HEAD")
    except ValueError:
        if rev:
            raise
        commit = commit_of(repo, "HEAD")
    prs = merged_prs(repo, since, until, gh)
    merged, direct, reviews = changes(repo, commit, midnight(since, tz), midnight(until + datetime.timedelta(days=1), tz), prs, gh)
    days = (until - since).days + 1
    hours = [c["hours"] for c in merged if c["hours"] is not None]
    fixes = [c["fixes"] for c in merged if c["fixes"] is not None]
    reached = [max([0, *(rung for rungs in passes for rung in rungs)]) for passes in reviews]
    return {
        "repo": str(Path(repo).resolve()), "rev": commit, "since": since.isoformat(), "until": until.isoformat(),
        "days": days, "merged": len(merged), "merged_per_day": round(len(merged) / days, 1), "direct_commits": direct,
        "first_commit_to_merge_hours": {**spread(hours), "unknown": len(merged) - len(hours)},
        "code_files_per_merge": spread([c["code"] for c in merged]),
        "all_files_per_merge": spread([c["files"] for c in merged]),
        "code_lines_per_merge": spread([c["lines"] for c in merged], 0),
        "fix_commits_after_first": {
            "mean": round(statistics.mean(fixes), 2) if fixes else None,
            "merges_with_3_or_more": sum(1 for n in fixes if n >= 3), "unknown": len(merged) - len(fixes)},
        "reviews": {"recorded": len(reviews), "pull_requests_read": prs is not None,
                    "first_pass_without_repair": sum(1 for passes in reviews if not passes[0]),
                    "passes": spread([len(passes) for passes in reviews]),
                    "highest_rung": {str(rung): reached.count(rung) for rung in range(5)}},
    }


def main(argv=None):
    runpy.run_path(str(Path(__file__).resolve().with_name("platform-support.py")))["configure_utf8"]()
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
        return self.git("rev-parse", "HEAD").strip()

    def merge(self, branch, subject, date, commits):
        self.git("checkout", "-q", "-b", branch)
        for subject_, date_, files in commits:
            self.commit(subject_, date_, files)
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", subject, branch, date=date)
        return self.git("rev-parse", "HEAD").strip()

    def github(self, prs):
        """gh over {merge commit: (number, body, commits)}."""
        def gh(repo, kind, action, *args):
            if action == "list":
                return [{"number": number, "body": body, "mergeCommit": {"oid": sha}} for sha, (number, body, _) in prs.items()]
            return {"commits": next([{"authoredDate": at, "messageHeadline": subject} for at, subject in commits]
                                    for number, _, commits in prs.values() if str(number) == args[0])}
        return gh

    def test_merges_squashes_and_direct_commits_in_the_window(self):
        """Prediction: two merges and two squashes in Dec 1-2 KST count (2 a day); a merge on Nov 30 and one on Dec 3 do
        not. Hours run from the earliest author date to the merge, code leaves out lockfiles, JSON, Markdown and images,
        and fix commits after the first are counted. A squash whose commits GitHub does not give is unknown, hours and
        fixes alike, and a direct commit that only names a pull request, `(#42)`, stays direct. Without gh both squashes
        and that commit count as merges with unknown hours and fixes, and no review record is read from GitHub."""
        self.merge("old", "Merge pull request #1 from o/old", "2026-11-30T23:59:00+09:00",
                   [("feat: old", "2026-11-30T20:00:00+09:00", {"old.py": "1\n"})])
        a = self.merge("a", "Merge pull request #2 from o/a", "2026-12-01T05:00:00+09:00",
                       [("feat: a", "2026-12-01T00:00:00+09:00", {"a.py": "1\n2\n", "package-lock.json": "{}\n"}),
                        ("fix: a1", "2026-12-01T01:00:00+09:00", {"a.py": "1\n3\n", "README.md": "x\n"}),
                        ("fix(a): a2", "2026-12-01T02:00:00+09:00", {"a.py": "4\n"}),
                        ("fix!: a3", "2026-12-01T03:00:00+09:00", {"b.ts": "5\n"}),
                        ("prefix fix: not one", "2026-12-01T04:00:00+09:00", {"c.rs": "6\n"})])
        self.merge("b", "Merge branch 'b'", "2026-12-02T12:00:00+09:00",
                   [("fix: b first", "2026-12-02T10:00:00+09:00", {"d.py": "7\n"})])
        nine = self.commit("feat: squashed (#9)", "2026-12-02T13:00:00+09:00", {"e.py": "8\n", "e.snap": "9\n", "e.JPEG": "", "e.webp": ""})
        ten = self.commit("feat: squashed, no commits given (#10)", "2026-12-02T14:00:00+09:00", {"f.py": "8\n"})
        self.commit("chore: direct, see (#42)\n\nReview 1: clean", "2026-12-02T15:00:00+09:00", {"g.py": "1\n"})
        self.merge("late", "Merge pull request #3 from o/late", "2026-12-03T00:00:00+09:00",
                   [("feat: late", "2026-12-02T23:00:00+09:00", {"h.py": "1\n"})])
        prs = {a: (2, "Text.\r\n\r\nReview 1: 1 CRITICAL, 2 HIGH (gate, rung 1; parser, rung 1; late, rejected); fixed\r\n  late: r\r\n"
                      "Review 2: 1 HIGH (gate, rung 2); fixed\r\nReview 3: clean\r\n", []),
               nine: (9, "Review 1: 1 HIGH (late, rejected); fixed\n  late: not reachable\nReview notes: none",
                      [("2026-12-01T16:00:00Z", "feat: s"), ("2026-12-01T18:00:00Z", "fix: s")]),
               ten: (10, "No record.", [])}
        days = datetime.date(2026, 12, 1), datetime.date(2026, 12, 2)
        card = scorecard(self.repo, *days, "main", self.TZ, self.github(prs))
        self.assertEqual((card["days"], card["merged"], card["merged_per_day"], card["direct_commits"]), (2, 4, 2.0, 1))
        # Hours: a 5, b 2, squash 9 12 (from 01:00 to 13:00), squash 10 unknown.
        self.assertEqual(card["first_commit_to_merge_hours"], {"median": 5.0, "p90": 10.6, "unknown": 1})
        # Code files: a has a.py, b.ts, c.rs (lockfile and README left out), b d.py, 9 e.py (snapshot and images left out), 10 f.py.
        self.assertEqual(card["code_files_per_merge"], {"median": 1.0, "p90": 2.4})
        self.assertEqual(card["all_files_per_merge"], {"median": 2.5, "p90": 4.7})
        self.assertEqual(card["code_lines_per_merge"], {"median": 1, "p90": 2})
        # Fixes after the first: a 3 ("prefix fix:" is not one), b 0 (its only commit is the first), 9 1, 10 unknown.
        self.assertEqual(card["fix_commits_after_first"], {"mean": 1.33, "merges_with_3_or_more": 1, "unknown": 1})
        # Records: a's three passes reached rung 2; 9's only finding was rejected; the direct commit's was clean.
        self.assertEqual(card["reviews"], {"recorded": 3, "pull_requests_read": True, "first_pass_without_repair": 2,
                                           "passes": {"median": 1, "p90": 2.6}, "highest_rung": {"0": 2, "1": 0, "2": 1, "3": 0, "4": 0}})
        card = scorecard(self.repo, *days, "main", self.TZ, lambda *_: None)
        self.assertEqual((card["merged"], card["direct_commits"], card["first_commit_to_merge_hours"]["unknown"],
                          card["fix_commits_after_first"]["unknown"], card["reviews"]["recorded"], card["reviews"]["pull_requests_read"]),
                         (5, 0, 3, 3, 1, False))

    def test_any_subject_and_any_file_name_is_one_record(self):
        """Prediction: subjects holding other line separators still read as one commit each, and a Markdown or JSON
        file with a Korean name, which Git quotes, is still left out of code. A UTC commit, whose ISO date Git
        ends in Z, reads on every Python."""
        self.merge("odd", "Merge pull request #4 from o/odd\u2028x", "2026-12-01T05:00:00+09:00",
                   [("feat: a\u0085b", "2026-11-30T15:00:00Z", {"메모.md": "1\n", "설정.json": "{}\n"}),
                    ("fix: c\u2028d", "2026-12-01T01:00:00+09:00", {"코드.py": "1\n2\n"})])
        card = scorecard(self.repo, datetime.date(2026, 12, 1), datetime.date(2026, 12, 1), "main", self.TZ, lambda *_: None)
        self.assertEqual((card["merged"], card["first_commit_to_merge_hours"]["median"]), (1, 5.0))
        self.assertEqual([card[key]["median"] for key in ("all_files_per_merge", "code_files_per_merge",
                                                          "code_lines_per_merge")], [3, 1, 2])
        self.assertEqual(card["fix_commits_after_first"], {"mean": 1, "merges_with_3_or_more": 0, "unknown": 0})

    def test_a_revision_names_one_commit_and_nothing_else(self):
        """Prediction: an option, a range or a path given as the revision is refused and writes nothing. Before:
        `--output=<file>` sent the history into that file."""
        victim = self.repo / "victim"
        victim.write_text("kept", encoding="utf-8")
        for rev in (f"--output={victim}", "--all", "main..main", "base.py", "HEAD -- base.py"):
            with self.subTest(rev=rev), self.assertRaises(ValueError):
                scorecard(self.repo, datetime.date(2026, 12, 1), datetime.date(2026, 12, 1), rev, self.TZ, lambda *_: None)
        self.assertEqual(victim.read_text(encoding="utf-8"), "kept")

    @unittest.skipUnless(hasattr(time, "tzset"), "the process timezone can be set on POSIX only")
    def test_each_day_starts_at_its_own_offset(self):
        """Prediction: in New York a July day starts at UTC-4 and a December day at UTC-5, whatever today's offset is."""
        from unittest import mock
        self.addCleanup(time.tzset)
        with mock.patch.dict(os.environ, TZ="EST5EDT,M3.2.0,M11.1.0"):
            time.tzset()
            self.assertEqual([midnight(datetime.date(2026, month, 1)).utcoffset() // datetime.timedelta(hours=1) for month in (7, 12)], [-4, -5])

    def test_the_command_prints_utf_8_whatever_the_console_takes(self):
        """Prediction: a repository whose path is Korean prints on a console that takes only ASCII."""
        repo = self.repo.rename(self.repo.with_name("저장소"))
        self.repo = repo
        result = subprocess.run([sys.executable, __file__, "--repo", str(repo), "--rev", "main"], capture_output=True,
                                env={**os.environ, "PYTHONIOENCODING": "ascii", "PYTHONUTF8": "0"})
        self.assertEqual((result.returncode, Path(json.loads(result.stdout.decode("utf-8"))["repo"]).name), (0, "저장소"), result.stderr)


if __name__ == "__main__":
    sys.exit(main())

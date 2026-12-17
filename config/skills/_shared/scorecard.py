#!/usr/bin/env python3
"""Four numbers about the pull requests merged into a repository's default branch, all read from GitHub with `gh`:
how many merge per day, hours from the first commit to the merge, files and lines per pull request, and `fix` commits
after the first one.

  scorecard.py [--repo DIR] [--since YYYY-MM-DD] [--until YYYY-MM-DD]
  scorecard.py --self-test

The window is whole local days, both ends included; the default is the seven days ending today. Work that reached the
branch without a pull request is not counted. Files and lines (added and deleted) are GitHub's totals for the pull
request. The first commit is the earliest by author date. A pull request with more than the 100 commits one query lists
is unknown in the two numbers that need every commit. Unless GitHub's answer is exactly this branch's merges in the
window, whole, there is no scorecard.
"""
from __future__ import annotations

import argparse
import datetime
import json
from pathlib import Path
import re
import runpy
import statistics
import subprocess
import sys
import time
import unittest
from unittest import mock
from urllib.parse import urlsplit

sys.dont_write_bytecode = True
FIX = re.compile(r"fix[(:!]")
SHAPE = (KeyError, TypeError, IndexError, AttributeError)
QUERY = """query($q: String!, $endCursor: String) {
  search(type: ISSUE, query: $q, first: 50, after: $endCursor) {
    issueCount
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest { number baseRefName mergedAt changedFiles additions deletions
      commits(first: 100) { totalCount nodes { commit { authoredDate messageHeadline } } } } }
  }
}"""


def gh(repo, *args, command=("gh",)):
    try:
        result = subprocess.run([*command, *args], cwd=repo, capture_output=True)
    except OSError as exc:
        raise ValueError(f"cannot run gh in {repo}: {exc}") from exc
    if result.returncode != 0:
        raise ValueError(f"gh {' '.join(args[:2])}: {result.stderr.decode('utf-8', 'replace').strip()}")
    return json.loads(result.stdout)


def moment(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def midnight(day):
    """The start of a local day, by the offset that day itself has."""
    return datetime.datetime.combine(day, datetime.time()).astimezone()


def admit(answer, base, start, end):
    """Each pull request merged into `base` in [start, end), as many as GitHub counts and each read whole, as
    (files, lines, hours or None, fixes or None); any other answer is an error, so no number comes from a partial list."""
    try:
        pages = [page["data"]["search"] for page in answer]
        if not pages:
            raise ValueError("GitHub gave no page of results")
        counts = {page["issueCount"] for page in pages}
        if len(counts) != 1 or pages[-1]["pageInfo"]["hasNextPage"]:
            raise ValueError("GitHub's pages of one search disagree; try again")
        prs = [pr for page in pages for pr in page["nodes"]]
        count, listed = counts.pop(), len({pr["number"] for pr in prs})
        if listed != len(prs) or listed != count:
            raise ValueError(f"GitHub listed {listed} different of {count} merged pull requests; "
                             "it lists 1,000 at most, so choose a shorter window, or try again")
        admitted = []
        for pr in prs:
            merged = moment(pr["mergedAt"])
            if pr["baseRefName"] != base or not start <= merged < end:
                raise ValueError(f"GitHub's search gave #{pr['number']}, merged into {pr['baseRefName']} at "
                                 f"{pr['mergedAt']}: not {base} in the window")
            commits = sorted(((moment(c["commit"]["authoredDate"]), str(c["commit"]["messageHeadline"]))
                              for c in pr["commits"]["nodes"]), key=lambda commit: commit[0])
            whole = commits and len(commits) == pr["commits"]["totalCount"]
            admitted.append((int(pr["changedFiles"]), int(pr["additions"]) + int(pr["deletions"]),
                             (merged - commits[0][0]).total_seconds() / 3600 if whole else None,
                             sum(bool(FIX.match(subject)) for _, subject in commits[1:]) if whole else None))
        return admitted
    except SHAPE as exc:
        raise ValueError(f"GitHub's answer lacks what the scorecard reads: {exc!r}") from exc


def spread(values):
    """Median and 90th percentile, linear between closest ranks."""
    if not values:
        return {"median": None, "p90": None}
    cuts = statistics.quantiles(values * 2 if len(values) == 1 else values, n=10, method="inclusive")
    return {"median": round(cuts[4], 1), "p90": round(cuts[8], 1)}


def scorecard(repo, since, until, gh=gh):
    about = gh(repo, "repo", "view", "--json", "nameWithOwner,url,defaultBranchRef")
    try:
        name, host, base = about["nameWithOwner"], urlsplit(about["url"]).hostname, (about["defaultBranchRef"] or {}).get("name")
    except SHAPE as exc:
        raise ValueError(f"gh repo view lacks what the scorecard reads: {exc!r}") from exc
    if not base:
        raise ValueError(f"{name} has no default branch")
    start, end = midnight(since), midnight(until + datetime.timedelta(days=1))
    search = f"repo:{name} is:pr is:merged base:{base} merged:{start.isoformat()}..{(end - datetime.timedelta(seconds=1)).isoformat()}"
    prs = admit(gh(repo, "api", "graphql", "--hostname", host, "--paginate", "--slurp", "-f", f"query={QUERY}", "-f", f"q={search}"),
                base, start, end)
    hours, fixes = [pr[2] for pr in prs if pr[2] is not None], [pr[3] for pr in prs if pr[3] is not None]
    days = (until - since).days + 1
    return {
        "repo": name, "base": base, "since": since.isoformat(), "until": until.isoformat(),
        "merged": {"total": len(prs), "per_day": round(len(prs) / days, 1)},
        "hours_first_commit_to_merge": {**spread(hours), "unknown": len(prs) - len(hours)},
        "size": {"files": spread([pr[0] for pr in prs]), "lines": spread([pr[1] for pr in prs])},
        "fix_commits_after_first": {**spread(fixes), "unknown": len(prs) - len(fixes)},
    }


def main(argv=None):
    runpy.run_path(str(Path(__file__).resolve().with_name("platform-support.py")))["configure_utf8"]()
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--repo", default=".")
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
        print(json.dumps(scorecard(args.repo, since, until), ensure_ascii=False, indent=2))
    except ValueError as exc:
        print(f"scorecard: {exc}", file=sys.stderr)
        return 1
    return 0



class ScorecardTests(unittest.TestCase):
    DAYS = datetime.date(2026, 12, 1), datetime.date(2026, 12, 2)
    ABOUT = {"nameWithOwner": "o/r", "url": "https://git.example/o/r", "defaultBranchRef": {"name": "trunk"}}

    def setUp(self):
        # Seoul's offset where the process can set one, so the asked window's text is known exactly.
        if hasattr(time, "tzset"):
            patch = mock.patch.dict("os.environ", TZ="KST-9")
            patch.start()
            self.addCleanup(lambda: (patch.stop(), time.tzset()))
            time.tzset()
        self.start, self.end = midnight(self.DAYS[0]), midnight(self.DAYS[1] + datetime.timedelta(days=1))

    def at(self, hours):
        return (self.start + datetime.timedelta(hours=hours)).isoformat()

    def pull(self, number, merged, commits, total=None, base="trunk", files=1, added=1, deleted=0):
        """A pull request merged `merged` hours into the window; commits are (hours, subject)."""
        return {"number": number, "baseRefName": base, "mergedAt": self.at(merged), "changedFiles": files,
                "additions": added, "deletions": deleted,
                "commits": {"totalCount": len(commits) if total is None else total,
                            "nodes": [{"commit": {"authoredDate": self.at(at), "messageHeadline": subject}} for at, subject in commits]}}

    def card(self, *pages, count=None, about=None, more=False):
        """The scorecard over these pages; the fake gh refuses any request but the exact two the scorecard must make."""
        count = sum(map(len, pages)) if count is None else count
        window = (f"{self.start.isoformat()}..{(self.end - datetime.timedelta(seconds=1)).isoformat()}"
                  if not hasattr(time, "tzset") else "2026-12-01T00:00:00+09:00..2026-12-02T23:59:59+09:00")

        def answer(repo, *args):
            if args[:2] == ("repo", "view"):
                self.assertEqual(args, ("repo", "view", "--json", "nameWithOwner,url,defaultBranchRef"))
                return self.ABOUT if about is None else about
            self.assertEqual(args, ("api", "graphql", "--hostname", "git.example", "--paginate", "--slurp", "-f", f"query={QUERY}",
                                    "-f", f"q=repo:o/r is:pr is:merged base:trunk merged:{window}"))
            return [{"data": {"search": {"issueCount": count[i] if isinstance(count, list) else count,
                                         "pageInfo": {"hasNextPage": more or i < len(pages) - 1, "endCursor": str(i)}, "nodes": list(page)}}}
                    for i, page in enumerate(pages)]
        return scorecard(".", *self.DAYS, answer)

    def test_the_query_reads_every_field_the_numbers_need_on_every_page(self):
        for part in ("$endCursor: String", "after: $endCursor", "issueCount", "hasNextPage endCursor", "number baseRefName mergedAt",
                     "changedFiles additions deletions", "commits(first: 100) { totalCount", "authoredDate messageHeadline"):
            self.assertIn(part, QUERY)

    def test_numbers(self):
        """Prediction per row: the first commit is the earliest by author date, wherever GitHub lists it; hours run from
        it and it is never a fix after itself; `fix:`, `fix(` and `fix!` are fixes and `prefix fix:` is not; a pull
        request is unknown unless its commits are all listed, 100 included; pages add up; both window ends count."""
        first = self.pull(1, 6, [(3, "fix: a"), (0, "feat: first"), (4, "fix(b): c"), (4.5, "fix!: d"), (5, "prefix fix: e")], files=4, added=10, deleted=2)
        hundred = self.pull(2, 47.99, [(0, "feat: first")] + [(1, f"fix: {n}") for n in range(99)], files=2, added=3, deleted=3)
        half = self.pull(3, 0, [(0, "feat: a")], total=2)
        over = self.pull(4, 30, [(1, "fix: a")] * 100, total=101)
        rows = [
            ("fix( after the earliest commit", [[first]], {"hours_first_commit_to_merge": {"median": 6.0, "p90": 6.0, "unknown": 0},
                                                         "fix_commits_after_first": {"median": 3.0, "p90": 3.0, "unknown": 0}}),
            ("one of two commits listed", [[half]], {"hours_first_commit_to_merge": {"median": None, "p90": None, "unknown": 1},
                                                    "size": {"files": {"median": 1.0, "p90": 1.0}, "lines": {"median": 1.0, "p90": 1.0}}}),
            ("exactly 100 commits", [[hundred]], {"fix_commits_after_first": {"median": 99.0, "p90": 99.0, "unknown": 0}}),
            ("known and unknown on two pages, from the window's first second", [[first, half], [hundred, over]], {
                "merged": {"total": 4, "per_day": 2.0},
                "hours_first_commit_to_merge": {"median": 27.0, "p90": 43.8, "unknown": 2},
                "size": {"files": {"median": 1.5, "p90": 3.4}, "lines": {"median": 3.5, "p90": 10.2}},
                "fix_commits_after_first": {"median": 51.0, "p90": 89.4, "unknown": 2}}),
            ("a lone fix commit is the first, not a fix after it", [[self.pull(5, 2, [(1, "fix: a")])]],
             {"fix_commits_after_first": {"median": 0.0, "p90": 0.0, "unknown": 0}}),
            ("a merge at 23:59:59 local on the last day", [[{**self.pull(6, 0, [(0, "feat: a")]),
                                                           "mergedAt": (self.end - datetime.timedelta(seconds=1)).isoformat()}]],
             {"merged": {"total": 1, "per_day": 0.5}}),
            ("no merges", [[]], {"merged": {"total": 0, "per_day": 0.0}, "size": {"files": {"median": None, "p90": None},
                                                                                "lines": {"median": None, "p90": None}}}),
        ]
        for name, pages, expected in rows:
            with self.subTest(name):
                card = self.card(*pages)
                self.assertEqual({key: card[key] for key in expected}, expected)

    def test_what_is_not_exactly_this_branch_and_window_is_an_error(self):
        """Prediction per row: no number is printed from a list that is cut short, repeats a pull request, holds one of
        another branch or outside the window, or that GitHub or gh did not give whole."""
        one, two = self.pull(1, 1, [(0, "a")]), self.pull(2, 1, [(0, "a")])
        missing = dict(one)
        del missing["baseRefName"]
        rows = [
            ("cut short", lambda: self.card([one], count=1200), "listed 1 different of 1200"),
            ("repeated across pages", lambda: self.card([one, two], [two], count=3), "listed 2 different of 3"),
            ("repeated, as many as counted", lambda: self.card([one, two], [two], count=2), "listed 2 different of 2"),
            ("counts differ between pages", lambda: self.card([one], [two], count=[2, 3]), "disagree"),
            ("the last page says more follow", lambda: self.card([one], more=True), "disagree"),
            ("another branch", lambda: self.card([self.pull(1, 1, [(0, "a")], base="trunk-2")]), "not trunk in the window"),
            ("a second before the window", lambda: self.card([self.pull(1, -1 / 3600, [(0, "a")])]), "not trunk in the window"),
            ("the window's end", lambda: self.card([self.pull(1, 48, [(0, "a")])]), "not trunk in the window"),
            ("no page", lambda: self.card(), "no page"),
            ("a field missing", lambda: self.card([missing]), "lacks what the scorecard reads: KeyError"),
            ("no default branch", lambda: self.card([], about={**self.ABOUT, "defaultBranchRef": None}), "o/r has no default branch"),
            ("gh fails", lambda: gh(".", "repo", "view", command=(sys.executable, "-c", "import sys; sys.stderr.write('not signed in'); sys.exit(4)")),
             "gh repo view: not signed in"),
            ("no gh", lambda: gh(".", "repo", "view", command=(str(Path(__file__).with_name("no-such-gh")),)), "cannot run gh"),
        ]
        for name, run, error in rows:
            with self.subTest(name), self.assertRaisesRegex(ValueError, error):
                run()


if __name__ == "__main__":
    sys.exit(main())

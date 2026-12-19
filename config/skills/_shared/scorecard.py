#!/usr/bin/env python3
"""Numbers about the pull requests merged into a repository's default branch, read from GitHub with `gh` and, for
what a commit changed, from the checkout with `git`: how many merge per day, hours from the first commit to the merge,
files and lines per pull request with the share over 2,000 lines, commits per pull request, `fix` commits after the
first one, how often a behavior-preserving commit (typed `refactor`, `style` or `perf`) had to edit existing tests and
which test files it edited, and test lines per production line added by `fix` commits.

  scorecard.py [--repo DIR] [--since YYYY-MM-DD] [--until YYYY-MM-DD]
  scorecard.py --self-test

The window is whole local days, both ends included; the default is the seven days ending today. Work that reached the
branch without a pull request is not counted. Files and lines (added and deleted) are GitHub's totals for the pull
request. The first commit is the earliest by author date. A commit's type is the conventional type its subject starts
with (`refactor(scope)!:` is refactor). A test file is a path in a test or fixture folder, or named like a test
(`*_test.go`, `*.test.ts`, `test_*.py`, `*_spec.rb`, Rust `tests.rs`, `FooTest.java`); a production line is a line of
other source code. A pull request with more than the 100 commits one query lists, or with a typed commit this checkout
lacks (fetch it to read it), is unknown in the numbers that need every commit. A number with no commit to count from
is "unknown", with why, never 0. Unless GitHub's answer is exactly this branch's merges in the window, whole, there is
no scorecard.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import hashlib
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
from unittest import mock
from urllib.parse import urlsplit

sys.dont_write_bytecode = True
TYPE = re.compile(r"([A-Za-z]+)(?:\([^()\r\n]*\))?!?:")
PRESERVING = frozenset({"refactor", "style", "perf"})
OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
TEST_DIRS = frozenset({"test", "tests", "__tests__", "spec", "e2e", "testdata", "fixtures", "__fixtures__", "__snapshots__",
                       "__mocks__"})
TEST_NAME = re.compile(r"test[_-].+|.+[._-]tests?\.[^.]+|.+[._]spec\.[^.]+|tests?\.rs|conftest\.py|.+\.snap")
TEST_CLASS = re.compile(r".*[a-z0-9](?:Test|Tests|Spec)\.[A-Za-z]+")
VENDORED = frozenset({"vendor", "third_party", "node_modules"})
CODE = frozenset("rs ts tsx mts cts js jsx mjs cjs py go java kt kts scala swift m mm c h cc cpp cxx hpp cs fs rb php lua "
                 "dart ex exs erl hs ml clj sh bash zsh ps1 sql vue svelte css scss sass less html".split())
SHAPE = (KeyError, TypeError, IndexError, AttributeError)
QUERY = """query($q: String!, $endCursor: String) {
  search(type: ISSUE, query: $q, first: 50, after: $endCursor) {
    issueCount
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest { number baseRefName mergedAt changedFiles additions deletions
      commits(first: 100) { totalCount nodes { commit { oid authoredDate messageHeadline } } } } }
  }
}"""
Pull = collections.namedtuple("Pull", "files lines commits hours fixes listed")


def commit_type(subject):
    """The conventional type a commit subject starts with, lowercased, else None."""
    match = TYPE.match(subject)
    return match.group(1).lower() if match else None


def path_kind(path):
    """A path's kind: "test" for a test or its data, "code" for other source code, else "other" (docs, configuration,
    data, vendored code)."""
    *folders, name = path.split("/")
    folders = {folder.lower() for folder in folders}
    if folders & VENDORED:
        return "other"
    if folders & TEST_DIRS or TEST_NAME.fullmatch(name.lower()) or TEST_CLASS.fullmatch(name):
        return "test"
    return "code" if "." in name.lstrip(".") and name.rsplit(".", 1)[1].lower() in CODE else "other"


def run(tool, repo, args, command, stdin=None):
    try:
        result = subprocess.run([*command, *args], cwd=repo, input=stdin, capture_output=True)
    except OSError as exc:
        raise ValueError(f"cannot run {tool} in {repo}: {exc}") from exc
    if result.returncode != 0:
        raise ValueError(f"{tool} {' '.join(args[:2])}: {result.stderr.decode('utf-8', 'replace').strip()}")
    return result.stdout


def gh(repo, *args, command=("gh",)):
    return json.loads(run("gh", repo, args, command))


def git(repo, *args, stdin, command=("git",)):
    return run("git", repo, args, command, stdin)


def changes(repo, oids, git=git):
    """Each commit's changed files as (path, lines added, lines deleted), by git in `repo` with renames followed and a
    binary file as no lines; a merge changed nothing of its own. A commit the checkout lacks, or whose parent it lacks
    (the oldest commit of a shallow clone), is not in the answer."""
    asked = sorted(set(oids))
    if not asked:
        return {}
    kinds = [line.split() for line in git(repo, "cat-file", "--batch-check", stdin="".join(f"{oid}\n" for oid in asked).encode()).splitlines()]
    if [kind[:1] for kind in kinds] != [[oid.encode()] for oid in asked]:
        raise ValueError("git cat-file gave an answer the scorecard cannot read")
    present = [kind[0].decode() for kind in kinds if kind[1:2] == [b"commit"]]
    if not present:
        return {}
    lineage = [line.split() for line in git(repo, "rev-list", "--no-walk=unsorted", "--parents", "--stdin",
                                             stdin="".join(f"{oid}\n" for oid in present).encode()).decode().splitlines()]
    if sorted(line[:1] for line in lineage) != [[oid] for oid in sorted(present)]:
        raise ValueError("git rev-list gave an answer the scorecard cannot read")
    found = {line[0]: [] for line in lineage if len(line) > 1}
    if not found:
        return found
    tokens = git(repo, "diff-tree", "--stdin", "-r", "-M", "-z", "--numstat",
                 stdin="".join(f"{oid}\n" for oid in found).encode()).decode("utf-8", "replace").split("\0")
    try:
        files, index = None, 0
        while index < len(tokens):
            token, index = tokens[index], index + 1
            if "\t" not in token:
                files = found[token] if token else files
                continue
            added, deleted, path = token.split("\t", 2)
            if not path:  # a rename: the old path, then the new
                path, index = tokens[index + 1], index + 2
            files.append((path, 0 if added == "-" else int(added), 0 if deleted == "-" else int(deleted)))
    except (*SHAPE, ValueError) as exc:
        raise ValueError(f"git diff-tree gave an answer the scorecard cannot read: {exc!r}") from exc
    return found


def moment(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def midnight(day):
    """The start of a local day, by the offset that day itself has."""
    return datetime.datetime.combine(day, datetime.time()).astimezone()


def admit(answer, base, start, end):
    """Each pull request merged into `base` in [start, end), as many as GitHub counts and each read whole, as a Pull
    whose hours, fixes and listed commits (oid, subject) are None unless every commit is listed; any other answer is
    an error, so no number comes from a partial list."""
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
            commits = sorted(((moment(c["commit"]["authoredDate"]), str(c["commit"]["messageHeadline"]), c["commit"]["oid"])
                              for c in pr["commits"]["nodes"]), key=lambda commit: commit[0])
            if not all(isinstance(oid, str) and OID.fullmatch(oid) for _, _, oid in commits):
                raise ValueError(f"GitHub gave #{pr['number']} a commit without a commit id")
            whole = commits and len(commits) == pr["commits"]["totalCount"]
            admitted.append(Pull(int(pr["changedFiles"]), int(pr["additions"]) + int(pr["deletions"]),
                                 int(pr["commits"]["totalCount"]),
                                 (merged - commits[0][0]).total_seconds() / 3600 if whole else None,
                                 sum(commit_type(subject) == "fix" for _, subject, _ in commits[1:]) if whole else None,
                                 tuple((oid, subject) for _, subject, oid in commits) if whole else None))
        return admitted
    except SHAPE as exc:
        raise ValueError(f"GitHub's answer lacks what the scorecard reads: {exc!r}") from exc


def spread(values):
    """Median and 90th percentile, linear between closest ranks."""
    if not values:
        return {"median": None, "p90": None}
    cuts = statistics.quantiles(values * 2 if len(values) == 1 else values, n=10, method="inclusive")
    return {"median": round(cuts[4], 1), "p90": round(cuts[8], 1)}


def share(name, part, whole, why, scale=100, digits=1):
    return {name: round(scale * part / whole, digits)} if whole else {name: "unknown", "why": why}


def typed(prs, types, found):
    """The commits typed one of `types` in every pull request whose such commits git read, each commit once, and how
    many pull requests are unknown."""
    commits, unknown = {}, 0
    for pr in prs:
        own = {oid: subject for oid, subject in pr.listed or () if commit_type(subject) in types}
        if pr.listed is None or not own.keys() <= found.keys():
            unknown += 1
        else:
            commits.update(own)
    return commits, unknown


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
    found = changes(repo, [oid for pr in prs for oid, subject in pr.listed or () if commit_type(subject) in PRESERVING | {"fix"}])
    preserving, preserving_unknown = typed(prs, PRESERVING, found)
    edited = collections.Counter()
    for oid in preserving:
        edited.update({path for path, _, deleted in found[oid] if deleted and path_kind(path) == "test"})
    editing = sum(any(deleted and path_kind(path) == "test" for path, _, deleted in found[oid]) for oid in preserving)
    fixes, fixes_unknown = typed(prs, {"fix"}, found)
    lines = collections.Counter()
    for oid in fixes:
        for path, added, _ in found[oid]:
            lines[path_kind(path)] += added
    hours, after_first = [pr.hours for pr in prs if pr.hours is not None], [pr.fixes for pr in prs if pr.fixes is not None]
    days = (until - since).days + 1
    return {
        "repo": name, "base": base, "since": since.isoformat(), "until": until.isoformat(),
        "merged": {"total": len(prs), "per_day": round(len(prs) / days, 1)},
        "hours_first_commit_to_merge": {**spread(hours), "unknown": len(prs) - len(hours)},
        "size": {"files": spread([pr.files for pr in prs]), "lines": spread([pr.lines for pr in prs]),
                 "over_2000_lines_percent": round(100 * sum(pr.lines > 2000 for pr in prs) / len(prs), 1) if prs else None},
        "commits_per_pull_request": {"mean": round(statistics.fmean(pr.commits for pr in prs), 1) if prs else None},
        "fix_commits_after_first": {**spread(after_first), "unknown": len(prs) - len(after_first)},
        "behavior_preserving_commits": {
            "total": len(preserving), "editing_existing_tests": editing,
            **share("percent", editing, len(preserving), "no commit is typed refactor, style or perf"),
            "unknown": preserving_unknown,
            "test_files": [{"path": path, "edits": edits} for path, edits in sorted(edited.items(), key=lambda kv: (-kv[1], kv[0]))]},
        "fix_commit_test_lines": {
            "fix_commits": len(fixes), "test_lines": lines["test"], "production_lines": lines["code"],
            **share("per_production_line", lines["test"], lines["code"],
                    "no fix commit added a production line" if fixes else "no commit is typed fix", scale=1, digits=2),
            "unknown": fixes_unknown},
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

    @classmethod
    def setUpClass(cls):
        """A checkout whose commits the git numbers read; the user's and the system's Git settings stay out."""
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.repo = Path(folder.name)
        cls.env = {"GIT_CONFIG_GLOBAL": str(cls.repo / "no-config"), "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "a",
                   "GIT_AUTHOR_EMAIL": "a@example", "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@example"}
        cls.git_in_fixture("init", "-q")
        commit = cls.commit
        cls.first = commit("feat: first", {"src/core.py": "a\nb\nc\n", "tests/test_core.py": "t1\nt2\nt3\n",
                                           "src/__tests__/view.test.tsx": "v1\nv2\n", "tests/fixtures/blob.bin": b"\x00\x01"})
        cls.split = commit("refactor(core): split", {"src/core.py": "a\nB\nc\n", "tests/test_core.py": "t1\nT2\nt3\n"})
        cls.word = commit("Refactor the parser", {"tests/test_core.py": "t1\nT2\nT3\n"})
        cls.revert = commit('Revert "refactor(core): split"', {"tests/test_core.py": "t1\nt2\nT3\n"})
        cls.move = commit("style: move", {"src/__tests__/view.test.tsx": None, "src/__tests__/panel.test.tsx": "v1\nv2\n"})
        cls.perf = commit("perf!: faster", {"src/core.py": "a\nB\nc\nd\n"})
        cls.add = commit("refactor: one more test", {"tests/test_new.py": "n\n"})
        cls.tidy = commit("style(tests): tidy", {"tests/test_core.py": "t1\nt2\nt3\n", "src/__tests__/panel.test.tsx": "v1\nV2\n"})
        cls.fix = commit("Fix(core): guard", {"src/core.py": "a\nB\nc\nd\ne\nf\n", "tests/test_core.py": "t1\nt2\nt3\nu1\nu2\nu3\nu4\n",
                                             "docs/메모 notes.md": "1\n2\n3\n4\n5\n"})
        cls.binary = commit("fix: data", {"tests/fixtures/blob.bin": b"\x00\x02\x03"})
        cls.tests_only = commit("fix: a test only", {"tests/test_new.py": "n\nm\n"})
        cls.empty = commit("refactor: nothing", {})
        cls.git_in_fixture("checkout", "-q", "-b", "side", cls.first)
        commit("feat: side", {"side.py": "s\n"})
        cls.git_in_fixture("checkout", "-q", "-")
        cls.git_in_fixture("merge", "-q", "--no-ff", "-m", "fix: merge side", "side")
        cls.merge = cls.git_in_fixture("rev-parse", "HEAD").strip()
        cls.git_in_fixture("clone", "-q", "--depth", "1", cls.repo.as_uri(), "shallow")

    @classmethod
    def git_in_fixture(cls, *args):
        return subprocess.run(["git", *args], cwd=cls.repo, env={**os.environ, **cls.env}, check=True,
                              capture_output=True, text=True).stdout

    @classmethod
    def commit(cls, subject, files):
        for path, content in files.items():
            target = cls.repo / path
            if content is None:
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content if isinstance(content, bytes) else content.encode())
        cls.git_in_fixture("add", "-A")
        cls.git_in_fixture("commit", "-q", "--allow-empty", "-m", subject)
        return cls.git_in_fixture("rev-parse", "HEAD").strip()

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
        """A pull request merged `merged` hours into the window; commits are (hours, subject) or (hours, subject, oid),
        and a commit without an oid gets one the fixture checkout lacks."""
        def oid(index, commit):
            return commit[2] if len(commit) > 2 else hashlib.sha1(f"{number}:{index}".encode()).hexdigest()
        return {"number": number, "baseRefName": base, "mergedAt": self.at(merged), "changedFiles": files,
                "additions": added, "deletions": deleted,
                "commits": {"totalCount": len(commits) if total is None else total,
                            "nodes": [{"commit": {"oid": oid(index, commit), "authoredDate": self.at(commit[0]), "messageHeadline": commit[1]}}
                                      for index, commit in enumerate(commits)]}}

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
        return scorecard(self.repo, *self.DAYS, answer)

    def test_the_query_reads_every_field_the_numbers_need_on_every_page(self):
        for part in ("$endCursor: String", "after: $endCursor", "issueCount", "hasNextPage endCursor", "number baseRefName mergedAt",
                     "changedFiles additions deletions", "commits(first: 100) { totalCount", "oid authoredDate messageHeadline"):
            self.assertIn(part, QUERY)

    def test_a_commit_type_is_read_from_the_subject_only(self):
        rows = [("refactor!: drop the cache", "refactor"), ("refactor(scope): move", "refactor"), ("Refactor: tidy", "refactor"),
                ("Refactor the parser", None), ("revert: refactor: x", "revert"), ('Revert "refactor: x"', None),
                ("fix: a", "fix"), ("fix(b): c", "fix"), ("fix!: d", "fix"), ("Fix(core)!: e", "fix"), ("prefix fix: e", None),
                ("fixup! fix: a", None), ("style(a)(b): two scopes", None), ("perf (x): spaced", None),
                ("Merge pull request #1 from o/refactor-x", None), ("", None)]
        for subject, expected in rows:
            with self.subTest(subject):
                self.assertEqual(commit_type(subject), expected)

    def test_a_test_file_is_classified_the_same_everywhere(self):
        rows = [("crates/core/tests/parse.rs", "test"), ("crates/core/src/server/session/tests.rs", "test"),
                ("crates/core/src/queue_tests.rs", "test"), ("src/lib/test.rs", "test"),
                ("apps/web/src/App.test.tsx", "test"), ("apps/web/src/view.test.ts", "test"), ("src/__tests__/a.ts", "test"),
                ("src/view.spec.ts", "test"), ("spec/models/user_spec.rb", "test"), ("e2e/login.ts", "test"), ("test/helpers.js", "test"),
                ("scripts/test_harness.py", "test"), ("scripts/test-harness-run.py", "test"), ("pkg/conftest.py", "test"),
                ("server/handler_test.go", "test"), ("src/test/java/a/UserServiceTest.java", "test"),
                ("Sources/AppTests/LoginTests.swift", "test"), ("src/__snapshots__/a.test.tsx.snap", "test"),
                ("scripts/fixtures/instructions/old.md", "test"), ("Tests/Data/x.json", "test"),
                ("crates/core/src/parse.rs", "code"), ("apps/web/src/App.tsx", "code"), ("scripts/latest.py", "code"),
                ("src/contest.ts", "code"), ("src/Manifest.swift", "code"), ("bin/devlyn.js", "code"), ("scripts/run.sh", "code"),
                ("docs/specs/queue.md", "other"), ("docs/api-spec.yaml", "other"), ("README.md", "other"),
                ("pnpm-lock.yaml", "other"), ("Cargo.toml", "other"), ("Makefile", "other"), (".gitignore", "other"),
                ("third_party/lib/tests/a.rs", "other"), ("vendor/x/y.go", "other")]
        for path, expected in rows:
            with self.subTest(path):
                self.assertEqual(path_kind(path), expected)

    def test_git_reads_what_each_commit_changed(self):
        """Prediction per row: an edit is its added and deleted lines, a move without edits is no lines at its new path,
        a binary file is no lines, a merge or an empty commit changed nothing, a commit the checkout lacks is absent,
        so is the oldest commit of a shallow clone, and a path keeps its spaces and its non-ASCII letters."""
        found = changes(self.repo, [self.split, self.move, self.binary, self.merge, self.empty, self.fix, "f" * 40, self.split])
        self.assertEqual({oid: sorted(files) for oid, files in found.items()}, {
            self.split: [("src/core.py", 1, 1), ("tests/test_core.py", 1, 1)],
            self.move: [("src/__tests__/panel.test.tsx", 0, 0)],
            self.binary: [("tests/fixtures/blob.bin", 0, 0)],
            self.merge: [], self.empty: [],
            self.fix: [("docs/메모 notes.md", 5, 0), ("src/core.py", 2, 0), ("tests/test_core.py", 4, 0)]})
        self.assertEqual(changes(self.repo, []), {})
        self.assertEqual(changes(self.repo / "shallow", [self.merge, self.fix]), {})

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
                                                    "size": {"files": {"median": 1.0, "p90": 1.0}, "lines": {"median": 1.0, "p90": 1.0},
                                                             "over_2000_lines_percent": 0.0},
                                                    "commits_per_pull_request": {"mean": 2.0}}),
            ("exactly 100 commits", [[hundred]], {"fix_commits_after_first": {"median": 99.0, "p90": 99.0, "unknown": 0}}),
            ("known and unknown on two pages, from the window's first second", [[first, half], [hundred, over]], {
                "merged": {"total": 4, "per_day": 2.0},
                "hours_first_commit_to_merge": {"median": 27.0, "p90": 43.8, "unknown": 2},
                "size": {"files": {"median": 1.5, "p90": 3.4}, "lines": {"median": 3.5, "p90": 10.2}, "over_2000_lines_percent": 0.0},
                "commits_per_pull_request": {"mean": 52.0},
                "fix_commits_after_first": {"median": 51.0, "p90": 89.4, "unknown": 2}}),
            ("a lone fix commit is the first, not a fix after it", [[self.pull(5, 2, [(1, "fix: a")])]],
             {"fix_commits_after_first": {"median": 0.0, "p90": 0.0, "unknown": 0}}),
            ("a merge at 23:59:59 local on the last day", [[{**self.pull(6, 0, [(0, "feat: a")]),
                                                           "mergedAt": (self.end - datetime.timedelta(seconds=1)).isoformat()}]],
             {"merged": {"total": 1, "per_day": 0.5}}),
            ("no merges", [[]], {"merged": {"total": 0, "per_day": 0.0}, "size": {"files": {"median": None, "p90": None},
                                                                                "lines": {"median": None, "p90": None},
                                                                                "over_2000_lines_percent": None},
                                 "commits_per_pull_request": {"mean": None}}),
        ]
        for name, pages, expected in rows:
            with self.subTest(name):
                card = self.card(*pages)
                self.assertEqual({key: card[key] for key in expected}, expected)

    def test_test_edits_and_fix_lines(self):
        """Prediction per row: a refactor, style or perf commit edits tests when it deletes lines of a test file, so a
        new test file and a move without edits do not; a subject without a type is not typed; a commit in two pull
        requests counts once; a fix's lines are its added lines by kind, a binary file none; a pull request is unknown
        in a number when its commits are not all listed or the checkout lacks one it needs, and no other; with nothing
        to count from, a number is unknown with why, never 0."""
        one = self.pull(1, 10, [(0, "feat: first", self.first), (1, "refactor(core): split", self.split),
                                (2, "Refactor the parser", self.word), (3, 'Revert "refactor(core): split"', self.revert),
                                (4, "style: move", self.move)])
        two = self.pull(2, 10, [(5, "perf!: faster", self.perf), (6, "refactor: one more test", self.add),
                                (7, "style(tests): tidy", self.tidy), (8, "Fix(core): guard", self.fix), (9, "fix: data", self.binary)])
        stacked = self.pull(3, 10, [(1, "refactor(core): split", self.split), (9.5, "refactor: nothing", self.empty)])
        over = self.pull(4, 10, [(1, "refactor: x")] * 100, total=101, added=2001)
        lacked = self.pull(5, 10, [(1, "refactor: gone")])
        untyped = self.pull(6, 10, [(2, "Refactor the parser", self.word), (3, 'Revert "refactor(core): split"', self.revert)])
        tests_only = self.pull(7, 10, [(1, "fix: a test only", self.tests_only)])
        rows = [
            ("every case at once", [one, two, stacked, over, lacked], {
                "size": {"files": {"median": 1.0, "p90": 1.0}, "lines": {"median": 1.0, "p90": 1201.0}, "over_2000_lines_percent": 20.0},
                "commits_per_pull_request": {"mean": 22.8},
                "behavior_preserving_commits": {"total": 6, "editing_existing_tests": 2, "percent": 33.3, "unknown": 2,
                                                "test_files": [{"path": "tests/test_core.py", "edits": 2},
                                                               {"path": "src/__tests__/panel.test.tsx", "edits": 1}]},
                "fix_commit_test_lines": {"fix_commits": 2, "test_lines": 4, "production_lines": 2, "per_production_line": 2.0,
                                          "unknown": 1}}),
            ("no conventional types", [untyped], {
                "behavior_preserving_commits": {"total": 0, "editing_existing_tests": 0, "percent": "unknown",
                                                "why": "no commit is typed refactor, style or perf", "unknown": 0, "test_files": []},
                "fix_commit_test_lines": {"fix_commits": 0, "test_lines": 0, "production_lines": 0, "per_production_line": "unknown",
                                          "why": "no commit is typed fix", "unknown": 0}}),
            ("a fix that adds only tests", [tests_only], {
                "fix_commit_test_lines": {"fix_commits": 1, "test_lines": 1, "production_lines": 0, "per_production_line": "unknown",
                                          "why": "no fix commit added a production line", "unknown": 0}}),
            ("every pull request unknown", [over], {
                "behavior_preserving_commits": {"total": 0, "editing_existing_tests": 0, "percent": "unknown",
                                                "why": "no commit is typed refactor, style or perf", "unknown": 1, "test_files": []}}),
        ]
        for name, pulls, expected in rows:
            with self.subTest(name):
                card = self.card(pulls)
                self.assertEqual({key: card[key] for key in expected}, expected)

    def test_what_is_not_exactly_this_branch_and_window_is_an_error(self):
        """Prediction per row: no number is printed from a list that is cut short, repeats a pull request, holds one of
        another branch or outside the window, or that GitHub, gh or git did not give whole."""
        one, two = self.pull(1, 1, [(0, "a")]), self.pull(2, 1, [(0, "a")])
        missing = dict(one)
        del missing["baseRefName"]
        unnamed = self.pull(1, 1, [(0, "refactor: a", "HEAD")])
        failing = (sys.executable, "-c", "import sys; sys.stderr.write('not a git repository'); sys.exit(128)")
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
            ("a commit named by something other than its id", lambda: self.card([unnamed]), "#1 a commit without a commit id"),
            ("no default branch", lambda: self.card([], about={**self.ABOUT, "defaultBranchRef": None}), "o/r has no default branch"),
            ("gh fails", lambda: gh(".", "repo", "view", command=(sys.executable, "-c", "import sys; sys.stderr.write('not signed in'); sys.exit(4)")),
             "gh repo view: not signed in"),
            ("no gh", lambda: gh(".", "repo", "view", command=(str(Path(__file__).with_name("no-such-gh")),)), "cannot run gh"),
            ("git fails", lambda: changes(".", ["f" * 40], lambda repo, *args, stdin: git(repo, *args, stdin=stdin, command=failing)),
             "git cat-file --batch-check: not a git repository"),
            ("no git", lambda: git(".", "cat-file", stdin=b"", command=(str(Path(__file__).with_name("no-such-git")),)), "cannot run git"),
            ("git answers for fewer commits", lambda: changes(".", ["f" * 40], lambda repo, *args, stdin: b""), "cat-file gave an answer"),
            ("git's changes unreadable", lambda: changes(".", ["f" * 40], lambda repo, *args, stdin: (
                {"cat-file": b"f" * 40 + b" commit 1\n", "rev-list": b"f" * 40 + b" " + b"e" * 40 + b"\n"}.get(args[0],
                                                                                              b"f" * 40 + b"\0x\t1\tpath\0"))),
             "diff-tree gave an answer"),
            ("git lists another commit's parents", lambda: changes(".", ["f" * 40], lambda repo, *args, stdin: (
                {"cat-file": b"f" * 40 + b" commit 1\n"}.get(args[0], b"e" * 40 + b"\n"))), "rev-list gave an answer"),
        ]
        for name, run, error in rows:
            with self.subTest(name), self.assertRaisesRegex(ValueError, error):
                run()


if __name__ == "__main__":
    sys.exit(main())

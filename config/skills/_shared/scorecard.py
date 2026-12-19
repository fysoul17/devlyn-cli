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
(`*_test.go`, `*.test.ts`, `*.test.native.tsx`, `test_*.py`, `*_spec.rb`, Rust `tests.rs`, `FooTest.java`); a
production line is a line of other source code. A commit edits an existing test when it changes or deletes lines of a
file that was a test before it; added lines alone are a new test. A test file keeps its identity through renames. A
pull request with more than the 100 commits one query lists, a commit listed twice or without a subject, or a typed
commit whose diff git cannot show (one this checkout lacks, a merge, the oldest commit of a shallow clone) is unknown
in the numbers that need every commit, and each such number says how many are unknown. A number with no commit to
count from is "unknown", with why, never 0. Unless GitHub's answer is exactly this branch's merges in the window,
whole, there is no scorecard.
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
TEST_NAME = re.compile(r"test[_-].+|.+\.(?:tests?|spec)\..+|.+[_-]tests?\.[^.]+|.+_spec\.[^.]+|tests?\.rs|conftest\.py|.+\.snap")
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
    """Each commit's changed files as (path before, path after, lines added, lines deleted), by git in `repo` with
    renames followed and a binary file as no lines; a path keeps its bytes (undecodable ones as surrogates). A commit is
    in the answer only when git showed its diff: one the checkout lacks, a merge (its own lines cannot be told from what
    it brings in) and the oldest commit of a shallow clone are not; a root commit is read whole."""
    def lines(ids):
        return "".join(f"{oid}\n" for oid in ids).encode()
    asked = sorted(set(oids))
    if not asked:
        return {}
    kinds = [line.split() for line in git(repo, "cat-file", "--batch-check", stdin=lines(asked)).splitlines()]
    if [kind[:1] for kind in kinds] != [[oid.encode()] for oid in asked]:
        raise ValueError("git cat-file gave an answer the scorecard cannot read")
    present = [kind[0].decode() for kind in kinds if kind[1:2] == [b"commit"]]
    if not present:
        return {}
    lineage = [line.split() for line in git(repo, "rev-list", "--no-walk=unsorted", "--parents", "--stdin",
                                             stdin=lines(present)).decode().splitlines()]
    if sorted(line[:1] for line in lineage) != [[oid] for oid in sorted(present)]:
        raise ValueError("git rev-list gave an answer the scorecard cannot read")
    shallow = set()
    if any(len(line) == 1 for line in lineage):
        boundary = Path(repo, git(repo, "rev-parse", "--git-path", "shallow", stdin=None).decode().strip())
        shallow = set(boundary.read_text().split()) if boundary.is_file() else set()
    readable = {line[0] for line in lineage if len(line) == 2 or (len(line) == 1 and line[0] not in shallow)}
    if not readable:
        return {}
    tokens = [token.decode("utf-8", "surrogateescape") for token in git(
        repo, "diff-tree", "--stdin", "--always", "--root", "-r", "-M", "-z", "--numstat", stdin=lines(sorted(readable))).split(b"\0")]
    found, files, index = {}, None, 0
    try:
        while index < len(tokens):
            token, index = tokens[index], index + 1
            if "\t" not in token:
                if token:
                    if token not in readable or token in found:
                        raise ValueError(f"a commit it was not asked for once: {token}")
                    files = found[token] = []
                continue
            added, deleted, before = token.split("\t", 2)
            after = before
            if not before:  # a rename: the old path, then the new
                before, after, index = tokens[index], tokens[index + 1], index + 2
            files.append((before, after, 0 if added == "-" else int(added), 0 if deleted == "-" else int(deleted)))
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
    whose hours, fixes and listed commits (author date, subject, oid) are None unless every commit is listed once, with
    its subject; any other answer is an error, so no number comes from a partial list."""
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
            commits = sorted(((moment(c["commit"]["authoredDate"]), c["commit"]["messageHeadline"], c["commit"]["oid"])
                              for c in pr["commits"]["nodes"]), key=lambda commit: commit[0])
            if not all(isinstance(oid, str) and OID.fullmatch(oid) for _, _, oid in commits):
                raise ValueError(f"GitHub gave #{pr['number']} a commit without a commit id")
            whole = (commits and len(commits) == pr["commits"]["totalCount"] == len({oid for _, _, oid in commits})
                     and all(isinstance(subject, str) for _, subject, _ in commits))
            admitted.append(Pull(int(pr["changedFiles"]), int(pr["additions"]) + int(pr["deletions"]),
                                 int(pr["commits"]["totalCount"]),
                                 (merged - commits[0][0]).total_seconds() / 3600 if whole else None,
                                 sum(commit_type(subject) == "fix" for _, subject, _ in commits[1:]) if whole else None,
                                 tuple(commits) if whole else None))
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


def untyped(kind, unknown, unshown):
    """Why a number has no typed commit to count from: git could not show the ones listed, the pull requests whose
    commits are not all listed may hold some, or none in the window is typed."""
    if unshown:
        return f"git could not show the commits typed {kind}"
    if unknown:
        return f"no listed commit is typed {kind}; some pull requests do not list all their commits"
    return f"no commit in the window is typed {kind}"


def shown(path):
    return path.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")


def typed(prs, types, found):
    """The commits typed one of `types` in every pull request whose such commits git showed, each commit once; how many
    pull requests are unknown; and whether a listed commit so typed is one git could not show."""
    commits, unknown, unshown = {}, 0, False
    for pr in prs:
        own = {oid: subject for _, subject, oid in pr.listed or () if commit_type(subject) in types}
        unread = not own.keys() <= found.keys()
        unshown = unshown or unread
        if pr.listed is None or unread:
            unknown += 1
        else:
            commits.update(own)
    return commits, unknown, unshown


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
    found = changes(repo, [oid for pr in prs for _, _, oid in pr.listed or ()])
    preserving, preserving_unknown, preserving_unshown = typed(prs, PRESERVING, found)
    fixes, fixes_unknown, fixes_unshown = typed(prs, {"fix"}, found)
    # A file is one through its renames, in the order the commits were written, and is shown by its latest name.
    identity, latest, edited, editing = {}, [], collections.Counter(), set()
    for _, oid in sorted({(when, oid) for pr in prs for when, _, oid in pr.listed or () if oid in found}):
        for before, after, _, deleted in found[oid]:
            key = identity.pop(before, None)
            if key is None:
                key = len(latest)
                latest.append(before)
            if oid in preserving and deleted and path_kind(before) == "test":
                edited[key] += 1
                editing.add(oid)
            identity[after], latest[key] = key, after
    lines = collections.Counter()
    for oid in fixes:
        for _, after, added, _ in found[oid]:
            lines[path_kind(after)] += added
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
            "total": len(preserving), "editing_existing_tests": len(editing),
            **share("percent", len(editing), len(preserving), untyped("refactor, style or perf", preserving_unknown, preserving_unshown)),
            "unknown": preserving_unknown,
            "test_files": [{"path": path, "edits": edits} for path, edits in
                           sorted(((shown(latest[key]), edits) for key, edits in edited.items()), key=lambda row: (-row[1], row[0]))]},
        "fix_commit_test_lines": {
            "fix_commits": len(fixes), "test_lines": lines["test"], "production_lines": lines["code"],
            **share("per_production_line", lines["test"], lines["code"],
                    "no readable fix commit added a production line" if fixes else untyped("fix", fixes_unknown, fixes_unshown), scale=1, digits=2),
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


def isolated_git(home):
    """Patches the environment so git sees no repository, index, object store, settings or identity of the caller's:
    every GIT_* variable goes, and the home folder, the settings folder and the global settings lie under `home`."""
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith("GIT_")}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), GIT_CONFIG_GLOBAL=str(home / "no-config"),
               GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="a", GIT_AUTHOR_EMAIL="a@example", GIT_COMMITTER_NAME="a",
               GIT_COMMITTER_EMAIL="a@example")
    return mock.patch.dict(os.environ, env, clear=True)


def same(path, added, deleted):
    return path, path, added, deleted


class ScorecardTests(unittest.TestCase):
    DAYS = datetime.date(2026, 12, 1), datetime.date(2026, 12, 2)
    ABOUT = {"nameWithOwner": "o/r", "url": "https://git.example/o/r", "defaultBranchRef": {"name": "trunk"}}
    FIXTURE = [  # name, subject, files written over the commit before (None deletes one)
        ("first", "feat: first", {"src/core.py": "a\nb\nc\n", "tests/test_core.py": "t1\nt2\nt3\n", "src/__tests__/view.test.tsx": "v1\nv2\n",
                                  "tests/fixtures/blob.bin": b"\x00\x01", "tests/test_move.py": "m1\nm2\nm3\nm4\nm5\nm6\n",
                                  "src/shared.py": "s1\ns2\ns3\ns4\ns5\ns6\n"}),
        ("split", "refactor(core): split", {"src/core.py": "a\nB\nc\n", "tests/test_core.py": "t1\nT2\nt3\n"}),
        ("word", "Refactor the parser", {"tests/test_core.py": "t1\nT2\nT3\n"}),
        ("revert", 'Revert "refactor(core): split"', {"tests/test_core.py": "t1\nt2\nT3\n"}),
        ("move", "style: move", {"src/__tests__/view.test.tsx": None, "src/__tests__/panel.test.tsx": "v1\nv2\n"}),
        ("perf", "perf!: faster", {"src/core.py": "a\nB\nc\nd\n"}),
        ("add", "refactor: one more test", {"tests/test_new.py": "n\n"}),
        ("tidy", "style(tests): tidy", {"tests/test_core.py": "t1\nt2\nt3\n", "src/__tests__/panel.test.tsx": "v1\nV2\n"}),
        ("fix", "Fix(core): guard", {"src/core.py": "a\nB\nc\nd\ne\nf\n", "tests/test_core.py": "t1\nt2\nt3\nu1\nu2\nu3\nu4\n",
                                     "docs/메모 notes.md": "1\n2\n3\n4\n5\n"}),
        ("binary", "fix: data", {"tests/fixtures/blob.bin": b"\x00\x02\x03"}),
        ("tests_only", "fix: a test only", {"tests/test_new.py": "n\nm\n"}),
        ("native", "fix: a native button", {"src/Button.tsx": "b\n", "src/Button.test.native.tsx": "1\n2\n3\n4\n"}),
        ("empty", "refactor: nothing", {}),
        ("insert", "refactor: one more assertion", {"tests/test_core.py": "t1\nt2\nt3\nu1\nu2\nu3\nu4\nu5\n"}),
        ("out", "refactor: a test becomes a helper", {"tests/test_move.py": None, "src/move_helpers.py": "m1\nm2\nM3\nm4\nm5\nm6\n"}),
        ("into", "refactor: a helper moves into tests", {"src/shared.py": None, "tests/shared.py": "s1\ns2\nS3\ns4\ns5\ns6\n"}),
        ("rename", "chore: rename the core test", {"tests/test_core.py": None, "tests/test_main.py": "t1\nt2\nt3\nu1\nu2\nu3\nu4\nu5\n"}),
        ("again", "refactor: the renamed test", {"tests/test_main.py": "t1\nt2\nt3\nu1\nu2\nu3\nu4\nU5\n"}),
        ("reuse", "feat: a new core test", {"tests/test_core.py": "r1\nr2\n"}),
        ("reedit", "refactor: the new core test", {"tests/test_core.py": "r1\nR2\n"}),
    ]

    @classmethod
    def setUpClass(cls):
        """A checkout whose commits the git numbers read. Every git this self-test runs, the scorecard's own included,
        runs under isolated_git, so the caller's repository and settings stay out of it."""
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        patch = isolated_git(Path(folder.name))
        patch.start()
        cls.addClassCleanup(patch.stop)
        cls.repo = Path(folder.name, "repo")
        cls.made = cls.build(cls.repo)

    @classmethod
    def build(cls, root):
        """The fixture in `root`, as name -> (oid, subject, order made): the commits above, a side branch merged by a
        typed merge, two commits whose paths are not UTF-8 (written straight into git's objects, which any byte names
        may hold), and a one-commit shallow clone of the side branch in root/shallow."""
        def git(*args, stdin=None, cwd=root):
            return subprocess.run(["git", *args], cwd=cwd, input=stdin, check=True, capture_output=True).stdout.decode().strip()

        made = {}

        def commit(name, subject, files):
            for path, content in files.items():
                target = root / path
                if content is None:
                    target.unlink()
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(content if isinstance(content, bytes) else content.encode())
            git("add", "-A")
            git("commit", "-q", "--allow-empty", "-m", subject)
            made[name] = git("rev-parse", "HEAD"), subject, len(made)

        def tree(text):
            blob = git("hash-object", "-w", "--stdin", stdin=text).encode()
            folder = git("mktree", "-z", stdin=b"".join(b"100644 blob %s\t%s\0" % (blob, name) for name in (b"\xfe.py", b"\xff.py")))
            return git("mktree", stdin=f"040000 tree {folder}\ttests\n".encode())

        root.mkdir()
        git("init", "-q")
        for row in cls.FIXTURE:
            commit(*row)
        git("checkout", "-q", "-b", "side", made["first"][0])
        commit("side", "feat: side", {"side.py": "s\n"})
        git("checkout", "-q", "-")
        git("merge", "-q", "--no-ff", "-m", "fix: merge side", "side")
        made["merge"] = git("rev-parse", "HEAD"), "fix: merge side", len(made)
        made["bytes_base"] = git("commit-tree", tree(b"a\nb\n"), "-m", "feat: bytes"), "feat: bytes", len(made)
        made["bytes_edit"] = (git("commit-tree", tree(b"a\nB\n"), "-p", made["bytes_base"][0], "-m", "refactor: bytes"),
                              "refactor: bytes", len(made))
        git("clone", "-q", "--depth", "1", "--branch", "side", root.as_uri(), "shallow")
        return made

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

    def oid(self, name):
        return self.made[name][0]

    def listed(self, *names):
        """Fixture commits as a pull request lists them, a quarter hour apart in the order they were made."""
        return [(self.made[name][2] / 4, self.made[name][1], self.made[name][0]) for name in names]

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

    def test_git_in_the_self_test_never_reaches_the_callers_repository(self):
        """Prediction: with every variable that points git at a repository, work tree, index, object store or settings
        naming another repository, building and reading the fixture leaves that repository byte for byte as it was."""
        with tempfile.TemporaryDirectory() as folder:
            sentinel, dot = Path(folder, "sentinel"), Path(folder, "sentinel", ".git")
            sentinel.mkdir()
            (sentinel / "a.txt").write_text("a\n")
            for args in (("init", "-q"), ("add", "-A"), ("commit", "-q", "-m", "sentinel")):
                subprocess.run(["git", *args], cwd=sentinel, check=True, capture_output=True)

            def snapshot():
                return {path.relative_to(sentinel): path.read_bytes() if path.is_file() else None for path in sentinel.rglob("*")}
            before = snapshot()
            caller = {"GIT_DIR": str(dot), "GIT_WORK_TREE": str(sentinel), "GIT_INDEX_FILE": str(dot / "index"),
                      "GIT_OBJECT_DIRECTORY": str(dot / "objects"), "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(dot / "objects"),
                      "GIT_COMMON_DIR": str(dot), "GIT_CONFIG": str(dot / "config"), "GIT_CONFIG_GLOBAL": str(dot / "config"),
                      "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "caller",
                      "GIT_CEILING_DIRECTORIES": folder, "HOME": str(sentinel), "XDG_CONFIG_HOME": str(sentinel)}
            try:
                with mock.patch.dict(os.environ, caller), isolated_git(Path(folder)):
                    made = self.build(Path(folder, "repo"))
                    found = changes(Path(folder, "repo"), [made["split"][0]])
            finally:
                self.assertEqual(snapshot(), before, "the caller's repository changed")
            self.assertEqual(found, {made["split"][0]: [same("src/core.py", 1, 1), same("tests/test_core.py", 1, 1)]})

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
                ("src/Button.test.native.tsx", "test"), ("src/card.spec.browser.js", "test"), ("src/api.e2e.test.ts", "test"),
                ("src/form.test.web.jsx", "test"), ("lib/parser.tests.mjs", "test"), ("src/test-utils.tsx", "test"),
                ("src/view.spec.ts", "test"), ("spec/models/user_spec.rb", "test"), ("e2e/login.ts", "test"), ("test/helpers.js", "test"),
                ("scripts/test_harness.py", "test"), ("scripts/test-harness-run.py", "test"), ("pkg/conftest.py", "test"),
                ("server/handler_test.go", "test"), ("src/test/java/a/UserServiceTest.java", "test"),
                ("Sources/AppTests/LoginTests.swift", "test"), ("src/__snapshots__/a.test.tsx.snap", "test"),
                ("scripts/fixtures/instructions/old.md", "test"), ("Tests/Data/x.json", "test"),
                ("crates/core/src/parse.rs", "code"), ("apps/web/src/App.tsx", "code"), ("scripts/latest.py", "code"),
                ("src/contest.ts", "code"), ("src/Manifest.swift", "code"), ("bin/devlyn.js", "code"), ("scripts/run.sh", "code"),
                ("src/Button.native.tsx", "code"), ("src/protest.native.tsx", "code"), ("src/testing.web.ts", "code"),
                ("src/latest.native.js", "code"), ("src/types.d.ts", "code"),
                ("docs/specs/queue.md", "other"), ("docs/api-spec.yaml", "other"), ("README.md", "other"),
                ("pnpm-lock.yaml", "other"), ("Cargo.toml", "other"), ("Makefile", "other"), (".gitignore", "other"),
                ("third_party/lib/tests/a.rs", "other"), ("vendor/x/y.go", "other")]
        for path, expected in rows:
            with self.subTest(path):
                self.assertEqual(path_kind(path), expected)

    def test_git_reads_what_each_commit_changed(self):
        """Prediction per row: an edit is its added and deleted lines under the path before and after it, a move is its
        old and new path, a binary file is no lines, a root commit is read whole, an empty commit changed nothing, a
        path keeps its spaces, letters and bytes; a merge, a commit the checkout lacks, the oldest commit of a shallow
        clone and a commit git names without its diff are absent."""
        found = changes(self.repo, [self.oid(name) for name in ("first", "split", "move", "binary", "merge", "empty", "fix",
                                                                  "out", "bytes_edit", "split")] + ["f" * 40])
        self.assertEqual({oid: sorted(files) for oid, files in found.items()}, {
            self.oid("first"): [same("src/__tests__/view.test.tsx", 2, 0), same("src/core.py", 3, 0), same("src/shared.py", 6, 0),
                                same("tests/fixtures/blob.bin", 0, 0), same("tests/test_core.py", 3, 0), same("tests/test_move.py", 6, 0)],
            self.oid("split"): [same("src/core.py", 1, 1), same("tests/test_core.py", 1, 1)],
            self.oid("move"): [("src/__tests__/view.test.tsx", "src/__tests__/panel.test.tsx", 0, 0)],
            self.oid("binary"): [same("tests/fixtures/blob.bin", 0, 0)],
            self.oid("empty"): [],
            self.oid("fix"): [same("docs/메모 notes.md", 5, 0), same("src/core.py", 2, 0), same("tests/test_core.py", 4, 0)],
            self.oid("out"): [("tests/test_move.py", "src/move_helpers.py", 1, 1)],
            self.oid("bytes_edit"): [same("tests/\udcfe.py", 1, 1), same("tests/\udcff.py", 1, 1)]})
        self.assertEqual(changes(self.repo, []), {})
        self.assertEqual(changes(self.repo / "shallow", [self.oid("side"), self.oid("fix")]), {})
        unsaid = {"cat-file": b"f" * 40 + b" commit 1\n", "rev-list": b"f" * 40 + b" " + b"e" * 40 + b"\n", "diff-tree": b""}
        self.assertEqual(changes(".", ["f" * 40], lambda repo, *args, stdin: unsaid[args[0]]), {})

    def test_numbers(self):
        """Prediction per row: the first commit is the earliest by author date, wherever GitHub lists it; hours run from
        it and it is never a fix after itself; `fix:`, `fix(` and `fix!` are fixes and `prefix fix:` is not; a pull
        request is unknown unless its commits are all listed, each once and with a subject, 100 included; pages add up;
        both window ends count."""
        first = self.pull(1, 6, [(3, "fix: a"), (0, "feat: first"), (4, "fix(b): c"), (4.5, "fix!: d"), (5, "prefix fix: e")], files=4, added=10, deleted=2)
        hundred = self.pull(2, 47.99, [(0, "feat: first")] + [(1, f"fix: {n}") for n in range(99)], files=2, added=3, deleted=3)
        half = self.pull(3, 0, [(0, "feat: a")], total=2)
        over = self.pull(4, 30, [(1, "fix: a")] * 100, total=101)
        unknown = {"hours_first_commit_to_merge": {"median": None, "p90": None, "unknown": 1},
                   "fix_commits_after_first": {"median": None, "p90": None, "unknown": 1}}
        rows = [
            ("fix( after the earliest commit", [[first]], {"hours_first_commit_to_merge": {"median": 6.0, "p90": 6.0, "unknown": 0},
                                                         "fix_commits_after_first": {"median": 3.0, "p90": 3.0, "unknown": 0}}),
            ("one of two commits listed", [[half]], {"hours_first_commit_to_merge": {"median": None, "p90": None, "unknown": 1},
                                                    "size": {"files": {"median": 1.0, "p90": 1.0}, "lines": {"median": 1.0, "p90": 1.0},
                                                             "over_2000_lines_percent": 0.0},
                                                    "commits_per_pull_request": {"mean": 2.0}}),
            ("one commit listed twice for two", [[self.pull(7, 2, [(0, "feat: a", "a" * 40), (1, "fix: b", "b" * 40), (1, "fix: b", "b" * 40)])]],
             unknown),
            ("a commit without a subject", [[self.pull(8, 2, [(0, "feat: a"), (1, None)])]], unknown),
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
        """Prediction per row: a refactor, style or perf commit edits tests when it deletes or changes lines of a file
        that was a test before it, so a new test, an added assertion, a move without edits and a production file moved
        into a test folder do not, and a test moved out with edits does; a test file is one entry through its renames,
        under its latest name, and a new file at a name one left is another; two paths that are not UTF-8 stay two; a
        subject without a type is not typed; a commit in two pull requests counts once; a fix's lines are its added
        lines by kind, a binary file none; a pull request is unknown in a number when its commits are not all listed
        once or git cannot show one it needs (a merge, one the checkout lacks), and no other; a number with nothing
        to count from is unknown, never 0, with why: git could not show the typed commits, the pull requests with
        unlisted commits may hold some, none is typed, or no fix added a production line."""
        one = self.pull(1, 10, self.listed("first", "split", "word", "revert", "move"))
        two = self.pull(2, 10, self.listed("perf", "add", "tidy", "fix", "binary"))
        stacked = self.pull(3, 10, self.listed("split", "empty"))
        over = self.pull(4, 10, [(1, "refactor: x")] * 100, total=101, added=2001)
        lacked = self.pull(5, 10, [(1, "refactor: gone")])
        untyped = self.pull(6, 10, self.listed("word", "revert"))
        tests_only = self.pull(7, 10, self.listed("tests_only"))
        renames = self.pull(8, 10, self.listed("insert", "out", "into", "rename", "again", "reuse", "reedit"))
        raw = self.pull(9, 10, self.listed("bytes_base", "bytes_edit"))
        native = self.pull(10, 10, self.listed("native"))
        merge = self.pull(11, 10, self.listed("merge"))
        lacked_fix = self.pull(12, 10, [(1, "fix: gone")])
        twice = self.pull(13, 10, self.listed("fix", "fix"))
        none = {"fix_commits": 0, "test_lines": 0, "production_lines": 0, "per_production_line": "unknown"}
        unshown_fix = {**none, "why": "git could not show the commits typed fix", "unknown": 1}
        rows = [
            ("every case at once", [one, two, stacked, over, lacked], {
                "size": {"files": {"median": 1.0, "p90": 1.0}, "lines": {"median": 1.0, "p90": 1201.0}, "over_2000_lines_percent": 20.0},
                "commits_per_pull_request": {"mean": 22.8},
                "behavior_preserving_commits": {"total": 6, "editing_existing_tests": 2, "percent": 33.3, "unknown": 2,
                                                "test_files": [{"path": "tests/test_core.py", "edits": 2},
                                                               {"path": "src/__tests__/panel.test.tsx", "edits": 1}]},
                "fix_commit_test_lines": {"fix_commits": 2, "test_lines": 4, "production_lines": 2, "per_production_line": 2.0,
                                          "unknown": 1}}),
            ("edits read by the file before them, through renames, by their bytes", [one, two, renames, raw], {
                "behavior_preserving_commits": {"total": 11, "editing_existing_tests": 6, "percent": 54.5, "unknown": 0,
                                                "test_files": [{"path": "tests/test_main.py", "edits": 3},
                                                               {"path": "src/__tests__/panel.test.tsx", "edits": 1},
                                                               {"path": "src/move_helpers.py", "edits": 1},
                                                               {"path": "tests/\\xfe.py", "edits": 1},
                                                               {"path": "tests/\\xff.py", "edits": 1},
                                                               {"path": "tests/test_core.py", "edits": 1}]}}),
            ("a test named with two suffixes", [native], {
                "fix_commit_test_lines": {"fix_commits": 1, "test_lines": 4, "production_lines": 1, "per_production_line": 4.0,
                                          "unknown": 0}}),
            ("a typed merge", [merge], {"fix_commit_test_lines": unshown_fix}),
            ("a fix the checkout lacks", [lacked_fix], {"fix_commit_test_lines": unshown_fix}),
            ("a fix the checkout lacks beside one it has", [lacked_fix, two], {
                "fix_commit_test_lines": {"fix_commits": 2, "test_lines": 4, "production_lines": 2, "per_production_line": 2.0,
                                          "unknown": 1}}),
            ("a refactor the checkout lacks", [lacked], {
                "behavior_preserving_commits": {"total": 0, "editing_existing_tests": 0, "percent": "unknown",
                                                "why": "git could not show the commits typed refactor, style or perf", "unknown": 1,
                                                "test_files": []}}),
            ("one fix listed twice", [twice], {
                "fix_commit_test_lines": {**none, "why": "no listed commit is typed fix; some pull requests do not list all their commits",
                                          "unknown": 1}}),
            ("every pull request lists only some commits", [over], {
                "behavior_preserving_commits": {"total": 0, "editing_existing_tests": 0, "percent": "unknown",
                                                "why": "no listed commit is typed refactor, style or perf; some pull requests do not "
                                                       "list all their commits", "unknown": 1, "test_files": []}}),
            ("no conventional types", [untyped], {
                "behavior_preserving_commits": {"total": 0, "editing_existing_tests": 0, "percent": "unknown",
                                                "why": "no commit in the window is typed refactor, style or perf", "unknown": 0,
                                                "test_files": []},
                "fix_commit_test_lines": {**none, "why": "no commit in the window is typed fix", "unknown": 0}}),
            ("a fix that adds only tests", [tests_only], {
                "fix_commit_test_lines": {"fix_commits": 1, "test_lines": 1, "production_lines": 0, "per_production_line": "unknown",
                                          "why": "no readable fix commit added a production line", "unknown": 0}}),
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
            ("git shows a commit it was not asked for", lambda: changes(".", ["f" * 40], lambda repo, *args, stdin: (
                {"cat-file": b"f" * 40 + b" commit 1\n", "rev-list": b"f" * 40 + b" " + b"e" * 40 + b"\n"}.get(args[0], b"e" * 40 + b"\0"))),
             "diff-tree gave an answer"),
        ]
        for name, run, error in rows:
            with self.subTest(name), self.assertRaisesRegex(ValueError, error):
                run()


if __name__ == "__main__":
    sys.exit(main())

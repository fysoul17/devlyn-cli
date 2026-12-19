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
request. The first commit is the earliest by author date; a pull request with more than the 100 commits one query
lists, or one listed twice or without a subject, has no first commit or later fixes. A commit's type is the
conventional type its subject starts with (`refactor(scope)!:` is refactor). A test file is a path in a test or
fixture folder, or named like a test (`*_test.go`, `*.test.ts`, `*.test.native.tsx`, `test_*.py`, `*_spec.rb`, Rust
`tests.rs`, `FooTest.java`); a production line is a line of other source code.

A commit edits an existing test when it changes or deletes lines of a file that was a test before the commit; added
lines alone are a new test. Test files are listed by the path they had before the edit, so a test renamed in the
window appears under each name it was edited under; a byte that is not UTF-8 prints as \\xNN and a backslash as \\\\.

Each number read from git stands beside plain counts: `listed`, the typed commits in pull requests whose commits
GitHub listed whole; `counted`, those in pull requests whose typed commits git all showed, which the number is
computed from; `unlisted_pull_requests`, pull requests not listed whole (more than 100 commits, or one listed twice or
without a subject); and `unread_pull_requests`, pull requests with a typed commit git did not show: one this checkout
lacks, a merge (its own lines cannot be told from what it brings in), a parentless commit of a shallow checkout, or
any commit read while git printed a warning, such as skipped rename detection. A number with nothing to count from is
null. Unless GitHub's answer is exactly this branch's merges in the window, whole, there is no scorecard.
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
Typed = collections.namedtuple("Typed", "listed counted unlisted unread")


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
    """What the command printed, out and err, when it succeeds."""
    try:
        result = subprocess.run([*command, *args], cwd=repo, input=stdin, capture_output=True)
    except OSError as exc:
        raise ValueError(f"cannot run {tool} in {repo}: {exc}") from exc
    if result.returncode != 0:
        raise ValueError(f"{tool} {' '.join(args[:2])}: {result.stderr.decode('utf-8', 'replace').strip()}")
    return result.stdout, result.stderr


def gh(repo, *args, command=("gh",)):
    return json.loads(run("gh", repo, args, command)[0])


def git(repo, *args, stdin, command=("git",)):
    return run("git", repo, args, command, stdin)


def changes(repo, oids, git=git):
    """Each commit's changed files as (path before, path after, lines added, lines deleted), by git in `repo` with every
    rename followed and a binary file as no lines; a path keeps its bytes (undecodable ones as surrogates). A commit is
    in the answer only when git showed its diff: not one the checkout lacks, a merge, or a parentless commit of a
    shallow checkout (its parents may be cut off), and none at all when git warns while reading them."""
    def lines(ids):
        return "".join(f"{oid}\n" for oid in ids).encode()
    asked = sorted(set(oids))
    if not asked:
        return {}
    kinds = [line.split() for line in git(repo, "cat-file", "--batch-check", stdin=lines(asked))[0].splitlines()]
    if [kind[:1] for kind in kinds] != [[oid.encode()] for oid in asked]:
        raise ValueError("git cat-file gave an answer the scorecard cannot read")
    present = [kind[0].decode() for kind in kinds if kind[1:2] == [b"commit"]]
    if not present:
        return {}
    lineage = [line.split() for line in git(repo, "rev-list", "--no-walk=unsorted", "--parents", "--stdin",
                                             stdin=lines(present))[0].decode().splitlines()]
    if sorted(line[:1] for line in lineage) != [[oid] for oid in sorted(present)]:
        raise ValueError("git rev-list gave an answer the scorecard cannot read")
    real_roots = any(len(line) == 1 for line in lineage) and git(
        repo, "rev-parse", "--is-shallow-repository", stdin=None)[0].strip() == b"false"
    readable = {line[0] for line in lineage if len(line) == 2 or (len(line) == 1 and real_roots)}
    if not readable:
        return {}
    out, warned = git(repo, "diff-tree", "--stdin", "--always", "--root", "-r", "-M", "-l0", "-z", "--numstat",
                      stdin=lines(sorted(readable)))
    if warned.strip():
        return {}
    tokens = [token.decode("utf-8", "surrogateescape") for token in out.split(b"\0")]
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
    whose hours, fixes and listed commits (oid, subject) are None unless every commit is listed once, with its
    subject; any other answer is an error, so no number comes from a partial list."""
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


def ratio(part, whole, scale=100, digits=1):
    return round(scale * part / whole, digits) if whole else None


def shown(path):
    """A path as text that no other path prints as: a backslash doubled, then each byte that is not UTF-8 as \\xNN."""
    return path.replace("\\", "\\\\").encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")


def evidence(commits):
    return {"listed": len(commits.listed), "counted": len(commits.counted), "unlisted_pull_requests": commits.unlisted,
            "unread_pull_requests": commits.unread}


def typed(prs, types, found):
    """The commits typed one of `types` in pull requests listed whole, each once; those in pull requests whose such
    commits git all showed; and how many pull requests are not listed whole, and how many have one git did not show."""
    listed, counted, unlisted, unread = set(), set(), 0, 0
    for pr in prs:
        if pr.listed is None:
            unlisted += 1
            continue
        own = {oid for oid, subject in pr.listed if commit_type(subject) in types}
        listed |= own
        if own <= found.keys():
            counted |= own
        else:
            unread += 1
    return Typed(listed, counted, unlisted, unread)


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
    preserving = typed(prs, PRESERVING, found)
    edited, editing = collections.Counter(), 0
    for oid in preserving.counted:
        tests = {before for before, _, _, deleted in found[oid] if deleted and path_kind(before) == "test"}
        edited.update(tests)
        editing += bool(tests)
    fixes = typed(prs, {"fix"}, found)
    lines = collections.Counter()
    for oid in fixes.counted:
        for _, after, added, _ in found[oid]:
            lines[path_kind(after)] += added
    hours, after_first = [pr.hours for pr in prs if pr.hours is not None], [pr.fixes for pr in prs if pr.fixes is not None]
    days = (until - since).days + 1
    return {
        "repo": name, "base": base, "since": since.isoformat(), "until": until.isoformat(),
        "merged": {"total": len(prs), "per_day": round(len(prs) / days, 1)},
        "hours_first_commit_to_merge": {**spread(hours), "unknown": len(prs) - len(hours)},
        "size": {"files": spread([pr.files for pr in prs]), "lines": spread([pr.lines for pr in prs]),
                 "over_2000_lines_percent": ratio(sum(pr.lines > 2000 for pr in prs), len(prs))},
        "commits_per_pull_request": {"mean": round(statistics.fmean(pr.commits for pr in prs), 1) if prs else None},
        "fix_commits_after_first": {**spread(after_first), "unknown": len(prs) - len(after_first)},
        "behavior_preserving_commits": {
            **evidence(preserving), "editing_existing_tests": editing, "percent": ratio(editing, len(preserving.counted)),
            "test_files": [{"path": path, "edits": edits} for path, edits in
                           sorted(((shown(path), edits) for path, edits in edited.items()), key=lambda row: (-row[1], row[0]))]},
        "fix_commit_test_lines": {
            **evidence(fixes), "test_lines": lines["test"], "production_lines": lines["code"],
            "per_production_line": ratio(lines["test"], lines["code"], scale=1, digits=2)},
    }


def arguments():
    """The command line, whose --help is this file's whole description."""
    parser = argparse.ArgumentParser(description=__doc__, usage=argparse.SUPPRESS, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--since", type=datetime.date.fromisoformat)
    parser.add_argument("--until", type=datetime.date.fromisoformat)
    return parser


def main(argv=None):
    runpy.run_path(str(Path(__file__).resolve().with_name("platform-support.py")))["configure_utf8"]()
    parser = arguments()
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
    """Patches the environment so git sees no repository, index, object store, settings, attributes or identity of the
    caller's: every GIT_* variable goes, the system's settings and attributes are off, and the home folder, the
    settings folder and the global settings lie under `home`."""
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith("GIT_")}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), GIT_CONFIG_GLOBAL=str(home / "no-config"),
               GIT_CONFIG_NOSYSTEM="1", GIT_ATTR_NOSYSTEM="1", GIT_AUTHOR_NAME="a", GIT_AUTHOR_EMAIL="a@example",
               GIT_COMMITTER_NAME="a", GIT_COMMITTER_EMAIL="a@example")
    return mock.patch.dict(os.environ, env, clear=True)


def same(path, added, deleted):
    return path, path, added, deleted


def answering(answers, warning=b""):
    """A fake git that answers each command by its name, and warns from diff-tree."""
    return lambda repo, *args, stdin: (answers[args[0]], warning if args[0] == "diff-tree" else b"")


class ScorecardTests(unittest.TestCase):
    DAYS = datetime.date(2026, 12, 1), datetime.date(2026, 12, 2)
    ABOUT = {"nameWithOwner": "o/r", "url": "https://git.example/o/r", "defaultBranchRef": {"name": "trunk"}}
    FIXTURE = [  # name, subject, files written over the commit before (None deletes one)
        ("first", "feat: first", {"src/core.py": "a\nb\nc\n", "tests/test_core.py": "t1\nt2\nt3\n", "src/__tests__/view.test.tsx": "v1\nv2\n",
                                  "tests/fixtures/blob.bin": b"\x00\x01", "tests/test_move.py": "m1\nm2\nm3\nm4\nm5\nm6\n",
                                  "src/shared.py": "s1\ns2\ns3\ns4\ns5\ns6\n", "tests/test_a.py": "a1\na2\na3\na4\na5\na6\n",
                                  "tests/test_c.py": "c1\nc2\nc3\nc4\nc5\nc6\n"}),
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
        ("pair", "refactor: two tests renamed with edits", {"tests/test_a.py": None, "tests/test_b.py": "a1\na2\nA3\na4\na5\na6\n",
                                                            "tests/test_c.py": None, "tests/test_d.py": "c1\nc2\nC3\nc4\nc5\nc6\n"}),
    ]

    @classmethod
    def setUpClass(cls):
        """Isolates git before its first call, for every git after it until the class's cleanups, the scorecard's own
        included, then builds the checkout."""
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
        typed merge, two commits whose paths are not UTF-8 or hold a backslash (written straight into git's objects,
        which any byte names may hold), and a one-commit shallow clone of the side branch in root/shallow."""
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
            folder = git("mktree", "-z", stdin=b"".join(b"100644 blob %s\t%s\0" % (blob, name) for name in (b"\xfe.py", b"\xff.py", b"\\xff.py")))
            return git("mktree", stdin=f"040000 tree {folder}\ttests\n".encode())

        root.mkdir(parents=True)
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
        """Prediction: with every variable that points git at a repository, work tree, index, object store, settings or
        attributes naming another repository, this class's own setup builds the fixture and the scorecard reads it, git
        sees only the isolated variables, and that other repository stays byte for byte as it was."""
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
                      "GIT_ATTR_SOURCE": "HEAD", "GIT_SHALLOW_FILE": str(dot / "HEAD"), "GIT_CEILING_DIRECTORIES": folder,
                      "HOME": str(sentinel), "XDG_CONFIG_HOME": str(sentinel)}
            patch = mock.patch.dict(os.environ, caller)
            patch.start()
            self.addCleanup(patch.stop)
            fresh = type("Fresh", (ScorecardTests,), {})
            try:
                fresh.setUpClass()
                found = changes(fresh.repo, [fresh.made["split"][0]])
                seen = {name.upper(): value for name, value in os.environ.items() if name.upper().startswith("GIT_")}
                homes = os.environ["HOME"], os.environ["XDG_CONFIG_HOME"]
            finally:
                fresh.doClassCleanups()
                self.assertEqual(snapshot(), before, "the caller's repository changed")
            home = fresh.repo.parent
            self.assertEqual(seen, {
                "GIT_CONFIG_GLOBAL": str(home / "no-config"), "GIT_CONFIG_NOSYSTEM": "1", "GIT_ATTR_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@example", "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@example"})
            self.assertEqual(homes, (str(home), str(home / ".config")))
            self.assertEqual(found, {fresh.made["split"][0]: [same("src/core.py", 1, 1), same("tests/test_core.py", 1, 1)]})

    def test_help_says_what_an_edit_of_a_test_is_and_which_path_lists_it(self):
        text = " ".join(arguments().format_help().split())
        for sentence in ("A commit edits an existing test when it changes or deletes lines of a file that was a test before the commit; "
                         "added lines alone are a new test.",
                         "Test files are listed by the path they had before the edit, so a test renamed in the window appears under "
                         "each name it was edited under;"):
            self.assertIn(sentence, text)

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
        old and new path however many files move at once and whatever rename limit the caller set, a binary file is no
        lines, a root commit is read whole, an empty commit changed nothing, a path keeps its spaces, letters and
        bytes; a merge, a commit the checkout lacks and a commit git names without its diff are absent, so is every
        parentless commit of a shallow checkout, a true root included, whichever file makes it shallow; and when git
        warns while reading, every commit is absent."""
        pair = [("tests/test_a.py", "tests/test_b.py", 1, 1), ("tests/test_c.py", "tests/test_d.py", 1, 1)]
        found = changes(self.repo, [self.oid(name) for name in ("first", "split", "move", "binary", "merge", "empty", "fix",
                                                                  "out", "pair", "bytes_edit", "split")] + ["f" * 40])
        self.assertEqual({oid: sorted(files) for oid, files in found.items()}, {
            self.oid("first"): [same("src/__tests__/view.test.tsx", 2, 0), same("src/core.py", 3, 0), same("src/shared.py", 6, 0),
                                same("tests/fixtures/blob.bin", 0, 0), same("tests/test_a.py", 6, 0), same("tests/test_c.py", 6, 0),
                                same("tests/test_core.py", 3, 0), same("tests/test_move.py", 6, 0)],
            self.oid("split"): [same("src/core.py", 1, 1), same("tests/test_core.py", 1, 1)],
            self.oid("move"): [("src/__tests__/view.test.tsx", "src/__tests__/panel.test.tsx", 0, 0)],
            self.oid("binary"): [same("tests/fixtures/blob.bin", 0, 0)],
            self.oid("empty"): [],
            self.oid("fix"): [same("docs/메모 notes.md", 5, 0), same("src/core.py", 2, 0), same("tests/test_core.py", 4, 0)],
            self.oid("out"): [("tests/test_move.py", "src/move_helpers.py", 1, 1)],
            self.oid("pair"): pair,
            self.oid("bytes_edit"): [same("tests/\\xff.py", 1, 1), same("tests/\udcfe.py", 1, 1), same("tests/\udcff.py", 1, 1)]})
        self.assertEqual(changes(self.repo, []), {})
        limited = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "diff.renameLimit", "GIT_CONFIG_VALUE_0": "1"}
        with mock.patch.dict(os.environ, limited):
            self.assertEqual({oid: sorted(files) for oid, files in changes(self.repo, [self.oid("pair")]).items()}, {self.oid("pair"): pair})
        self.assertEqual(changes(self.repo / "shallow", [self.oid("side"), self.oid("fix")]), {})
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "shallow").write_text(self.oid("split") + "\n")
            with mock.patch.dict(os.environ, GIT_SHALLOW_FILE=str(Path(folder, "shallow"))):
                self.assertEqual(list(changes(self.repo, [self.oid("first"), self.oid("split"), self.oid("fix")])), [self.oid("fix")])
        said = {"cat-file": b"f" * 40 + b" commit 1\n", "rev-list": b"f" * 40 + b" " + b"e" * 40 + b"\n",
                "diff-tree": b"f" * 40 + b"\0" + b"1\t1\tsrc/a.py\0"}
        self.assertEqual(changes(".", ["f" * 40], answering(said)), {"f" * 40: [same("src/a.py", 1, 1)]})
        self.assertEqual(changes(".", ["f" * 40], answering({**said, "diff-tree": b""})), {})
        self.assertEqual(changes(".", ["f" * 40], answering(said, warning=b"warning: exhaustive rename detection was skipped\n")), {})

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
        into a test folder do not, and a test moved out with edits does; test files are counted by the path they had
        before the edit, so a renamed test appears under each name it was edited under, and two paths print apart
        whatever bytes or backslashes they hold; a subject without a type is not typed; a commit in two pull requests
        counts once; a fix's lines are its added lines by kind, a binary file none; each number is computed from the
        pull requests whose typed commits git all showed and stands beside the typed commits listed, those counted,
        the pull requests not listed whole and those with a typed commit git did not show (a merge, one the checkout
        lacks); with nothing to count from, a number is null."""
        one = self.pull(1, 10, self.listed("first", "split", "word", "revert", "move"))
        two = self.pull(2, 10, self.listed("perf", "add", "tidy", "fix", "binary"))
        stacked = self.pull(3, 10, self.listed("split", "empty"))
        over = self.pull(4, 10, [(1, "refactor: x")] * 100, total=101, added=2001)
        lacked = self.pull(5, 10, [(1, "refactor: gone")])
        untyped = self.pull(6, 10, self.listed("word", "revert"))
        tests_only = self.pull(7, 10, self.listed("tests_only"))
        renames = self.pull(8, 10, self.listed("insert", "out", "into", "rename", "again", "pair"))
        raw = self.pull(9, 10, self.listed("bytes_base", "bytes_edit"))
        native = self.pull(10, 10, self.listed("native"))
        merge = self.pull(11, 10, self.listed("merge"))
        lacked_fix = self.pull(12, 10, [(1, "fix: gone")])
        twice = self.pull(13, 10, self.listed("fix", "fix"))
        part = self.pull(14, 10, self.listed("fix") + [(9, "fix: gone")])

        def fixes(listed, counted, test, production, ratio, unlisted=0, unread=0):
            return {"fix_commit_test_lines": {"listed": listed, "counted": counted, "test_lines": test, "production_lines": production,
                                              "per_production_line": ratio, "unlisted_pull_requests": unlisted,
                                              "unread_pull_requests": unread}}

        def preserving(listed, counted, editing, percent, files=(), unlisted=0, unread=0):
            return {"behavior_preserving_commits": {"listed": listed, "counted": counted, "editing_existing_tests": editing,
                                                    "percent": percent, "unlisted_pull_requests": unlisted, "unread_pull_requests": unread,
                                                    "test_files": [{"path": path, "edits": edits} for path, edits in files]}}
        rows = [
            ("every case at once", [one, two, stacked, over, lacked], {
                "size": {"files": {"median": 1.0, "p90": 1.0}, "lines": {"median": 1.0, "p90": 1201.0}, "over_2000_lines_percent": 20.0},
                "commits_per_pull_request": {"mean": 22.8},
                **preserving(7, 6, 2, 33.3, [("tests/test_core.py", 2), ("src/__tests__/panel.test.tsx", 1)], unlisted=1, unread=1),
                **fixes(2, 2, 4, 2, 2.0, unlisted=1)}),
            ("edits counted by the path before them, apart whatever their bytes", [one, two, renames, raw], preserving(11, 11, 6, 54.5, [
                ("tests/test_core.py", 2), ("src/__tests__/panel.test.tsx", 1), ("tests/\\\\xff.py", 1), ("tests/\\xfe.py", 1),
                ("tests/\\xff.py", 1), ("tests/test_a.py", 1), ("tests/test_c.py", 1), ("tests/test_main.py", 1), ("tests/test_move.py", 1)])),
            ("a test named with two suffixes", [native], fixes(1, 1, 4, 1, 4.0)),
            ("a typed merge", [merge], fixes(1, 0, 0, 0, None, unread=1)),
            ("a fix the checkout lacks", [lacked_fix], fixes(1, 0, 0, 0, None, unread=1)),
            ("a fix the checkout lacks beside one it has", [lacked_fix, two], fixes(3, 2, 4, 2, 2.0, unread=1)),
            ("a pull request git shows in part beside a tests-only fix", [part, tests_only], fixes(3, 1, 1, 0, None, unread=1)),
            ("a refactor the checkout lacks", [lacked], preserving(1, 0, 0, None, unread=1)),
            ("one fix listed twice", [twice], fixes(0, 0, 0, 0, None, unlisted=1)),
            ("every pull request listed in part", [over], preserving(0, 0, 0, None, unlisted=1)),
            ("no conventional types", [untyped], {**preserving(0, 0, 0, None), **fixes(0, 0, 0, 0, None)}),
            ("a fix that adds only tests", [tests_only], fixes(1, 1, 1, 0, None)),
        ]
        for name, pulls, expected in rows:
            with self.subTest(name):
                card = self.card(pulls)
                self.assertEqual({key: card[key] for key in expected}, expected)
        with mock.patch(f"{__name__}.changes", wraps=changes) as reader:
            self.card([one, two])
        self.assertEqual(sorted(reader.call_args.args[1]),
                         sorted(self.oid(name) for name in ("split", "move", "perf", "add", "tidy", "fix", "binary")), "git reads typed commits only")

    def test_what_is_not_exactly_this_branch_and_window_is_an_error(self):
        """Prediction per row: no number is printed from a list that is cut short, repeats a pull request, holds one of
        another branch or outside the window, or that GitHub, gh or git did not give whole."""
        one, two = self.pull(1, 1, [(0, "a")]), self.pull(2, 1, [(0, "a")])
        missing = dict(one)
        del missing["baseRefName"]
        unnamed = self.pull(1, 1, [(0, "refactor: a", "HEAD")])
        failing = (sys.executable, "-c", "import sys; sys.stderr.write('not a git repository'); sys.exit(128)")
        known = {"cat-file": b"f" * 40 + b" commit 1\n", "rev-list": b"f" * 40 + b" " + b"e" * 40 + b"\n"}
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
            ("git answers for fewer commits", lambda: changes(".", ["f" * 40], answering({"cat-file": b""})), "cat-file gave an answer"),
            ("git's changes unreadable", lambda: changes(".", ["f" * 40], answering({**known, "diff-tree": b"f" * 40 + b"\0x\t1\tpath\0"})),
             "diff-tree gave an answer"),
            ("git lists another commit's parents", lambda: changes(".", ["f" * 40], answering({**known, "rev-list": b"e" * 40 + b"\n"})),
             "rev-list gave an answer"),
            ("git shows a commit it was not asked for", lambda: changes(".", ["f" * 40], answering({**known, "diff-tree": b"e" * 40 + b"\0"})),
             "diff-tree gave an answer"),
            ("git shows a commit twice", lambda: changes(".", ["f" * 40], answering({**known, "diff-tree": (b"f" * 40 + b"\0") * 2})),
             "diff-tree gave an answer"),
        ]
        for name, run, error in rows:
            with self.subTest(name), self.assertRaisesRegex(ValueError, error):
                run()


if __name__ == "__main__":
    sys.exit(main())

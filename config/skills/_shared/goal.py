#!/usr/bin/env python3
"""A goal divided among runs: its record, four verbs and the keeper of each run. What a model reads is divide.md.

`begin` tells a session who builds, who reviews and who else writes here, and tells a part's run its brief; `plan` checks
a division and starts it; `tell` carries words; `status` says how each part stands. The record is
<common Git directory>/devlyn-goals/<goal>/: goal.json, the plan, replaced whole; log.jsonl, facts, appended only;
parts/<id>/run.lock, held by the keeper of that part's run while it lives. How a part stands is never stored: every read
works it out from those, the receipts of task-complete.py and Git, and intent is written before its effect.

It is held to one developer's own sessions on one computer, where any process can die at any moment, a few commands run at
once, the disk is full and the user changes their mind. Not to somebody who rewrites the remote's history, damages receipts or
refs by hand or uses branches under devlyn-goal/, nor to programs that detach themselves and write later from another folder.
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import datetime
import fnmatch
import functools
import graphlib
import hashlib
import itertools
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import signal
import statistics
import subprocess
import sys
import threading
import time
import unicodedata
import uuid

SHARED = Path(__file__).resolve().parent
ME = f"python3 {shlex.quote(str(Path(__file__).resolve()))}"
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
QUIET = 20 * 60  # Seconds without a sign from a run, or an answer from GitHub, before its lead is told, once. Nothing is ended for it.
DAY = 24 * 60 * 60  # How long an entry whose process cannot be read, or a finished goal, is still shown.
# The lines of code and tests that working side by side has to take off one writer's way. A goal at about 3,000 by this sum lost
# clearly to one writer on 2027-01-02: its review rounds do not shrink with the parts. This is twice that, and only a trial on a
# larger goal may move it.
WORTH = 6000
SPEC = ("outcome", "owns", "check", "needs", "lands")  # What a part's run works from: a change here is a new rev.
PROGRAMS = {"claude": "claude", "codex": "codex", "grok": "grok", "omp": "omp", "pi": "pi", "agy": "antigravity", "gemini": "gemini",
            "cursor-agent": "cursor", "opencode": "opencode", "kimi": "kimi", "copilot": "copilot", "qwen": "qwen"}
PROMPT = (f"You were started to implement one part of a goal. Run `{ME} begin` in this folder and follow its answer; "
          "run it again after a compaction.\nPush nothing.")
FORM = {
    "id": "short-name-of-the-goal",
    "words": ["what the user said, verbatim"],
    "decisions": ["one thing two parts share, exact enough to build against", {"text": "a later decision", "replaces": 1}],
    "parts": [{"id": "a", "title": "everyday words, in the user's language", "outcome": "one sentence, in the user's language", "size": 1200,
               "owns": ["src/a/**", "tests/a/**"], "check": "the command that proves it", "needs": [], "lands": False},
              {"id": "whole", "title": "...", "outcome": "the whole works as the user said and is delivered", "size": 200,
               "owns": ["src/index.ts"], "check": "...", "needs": ["a", "b"], "lands": True}]}


class GoalError(Exception):
    """A refusal: one line, its reason and the next command. "why" is that reason in one word, where an app has words of its own."""
    why = None


def failures():
    """What can go wrong on the way and is said, not thrown."""
    return GoalError, OSError, ValueError, completion()["CompletionError"]


def reason(exc):
    return f"{exc}: the record is in the project's Git directory; a sandboxed session runs goal.py outside its sandbox" \
        if isinstance(exc, PermissionError) else str(exc)


class Alone(GoalError):
    """There is nothing to divide: the session builds the request itself."""


def need(condition, message, why=None):
    if not condition:
        error = GoalError(message)
        error.why = why
        raise error


@functools.lru_cache(maxsize=None)
def shared(name):
    return runpy.run_path(str(SHARED / f"{name}.py"))


def completion():
    return shared("task-complete")


def git(where, *args, ok=(0,)):
    """Git in a checkout or a Git directory: its exit code and what it printed."""
    done = subprocess.run(["git", "-C", str(where), *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    need(done.returncode in ok, f"git {' '.join(args[:2])}: {done.stderr.strip() or done.stdout.strip()}")
    return done.returncode, done.stdout.rstrip("\n")


def open_files(where):
    """The files of a checkout that are not committed."""
    return [row[3:] for row in git(where, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all")[1].split("\0") if row]


def changed(where, old, new):
    return [path for path in git(where, "diff", "--name-only", "-z", old, new)[1].split("\0") if path]


def ancestor(where, old, new):
    return git(where, "merge-base", "--is-ancestor", old, new, ok=(0, 1))[0] == 0


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def moment(text):
    return datetime.datetime.fromisoformat(text)


def age(text):
    return time.time() - moment(text).timestamp()


def clock(text):
    return moment(text).astimezone().strftime("%H:%M" if age(text) < DAY / 2 else "%m-%d %H:%M")


def line(text, size=300):
    text = " ".join(str(text).split())
    return text if len(text) <= size else text[:size - 1] + "…"


Spot = collections.namedtuple("Spot", "top own common")  # A checkout: its root, its own Git directory and the common one.


def here(*, required=True):
    """The Spot of the current folder; None outside a checkout when it is not required."""
    code, out = git(Path.cwd(), "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir", "--git-common-dir", ok=(0, 128))
    need(code == 0 or not required, "run goal.py in a checkout of the project")
    return Spot(*(Path(row).resolve() for row in out.splitlines())) if code == 0 else None


def processes():
    """pid -> (parent, birth, command line) of every living process; None where the system does not tell."""
    if os.name == "nt":
        return None
    try:
        done = subprocess.run(["ps", "-axo", "pid=,ppid=,stat=,lstart=,args="], env={**os.environ, "LC_ALL": "C", "TZ": "UTC"},
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError:
        return None
    table = {}
    for row in done.stdout.splitlines() if done.returncode == 0 else ():
        fields = row.split(None, 8)
        if len(fields) == 9 and not fields[2].startswith("Z"):
            born = datetime.datetime.strptime(" ".join(fields[3:8]), "%a %b %d %H:%M:%S %Y").replace(tzinfo=datetime.timezone.utc)
            table[int(fields[0])] = (int(fields[1]), born.isoformat(), fields[8])
    return table or None


def engine_of(command):
    """The engine a command line runs, itself or as the script of an interpreter: the last name of a path in front of the
    options. A path may hold spaces, so the words alone do not tell."""
    found = re.search(rf"(?:^|/)({'|'.join(PROGRAMS)})(?:\.js|\.py)?(?= |$)", command.split(" -")[0])
    return PROGRAMS[found[1]] if found else None


def lives(who, table):
    """Whether that very process still runs: its id and its birth; None where that cannot be known."""
    if not who or who.get("pid") is None or table is None:
        return None
    row = table.get(who["pid"])
    return row is not None and born(who["birth"], row[1])


def same(one, other):
    """Whether two records name one session: one process, and never two panes. Where processes cannot be read, a session is its
    pane, its checkout and its engine."""
    if apart(one, other) or one["pid"] != other["pid"]:
        return False
    return born(one["birth"], other["birth"]) if one["pid"] else all(one[key] == other[key] for key in ("engine", "checkout", "session"))


def apart(one, other):
    """Two known panes are two sessions, whatever the system says of their processes."""
    return None not in (one["session"], other["session"]) and one["session"] != other["session"]


def born(one, other):
    """Whether two start times of one process id are one. Linux works it out on each read, a second up or down."""
    return abs((moment(one) - moment(other)).total_seconds()) <= 2


def family(pid):
    """A process with everything it started, as {pid: birth}."""
    table, found = processes() or {}, {}
    fresh = [pid]
    while fresh:
        fresh = [one for one in fresh if one in table and one not in found]
        found.update((one, table[one][1]) for one in fresh)
        fresh = [child for child, row in table.items() if row[0] in fresh]
    return found


def finish_off(members):
    """End what is left of a run; whether none of it is. An engine's shells have process groups of their own."""
    deadline, told = time.monotonic() + 13, set()
    while members and time.monotonic() < deadline:
        table = processes()
        if table is None:
            return False
        members = {pid: birth for pid, birth in members.items() if lives({"pid": pid, "birth": birth}, table)}
        sign = signal.SIGTERM if deadline - time.monotonic() > 3 else signal.SIGKILL
        for pid in [pid for pid in members if (pid, sign) not in told]:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, sign)
            told.add((pid, sign))
        time.sleep(0.1)
    return not members


def caller(spot):
    """The session this command was run from: the nearest engine process above it. Where processes cannot be read, the
    entry its `begin` left for this checkout names the engine."""
    who = {"engine": None, "pid": None, "birth": None, "checkout": str(spot.top), "at": str(Path.cwd()), "session": os.environ.get("DEVLYN_SESSION")}
    table = processes()
    pid = table[os.getpid()][0] if table and os.getpid() in table else None
    while pid in (table or {}):
        parent, birth, command = table[pid]
        if engine := engine_of(command):
            return {**who, "engine": engine, "pid": pid, "birth": birth}
        pid = parent
    for entry in entries(spot.common):
        if entry["pid"] is None and entry["checkout"] == who["checkout"] and entry["session"] == who["session"]:
            who["engine"] = entry["engine"]
    return who


def held(path):
    """Whether somebody holds this lock. A look takes it for an instant, so one refusal may be another look."""
    for _ in range(3):
        try:
            with open(path, "rb") as handle, shared("platform-support")["handle_lock"](handle, path):
                return False
        except FileNotFoundError:
            return False
        except BlockingIOError:
            time.sleep(0.01)
    return True


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    completion()["atomic_json"](path, value)


def load(path):
    """What save() wrote, read whole also while it is replaced."""
    return json.loads(shared("platform-support")["retry_refused"](path.read_text, encoding="utf-8"))


def entries(common):
    found = []
    for path in sorted((common / "devlyn-goals/entries").glob("*.json")):
        with contextlib.suppress(OSError, ValueError):  # Removed while we look, or not to be read: it says nothing about the others.
            found.append({**load(path), "path": path})
    return sorted(found, key=lambda entry: entry["since"])


class Goal:
    def __init__(self, common, name):
        self.common, self.id, self.home = Path(common), name, Path(common) / "devlyn-goals" / name
        self.plan, self.log, self.parts, self.wrote = None, [], [], False

    def read(self):
        """The record as it stands. It needs no lock: the plan is replaced whole, and a last line without its end was cut off
        by a crash and never counted."""
        log, plan = self.home / "log.jsonl", self.home / "goal.json"
        lines = log.read_bytes().split(b"\n")[:-1] if log.exists() else []
        try:
            self.log = [{**json.loads(row), "seq": number} for number, row in enumerate(lines)]
            self.plan = load(plan) if plan.exists() else None
        except ValueError as exc:
            raise GoalError(f"the record of goal {self.id} in {self.home} cannot be read: {exc}") from exc
        need(not self.plan or self.plan["schema"] == 1, f"goal {self.id} was made by a newer devlyn-cli: update this one")
        self.parts = [Part(self, part) for part in self.plan["parts"]] if self.plan else []
        return self

    @contextlib.contextmanager
    def locked(self):
        """Everything that decides and writes is done in here. Never the network, and never a run."""
        self.home.mkdir(parents=True, exist_ok=True)
        with shared("platform-support")["file_lock"](self.home / "lock", blocking=True):
            yield self.read()

    def record(self, event, **facts):
        """Append one fact, on disk before anything acts on it. What a crash cut off goes first, or the new line would be
        glued to it."""
        fact = {"at": now(), "event": event, **facts}
        path, self.wrote = self.home / "log.jsonl", True
        path.touch()
        with path.open("r+b") as stream:
            whole = stream.read()
            stream.truncate(stream.seek(whole.rfind(b"\n") + 1))
            stream.write(json.dumps(fact, ensure_ascii=False).encode("utf-8") + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        self.read()
        return self.log[-1]

    def write(self):
        self.plan["rev"], self.wrote = self.plan.get("rev", 0) + 1, True
        save(self.home / "goal.json", self.plan)
        self.read()

    def stamp(self):
        """What changes when the record does. There is no log before the first fact."""
        return [(info.st_mtime_ns, info.st_size) for name in ("goal.json", "log.jsonl") if (self.home / name).exists()
                for info in [(self.home / name).stat()]]

    def part(self, name):
        found = next((part for part in self.parts if part.id == name), None)
        need(found, f"goal {self.id} has no part {name}; its parts: {', '.join(part.id for part in self.parts)}", "unknown")
        return found

    def last(self, event):
        return next((fact for fact in reversed(self.log) if fact["event"] == event), None)

    @property
    def state(self):
        live = [part for part in self.parts if part.state != "dropped"]
        if not live:
            return "dropped"
        if all(part.settled for part in live):
            return "done"
        return "working" if any(part.held or part.due() for part in live) else "stopped"

    @property
    def unswept(self):
        """Whether it is done and the worktrees of its parts were not yet handed to task-complete.py to remove."""
        swept, accepted = self.last("swept"), self.last("accept")
        return bool(accepted) and self.state == "done" and not (swept and swept["seq"] > accepted["seq"])

    @property
    def waited_for(self):
        return held(self.home / "wait.lock")

    def untold(self):
        """What the lead has to be told and was not yet shown, as (key, text). The user's words lie in the plan alone, so that no
        crash leaves them there unheard."""
        told = {key for fact in self.log if fact["event"] == "told" for key in fact["keys"]}
        said = [(f"said/{number}", f"the user said (heard by {word['heardBy']}, {clock(word['at'])}): \"{word['text']}\"")
                for number, word in enumerate(self.plan["words"]) if word["tell"]]
        news = [(fact["id"], f"news: {fact['text']}") for fact in self.log if fact["event"] == "word" and fact["kind"] == "news"]
        return [one for one in said + news if one[0] not in told]

    def say(self, kind, text, by, part=None):
        return self.record("word", part=part, kind=kind, id=f"w{len(self.log)}", text=text, by=by)

    def hear(self, texts, who, tell=False):
        """Add the user's words, verbatim, to the plan. Returns the parts that were checked against the words before."""
        self.plan["words"] += [{"text": text, "at": now(), "heardBy": who["engine"] or "user", "tell": tell} for text in texts]
        return self.judges() if texts else set()

    def live(self):
        return {part["id"]: part for part in self.plan["parts"] if not part["dropped"]}

    def judges(self):
        """The parts that check the work against the user's words and the decisions, which are those nobody needs and those that
        land, as far as they have not landed."""
        live, landed = self.live(), {part.id for part in self.parts if part.landed}
        return {name for name in live.keys() - landed if live[name]["lands"] or not any(name in part["needs"] for part in live.values())}

    def renew(self, names):
        """A new rev: what these parts made before no longer counts."""
        for part in self.plan["parts"]:
            part["rev"] += part["id"] in names

    def lost(self, who):
        """Whether its lead is gone. A lead whose process cannot be read counts as there while its pane is another one."""
        lead = self.plan["lead"]
        there = lives(lead, processes())
        return there is False or there is None and not apart(who, lead)

    def led_by(self, who):
        """Whether this is the session that leads, or the one that took its place in the same checkout and pane."""
        lead = self.plan["lead"]
        return same(who, lead) or (who["engine"] is not None and all(who[key] == lead[key] for key in ("engine", "checkout"))
                                   and not apart(who, lead) and self.lost(who))


def goals(common, *, every=False):
    """The goals of a repository that are not long over, each as (goal, why it cannot be read)."""
    for home in sorted((common / "devlyn-goals").glob("*/goal.json")):
        goal = Goal(common, home.parent.name)
        try:
            goal.read()
        except GoalError as exc:
            yield goal, str(exc)
            continue
        if every or goal.state in ("working", "stopped") or not goal.log or age(goal.log[-1]["at"]) < DAY:
            yield goal, None


def at_work(common):
    return [goal for goal, broken in goals(common) if not broken and goal.state in ("working", "stopped")]


class Part:
    """One part as the record shows it. Every answer is worked out on reading and holds for that reading."""
    def __init__(self, goal, plan):
        self.goal, self.plan, self.id, self.rev = goal, plan, plan["id"], plan["rev"]
        self.home = goal.home / "parts" / plan["id"]
        self.log = [fact for fact in goal.log if fact.get("part") == plan["id"]]
        self.begun, self.accepted = self.last("begin"), self.last("accept")
        self.places = [fact for fact in self.log if fact["event"] == "place"]
        self.stop = next((fact for fact in reversed(goal.log) if fact["event"] == "stop" and self.id in fact["parts"]), None)
        self.attempt = self.begun["attempt"] if self.begun else 0
        self.ended, self.refused = self.of("end", self.attempt), self.of("refused", self.attempt)
        self.landing = self.accepted and self.last("landing", after=self.accepted) or dict.fromkeys(("status", "text", "pr", "rejoin", "refused", "at"))
        self.orders = [fact for fact in self.log if fact["event"] == "word" and fact["kind"] == "order"]
        settled = {one for fact in self.log if fact["event"] in ("taken", "returned") for one in fact["ids"]}
        self.pending = [fact for fact in self.orders if fact["id"] not in settled]
        self.stopped = bool(self.stop) and not any(fact["seq"] > self.stop["seq"] for fact in self.orders)

    def last(self, event, after=None):
        return next((fact for fact in reversed(self.log) if fact["event"] == event and (after is None or fact["seq"] > after["seq"])), None)

    def of(self, event, attempt):
        return next((fact for fact in reversed(self.log) if fact["event"] == event and fact["attempt"] == attempt), None)

    @functools.cached_property
    def place(self):
        """Where its runs work: the last place it was really given. One the allocator refused is nothing but a start that was tried."""
        return next((place for place in reversed(self.places) if self.receipt(place)), None)

    @property
    def owns(self):
        return self.plan["owns"] + self.plan["widened"]

    @functools.cached_property
    def current(self):
        """Whether the last run worked from the part as it is now, on results that still stand. So one fact about a part, an order
        or a stop, outdates all that started from it."""
        return bool(self.begun) and self.begun["rev"] == self.rev and self.begun["holds"] == self.holds()

    def holds(self):
        return {name: self.goal.part(name).candidate for name in self.plan["needs"]}

    @property
    def candidate(self):
        """What others may start from, as [commit, attempt], None while none stands: the same commit accepted anew is a new one. A
        part that lands by itself counts once it has landed."""
        return [self.accepted["sha"], self.accepted["attempt"]] if self.landed or self.finished and not self.plan["lands"] else None

    def unmet(self):
        return [name for name, candidate in self.holds().items() if candidate is None]

    @functools.cached_property
    def held(self):
        return held(self.home / "run.lock")

    def unseen(self, before=None):
        """The runs, up to an attempt, that no keeper saw end: each may still be at work, wherever it was started."""
        return [fact["attempt"] for fact in self.log if fact["event"] == "begin" and not self.of("end", fact["attempt"])
                and (before is None or fact["attempt"] < before)]

    @property
    def loose(self):
        """Whether a run of it may be at work with no keeper that would end it. A Windows job ends with its keeper."""
        return os.name != "nt" and bool(self.place and self.unseen())

    @property
    def short(self):
        """Whether the allocator found too little room on the disk for its last attempt: its floor is the one rule."""
        return bool(self.ended) and self.ended["why"] == "disk"

    def receipt(self, place):
        """What task-complete.py holds for a place of this part: the only word on its allocation and its delivery. {} unless it
        owns exactly this place: a folder or a branch that was there before is somebody else's."""
        helper = completion()
        key = hashlib.sha256(place["branch"].encode()).hexdigest()[:24]
        try:
            receipt = helper["read_json"](helper["resolve_receipt"](self.goal.common / "devlyn-completion" / key / "receipt.json"))
        except (helper["CompletionError"], OSError, ValueError):
            return {}
        mine = receipt["allocation"] in ("owned", "managed_owned") and all(
            receipt[key] == place[own] for key, own in (("task", "task"), ("branch", "branch"), ("worktree", "worktree"), ("baseline", "start")))
        return receipt if mine else {}

    @property
    def accepted_place(self):
        return next(place for place in self.places if place["branch"] == self.accepted["branch"])

    @functools.cached_property
    def bound(self):
        """The receipt of the last accepted result, {} until task-complete.py has bound exactly that commit as accepted."""
        receipt = self.receipt(self.accepted_place) if self.accepted else {}
        accepted = receipt.get("acceptance") or {"verdict": "FAILED"}
        return receipt if accepted.get("verdict") != "FAILED" and receipt["source_sha"] == self.accepted["sha"] else {}

    @functools.cached_property
    def landed(self):
        """On the base by its own delivery, or inside a part that is."""
        return self.bound.get("delivery") == "COMPLETE" or bool(self.bound) and any(
            part.accepted["holds"].get(self.id) == [self.accepted["sha"], self.accepted["attempt"]] and part.landed
            for part in self.goal.parts if part.accepted)

    @functools.cached_property
    def finished(self):
        """Accepted by the last run, for the part as it is now, and nothing was said to it since."""
        return (bool(self.bound) and not self.plan["dropped"] and self.current and self.accepted["attempt"] == self.attempt and not self.stopped
                and not any(fact["seq"] > self.accepted["seq"] for fact in self.orders))

    def unwanted(self):
        """A line for each of its pull requests that, by its receipt, is open and not for its result as it stands."""
        for url in filter(None, map(self.request, self.places)):
            if not (self.finished and url == self.bound.get("pr_url")):
                refused = f" It could not be taken back, and GitHub may merge it: {self.landing['text']}" if self.outdated else ""
                yield f"{url} is not its result any more: close it if it is still open.{refused}"

    def request(self, place):
        """The pull request of a place, as long as it is not known to be merged or closed."""
        receipt = self.receipt(place)
        return receipt.get("pr_url") if receipt.get("delivery") != "COMPLETE" and not self.closed(receipt) else None

    def closed(self, receipt):
        """Whether somebody closed its pull request: nothing merges it any more, and there is nothing to take back."""
        return receipt.get("delivery") == "CLOSED" or any(
            fact["event"] == "landing" and (fact["status"], fact["pr"]) == ("CLOSED", receipt.get("pr_url")) for fact in self.log)

    @property
    def outdated(self):
        """A result nobody wants any more that GitHub may still merge: its receipt does not say that a person alone can."""
        return (bool(self.bound.get("pushed")) and not self.landed and not self.finished and not self.closed(self.bound)
                and (self.bound.get("delivery"), self.bound.get("mode_override")) != ("PR", "pr"))

    @functools.cached_property
    def standing(self):
        """The state with its cause and since when: (state, kind, text, parts, since)."""
        start = self.goal.plan["createdAt"]
        if self.landed:
            return "landed", None, "", [], self.landing["at"] or self.accepted["at"]
        if self.plan["dropped"]:
            return "dropped", None, "", [], self.plan["dropped"]
        if self.held and not self.finished:
            return "working", None, "", [], self.begun["at"] if self.current else now()
        if self.stopped:
            return "stopped", "stopped", "told to stop", [], self.stop["at"]
        if self.finished:
            kind = "rejoin" if self.landing["rejoin"] else "failed" if self.landing["refused"] else None
            return "stopped" if kind else "finished", kind, self.landing["text"] or "", [], self.landing["at"] or self.accepted["at"]
        if not self.current or self.short:
            unmet, since = self.unmet(), (self.begun or {"at": start})["at"]
            return ("waiting", "disk", self.ended["text"], [], since) if self.short and not unmet else ("waiting", "parts", "", unmet, since)
        asked = self.open_question()
        if asked:
            return "stopped", "question", asked["text"], [], asked["at"]
        end = self.refused or self.ended or {"at": self.begun["at"], "text": "its keeper is gone"}
        kind = (self.refused or {}).get("kind") or ("failed" if (self.ended or {}).get("why") == "failed" else "ended")
        return "stopped", kind, end.get("text", ""), [], end["at"]

    @property
    def state(self):
        return self.standing[0]

    @property
    def settled(self):
        """Nothing more is to come of it: landed, its pull request left to a person, or supplied to parts that are settled."""
        if self.state == "finished":
            return self.landing["status"] == "PR" if self.plan["lands"] else all(
                part.settled for part in self.goal.parts if self.id in part.plan["needs"] and part.state != "dropped")
        return self.state in ("landed", "dropped")

    @property
    def ends(self):
        """Whether no other part stands on this one."""
        return self.state != "dropped" and not any(self.id in part.plan["needs"] for part in self.goal.parts if part.state != "dropped")

    @property
    def joins(self):
        """The last part, which brings supplied ones together: it owns every file once it starts."""
        live = self.goal.live()
        return self.id in live and joins(live, self.id)

    def open_question(self):
        said = [fact for fact in self.log if fact["event"] == "word" and fact["kind"] in ("order", "ask") and fact["seq"] > self.begun["seq"]]
        return said[-1] if said and said[-1]["kind"] == "ask" else None

    def due(self, fresh=False):
        """Whether a keeper has something to do here. "fresh": its lead is here, so what GitHub or a full disk refused is tried again."""
        if self.held:
            return False
        if self.outdated:
            return fresh or self.landing["status"] != "BLOCKED"
        if fresh and self.ends and self.goal.unswept:
            return True
        if self.plan["dropped"] or self.stopped:
            return fresh and self.loose
        if self.landed:
            return False
        if self.finished and not self.landing["rejoin"]:
            return self.plan["lands"] and (self.landing["status"] in (None, "PENDING") or fresh and self.landing["status"] in ("BLOCKED", "PR"))
        if self.unmet():
            return False
        if self.short:
            return fresh
        # Finished here means that it has to rejoin a moved base. Words that met the account's limit wait for its lead: the keepers of
        # two such parts would start each other without end.
        return bool(not self.current or self.finished or self.pending and (fresh or (self.refused or {}).get("kind") != "limit"))

    def interrupt(self, given=()):
        """Why the run at work has to end now, "" while it may go on. "given": the words it was started with."""
        told = any(fact["seq"] > self.begun["seq"] and fact["id"] not in given for fact in self.pending)
        return next((why for why, so in (
            ("dropped", self.plan["dropped"]), ("landed", self.landed), ("stop", self.stopped), ("changed", not self.current),
            ("decided", len(self.goal.plan["decisions"]) > self.begun["decided"]), ("order", told)) if so), "")

    def sign(self):
        """When this part last gave a sign: its run's output, or the last fact about it."""
        out = self.home / f"run-{self.attempt}.out"
        facts = [moment(fact["at"]).timestamp() for fact in self.log[-1:]]
        return max([*facts, *([out.stat().st_mtime] if out.exists() else [])], default=time.time())


def upstream(parts, name):
    """Every part this one stands on, directly or through another."""
    found, fresh = set(), set(parts[name]["needs"])
    while fresh:
        found |= fresh
        fresh = {one for part in fresh for one in parts[part]["needs"]} - found
    return found


def joins(parts, name):
    """Whether this is the last part, which brings supplied ones together: it owns every file once it starts."""
    return (bool(parts[name]["needs"]) and not any(name in part["needs"] for part in parts.values())
            and any(not parts[one]["lands"] for one in upstream(parts, name)))


def folded(path):
    return unicodedata.normalize("NFC", path).casefold()


def overlap(one, other):
    """Whether two owned paths can name one file. In doubt they can: a folder holds what is under it, letter case is no
    difference, and a pattern may match whatever begins as it does."""
    def reach(path, loose, target):
        return target.startswith(path) if loose else target == path or target.startswith(path + "/")
    (a, loose_a), (b, loose_b) = ((re.split(r"[*?\[]", path)[0], bool(re.search(r"[*?\[]", path))) for path in map(folded, (one, other)))
    return reach(a, loose_a, b) or reach(b, loose_b, a)


def owned(path, patterns):
    path = folded(path)
    return any(path == one or path.startswith(one + "/") or fnmatch.fnmatchcase(path, one) for one in map(folded, patterns))


def read_plan(path):
    """A plan file as a checked plan, every part with every field."""
    form = f" ({ME} plan --form prints the form)"
    try:
        plan = shared("expected-contract")["loads_strict_json"](Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GoalError(f"plan {path}: {exc}{form}") from exc

    def text(value):
        return isinstance(value, str) and bool(value.strip())

    def texts(value):
        return isinstance(value, list) and all(map(text, value))
    need(isinstance(plan, dict) and set(plan) <= set(FORM), f"plan: an object with {', '.join(FORM)}{form}")
    need(text(plan.get("id")) and ID.fullmatch(plan["id"]) and plan["id"] != "entries", f"plan: id is a short name of a-z, 0-9 and -{form}")
    need(texts(plan.get("words")) and plan["words"], f"plan: words is a list with what the user said, verbatim{form}")
    decisions = [{"text": one} if text(one) else one for one in plan.get("decisions", [])]
    need(all(isinstance(one, dict) and text(one.get("text")) and set(one) <= {"text", "replaces"} and isinstance(one.get("replaces", 1), int)
             for one in decisions), f"plan: a decision is a text, or text and the number it replaces{form}")
    parts = {}
    for part in plan.get("parts", []):
        need(isinstance(part, dict) and set(part) <= set(FORM["parts"][0]), f"plan: a part is an object with {', '.join(FORM['parts'][0])}{form}")
        part = {"needs": [], "lands": True, **part}
        name = part.get("id")
        need(text(name) and ID.fullmatch(name) and name not in parts, f"plan: part id {name!r} is not one short name of its own{form}")
        for fits, want in ((all(text(part.get(key)) for key in ("title", "outcome", "check")), "needs a title, an outcome and a check"),
                           (type(part.get("size")) in (int, float) and part["size"] > 0,
                            "needs a size, the lines of code and tests it is expected to write or change"),
                           (texts(part.get("owns")) and part["owns"], "owns no paths"),
                           (texts(part["needs"]) and part["lands"] in (True, False, "pr"), "needs part ids, and lands true, false or \"pr\"")):
            need(fits, f"plan: {name} {want}{form}")
        part["owns"] = [re.sub(r"^(\./)+|/+$", "", path) for path in part["owns"]]
        need(all(path and not path.startswith(("/", "~")) and "\\" not in path and not {".", ".."} & set(path.split("/")) for path in part["owns"]),
             f"plan: {name} owns paths from the project's root, written with /{form}")
        parts[name] = part
    for name, part in parts.items():
        need(set(part["needs"]) <= set(parts) - {name}, f"plan: {name} needs a part the plan does not have{form}")
    try:
        graphlib.TopologicalSorter({name: part["needs"] for name, part in parts.items()}).prepare()
    except graphlib.CycleError as exc:
        raise GoalError(f"plan: these parts wait for each other: {' > '.join(exc.args[1])}") from exc
    free = [name for name in parts if not joins(parts, name)]
    for one, other in itertools.combinations(free, 2):
        for mine, theirs in itertools.product(parts[one]["owns"], parts[other]["owns"]):
            need(not overlap(mine, theirs), f"not started: {one} and {other} both own {mine if mine == theirs else f'{mine} and {theirs}'}. "
                                            "Give it to one of them, or build the request yourself.")
    ends = [name for name in parts if not any(name in part["needs"] for part in parts.values())]
    loose = [name for name in ends if not parts[name]["lands"]]
    need(len(ends) < 2 or not loose, f"not started: {' and '.join(loose)} would be delivered by nobody. Add one last part that needs them, "
                                     "or let each land.")
    return {**plan, "decisions": decisions, "parts": parts}


def builder(work, engine):
    """Who builds a part: the pinned engine, else the one that planned."""
    roles = shared("role-config")
    row = roles["resolve"](work, engine, models=dict)["executor"]
    if row["source"] == "default" and row["engine"] not in LAUNCH:
        raise Alone(f"{engine} cannot be started for parts, only {', '.join(LAUNCH)}")
    row = roles["select"](work, engine, models=dict)["executor"]
    need(row["availability"] != "CLI-unavailable", f"{row['engine']} is not on PATH, so no part can be started")
    return row


def gain(parts):
    """The lines that side by side takes off one writer's way: of the parts that can run at once all but one, at their median size.
    The part that joins them is not counted."""
    order = graphlib.TopologicalSorter({name: part["needs"] for name, part in parts.items() if not joins(parts, name)})
    order.prepare()
    best = 0
    while order.is_active():
        ready = order.get_ready()
        best = max(best, (len(ready) - 1) * statistics.median(parts[name]["size"] for name in ready))
        order.done(*ready)
    return best


def divisible(parts, spot, who, asked):
    """Refuse a division that would not pay or cannot run here. "asked": the user wants it side by side, whatever it pays, so it is
    enough that two parts can be at work at once."""
    saved = gain(parts)
    if not saved or saved < WORTH and not asked:
        raise Alone("side by side would not pay for its start and joining here")
    version = git(spot.top, "--version")[1]
    if shared("bring-in")["parse_git_version"](version) < (2, 38):
        raise Alone(f"parts are joined with Git 2.38 or newer, and this is {version}")
    builder(Path(who["at"]), who["engine"])


def plan(args):
    if args.form:
        return print(json.dumps(FORM, ensure_ascii=False, indent=1))
    need(args.file, f"which plan? {ME} plan <file>, or plan --form for the form")
    spot = here()
    need(not marked(spot), f"you build one part: a part that proves to be two goes to the lead: {ME} tell --ask \"<how it divides>\"")
    new, who = read_plan(args.file), caller(spot)
    need(who["engine"], f"no session is known here: run {ME} begin --engine <this CLI> first")
    goal = Goal(spot.common, new["id"])
    if any(part["lands"] for part in new["parts"].values()):
        new["remote"] = git(spot.top, "config", "--get", "remote.origin.url", ok=(0, 1))[1]
        try:
            completion()["repository_from_url"](new["remote"])
        except completion()["CompletionError"] as exc:
            raise GoalError("not started: nothing can land, because origin names no GitHub repository. Let the one last part say "
                            "\"lands\": false and bring its branch in yourself.") from exc
    if not (goal.home / "goal.json").exists():
        try:
            divisible(new["parts"], spot, who, args.asked)
        except Alone as exc:
            return print(f"one writer: {exc}. Nothing was started: build it yourself.")
    with goal.locked():
        # Whoever amends a plan leads from then on, unless its lead is seen alive; one that is over is not woken by its id.
        lead = goal.plan and goal.plan["lead"]
        need(not lead or same(who, lead) or goal.state in ("working", "stopped") and not lives(lead, processes()),
             f"goal {goal.id} is led by another {lead and lead['engine']} session or is over: give yours another id")
        said = amend(goal, new, who)
    said += neighbours(goal)
    queue = runpy.run_path(str(SHARED.parent / "devlyn-ideate/scripts/queue.py"))
    with contextlib.suppress(GoalError, completion()["CompletionError"], queue["LoopError"]):  # Without the base each part says why.
        if drift := queue["instruction_drift"](spot.top, fetch_base(goal)[0]):
            print(f"the parts start without what this checkout changed in {drift}: what they have to know of it belongs in the plan", flush=True)
    try:
        advance(goal, fresh=True)
    except GoalError as exc:  # The plan stands all the same: the next command starts what did not start.
        said.append(str(exc))
    tell_lead(goal, who)
    print("\n".join([*said, show(goal.read())]))


def amend(goal, new, who):
    """Write the plan as the file now says. Kept parts keep their runs, a changed one gets a new rev, a missing one is dropped and
    its branch kept; words and decisions are only added to. Everything is in the one write."""
    said, stamp = [], now()
    plan = goal.plan = goal.plan or {"schema": 1, "id": goal.id, "createdAt": stamp, "words": [], "decisions": [], "parts": [], "file": []}
    need(all(fact["fetched"] for fact in goal.log if fact["event"] == "place") or not any(part["lands"] for part in new["parts"].values()),
         f"goal {goal.id} began on commits of this computer alone and stays here: to land its work, make a new plan with another id")
    before, landed = json.dumps(plan), {part.id for part in goal.parts if part.landed}
    # What the plan file says beyond the one before it, and beyond what was recorded since: the same file again adds nothing, an
    # earlier word can come back, and the order stays.
    file, spoken = new["words"], [word["text"] for word in plan["words"]]
    rest = file[next(n for n in range(len(file), -1, -1) if file[:n] == plan["file"][:n]):]
    words = rest[next(n for n in range(len(rest), -1, -1) if rest[:n] == spoken[len(spoken) - n:]):]
    plan["file"] = file
    plan["remote"] = plan.get("remote") or new.get("remote")
    known = {(one["text"], one.get("replaces")) for one in plan["decisions"]}
    decisions = [one for one in new["decisions"] if (one["text"], one.get("replaces")) not in known]
    for one in decisions:
        number = len(plan["decisions"]) + 1
        need(1 <= one.get("replaces", 1) < number or "replaces" not in one, f"plan: there is no decision {one.get('replaces')} to replace")
        plan["decisions"].append({"n": number, **one})
    changed, old = goal.hear(words, who) | (goal.judges() if decisions else set()), {part["id"]: part for part in plan["parts"]}
    last = goal.judges()
    for name, part in new["parts"].items():
        if name not in old:
            plan["parts"].append({**part, "rev": 1, "widened": [], "dropped": None})
            continue
        differs = old[name]["dropped"] or any(old[name][key] != part[key] for key in SPEC)
        if name in landed and differs:
            said.append(f"{name} has landed and stays as it is: a new part carries a change")
        elif name not in landed:
            changed |= {name} if differs else set()
            old[name].update(part, dropped=None)
    for name, part in old.items():
        if name not in new["parts"] and name not in landed and not part["dropped"]:
            part["dropped"] = stamp
            if place := goal.part(name).place:
                said.append(f"{name} is dropped; what it committed stays on {place['branch']}")
    goal.renew(changed | (goal.judges() - last) & old.keys())  # Who becomes the one nobody needs has the whole to check now.
    plan["lead"] = who
    if json.dumps(plan) != before:
        goal.write()
    return said


def neighbours(goal):
    """Name what another goal's part owns too, here and to its lead. It holds nobody up."""
    said = []
    for other in at_work(goal.common):
        for theirs, mine in itertools.product(other.parts, goal.parts) if other.id != goal.id else ():
            shared_paths = [] if {"landed", "dropped"} & {theirs.state, mine.state} else [
                path for path in mine.owns if any(overlap(path, one) for one in theirs.owns)]
            if both := ", ".join(shared_paths):
                said.append(f"{both}: also owned by {theirs.id} of goal {other.id}; both go on, and the later one joins")
                news = f"goal {goal.id} now has a part {mine.id} that owns {both}, as your {theirs.id} does"
                with other.locked():
                    if not any(fact["event"] == "word" and fact["text"] == news for fact in other.log):
                        other.say("news", news, goal.id)
    return said


def marked(spot):
    """The goal and part a run's worktree belongs to, from the mark in its own Git directory; None for any other checkout."""
    path = spot.own / "devlyn-goal.json"
    return load(path) if path.exists() else None


def reviewers(roles):
    """The reviewers the user requires, each in one line with its start; its adapter has the rest."""
    for row in roles["review_with"]:
        found = re.search(r"`([^`]*<prompt>[^`]*)`", row["start"])
        start = (f"{found[1].replace('$DEVLYN_SHARED_DIR', str(SHARED))} (flags and limits: {SHARED / 'adapters' / row['engine']}.adapter.md, Review)"
                 if found else "none")
        yield " ".join([f"review_with: {row['name']}", *(f"{key} {row[key]}" for key in ("model", "effort") if row[key]), row["availability"],
                        *([row["reason"]] if row.get("reason") else []), "start:", start])


def begin(args):
    spot = here(required=False)
    mark = marked(spot) if spot else None
    if mark:
        return print(brief(Goal(spot.common, mark["goal"]).read(), mark["part"], spot))
    need(args.engine, "begin needs --engine <this CLI>")
    roles = shared("role-config")["resolve"](Path.cwd(), args.engine)
    print(f"builder: {roles['builder']}")
    print("\n".join(reviewers(roles)) or "review_with: nobody is named")
    if not spot:
        return
    who = {**caller(spot), "engine": args.engine}
    try:
        others, before = enter(spot, who)
        print("here: " + ("; ".join(others) + ": isolate before editing" if others else "nobody else is known to write this checkout"))
        print(*(ledger(spot, before.get("start") if before["checkout"] == who["checkout"] else None) if before else ()), sep="\n")
        for goal in at_work(spot.common):
            print(greeting(goal, who))
    except (GoalError, OSError) as exc:  # Who builds was asked, and is answered: also in a sandbox that cannot write the record.
        print(f"the rest is not known: {exc}")


def enter(spot, who):
    """Write down that this session works in this checkout: who else does, and what it wrote down here the time before. The entry
    is only information: it ends with its process or when the session begins again, and nothing ever waits for it."""
    # Where processes cannot be read, a session is known by its pane and its checkout.
    key = str(who["pid"] or hashlib.sha256(json.dumps([who["session"], who["checkout"]]).encode()).hexdigest()[:24])
    mine, table, others, before = spot.common / "devlyn-goals/entries" / f"{key}.json", processes(), [], None
    for entry in entries(spot.common):
        there = lives(entry, table)
        if there is False or there is None and age(entry["since"]) > DAY:
            with contextlib.suppress(PermissionError):  # Somebody reads it: a second try could meet what its owner just wrote.
                entry["path"].unlink(missing_ok=True)
        elif entry["path"] == mine:
            before = entry
        elif entry["checkout"] == who["checkout"]:
            others.append(f"another session ({entry['engine']}) {'writes' if there else 'may still write'} here since {clock(entry['since'])}")
    start = before and before["checkout"] == who["checkout"] and before.get("start") or git(
        spot.top, "rev-parse", "--verify", "--quiet", "HEAD", ok=(0, 1, 128))[1]
    save(mine, {**who, "since": now(), "start": start})
    return others, before


def greeting(goal, who):
    """What a session has to know of a goal at work in this project: to its lead all of it, to others what it owns."""
    if same(who, goal.plan["lead"]):
        advance(goal, fresh=True)
        tell_lead(goal, who)
        return f"you lead this goal: {ME} status --wait\n{show(goal.read())}"
    lost = (f"the session that led goal {goal.id} is gone; if you go on with its work, you lead: {ME} status {goal.id} --wait\n"
            if goal.lost(who) else "")
    owns = [path for part in goal.parts if part.state not in ("landed", "dropped") for path in part.owns]
    asks = [f"; {part.id} asks since {clock(part.standing[4])} and nobody waits for it" for part in goal.parts
            if part.standing[1] == "question" and not goal.waited_for]
    return f"{lost}project: goal {goal.id} at work owns {', '.join(owns)}{''.join(asks)}"


def ledger(spot, start):
    """Where a session that builds alone stands, from Git, for when a compaction took the rest: its commits since it began in this
    checkout, or since the remote's base where it began elsewhere, and what it has not committed."""
    for base in [start] if start else [f"refs/remotes/origin/{name}" for name in ("HEAD", "main", "master")]:
        code, since = git(spot.top, "merge-base", "HEAD", base, ok=(0, 1, 128))
        if code == 0:
            commits = git(spot.top, "log", "--format=%h %s", f"{since}..HEAD")[1].splitlines()
            if commits:
                yield (f"committed on {git(spot.top, 'branch', '--show-current')[1] or 'no branch'} since {since[:12]}, newest first"
                       + (f" (5 of {len(commits)}):" if len(commits) > 5 else ":"))
                yield from (f"  {line(commit, 100)}" for commit in commits[:5])
            break
    dirty = open_files(spot.top)
    if dirty:
        yield f"not committed{f' (10 of {len(dirty)})' if len(dirty) > 10 else ''}: {', '.join(dirty[:10])}"


def take_lead(goal, who, named=False):
    """Lead a goal from now on, if it is this session's or its lead is gone and it was "named"; whether that is so, decided under
    the lock. The folder whose pins apply stays the one it was planned in."""
    with goal.locked():
        mine = goal.led_by(who) or named and who["engine"] is not None and goal.lost(who)
        if mine and not same(goal.plan["lead"], who):
            goal.plan["lead"] = {**who, "at": goal.plan["lead"]["at"]}
            goal.write()
    return mine


def tell_lead(goal, who):
    """Show the lead what was said to it, and only then count it as told."""
    words = goal.read().untold() if goal.led_by(who) else []
    if words:
        print("\n".join(text for _, text in words), flush=True)
        with goal.locked():
            goal.record("told", keys=[key for key, _ in words])


def in_force(plan):
    gone = {one.get("replaces") for one in plan["decisions"]}
    return [f"{one['n']}. {one['text']}" for one in plan["decisions"] if one["n"] not in gone]


def brief(goal, name, spot):
    """What a part's run works from, built anew on every call."""
    part, mark = goal.part(name), marked(spot)
    if part.attempt != mark["attempt"] or part.plan["dropped"] or part.stopped:
        return f"goal {goal.id} · part {name}: its work no longer goes on in this folder. Change nothing here and end your run."
    lines = [*brief_work(goal, part), *brief_place(goal, part, spot), *brief_words(goal, part), *brief_rules(goal, part, mark["reviewers"])]
    lines = [row for text in lines for row in text.splitlines() or [""]]
    if len(lines) > 60:  # Nothing is left out: a long brief goes on in a file.
        whole = part.home / "brief.md"
        whole.write_text("\n".join(lines) + "\n", encoding="utf-8")
        lines = [*lines[:59], f"This brief goes on for {len(lines) - 59} lines: read {whole} from line 60 before you start."]
    return "\n".join(lines)


def brief_work(goal, part):
    """What the user said, and which piece of it is this part's."""
    plan, branch = part.plan, part.place["branch"]
    others = "; ".join(f"{other.id}: {', '.join(other.owns)}" for other in goal.parts if other.id != part.id and not other.plan["dropped"])
    yield f"goal {goal.id} · part {part.id} · run {part.attempt} · rev {part.rev}"
    yield (f"You build this part yourself, in this folder alone, on branch {branch}. Read {SHARED / 'runtime-principles.md'} once and "
           "apply it as defaults; the user's and the project's own instructions win.")
    yield "The user said:"
    yield from (f"- \"{word['text']}\" ({clock(word['at'])})" for word in goal.plan["words"])
    yield f"Your part: {plan['title']}. {plan['outcome']}"
    yield f"Its check: {plan['check']}"
    if part.joins:
        yield ("You own every file: you bring the parts together. Check the whole against the user's words, and repair what that or a "
               "review finds in commits of your own, also in their files.")
        yield f"The parts: {others}"
    else:
        yield f"You own: {', '.join(part.owns)}"
        yield f"Others own: {others}. Change a file of theirs only when yours cannot work without it: they are told."
    if goal.plan["decisions"]:
        yield "Decided:"
        yield from in_force(goal.plan)


def brief_place(goal, part, spot):
    """Where the work stands: what the start holds and lacks, and what earlier runs left."""
    place = part.place
    holds = "; ".join(f"{one} at {sha[:12]} ({line(goal.part(one).plan['outcome'])})" for one, (sha, _) in place["holds"].items())
    count = git(spot.top, "rev-list", "--count", place["start"] + "..HEAD")[1]
    dirty = open_files(spot.top)
    open_steps = [step for step in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply") if (spot.own / step).exists()]
    yield (f"Where it stands: start {place['start'][:12]}{', which holds ' + holds if holds else ''}; {count} commits since"
           + (f"; not committed: {', '.join(dirty[:10])}{' and more' if len(dirty) > 10 else ''}" if dirty else "")
           + (f"; unfinished in Git: {', '.join(open_steps)}" if open_steps else ""))
    for left in place["left"]:
        yield (f"Not in your start, because {', '.join(left['files'])} would conflict: {left['sha']} ({left['what']}). "
               "Merge it and keep what both sides are for.")
    if place["joined"]:
        yield f"Joined into your start: {place['joined']}. Check again that the whole still holds."
    if place["earlier"]:
        yield f"Earlier commits of yours, made on an older start: {place['earlier']}. Carry over what still holds (git cherry-pick)."
    if place["kept"]:
        files = open_files(place["kept"]) if Path(place["kept"]).is_dir() else []
        draft = f", and left there without a commit: {', '.join(files[:20])}" if files else ""
        yield (f"An earlier run of this part worked in {place['kept']}{draft}. Read there what you need and change "
               "nothing: somebody may still write in it.")


def brief_words(goal, part):
    """What was said to this part, and what the others left for it to know."""
    for fact in part.log:
        if fact["event"] == "word" and fact["kind"] != "note":
            yield f"- {'you asked' if fact['kind'] == 'ask' else 'for you from ' + fact['by']} ({clock(fact['at'])}): {fact['text']}"
    reads = {part.id} | (upstream(goal.live(), part.id) if part.joins else set())
    for fact in goal.log:
        if fact["event"] == "word" and fact["kind"] == "note" and fact["part"] in reads:
            yield f"- note from {fact['by']}{'' if fact['part'] == part.id else ' to ' + fact['part']}: {fact['text']}"


def brief_rules(goal, part, named):
    """Who reviews, how a builder works here, and how the run ends."""
    plan, place, receipt = part.plan, part.place, part.receipt(part.place)
    how = f"as {SHARED / 'review-loop.md'} says, and repair what that finds. " + ("The user requires:" if named else "No reviewer is named.")
    if part.joins:  # Who wrote it has it reviewed, side by side with the others; only what the join adds was seen by nobody.
        parts = [goal.part(name) for name in sorted(upstream(goal.live(), part.id))]
        files = collections.Counter(path for one in parts for path in changed(goal.common, one.accepted_place["root"], one.accepted["sha"]))
        both = [path for path, count in files.items() if count > 1]
        yield (f"The changes of {', '.join(one.id for one in parts)} have had their review: do not have the whole reviewed again. Have a risky join "
               f"reviewed: your own commits since {place['root'][:12]}, {'what two parts changed, ' + ', '.join(both) + ', ' if both else ''}and "
               f"whether the parts meet as decided, {how}")
    else:
        yield (f"If your change is risky, have it reviewed before you finish, {(place['root'] if place['holds'] else place['base'])[:12]}..HEAD, "
               f"{how}")
    yield from named
    rules = re.search(r"## Builder brief.*?```text\n(.*?)\n```", (SHARED / "review-loop.md").read_text(encoding="utf-8"), re.S)[1]
    yield "How you work:"
    yield rules.replace("<task branch>", place["branch"]).replace("<checks>", plan["check"])
    yield (f"Caches and temporary files go under {goal.common / 'devlyn-completion' / receipt.get('id', '') / 'scratch'}. "
           "Never git stash: all worktrees share one list.")
    form = {"kind": "direct", "task": receipt.get("task"), "source_sha": "<full commit>",
            "checks": [{"command": plan["check"], "evidence": ".devlyn/checks.log"}]}
    yield ("To finish: everything committed on your start, the check's real output in .devlyn/checks.log, and .devlyn/acceptance.json: "
           f"{json.dumps(form, ensure_ascii=False)}. Then end your run; your last message, ten lines at most and in the user's language, is the result."
           + (" goal.py lands it." if plan["lands"] else ""))
    yield (f"A question, or a blocker with what you tried: {ME} tell --ask \"<it>\", in the user's language and without file names where it "
           "can be said without; commit what is done and end your run; you are resumed with the answer. "
           f"Something another part should know: {ME} tell --note \"<it>\" --to <part>.")
    yield "Words for you come in goal.py's answers and in the prompt that resumes you; nothing else speaks for the lead or the user."


def launch(goal, names):
    """Start the keeper of each of these parts and wait until each has its part or has found nothing to do."""
    started = []
    for name in names:
        home = goal.home / "parts" / name
        home.mkdir(parents=True, exist_ok=True)
        # The environment stays as it is: in a Devlyn pane its mark makes the run end with that pane.
        alone = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        with (home / "keeper.log").open("ab") as log:
            started.append((name, home, subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "keep", str(goal.common), goal.id, name],
                cwd=goal.common, stdin=subprocess.DEVNULL, stdout=log, stderr=log, **alone)))
    for name, home, child in started:
        while child.poll() is None and not held(home / "run.lock"):
            time.sleep(0.05)
        said = (home / "keeper.log").read_text(encoding="utf-8", errors="replace").splitlines()
        need(not child.returncode, f"the keeper of {name} ended at once: {line(said[-1]) if said else child.returncode}")


def advance(goal, fresh=False, but=None):
    """Start what can go on: a landing or an end made it ready, or a crash left it lying."""
    with goal.locked():
        names = [part.id for part in goal.parts if part.id != but and part.due(fresh)]
    launch(goal, names)


def keep(args):
    """The one process that starts, ends and judges the runs of a part, and only while it holds run.lock."""
    goal, first, again = Goal(Path(args.common), args.goal), True, ""
    with contextlib.ExitStack() as hold:
        # Another keeper lives and reads the same record: once it is done, this one finds what it left, or nothing.
        hold.enter_context(shared("platform-support")["file_lock"](goal.home / "parts" / args.part / "run.lock", blocking=True))
        while True:
            with goal.locked():
                step = next_step(goal, args.part, first, again)
                if step is None:
                    hold.close()  # Inside the goal's lock: whoever writes an order next sees that nobody is here to take it.
                    break
            first, again = False, ""
            try:
                again = step()
            except (Exception, SystemExit) as exc:
                killed = isinstance(exc, SystemExit)
                with goal.locked():
                    part = goal.part(args.part)
                    at_work = bool(part.begun) and not part.ended
                    if at_work:
                        why = "lost" if killed else "disk" if "BLOCKED:disk" in str(exc) else "failed"
                        goal.record("end", part=part.id, attempt=part.attempt, why=why, text="its keeper was ended" if killed else line(exc))
                if killed or not at_work:
                    raise
    advance(goal, but=args.part)


def next_step(goal, name, first, again):
    """What the keeper does next, decided under the goal's lock; None when nothing is left for it. "first": it was just
    started, so what it finds lying counts as asked for."""
    part = goal.part(name)
    if part.outdated:
        return functools.partial(land, goal, name, withdraw=True) if first or part.landing["status"] != "BLOCKED" else None
    if part.landed and part.pending:
        goal.record("returned", part=name, ids=[fact["id"] for fact in part.pending])
    if part.landed or part.finished and not part.landing["rejoin"]:
        on_its_way = part.landing["status"] in (None, "PENDING") or first and part.landing["status"] in ("BLOCKED", "PR")
        if part.plan["lands"] and not part.landed and on_its_way:
            return functools.partial(land, goal, name)
        return functools.partial(sweep, goal, name) if goal.unswept else None
    if part.plan["dropped"] or part.stopped:
        return (lambda: alone(goal, part, part.attempt + 1, None) and "") if first and part.loose else None
    if part.unmet():
        return None
    asked = not part.begun or part.interrupt() in ("changed", "decided", "order")
    if not (again or asked or part.finished or first and (part.pending or part.short)):
        return None
    begun = goal.record("begin", part=name, attempt=part.attempt + 1, rev=part.rev, holds=part.holds(), decided=len(goal.plan["decisions"]),
                        again=again, keeper=os.getpid())
    return functools.partial(run, goal, begun)


def claude_line(goal, spot, row, prompt, talk, last):
    named = talk or str(uuid.uuid4())
    return ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions",
            "--resume" if talk else "--session-id", named,
            *(["--model", row["model"]] if row["model"] else []), *(["--effort", row["effort"]] if row["effort"] else []),
            "--add-dir", str(goal.common)], named


def codex_line(goal, spot, row, prompt, talk, last):
    roots = json.dumps([str(goal.common), str(spot.own)], ensure_ascii=False)
    door = ["bash", str(SHARED / "codex-monitored.sh")]
    if os.name == "nt":  # There bash changes the words a native program gives it, and that script only starts this.
        binary = os.environ.get("CODEX_BIN") or os.environ.get("CODEX_REAL_BIN") or "codex"
        door = [sys.executable, str(SHARED / "invocation-receipt.py"), "dispatch", "--binary", binary, "--timeout", "0", "--heartbeat", "30", "--"]
    return [*door, "--skip-git-repo-check", "-s", "workspace-write",
            "-c", f"sandbox_workspace_write.writable_roots={roots}", "-c", "sandbox_workspace_write.network_access=true",
            "--json", "-o", str(last), *([f"--model={row['model']}"] if row["model"] else []),
            *(["-c", f"model_reasoning_effort={json.dumps(row['effort'])}"] if row["effort"] else []),
            *(["resume", talk] if talk else []), prompt], talk


def grok_line(goal, spot, row, prompt, talk, last):
    named = talk or str(uuid.uuid4())
    return [sys.executable, str(SHARED / "unattended-tools.py"), "grok", "-p", prompt, "--always-approve", "--no-memory",
            "--output-format", "streaming-json", "-r" if talk else "--session-id", named,
            *(["-m", row["model"]] if row["model"] else []), *(["--reasoning-effort", row["effort"]] if row["effort"] else [])], named


def antigravity_line(goal, spot, row, prompt, talk, last):
    return [sys.executable, str(SHARED / "unattended-tools.py"), "agy", "-p", prompt, "--output-format", "stream-json",
            "--dangerously-skip-permissions", "--add-dir", str(goal.common),
            *(["--model", row["model"]] if row["model"] else []), *(["--effort", row["effort"]] if row["effort"] else []),
            *(["--conversation", talk] if talk else [])], talk


# Each as its adapter's Invocation says, with the conversation's id: Claude and Grok take one, the others name their own when they begin.
LAUNCH = {"claude": claude_line, "codex": codex_line, "grok": grok_line, "antigravity": antigravity_line}
# The variable that says in which folder an engine keeps its login and its conversations, and how a run writes down that it was not set.
# Antigravity has one place for all.
DEFAULT = "default"
HOMES = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME", "grok": "GROK_HOME"}


def printed(path):
    """The JSON lines an engine printed."""
    with contextlib.suppress(OSError):
        for row in path.read_text(encoding="utf-8", errors="replace").splitlines():
            yield from parsed(row)


def parsed(row):
    with contextlib.suppress(ValueError):
        if isinstance(value := json.loads(row), dict):
            yield value


def acted(value):
    """Whether a printed line is the model's own turn. A line of the start, or the service's refusal, takes no words."""
    if value.get("type") == "assistant":
        return value.get("message", {}).get("model") != "<synthetic>" and not value.get("error")
    if value.get("event") == "step_update":  # Antigravity; a step that only began may still meet a refusal.
        step = value.get("step_update") or {}
        return step.get("step_type") == "tool" or step.get("step_type") == "agent_response" and bool(step.get("usage") or step.get("text_delta"))
    if value.get("type") in ("thought", "text", "tool_call"):  # Grok.
        return True
    return str(value.get("type")).startswith("item.") and value.get("item", {}).get("type") != "error"


def ending(out, err, last):
    """The last thing an engine said, and whether its account's usage limit ended the run, by the engine's own error alone: Claude's
    429 after a window that was refused, the words of Codex and Grok, and Antigravity's of a quota that is reached, not of a busy moment."""
    rows, errors = [*printed(out)], err.read_text(encoding="utf-8", errors="replace").strip()
    final = next((row for row in reversed(rows) if row.get("type") in ("result", "turn.failed", "error") or row.get("event") == "result"), {})
    final = final.get("result") or {} if final.get("event") == "result" else final
    error = final.get("error") or ""
    error = error.get("message") or "" if isinstance(error, dict) else error or (final.get("type") == "error" and final.get("message") or "")
    spoken = [number for number, row in enumerate(rows) if row.get("type") == "tool_call"]  # Grok gives its answer in pieces.
    pieces = "".join(str(row.get("data")) for row in rows[spoken[-1] if spoken else 0:] if row.get("type") == "text")
    said = last.read_text(encoding="utf-8", errors="replace") if last.exists() else error or final.get("result") or final.get("response") or pieces
    windows = [(row.get("rate_limit_info") or {}).get("status") for row in rows if row.get("type") == "rate_limit_event"]
    refusal = next((value for row in errors.splitlines() if row.startswith("AGY_ERROR:") for value in parsed(row[10:])), {})
    limit = (final.get("api_error_status") == 429 and windows[-1:] == ["rejected"]
             or bool(re.match(r"(Error: )?You(['’]ve)? (hit|reached) (your|the) [^.]*\b(limit|cap)\b", error))
             or refusal.get("status") == "RESOURCE_EXHAUSTED"
             and bool(re.search(r"\b(quota|limit) reached\b|exhausted your quota", str(refusal.get("short_error")))))
    return said.strip() or errors[-600:], limit


class Watch:
    """What the keeper does beside a living run: it notes that it began and what it took, and ends it when the record says so."""
    def __init__(self, goal, begun, row, talk, home, out, given, work):
        self.goal, self.begun, self.row, self.talk, self.home, self.out, self.given, self.work = goal, begun, row, talk, home, out, given, str(work)
        self.untaken = bool(given)
        self.pid, self.why, self.members, self.stamp, self.next = None, "", {}, None, 0

    def note(self, event, **facts):
        with self.goal.locked():
            self.goal.record(event, part=self.begun["part"], attempt=self.begun["attempt"], **facts)

    def began(self, pid):
        self.pid = pid or 0
        self.note("started", pid=pid, birth=(processes() or {}).get(pid, (0, None))[1], engine=self.row["engine"],
                  model=self.row["model"] or None, talk=self.talk, home=self.home, worktree=self.work)

    def read(self):
        """The model's first act shows that it was given its prompt; Codex and Antigravity name the conversation before that."""
        if self.untaken and any(map(acted, printed(self.out))):
            self.note("taken", ids=self.given)
            self.untaken = False
        if self.talk is None:
            self.talk = next((value.get("thread_id") or value.get("conversation_id") for value in printed(self.out)
                              if value.get("type") == "thread.started" or value.get("event") == "init"), None)
            if self.talk:
                self.note("talk", talk=self.talk)

    def __call__(self, pid):
        if time.monotonic() < self.next:
            return False
        self.next = time.monotonic() + 0.5
        if self.pid is None:
            self.began(pid)
        self.read()
        if self.goal.stamp() != self.stamp:
            self.stamp = self.goal.stamp()
            self.why = self.goal.read().part(self.begun["part"]).interrupt(self.given)
            if self.why:
                self.members = family(pid)
        return bool(self.why)


def run(goal, begun):
    """One attempt at a part: its place, the engine's run and what became of it. Returns why to try once more, or ""."""
    name, attempt, lead = begun["part"], begun["attempt"], goal.plan["lead"]
    need(Path(lead["at"]).is_dir(), f"the folder whose pins say who builds is gone ({lead['at']}): plan the goal again from where it is now")
    row = builder(Path(lead["at"]), lead["engine"])
    variable = HOMES.get(row["engine"])
    place, past = settle(goal, begun, row["engine"])
    part, work = goal.read().part(name), Path(place["worktree"])
    # A conversation is found only in the folder it was begun in, with the login that is there; without one the run has the login of
    # now. Where none was written down, or it is the same, the environment stays as it is. The default folder is never named: to
    # Claude any folder the variable names is another login.
    here = variable and (os.path.join(work, os.environ[variable]) if os.environ.get(variable) else DEFAULT)
    talk, home = past or (None, None)
    env = {**os.environ, variable: home} if home and home != here else None
    if home == DEFAULT and env:
        del env[variable]
    home = home or here
    spot = Spot(work, Path(git(work, "rev-parse", "--absolute-git-dir")[1]), goal.common)
    (work / ".devlyn/acceptance.json").unlink(missing_ok=True)  # Only what this run accepts itself counts.
    # Who reviews is read here, with the login the run has: a run in a sandbox may not ask the engines what they offer.
    roles = shared("role-config")
    named = [*reviewers(roles["resolve"](Path(lead["at"]), lead["engine"], models=functools.partial(roles["codex_models"], env)))]
    save(spot.own / "devlyn-goal.json", {"goal": goal.id, "part": name, "attempt": attempt, "reviewers": named})
    before = part.of("begin", attempt - 1)
    news = [f"Decided since: {one['n']}. {one['text']}" for one in goal.plan["decisions"][before["decided"]:]] if before else []
    news += [f"Words for you from {fact['by']}, which change what you do from here: {fact['text']}" for fact in part.pending]
    if begun["again"]:
        news.append(f"Your last run was not taken as finished: {begun['again']} Put that right, or ask, then end your run.")
    elif talk and not news:
        news.append("Your part was changed, or your run was cut off: `begin` shows how it stands. Go on from there.")
    out, err, last = (part.home / f"run-{attempt}.{kind}" for kind in ("out", "err", "last"))
    argv, talk = LAUNCH[row["engine"]](goal, spot, row, "\n".join([PROMPT, *news]), talk, last)
    with contextlib.ExitStack() as stack:
        argv, env = stack.enter_context(shared("unattended-tools")["launch"](argv, work, env))
        stdout, stderr = (stack.enter_context(path.open("wb")) for path in (out, err))
        watch = Watch(goal, begun, row, talk, home, out, [fact["id"] for fact in part.pending], work)
        platform = shared("platform-support")
        code = platform["run_process"](platform["native_argv"](argv, cwd=work), subprocess.DEVNULL, 0, watch=watch,
                                       cwd=work, env=env, stdout=stdout, stderr=stderr)
    if watch.pid is None:
        watch.began(None)
    watch.read()
    if code == shared("unattended-tools")["UNSTARTED"] and not watch.why:
        watch.note("end", why="failed", code=code, text=line(err.read_text(encoding="utf-8", errors="replace").strip()))
        return ""
    if watch.why:
        # Codex runs in a group of its own behind its wrapper. What cannot be shown to have ended gets no "end", and the next
        # attempt a worktree of its own. A Windows job has ended everything.
        if os.name == "nt" or watch.members and finish_off(watch.members):
            watch.note("end", why=watch.why)
        return ""
    return judge(goal, begun, code, *ending(out, err, last))


def origin(goal):
    """The repository this goal's work may go to: the one it was planned for. What was made on one is never sent to another."""
    url = git(goal.common, "config", "--get", "remote.origin.url", ok=(0, 1))[1]
    need(url == goal.plan["remote"], f"origin is now {url or 'not set'}, and goal {goal.id} was planned for {goal.plan['remote']}: "
                                     "set it back, or make a new plan")
    return completion()["repository_from_url"](url)


def fetch_base(goal):
    """What the goal's parts start from, and whether it was fetched: the remote's default branch as it is now, or for a goal that
    lands nothing the lead's own commit."""
    if not any(part["lands"] for part in goal.live().values()):
        return git(goal.plan["lead"]["checkout"], "rev-parse", "HEAD")[1], False
    helper = completion()
    base = helper["repository_info"](origin(goal))["defaultBranchRef"]["name"]
    for left in range(4, -1, -1):
        try:
            return helper["remote_base"]({"common_gitdir": str(goal.common), "remote": "origin", "base": base}), True
        except helper["CompletionError"]:  # Parts that start together meet at the lock of the one remote ref.
            if not left:
                raise
            time.sleep(1)


def join(goal, name, pieces):
    """One commit that holds these, made without a checkout. What does not join stays out, with the files that stand against it."""
    start, left = None, []
    for what, sha in pieces:
        if start is None or ancestor(goal.common, start, sha):
            start = sha
        elif not ancestor(goal.common, sha, start):
            code, out = git(goal.common, "-c", "core.quotePath=false", "merge-tree", "--write-tree", "--name-only", "--no-messages",
                            start, sha, ok=(0, 1))
            tree, *files = out.splitlines()
            if code:
                left.append({"what": what, "sha": sha, "files": files})
            else:
                start = git(goal.common, "commit-tree", tree, "-p", start, "-p", sha, "-m", f"Join {line(what, 60)} for {goal.id}/{name}")[1]
    return start, left


def settle(goal, begun, engine):
    """Where this attempt works, and the conversation it goes on with: the part's last worktree while that still holds, else a
    new one from a fresh start, with the old one kept."""
    part = goal.read().part(begun["part"])
    last, lands = part.place, part.plan["lands"]
    receipt = part.receipt(last) if last else {}
    sure = alone(goal, part, begun["attempt"], last)
    if (sure and receipt and last["holds"] == begun["holds"] and not receipt.get("acceptance") and bool(receipt.get("local_only")) != bool(lands)
            and intact(receipt)):
        return last, conversation(part, last, begun, engine)
    place = {**fresh_start(goal, part, last, begun["holds"]), "task": f"{goal.id}/{part.id}: {line(part.plan['title'], 80)}",
             "kept": last["worktree"] if receipt and not receipt.get("acceptance") else None}
    suffix = f".{begun['attempt']}" if begun["attempt"] > 1 else ""  # No id has a dot, so no other part has this name.
    home = goal.common.parent if goal.common.name == ".git" else Path(goal.plan["lead"]["checkout"])
    branch = f"devlyn-goal/{goal.id}/{part.id}{suffix}"
    worktree = str((home.parent / ".devlyn-worktrees" / home.name / goal.id / (part.id + suffix)).resolve())
    with goal.locked():
        git(goal.common, "update-ref", f"refs/devlyn/goals/{goal.id}/{part.id}/start", place["start"])
        place = goal.record("place", part=part.id, attempt=begun["attempt"], branch=branch, worktree=worktree, **place)
    completion()["allocate"](argparse.Namespace(
        repo=str(home), task=place["task"], branch=branch, worktree=worktree, remote="origin",
        base=None, repository=None, from_receipt=None, local_base=None if lands else place["start"], start=place["start"] if lands else None))
    return place, None


def intact(receipt):
    """Whether the worktree and the branch of a receipt are still the ones it was given."""
    helper = completion()
    with contextlib.suppress(helper["CompletionError"], OSError):
        helper["inspect_workspace"]({**receipt, "publish_sha": helper["ref_sha"](receipt, "refs/heads/" + receipt["branch"])}, clean=False)
        return True
    return False


def alone(goal, part, before, last):
    """Make sure that no earlier run of this part can still write, and say whether its last worktree is free. Every recorded run is
    ended when it lives, wherever it was started, and then nobody may have its worktree open. Also after a run that ended by
    itself: a command it left behind would write on beside the next one."""
    table = processes()
    runs = [fact for fact in part.log if fact["event"] == "started" and fact["attempt"] < before]
    still = [run for run in runs if lives(run, table) and not finish_off(family(run["pid"]))]
    free = functools.cache(lambda work: os.name != "nt" and not still and quiet(Path(work)))
    for attempt in part.unseen(before):
        # A run that could not be written down any more worked in the place of its time.
        place = part.of("started", attempt) or next((one for one in reversed(part.places) if one["attempt"] <= attempt and part.receipt(one)), None)
        if not place or free(place["worktree"]):
            with goal.locked():
                goal.record("end", part=part.id, attempt=attempt, why="lost", text="its keeper was gone")
    # On Windows nobody can look, but a run whose keeper saw it end has ended with its job.
    return bool(last) and (not part.unseen(before) if os.name == "nt" else free(last["worktree"]))


def quiet(work):
    """Whether nobody has this folder open. A process that is just ending gets a moment."""
    helper = completion()
    for left in range(4 if work.is_dir() else -1, -1, -1):
        try:
            return helper["stopped_writers"](work) is None
        except (helper["CompletionError"], OSError) as exc:
            if not left or not isinstance(exc, helper["WriterActive"]):
                return False
            time.sleep(1)
    return True


def talked(part):
    """The facts that name a conversation of this part. A run whose engine was never started had none."""
    unstarted = {fact["attempt"] for fact in part.log if fact["event"] == "end" and fact.get("code") == shared("unattended-tools")["UNSTARTED"]}
    return [fact for fact in part.log if fact.get("talk") and fact["attempt"] not in unstarted]


def conversation(part, last, begun, engine):
    """The last conversation in this worktree, with the folder its engine keeps it in, when this engine can go on with it: all three
    from the one run that had it. One that did not come back is not tried twice: the brief is enough for a fresh run."""
    talks = [fact for fact in talked(part) if fact["attempt"] >= last["attempt"]]
    had = talks and part.of("started", talks[-1]["attempt"])
    if not had or had["engine"] != engine or had.get("home") not in (None, DEFAULT) and not Path(had["home"]).is_dir():
        return None
    before = part.of("end", begun["attempt"] - 1) or {}
    stuck = begun["again"] and before.get("code") and talks[0]["attempt"] < begun["attempt"] - 1
    return None if stuck else (talks[-1]["talk"], had.get("home"))


def fresh_start(goal, part, last, holds):
    """The commit a new worktree starts from: the part's own work so far while its needs are the same, joined with what it needs,
    else the base. After a landing that met a moved base, that base too. What does not join is left out and named, here and in
    every later start until it is merged."""
    needs, what = [goal.part(name) for name in holds], None
    tip = git(goal.common, "rev-parse", "--verify", "--quiet", "refs/heads/" + last["branch"], ok=(0, 1))[1] if last else ""
    own = bool(tip) and last["holds"] == holds and ancestor(goal.common, last["start"], tip)
    back = next((fact for fact in reversed(part.log) if own and part.accepted and fact["event"] == "landing" and fact["seq"] > part.accepted["seq"]
                 and (fact["rejoin"] or fact["refused"])), None)
    supplied = [one for one in needs if not one.landed]
    pieces = [("your own work", tip)] * own + [(f"{one.id}: {one.plan['outcome']}", holds[one.id][0]) for one in supplied]
    under = [last] * own + [one.place for one in supplied]
    bases, fetched = [one["base"] for one in under], all(one["fetched"] for one in under)
    if back or not pieces or not own and len(supplied) < len(needs):
        moved = back and back["rejoin"] or {}
        base, remote = (moved["base"], True) if moved else fetch_base(goal)
        what = "the base as it is now" + (f", where {', '.join(moved['files'])} also changed" if moved else "")
        pieces = [*pieces, (what, base)] if back else [(what, base), *pieces]
        bases, fetched = [base], fetched and remote
    # Only what was fetched, and what was made on it, may leave this computer.
    need(fetched or not part.plan["lands"], f"goal {goal.id} stands on commits of this computer alone: to land its work, make a new plan")
    origin(goal) if part.plan["lands"] else None
    start, left = join(goal, part.id, pieces)
    return {"start": start, "root": last["root"] if own else start, "holds": holds, "pieces": pieces, "left": left, "fetched": fetched,
            "joined": what if back and not left else None,
            "base": functools.reduce(lambda a, b: b if ancestor(goal.common, a, b) else a, bases),
            "earlier": f"{last['start'][:12]}..{tip[:12]} on {last['branch']}" if tip and not own and tip != last["start"] else None}


def judge(goal, begun, code, said, limit):
    """What a run that ended by itself left: a question, a finish, or neither. A finish counts only from the run that is the
    last one, for the part as it is now, and on the start it was given."""
    with goal.locked():
        name = begun["part"]
        goal.record("end", part=name, attempt=begun["attempt"], why="exit", code=code, text=line(said))
        part = goal.part(name)
        if part.interrupt() or part.open_question():
            return ""
        work, place = Path(part.place["worktree"]), part.place
        found = work / ".devlyn/acceptance.json"
        if not found.is_file():  # Another try now would meet the same limit.
            return refuse(goal, begun, "limit", line(said), retry=False) if limit else \
                refuse(goal, begun, "ended", f"it ended (exit {code}) without .devlyn/acceptance.json. {line(said)}")
        try:
            accepted = completion()["read_json"](found)
            sha = accepted["source_sha"]
            stands = ancestor(work, place["start"], sha)
            lacks = [f"{piece} ({what})" for what, piece in place["pieces"] if stands and not ancestor(work, piece, sha)]
        except (completion()["CompletionError"], GoalError, OSError, ValueError, KeyError, TypeError):
            stands = False
        if not stands:
            return refuse(goal, begun, "failed", f".devlyn/acceptance.json names no commit that stands on your start {place['start'][:12]}.")
        if accepted.get("kind") != "direct" or accepted.get("verdict") == "FAILED":
            return refuse(goal, begun, "failed", ".devlyn/acceptance.json does not accept the work: it is no direct acceptance, or says FAILED.")
        if lacks:
            return refuse(goal, begun, "failed", f"your commit does not hold what this part has to bring together: merge {' and '.join(lacks)}.")
        others, free = {}, []
        for path in changed(work, place["root"], sha) if not part.joins else ():
            if not owned(path, part.owns):
                owner = next((other.id for other in goal.parts if other.id != name and not other.joins and not other.plan["dropped"]
                              and owned(path, other.owns)), None)
                others.setdefault(owner, []).append(path) if owner else free.append(path)
        if free:
            part.plan["widened"] += free
            goal.write()
        for owner, paths in others.items():
            goal.say("note", f"{name} also changed {', '.join(paths)}", name, part=owner)
        goal.record("accept", part=name, attempt=begun["attempt"], rev=begun["rev"], sha=sha, branch=place["branch"], holds=place["holds"],
                    text="\n".join(said.splitlines()[:10]))
    return land(goal, name)


def refuse(goal, begun, kind, text, retry=True):
    """An end that is no finish: a run that can put it right is resumed once with the reason, and then its lead hears."""
    goal.record("refused", part=begun["part"], attempt=begun["attempt"], kind=kind, text=text)
    return text if retry and not begun["again"] else ""


@contextlib.contextmanager
def outlasted(goal, part, since):
    """Around what task-complete.py asks GitHub and Git. A command that hangs says nothing, so once it took QUIET that is on the
    record, beside it. It goes on, and what it brings in the end is written down after that."""
    began, back, beside = now(), threading.Event(), Goal(goal.common, goal.id)

    def watch():
        end = time.monotonic() + QUIET  # Without the time a laptop slept.
        while (left := end - time.monotonic()) > 0:
            if back.wait(left):
                return
        with beside.locked():
            if not back.is_set():
                landing = beside.part(part.id).landing
                beside.record("landing", part=part.id, attempt=part.attempt, unanswered=since,
                              **{key: landing[key] for key in ("status", "pr", "rejoin", "refused")},
                              text=f"what it asked GitHub or Git at {clock(began)} has not come back and is still waited for")

    threading.Thread(target=watch, daemon=True).start()
    try:
        yield
    finally:
        back.set()


def land(goal, name, withdraw=False):
    """Have task-complete.py bind the accepted commit and deliver it, or take back a delivery GitHub may still make."""
    helper = completion()
    with goal.locked():  # The last look: what is said from here on meets a delivery already under way.
        part = goal.part(name)
        if not withdraw and part.interrupt():
            return ""
    lands, place, since = part.plan["lands"], part.accepted_place, part.landing.get("unanswered") or now()
    receipt = part.receipt(place)
    try:
        need(receipt, f"the receipt of {place['branch']} is gone")
        local = bool(receipt.get("local_only"))
        withdraw or local or origin(goal)
        with outlasted(goal, part, since):
            result = helper["complete"](argparse.Namespace(
                receipt=str(goal.common / "devlyn-completion" / receipt["id"] / "receipt.json"), operation_id=None,
                local_only=local, writers_stopped=True,
                acceptance=None if receipt.get("acceptance") else str(Path(receipt["worktree"]) / ".devlyn/acceptance.json"),
                # A mode set on the receipt by hand holds; without one it is the project's.
                mode="pr" if not local and (withdraw or lands == "pr") else None))
        status, back = result.get("delivery_status") or result["status"], result.get("rejoin")
        waits = {"PR": "its pull request waits for a person", "PENDING": f"its pull request waits: {result.get('merge_waits') or 'GitHub merges it'}"}
        text = (f"the base moved, and {', '.join(back['files'])} changed on both sides" if back
                else result.get("merge_refused") or waits.get(status, ""))
        fact = {"status": "HELD" if withdraw and status == "PR" else status, "text": text, "pr": result.get("pr"),
                "rejoin": None if withdraw else back, "refused": bool(result.get("merge_refused")) and not back and not withdraw, "unanswered": None}
    except (Exception, SystemExit) as exc:  # Whatever it is, its lead has to hear it, not a log.
        if not part.receipt(place).get("acceptance"):  # Nothing is bound: the finish itself was refused.
            with goal.locked():
                return refuse(goal, part.begun, "failed", line(exc), retry=not isinstance(exc, GoalError))
        fact = {"status": "CLOSED" if withdraw and "closed without merge" in str(exc) else "BLOCKED", "text": line(exc),
                "pr": receipt.get("pr_url"), "rejoin": None, "refused": False, "unanswered": None}
        if part.landing["status"] == "PENDING" and not withdraw and isinstance(exc, helper["CommandFailed"]):
            # Nothing is judged, so it waits as before. An outage ends by itself, and so does this.
            fact.update(status="PENDING", unanswered=since,
                        text=f"its pull request waits and is looked at again by itself; no answer since {clock(since)}: {line(exc)}")
    with goal.locked():
        if any(goal.part(name).landing.get(key) != fact[key] for key in fact):
            goal.record("landing", part=name, attempt=part.attempt, **fact)
        part = goal.part(name)
        if part.landed and (part.pending or part.begun["rev"] != part.rev):
            goal.say("news", f"{name} landed before its last change reached it: a new part carries that change", name)
    stamp = goal.stamp()
    for _ in range(30 if fact["status"] == "PENDING" else 0):
        time.sleep(1)
        if goal.stamp() != stamp and goal.read().part(name).interrupt():
            break
    return ""


def sweep(goal, name):
    """Nothing more is to come, and nobody else removes what the parts worked in: task-complete.py takes the worktrees of their
    results away, with the build folders. What it keeps is written down with its reason, for status to name."""
    left = []
    for part in goal.read().parts:
        with contextlib.suppress(BlockingIOError), contextlib.ExitStack() as hold:
            if part.id != name and part.begun:
                hold.enter_context(shared("platform-support")["file_lock"](part.home / "run.lock"))  # Else a run may be starting there.
            if goal.read().unswept:
                part = goal.part(part.id)
                left += filter(None, (tidy(part, place) for place in part.log if place["event"] == "place"))
                for path in part.home.glob("run-*"):
                    path.unlink(missing_ok=True)
    if all(part.state in ("landed", "dropped") for part in goal.parts):
        for ref in git(goal.common, "for-each-ref", "--format=%(refname)", f"refs/devlyn/goals/{goal.id}/")[1].splitlines():
            git(goal.common, "update-ref", "-d", ref)
    with contextlib.suppress(OSError):
        Path(goal.part(name).place["worktree"]).parents[2].rmdir()  # The folder beside the project, once nobody has a worktree in it.
    with goal.locked():
        if goal.unswept or left:
            goal.record("swept", left=left)
    return ""


def tidy(part, place):
    """Hand one worktree to task-complete.py to remove; what stays there, with the reason, or None. The result that waits on its own
    branch or pull request keeps its worktree."""
    helper, work, receipt = completion(), Path(place["worktree"]), part.receipt(place)
    if part.ends and part.state == "finished" and place["seq"] == part.place["seq"]:
        return None
    try:
        need(not part.request(place), f"its pull request {part.request(place)} is open")
        need(receipt.get("acceptance") or not work.exists(), "its work was never accepted" if receipt else "it was not made for this goal")
        if receipt:
            path = helper["resolve_receipt"](part.goal.common / "devlyn-completion" / receipt["id"] / "receipt.json")
            if receipt.get("delivery") == "COMPLETE":  # Its own landing removed it, or wrote down why not.
                need(not work.exists(), receipt.get("workspace_cleanup", {}).get("reason", "its landing kept it"))
            elif receipt.get("acceptance"):
                with helper["locked_receipt"](path) as owned:
                    helper["cleanup_workspace"](owned, path, warnings=[])
                    branch, sha = "refs/heads/" + owned["branch"], owned["publish_sha"]
                    # The accepted commit stays under its recovery ref; the branch goes once that commit has landed.
                    if (helper["ref_sha"](owned, branch) and not any(row.get("branch") == branch for row in helper["registrations"](owned).values())
                            and any(one.landed and ancestor(part.goal.common, sha, one.accepted["sha"]) for one in part.goal.parts)):
                        helper["gref"](owned, "update-ref", "-d", branch, sha)
    except (GoalError, helper["CompletionError"], OSError, ValueError, KeyError) as exc:
        return {"part": part.id, "worktree": str(work), "why": line(exc)} if work.exists() else None
    return None


def addressed(common, who, target, *, goal_first=False):
    """The goal, and the part of it, that words are for. A name that could mean two things is never guessed: <goal>/<part> is a
    part, <goal>/ the goal. Without a name it is the goal this session leads, else the one at work."""
    known = [goal for goal, broken in goals(common) if not broken]
    wanted, full, inner = (target or "").partition("/")
    goals_named = [(goal, None) for goal in known if goal.id == wanted or not target]
    if inner:
        found = [(goal, inner) for goal, _ in goals_named if goal.part(inner)]
    elif full or goal_first and goals_named:
        found = goals_named
    else:
        found = goals_named + [(goal, target) for goal in known if any(part.id == target for part in goal.parts)]
    for closer in (*(() if target else (lambda goal: goal.led_by(who),)), lambda goal: goal.state in ("working", "stopped")):
        found = [one for one in found if closer(one[0])] or found
    need(found, f"no goal here has a part {target}" if target else "no goal is at work here: do it yourself", "unknown")
    need(len(found) == 1, f"which one? Name it: {', '.join(goal.id + '/' + (part or '') for goal, part in found)}", "unclear")
    return found[0]


def tell(args):
    """Say what became of the words, a line for each part or goal they were for: for a model the sentence, for an app all of it as JSON."""
    said = []
    with told(said, args.target or args.to):
        for goal, name, act in meant(args):
            with told(said, name, goal):
                said += act()
    # Words that came back, since their part landed first, are on record, but nobody does them.
    failed = [one for one in said if one["result"] in ("refused", "unknown") or one["why"] == "landed" and not args.stop]
    for one in said:
        print(json.dumps(one, ensure_ascii=False) if args.json else one["text"], file=sys.stderr if one in failed and not args.json else sys.stdout)
    return int(bool(failed))


@contextlib.contextmanager
def told(said, name, goal=None):
    """The one rule for what fails: only what was decided before anything was written for this part or goal is "refused". After that
    nobody can say how far it came, and it is "unknown". What was said for the others stays said."""
    try:
        yield
    except failures() as exc:
        text, why = reason(exc), getattr(exc, "why", None)
        said.append(became("unknown", f"{name or goal.id}: what became of it is not known: {text}. See {ME} status {goal.id}", name) if goal and goal.wrote
                    else became("refused", text, name, why=why))


def became(result, text, part=None, attempt=None, why=None):
    """What became of words, as data. "result": taken (a run has them), kept (for a run to come), recorded (for its reader to find),
    stopped, refused or unknown; "why" says it closer in one word, where there is more to say."""
    return {"result": result, "part": part, "attempt": attempt, "why": why, "text": text}


def meant(args):
    """Whom the words are for: each goal, the part, and what is then done for it. Nothing is written here."""
    spot = here()
    mark, who = marked(spot), caller(spot)
    if mark:
        need(args.ask or args.note, f"a part gives no orders: {ME} tell --ask \"<question>\", or tell --note \"<words>\" --to <part>")
        goal, name = Goal(spot.common, mark["goal"]).read(), mark["part"]
        need(mark["attempt"] == goal.part(name).attempt, f"{name} goes on in another run: end yours, and change nothing more")
        return [(goal, name, functools.partial(ask, goal, name, args.ask)) if args.ask else (goal, args.to, functools.partial(note, goal, name, args.note, args.to))]
    need(not args.ask, "only a part asks; you are asked")
    if args.owner:
        some = at_work(spot.common) if args.all else [addressed(spot.common, who, args.target, goal_first=True)[0]]
        need(some, "no goal is at work here: do it yourself")
        return [(goal, None, functools.partial(owner, goal, who, args.owner)) for goal in some]
    goal, name = addressed(spot.common, who, args.to if args.note else args.target)
    need(args.note or args.stop or name and args.words, f"tell whom what? {ME} tell <part> \"<words>\"")
    return [(goal, name, functools.partial(led, goal, name, who, args))]


def led(goal, name, who, args):
    """What a session tells that is no part of the goal. Then the one that leads goes on with it and hears what is new."""
    by = "the lead" if goal.led_by(who) else None
    if args.note:
        said = note(goal, by or who["engine"] or "the user", args.note, name)
    elif args.stop:
        said = stop(goal, name)
    else:
        said = order(goal, name, args.words, by or (f"a {who['engine']} session" if who["engine"] else "the user"))
    if take_lead(goal, who):
        advance(goal, fresh=True, but=name)  # Its answer already says what became of that part.
        if not args.json:  # An app shows one answer; what else there is to hear waits for the lead's next command.
            tell_lead(goal, who)
    return said


def order(goal, name, text, by):
    """Give a part words that change its work, and say what became of them."""
    with goal.locked():
        part = goal.part(name)
        need(not part.landed, f"{name} has landed: a new part in the plan carries a change", "landed")
        need(part.state != "dropped", f"{name} was dropped: name it in the plan again", "dropped")
        # They go into the prompt, and a command line has an end, which Windows counts in UTF-16.
        prompt = "".join([text, *(fact["text"] for fact in part.pending)]).encode("utf-16-le", "surrogatepass")
        need(len(prompt) <= 2 * 20000, "too long for a prompt: put it in a file of the project and say where", "long")
        word = goal.say("order", text, by, name)["id"]
    return [carried(goal, name, word)]


def carried(goal, name, word):
    """Wait until a run has these words, or nobody is there to take them."""
    deadline, tries, trouble = time.monotonic() + 120, 0, ""
    while time.monotonic() < deadline:
        part = goal.read().part(name)
        taken = next((fact for fact in part.log if fact["event"] == "taken" and word in fact["ids"]), None)
        if taken:
            return became("taken", f"{name}: {'started' if taken['attempt'] == 1 else 'resumed'} with it, run {taken['attempt']}, {clock(taken['at'])}",
                          name, taken["attempt"])
        if word not in [fact["id"] for fact in part.pending]:
            return became("recorded", f"{name}: landed before your words reached it; a new part in the plan carries them", name, why="landed")
        if not part.held:
            if part.unmet():
                return became("kept", f"{name}: waits for {', '.join(part.unmet())}; your words are kept for the brief it starts with", name, why="waits")
            if tries == 2:
                break
            tries += 1
            try:  # What started from it has to hear of it too: a delivery made from it may still be under way.
                launch(goal, [one.id for one in goal.parts if one.id == name or one.due()])
            except failures() as exc:
                trouble = str(exc)
        time.sleep(0.1)
    part = goal.read().part(name)
    return became("kept", f"{name}: your words are kept for its next run, and nobody has taken them yet: {trouble or line(part.standing[2]) or part.state}",
                  name, why="untaken")


def stop(goal, name):
    """End the runs of a part, or of the whole goal, and keep their work. The whole goal is one fact: no crash stops half of it."""
    with goal.locked():
        need(not name or not goal.part(name).landed, f"{name} has landed: nothing of it runs", "landed")
        names = [part.id for part in goal.parts if part.id == (name or part.id) and part.state not in ("landed", "dropped")]
        before = {part.id: part.state for part in goal.parts}
        goal.record("stop", parts=names)
    launch(goal, [part.id for part in goal.parts if part.due(fresh=part.id in names)])  # To end what no keeper ends, and take deliveries back.
    deadline = time.monotonic() + 90
    while any(part.held for part in goal.read().parts if part.id in names) and time.monotonic() < deadline:
        time.sleep(0.2)
    said = []
    for part in (part for part in goal.read().parts if part.id in names):  # Anew: a keeper's last word comes just before it lets go.
        result, why, text = (
            ("recorded", "ending", "is still being ended; see status") if part.held else
            ("recorded", "landed", "landed before it could be stopped") if part.landed else
            ("recorded", "unproven", "told to stop, but its run cannot be shown to have ended: look for what still uses " + part.place["worktree"])
            if part.loose else
            ("stopped", "open", f"stopped, but its pull request could not be taken back, and GitHub may merge it: {part.landing['text']}")
            if part.outdated else
            ("stopped", None, f"run ended {clock(now())}, work kept" if before[part.id] == "working" else "stopped, work kept"))
        said.append(became(result, f"{part.id}: {text}", part.id, part.attempt or None, why))
    return said or [became("stopped", "nothing of it runs", why="nothing")]


def owner(goal, who, text):
    """Write the user's words down verbatim, and for a goal another session leads, for that lead to hear."""
    with goal.locked():
        mine = goal.led_by(who)
        goal.renew(goal.hear([text], who, tell=not mine))
        goal.write()
        gone = lives(goal.plan["lead"], processes()) is False
    launch(goal, [part.id for part in goal.parts if part.outdated and part.due()])
    why, text = (
        ("yours", f"You lead it: if they change a part, {ME} plan <file> with that part changed.") if mine else
        ("now", "Its lead is waiting and gets them now.") if goal.waited_for else
        ("gone", f"Its lead's session is gone: nobody gets them until a session goes on with the goal ({ME} status {goal.id} --wait).") if gone else
        ("later", "Its lead is not waiting: it gets them at its next goal.py command."))
    return [became("recorded", f"{goal.id}: recorded as the user's words. {text}", why=why)]


def ask(goal, name, text):
    with goal.locked():
        goal.say("ask", text, name, name)
    return [became("recorded", f"asked; your lead {'is' if goal.waited_for else 'is not'} waiting. Commit what is done and end your run: "
                               "you are resumed with the answer.", name)]


def note(goal, by, text, name):
    need(name, "for which part? --to <part>")
    with goal.locked():
        part = goal.part(name)
        readers = [one.id for one in goal.parts if one.state not in ("landed", "dropped") and (
            one.id == name and part.state != "finished" or one.joins and name in upstream(goal.live(), one.id))]
        need(readers, f"nobody would read it: {name} is {part.state}")
        goal.say("note", text, by, name)
    return [became("recorded", f"noted: {' and '.join(readers)} read{'s' if len(readers) == 1 else ''} it in the next brief; nobody is woken.", name)]


def show(goal):
    """A goal in one line for each part, and what to do about it."""
    rows = [f"goal {goal.id} · rev {goal.plan['rev']} · {goal.state} · \"{line(goal.plan['words'][0]['text'], 120)}\""]
    width = max(len(part.id) for part in goal.parts) if goal.parts else 0
    for part in goal.parts:
        state, kind, text, parts, since = part.standing
        quiet = time.time() - part.sign()
        about = {"working": f"run {part.attempt}" + (f", no sign for {int(quiet // 60)} min" if quiet > QUIET else ""),
                 "waiting": (f"for {', '.join(parts)}" if parts else f"for disk space: {line(text)}" if kind == "disk" else
                             "starts with its lead's next command"),
                 "stopped": {"question": f"asks: \"{line(text, 1000)}\"", "stopped": text}.get(kind, f"{kind}: {line(text)}"),
                 "finished": line(text) or ("about to land" if part.plan["lands"] else "supplied")}.get(state, "")
        if state == "stopped":
            about += f"   {'answer' if kind == 'question' else 'go on'}: {ME} tell {part.id} \"<words>\""
        rows.append(f"{part.id:<{width}}  {state:<8}  {clock(since)}  {about}".rstrip())
        if state in ("finished", "landed") and part.accepted:
            rows += [f"{'':<{width}}    {row}" for row in part.accepted["text"].splitlines()]
            rows += [f"{'':<{width}}    {part.bound['pr_url']}"] if part.bound.get("pr_url") else []
        rows += [f"{'':<{width}}    {row}" for row in part.unwanted()]
    rows += ["decided: " + " ".join(in_force(goal.plan))] if goal.plan["decisions"] else []
    if goal.state == "done":
        ends = [part for part in goal.parts if part.ends]
        waits = any(part.state == "finished" and part.plan["lands"] for part in ends)
        rows.append("done. The result: " + "; ".join(
            f"{part.id} has landed" if part.state == "landed" else f"{part.id} waits for a person at {part.bound['pr_url']}" if part.plan["lands"] else
            f"{part.id} is on {part.accepted['branch']}" for part in ends)
            + (". Report; there is nothing to bring in before that." if waits else ". Bring it in and report, as task-completion.md says."))
        left = {one["worktree"]: one["why"] for fact in goal.log if fact["event"] == "swept" for one in fact["left"]}
        rows += [f"not removed: {path}, because {why}" for path, why in left.items() if Path(path).exists()]
    elif goal.state == "working":
        rows.append(f"next: {ME} status --wait")
    return "\n".join(rows)


def concerns(goal, lead):
    """What whoever waits has to hear, each with a key so that it hears it once; what was said to the lead only the lead."""
    yield from goal.untold() if lead else ()
    for part in goal.parts:
        state, kind, text, _, since = part.standing
        running = part.begun and not part.ended
        unanswered = part.landing.get("unanswered") if part.held and not running else None
        if state == "stopped":
            yield f"{part.id}/{part.attempt}/{kind}", f"{part.id} {'asks' if kind == 'question' else 'stopped'}"
        elif state == "landed":
            yield f"{part.id}/landed", f"{part.id} landed"
        elif state == "finished" and part.landing["status"] in ("PR", "BLOCKED") and not unanswered:
            yield f"{part.id}/{part.attempt}/{text}", f"{part.id} is finished and not landed: {line(text)}"
        if unanswered and age(unanswered) > QUIET:
            yield f"{part.id}/{part.attempt}/unanswered/{unanswered}", f"{part.id} got no answer for {QUIET // 60} minutes: {line(part.landing['text'])}"
        if part.held and running and time.time() - part.sign() > QUIET:
            yield f"{part.id}/{part.attempt}/quiet", f"{part.id} gave no sign for {QUIET // 60} minutes; words end its run and resume it with them"
    if goal.state == "done":
        yield f"done/{goal.plan['rev']}", "everything is finished"


def wait(goal, who, named):
    """Return on the first thing that concerns the lead, and at once when nothing runs that could bring one. A goal whose lead is
    gone is led by whoever waits for it by its name."""
    mine, fresh, looked, stamp = take_lead(goal, who, named), True, 0, None
    seen = set() if mine else {key for key, _ in concerns(goal, mine)}
    with contextlib.ExitStack() as stack:
        with contextlib.suppress(BlockingIOError):  # The lead waits twice: one of them is enough to say that it waits.
            stack.enter_context(shared("platform-support")["file_lock"](goal.home / "wait.lock")) if mine else None
        while True:
            # A keeper that dies writes nothing, so the record is also looked at when it has not changed.
            if stamp != goal.stamp() or time.monotonic() - looked > 10:
                stamp, looked = goal.stamp(), time.monotonic()
                if mine:
                    advance(goal, fresh)
                    fresh = False
                with goal.locked():
                    told = {key for fact in goal.log if fact["event"] == "told" for key in fact["keys"]} | seen
                    news = [one for one in concerns(goal, mine) if one[0] not in told]
                    if news or goal.state != "working":
                        print("\n".join([*(text for _, text in news), show(goal)]), flush=True)
                        if mine and news:
                            goal.record("told", keys=[key for key, _ in news])
                        return
            time.sleep(1)


def described(goal, table):
    """A goal as the app reads it: schema 1, where a reader ignores what it does not know."""
    plan, lead = goal.plan, goal.plan["lead"]
    return {"id": goal.id, "state": goal.state, **{key: plan[key] for key in ("rev", "createdAt", "words", "decisions")},
            "lead": {**lead, "alive": lives(lead, table), "waiting": goal.waited_for}, "parts": [described_part(part) for part in goal.parts]}


def described_part(part):
    state, kind, text, others, since = part.standing
    ran, run = part.of("started", part.attempt) or {}, None
    if part.begun:
        talks = [fact["talk"] for fact in talked(part) if fact["attempt"] == part.attempt]
        sign = datetime.datetime.fromtimestamp(part.sign(), datetime.timezone.utc).isoformat(timespec="seconds")
        run = {"attempt": part.attempt, **{key: ran.get(key) for key in ("engine", "model", "pid", "birth")},
               "conversation": talks[-1] if talks else None, "worktree": part.place["worktree"] if part.place else None,
               "alive": part.held, "lastSign": sign}
    return {**{key: part.plan[key] for key in ("id", "title", "outcome", "needs", "lands", "rev")}, "state": state, "since": since, "run": run,
            "cause": {"kind": kind, "parts": others, "text": text} if state in ("waiting", "stopped") else None,
            "result": part.accepted["text"] if part.accepted and state in ("finished", "landed") else None,
            "pr": part.bound.get("pr_url")}


def status(args):
    need(not (args.json and args.wait), "status --json shows and status --wait waits: one of them")
    spot = here()
    who = None if args.json else caller(spot)
    if args.wait:
        return wait(addressed(spot.common, who, args.goal, goal_first=True)[0], who, bool(args.goal))
    found = [(goal, broken) for goal, broken in goals(spot.common, every=args.all or bool(args.goal)) if args.goal in (None, goal.id)]
    if args.json:
        table = processes()
        here_now = [{**{key: entry[key] for key in entry if key != "path"}, "alive": lives(entry, table)} for entry in entries(spot.common)]
        return print(json.dumps({"schema": 1, "goals": [described(goal, table) for goal, broken in found if not broken],
                                 "entries": [entry for entry in here_now if entry["alive"] is not False]}, ensure_ascii=False))
    need(found or not args.goal, f"there is no goal {args.goal} here")
    for goal, broken in found:
        print(broken or "\n".join([*(text for _, text in (goal.untold() if goal.led_by(who) else ())), show(goal), ""]))
    print("" if found else "no goal is at work here", end="" if found else "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    actions = parser.add_subparsers(dest="action", required=True, metavar="begin|plan|tell|status")
    maybe, flag = {"nargs": "?"}, {"action": "store_true"}
    for verb, about, options in (
            ("begin", "who builds, who reviews, who else writes here; in a part's folder its brief", {"--engine": {"help": "this CLI", "type": str.lower}}),
            ("plan", "check a division and start it, or change it", {
                "file": maybe, "--form": {**flag, "help": "print the form of a plan"},
                "--asked": {**flag, "help": "the user's own words ask for parallel work: the sizes do not decide"}}),
            ("tell", "give a part words, stop it, or record the user's words", {
                "target": {**maybe, "metavar": "part", "help": "a part, or <goal>/<part>"}, "words": maybe,
                "--stop": {**flag, "help": "end the run of this part, or of the whole goal, and keep its work"},
                "--owner": {"metavar": "WORDS", "help": "the user's words, verbatim"}, "--all": {**flag, "help": "with --owner: for every goal"},
                "--ask": {"metavar": "QUESTION", "help": "from a part: ask the lead, then end your run"},
                "--note": {"metavar": "WORDS", "help": "something a part should know; wakes nobody"}, "--to": {"metavar": "PART"},
                "--json": {**flag, "help": "say what became of the words as data"}}),
            ("status", "how each part stands", {
                "goal": maybe, "--wait": {**flag, "help": "return on the first thing that concerns the lead"}, "--json": flag,
                "--all": {**flag, "help": "also what is long over"}}),
            ("keep", "", {"common": {}, "goal": {}, "part": {}})):
        action = actions.add_parser(verb, **({"help": about} if about else {}))
        for name, option in options.items():
            action.add_argument(name, **option)
    args = parser.parse_args()
    try:
        return {"begin": begin, "plan": plan, "tell": tell, "status": status, "keep": keep}[args.action](args) or 0
    except failures() as exc:
        print(reason(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    shared("platform-support")["configure_utf8"]()
    sys.exit(main())

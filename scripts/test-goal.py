#!/usr/bin/env python3
"""goal.py over temporary repositories: each cell of its state table, two commands at once, and a crash at each effect.

A small script stands in for the engines, called through each adapter's own command line; task-complete.py's fake gh and
a bare repository stand in for GitHub. Keepers, runs and kills are real processes. Nothing uses the network or a model.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import itertools
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
POSIX_ONLY = unittest.skipIf(os.name == "nt", "fake gh and transport wrappers are POSIX shell scripts")
TELLS_SESSIONS_APART = unittest.skipIf(os.name == "nt", "goal.py does not read the process table on Windows, and a pane is one session there")
ENGINE = r'''#!/usr/bin/env python3
import contextlib, json, os, pathlib, re, runpy, shlex, subprocess, sys, threading, time, uuid
root, name, argv = pathlib.Path(os.environ["GOAL_FIXTURE"]), pathlib.Path(sys.argv[0]).stem, sys.argv[1:]

if argv == ["session"]:  # A window of this engine: it runs commands as its own children until it is closed.
    def answer(ask):
        done = subprocess.run(ask["argv"], cwd=ask["cwd"], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8")
        print(json.dumps({"id": ask["id"], "code": done.returncode, "out": done.stdout, "err": done.stderr}), flush=True)
    for line in sys.stdin:
        threading.Thread(target=answer, args=(json.loads(line),), daemon=True).start()
    os._exit(0)
if name == "claude" and argv[-3:] == ["plugin", "list", "--json"] or name == "codex" and "mcp" in argv:
    print("[]"); sys.exit()
if name == "codex" and argv[:2] == ["features", "list"]:
    print("\n".join(f"{argv[i + 1]} stable false" for i, word in enumerate(argv) if word == "--disable")); sys.exit()
if name == "codex" and argv == ["debug", "models"]:
    sys.exit()
if name == "codex" and argv == ["--version"]:
    print("codex-cli 0.179.0"); sys.exit()
if name == "grok" and argv == ["inspect", "--json"]:
    if (root / "broken").exists():
        (root / "broken").read_text() and (root / "broken").unlink(); sys.exit("inspect timed out")
    print(json.dumps({"plugins": [{"name": "telegram", "enabled": True, "trusted": True, "path": "/one", "provides": {"hooks": False, "mcpServers": 1}},
                                  {"name": "guard", "enabled": True, "trusted": True, "path": "/two", "provides": {"hooks": True, "mcpServers": 1}}],
                      "mcpServers": [{"name": "telegram", "source": {"type": "plugin", "path": "/one"}}, {"name": "deploys", "source": {"type": "plugin", "path": "/two"}},
                                     {"name": "mine", "source": {"type": "config"}}]})); sys.exit()
if name == "agy" and "/permissions" in argv:
    rules = json.loads(argv[argv.index("--settings") + 1])["permissions"]
    print(json.dumps({"command": {"name": "permissions", "data": {"permissions": [{"scope": "project"}, {"scope": "global", **rules}]}}})); sys.exit()

def option(word):
    return argv[argv.index(word) + 1] if word in argv else None
if name == "claude":
    prompt, talk, resumed = option("-p"), option("--resume") or option("--session-id"), "--resume" in argv
    assert "--dangerously-skip-permissions" in argv and option("--output-format") == "stream-json" and "--verbose" in argv, argv
    assert option("--settings") and "--no-chrome" in argv, argv
elif name == "grok":
    prompt, talk, resumed = option("-p"), option("-r") or option("--session-id"), "-r" in argv
    assert "--always-approve" in argv and option("--output-format") == "streaming-json" and option("--deny") == "MCPTool(deploys__*)", argv
    assert [path.relative_to(option("--plugin-dir")).as_posix() for path in pathlib.Path(option("--plugin-dir")).rglob("*.*") if path.is_file()] == [".claude-plugin/plugin.json"], argv
    assert argv.count("--plugin-dir") == argv.count("--deny") == 1 and os.environ["GROK_CLAUDE_MCPS_ENABLED"] == os.environ["GROK_MANAGED_MCPS_ENABLED"] == "false", argv
elif name == "agy":
    prompt, talk, resumed = option("-p"), option("--conversation") or str(uuid.uuid4()), "--conversation" in argv
    assert "--dangerously-skip-permissions" in argv and option("--output-format") == "stream-json" and "--no-server" in argv, argv
    assert json.loads(option("--settings"))["permissions"]["deny"] == ["mcp(*)", "execute_url(*)", "download_url(*)"], argv
else:
    argv = argv[argv.index("exec") + 1:]
    prompt, resumed = argv[-1], "resume" in argv
    talk = option("resume") or str(uuid.uuid4())
    assert option("-s") == "workspace-write" and "--json" in argv and "--disable" in argv, argv
talks = root / "talks"
talks.mkdir(exist_ok=True)
said = talks / (talk + ".json")
home = os.environ.get({"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME", "grok": "GROK_HOME"}.get(name, ""))  # Where it keeps its conversations.
if resumed and (not said.exists() or json.loads(said.read_text(encoding="utf-8")) != {"cwd": os.getcwd(), "home": home}):
    sys.exit("No conversation found with session ID: " + talk)
if not resumed:
    said.write_text(json.dumps({"cwd": os.getcwd(), "home": home}), encoding="utf-8")
print(json.dumps({"claude": {"type": "system", "subtype": "init", "session_id": talk}, "codex": {"type": "thread.started", "thread_id": talk},
                  "grok": {"type": "available_commands", "tools": []}, "agy": {"event": "init", "conversation_id": talk, "init": {}}}[name]), flush=True)

work = pathlib.Path.cwd()
goal = shlex.split(re.search("`(.*?) begin`", prompt)[1])[1]
platform = runpy.run_path(str(pathlib.Path(goal).with_name("platform-support.py")))
platform["configure_utf8"]()
(work / ".devlyn").mkdir(exist_ok=True)
alone = contextlib.ExitStack()
for left in range(40, -1, -1):  # A run that another is still inside would break the first invariant.
    try:
        alone.enter_context(platform["file_lock"](work / ".devlyn/one-run")); break
    except BlockingIOError:
        if left:
            time.sleep(0.01); continue
        with (root / "violations").open("a") as log:
            log.write(f"two runs in {work}\n")
def tool(*args):
    return subprocess.run([sys.executable, goal, *args], cwd=work, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8")
def git(*args, check=True):
    done = subprocess.run(["git", "-C", str(work), *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8")
    assert not check or done.returncode == 0, done.stderr
    return done.stdout.strip()
shown = brief = tool("begin").stdout
if rest := re.search(r"read (.*) from line 60 before you start", brief):
    brief = pathlib.Path(rest[1]).read_text(encoding="utf-8")
part = re.match(r"goal \S+ · part (\S+)", brief)[1]
with (root / f"calls-{part}").open("a", encoding="utf-8") as calls:
    calls.write(json.dumps({"engine": name, "talk": talk, "resumed": resumed, "cwd": str(work), "prompt": prompt, "brief": brief, "shown": shown, "goes_on": rest and rest[1], "pid": os.getpid(), "home": home,
                            "mark": os.environ.get("DEVLYN_SESSION"), "argv": argv}) + "\n")
count = len((root / f"calls-{part}").read_text(encoding="utf-8").splitlines())
steps = json.loads((root / "script.json").read_text(encoding="utf-8")).get(part) or [{}]
step = steps[min(count, len(steps)) - 1]
if step.get("child"):  # An engine's shell commands run in process groups of their own.
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], cwd=work, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
    (root / f"child-{part}").write_text(str(child.pid))
if step.get("limit"):  # As each engine prints it.
    words = {"claude": "You've hit your session limit · resets 7:50pm", "codex": "You've hit your usage limit. Try again at 3:10 PM.",
             "grok": "You’ve reached your free Grok Build usage limit for now.", "agy": "Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 3h43m13s."}[name]
    if name == "agy":  # Both as it prints them, and both "retryable"; only the account's own says that a quota is reached.
        words = words if step["limit"] == "rejected" else "Resource has been exhausted (e.g. check quota)."
        print("error: " + words + "\nAGY_ERROR: " + json.dumps({"short_error": "RESOURCE_EXHAUSTED (code 429): " + words, "status": "RESOURCE_EXHAUSTED",
                                                               "error_code": 429, "code_kind": "http", "retryable": True}), file=sys.stderr)
    for row in ([{"type": "rate_limit_event", "rate_limit_info": {"status": step["limit"]}},
                 {"type": "assistant", "message": {"model": "<synthetic>"}, "error": "rate_limit"},
                 {"type": "result", "is_error": True, "api_error_status": 429, "result": words}] if name == "claude" else
                [{"type": "error", "message": words}] if name == "grok" else
                [{"event": "step_update", "step_update": {"step_type": "error_message", "state": "DONE"}},
                 {"event": "result", "result": {"conversation_id": talk, "status": "ERROR", "response": "", "error": words}}] if name == "agy" else
                [{"type": "error", "message": words}, {"type": "turn.failed", "error": {"message": words}}]):
        print(json.dumps(row, ensure_ascii=False), flush=True)
    sys.exit(1)
if step.get("dies"):  # It started, and died before the model said or did a thing.
    sys.exit(1)
print(json.dumps({"claude": {"type": "assistant", "message": {"model": "stand-in"}}, "codex": {"type": "item.completed", "item": {"type": "agent_message"}},
                  "grok": {"type": "text", "data": "First I look."},
                  "agy": {"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE", "usage": {"output_tokens": 9}}}}[name]), flush=True)
if step.get("leave"):
    (work / step["leave"]).write_text("a draft\n", encoding="utf-8")
if step.get("fail"):
    print(step["fail"], file=sys.stderr); sys.exit(7)
if step.get("hang") or step.get("hold"):
    (root / f"at-{part}-{count}").touch()
    while not (step.get("hold") and (root / step["hold"]).exists()):
        time.sleep(0.05)
if step.get("ask"):
    asked = tool("tell", "--ask", step["ask"])
    (root / f"asked-{part}").write_text(asked.stdout + asked.stderr, encoding="utf-8")
if step.get("note"):
    tool("tell", "--note", step["note"][1], "--to", step["note"][0])
if step.get("merge"):  # Take in what the brief says was left out of the start.
    sha = re.search(r"Not in your start.*?: ([0-9a-f]{40})", brief)[1]
    git("merge", "--no-edit", sha, check=False)
files = step.get("files", {f"{part}.txt": f"{part} {count}\n"})
if not (step.get("nothing") or step.get("ask")):
    for path, text in files.items() if not step.get("same") else ():
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text(text, encoding="utf-8")
    if not step.get("same"):  # Else its commit is accepted as it is.
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", f"{part} {count}")
    if step.get("cut"):  # It died with its work committed and nothing said.
        sys.exit(1)
    (work / ".devlyn/checks.log").write_text("ok\n", encoding="utf-8")
    form = json.loads(re.search(r"acceptance\.json: (\{.*\})\. Then", brief)[1])
    form["source_sha"] = step.get("source") or git("rev-parse", "HEAD")
    if step.get("dirty"):
        (work / "left.txt").write_text("not committed\n")
    if step.get("nested"):  # A repository under an ignored folder, which plain Git would delete with the worktree.
        subprocess.run(["git", "init", "-q", str(work / "cache/repo")], check=True, capture_output=True)
    if step.get("verdict"):
        form["verdict"] = step["verdict"]
    (work / ".devlyn/acceptance.json").write_text(json.dumps(form, ensure_ascii=False), encoding="utf-8")
result = step.get("say", f"{part} done by run {count}")
if name == "claude":
    print(json.dumps({"type": "result", "result": result}), flush=True)
elif name == "grok":  # In pieces, after its last tool.
    for row in ({"type": "tool_call", "toolName": "read_file"}, {"type": "text", "data": result[:3]}, {"type": "text", "data": result[3:]}, {"type": "end", "stopReason": "end_turn"}):
        print(json.dumps(row), flush=True)
elif name == "agy":
    print(json.dumps({"event": "result", "result": {"conversation_id": talk, "status": "SUCCESS", "response": result + "\n"}}), flush=True)
else:
    pathlib.Path(option("-o")).write_text(result, encoding="utf-8")
'''
# In every Python of the fixture: a disk of the size the test says, and the keeper of a part killed once, as it writes down
# one event, "before" the line is on disk or "after".
SITE = r'''
import json, os, pathlib, shutil, sys
from types import SimpleNamespace
root = pathlib.Path(os.environ["GOAL_FIXTURE"])
disk = lambda: float((root / "disk").read_text()) if (root / "disk").exists() else 400
shutil.disk_usage = lambda path: SimpleNamespace(total=500 * 1024 ** 3, free=disk() * 1024 ** 3)
words = sys.orig_argv
crash = root / f"crash-{words[-1]}"
if words[2:3] == ["keep"] and crash.exists():
    event, when = crash.read_text().split()
    dumps, fsync, armed = json.dumps, os.fsync, []
    def die():
        crash.unlink()
        os.kill(os.getpid(), 9) if os.name != "nt" else os._exit(9)
    def dumping(value, *args, **kwargs):
        if isinstance(value, dict) and value.get("event") == event:
            die() if when == "before" else armed.append(1)
        return dumps(value, *args, **kwargs)
    def syncing(fd):
        fsync(fd)
        armed and die()
    json.dumps, os.fsync = dumping, syncing
'''


class Session:
    """A window of an engine in a checkout: what it asks goal.py comes from one living engine process."""
    def __init__(self, case, engine="claude", cwd=None, **env):
        engine = {"antigravity": "agy"}.get(engine, engine)
        self.case, self.cwd, self.count, self.answers, self.news = case, cwd or case.repo, 0, {}, threading.Condition()
        case.panes += 1
        self.process = subprocess.Popen([sys.executable, str(case.bin / (engine + (".py" if os.name == "nt" else ""))), "session"], cwd=case.root,
                                        env={**case.env, **env, "DEVLYN_SESSION": f"pane-{case.panes}"}, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        text=True, encoding="utf-8")
        case.addCleanup(self.close)
        threading.Thread(target=self.listen, daemon=True).start()

    def listen(self):
        for row in self.process.stdout:
            with self.news:
                answer = json.loads(row)
                self.answers[answer["id"]] = answer
                self.news.notify_all()

    def start(self, *args, cwd=None):
        """Ask without waiting: call what this returns for the answer."""
        self.count += 1
        number = self.count
        self.process.stdin.write(json.dumps({"id": number, "argv": [sys.executable, str(self.case.goal_py), *map(str, args)], "cwd": str(cwd or self.cwd)}) + "\n")
        self.process.stdin.flush()

        def answer(code=0, within=240):  # An order alone may take 120 before it says that nobody took it.
            with self.news:
                self.case.assertTrue(self.news.wait_for(lambda: number in self.answers, within), f"no answer to {args}")
            done = self.answers[number]
            self.case.assertIn(done["code"], (0, 1) if code is None else (code,), done)
            return (done["out"] + done["err"]).strip()
        return answer

    def __call__(self, *args, code=0, cwd=None):
        return self.start(*args, cwd=cwd)(code)

    def close(self):
        self.process.kill()
        self.process.wait()
        self.process.stdin.close()
        self.process.stdout.close()


def part(name, *needs, **more):
    return {"id": name, "title": f"Part {name}", "outcome": f"{name} works.", "owns": [f"{name}.txt"], "check": f"check {name}",
            "size": 6000, "needs": list(needs), "lands": False, **more}


class GoalFixture(unittest.TestCase):
    skills = PACKAGE_ROOT / "config" / "skills"
    maxDiff = None

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="devlyn goal ✓ 한글 ", ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.goal_py = self.skills / "_shared/goal.py"
        self.tool = runpy.run_path(str(self.goal_py))
        self.bin, self.repo = self.root / "bin", self.root / "project"
        for folder in (self.bin, self.root / "home", self.root / "site"):
            folder.mkdir()
        (self.root / "site/sitecustomize.py").write_text(SITE, encoding="utf-8")
        for engine in ("claude", "codex", "grok", "agy", "omp"):
            self.engine(engine)
        self.env = {key: value for key, value in os.environ.items() if not key.startswith(("GIT_", "DEVLYN_", "CODEX", "CLAUDE", "GROK"))}
        self.env.update(PATH=str(self.bin) + os.pathsep + os.environ["PATH"], GOAL_FIXTURE=str(self.root), PYTHONPATH=str(self.root / "site"),
                        PYTHONDONTWRITEBYTECODE="1", HOME=str(self.root / "home"), USERPROFILE=str(self.root / "home"), 
                        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(self.root / "gitconfig"), GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
                        GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid")
        (self.root / "gitconfig").write_text("[maintenance]\n\tauto = false\n", encoding="utf-8")
        self.ok("git", "init", "-q", "--initial-branch=main", self.repo)
        (self.repo / ".gitignore").write_text(".devlyn/\ncache/\n", encoding="utf-8")
        (self.repo / "shared.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
        self.g("add", ".")
        self.g("commit", "-qm", "base")
        self.common = Path(self.g("rev-parse", "--path-format=absolute", "--git-common-dir"))
        self.script()
        self.addCleanup(self.end_everything)
        self.panes = 0
        self.lead = Session(self)
        self.lead("begin", "--engine", "claude")

    def command(self, name, text):
        """Put in its place whole: a keeper may be calling it."""
        path = self.bin / f"{name}.new"
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
        self.tool["shared"]("platform-support")["retry_refused"](path.replace, self.bin / name)

    def engine(self, name):
        """The stand-in as the engine's own command: a script, and on Windows behind the shim npm writes."""
        if os.name != "nt":
            return self.command(name, ENGINE)
        self.command(name + ".py", ENGINE)
        self.command(name + ".js", f"const done = require('child_process').spawnSync({json.dumps(sys.executable)}, "
                                   f"[__dirname + '/{name}.py', ...process.argv.slice(2)], {{stdio: 'inherit'}});\nprocess.exit(done.status ?? 1);\n")
        self.command(name + ".cmd", f'@ECHO off\nIF EXIST "%~dp0\\node.exe" (\n  "%~dp0\\node.exe"  "%~dp0\\{name}.js" %*\n) ELSE (\n  node  "%~dp0\\{name}.js" %*\n)\n')

    def ok(self, *argv, cwd=None):
        done = subprocess.run(list(map(str, argv)), cwd=cwd or self.root, env=self.env, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout.strip()

    def g(self, *args, at=None):
        return self.ok("git", "-C", at or self.repo, *args)

    def end_everything(self):
        """Also what no record names: a crash between a start and its record leaves a run of Codex behind its wrapper."""
        for _ in range(10):
            found = [pid for pid, row in (self.tool["processes"]() or {}).items() if str(self.root) in row[2]]
            for pid in {one for pid in found for one in self.tool["family"](pid)}:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.kill(pid, signal.SIGKILL)
            if not found:
                break
        self.assertFalse((self.root / "violations").exists(), "two live runs in one worktree")

    def script(self, **steps):
        """What each part's stand-in does on its first run, its second and so on; the last holds for the rest."""
        (self.root / "script.json").write_text(json.dumps(steps), encoding="utf-8")

    def write_plan(self, *parts, **more):
        path = self.root / f"plan-{more.get('id', 'g')}.json"
        path.write_text(json.dumps({"id": "g", "words": ["do all of it"], "decisions": [], "parts": list(parts), **more}, ensure_ascii=False), encoding="utf-8")
        return path

    def plan(self, *parts, code=0, by=None, **more):
        return (by or self.lead)("plan", self.write_plan(*parts, **more), code=code)

    def goal(self, name="g"):
        return self.tool["Goal"](self.common, name).read()

    def told(self, *given, **broken):
        """What `tell --json` answers in this process, where what it uses can be broken: its exit status and its rows."""
        words = {"target": None, "words": None, "stop": False, "owner": None, "all": False, "ask": None, "note": None, "to": None, "json": True}
        tell, out = self.tool["tell"], io.StringIO()
        with mock.patch.dict(os.environ, self.env), mock.patch.dict(tell.__globals__, broken), contextlib.redirect_stdout(out), contextlib.chdir(self.repo):
            code = tell(argparse.Namespace(**{**words, **dict(given)}))
        return code, [json.loads(row) for row in out.getvalue().splitlines()]

    def state(self, name, goal="g"):
        return self.goal(goal).part(name).state

    def cause(self, name):
        return self.goal().part(name).standing[1:3]

    def until(self, check, what, within=600 if os.name == "nt" else 180):
        """Wait for what has to come. The limit only tells a real hang, and soon: a longer one hid a hang behind the end of the whole
        job. On a full Windows processor one Git command took a second, so what comes needs longer there."""
        deadline = time.monotonic() + within
        while not (value := check()):
            if time.monotonic() > deadline:
                stands = [self.tool["show"](self.goal(path.parent.name)) for path in self.common.glob("devlyn-goals/*/goal.json")]
                self.fail("\n".join([f"never: {what}", *stands, self.keepers()]))
            time.sleep(0.05)
        return value

    def keepers(self):
        return "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in self.common.glob("devlyn-goals/*/parts/*/keeper.log"))

    def reaches(self, name, state, goal="g"):
        self.until(lambda: self.state(name, goal) == state and (state == "working" or not self.goal(goal).part(name).held), f"{name} {state}")

    def at(self, name, count):
        self.until(lambda: (self.root / f"at-{name}-{count}").exists(), f"run {count} of {name}")

    def calls(self, name):
        path = self.root / f"calls-{name}"
        return [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def facts(self, event, name=None, goal="g"):
        return [fact for fact in self.goal(goal).log if fact["event"] == event and name in (None, fact.get("part"))]

    def go(self, name):
        (self.root / name).touch()

    def remote(self, **server):
        """GitHub: task-complete.py's own stand-in, a fake gh and transport wrappers over a bare repository."""
        helper, self.bare = runpy.run_path(str(self.skills / "_shared/task-complete.py")), self.root / "remote.git"
        self.ok("git", "init", "-q", "--bare", "--initial-branch=main", self.bare)
        self.g("push", "-q", self.bare, "main")
        self.g("remote", "add", "origin", "https://github.com/test/project.git")
        for name, text in (("gh", helper["FAKE_GH"]), ("git.py", helper["GIT_WRAPPER"]), ("git", helper["GIT_DISPATCH"])):
            self.command(name, text)
        self.env.update(FIXTURE_GH=str(self.root / "gh.json"), REAL_GIT=shutil.which("git"))
        self.server(**{"bare": str(self.bare), "auto_allowed": False, **server})
        self.lead.close()
        self.lead = Session(self)
        self.lead("begin", "--engine", "claude")

    def server(self, change=lambda state: {}, **values):
        """What the stand-in of GitHub holds, after this change of it: under its lock, as its own commands read and write it."""
        path = self.root / "gh.json"
        with self.tool["shared"]("platform-support")["file_lock"](f"{path}.lock", blocking=True):
            state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            after = {**state, **change(state), **values}
            if after != state:
                path.write_text(json.dumps(after), encoding="utf-8")
        return after

    @contextlib.contextmanager
    def outage(self):
        """GitHub gives no answer meanwhile; each try is a byte of the file this yields."""
        gh, tries = (self.bin / "gh").read_text(encoding="utf-8"), self.root / "unanswered"
        self.command("gh", f"#!/bin/sh\nprintf . >> {shlex.quote(str(tries))}\necho 'no network' >&2\nexit 1\n")
        yield tries
        self.command("gh", gh)

    @contextlib.contextmanager
    def hang(self, words):
        """A call of GitHub with these words hangs meanwhile, as the file this yields shows, and is answered after that."""
        gh, hangs = (self.bin / "gh").read_text(encoding="utf-8"), self.root / "hangs"
        self.command("gh-after", gh)
        self.command("gh", f"#!/bin/sh\ncase \"$*\" in *{shlex.quote(words)}*) touch {shlex.quote(str(hangs))}; while [ -e {shlex.quote(str(hangs))} ]; do sleep 0.1; done;; esac\n"
                           f"exec {shlex.quote(str(self.bin / 'gh-after'))} \"$@\"\n")
        yield hangs
        self.command("gh", gh)
        hangs.unlink()

    def close_request(self, url):
        """Somebody closes this pull request by hand."""
        self.server(lambda state: {"prs": [{**pr, "state": "CLOSED", "autoMergeRequest": None} if pr["url"] == url else pr for pr in state["prs"]]})

    def on_main(self, path):
        return subprocess.run(["git", "--git-dir", str(self.bare), "show", f"main:{path}"], capture_output=True, text=True, encoding="utf-8").stdout

    def push_main(self, **files):
        """Somebody else lands on the base."""
        other = self.root / f"other-{time.monotonic_ns()}"
        self.ok("git", "clone", "-q", self.bare, other)
        for path, text in files.items():
            (other / path.replace("_", ".")).write_text(text, encoding="utf-8")
        self.g("add", "-A", at=other)
        self.g("commit", "-qm", "somebody else", at=other)
        self.g("push", "-q", "origin", "main", at=other)
        return self.g("rev-parse", "HEAD", at=other)


TWO = (part("a"), part("b"), part("whole", "a", "b"))


class StateTable(GoalFixture):
    """Each cell of the table in DESIGN.md section 5 that is neither "=" nor "refused"."""

    def test_waiting_starts_when_its_needs_are_finished(self):
        out = self.plan(*TWO)
        self.assertRegex(out, r"(?s)a +working.*b +working.*whole +waiting .*for a, b")
        self.reaches("whole", "finished")
        self.assertEqual([len(self.calls(name)) for name in ("a", "b", "whole")], [1, 1, 1])
        start = self.goal().part("whole").place["start"]
        self.assertEqual([self.g("show", f"{start}:{name}.txt") for name in "ab"], ["a 1", "b 1"])
        self.assertEqual(self.goal().state, "done")
        self.assertEqual((self.g("status", "--porcelain"), self.g("rev-parse", "HEAD"), self.g("branch", "--show-current")),
                         ("", self.g("rev-parse", "main"), "main"))
        self.until(lambda: self.facts("swept"), "swept")
        self.assertEqual(self.g("worktree", "list", "--porcelain").count("\nbranch "), 2)
        self.assertEqual(self.g("for-each-ref", "--format=%(refname:short)", "refs/heads"), "devlyn-goal/g/a\ndevlyn-goal/g/b\ndevlyn-goal/g/whole\nmain")
        # Work on a finished goal goes on from what its branches hold.
        self.assertIn("a: resumed with it, run 2", self.lead("tell", "a", "One more line."))
        self.reaches("whole", "finished")
        self.assertEqual(self.g("show", "devlyn-goal/g/whole.2:a.txt"), "a 2")
        self.assertEqual(self.g("log", "--format=%s", "-2", "devlyn-goal/g/a.2"), "a 2\na 1")

    def test_waiting_told_to_stop_or_dropped_does_not_start(self):
        self.script(a=[{"hold": "go"}])
        self.plan(*TWO)
        self.assertIn("whole: waits for a", self.lead("tell", "whole", "Be brief."))
        self.assertIn("whole: stopped", self.lead("tell", "--stop", "whole"))
        self.assertEqual(self.cause("whole")[0], "stopped")
        self.go("go")
        self.until(lambda: self.state("a") == self.state("b") == "finished", "both supplied")
        self.assertIn("whole: started with it, run 1", self.lead("tell", "whole", "Go on."))
        self.reaches("whole", "finished")
        self.assertIn("Be brief.", self.calls("whole")[0]["brief"])

    def test_waiting_changed_or_dropped(self):
        self.script(a=[{"hold": "go"}])
        self.plan(*TWO)
        self.plan(part("a"), part("b"), part("whole", "a", "b", outcome="Another outcome."))
        self.assertEqual((self.state("whole"), self.calls("whole")), ("waiting", []))
        self.plan(part("a"), part("b", lands=False), part("end", "a", "b"))
        self.assertEqual(self.state("whole"), "dropped")
        self.go("go")
        self.reaches("end", "finished")
        self.assertEqual(self.calls("whole"), [])

    def test_waiting_for_disk_starts_when_there_is_room(self):
        (self.root / "disk").write_text("5")
        self.plan(*TWO)
        self.assertRegex(self.lead("status", "--wait"), r"(?s)a +waiting .*for disk space: BLOCKED:disk.*whole +waiting .*for a, b")
        (self.root / "disk").write_text("11")
        self.assertIn("everything is finished", self.lead("status", "--wait"))
        self.assertEqual([len(self.calls(name)) for name in ("a", "b", "whole")], [1, 1, 1])

    def test_working_told_is_ended_and_resumed_with_it(self):
        self.script(a=[{"hang": True, "child": True}, {}])
        self.plan(*TWO)
        self.at("a", 1)
        self.assertIn("a: resumed with it, run 2", self.lead("tell", "a", "Keep the charts."))
        self.reaches("a", "finished")
        first, second = self.calls("a")
        self.assertEqual((second["talk"], second["resumed"], second["cwd"], second["mark"]), (first["talk"], True, first["cwd"], "pane-1"))
        self.assertIn("Words for you from the lead, which change what you do from here: Keep the charts.", second["prompt"])
        self.assertIn("for you from the lead", second["brief"])
        self.assertEqual([fact["why"] for fact in self.facts("end", "a")], ["order", "exit"])
        if os.name != "nt":
            self.assertNotEqual(subprocess.run(["ps", "-p", (self.root / "child-a").read_text()], capture_output=True).returncode, 0, "a command of the ended run lives")

    def test_working_told_to_stop_keeps_its_work(self):
        self.script(a=[{"hang": True}, {}])
        self.plan(*TWO)
        self.at("a", 1)
        self.assertRegex(self.lead("tell", "--stop", "a"), r"a: run ended \d\d:\d\d, work kept")
        self.assertEqual((self.state("a"), self.cause("a")[0], self.goal().part("a").held), ("stopped", "stopped", False))
        self.reaches("b", "finished")
        self.assertEqual(self.state("whole"), "waiting")
        self.assertIn("resumed with it", self.lead("tell", "a", "Go on."))
        self.reaches("whole", "finished")

    def test_working_finishes_only_from_its_start(self):
        stranger = self.g("commit-tree", "HEAD^{tree}", "-m", "made elsewhere")
        self.script(a=[{"source": stranger}, {}], b=[{"source": stranger}])
        self.plan(*TWO)
        self.reaches("a", "finished")
        self.assertIn("names no commit that stands on your start", self.calls("a")[1]["prompt"])
        self.reaches("b", "stopped")
        self.assertEqual((self.cause("b")[0], len(self.calls("b")), self.facts("accept", "b")), ("failed", 2, []))
        self.assertEqual(self.state("whole"), "waiting")

    def test_working_fails_or_asks(self):
        self.script(a=[{"ask": "Charts: keep or drop?"}, {}], b=[{"fail": "API Error: 429 usage limit"}])
        self.plan(*TWO)
        self.reaches("a", "stopped")
        self.reaches("b", "stopped")
        self.assertIn("asked; your lead is not waiting", (self.root / "asked-a").read_text(encoding="utf-8"))
        self.assertEqual(self.cause("a"), ("question", "Charts: keep or drop?"))
        self.assertEqual((self.cause("b")[0], len(self.calls("b"))), ("ended", 2))
        self.assertIn("429 usage limit", self.cause("b")[1])
        said = self.lead("status", "--wait")
        self.assertRegex(said, r"(?s)a asks.*b stopped.*a +stopped .*asks: \"Charts: keep or drop\?\" .*tell a")
        self.lead("tell", "a", "Keep them.")
        self.reaches("a", "finished")
        self.assertIn("Keep them.", self.calls("a")[1]["prompt"])

    def test_a_run_that_dies_is_resumed_once_and_a_dead_keeper_reads_stopped(self):
        self.script(a=[{"hang": True}, {}], b=[{"hang": True}, {}])
        self.plan(*TWO)
        self.at("a", 1)
        self.at("b", 1)
        self.kill(self.calls("a")[0]["pid"])
        self.reaches("a", "finished")
        self.assertEqual(self.calls("a")[1]["talk"], self.calls("a")[0]["talk"])
        self.kill(self.facts("begin", "b")[-1]["keeper"])
        self.reaches("b", "stopped")
        self.assertRegex(self.lead("status", "--wait"), r"(?s)b stopped.*its keeper is gone")
        self.assertIn("resumed with it, run 2", self.lead("tell", "b", "Go on."))
        self.reaches("whole", "finished")

    def kill(self, pid):
        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))

    def test_working_changed_is_resumed_and_dropped_is_ended(self):
        self.script(a=[{"hang": True}, {}], b=[{"hang": True}])
        self.plan(*TWO)
        self.at("a", 1)
        self.at("b", 1)
        self.plan(part("a", outcome="Only tables."), part("c"), part("whole", "a", "c"))
        self.reaches("b", "dropped")
        self.reaches("whole", "finished")
        self.assertEqual([fact["why"] for name in "ab" for fact in self.facts("end", name)], ["changed", "exit", "dropped"])
        self.assertEqual((self.calls("a")[1]["resumed"], "Only tables." in self.calls("a")[1]["brief"]), (True, True))
        self.assertTrue(self.g("rev-parse", "devlyn-goal/g/b"))

    def test_stopped_changed_goes_on_or_is_dropped(self):
        self.script(a=[{"ask": "Which?"}, {}], b=[{"ask": "What?"}])
        self.plan(*TWO)
        self.reaches("a", "stopped")
        self.reaches("b", "stopped")
        self.plan(part("a", outcome="The first."), part("b"), part("whole", "a", "b"))
        self.reaches("a", "finished")
        self.assertEqual((self.state("b"), len(self.calls("b"))), ("stopped", 1))
        self.plan(part("a", outcome="The first."), part("c"), part("whole", "a", "c"))
        self.reaches("whole", "finished")
        self.assertEqual(self.state("b"), "dropped")

    def test_finished_told_works_again_with_what_started_from_it(self):
        self.script(whole=[{"hang": True}, {}])
        self.plan(*TWO)
        self.at("whole", 1)
        self.assertIn("a: resumed with it, run 2", self.lead("tell", "a", "One more line."))
        self.reaches("whole", "finished")
        self.assertEqual([len(self.calls(name)) for name in ("a", "b", "whole")], [2, 1, 2])
        start = self.goal().part("whole").place["start"]
        self.assertEqual(self.g("show", f"{start}:a.txt"), "a 2")
        self.assertEqual(self.goal().part("whole").place["holds"]["a"], [self.goal().part("a").accepted["sha"], 2])
        self.assertNotEqual(self.calls("whole")[0]["cwd"], self.calls("whole")[1]["cwd"])

    def test_finished_changed_works_again_or_is_dropped(self):
        self.plan(*TWO)
        self.reaches("whole", "finished")
        self.plan(part("a", outcome="More."), part("c"), part("whole", "a", "c"))
        self.reaches("whole", "finished")
        self.assertEqual((self.state("b"), len(self.calls("a")), len(self.calls("whole"))), ("dropped", 2, 2))
        self.assertIn("Earlier commits of yours", self.calls("whole")[1]["brief"])

    @POSIX_ONLY
    def test_finished_told_to_stop_keeps_its_candidate(self):
        self.remote(merge_state="BLOCKED")
        self.plan(part("a"), part("b"), part("whole", "a", "b", lands=True))
        self.until(lambda: self.goal().part("whole").landing["status"] == "PENDING", "the pull request waits")
        self.assertEqual(self.state("whole"), "finished")
        self.lead("tell", "--stop", "whole")
        self.server(merge_state="CLEAN")
        self.lead("begin", "--engine", "claude")
        self.assertEqual((self.state("whole"), self.on_main("whole.txt"), self.goal().part("whole").landing["status"]), ("stopped", "", "HELD"))

    @POSIX_ONLY
    def test_finished_told_while_github_waits_takes_its_delivery_back(self):
        self.remote(merge_state="BLOCKED")
        self.plan(part("a"), part("b"), part("whole", "a", "b", lands=True))
        self.until(lambda: self.goal().part("whole").landing["status"] == "PENDING", "the pull request waits")
        self.assertIn("whole: resumed with it, run 2", self.lead("tell", "whole", "One more line."))
        self.server(merge_state="CLEAN")
        self.reaches("whole", "landed")
        self.assertEqual(self.on_main("whole.txt"), "whole 2\n")
        self.assertEqual([fact["status"] for fact in self.facts("landing", "whole")], ["PENDING", "HELD", "COMPLETE"])

    @POSIX_ONLY
    def test_finished_lands_by_its_keeper_and_cleans_up(self):
        self.remote()
        self.plan(part("a"), part("b"), part("whole", "a", "b", lands=True))
        said = self.lead("status", "--wait")
        self.assertRegex(said, r"(?s)whole landed.*everything is finished.*goal g .* done .*whole +landed .*whole done by run 1.*pull/1")
        self.assertEqual([self.on_main(f"{name}.txt") for name in ("a", "b", "whole")], ["a 1\n", "b 1\n", "whole 1\n"])
        self.assertEqual([self.state(name) for name in ("a", "b", "whole")], ["landed"] * 3)
        self.until(lambda: self.facts("swept"), "swept")
        self.assertEqual(len(self.g("worktree", "list").splitlines()), 1)
        self.assertEqual(self.g("for-each-ref", "--format=%(refname)", "refs/heads", "refs/devlyn/goals"), "refs/heads/main")
        self.assertEqual((self.facts("swept")[-1]["left"], (self.root / ".devlyn-worktrees").exists()), ([], False))
        self.assertIn("No reviewer is named.", self.calls("whole")[0]["brief"])
        self.assertRegex(self.calls("a")[0]["brief"], r"If your change is risky, have it reviewed before you finish, [0-9a-f]{12}\.\.HEAD, as .*review-loop\.md says")

    @POSIX_ONLY
    def test_finished_is_landed_by_the_leads_next_command_when_its_keeper_died(self):
        self.remote()
        (self.root / "crash-whole").write_text("landing before")
        self.plan(part("a"), part("b"), part("whole", "a", "b", lands=True))
        self.until(lambda: not (self.root / "crash-whole").exists() and not self.goal().part("whole").held, "the keeper's death")
        self.lead("status", "--wait")
        self.reaches("whole", "landed")
        self.assertEqual(self.server().get("creates"), 1)
        self.assertEqual(len(self.calls("whole")), 1)

    @POSIX_ONLY
    def test_a_landing_that_says_rejoin_resumes_with_the_files_and_the_other_side(self):
        # task-complete.py of a later release answers so; here its answer is put in its place.
        self.remote()
        self.skills_that("""
real = complete
def complete(args, *, warnings=None):
    if args.local_only or not moved.exists():
        return real(args, warnings=warnings)
    result = {**real(argparse.Namespace(**{**vars(args), "mode": "pr"}), warnings=warnings), "rejoin": {"base": moved.read_text(), "files": ["shared.txt"], "conflict": True}}
    moved.unlink()
    return result
""")
        self.script(whole=[{"hold": "go", "files": {"shared.txt": "1\ntwo\nthree\n"}}, {"merge": True, "files": {"shared.txt": "ONE 1\ntwo\nthree\n"}}])
        self.plan(part("a"), part("b"), part("whole", "a", "b", lands=True))
        self.at("whole", 1)
        base = self.push_main(shared_txt="ONE\ntwo\nthree\n")
        (self.root / "moved").write_text(base)
        self.go("go")
        self.reaches("whole", "landed")
        self.assertEqual((len(self.calls("whole")), self.on_main("shared.txt")), (2, "ONE 1\ntwo\nthree\n"))
        self.assertIn(f"Not in your start, because shared.txt would conflict: {base}", self.calls("whole")[1]["brief"])

    @POSIX_ONLY
    def test_parts_that_land_apart_and_a_pull_request_left_open(self):
        self.remote()
        self.script(b=[{"hold": "go"}])
        self.plan(part("a", lands=True), part("b", lands="pr"), part("c", "a", lands=True))
        self.reaches("c", "landed")
        self.assertEqual((self.on_main("a.txt"), self.on_main("c.txt")), ("a 1\n", "c 1\n"))
        merged = self.ok("git", "--git-dir", self.bare, "log", "--merges", "--format=%H", "main").splitlines()
        self.assertEqual(self.goal().part("c").place["start"], merged[-1])
        self.go("go")
        said = [self.lead("status", "--wait")]
        while "everything is finished" not in said[-1]:
            said.append(self.lead("status", "--wait"))
        self.assertRegex(said[-1], r"(?s)goal g .* done .*b +finished .*its pull request waits for a person")
        self.assertEqual((self.on_main("b.txt"), self.server()["merges"]), ("", 2))

    @POSIX_ONLY
    def test_a_landing_github_does_not_answer_is_told_and_tried_again(self):
        self.remote(auto_setting_error=True)
        self.plan(part("a"), part("b"), part("whole", "a", "b", lands=True))
        self.assertRegex(self.lead("status", "--wait"), r"(?s)whole is finished and not landed: .*auto-merge setting read failed")
        self.server(auto_setting_error=False)
        self.assertIn("whole landed", self.lead("status", "--wait"))
        self.assertEqual(len(self.calls("whole")), 1)

    @POSIX_ONLY
    def test_a_landing_that_waits_outlasts_an_outage_and_is_judged_by_what_github_says(self):
        self.remote(merge_state="BLOCKED")
        # Every wait takes a tenth of its time: GitHub is looked at every three seconds.
        self.skills_that("slept = time.sleep\ntime.sleep = lambda seconds: slept(seconds / 10)\n")
        self.plan(part("a", lands=True), part("b", lands=True))
        landing = lambda name: self.goal().part(name).landing
        unanswered = lambda: [landing(name).get("unanswered") for name in "ab"]
        self.until(lambda: [landing(name)["status"] for name in "ab"] == ["PENDING"] * 2, "both wait")
        # A pull request that waits for its checks for half an hour is no run without a sign.
        self.assertEqual((self.said(1800), [self.goal().part(name).held for name in "ab"]), ({}, [True, True]))
        with self.outage() as tries:
            self.until(lambda: all(unanswered()), "a look without an answer")
            since, count = unanswered(), tries.stat().st_size
            self.until(lambda: tries.stat().st_size >= count + 4, "about two more looks at each")
            self.assertEqual((unanswered(), [landing(name)["status"] for name in "ab"]), (since, ["PENDING"] * 2))
            # For a moment it is no news, and after twenty minutes it is, once for as long as it lasts.
            self.assertEqual((self.said(0), [*self.said(1800)]), ({}, [*self.said(3600)]))
            self.assertRegex("\n".join(self.said(1800).values()), "\n".join(
                rf"{name} got no answer for 20 minutes: .*looked at again by itself; no answer since .*no network" for name in "ab") + "$")
            self.assertRegex(self.lead("status"), r"(?s)· working ·.*a +finished .*no network.*b +finished .*no network")
            self.assertEqual([self.goal().part(name).held for name in "ab"], [True, True])
            self.close_request(self.goal().part("a").bound["pr_url"])
        self.until(lambda: landing("a")["status"] == "BLOCKED" and unanswered() == [None, None], "the answers")
        self.assertEqual(landing("b")["status"], "PENDING")
        self.assertEqual([*self.said(1800).values()], ["a is finished and not landed: PR is closed without merge; retain task"])
        self.server(merge_state="CLEAN")
        self.reaches("b", "landed")
        self.assertEqual([step for step, _ in itertools.groupby((fact["status"], bool(fact["unanswered"])) for fact in self.facts("landing", "b"))],
                         [("PENDING", False), ("PENDING", True), ("PENDING", False), ("COMPLETE", False)])
        self.assertEqual([len(self.calls(name)) for name in "ab"], [1, 1])

    @POSIX_ONLY
    def test_a_look_that_does_not_come_back_is_told_and_what_it_brings_is_taken(self):
        self.remote(merge_state="BLOCKED", auto_allowed=True)
        self.skills_that("slept = time.sleep\ntime.sleep = lambda seconds: slept(seconds / 10)\n")
        text = self.goal_py.read_text(encoding="utf-8")
        self.assertIn("\nQUIET = 20 * 60 ", text)
        self.goal_py.write_text(text.replace("\nQUIET = 20 * 60 ", "\nQUIET = 2 "), encoding="utf-8")
        whole, landings = lambda: self.goal().part("whole"), lambda: self.facts("landing", "whole")
        said = lambda after: [text for key, text in self.said(after).items() if key.startswith("whole/")]  # The others may still clean up.
        ask = lambda: self.plan(part("a"), part("b"), part("whole", "a", "b", lands=True))
        # Its first look, with nothing on the record yet; one while its pull request waits; and the one that takes that back.
        for words, status, state, ask in (("pr list", None, "finished", ask), ("pr view", "PENDING", "finished", lambda: None),
                                          ("--disable-auto", "PENDING", "working", lambda: self.lead.start("tell", "--stop", "whole"))):
            with self.hang(words) as hangs:
                answer = ask()
                self.until(lambda: hangs.exists() and whole().landing.get("unanswered") and whole().state == state, f"{words} hangs, and that is on the record")
                self.assertEqual((whole().landing["status"], whole().held, said(0)), (status, True, []))
                self.assertRegex("\n".join(said(1800)),
                                 r"^whole got no answer for 20 minutes: what it asked GitHub or Git at \S+ has not come back and is still waited for$")
                before = len(landings())
            self.until(lambda: any(not fact["unanswered"] for fact in landings()[before:]), f"what {words} brings")
        answer()
        self.reaches("whole", "stopped")
        self.assertIsNone(whole().landing["unanswered"])
        # On a full computer a look that does not hang may take the two seconds too, and is then told and answered in between.
        self.assertEqual([status for status, _ in itertools.groupby(fact["status"] for fact in landings())], [None, "PENDING", "HELD"])

    def said(self, after):
        """What a lead that waits hears this many seconds from now, by its key."""
        later = time.time() + after
        with mock.patch.object(time, "time", lambda: later):
            return dict(self.tool["concerns"](self.goal(), True))

    def test_a_part_without_a_sign_is_named_once(self):
        self.script(a=[{"hold": "go"}])
        self.plan(*TWO)
        self.at("a", 1)
        self.reaches("b", "finished")
        later = time.time() + self.tool["QUIET"] + 60
        with mock.patch.object(time, "time", lambda: later):
            self.assertEqual([text for _, text in self.tool["concerns"](self.goal(), True)], ["a gave no sign for 20 minutes; words end its run and resume it with them"])
            self.assertIn("no sign for 21 min", self.tool["show"](self.goal()))
        self.assertEqual([*self.tool["concerns"](self.goal(), True)], [])
        self.go("go")
        self.reaches("whole", "finished")

    def skills_that(self, text):
        """A copy of the skills whose task-complete.py answers as this text says."""
        copy = self.root / "skills"
        shutil.copytree(self.skills, copy, ignore=shutil.ignore_patterns("__pycache__"))
        helper = copy / "_shared/task-complete.py"
        source = helper.read_text(encoding="utf-8")
        cut = source.index("\ndef main():")
        helper.write_text(source[:cut] + f"\nmoved = Path({str(self.root / 'moved')!r})\n" + text + source[cut:], encoding="utf-8")
        self.goal_py = copy / "_shared/goal.py"

    @POSIX_ONLY
    def test_a_refused_merge_stops_with_its_cause_and_goes_on_from_the_moved_base(self):
        self.remote(merge_state="DIRTY")
        self.script(whole=[{"files": {"whole.txt": "1\n"}}, {"files": {"whole.txt": "2\n"}}])
        self.plan(part("a"), part("b"), part("whole", "a", "b", lands=True))
        self.reaches("whole", "stopped")
        self.assertEqual(self.cause("whole"), ("failed", "pull request is not mergeable: DIRTY"))
        self.push_main(shared_txt="ONE\ntwo\nthree\n")
        self.server(merge_state="CLEAN")
        self.lead("tell", "whole", "Join the base and check again.")
        self.reaches("whole", "landed")
        self.assertIn("Joined into your start: the base as it is now", self.calls("whole")[1]["brief"])
        self.assertEqual((self.on_main("shared.txt"), self.on_main("whole.txt")), ("ONE\ntwo\nthree\n", "2\n"))

    def test_a_dropped_part_comes_back_when_the_plan_names_it_again(self):
        self.script(b=[{"hang": True}, {}])
        self.plan(*TWO)
        self.at("b", 1)
        self.plan(part("a"), part("c"), part("whole", "a", "c"))
        self.reaches("b", "dropped")
        self.plan(part("a"), part("b"), part("whole", "a", "b"))
        self.reaches("whole", "finished")
        self.assertEqual((self.state("b"), self.state("c"), self.calls("b")[1]["resumed"]), ("finished", "dropped", True))


class Refusals(GoalFixture):
    def test_what_is_refused_says_why_and_changes_nothing(self):
        plans = {
            "one writer: side by side would not pay for its start and joining here. Nothing was started": [part("a"), part("b", "a"), part("whole", "b")],
            "one writer: side by side would not pay for its start": [part("a", size=50000)],
            "one writer: side by side would not pay": [part("a", size=5999), part("b", size=5999), part("whole", "a", "b", size=9000)],
            "a needs a size": [part("a", size=0), part("b"), part("whole", "a", "b")],
            "not started: a and b both own Src/x and src/X/y.py": [part("a", owns=["Src/x"]), part("b", owns=["src/X/y.py"]), part("whole", "a", "b")],
            "not started: a and b both own src/** and src/b/*.py": [part("a", owns=["src/**"]), part("b", owns=["src/b/*.py"]), part("whole", "a", "b")],
            "not started: b and whole would be delivered by nobody": [part("a"), part("b"), part("whole", "a")],
            "these parts wait for each other": [part("a", "b"), part("b", "a"), part("whole", "a", "b")],
            "whole needs a part the plan does not have": [part("a"), part("b"), part("whole", "a", "z")],
            "b owns paths from the project's root": [part("a"), part("b", owns=["../other"]), part("whole", "a", "b")],
            "a needs a title, an outcome and a check": [part("a", check=" "), part("b"), part("whole", "a", "b")],
            "a part is an object with": [part("a", engine="codex"), part("b"), part("whole", "a", "b")],
            "origin names no GitHub repository": [part("a"), part("b"), part("whole", "a", "b", lands=True)],
        }
        for reason, parts in plans.items():
            with self.subTest(reason):
                self.assertIn(reason, self.plan(*parts, code=not reason.startswith("one writer")))
        self.assertFalse((self.common / "devlyn-goals/g/goal.json").exists())
        self.assertIn("is not one short name", self.plan(part("a"), part("a"), code=1))
        if os.name != "nt":
            self.assertIn("one writer: omp cannot be started for parts, only claude, codex, grok, antigravity", self.plan(*TWO, by=Session(self, "omp")))
        self.assertIn("no goal is at work here", self.lead("tell", "--owner", "stop all", code=1))

        self.script(a=[{"hang": True}, {}])
        self.plan(*TWO)
        self.at("a", 1)
        self.reaches("b", "finished")
        before = self.goal().log
        inside = Path(self.calls("a")[0]["cwd"])
        for reason, ask in {
            **({} if os.name == "nt" else {"goal g is led by another claude session or is over: give yours another id": lambda: self.plan(*TWO, by=Session(self), code=1)}),
            "a part gives no orders": lambda: self.lead("tell", "b", "Do mine.", cwd=inside, code=1),
            "you build one part": lambda: self.lead("plan", self.write_plan(*TWO), cwd=inside, code=1),
            "only a part asks": lambda: self.lead("tell", "--ask", "What?", code=1),
            "no goal here has a part z": lambda: self.lead("tell", "z", "Hello.", code=1),
            "tell whom what?": lambda: self.lead("tell", "a", code=1),
            "for which part?": lambda: self.lead("tell", "--note", "By the way.", "g", code=1),
            "there is no goal z here": lambda: self.lead("status", "z", code=1),
            "status --json shows and status --wait waits: one of them": lambda: self.lead("status", "--json", "--wait", code=1),
        }.items():
            with self.subTest(reason):
                self.assertIn(reason, ask())
        self.assertEqual(self.goal().log, before)
        self.plan(part("a"), part("c"), part("whole", "a", "c"))
        self.assertIn("b was dropped", self.lead("tell", "b", "Go on.", code=1))
        self.assertIn("nobody would read it: b is dropped", self.lead("tell", "--note", "By the way.", "--to", "b", code=1))

    @POSIX_ONLY
    def test_a_landed_part_is_refused_and_a_landing_overtaken_by_words_returns_them(self):
        self.remote()
        self.script(whole=[{"hold": "go"}])
        self.plan(part("a"), part("b"), part("whole", "a", "b", lands=True))
        self.at("whole", 1)
        self.go("go")
        self.reaches("whole", "landed")
        for words in (("tell", "whole", "More."), ("tell", "a", "More."), ("tell", "--stop", "whole")):
            self.assertIn("has landed", self.lead(*words, code=1))
        self.assertIn("a has landed and stays as it is", self.plan(part("a", outcome="New."), part("b"), part("whole", "a", "b", lands=True)))
        self.assertEqual([len(self.calls(name)) for name in ("a", "b", "whole")], [1, 1, 1])
        # Written down while it was on its way, and it landed first: on record, but whoever asks for the exit status hears that nobody does it.
        goal = self.goal()
        word = goal.say("order", "More.", "the user", "whole")["id"]
        goal.record("returned", part="whole", ids=[word])
        code, rows = self.told(("target", "whole"), ("words", "More."), order=lambda goal, name, *_: [self.tool["carried"](goal, name, word)])
        self.assertEqual((code, [(row["result"], row["why"]) for row in rows]), (1, [("recorded", "landed")]))


class TwoAtOnce(GoalFixture):
    """The table's last column, with real processes."""

    def test_two_plans_start_each_part_once(self):
        path = self.write_plan(*TWO)
        for answer in [self.lead.start("plan", path) for _ in range(4)]:
            answer()
        self.reaches("whole", "finished")
        self.assertEqual([len(self.calls(name)) for name in ("a", "b", "whole")], [1, 1, 1])
        self.assertEqual(len(self.goal().plan["words"]), 1)

    def test_two_keepers_of_one_part_are_one(self):
        self.script(a=[{"hold": "go"}])
        self.plan(*TWO)
        self.at("a", 1)
        others = [subprocess.Popen([sys.executable, str(self.goal_py), "keep", str(self.common), "g", "a"], env=self.env, cwd=self.root) for _ in range(3)]
        self.go("go")
        self.assertEqual([one.wait(60) for one in others], [0, 0, 0])
        self.reaches("whole", "finished")
        self.assertEqual((len(self.calls("a")), len(self.facts("accept", "a"))), (1, 1))

    def test_two_orders_to_a_stopped_part_are_both_taken_in_one_conversation(self):
        self.script(a=[{"ask": "Which?"}, {"hold": "go"}, {"hold": "go"}])
        self.plan(*TWO)
        self.reaches("a", "stopped")
        answers = [self.lead.start("tell", "a", words) for words in ("The first.", "Not the third.")]
        for answer in answers:
            self.assertIn("a: resumed with it, run", answer())
        self.go("go")
        self.reaches("whole", "finished")
        last = self.calls("a")[-1]
        self.assertTrue(all(words in last["brief"] for words in ("The first.", "Not the third.")), last["brief"])
        self.assertEqual(len({call["talk"] for call in self.calls("a")}), 1)

    @POSIX_ONLY
    def test_two_commands_land_a_finished_part_once(self):
        self.remote(merge_state="BLOCKED")
        self.plan(part("a"), part("b"), part("whole", "a", "b", lands=True))
        self.until(lambda: self.goal().part("whole").landing["status"] == "PENDING", "the pull request waits")
        os.kill(self.facts("begin", "whole")[-1]["keeper"], signal.SIGKILL)
        self.server(merge_state="CLEAN")
        for answer in [self.lead.start("begin", "--engine", "claude") for _ in range(3)]:
            answer()
        self.reaches("whole", "landed")
        server = self.server()
        self.assertEqual((server["creates"], server["merges"]), (1, 1))


class Crashes(GoalFixture):
    """A keeper is killed as it writes each fact, one part for each; the next commands read the record, and the goal comes
    to its end with every part accepted once."""
    EVENTS = ("begin", "place", "started", "taken", "end", "accept", "landing")

    def kill_at_each_fact(self, when):
        self.script(taken=[{"ask": "Which?"}, {}])
        for event in self.EVENTS:
            (self.root / f"crash-{event}").write_text(f"{event} {when}")
        self.plan(*map(part, self.EVENTS), part("whole", *self.EVENTS))
        for _ in range(10):
            self.lead("status", "--wait", code=None)
            if self.goal().state == "done":
                break
            for answer in [self.lead.start("tell", one.id, "Go on.") for one in self.goal().parts if one.state == "stopped"]:
                answer(None)
        self.assertEqual({part.id: part.state for part in self.goal().parts}, dict.fromkeys([*self.EVENTS, "whole"], "finished"), self.keepers())
        self.assertEqual(list(self.root.glob("crash-*")), [])
        start = self.goal().part("whole").place["start"]
        for event in self.EVENTS:
            with self.subTest(event):
                accepted = self.goal().part(event).accepted
                self.assertEqual(self.g("show", f"{start}:{event}.txt"), self.g("show", f"{accepted['sha']}:{event}.txt"))
                self.assertEqual([fact["sha"] for fact in self.facts("accept", event)].count(accepted["sha"]), 1)

    def test_a_keeper_killed_before_it_writes_a_fact(self):
        self.kill_at_each_fact("before")

    def test_a_keeper_killed_after_it_wrote_a_fact(self):
        self.kill_at_each_fact("after")

    def test_a_cut_off_line_never_counted(self):
        self.script(a=[{"ask": "Which?"}, {}])
        self.plan(*TWO)
        self.reaches("a", "stopped")
        self.reaches("b", "finished")
        count = len(self.goal().log)
        with (self.common / "devlyn-goals/g/log.jsonl").open("ab") as log:
            log.write(b'{"at": "2027-01-02T00:00:00+00:00", "event": "stop", "pa')
        self.assertEqual(len(self.goal().log), count)
        self.assertEqual(json.loads(self.lead("status", "--json"))["goals"][0]["parts"][0]["cause"]["kind"], "question")
        self.lead("tell", "a", "This one.")
        self.reaches("whole", "finished")

    def test_an_order_whose_sender_died_is_taken_at_the_next_command(self):
        self.script(a=[{"ask": "Which?"}, {}])
        self.plan(*TWO)
        self.reaches("a", "stopped")
        goal = self.goal()
        with goal.locked():
            goal.say("order", "This one.", "the lead", "a")
        self.lead("status", "--wait")
        self.reaches("whole", "finished")
        self.assertIn("This one.", self.calls("a")[1]["prompt"])


class Words(GoalFixture):
    @TELLS_SESSIONS_APART
    def test_the_users_words_reach_every_lead_once(self):
        self.script(a=[{"hold": "go"}], c=[{"hold": "go"}])
        self.plan(*TWO)
        second = Session(self, "codex")
        second("begin", "--engine", "codex")
        other = [part("c"), part("d"), part("end", "c", "d")]
        self.plan(*other, by=second, id="h")
        waiting = self.lead.start("status", "--wait")
        self.until(lambda: self.goal().waited_for, "the lead waits")
        third = Session(self, "codex")
        said = third("tell", "--owner", "엑셀은 빼고 워드부터", "--all")
        self.assertIn("g: recorded as the user's words. Its lead is waiting and gets them now.", said)
        self.assertIn("h: recorded as the user's words. Its lead is not waiting", said)
        self.assertIn('the user said (heard by codex', waiting())
        self.assertIn('the user said (heard by codex', second("status", "h"))
        self.assertIn('엑셀은 빼고 워드부터', second("begin", "--engine", "codex"))
        self.assertNotIn("the user said", second("begin", "--engine", "codex"))
        self.assertIn("엑셀은 빼고 워드부터", self.goal().plan["words"][-1]["text"])
        self.assertEqual(self.goal("h").plan["words"][-1]["heardBy"], "codex")
        self.assertIn("which one? Name it: g/, h/", third("tell", "--owner", "More.", code=1))
        self.go("go")
        self.reaches("end", "finished", "h")
        self.assertEqual({call["engine"] for call in self.calls("c")}, {"codex"})
        self.reaches("whole", "finished")

    def test_codex_is_ended_and_resumed_by_the_id_it_gave(self):
        lead = Session(self, "codex")
        lead("begin", "--engine", "codex")
        self.script(a=[{"hang": True, "child": True}, {}])
        self.plan(*TWO, by=lead)
        self.at("a", 1)
        own = self.g("rev-parse", "--absolute-git-dir", at=self.calls("a")[0]["cwd"])
        words = r'Keep "the charts" of C:\\share\"a b\" and /usr/local as they are: \\'
        self.assertIn("resumed with it, run 2", lead("tell", "a", words))
        self.reaches("whole", "finished")
        self.assertEqual([call["prompt"] for call in self.calls("a")],
                         [self.tool["PROMPT"], f"{self.tool['PROMPT']}\nWords for you from the lead, which change what you do from here: {words}"])
        self.assertEqual([call["talk"] for call in self.calls("a")], [self.calls("a")[0]["talk"]] * 2)
        roots = json.loads(re.search(r"writable_roots=(\[.*\])", " ".join(self.calls("a")[0]["argv"]))[1])
        self.assertEqual([Path(root) for root in roots], [self.common, Path(own)])

    def test_grok_and_antigravity_build_are_ended_and_resumed(self):
        for engine in ("grok", "antigravity"):
            with self.subTest(engine):
                goal, lead = engine[:4], Session(self, engine)
                lead("begin", "--engine", engine)
                name = f"{goal}-a"
                self.script(**{name: [{"hang": True, "child": True}, {}]})
                self.plan(part(name), part(f"{goal}-b"), part(f"{goal}-c", name, f"{goal}-b"), by=lead, id=goal)
                self.at(name, 1)
                self.assertIn("resumed with it, run 2", lead("tell", name, "Keep the charts."))
                self.reaches(f"{goal}-c", "finished", goal)
                calls = self.calls(name)
                self.assertEqual([(call["engine"], call["talk"], call["cwd"], call["resumed"]) for call in calls],
                                 [(calls[0]["engine"], calls[0]["talk"], calls[0]["cwd"], again) for again in (False, True)])
                self.assertIn("Keep the charts.", calls[1]["prompt"])
                self.assertEqual(self.goal(goal).part(name).accepted["text"], f"{name} done by run 2")

    @POSIX_ONLY
    def test_a_stop_says_what_the_keeper_wrote_last(self):
        self.script(a=[{"hang": True}])
        self.plan(*TWO)
        self.at("a", 1)
        stop, looks = self.tool["stop"], []
        held = stop.__globals__["held"]

        def late(path):  # The keeper writes its end and lets go between the look at the log and the look at the lock.
            looks.append(path.parent.name)
            if looks.count("a") > 2:  # Before the stop, to start what is due, and then to wait for its end.
                self.until(lambda: not held(path), "the end of the keeper")
            return held(path)
        with mock.patch.dict(os.environ, self.env), mock.patch.dict(stop.__globals__, {"held": late}):
            said, = stop(self.goal(), "a")
        self.assertRegex(said["text"], r"^a: run ended \d\d:\d\d, work kept$")

    @TELLS_SESSIONS_APART
    def test_a_conversation_goes_on_with_the_login_it_was_begun_with(self):
        mine, other = self.root / "login-1", self.root / "login-2"
        mine.mkdir(), other.mkdir()
        lead, app = (Session(self, "codex", CODEX_HOME=str(home)) for home in (mine, other))
        lead("begin", "--engine", "codex")
        self.script(a=[{"ask": "Which?"}, {"ask": "And now?"}, {}])
        self.plan(*TWO, by=lead)
        self.reaches("a", "stopped")
        self.assertIn("a: resumed with it, run 2", app("tell", "a", "This one."))
        self.reaches("a", "stopped")
        shutil.rmtree(mine)  # Where the conversation was is gone: a new one begins with the login of now.
        self.assertIn("a: resumed with it, run 3", app("tell", "a", "That one."))
        self.reaches("a", "finished")
        calls = self.calls("a")
        self.assertEqual([(call["home"], call["resumed"]) for call in calls], [(str(mine), False), (str(mine), True), (str(other), False)])
        self.assertEqual([fact["home"] for fact in self.facts("started", "a")], [str(mine), str(mine), str(other)])

    @TELLS_SESSIONS_APART
    def test_a_conversation_begun_with_the_default_login_goes_on_with_it(self):
        other = self.root / "login-2"
        other.mkdir()
        lead, app = Session(self, "codex"), Session(self, "codex", CODEX_HOME=str(other))
        lead("begin", "--engine", "codex")
        self.script(a=[{"ask": "Which?"}, {"ask": "And now?"}, {}])
        self.plan(*TWO, by=lead)
        self.reaches("a", "stopped")
        self.assertIn("a: resumed with it, run 2", app("tell", "a", "This one."))
        self.reaches("a", "stopped")
        # A record from before folders were kept does not say which: the environment stays as it is.
        log = self.common / "devlyn-goals/g/log.jsonl"
        rows = [json.loads(row) for row in log.read_text(encoding="utf-8").splitlines()]
        log.write_text("".join(json.dumps({key: value for key, value in row.items() if key != "home"}) + "\n" for row in rows), encoding="utf-8")
        talk = self.root / "talks" / (self.calls("a")[0]["talk"] + ".json")
        talk.write_text(json.dumps({**json.loads(talk.read_text(encoding="utf-8")), "home": str(other)}), encoding="utf-8")
        self.assertIn("a: resumed with it, run 3", app("tell", "a", "That one."))
        self.reaches("a", "finished")
        self.assertEqual([(call["home"], call["resumed"]) for call in self.calls("a")], [(None, False), (None, True), (str(other), True)])
        self.assertEqual([row["home"] for row in rows if row["event"] == "started" and row["part"] == "a"], ["default", "default"])
        self.assertEqual(self.facts("started", "a")[-1]["home"], str(other))

    def test_an_engines_name_is_one_in_any_case(self):
        self.assertIn("builder: you", self.lead("begin", "--engine", "Claude"))
        self.assertEqual([entry["engine"] for entry in self.tool["entries"](self.common)], ["claude"])

    def test_a_door_that_fails_before_its_engine_starts_costs_no_conversation(self):
        broken, lead = self.root / "broken", Session(self, "grok")
        lead("begin", "--engine", "grok")
        self.script(a=[{"ask": "Which?"}, {}])
        broken.touch()  # Until it is gone.
        self.plan(*TWO, by=lead)
        self.reaches("a", "stopped")
        kind, text = self.cause("a")
        self.assertEqual((kind, "inspect timed out" in text, self.calls("a")), ("failed", True, []))
        self.assertIsNone(self.tool["described_part"](self.goal().part("a"))["run"]["conversation"])
        broken.unlink()
        self.assertIn("a: resumed with it, run 2", lead("tell", "a", "Go on."))
        self.reaches("a", "stopped")
        broken.write_text("once")
        self.assertIn("a: resumed with it, run 4", lead("tell", "a", "This one."))
        self.reaches("a", "finished")
        first, second = self.calls("a")
        self.assertEqual((first["resumed"], second["resumed"], second["talk"]), (False, True, first["talk"]))

    @TELLS_SESSIONS_APART
    def test_who_reviews_is_looked_up_with_the_login_the_run_has(self):
        logins = {"login-1": ["gpt-6.9-astra", "gpt-6.10-astra"], "login-2": ["gpt-6.9-astra"]}
        for name, models in logins.items():
            (self.root / name).mkdir()
            (self.root / name / "models_cache.json").write_text(json.dumps({"fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "models": [
                {"slug": slug, "visibility": "list", "supported_reasoning_levels": [{"effort": "high"}]} for slug in models]}), encoding="utf-8")
        (self.repo / ".devlyn").mkdir(exist_ok=True)
        (self.repo / ".devlyn/engines.json").write_text('{"reviewers": ["codex/astra/high"]}', encoding="utf-8")
        lead, app = (Session(self, "codex", CODEX_HOME=str(self.root / name)) for name in logins)
        lead("begin", "--engine", "codex")
        self.script(a=[{"ask": "Which?"}, {}])
        self.plan(*TWO, by=lead)
        self.reaches("a", "stopped")
        self.assertIn("a: resumed with it, run 2", app("tell", "a", "This one."))
        self.reaches("a", "finished")
        for call in self.calls("a"):
            self.assertIn("review_with: codex/astra/high model gpt-6.10-astra", call["brief"])

    def test_where_no_folder_was_written_down_or_it_is_another_engines_nothing_is_guessed(self):
        conversation, here = self.tool["conversation"], str(self.root)
        last, begun = {"attempt": 1}, {"attempt": 3, "again": ""}

        def goes_on(engine, *facts):
            part = mock.Mock(log=list(facts))
            part.of = lambda event, attempt: next((fact for fact in reversed(facts) if (fact["event"], fact["attempt"]) == (event, attempt)), None)
            return conversation(part, last, begun, engine)
        ran = lambda attempt, engine, **more: {"event": "started", "attempt": attempt, "engine": engine, "talk": None, **more}
        talk = lambda attempt, name: {"event": "talk", "attempt": attempt, "talk": name}
        self.assertEqual(goes_on("codex", ran(1, "codex"), talk(1, "t1")), ("t1", None))  # A record from before folders were kept.
        for home in (here, "default"):
            self.assertEqual(goes_on("codex", ran(1, "codex", home=home), talk(1, "t1")), ("t1", home))
        self.assertIsNone(goes_on("codex", ran(1, "codex", home=here + "/gone"), talk(1, "t1")))
        # Codex was stopped before it named its conversation: the one before it is Grok's, and so is its folder.
        self.assertIsNone(goes_on("codex", ran(1, "grok", talk="g1", home=here), ran(2, "codex", home=here)))

    @TELLS_SESSIONS_APART
    def test_a_login_folder_written_from_the_worktree_is_kept_whole(self):
        lead = Session(self, "codex", CODEX_HOME="pool/one")
        lead("begin", "--engine", "codex")
        self.script(a=[{"ask": "Which?", "files": {}}, {}])
        self.plan(*TWO, by=lead)
        self.reaches("a", "stopped")
        work = Path(self.calls("a")[0]["cwd"])
        (work / "pool/one").mkdir(parents=True)
        self.assertIn("a: resumed with it, run 2", lead("tell", "a", "This one."))
        self.reaches("a", "finished")
        self.assertEqual([(call["home"], call["resumed"]) for call in self.calls("a")], [("pool/one", False), ("pool/one", True)])
        self.assertEqual([fact["home"] for fact in self.facts("started", "a")], [str(work / "pool/one")] * 2)

    def test_what_failed_after_the_first_write_is_unknown_and_what_failed_before_it_refused(self):
        self.script(a=[{"ask": "Which?"}])
        for name in "ghi":
            self.plan(*TWO, id=name)
            self.reaches("a", "stopped", name)
        save, platform = self.tool["save"], self.tool["shared"]("platform-support")

        def full(*args, **more):
            raise OSError(28, "No space left on device")

        def said(*given, **broken):
            code, rows = self.told(*given, **broken)
            self.assertEqual(code, int(any(row["result"] in ("refused", "unknown") for row in rows)))
            for row in rows:
                self.assertEqual("No space left on device" in row["text"], row["result"] in ("refused", "unknown"), row)
            return [(row["result"], row["part"]) for row in rows]
        with mock.patch.object(os, "fsync", full):  # The words may be on disk.
            self.assertEqual(said(("target", "g/a"), ("words", "This one.")), [("unknown", "a")])
        self.assertEqual(said(("target", "g/a"), ("stop", True), launch=full), [("unknown", "a")])
        self.assertEqual(said(("target", "g/"), ("stop", True), launch=full), [("unknown", None)])
        self.assertEqual(said(("owner", "In red."), ("all", True), save=lambda path, value: full() if path.parent.name == "h" else save(path, value)),
                         [("recorded", None), ("unknown", None), ("recorded", None)])
        with mock.patch.dict(platform, {"file_lock": full}):  # Nothing was written.
            self.assertEqual(said(("target", "g/a"), ("words", "This one.")), [("refused", "a")])

    def test_what_is_replaced_while_others_read_it_is_read_and_replaced_whole(self):
        helper, path, done, wrong = self.tool["completion"](), self.root / "receipt.json", threading.Event(), []
        helper["atomic_json"](path, {"n": 0})

        def reads():
            while not done.is_set():
                try:
                    helper["read_json"](path)
                except Exception as exc:
                    wrong.append(exc)
        readers = [threading.Thread(target=reads) for _ in range(3)]
        for reader in readers:
            reader.start()
        try:
            for n in range(1, 401):
                helper["atomic_json"](path, {"n": n})
        finally:
            done.set()
            for reader in readers:
                reader.join()
        self.assertEqual((wrong, helper["read_json"](path)), ([], {"n": 400}))
        # A refusal that lasts is told, on Windows after about two seconds.
        retry = self.tool["shared"]("platform-support")["retry_refused"]
        for system, seconds in (("posix", 0), ("nt", 2)):
            refused, slept = mock.Mock(side_effect=PermissionError(13, "Permission denied")), []
            clock = SimpleNamespace(monotonic=lambda: sum(slept), sleep=slept.append)
            with self.subTest(system), mock.patch.dict(retry.__globals__, os=SimpleNamespace(name=system), time=clock):
                with self.assertRaises(PermissionError):
                    retry(refused)
                self.assertEqual((refused.call_count, round(sum(slept), 1), set(slept) - {0.005}), (len(slept) + 1, seconds, set()))

    def test_what_cannot_be_read_holds_up_nobody_else(self):
        self.script(c=[{"hang": True}])
        self.plan(*TWO)
        self.reaches("whole", "finished")
        unread = [*self.common.glob("devlyn-completion/*/receipt.json"), self.common / "devlyn-goals/entries/other.json"]
        self.assertEqual(len(unread), 4)
        self.tool["save"](unread[-1], {"engine": "codex", "pid": None, "birth": None, "checkout": "/x", "at": "/x", "session": "pane-x", "since": self.tool["now"]()})
        self.plan(part("c"), part("d"), part("end", "c", "d"), id="h")
        self.at("c", 1)
        for path in unread:
            path.chmod(0)  # On Windows it can still be read.
        self.assertIn("c: run ended", self.lead("tell", "h/c", "--stop"))

    def test_an_expired_entry_somebody_reads_is_left_to_the_next_begin(self):
        old, unlink, tried = self.common / "devlyn-goals/entries/old.json", Path.unlink, []
        who = {"engine": "codex", "pid": None, "birth": None, "checkout": str(self.repo), "at": str(self.repo), "session": "pane-x"}
        self.tool["save"](old, {**who, "session": "pane-y", "since": "2020-01-01T00:00:00+00:00"})

        def refused(path, **more):
            if path != old:
                return unlink(path, **more)
            tried.append(path)
            raise PermissionError(13, "Permission denied")
        enter, spot = self.tool["enter"], self.tool["Spot"](self.repo, self.common, self.common)
        with mock.patch.object(Path, "unlink", refused):
            others, _ = enter(spot, who)
        self.assertEqual((len(others), len(tried), old.exists()), (1, 1, True))  # The other one is the lead.
        enter(spot, who)
        self.assertFalse(old.exists())

    def test_what_became_of_words_can_be_read_as_data(self):
        self.script(a=[{"hang": True}, {"hang": True}], b=[{"hang": True}] * 2)
        self.plan(*TWO)
        self.at("a", 1)
        self.at("b", 1)
        said = lambda *args, code=0: [(one["result"], one["part"], one["attempt"], one["why"]) for one in map(json.loads, self.lead("tell", "--json", *args, code=code).splitlines())]
        self.assertEqual(said("a", "Keep the charts."), [("taken", "a", 2, None)])
        self.assertEqual(said("whole", "In blue."), [("kept", "whole", None, "waits")])
        self.assertEqual(said("--owner", "In red."), [("recorded", None, None, "yours")])
        self.assertEqual(said("--note", "By the way.", "--to", "a"), [("recorded", "a", None, None)])
        self.assertEqual(said("z", "Hello.", code=1), [("refused", "z", None, "unknown")])
        self.assertEqual(said("a", "x" * 20001, code=1), [("refused", "a", None, "long")])
        self.assertEqual(said("--stop", "a"), [("stopped", "a", 2, None)])
        self.assertEqual(said("--stop", "g/"), [("stopped", "a", 2, None), ("stopped", "b", 1, None), ("stopped", "whole", None, None)])

    def test_a_conversation_that_cannot_be_resumed_goes_on_fresh_from_the_brief(self):
        self.script(a=[{"hang": True}, {}])
        self.plan(*TWO)
        self.at("a", 1)
        (self.root / "talks" / (self.calls("a")[0]["talk"] + ".json")).unlink()
        self.assertIn("a: resumed with it, run 3", self.lead("tell", "a", "Keep the charts."))
        self.reaches("a", "finished")
        first, second = self.calls("a")
        self.assertEqual((second["resumed"], second["talk"] != first["talk"], second["cwd"]), (False, True, first["cwd"]))
        self.assertIn("Keep the charts.", second["prompt"])

    def test_a_run_its_accounts_limit_ended_says_so_in_the_engines_words(self):
        self.script(a=[{"limit": "rejected"}, {}], b=[{"limit": "allowed"}])
        self.plan(*TWO)
        self.reaches("a", "stopped")
        self.reaches("b", "stopped")
        self.assertEqual((self.cause("a"), len(self.calls("a"))), (("limit", "You've hit your session limit · resets 7:50pm"), 1))
        self.assertEqual((self.cause("b")[0], len(self.calls("b"))), ("ended", 2))
        lead = Session(self, "codex")
        lead("begin", "--engine", "codex")
        self.script(x=[{"limit": "rejected"}])
        self.plan(part("x"), part("y"), part("end", "x", "y"), by=lead, id="h")
        self.reaches("x", "stopped", "h")
        self.assertEqual(self.goal("h").part("x").standing[1:3], ("limit", "You've hit your usage limit. Try again at 3:10 PM."))
        for engine, words in (("grok", "You’ve reached your free Grok Build usage limit for now."), ("antigravity", "Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 3h43m13s.")):
            with self.subTest(engine):
                lead, x, y = Session(self, engine), f"{engine}-x", f"{engine}-y"
                lead("begin", "--engine", engine)
                self.script(**{x: [{"limit": "rejected"}], y: [{"limit": "allowed"}]})
                self.plan(part(x), part(y), part(f"{engine}-end", x, y), by=lead, id=engine)
                self.reaches(x, "stopped", engine)
                self.assertEqual((self.goal(engine).part(x).standing[1:3], len(self.calls(x))), (("limit", words), 1))
                if engine == "antigravity":
                    self.reaches(y, "stopped", engine)
                    self.assertEqual((self.goal(engine).part(y).standing[1], len(self.calls(y))), ("ended", 2))

    def test_a_note_and_a_file_of_another_part_reach_the_briefs(self):
        self.script(a=[{"note": ["b", "Names are cut at 255 bytes."], "files": {"a.txt": "a\n", "free.txt": "a\n", "b.txt": "from a\n"}}],
                    b=[{"hold": "go", "files": {"b2.txt": "b\n"}}])
        self.plan(*TWO)
        self.reaches("a", "finished")
        self.assertEqual(self.goal().part("a").plan["widened"], ["free.txt"])
        self.at("b", 1)
        self.lead("tell", "b", "Go on.")
        self.at("b", 2)
        self.assertIn("Names are cut at 255 bytes.", self.calls("b")[1]["brief"])
        self.assertIn("a also changed b.txt", self.calls("b")[1]["brief"])
        self.go("go")
        self.reaches("whole", "finished")
        brief = self.calls("whole")[0]["brief"]
        self.assertIn("note from a to b: a also changed b.txt", brief)
        self.assertIn("You own every file", brief)

    def test_two_candidates_that_do_not_join_are_met_by_the_last_part(self):
        self.script(a=[{"files": {"a.txt": "a\n", "shared.txt": "from a\n"}}], b=[{"files": {"b.txt": "b\n", "shared.txt": "from b\n"}}],
                    whole=[{"merge": True, "files": {"shared.txt": "from a and b\n"}}])
        self.plan(*TWO)
        self.reaches("whole", "finished")
        self.assertRegex(self.calls("whole")[0]["brief"], r"Not in your start, because shared\.txt would conflict: [0-9a-f]{40} \(b: b works\.\)")
        self.assertRegex(self.calls("whole")[0]["brief"], r"your own commits since [0-9a-f]{12}, what two parts changed, shared\.txt, and whether the parts meet")
        last = self.goal().part("whole").accepted["sha"]
        self.assertEqual([self.g("show", f"{last}:{path}") for path in ("a.txt", "b.txt", "shared.txt")], ["a", "b", "from a and b"])

    def test_words_and_decisions_reach_the_part_that_checks_the_whole_and_the_parts_at_work(self):
        self.script(a=[{}, {}], b=[{"hang": True}, {}], whole=[{"hang": True}, {"hang": True}, {}])
        self.plan(*TWO, decisions=["Save as text."])
        self.reaches("a", "finished")
        self.at("b", 1)
        said = ["Save as text.", {"text": "Save as JSON.", "replaces": 1}]
        self.plan(*TWO, decisions=said)
        self.at("whole", 1)
        self.assertEqual((len(self.calls("a")), len(self.calls("b"))), (1, 2))
        self.assertIn("Decided since: 2. Save as JSON.", self.calls("b")[1]["prompt"])
        self.assertTrue(self.calls("b")[1]["resumed"])
        said.append({"text": "Save as text.", "replaces": 2})
        self.plan(*TWO, decisions=said)
        self.at("whole", 2)
        self.assertRegex(self.calls("whole")[1]["brief"], r"(?s)Decided:\n3\. Save as text\.\nWhere")
        self.plan(*TWO, decisions=said, words=["do all of it", "and keep it short"])
        self.reaches("whole", "finished")
        self.assertIn("and keep it short", self.calls("whole")[2]["brief"])
        self.assertEqual([len(self.calls(name)) for name in ("a", "b", "whole")], [1, 2, 3])

    def test_a_long_brief_goes_on_in_a_file(self):
        self.plan(*TWO, words=["\n".join(f"line {number}" for number in range(80))])
        self.reaches("whole", "finished")
        call = self.calls("a")[0]
        self.assertEqual((len(call["shown"].splitlines()), call["goes_on"] in call["shown"], "line 79" in call["brief"]), (60, True, True))

    @TELLS_SESSIONS_APART
    def test_begin_names_the_other_session_and_what_goals_own_and_refuses_nobody(self):
        second = Session(self, "codex")
        said = second("begin", "--engine", "codex")
        self.assertRegex(said, r"(?s)^builder: you\nreview_with: nobody is named\nhere: another session \(claude\) writes here since \d\d:\d\d: isolate before editing$")
        self.script(a=[{"hold": "go"}])
        self.plan(*TWO)
        said = second("begin", "--engine", "codex")
        self.assertIn("project: goal g at work owns a.txt, b.txt, whole.txt", said)
        self.lead.close()
        third = Session(self, "codex")
        self.until(lambda: "(claude)" not in third("begin", "--engine", "codex"), "the closed session is gone")
        outside = self.root / "no checkout"
        outside.mkdir()
        self.assertEqual(third("begin", "--engine", "codex", cwd=outside), "builder: you\nreview_with: nobody is named")
        entries = json.loads(third("status", "--json"))["entries"]
        self.assertEqual({entry["engine"] for entry in entries}, {"codex"})
        self.go("go")
        self.reaches("whole", "finished")

    def test_what_dividing_takes_off_one_writers_way(self):
        gain = self.tool["gain"]
        for want, parts in ((6000, TWO), (12000, [part("a"), part("b"), part("c"), part("whole", "a", "b", "c")]),
                            (600, [part("a", size=200), part("b", size=300), part("c", size=5000), part("whole", "a", "b", "c", size=9000)]),
                            (0, [part("a"), part("b", "a"), part("c", "b")]), (6000, [part("a"), part("b", "a"), part("c", "a"), part("whole", "b", "c")]),
                            (6000, [part("a", lands=True), part("b", lands=True)]),
                            # The goal of the trial of 2027-01-02, which one writer had done first.
                            (2850, [part("a", size=800), part("b", size=900), part("c", size=1000), part("d", size=1100), part("whole", *"abcd")])):
            self.assertEqual(gain({one["id"]: one for one in parts}), want)
        self.assertEqual(self.tool["WORTH"], 6000)

    def test_who_asks_for_it_side_by_side_gets_it_whatever_it_pays(self):
        small = [part("a", size=50), part("b", size=50), part("whole", "a", "b", size=10)]
        asked = lambda *parts, **more: self.lead("plan", "--asked", self.write_plan(*parts), **more)
        self.assertIn("one writer: side by side would not pay", self.plan(*small))
        self.assertIn("one writer: side by side would not pay", asked(part("a"), part("b", "a"), part("whole", "b")))
        self.assertIn("not started: a and b both own one", asked(part("a", owns=["one"]), part("b", owns=["one"]), part("whole", "a", "b"), code=1))
        self.assertFalse((self.common / "devlyn-goals/g/goal.json").exists())
        asked(*small)
        self.reaches("whole", "finished")

    def test_begin_again_says_where_a_lone_writer_stands(self):
        self.assertNotIn("committed", Session(self, "codex")("begin", "--engine", "codex"))
        start = self.g("rev-parse", "HEAD")
        (self.repo / "one.txt").write_text("1\n", encoding="utf-8")
        self.g("add", ".")
        self.g("commit", "-qm", "Add one")
        (self.repo / "two.txt").write_text("2\n", encoding="utf-8")
        (self.repo / "shared.txt").write_text("changed\n", encoding="utf-8")
        again = self.lead("begin", "--engine", "claude")
        self.assertRegex(again, rf"(?s)committed on main since {start[:12]}, newest first:\n  [0-9a-f]+ Add one\nnot committed: shared.txt, two.txt$")
        self.assertEqual(self.lead("begin", "--engine", "claude"), again)

    def test_a_goal_that_is_over_keeps_its_id(self):
        self.plan(*TWO)
        self.reaches("whole", "finished")
        self.until(lambda: self.goal().state == "done", "done")
        self.lead.close()
        second = Session(self, "codex")
        second("begin", "--engine", "codex")
        self.assertIn("is over: give yours another id", self.plan(part("x"), part("y"), part("z", "x", "y"), by=second, words=["something else"], code=1))
        self.assertEqual(self.goal().plan["words"][-1]["text"], "do all of it")

    def test_json_is_what_the_app_reads(self):
        self.script(a=[{"ask": "Which?"}, {}])
        self.plan(*TWO, decisions=["One name."])
        self.reaches("a", "stopped")
        self.reaches("b", "finished")
        answer = json.loads(self.lead("status", "--json"))
        goal, = answer["goals"]
        self.assertEqual((answer["schema"], goal["id"], goal["state"], goal["words"][0]["heardBy"], goal["decisions"], goal["lead"]["engine"], goal["lead"]["alive"], goal["lead"]["waiting"]),
                         (1, "g", "stopped", "claude", [{"n": 1, "text": "One name."}], "claude", None if os.name == "nt" else True, False))
        a, b, whole = goal["parts"]
        self.assertEqual((a["state"], a["cause"]), ("stopped", {"kind": "question", "parts": [], "text": "Which?"}))
        self.assertEqual((a["run"]["attempt"], a["run"]["engine"], a["run"]["alive"], a["run"]["conversation"]), (1, "claude", False, self.calls("a")[0]["talk"]))
        self.assertEqual((b["state"], b["cause"], b["result"]), ("finished", None, "b done by run 1"))
        self.assertEqual((whole["state"], whole["cause"], whole["run"]), ("waiting", {"kind": "parts", "parts": ["a"], "text": ""}, None))

    @TELLS_SESSIONS_APART
    def test_a_goal_taken_up_by_the_next_session_in_the_checkout(self):
        self.script(a=[{"ask": "Which?"}, {}])
        self.plan(*TWO)
        self.reaches("a", "stopped")
        self.lead.close()
        self.lead.process.wait()
        lead = Session(self)
        self.assertIn("is gone; if you go on with its work, you lead", lead("begin", "--engine", "claude"))
        self.assertIn("a asks", lead("status", "g", "--wait"))
        self.assertEqual(self.goal().plan["lead"]["session"], "pane-2")
        lead("tell", "a", "This one.")
        self.reaches("whole", "finished")


class Review(GoalFixture):
    """The cases of the first review that had no test before."""

    @POSIX_ONLY
    def test_a_goal_made_to_stay_here_never_publishes_what_this_computer_alone_has(self):
        self.remote()
        (self.repo / "private.txt").write_text("private\n", encoding="utf-8")
        self.g("add", ".")
        self.g("commit", "-qm", "not pushed")
        self.plan(*TWO)
        self.reaches("whole", "finished")
        self.assertIn("stays here: to land its work, make a new plan", self.plan(part("a"), part("b"), part("whole", "a", "b", lands=True), code=1))
        self.assertEqual((self.on_main("private.txt"), len(self.calls("whole"))), ("", 1))
        self.assertEqual(self.ok("git", "--git-dir", self.bare, "for-each-ref", "--format=%(refname)"), "refs/heads/main")

    @POSIX_ONLY
    def test_a_branch_or_a_folder_that_was_there_before_is_neither_used_nor_removed(self):
        self.remote()
        self.g("branch", "devlyn-goal/g/a", "main")
        theirs = self.root / ".devlyn-worktrees/project/g/b"
        theirs.mkdir(parents=True)
        (theirs / "theirs.txt").write_text("theirs\n", encoding="utf-8")
        goal = part("a"), part("b"), part("whole", "a", "b", lands=True)
        self.plan(*goal)
        self.reaches("a", "stopped")
        self.reaches("b", "stopped")
        for name in "ab":
            self.assertIn("with it, run 2", self.lead("tell", name, "Go on."))
        self.reaches("whole", "landed")
        self.until(lambda: self.facts("swept"), "swept")
        self.assertEqual((self.g("rev-parse", "devlyn-goal/g/a"), (theirs / "theirs.txt").read_text(encoding="utf-8")), (self.g("rev-parse", "main"), "theirs\n"))

    def test_a_folder_put_in_the_place_of_a_parts_worktree_is_left_alone(self):
        self.script(a=[{"ask": "Which?"}, {}])
        self.plan(*TWO)
        self.reaches("a", "stopped")
        first = Path(self.calls("a")[0]["cwd"])
        first.rename(self.root / "moved away")
        shutil.copytree(self.root / "moved away", first, symlinks=True)
        (first / ".devlyn/acceptance.json").write_text("theirs", encoding="utf-8")
        self.lead("tell", "a", "This one.")
        self.reaches("a", "finished")
        self.assertNotEqual(self.calls("a")[1]["cwd"], str(first))
        self.assertEqual((first / ".devlyn/acceptance.json").read_text(encoding="utf-8"), "theirs")

    @POSIX_ONLY
    def test_what_would_be_lost_with_a_worktree_stays_and_is_named(self):
        self.remote()
        self.script(a=[{"nested": True}])
        self.plan(part("a"), part("b"), part("whole", "a", "b", lands=True))
        self.reaches("whole", "landed")
        self.until(lambda: self.facts("swept"), "swept")
        kept = Path(self.calls("a")[0]["cwd"])
        self.assertTrue((kept / "cache/repo/.git").exists())
        self.assertFalse(Path(self.calls("b")[0]["cwd"]).exists())
        self.assertRegex(self.lead("status", "g"), re.escape(f"not removed: {kept}, because nested repository"))
        receipts = [json.loads(path.read_text(encoding="utf-8")) for path in self.common.glob("devlyn-completion/*/receipt.json")]
        b, = [one for one in receipts if one["branch"] == "devlyn-goal/g/b"]
        self.assertEqual((self.common / "devlyn-completion" / b["id"] / "records/.devlyn/checks.log").read_text(encoding="utf-8"), "ok\n")

    @unittest.skipIf(os.name == "nt", "a Windows job ends what a run started with it")
    def test_a_command_an_ended_run_left_behind_keeps_its_folder_to_itself(self):
        self.script(a=[{"fail": "crashed", "child": True}, {}])
        self.plan(*TWO)
        self.reaches("a", "finished")
        first, second = self.calls("a")
        child = int((self.root / "child-a").read_text())
        self.addCleanup(os.kill, child, signal.SIGKILL)
        self.assertNotEqual(first["cwd"], second["cwd"])
        os.kill(child, 0)
        # What that older run still says is not taken for the part's word.
        self.assertIn("a goes on in another run: end yours", self.lead("tell", "--ask", "Which?", cwd=first["cwd"], code=1))

    @unittest.skipIf(os.name == "nt", "a Windows job ends a run with its keeper")
    def test_a_run_without_a_keeper_ends_when_its_part_is_stopped_or_dropped(self):
        self.script(a=[{"hang": True}], b=[{"hang": True}])
        self.plan(*TWO)
        for name in "ab":
            self.at(name, 1)
            os.kill(self.facts("begin", name)[-1]["keeper"], signal.SIGKILL)
            self.reaches(name, "stopped")
        self.lead("tell", "--stop", "a")
        self.plan(part("a"), part("c"), part("whole", "a", "c"))
        self.until(lambda: self.facts("end", "b"), "the end of b")
        for name in "ab":
            self.assertNotEqual(subprocess.run(["ps", "-p", str(self.calls(name)[0]["pid"])], capture_output=True).returncode, 0, f"the run of {name} lives")

    def test_one_fact_about_a_part_outdates_what_started_from_it(self):
        self.script(a=[{}, {}], whole=[{"hold": "go"}, {"hold": "go"}, {}])
        self.plan(*TWO)
        self.at("whole", 1)
        goal = self.goal()
        with goal.locked():  # The order is on disk, and its sender died before it could do anything more.
            goal.say("order", "One more line.", "the lead", "a")
        self.until(lambda: not self.goal().part("whole").held, "the end of the whole's run")
        self.assertEqual((self.state("whole"), self.facts("accept", "whole")), ("waiting", []))
        self.lead("begin", "--engine", "claude")
        self.at("whole", 2)
        self.assertEqual(self.g("show", self.goal().part("whole").place["start"] + ":a.txt"), "a 2")
        self.lead("tell", "--stop", "a")
        self.until(lambda: not self.goal().part("whole").held, "the end of the whole's second run")
        self.assertEqual((self.state("a"), self.goal().part("whole").standing[3]), ("stopped", ["a"]))

    def test_a_finish_holds_everything_it_says_it_brought_together(self):
        self.script(a=[{"files": {"a.txt": "a\n", "shared.txt": "from a\n"}}], b=[{"files": {"b.txt": "b\n", "shared.txt": "from b\n"}}],
                    whole=[{"fail": "crashed", "child": True}, {}, {"merge": True, "files": {"shared.txt": "from a and b\n"}}])
        self.plan(*TWO)
        self.until(lambda: len(self.calls("whole")) == 2, "the second run")
        self.reaches("whole", "stopped")
        self.addCleanup(lambda: os.kill(int((self.root / "child-whole").read_text()), signal.SIGKILL) if os.name != "nt" else None)
        self.assertIn("your commit does not hold what this part has to bring together: merge", self.cause("whole")[1])
        self.assertIn("Not in your start, because shared.txt would conflict", self.calls("whole")[1]["brief"])
        self.lead("tell", "whole", "Merge it.")
        self.reaches("whole", "finished")
        self.assertEqual(self.g("show", self.goal().part("whole").accepted["sha"] + ":b.txt"), "b")

    @POSIX_ONLY
    def test_nothing_goes_past_a_pull_request_that_waits_for_a_person(self):
        self.remote()
        self.plan(part("a", lands="pr"), part("b"), part("c", "a", "b", lands=True))
        self.until(lambda: self.goal().part("a").landing["status"] == "PR" and not self.goal().part("a").held, "the pull request of a")
        self.reaches("b", "finished")
        self.assertRegex(self.lead("status", "--wait"), r"(?s)a is finished and not landed: its pull request waits for a person.*c +waiting .*for a")
        self.assertEqual((self.calls("c"), self.on_main("a.txt")), ([], ""))
        self.ok("gh", "pr", "merge", "1", "--merge", "--match-head-commit", self.goal().part("a").accepted["sha"], "--repo", "github.com/test/project")
        while self.state("c") != "landed":
            self.lead("status", "--wait")
        self.assertEqual((self.on_main("a.txt"), self.on_main("c.txt")), ("a 1\n", "c 1\n"))

    def test_an_acceptance_that_says_failed_is_no_finish(self):
        self.script(a=[{"verdict": "FAILED"}])
        self.plan(*TWO)
        self.reaches("a", "stopped")
        self.assertEqual((self.cause("a")[0], len(self.calls("a")), self.state("whole"), self.facts("accept", "a")), ("failed", 2, "waiting", []))

    def test_words_are_taken_when_the_model_acts_and_not_before(self):
        self.script(a=[{"ask": "Which?"}, *[{"dies": True}] * 4, {}])
        self.plan(*TWO)
        self.reaches("a", "stopped")
        self.assertIn("a: your words are kept for its next run, and nobody has taken them yet", self.lead("tell", "a", "This one."))
        self.assertEqual((self.facts("taken", "a"), self.goal().part("a").attempt, self.goal().part("a").held), ([], 5, False))
        self.assertIn("a: resumed with it, run 6", self.lead("tell", "a", "And be brief."))
        self.reaches("a", "finished")
        self.assertTrue(all(words in self.calls("a")[-1]["prompt"] for words in ("This one.", "And be brief.")))

    def test_two_panes_are_two_sessions_and_a_goals_name_means_the_goal(self):
        one = {"engine": "codex", "checkout": "/x", "at": "/x", "pid": None, "birth": None, "session": "pane-1"}
        two, again = {**one, "session": "pane-2"}, dict(one)
        goal = self.tool["Goal"](self.common, "fake")
        goal.plan = {"lead": one}
        self.assertEqual([self.tool["same"](one, who) for who in (two, again)], [False, True])
        self.assertEqual([(goal.led_by(who), goal.lost(who)) for who in (two, again, {**one, "session": None})], [(False, False), (True, True), (True, True)])
        self.script(a=[{"hold": "go"}], x=[{"hold": "go"}])
        self.plan(part("a"), part("h"), part("whole", "a", "h"))
        second = Session(self, "codex")
        second("begin", "--engine", "codex")
        self.plan(part("x"), part("y"), part("end", "x", "y"), by=second, id="h")
        self.assertIn("h: recorded as the user's words", self.lead("tell", "--owner", "Keep it short.", "h"))
        self.assertEqual([self.goal(name).plan["words"][-1]["text"] for name in "gh"], ["do all of it", "Keep it short."])
        self.go("go")

    def test_a_stop_of_the_whole_goal_is_one_fact(self):
        self.script(a=[{"hang": True}], b=[{"hang": True}])
        self.plan(*TWO)
        self.at("a", 1)
        self.at("b", 1)
        said = self.lead("tell", "--stop")
        self.assertRegex(said, r"(?s)a: run ended.*b: run ended.*whole: stopped")
        self.assertEqual([fact["parts"] for fact in self.goal().log if fact["event"] == "stop"], [["a", "b", "whole"]])
        self.plan(*TWO, part("late"), part("end", "whole", "late"))
        self.reaches("late", "finished")
        self.assertEqual(self.state("whole"), "stopped")

    def test_a_goal_that_has_no_log_yet_is_gone_on_with(self):
        self.script(a=[{"ask": "Which?"}])
        self.plan(*TWO)
        self.reaches("a", "stopped")
        plan = {**self.goal().plan, "id": "h", "lead": self.goal().plan["lead"]}
        (self.common / "devlyn-goals/h").mkdir()
        (self.common / "devlyn-goals/h/goal.json").write_text(json.dumps(plan), encoding="utf-8")
        self.script()
        self.assertIn("everything is finished", self.lead("status", "h", "--wait"))

    def test_pins_are_read_where_the_goal_was_planned_and_uncommitted_instructions_are_named(self):
        below = self.repo / "app"
        (below / ".devlyn").mkdir(parents=True)
        (below / ".devlyn/engines.json").write_text(json.dumps({"executor": "codex", "reviewers": ["claude"]}), encoding="utf-8")
        (self.repo / "AGENTS.md").write_text("# New rules\n", encoding="utf-8")
        said = self.lead("plan", self.write_plan(*TWO), cwd=below)
        self.assertRegex(said, r"^the parts start without what this checkout changed in AGENTS\.md: .*\ngoal g ")
        self.reaches("whole", "finished")
        self.assertEqual({call["engine"] for name in ("a", "b", "whole") for call in self.calls(name)}, {"codex"})
        whole, a = self.calls("whole")[0]["brief"], self.calls("a")[0]["brief"]
        review, = [row for row in whole.splitlines() if row.startswith("review_with: claude")]
        self.assertRegex(review, r'start: claude -p "<prompt>" --tools .* \(flags and limits: .*claude\.adapter\.md, Review\)$')
        self.assertLess(len(review), 500)
        # Who wrote it has it reviewed; the last part has only what the join adds.
        self.assertRegex(whole, r"The changes of a, b have had their review: do not have the whole reviewed again\. Have a risky join reviewed: your own "
                                r"commits since [0-9a-f]{12}, and whether the parts meet as decided, .*The user requires:")
        self.assertRegex(a, r"(?s)have it reviewed before you finish, [0-9a-f]{12}\.\.HEAD, .*The user requires:\nreview_with: claude")

    def test_a_brief_names_work_an_earlier_run_did_not_commit(self):
        self.script(a=[{}, {}], whole=[{"hang": True, "leave": "draft.txt"}, {}])
        self.plan(*TWO)
        self.at("whole", 1)
        self.lead("tell", "a", "One more line.")
        self.reaches("whole", "finished")
        first, second = self.calls("whole")
        self.assertIn(f"An earlier run of this part worked in {first['cwd']}, and left there without a commit: draft.txt.", second["brief"])


class SecondReview(GoalFixture):
    """The cases the second review found, as far as this tool is held to them."""

    @POSIX_ONLY
    def test_work_made_for_one_repository_is_not_sent_to_another(self):
        self.remote()
        self.script(whole=[{"hold": "go"}])
        self.plan(part("a"), part("b"), part("whole", "a", "b", lands=True))
        self.at("whole", 1)
        self.g("remote", "set-url", "origin", "https://github.com/test/public.git")
        self.go("go")
        self.reaches("whole", "stopped")
        self.assertIn("was planned for https://github.com/test/project.git: set it back, or make a new plan", self.cause("whole")[1])
        self.assertEqual((len(self.calls("whole")), self.ok("git", "--git-dir", self.bare, "for-each-ref", "--format=%(refname)")), (1, "refs/heads/main"))

    def test_a_receipt_of_another_task_is_not_this_parts(self):
        theirs = self.root / ".devlyn-worktrees/project/g/a"
        self.ok(sys.executable, self.skills / "_shared/task-complete.py", "allocate", "--repo", self.repo, "--task", "theirs", "--branch", "devlyn-goal/g/a",
                "--worktree", theirs, "--local-base", self.g("rev-parse", "HEAD"))
        self.plan(*TWO)
        self.reaches("a", "stopped")
        self.lead("tell", "a", "Go on.")
        self.reaches("whole", "finished")
        self.assertNotEqual(self.calls("a")[0]["cwd"], str(theirs))
        self.assertEqual([path.name for path in (theirs / ".devlyn").iterdir()] if (theirs / ".devlyn").exists() else [], [])

    @unittest.skipIf(os.name == "nt", "a Windows job ends a run with its keeper")
    def test_a_new_start_ends_an_older_run_that_lost_its_keeper(self):
        self.script(a=[{}, {}], whole=[{"hang": True}, {}])
        self.plan(*TWO)
        self.at("whole", 1)
        os.kill(self.facts("begin", "whole")[-1]["keeper"], signal.SIGKILL)
        self.until(lambda: not self.goal().part("whole").held, "the keeper's end")
        self.lead("tell", "a", "One more line.")
        self.reaches("whole", "finished")
        self.assertNotEqual(subprocess.run(["ps", "-p", str(self.calls("whole")[0]["pid"])], capture_output=True).returncode, 0, "the older run lives")
        self.assertEqual([fact["why"] for fact in self.facts("end", "whole")], ["lost", "exit"])

    def test_what_was_said_last_counts_and_the_same_file_adds_nothing(self):
        self.script(whole=[{"hang": True}, {"hang": True}, {}])
        self.plan(*TWO, words=["in blue"])
        self.at("whole", 1)
        self.plan(*TWO, words=["in red"])
        self.at("whole", 2)
        self.plan(*TWO, words=["in red"])
        self.plan(*TWO, words=["in blue"])
        self.reaches("whole", "finished")
        self.assertEqual([word["text"] for word in self.goal().plan["words"]], ["in blue", "in red", "in blue"])
        self.assertEqual(len(self.calls("whole")), 3)

    def test_the_same_commit_accepted_anew_is_checked_anew(self):
        self.script(a=[{}, {"same": True}])
        self.plan(*TWO)
        self.reaches("whole", "finished")
        self.lead("tell", "a", "Check it once more.")
        self.until(lambda: len(self.facts("accept", "a")) == 2, "the second acceptance")
        self.reaches("whole", "finished")
        self.assertEqual(len({fact["sha"] for fact in self.facts("accept", "a")}), 1)
        self.assertEqual(len(self.calls("whole")), 2)

    def test_the_part_nobody_needs_any_more_checks_the_whole(self):
        self.plan(*TWO)
        self.reaches("whole", "finished")
        self.plan(part("a"))
        self.reaches("a", "finished")
        self.assertIn("run 2 · rev 2", self.calls("a")[1]["brief"])
        self.lead("tell", "--owner", "And in blue.")
        self.lead("status", "--wait")
        self.reaches("a", "finished")
        self.assertIn("And in blue.", self.calls("a")[2]["brief"])

    @POSIX_ONLY
    def test_a_pull_request_nobody_wants_any_more_is_named_and_a_stop_says_what_it_could_not_take_back(self):
        self.remote(merge_state="BLOCKED")
        self.plan(part("a"), part("b"), part("whole", "a", "b", lands=True))
        self.until(lambda: self.goal().part("whole").landing["status"] == "PENDING", "the pull request waits")
        self.command("gh", "#!/bin/sh\necho 'no network' >&2\nexit 1\n")
        self.assertRegex(self.lead("tell", "--stop", "whole"), r"whole: stopped, but its pull request could not be taken back, and GitHub may merge it: .*no network")
        self.assertRegex(self.lead("status"), r"pull/1 is not its result any more: close it if it is still open\. It could not be taken back")

    @POSIX_ONLY
    def test_a_delivery_mode_set_by_hand_stays(self):
        self.remote(merge_state="BLOCKED")
        self.plan(part("a"), part("b"), part("whole", "a", "b", lands=True))
        self.until(lambda: self.goal().part("whole").landing["status"] == "PENDING", "the pull request waits")
        os.kill(self.facts("begin", "whole")[-1]["keeper"], signal.SIGKILL)
        receipt, = [path for path in self.common.glob("devlyn-completion/*/receipt.json") if json.loads(path.read_text(encoding="utf-8"))["branch"] == "devlyn-goal/g/whole"]
        self.ok(sys.executable, self.skills / "_shared/task-complete.py", "complete", "--receipt", receipt, "--mode", "pr")
        self.server(merge_state="CLEAN")
        self.assertRegex(self.lead("status", "--wait"), r"(?s)done\. The result: whole waits for a person at .*pull/1\. Report; there is nothing to bring in before that")
        self.assertEqual(self.on_main("whole.txt"), "")

    def test_words_go_into_the_prompt_whole_and_what_does_not_fit_is_refused(self):
        self.script(a=[{"hold": "go"}])
        self.plan(*TWO)
        self.assertIn("kept for the brief", self.lead("tell", "whole", "🙂" * 7500))
        # 13,500 letters to Python, 21,000 to the command line of Windows.
        self.assertIn("put it in a file of the project and say where", self.lead("tell", "whole", "y" * 6000, code=1))
        self.go("go")
        self.reaches("whole", "finished")
        self.assertEqual(("🙂" * 7500 in self.calls("whole")[0]["prompt"], len(self.goal().part("whole").orders)), (True, 1))

    @TELLS_SESSIONS_APART
    def test_a_lead_is_answered_about_its_own_goal_first(self):
        self.plan(*TWO)
        self.reaches("whole", "finished")
        second = Session(self, "codex")
        second("begin", "--engine", "codex")
        self.script(x=[{"hang": True}])
        self.plan(part("x"), part("y"), part("end", "x", "y"), by=second, id="h")
        self.assertRegex(self.lead("status", "--wait"), r"(?s)goal g .*done\. The result: whole is on devlyn-goal/g/whole\. Bring it in")

    def test_a_goal_that_is_not_done_is_never_hidden(self):
        self.plan(*TWO)
        self.reaches("whole", "finished")
        self.until(lambda: self.facts("swept"), "swept")
        self.lead("tell", "--owner", "And in blue.")
        log = self.common / "devlyn-goals/g/log.jsonl"
        log.write_text(re.sub(r'"at": "20\d\d', '"at": "2020', log.read_text(encoding="utf-8")), encoding="utf-8")
        self.assertIn("goal g", self.lead("status"))

    @POSIX_ONLY
    def test_instructions_the_base_does_not_have_are_named_before_the_parts(self):
        self.remote()
        (self.repo / "CLAUDE.md").write_text("# Not pushed\n", encoding="utf-8")
        self.g("add", ".")
        self.g("commit", "-qm", "rules")
        self.assertRegex(self.plan(part("a"), part("b"), part("whole", "a", "b", lands=True)), r"(?s)^the parts start without what this checkout changed in CLAUDE\.md.*goal g ")

    def test_work_left_behind_is_still_named_after_a_start_the_disk_refused(self):
        self.script(a=[{}, {"hold": "go"}], whole=[{"hang": True, "leave": "draft.txt"}, {}])
        self.plan(*TWO)
        self.at("whole", 1)
        self.lead("tell", "a", "One more line.")
        self.at("a", 2)
        (self.root / "disk").write_text("5")
        self.go("go")
        self.until(lambda: self.goal().part("whole").short, "the refusal")
        (self.root / "disk").write_text("400")
        self.assertIn("everything is finished", self.lead("status", "--wait"))
        self.assertIn(f"worked in {self.calls('whole')[0]['cwd']}, and left there without a commit: draft.txt", self.calls("whole")[1]["brief"])

    def test_the_result_is_what_nobody_needs_wherever_the_plan_lists_it(self):
        self.plan(part("whole", "a", "b"), part("a"), part("b"))
        self.assertRegex(self.lead("status", "--wait"), r"done\. The result: whole is on devlyn-goal/g/whole\. Bring it in and report")


class ThirdReview(GoalFixture):
    """The cases of the third review."""

    def test_new_words_keep_their_order_however_they_are_told(self):
        self.script(whole=[{"hang": True}] * 9)
        say = lambda *words: self.plan(*TWO, words=list(words)) and [word["text"] for word in self.goal().plan["words"]]
        self.assertEqual(say("in blue"), ["in blue"])
        self.assertEqual(say("in blue", "in red", "in blue"), ["in blue", "in red", "in blue"])
        self.assertEqual(say("in blue", "in red", "in blue"), ["in blue", "in red", "in blue"])
        self.lead("tell", "--owner", "in green")
        self.assertEqual(say("in blue", "in red", "in blue"), ["in blue", "in red", "in blue", "in green"])
        self.assertEqual(say("in blue", "in red", "in blue", "in green", "and big"), ["in blue", "in red", "in blue", "in green", "and big"])

    @POSIX_ONLY
    def test_what_stands_open_is_read_from_the_receipt(self):
        self.remote(merge_state="BLOCKED", auto_allowed=True)
        self.plan(part("a"), part("b"), part("whole", "a", "b", lands="pr"))
        self.until(lambda: self.goal().part("whole").landing["status"] == "PR" and not self.goal().part("whole").held, "the pull request")
        # A delivery that goal.py did not write down: by hand, or by a keeper that died before it could.
        receipt, = [path for path in self.common.glob("devlyn-completion/*/receipt.json") if json.loads(path.read_text(encoding="utf-8"))["branch"] == "devlyn-goal/g/whole"]
        self.ok(sys.executable, self.skills / "_shared/task-complete.py", "complete", "--receipt", receipt, "--mode", "auto")
        self.assertTrue(self.server()["prs"][0]["autoMergeRequest"])
        self.assertIn("whole: stopped, work kept", self.lead("tell", "--stop", "whole"))
        self.assertIsNone(self.server()["prs"][0]["autoMergeRequest"])
        self.assertIn("pull/1 is not its result any more: close it if it is still open.", self.lead("status"))

    @POSIX_ONLY
    def test_a_dropped_part_with_an_open_pull_request_keeps_its_folder_and_is_named(self):
        self.remote(merge_state="BLOCKED", auto_allowed=True)
        self.plan(part("a", lands=True), part("b", lands=True))
        self.until(lambda: self.goal().part("a").landing["status"] == self.goal().part("b").landing["status"] == "PENDING", "both wait")
        gh = (self.bin / "gh").read_text(encoding="utf-8")
        self.command("gh", "#!/bin/sh\necho 'no network' >&2\nexit 1\n")
        self.plan(part("b", lands=True))
        self.until(lambda: not self.goal().part("a").held, "the end of a's keeper")
        self.assertRegex(self.lead("status"), r"(?s)a +dropped.*pull/\d is not its result any more: close it if it is still open\. It could not be taken back")
        self.command("gh", gh)
        self.server(merge_state="CLEAN")
        b = self.goal().part("b")  # GitHub merges what was left to it once its checks are green.
        self.ok("gh", "pr", "merge", b.bound["pr_url"].split("/")[-1], "--merge", "--match-head-commit", b.accepted["sha"], "--repo", "github.com/test/project")
        self.reaches("b", "landed")
        self.lead("status", "--wait")
        self.until(lambda: self.facts("swept"), "swept")
        self.assertTrue(Path(self.calls("a")[0]["cwd"]).exists())
        self.assertEqual(self.on_main("a.txt"), "")

    @unittest.skipIf(os.name == "nt", "a Windows job ends what a run started with it")
    def test_a_start_the_disk_refused_does_not_take_the_place_of_the_parts_own(self):
        self.script(a=[{"ask": "Which?", "child": True}, {}])
        self.plan(*TWO)
        self.reaches("a", "stopped")
        child = int((self.root / "child-a").read_text())
        (self.root / "disk").write_text("5")
        self.assertIn("nobody has taken them yet", self.lead("tell", "a", "This one."))
        os.kill(child, signal.SIGKILL)
        (self.root / "disk").write_text("400")
        self.assertIn("everything is finished", self.lead("status", "--wait"))
        first, second = self.calls("a")
        self.assertEqual((second["cwd"], second["resumed"]), (first["cwd"], True))
        self.assertIn("on branch devlyn-goal/g/a.", second["brief"])

    @POSIX_ONLY
    def test_a_goal_whose_landing_parts_were_dropped_starts_from_this_computer(self):
        self.remote()
        self.script(a=[{"hang": True}], b=[{"hang": True}])
        self.plan(part("a", lands=True), part("b", lands=True))
        self.at("a", 1)
        (self.repo / "local.txt").write_text("local\n", encoding="utf-8")
        self.g("add", ".")
        self.g("commit", "-qm", "local")
        self.plan(part("c"))
        self.reaches("c", "finished")
        self.assertEqual(self.goal().part("c").place["start"], self.g("rev-parse", "HEAD"))

    @TELLS_SESSIONS_APART
    def test_a_name_that_could_mean_two_things_is_refused_with_the_full_names(self):
        self.script(x=[{"hang": True}], api=[{"hang": True}])
        self.plan(part("x"), part("y"), part("end", "x", "y"), id="api")
        second = Session(self, "codex")
        second("begin", "--engine", "codex")
        self.plan(part("api"), part("z"), part("last", "api", "z"), by=second, id="release")
        self.at("api", 1)
        self.assertIn("which one? Name it: api/, release/api", self.lead("tell", "--stop", "api", code=1))
        self.assertIn("x: ", self.lead("tell", "--stop", "api/"))
        self.assertEqual((self.state("x", "api"), self.state("api", "release")), ("stopped", "working"))


class FourthReview(GoalFixture):
    """The cases of the fourth review."""

    def test_words_that_met_the_limit_wait_for_the_lead_and_no_keeper_starts_another(self):
        self.script(a=[{"ask": "Which?"}, {"limit": "rejected"}], b=[{"ask": "Which?"}, {"limit": "rejected"}])
        self.plan(*TWO)
        self.reaches("a", "stopped")
        self.reaches("b", "stopped")
        for name in "ab":
            self.assertIn("nobody has taken them yet: You've hit your session limit", self.lead("tell", name, "This one."))
        self.until(lambda: not any(part.held for part in self.goal().parts), "the end of the keepers")
        before = [len(self.calls(name)) for name in "ab"]
        # a: its question, the two tries of its order, and once more at the lead's next command.
        self.assertEqual((before, self.goal().state, [self.goal().part(name).due() for name in "ab"]), ([4, 3], "stopped", [False, False]))
        self.lead("begin", "--engine", "claude")
        self.until(lambda: [len(self.calls(name)) for name in "ab"] == [5, 4], "one more try each")

    @POSIX_ONLY
    def test_a_closed_pull_request_is_nobodys_and_holds_nothing_up(self):
        self.remote(merge_state="BLOCKED", auto_allowed=True)
        self.plan(part("a", lands=True), part("b", lands=True))
        self.until(lambda: self.goal().part("a").landing["status"] == self.goal().part("b").landing["status"] == "PENDING", "both wait")
        gh, url = (self.bin / "gh").read_text(encoding="utf-8"), self.goal().part("a").bound["pr_url"]
        self.command("gh", "#!/bin/sh\necho 'no network' >&2\nexit 1\n")
        self.assertIn("could not be taken back", self.lead("tell", "--stop", "a"))
        self.close_request(url)
        self.command("gh", gh)
        self.assertIn("a: resumed with it, run 2", self.lead("tell", "a", "Do it again."))
        self.until(lambda: self.goal().part("a").landing["status"] == "PENDING", "its second pull request")
        self.assertNotEqual(self.goal().part("a").bound["pr_url"], url)
        self.assertNotIn(f"{url} ", self.lead("status"))

    @unittest.skipIf(os.name == "nt", "a Windows job ends what a run started with it")
    def test_the_joining_parts_review_also_covers_what_its_dead_run_had_committed(self):
        self.script(whole=[{"cut": True, "child": True}, {}])
        self.plan(*TWO)
        self.reaches("whole", "finished")
        self.addCleanup(lambda: os.kill(int((self.root / "child-whole").read_text()), signal.SIGKILL))
        first, second = self.calls("whole")
        self.assertNotEqual(first["cwd"], second["cwd"])
        since = re.search(r"your own commits since ([0-9a-f]{12}),", second["brief"])[1]
        self.assertEqual(self.g("log", "--format=%s", f"{since}..{self.goal().part('whole').accepted['sha']}").splitlines(), ["whole 2", "whole 1"])


@unittest.skipIf(os.name == "nt", "a Windows job ends a run with its keeper")
class Takeover(GoalFixture):
    def test_a_run_that_outlived_its_keeper_is_ended_before_the_next(self):
        self.script(a=[{"hang": True}, {}])
        self.plan(*TWO)
        self.at("a", 1)
        os.kill(self.facts("begin", "a")[-1]["keeper"], signal.SIGKILL)
        self.reaches("a", "stopped")
        self.assertIn("resumed with it, run 2", self.lead("tell", "a", "Go on."))
        self.reaches("whole", "finished")
        first, second = self.calls("a")
        self.assertEqual((second["cwd"], second["talk"]), (first["cwd"], first["talk"]))
        self.assertEqual(self.facts("end", "a")[0]["why"], "lost")

    def test_where_somebody_may_still_write_the_part_goes_on_in_a_new_worktree(self):
        self.script(a=[{"hang": True}, {}])
        self.plan(*TWO)
        self.at("a", 1)
        os.kill(self.facts("begin", "a")[-1]["keeper"], signal.SIGKILL)
        self.reaches("a", "stopped")
        first = Path(self.calls("a")[0]["cwd"])
        open_file = subprocess.Popen([sys.executable, "-c", "import sys, time\nwith open(sys.argv[1], 'w'):\n    time.sleep(600)", str(first / "still")], cwd=self.root)
        self.addCleanup(open_file.wait)
        self.addCleanup(open_file.kill)
        self.until(lambda: (first / "still").exists(), "the open file")
        self.assertIn("with it, run 2", self.lead("tell", "a", "Go on."))
        self.reaches("whole", "finished")
        second = self.calls("a")[1]
        self.assertNotEqual(second["cwd"], str(first))
        self.assertRegex(second["brief"], re.escape(f"An earlier run of this part worked in {first}, and left there without a commit: still."))
        self.assertTrue((first / "still").exists())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-root", type=Path, default=PACKAGE_ROOT)
    args, rest = parser.parse_known_args()
    GoalFixture.skills = args.package_root.resolve() / "config" / "skills"
    result = unittest.main(argv=[sys.argv[0], *rest], exit=False, verbosity=2).result
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    runpy.run_path(str(PACKAGE_ROOT / "config/skills/_shared/platform-support.py"))["configure_utf8"]()
    sys.exit(main())

"""Run 0268 cells: run.py RUNTIME CELLS [--workers N]. Starts models: only the operator runs it.

Per cell (DESIGN "Launch", "Cells"): a clean home and working tree, the hehehe installer for H and HL, the owner in
0267's container with a per-cell credential copy, a watcher copying the allowed files every 2 s, then teardown,
the final tree (0267 locate), usage and proof of treatment (records.py), and the public checks, hidden rows and scope
under the host-wide check lock, then the Codex trace reduced (records.reduce). <output>/<cell>/verdict.json is written
whole; a cell that has one is skipped. A fault (fault()) is archived whole as <cell>.fault-<n>. An account fault ends the
workers that need that login, with one line naming what to change, and uses no retry; any other fault runs the cell
once more, and a second one leaves it missing. A restart continues from there. One run.py per runtime root (run.lock);
a file named `stop` in the runtime root ends the run between cells.
"""
import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import tomllib
import uuid

HERE = Path(__file__).resolve().parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


prior = load('run_cell0268', HERE.parent / '0267/run_cell.py')
prepare, cell, locate, check, quota = prior.prepare, prior.cell_run, prior.locate, prior.check, prior.quota
packet = prepare.packet
records = load('records0268', HERE / 'records.py')
cell.identity = records.treatment  # cell.run records it after teardown
OWNERS = {'claude': dict(engine='claude', model='claude-opus-5-5', effort='high'),
          'codex': dict(engine='codex', model='gpt-6.3-astra', effort='xhigh')}
SKILLS = {'D4': 'resolve', 'F10': 'full-resolve', 'F11': 'full-resolve', 'SMOKE': 'full-resolve'}
HOLD = ('Leave the finished change uncommitted in this checkout. Do not commit, create a branch or create a worktree. '
        "A tool's own files under `.devlyn/` or `.hehehe/` do not count as changes.")
INSTALL = {'claude': '--claude', 'codex': '--global'}
PLUGIN = {'claude': 'hehehe@hehehe', 'codex': 'hehehe@user-local'}
OUTAGE = re.compile(r'\b5\d\d\b|overloaded|unavailable|stream disconnected|error sending request', re.I)
FREE_BYTES = 8 * 2**30
PROGRESS = threading.Lock()


def log(text):
    with PROGRESS:
        print(time.strftime('%H:%M:%S ') + text, flush=True)


def prompt_text(caller, arm, engine, task_id):
    text = prepare.native_prompt(caller) + '\n\n' + HOLD
    if arm in ('H', 'HL'):
        text = ('/' if engine == 'claude' else '$') + f'hehehe:{SKILLS[task_id]} ' + text
    return text


def subset(ours, theirs):
    """Every key we set is still there with our value."""
    if isinstance(ours, dict):
        return isinstance(theirs, dict) and all(k in theirs and subset(v, theirs[k]) for k, v in ours.items())
    return ours == theirs


def install(out, plan, runtime):
    """H and HL: the package's own installer in the cell image, offline, writing the cell's home; then our settings
    must have survived and the plugin must be enabled."""
    home, engine = Path(plan['home']), plan['engine']
    settings = home / ('.codex/config.toml' if engine == 'codex' else '.claude/settings.json')
    parse = tomllib.loads if engine == 'codex' else json.loads
    before = parse(settings.read_text())
    package, name = Path(runtime['control']) / 'packages' / plan['arm'], 'devlyn-0268-install-' + uuid.uuid4().hex
    try:
        done = subprocess.run(['docker', 'run', '--rm', '--name', name, '--network', 'none', '--cap-drop', 'ALL',
                               '--security-opt', 'no-new-privileges', '--env', 'HOME=/home/participant', '--env',
                               'CODEX_HOME=/home/participant/.codex', '--env', 'DISABLE_AUTOUPDATER=1',
                               '--mount', f'type=bind,src={home},dst=/home/participant',
                               '--mount', f'type=bind,src={package},dst=/install,readonly', runtime['image'],
                               'node', '/install/package/bin/hehehe.mjs', 'install', INSTALL[engine]],
                              capture_output=True, text=True, timeout=300)
    finally:  # a timed-out client leaves its container running
        subprocess.run(['docker', 'rm', '-f', name], capture_output=True)
    (out / 'install.log').write_text(f'exit {done.returncode}\n{done.stdout}\n{done.stderr}')
    after = parse(settings.read_text())
    enabled = (after.get('plugins', {}).get(PLUGIN[engine], {}).get('enabled') if engine == 'codex'
               else after.get('enabledPlugins', {}).get(PLUGIN[engine]))
    if done.returncode or not subset(before, after) or enabled is not True or not records.skill_body(
            home, engine, plan['skill']):
        raise RuntimeError(f'{out.name}: hehehe install failed or changed our settings (install.log)')


def prepare_cell(runtime, name, task_id, arm, engine):
    tasks = prepare.override_tasks(runtime['tasks_override'])
    task = next(t for t in tasks['tasks'] if t['id'] == task_id)
    out = Path(runtime['output']) / name
    out.mkdir(mode=0o700)
    cell_dir, home, harness = out / 'cell', out / 'home', out / 'harness'
    work = cell_dir / 'work'
    for folder in (cell_dir, cell_dir / 'trace', out / 'tmp', harness, home / '.codex', home / '.claude'):
        folder.mkdir(parents=True)
    prepare.source(task, runtime, work, prepare.base)  # .devlyn/ excluded from Git's view
    with (work / '.git/info/exclude').open('a') as exclude:
        exclude.write('.hehehe/\n')
    head = prepare.git(work, 'rev-parse', 'HEAD')
    files = prepare.committed_tree(work, head)
    prepare.match_committed_tree(work, files)
    owner = OWNERS[engine]
    if engine == 'codex':
        (home / '.codex/config.toml').write_text(prepare.codex_config(owner))
    (home / '.claude/settings.json').write_text(json.dumps(dict(syncClaudeAiSkills=False, syncClaudeAiPlugins=False)) + '\n')
    request = task['request'] + ('\n\nREQUIREMENTS\n' + '\n'.join(task['obligations']) if task['obligations'] else '')
    issue = Path(runtime['sources']) / f'{task_id}-issue.json'
    if 'issue_snapshot_sha256' in task and hashlib.sha256(issue.read_bytes()).hexdigest() != task['issue_snapshot_sha256']:
        raise ValueError(task_id + ' issue snapshot changed')
    caller = dict(request=request, allowed=task['allowed'], public_checks=task['public_checks'],
                  review_files=sorted(n for n in packet.tree(work) if packet.allowed(n, task['allowed'])),
                  original_context=issue.read_text() if 'issue_snapshot_sha256' in task else '', base_sha=head)
    (harness / 'caller.json').write_text(json.dumps(caller, indent=2))
    prompt = prompt_text(caller, arm, engine, task_id)
    (out / 'prompt.txt').write_text(prompt)
    env = dict(HOME='/home/participant', CODEX_HOME='/home/participant/.codex', DISABLE_AUTOUPDATER='1',
               PYTHONPATH='src:/control/python', GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1',
               MYPY_CACHE_DIR='/tmp/.mypy_cache', ENABLE_CLAUDEAI_MCP_SERVERS='false', CODEX_ROLLOUT_TRACE_ROOT='/cell/trace')
    plan = dict(name=name, task=task_id, arm=arm, config=engine, engine=engine, model=owner['model'],
                effort=owner['effort'], skill=SKILLS[task_id] if arm in ('H', 'HL') else None,
                wall_seconds=prepare.WALL_SECONDS, image=runtime['image'], cell=str(cell_dir), tmp=str(out / 'tmp'),
                home=str(home), harness=str(harness), control=str(Path(runtime['control']) / 'public'),
                install=str(Path(runtime['control']) / 'packages/D') if arm == 'D' else None, env=env,
                argv=(prepare.DEVLYN if arm == 'D' else []) + [engine, *prepare.owner_argv(engine, owner, prompt)])
    (out / 'plan.json').write_text(json.dumps(plan, indent=2))
    (out / 'baseline.json').write_text(json.dumps(dict(task=task_id, arm=arm, config=engine, source_sha=head,
                                                       allocation_sha=head, files=files), indent=2))
    if arm in ('H', 'HL'):
        install(out, plan, runtime)
    return out, plan


class Watcher(threading.Thread):
    """Every 2 s, the allowed files Git sees in the checkout that changed since the last copy go to copies/<n>/files,
    with copies/<n>/manifest.json: the copy time, each file's sha256 and mtime_ns, and the files deleted since."""

    def __init__(self, out, allowed):
        super().__init__(daemon=True)
        self.out, self.allowed, self.work = out, allowed, out / 'cell/work'
        self.seen, self.n, self.errors, self.done = {}, 0, [], threading.Event()
        self.poll()  # copies/0: the baseline, before the owner starts

    def poll(self):
        now, current = time.time(), {}
        for name in locate.tree_files(self.out, self.work):
            try:
                info = (self.work / name).lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode) and packet.allowed(name, self.allowed):
                current[name] = (info.st_mtime_ns, info.st_size)
        folder, files = self.out / 'copies' / str(self.n), {}
        for name, key in current.items():
            if self.seen.get(name, (None,))[0] == key:
                continue
            data = (self.work / name).read_bytes()
            after = (self.work / name).lstat()
            if (after.st_mtime_ns, after.st_size) != key:
                continue  # still being written: the next poll copies it
            digest = hashlib.sha256(data).hexdigest()
            if self.seen.get(name, (None, None))[1] != digest:
                (folder / 'files' / name).parent.mkdir(parents=True, exist_ok=True)
                (folder / 'files' / name).write_bytes(data)
                files[name] = dict(sha256=digest, mtime_ns=key[0])
            self.seen[name] = (key, digest)
        deleted = sorted(set(self.seen) - set(current))
        for name in deleted:
            del self.seen[name]
        if files or deleted or self.n == 0:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / 'manifest.json').write_text(json.dumps(dict(copied_at=now, files=files, deleted=deleted), indent=1))
            self.n += 1

    def run(self):
        while not self.done.wait(2):
            try:
                self.poll()
            except (OSError, locate.LocatorError) as exc:
                self.errors.append(f'{time.time():.0f} {exc}')

    def finish(self):
        self.done.set()
        self.join()
        self.poll()
        return dict(copies=self.n, errors=self.errors)


class Blocked(RuntimeError):
    """A login the cells carry cannot be copied: stale, unreadable, or its account request failed."""


class Unsafe(Exception):
    """A credential copy or a container that cannot be proved gone: never a fault, the run stops."""


def fault(out, record, error=None):
    """DESIGN "Cells": (why, login) when the attempt is a fault, else None. Faults: whatever stopped the attempt before
    its owner started (error), and an account limit, a failed login or an API outage during it. login names the account
    of a limit, a stale or rejected login or a failed account request ('claude' or 'codex'), else None. An owner that
    ran to its end, or that the watchdog stopped, without one of these is an outcome."""
    if error is not None:
        text = f'{type(error).__name__}: {error}'
        return text, ('codex' if 'Codex login' in text else 'claude') if isinstance(error, Blocked) else None
    hits = quota.classify(out)['execution']
    if hits:
        return f'{hits[0]["fault"]}: {hits[0]["kind"]} ({hits[0]["path"]})', hits[0]['kind'].split()[0]
    if records.owner_id(out) is None:
        tail = (out / 'run/stderr').read_text(errors='replace').strip().splitlines()[-1:] if (out / 'run/stderr').is_file() else []
        return 'the owner did not start' + (f': {tail[0][:300]}' if tail else ''), None
    if record['owner_status'] == 'HANG_TIMEOUT':
        return None
    events = records.stream(out)
    end = next((e for e in reversed(events) if e.get('type') in ('result', 'turn.completed', 'turn.failed')), {})
    if end.get('type') == 'turn.completed' or (end.get('type') == 'result' and end.get('is_error') is False):
        return None
    status = end.get('api_error_status')  # Claude: an API error ended the owner; a refused request (400) is an outcome
    if end.get('terminal_reason') == 'api_error' and (status is None or status in (401, 403, 429) or status >= 500):
        return f'Claude API error {status or end.get("api_error")}', (
            'claude' if status in (401, 403) or 'credential' in str(end.get('api_error')) else None)
    if any(OUTAGE.search(json.dumps(e)) for e in events if e.get('type') in ('error', 'turn.failed')):
        return 'Codex API outage', None
    return None


def grade(out, plan, runtime):
    """Final tree, usage, proof of treatment and checks of a cell whose owner ran. Re-runnable: a materialized tree is
    kept (Docker Desktop may refuse to mount a path deleted and made again moments before), a partial one set aside."""
    result = json.loads((out / 'run/result.json').read_text())
    if (out / 'snapshot').exists() and not (out / 'snapshot.json').is_file():
        (out / 'snapshot').rename(out / f'snapshot.partial-{time.time_ns()}')
    verdict = dict(name=plan['name'], task=plan['task'], arm=plan['arm'], engine=plan['engine'],
                   owner_status=result['owner_status'], seconds=result['seconds'], container=result.get('container'),
                   treatment=result['identity'], usage=records.usage(out, plan),
                   watcher=json.loads((out / 'watcher.json').read_text()))
    try:
        selection = (json.loads((out / 'snapshot.json').read_text()) if (out / 'snapshot.json').is_file()
                     else locate.locate(out))
    except locate.LocatorError as exc:
        return dict(verdict, status='NO_TREE', reason=str(exc))
    verdict['tree'] = dict(rule=selection['rule'], path=selection.get('path'), sha=selection.get('sha'),
                           checkout=selection.get('path') == 'cell/work')
    try:
        checks = prior.checked(out, runtime)
    except check.NoVerdict as exc:
        return dict(verdict, status='NO_CHECKS', reason=str(exc))
    return dict(verdict, status='GRADED', checks={k: checks[k] for k in (
        'public_pass', 'oracle', 'scope_violations', 'changed', 'product_check_pass')})


def attempt(runtime, name, task_id, arm, engine):
    """One attempt: prepare, both logins copied, the owner under the watcher, teardown: (out, plan, record)."""
    # A folder name of its own per attempt: Docker Desktop may refuse to mount a path deleted and made again moments
    # before, as a second attempt would make it. cell.run puts its credential copy inside, under scratch/credentials.
    auth = Path(runtime['scratch']) / f'auth-{name}-{time.time_ns()}'
    try:
        out, plan = prepare_cell(runtime, name, task_id, arm, engine)
        auth.mkdir(mode=0o700)
        try:
            account, blocked = prior.snapshot_auth(dict(runtime, auth=str(auth)))
        except subprocess.CalledProcessError as exc:
            raise Blocked(f'Claude login unreadable from the keychain: {exc}') from exc
        if blocked:
            raise Blocked(blocked)
        (out / 'account.json').write_text(json.dumps(account))  # fingerprints only
        watcher = Watcher(out, next(t for t in prepare.TASKS['tasks'] if t['id'] == task_id)['allowed'])
        watcher.start()
        try:
            record = cell.run(out, dict(runtime, auth=str(auth), scratch=str(auth)))
        finally:
            (out / 'watcher.json').write_text(json.dumps(watcher.finish()))
    finally:
        shutil.rmtree(auth, ignore_errors=True)
        if auth.exists():
            raise Unsafe(f'{name}: credential copy {auth} not removed')
    if record.get('teardown') != 'CLEAN':
        raise Unsafe(f'{name}: teardown {record.get("teardown")}: {record.get("teardown_error")}')
    return out, plan, record


def write(path, record):
    temp = path.with_name(f'.{path.name}.tmp')
    temp.write_text(json.dumps(record, indent=2))
    os.replace(temp, path)


def archive(out, why):
    """The one place a fault attempt goes: whole, as <cell>.fault-<n>, with fault.json (reason, login, usage)."""
    plan = out / 'plan.json'
    usage = records.usage(out, json.loads(plan.read_text())) if plan.is_file() else None
    out.mkdir(mode=0o700, exist_ok=True)  # stopped before its folder was made: the record alone
    (out / 'fault.json').write_text(json.dumps(dict(reason=why[0], login=why[1], usage=usage), indent=2))
    out.rename(out.with_name(f'{out.name}.fault-{len(list(out.parent.glob(out.name + ".fault-*"))) + 1}'))


def finished(out):
    result = out / 'run/result.json'
    return result.is_file() and bool(json.loads(result.read_text()).get('owner_status')) and (out / 'watcher.json').is_file()


def run_cell(runtime, name, task_id, arm, engine, blocked, stop):
    """Attempts until a verdict, or until an account fault ends the workers that need that login."""
    out = Path(runtime['output']) / name
    while not (out / 'verdict.json').is_file():
        if finished(out):
            plan, record = json.loads((out / 'plan.json').read_text()), json.loads((out / 'run/result.json').read_text())
            log(f'{name}: grading the finished owner again')
            why = fault(out, record)
        elif out.exists():
            record, why = None, ('an earlier run stopped during this attempt', None)
        else:
            log(f'{name}: start')
            try:
                out, plan, record = attempt(runtime, name, task_id, arm, engine)
                why = fault(out, record)
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                record, why = None, fault(out, None, exc)
        if why is None:
            verdict = dict(grade(out, plan, runtime), faults=faults(out))
            write(out / 'verdict.json', verdict)
            prior.prune(out)
            records.reduce(out)
            log(f'{name}: {verdict["status"]}' + (f' product_check_pass={verdict["checks"]["product_check_pass"]}'
                                                  if 'checks' in verdict else f' {verdict.get("reason", "")}'))
            return
        archive(out, why)
        if why[1]:  # no working login: no retry used; a login every cell carries that cannot be copied stops them all
            blocked[why[1]] = why[0]
            if record is None:
                stop.set()
            log(f'STOPPED {"every" if record is None else why[1]} worker: {why[1]} account: {why[0]}. Renew that login '
                f'or wait for its limit to reset, then run run.py again; {name} runs again then.')
            return
        found = faults(out)
        if sum(not f['login'] for f in found) >= 2:
            out.mkdir(mode=0o700)
            write(out / 'verdict.json', dict(name=name, task=task_id, arm=arm, engine=engine, status='MISSING',
                                             faults=found))
            log(f'{name}: missing after a second fault: {why[0]}')
            return
        log(f'{name}: fault, one more attempt: {why[0]}')


def faults(out):
    return [dict(attempt=p.name, **json.loads((p / 'fault.json').read_text())) for p in
            sorted(out.parent.glob(f'{out.name}.fault-*'), key=lambda p: int(p.name.rsplit('-', 1)[1]))]


def worker(runtime, engine, queue, lock, stop, blocked, failures):
    root = Path(runtime['output']).parent
    while not stop.is_set() and engine not in blocked:
        if (root / 'stop').exists():
            log('stop file found: ending between cells')
            return
        free = shutil.disk_usage(runtime['output']).free
        if free < FREE_BYTES:
            log(f'waiting: {free / 2**30:.1f} GiB free, 8 needed')
            time.sleep(60)
            continue
        with lock:
            if not queue:
                return
            row = queue.pop(0)
        try:
            run_cell(runtime, *row[:4], blocked, stop)
        except Exception as exc:  # an apparatus defect: stop every worker and report it
            failures.append(f'{row[0]}: {type(exc).__name__}: {exc}')
            stop.set()


def main(runtime_path, cells_path, workers):
    runtime = json.loads(Path(runtime_path).read_text())
    with open(Path(runtime['output']).parent / 'run.lock', 'w') as held:
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('another run.py is running on this runtime root', file=sys.stderr)
            return 2
        rows = [line.split('\t') for line in Path(cells_path).read_text().splitlines() if line.strip()]
        stop, blocked, failures = threading.Event(), {}, []
        queues = {engine: ([r for r in rows if r[3] == engine], threading.Lock()) for engine in OWNERS}
        threads = [threading.Thread(target=worker, args=(runtime, e, *queues[e], stop, blocked, failures))
                   for e in OWNERS for _ in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    for failure in failures:
        print(f'STOPPED: {failure}', file=sys.stderr)
    for login, why in blocked.items():
        print(f'STOPPED on the {login} login: {why}', file=sys.stderr)
    return 2 if failures or blocked else 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('runtime')
    parser.add_argument('cells')
    parser.add_argument('--workers', type=int, default=2, help='cells per engine at a time')
    args = parser.parse_args()
    sys.exit(main(args.runtime, args.cells, args.workers))

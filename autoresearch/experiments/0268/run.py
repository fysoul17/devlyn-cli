"""Run 0268 cells: run.py RUNTIME CELLS [--workers N]. Starts models: only the operator runs it.

Per cell (DESIGN "Launch", "Cells"): a clean home and working tree, the hehehe installer for H and HL, the owner in
0267's container with a per-cell credential copy, a watcher copying the allowed files every 2 s, then teardown,
the final tree (0267 locate), usage and proof of treatment (records.py), and the public checks, hidden rows and scope
under the host-wide check lock, then the Codex trace reduced (records.reduce). <output>/<cell>/verdict.json is written
whole; a cell that has one is skipped. An attempt that is not a finished owner run with a clean teardown, or in which
any session met an account limit, a failed login or an API outage (fault()), is archived whole as <cell>.fault-<n>;
then every worker stops after its current cell and run.py exits non-zero, naming the cell, the reason and what to do.
At the next start (start(), under run.lock, one run.py per runtime root): it refuses while a container of this
experiment exists, deletes leftover credential copies, and archives every attempt without a verdict that is not a
finished owner run with a clean teardown; such a run is graded again. A cell with two archived faults not caused by an
account is missing. A file named `stop` in the runtime root ends the run between cells.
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
ACCOUNT = re.compile('|'.join(r.pattern for r in (quota.prior.CLAUDE_LIMIT, quota.prior.CODEX_LIMIT, quota.prior.CODEX_AUTH)), re.I)
FREE_BYTES = 4 * 2**30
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


class Login(Exception):
    """The logins could not be copied for the cell: an account fault."""


def fault(out):
    """DESIGN "Cells": (reason, account) when the attempt in out is a fault, else None. account is True for an account
    limit or a failed login. An owner that ran to its end, or that the watchdog stopped, without one is an outcome."""
    hits = quota.classify(out)['execution']
    if hits:
        return f'{hits[0]["kind"]} ({hits[0]["path"]})', True
    end = next((e for e in reversed(records.stream(out)) if e.get('type') == 'result'), {})
    status = end.get('api_error_status')  # Claude: an API error ended the owner; a refused request (400) is an outcome
    if end.get('terminal_reason') == 'api_error' and (status is None or status in (401, 403, 429) or status >= 500):
        return f'Claude API error {status}: {end.get("api_error")}', status in (401, 403)
    for text in records.errors(out):  # every session's, an ephemeral reviewer's included
        if ACCOUNT.search(text) or OUTAGE.search(text):
            return f'{"account" if ACCOUNT.search(text) else "API outage"}: {text[:300]}', bool(ACCOUNT.search(text))
    result = json.loads((out / 'run/result.json').read_text()) if (out / 'run/result.json').is_file() else {}
    if (records.owner_id(out) is None or not result.get('owner_status') or result.get('teardown') != 'CLEAN'
            or not (out / 'watcher.json').is_file()):
        tail = (out / 'run/stderr').read_text(errors='replace').strip().splitlines()[-1:] if (out / 'run/stderr').is_file() else []
        return (f'not a finished owner run with a clean teardown: owner {records.owner_id(out)}, status '
                f'{result.get("owner_status")}, teardown {result.get("teardown")}' + (f': {tail[0][:300]}' if tail else '')), False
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
    """One attempt: prepare, both logins copied, the owner under the watcher, teardown. The credential copy goes in any
    case; one a killed run left is deleted at the next start."""
    # A folder name of its own per attempt: Docker Desktop may refuse to mount a path deleted and made again moments
    # before, as a second attempt would make it. cell.run puts its credential copy inside, under scratch/credentials.
    auth = Path(runtime['scratch']) / f'auth-{name}-{time.time_ns()}'
    try:
        out, _ = prepare_cell(runtime, name, task_id, arm, engine)
        auth.mkdir(mode=0o700)
        try:
            account, blocked = prior.snapshot_auth(dict(runtime, auth=str(auth)))
        except Exception as exc:  # the keychain, the Codex login file or the account request
            raise Login(f'{type(exc).__name__}: {exc}') from exc
        if blocked:
            raise Login(blocked)
        (out / 'account.json').write_text(json.dumps(account))  # fingerprints only
        watcher = Watcher(out, next(t for t in prepare.TASKS['tasks'] if t['id'] == task_id)['allowed'])
        watcher.start()
        try:
            cell.run(out, dict(runtime, auth=str(auth), scratch=str(auth)))
        finally:
            (out / 'watcher.json').write_text(json.dumps(watcher.finish()))
    finally:
        if auth.exists():
            shutil.rmtree(auth)


def write(path, record):
    temp = path.with_name(f'.{path.name}.tmp')
    temp.write_text(json.dumps(record, indent=2))
    os.replace(temp, path)


def archive(out, why):
    """The one place a fault attempt goes: whole, as <cell>.fault-<n>, with fault.json (reason, account, usage)."""
    plan = out / 'plan.json'
    usage = records.usage(out, json.loads(plan.read_text())) if plan.is_file() else None
    out.mkdir(mode=0o700, exist_ok=True)  # stopped before its folder was made: the record alone
    (out / 'fault.json').write_text(json.dumps(dict(reason=why[0], account=why[1], usage=usage), indent=2))
    out.rename(out.with_name(f'{out.name}.fault-{len(list(out.parent.glob(out.name + ".fault-*"))) + 1}'))


def faults(out):
    return [dict(attempt=p.name, **json.loads((p / 'fault.json').read_text())) for p in
            sorted(out.parent.glob(f'{out.name}.fault-*'), key=lambda p: int(p.name.rsplit('-', 1)[1]))]


def run_cell(runtime, name, task_id, arm, engine):
    """The cell to its verdict: None, or the line that stops the run after a fault."""
    out, why = Path(runtime['output']) / name, None
    if (out / 'verdict.json').is_file():
        return None
    if not out.exists():
        found = faults(out)
        if sum(not f['account'] for f in found) >= 2:
            out.mkdir(mode=0o700)
            write(out / 'verdict.json', dict(name=name, task=task_id, arm=arm, engine=engine, status='MISSING', faults=found))
            log(f'{name}: missing after a second fault not caused by an account')
            return None
        log(f'{name}: start')
        try:
            attempt(runtime, name, task_id, arm, engine)
        except Exception as exc:  # nothing the attempt left may be used: a fault, archived below
            why = f'{type(exc).__name__}: {exc}', isinstance(exc, Login)
    why = why or fault(out)
    if why:
        archive(out, why)
        return (f'{name}: {why[0]} (archived as an {"account" if why[1] else "other"} fault). '
                + ('Renew that login or wait for its limit to reset' if why[1] else 'Remove the cause')
                + ', then run run.py again.')
    plan = json.loads((out / 'plan.json').read_text())
    verdict = dict(grade(out, plan, runtime), faults=faults(out))
    write(out / 'verdict.json', verdict)
    prior.prune(out)
    records.reduce(out)
    log(f'{name}: {verdict["status"]}' + (f' product_check_pass={verdict["checks"]["product_check_pass"]}'
                                          if 'checks' in verdict else f' {verdict.get("reason", "")}'))
    return None


def start(runtime):
    """Before any cell, under the lock: None, or why the run cannot start. Leftover credential copies are deleted once
    no container of this experiment (one mounting from the runtime root) exists; attempts without a verdict that are
    not finished owner runs with a clean teardown are archived as faults."""
    root = str(Path(runtime['output']).parent)
    ids = subprocess.run(['docker', 'ps', '-aq'], capture_output=True, text=True, check=True).stdout.split()
    mounts = subprocess.run(['docker', 'inspect', '--format', '{{.Name}} {{range .Mounts}}{{.Source}} {{end}}', *ids],
                            capture_output=True, text=True, check=True).stdout.splitlines() if ids else []
    ours = [line.split()[0] for line in mounts if root in line]
    if ours:
        return f'containers of this experiment still exist: {", ".join(ours)}; remove them (docker rm -f), then start again'
    for copy in sorted(Path(runtime['scratch']).glob('*auth-*')):
        log(f'deleting a leftover credential copy: {copy}')
        shutil.rmtree(copy)
    for out in sorted(Path(runtime['output']).iterdir()):
        if out.is_dir() and '.fault-' not in out.name and not (out / 'verdict.json').is_file() and (why := fault(out)):
            archive(out, why)
            log(f'{out.name}: an earlier attempt archived as a fault: {why[0]}')
    return None


def worker(runtime, queue, lock, stop, stopped):
    root = Path(runtime['output']).parent
    while not stop.is_set():
        if (root / 'stop').exists():
            log('stop file found: ending between cells')
            return
        with lock:
            if not queue:
                return
            free = shutil.disk_usage(runtime['output']).free
            row = queue.pop(0) if free >= FREE_BYTES else None
        if row is None:
            log(f'waiting: {free / 2**30:.1f} GiB free, {FREE_BYTES // 2**30} needed')
            time.sleep(60)
            continue
        try:
            line = run_cell(runtime, *row[:4])
        except Exception as exc:  # an apparatus defect; a finished attempt is graded again at the next start
            line = f'{row[0]}: {type(exc).__name__}: {exc}. Fix the apparatus, then run run.py again.'
        if line:
            stopped.append(line)
            stop.set()


def main(runtime_path, cells_path, workers):
    runtime = json.loads(Path(runtime_path).read_text())
    with open(Path(runtime['output']).parent / 'run.lock', 'w') as held:
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('another run.py is running on this runtime root', file=sys.stderr)
            return 2
        refused = start(runtime)
        if refused:
            print(f'REFUSED: {refused}', file=sys.stderr)
            return 2
        rows = [line.split('\t') for line in Path(cells_path).read_text().splitlines() if line.strip()]
        stop, stopped = threading.Event(), []
        queues = {engine: ([r for r in rows if r[3] == engine], threading.Lock()) for engine in OWNERS}
        threads = [threading.Thread(target=worker, args=(runtime, *queues[e], stop, stopped)) for e in OWNERS for _ in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    for line in stopped:
        print(f'STOPPED: {line}', file=sys.stderr)
    return 2 if stopped else 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('runtime')
    parser.add_argument('cells')
    parser.add_argument('--workers', type=int, default=2, help='cells per engine at a time')
    args = parser.parse_args()
    sys.exit(main(args.runtime, args.cells, args.workers))

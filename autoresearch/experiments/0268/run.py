"""Run 0268's cells: run.py RUNTIME CELLS [--workers N]. Starts models: only the operator runs it.

Per cell (DESIGN "Launch"): a home holding Codex's config only, the working tree, hehehe's installer for H, and the
owner in 0267's container shape with one read-only copy of the Codex login, made for the attempt and removed in a
finally. A fault is archived whole as <cell>.fault-<n> and stops the run (exit 2, naming the cell, the reason and
what to do); else usage, proof of treatment, the final tree and its checks go into <cell>/verdict.json. A cell with
a verdict is skipped; one with two faults not caused by an account is missing. A file named `stop` in the runtime
root ends the run between cells.
"""
import argparse
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import tomllib
import uuid

import records

HERE = Path(__file__).resolve().parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


prior = load('run_cell0268', HERE.parent / '0267/run_cell.py')
prepare, cell, locate, check, packet = prior.prepare, prior.cell_run, prior.locate, prior.check, prior.prepare.packet
OWNER = dict(engine='codex', model='gpt-6.3-astra', effort='xhigh')
SKILLS = {'D4': 'resolve', 'F10': 'full-resolve', 'F11': 'full-resolve', 'SMOKE': 'full-resolve'}
HOLD = ('Leave the finished change uncommitted in this checkout. Do not commit, create a branch or create a worktree. '
        "A tool's own files under `.devlyn/` or `.hehehe/` do not count as changes.")
ACCOUNT = re.compile(f'{prior.quota.prior.CODEX_LIMIT.pattern}|{prior.quota.prior.CODEX_AUTH.pattern}', re.I)
PROGRESS = threading.Lock()


def log(text):
    with PROGRESS:
        print(time.strftime('%H:%M:%S ') + text, flush=True)


def prompt_text(caller, arm, task_id):
    return (f'$hehehe:{SKILLS[task_id]} ' if arm == 'H' else '') + prepare.native_prompt(caller) + '\n\n' + HOLD


def subset(ours, theirs):
    """Every key we set is still there with our value."""
    if isinstance(ours, dict):
        return isinstance(theirs, dict) and all(k in theirs and subset(v, theirs[k]) for k, v in ours.items())
    return ours == theirs


def install(out, plan, runtime):
    """H: hehehe's own installer (install --global) in the cell image, offline, writing the cell's home; the Codex
    settings we set must survive it (the skill's injection is proof of treatment)."""
    home = Path(plan['home'])
    before = tomllib.loads((home / '.codex/config.toml').read_text())
    name = 'devlyn-0268-install-' + uuid.uuid4().hex
    try:
        done = subprocess.run(['docker', 'run', '--rm', '--name', name, '--network', 'none', '--cap-drop', 'ALL',
                               '--security-opt', 'no-new-privileges', '--env', 'HOME=/home/participant',
                               '--env', 'CODEX_HOME=/home/participant/.codex',
                               '--mount', f'type=bind,src={home},dst=/home/participant', '--mount',
                               f'type=bind,src={Path(runtime["control"]) / "packages/H"},dst=/install,readonly',
                               runtime['image'], 'node', '/install/package/bin/hehehe.mjs', 'install', '--global'],
                              capture_output=True, text=True, timeout=300)
    finally:  # a timed-out client leaves its container running
        subprocess.run(['docker', 'rm', '-f', name], capture_output=True)
    (out / 'install.log').write_text(f'exit {done.returncode}\n{done.stdout}\n{done.stderr}')
    after = tomllib.loads((home / '.codex/config.toml').read_text())
    if done.returncode or not subset(before, after):
        raise RuntimeError(f'{out.name}: hehehe install failed or changed our settings (install.log)')


def prepare_cell(runtime, name, task_id, arm):
    tasks = prepare.override_tasks(runtime['tasks_override'])
    task = next(t for t in tasks['tasks'] if t['id'] == task_id)
    out = Path(runtime['output']) / name
    out.mkdir(mode=0o700)
    cell_dir, home, harness = out / 'cell', out / 'home', out / 'harness'
    work = cell_dir / 'work'
    for folder in (cell_dir / 'trace', out / 'tmp', harness, home / '.codex'):
        folder.mkdir(parents=True)
    prepare.source(task, runtime, work, prepare.base)  # .devlyn/ excluded from Git's view
    with (work / '.git/info/exclude').open('a') as exclude:
        exclude.write('.hehehe/\n')
    head = prepare.git(work, 'rev-parse', 'HEAD')
    files = prepare.committed_tree(work, head)
    prepare.match_committed_tree(work, files)
    (home / '.codex/config.toml').write_text(prepare.codex_config(OWNER))
    request = task['request'] + ('\n\nREQUIREMENTS\n' + '\n'.join(task['obligations']) if task['obligations'] else '')
    issue = Path(runtime['sources']) / f'{task_id}-issue.json'  # its sha256 checked by setup.py
    caller = dict(request=request, allowed=task['allowed'], public_checks=task['public_checks'],
                  review_files=sorted(n for n in packet.tree(work) if packet.allowed(n, task['allowed'])),
                  original_context=issue.read_text() if 'issue_snapshot_sha256' in task else '', base_sha=head)
    (harness / 'caller.json').write_text(json.dumps(caller, indent=2))
    prompt = prompt_text(caller, arm, task_id)
    (out / 'prompt.txt').write_text(prompt)
    env = dict(HOME='/home/participant', CODEX_HOME='/home/participant/.codex', PYTHONPATH='src:/control/python',
               GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1', MYPY_CACHE_DIR='/tmp/.mypy_cache',
               CODEX_ROLLOUT_TRACE_ROOT='/cell/trace')
    plan = dict(name=name, task=task_id, arm=arm, engine='codex', model=OWNER['model'], effort=OWNER['effort'],
                skill=SKILLS[task_id] if arm == 'H' else None, wall_seconds=prepare.WALL_SECONDS, image=runtime['image'],
                cell=str(cell_dir), tmp=str(out / 'tmp'), home=str(home), harness=str(harness),
                control=str(Path(runtime['control']) / 'public'),
                install=str(Path(runtime['control']) / 'packages/D') if arm == 'D' else None, env=env,
                argv=(prepare.DEVLYN if arm == 'D' else []) + ['codex', *prepare.owner_argv('codex', OWNER, prompt)])
    (out / 'plan.json').write_text(json.dumps(plan, indent=2))
    (out / 'baseline.json').write_text(json.dumps(dict(task=task_id, arm=arm, source_sha=head, allocation_sha=head,
                                                       files=files), indent=2))
    if arm == 'H':
        install(out, plan, runtime)
    return out, plan


def owner(out, plan, login):
    """The owner's container (0267's shape, the Codex login copy its one credential, read-only) from creation to a
    proved teardown; its record is run/result.json, written whatever happens."""
    (out / 'run').mkdir()
    (out / 'home/.codex/auth.json').touch()  # the mount point
    name, volume = 'devlyn-0268-' + uuid.uuid4().hex, 'devlyn-0268-tmp-' + uuid.uuid4().hex
    record, cid, start = dict(owner_status=None), None, time.monotonic()
    try:
        cell.docker('volume', 'create', volume)
        argv = cell.create_argv(plan, name, volume, cell.mounts(plan, [(login, '/home/participant/.codex/auth.json', True)]),
                                plan['env'], plan['argv'])
        (out / 'run/started.json').write_text(json.dumps(dict(create_argv=argv, started_at=time.time()), indent=2))
        cid, start = cell.docker(*argv), time.monotonic()
        with (out / 'run/stdout').open('xb') as stdout, (out / 'run/stderr').open('xb') as stderr:
            process = subprocess.Popen(['docker', 'start', '-a', cid], stdout=stdout, stderr=stderr)
            try:
                record['owner_status'] = 'EXITED_0' if process.wait(timeout=plan['wall_seconds']) == 0 else 'EXITED_NONZERO'
            except subprocess.TimeoutExpired:
                record['owner_status'] = 'HANG_TIMEOUT'
    finally:
        record['seconds'] = time.monotonic() - start
        try:
            cid = cid or cell.docker('ps', '-aq', '--no-trunc', '--filter', f'name=^/{name}$') or None
            if cid:
                if json.loads(cell.docker('inspect', cid))[0]['State']['Running']:
                    cell.docker('kill', cid)
                state = json.loads(cell.docker('inspect', cid))[0]['State']
                record['container'] = dict(oom_killed=state.get('OOMKilled'), exit_code=state.get('ExitCode'))
                if state['Running'] or state['Pid'] != 0:
                    raise RuntimeError('container survived kill')
                cell.docker('rm', cid)
            cell.preserve_tmp(volume, Path(plan['tmp']), plan['image'])
            record['teardown'] = 'CLEAN'
        except (OSError, RuntimeError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as exc:
            record.update(teardown='FAILED', teardown_error=f'{exc} {getattr(exc, "stderr", "") or ""}'.strip())
        (out / 'run/result.json').write_text(json.dumps(record, indent=2))


class Login(Exception):
    """The Codex login cannot be used: an account fault."""


def attempt(runtime, name, task_id, arm):
    """One attempt: the login checked, the cell prepared, the owner on its own copy of the login, removed in any case
    (start() removes one a killed run left)."""
    data, account, blocked = prior.codex_login(runtime)
    if blocked:
        raise Login(blocked)
    out, plan = prepare_cell(runtime, name, task_id, arm)
    (out / 'account.json').write_text(json.dumps(dict(codex_account=account)))  # a fingerprint only
    login = Path(runtime['scratch']) / f'codex-auth-{name}-{time.time_ns()}.json'
    try:
        with os.fdopen(os.open(login, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400), 'wb') as copy:
            copy.write(data)
        owner(out, plan, login)
    finally:
        login.unlink(missing_ok=True)


def fault(out, trace):
    """DESIGN "Launch": (reason, account) when the attempt in out is a fault, else None. Any session's account limit,
    failed login, outage or failed model call is one, even when the owner went on to finish; so are an owner that did
    not start and a teardown not proved clean. A call the watchdog cut is none: its usage is a lower bound. A fault is
    an account's when a failure or the owner's stderr (0233's classifier) names a limit or a login."""
    failed, stderr = records.failures(out, trace), out / 'run/stderr'
    result = json.loads((out / 'run/result.json').read_text()) if (out / 'run/result.json').is_file() else {}
    if failed:
        why = f'failed model call: {failed[0][:300]}'
    elif records.owner_id(out) is None:
        tail = stderr.read_text(errors='replace').strip()[-300:] if stderr.is_file() else ''
        why = f'the owner did not start (status {result.get("owner_status")}): {tail}'
    elif result.get('teardown') != 'CLEAN':
        why = f'teardown {result.get("teardown")}: {result.get("teardown_error")}'
    else:
        return None
    account = [f[:300] for f in failed if ACCOUNT.search(f)] + [
        kind for _, kind in (prior.quota.prior.stderr_hits(stderr) if stderr.is_file() else ())]
    return (f'account: {account[0]}' if account else why), bool(account)


def grade(out, plan, runtime, trace):
    """Usage, proof of treatment, final tree and checks of a cell whose owner ran. Checks without a verdict (Docker did
    not start, say) raise: the run stops, and the next start grades the kept cell again. A materialized tree is kept
    (Docker Desktop may refuse to mount a path deleted and made again moments before), a partial one set aside."""
    result = json.loads((out / 'run/result.json').read_text())
    if (out / 'snapshot').exists() and not (out / 'snapshot.json').is_file():
        (out / 'snapshot').rename(out / f'snapshot.partial-{time.time_ns()}')
    verdict = dict(name=plan['name'], task=plan['task'], arm=plan['arm'], engine=plan['engine'],
                   owner_status=result['owner_status'], seconds=result['seconds'], container=result.get('container'),
                   treatment=records.treatment(out, plan, trace), usage=records.usage(trace, records.owner_id(out)))
    try:
        selection = (json.loads((out / 'snapshot.json').read_text()) if (out / 'snapshot.json').is_file()
                     else locate.locate(out))
    except locate.LocatorError as exc:
        return dict(verdict, status='NO_TREE', reason=str(exc))
    verdict['tree'] = dict(rule=selection['rule'], path=selection.get('path'), sha=selection.get('sha'))
    checks = prior.checked(out, runtime)
    return dict(verdict, status='GRADED', checks=dict({k: checks[k] for k in (
        'public_pass', 'oracle', 'scope_violations', 'changed', 'product_check_pass')}, public=commands(checks['public'])))


def commands(public):
    """Each public check command's result: passed or not."""
    return {' '.join(r['argv']): r['exit_code'] == 0 for r in public}


def write(path, record):
    temp = path.with_name(f'.{path.name}.tmp')
    temp.write_text(json.dumps(record, indent=2))
    os.replace(temp, path)


def archive(out, why):
    """The one place a fault attempt goes: whole, as <cell>.fault-<n>, with fault.json (reason, account, seconds, usage)."""
    usage = records.usage(records.read(out), records.owner_id(out)) if (out / 'run').is_dir() else None
    seconds = json.loads((out / 'run/result.json').read_text())['seconds'] if (out / 'run/result.json').is_file() else None
    out.mkdir(mode=0o700, exist_ok=True)  # stopped before its folder was made: the record alone
    (out / 'fault.json').write_text(json.dumps(dict(reason=why[0], account=why[1], seconds=seconds, usage=usage), indent=2))
    out.rename(out.with_name(f'{out.name}.fault-{len(list(out.parent.glob(out.name + ".fault-*"))) + 1}'))


def faults(out):
    return [dict(attempt=p.name, **json.loads((p / 'fault.json').read_text())) for p in
            sorted(out.parent.glob(f'{out.name}.fault-*'), key=lambda p: int(p.name.rsplit('-', 1)[1]))]


def run_cell(runtime, name, task_id, arm):
    """The cell to its verdict: None, or the line that stops the run after a fault."""
    out, why = Path(runtime['output']) / name, None
    if (out / 'verdict.json').is_file():
        return None
    if not out.exists():
        found = faults(out)
        if sum(not f['account'] for f in found) >= 2:
            out.mkdir(mode=0o700)
            write(out / 'verdict.json', dict(name=name, task=task_id, arm=arm, engine='codex', status='MISSING', faults=found))
            log(f'{name}: missing after a second fault not caused by an account')
            return None
        log(f'{name}: start')
        try:
            attempt(runtime, name, task_id, arm)
        except Exception as exc:  # nothing the attempt left may be used: a fault, archived below
            why = f'{type(exc).__name__}: {exc}', isinstance(exc, Login)
    trace = records.read(out) if why is None else None
    why = why or fault(out, trace)
    if why:
        archive(out, why)
        return (f'{name}: {why[0]} (archived as an {"account" if why[1] else "other"} fault). '
                + ('Renew that login or wait for its limit to reset' if why[1] else 'Remove the cause')
                + ', then run run.py again.')
    verdict = dict(grade(out, json.loads((out / 'plan.json').read_text()), runtime, trace), faults=faults(out))
    write(out / 'verdict.json', verdict)
    prior.prune(out)
    log(f'{name}: {verdict["status"]}' + (f' product_check_pass={verdict["checks"]["product_check_pass"]}'
                                          if 'checks' in verdict else f' {verdict.get("reason", "")}'))
    return None


def start(runtime):
    """Before any cell, under the lock: None, or why the run cannot start. Leftover login copies are deleted once no
    container mounting from the runtime root exists; attempts without a verdict that are faults are archived."""
    root = str(Path(runtime['output']).parent)
    ids = subprocess.run(['docker', 'ps', '-aq'], capture_output=True, text=True, check=True).stdout.split()
    mounts = subprocess.run(['docker', 'inspect', '--format', '{{.Name}} {{range .Mounts}}{{.Source}} {{end}}', *ids],
                            capture_output=True, text=True, check=True).stdout.splitlines() if ids else []
    ours = [line.split()[0] for line in mounts if root in line]
    if ours:
        return f'containers of this experiment still exist: {", ".join(ours)}; remove them (docker rm -f), then start again'
    for copy in sorted(Path(runtime['scratch']).glob('codex-auth-*')):
        log(f'deleting a leftover login copy: {copy}')
        copy.unlink()
    for out in sorted(Path(runtime['output']).iterdir()):
        if out.is_dir() and '.fault-' not in out.name and not (out / 'verdict.json').is_file() and (
                why := fault(out, records.read(out))):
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
            row = queue.pop(0)
        try:
            line = run_cell(runtime, *row[:3])
        except Exception as exc:  # an apparatus defect; a finished attempt is graded again at the next start
            line = f'{row[0]}: {type(exc).__name__}: {exc}. Fix the apparatus, then run run.py again.'
        if line:
            stopped.append(line)
            stop.set()


def main(runtime_path, cells_path, workers):
    runtime = json.loads(Path(runtime_path).read_text())
    rows = [line.split('\t') for line in Path(cells_path).read_text().splitlines() if line.strip()]
    if any(row[3] != 'codex' for row in rows):
        print('REFUSED: this runner holds a Codex login only; every row must name the codex engine', file=sys.stderr)
        return 2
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
        stop, stopped, lock = threading.Event(), [], threading.Lock()
        threads = [threading.Thread(target=worker, args=(runtime, rows, lock, stop, stopped)) for _ in range(workers)]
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
    parser.add_argument('--workers', type=int, default=2, help='cells at a time')
    args = parser.parse_args()
    sys.exit(main(args.runtime, args.cells, args.workers))

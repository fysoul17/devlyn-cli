"""Q9. Replay Claude file operations in stream order and grade the first-review cut after validating the final tree.

Port of 0266 R0 for a live 0267 root. The original mirror and public controls are available, including ruff.
Bash and file tool operations run only in the offline cell image with a fresh HOME. Never mounts a login.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import uuid

import check
import locate
import reviews


class Undetermined(Exception):
    """A cut cannot be attributed to this transcript."""


def docker(*args, **kwargs):
    return subprocess.run(['docker', *args], check=True, capture_output=True, text=True, timeout=300, **kwargs)


def apply_call(container, scripts, call, result, cwd):
    name, inp = call['name'], call['input']
    # The transcript records failed Bash commands too. They can leave partial edits.
    if name in ('Bash', 'Edit', 'Write', 'MultiEdit', 'NotebookEdit') and result is None:
        raise Undetermined(f"line {call['line']} has no tool result")
    block, detail, _ = result or ({}, None, None)
    if name == 'Bash':
        message = block.get('content', '')
        text = message if isinstance(message, str) else json.dumps(message)
        backgrounded = isinstance(detail, dict) and any(
            detail.get(k) for k in ('backgroundTaskId', 'backgroundedByUser', 'backgroundedByAssistant'))
        if inp.get('run_in_background') or backgrounded or 'moved to background' in text or 'moved to the background' in text:
            raise Undetermined(f"background Bash at line {call['line']}")
        # A script file keeps pkill/pgrep commands from matching their own argv (0266 R0).
        script = scripts / f"{call['line']}.sh"
        state = f"/tmp/.q9-cwd-{call['line']}"
        script.write_text(f"trap 'pwd > {state}' EXIT\n" + inp['command'] + '\n')
        limit = min(600, max(1, (inp.get('timeout') or 120000) // 1000))
        args = ['docker', 'exec', '-w', cwd, container, 'timeout', '--kill-after=5s', str(limit),
                'bash', '/q9/' + script.name]
        proc = subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=limit + 15)
        failed = bool(block.get('is_error')) or text.startswith('Exit code ')
        if proc.returncode == 124 or (proc.returncode != 0) != failed:
            raise Undetermined(f"Bash outcome differs at line {call['line']}")
        try:
            ended = docker('exec', container, 'cat', state).stdout.strip()
        except subprocess.CalledProcessError:
            raise Undetermined(f"unobserved Bash working directory at line {call['line']}") from None
        if ended == '/cell/work' or ended.startswith('/cell/work/'):
            return cwd if proc.returncode else ended
        return '/cell/work'
    if name in ('Write', 'Edit') and not block.get('is_error'):
        original = detail.get('originalFile') if isinstance(detail, dict) else None
        # Resolve symlinks and container-absolute paths in the container, never on the host.
        args = ['exec', '-i', '-w', cwd, container, 'python3', '-I', '/q9/edit.py']
        try:
            docker(*args, input=json.dumps([name, inp, original]))
        except subprocess.CalledProcessError:
            raise Undetermined(f"file preimage or operation differs at line {call['line']}") from None
    elif name not in ('Read', 'Grep', 'Glob', 'Agent', 'Task', 'Write', 'Edit', 'SendMessage',
                      'TaskCreate', 'TaskList', 'TaskGet', 'TaskUpdate', 'TaskOutput', 'TodoWrite',
                      'ToolSearch', 'Skill', 'WebSearch', 'WebFetch', 'AskUserQuestion'):
        raise Undetermined(f"unsupported tool at line {call['line']}")
    return cwd


def selected(root, baseline):
    """Materialize the product with the same receipt/changed-tree rule as the final verdict."""
    try:
        return locate.materialize(root, locate.select(root, baseline))
    except locate.LocatorError as exc:
        raise Undetermined('ambiguous or unavailable replay tree') from exc


def reconstruct(cell, runtime, cut, root, rows):
    scripts = root / 'scripts'
    scripts.mkdir()
    shutil.copyfile(Path(__file__).with_name('replay_edit.py'), scripts / 'edit.py')
    for folder in ('cell/work', 'cell/trace', 'home', 'tmp', 'pre'):
        (root / folder).mkdir(parents=True)
    name = 'q9-' + uuid.uuid4().hex
    baseline = json.loads((cell / 'baseline.json').read_text())
    control = Path(runtime['control'])
    package = control / 'packages/B/package'
    release = json.loads((package / 'release.json').read_text())['version']
    release_dir = Path('.devlyn/cli/releases/devlyn-cli') / release
    (root / 'home' / release_dir).mkdir(parents=True)
    argv = ['run', '-d', '--name', name, '--init', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
            '--security-opt', 'no-new-privileges', '--pids-limit', '256', '--memory', '4g', '--cpus', '2',
            '--user', '501:501', '-w', '/cell/work']
    mounts = [(root / 'cell', '/cell', False), (root / 'home', '/home/participant', False),
              (root / 'tmp', '/tmp', False), (cell / 'harness', '/harness', True), (scripts, '/q9', True),
              (control / 'public', '/control', True), (package.parent, '/install', True),
              (package, f'/home/participant/{release_dir}', True)]
    for src, dst, ro in mounts:
        argv += ['--mount', f'type=bind,src={src},dst={dst}' + (',readonly' if ro else '')]
    argv += ['--env', 'HOME=/home/participant', '--env', 'PYTHONPATH=src:/control/python',
             '--env', 'MYPY_CACHE_DIR=/tmp/.mypy_cache', '--env', 'GIT_CONFIG_GLOBAL=/dev/null',
             '--env', 'GIT_CONFIG_NOSYSTEM=1', runtime['image'], 'sleep', 'infinity']
    calls, results, _ = reviews.claude_tools(rows)
    cut_line = calls[cut]['line']
    for key, call in calls.items():
        if call['name'] in ('Bash', 'Write', 'Edit', 'MultiEdit', 'NotebookEdit') and call['line'] <= cut_line:
            if key not in results or results[key][2] >= cut_line:
                raise Undetermined('a file operation overlaps the review boundary')
    try:
        docker(*argv)
        docker('exec', name, 'git', 'clone', '-q', '--no-hardlinks', '/harness/mirror.git', '.')
        docker('exec', name, 'sh', '-ec', 'git branch --unset-upstream && git config user.name Participant && git config user.email participant@localhost'
               ' && git config commit.gpgsign false && echo .devlyn/ >> .git/info/exclude')
        if docker('exec', name, 'git', 'rev-parse', 'HEAD').stdout.strip() != baseline['allocation_sha']:
            raise Undetermined('base commit mismatch')
        snapshot = selected(root, baseline)
        if check.packet.tree(snapshot) != baseline['files']:
            raise Undetermined('base bytes or modes differ')
        shutil.rmtree(snapshot)
        cwd = {}
        for key, call in calls.items():
            if key == cut:
                snapshot = selected(root, baseline)
                snapshot.rename(root / 'pre/snapshot')
            parent = call['parent']
            cwd[parent] = apply_call(name, scripts, call, results.get(key), cwd.get(parent, '/cell/work'))
        final = check.packet.tree(selected(root, baseline))
    finally:
        # Fail visibly on unproved teardown, including daemon loss.
        removed = subprocess.run(['docker', 'rm', '-f', name], capture_output=True, text=True, timeout=60)
        if removed.returncode and 'no such container' not in removed.stderr.lower():
            raise RuntimeError('Q9 container teardown unproved')
    if final != check.packet.tree(cell / 'snapshot'):
        raise Undetermined('replayed final product differs from graded snapshot')
    if not (root / 'pre/snapshot').is_dir():
        raise Undetermined('review boundary missing')
    before = check.packet.tree(root / 'pre/snapshot')
    return dict(before_tree_sha256=hashlib.sha256(json.dumps(before, sort_keys=True).encode()).hexdigest(),
                changed_paths=sorted(p for p in before.keys() | final.keys() if before.get(p) != final.get(p)))


def outcomes(checks, witnesses, probe):
    return dict(product=checks['product_check_pass'], scope=checks['scope_violations'],
                public=[p['exit_code'] == 0 for p in checks['public']],
                oracle={row['id']: row['status'] for row in checks['oracle']},
                witnesses=witnesses, probe=probe)


def run_cell(cell, task, runtime, starts, root, judge, witnesses, probes):
    name = cell.name
    if starts.get('reviewed') is None:
        raise Undetermined('unresolved review starts')
    if not starts['reviewed']:
        return dict(state='no review')
    try:
        final = outcomes(json.loads((cell / 'checks.json').read_text()),
                         {stem: witnesses[stem][name]['result'] for stem, (t, _) in judge.WITNESSES.items() if t == task},
                         probes[name]['class'] if task in ('F10', 'F11') else None)
    except (FileNotFoundError, ValueError, KeyError, TypeError) as exc:
        raise Undetermined('missing or malformed final grading') from exc
    # A later unresolved launch cannot change the location of the first confirmed review.
    calls = starts['calls']
    line, cut = min((c['line'], key) for key, c in calls.items() if c['started'] and c['review'])
    if any(c['line'] < line and c['review'] is not False for c in calls.values()):
        raise Undetermined('unresolved launch before the first confirmed review')
    stdout = cell / 'run/stdout'
    if hashlib.sha256(stdout.read_bytes()).hexdigest() != starts['stdout_sha256']:
        raise Undetermined('review census transcript changed')
    rows = list(reviews.events(stdout))
    tree_record = reconstruct(cell, runtime, cut, root, rows)
    if not tree_record['changed_paths']:
        return dict(state='same tree', cut=cut, before=final, after=final, **tree_record)
    pre = root / 'pre'
    shutil.copy2(cell / 'baseline.json', pre / 'baseline.json')
    checks = check.check(pre, runtime)
    tree = pre / 'snapshot'
    label = 'q9-' + name
    before = {stem: judge.two_passes(judge.frozen(stem), tree, label, [], lambda _: None)['result']
              for stem in final['witnesses']}
    probe = judge.probe_attempts(tree, task, label, [], lambda _: None)['class'] if final['probe'] is not None else None
    return dict(state='changed tree', cut=cut, before=outcomes(checks, before, probe), after=final, **tree_record)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('runtime', type=Path)
    args = parser.parse_args()
    runtime = json.loads(args.runtime.read_text())
    os.environ['NX01_0267_RUNTIME'] = str(args.runtime.resolve())
    spec = importlib.util.spec_from_file_location('judge0267q9', Path(__file__).parent / 'results/operator/judge.py')
    judge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(judge)
    out = Path(runtime['output'])
    starts, witnesses, probes = (json.loads((out / file).read_text()) for file in
                                ('review-starts.json', 'witnesses.json', 'probes.json'))
    judge.SCRATCH.mkdir(parents=True, exist_ok=True)
    records = {}
    for line in (reviews.HERE / 'cells.tsv').read_text().splitlines():
        name, task, arm, config, _ = line.split()
        if (config, arm) != ('claude', 'B'):
            continue
        try:
            with tempfile.TemporaryDirectory(dir=runtime['scratch'], prefix='q9-') as tmp:
                records[name] = run_cell(out / name, task, runtime, starts.get(name, {}), Path(tmp), judge, witnesses, probes)
        except Undetermined as exc:
            records[name] = dict(state='undetermined', reason=str(exc))
        except FileNotFoundError as exc:
            if exc.filename == 'docker':
                raise
            records[name] = dict(state='undetermined', reason='cell evidence missing')
        print(name, records[name]['state'], flush=True)
    (out / 'pre-review.json').write_text(json.dumps(records, indent=2) + '\n')


if __name__ == '__main__':
    main()

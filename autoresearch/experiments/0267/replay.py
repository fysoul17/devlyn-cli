"""Q9. Grade the observed first-review cut, with verified Claude transcript replay for missing snapshots.

Port of 0266 R0 for a live 0267 root. The original mirror and public controls are available, including ruff.
Bash and file tool operations run only in the offline cell image with a fresh HOME. Never mounts a login.
"""
import argparse
from collections import Counter
from contextlib import ExitStack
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
import cut_grade
import locate
import recheck
import reviews
from replay_shell import Shell, Undetermined, checked_command, exit_status


def docker(*args, **kwargs):
    return subprocess.run(['docker', *args], check=True, capture_output=True, text=True, timeout=300, **kwargs)


def product_target(root, cwd, path):
    """Bind a plain worktree path. A symlink or a change to Git selection metadata needs other evidence."""
    work = root / 'cell/work'
    try:
        rel = (Path(cwd) / path).relative_to('/cell/work')
    except ValueError as exc:
        raise Undetermined('operation outside the worktree') from exc
    if (not rel.parts or any(p in ('..', '.git', '.devlyn', '.gitignore', '.gitattributes') for p in rel.parts)
            or any(part.is_symlink() for part in [work / rel, *(work / p for p in rel.parents)])):
        raise Undetermined('ambiguous product path')
    return work / rel


def verify_diff(detail, path, original, root):
    """A native diff is independent evidence: check the complete path set and both sides of every hunk."""
    diff = detail.get('bashEditDiff') if isinstance(detail, dict) else None
    if diff is None:
        return  # checked_command already proved the operation from its literal input
    if diff['moreFiles'] != 0 or any(diff.get(k) for k in ('shared', 'unavailable', 'skipped')):
        raise Undetermined('incomplete original Bash diff')
    files = diff['files']
    changed = path is not None and original != path.read_bytes()
    paths = ['/cell/work/' + str(path.relative_to(root / 'cell/work'))] if changed else []
    if [f['filePath'] for f in files] != paths or diff.get('changedFiles', paths) != paths:
        raise Undetermined('Bash changed paths differ from the transcript')
    if not changed:
        return
    old, new = original.decode().splitlines(keepends=True), path.read_bytes().decode().splitlines(keepends=True)
    a = b = 0
    for hunk in files[0]['hunks']:
        i = hunk['oldStart'] - bool(hunk['oldLines'])
        j = hunk['newStart'] - bool(hunk['newLines'])
        if i < a or j < b or old[a:i] != new[b:j]:
            raise Undetermined('unrecorded change between Bash hunks')
        lines = hunk['lines']
        if any(not line or line[0] not in ' +-' for line in lines):
            raise Undetermined('unsupported Bash hunk')
        before = [line[1:] + '\n' for line in lines if line[0] != '+']
        after = [line[1:] + '\n' for line in lines if line[0] != '-']
        a, b = i + len(before), j + len(after)
        if (len(before) != hunk['oldLines'] or len(after) != hunk['newLines']
                or old[i:a] != before or new[j:b] != after):
            raise Undetermined('Bash preimage or postimage differs from recorded hunk')
    if old[a:] != new[b:]:
        raise Undetermined('unrecorded change after Bash hunks')


def bash_evidence(call, result):
    if not result or call['input'].get('run_in_background'):
        raise Undetermined('missing or background Bash result')
    block, detail, _ = result
    command = call['input']['command'].strip()
    expected, target = exit_status(block, detail), checked_command(command)
    if command.startswith(('python ', 'python3 ')) and not (isinstance(detail, dict) and detail.get('bashEditDiff')):
        raise Undetermined('Python write has no recorded file diff')
    return expected, target


def apply_call(container, scripts, call, result, shells, stack, created):
    name, inp = call['name'], call['input']
    parent = call['parent']
    cwd = shells[parent].cwd if parent in shells else '/cell/work'
    block, detail, _ = result or ({}, None, None)
    if name == 'Bash':
        command = inp['command'].strip()
        expected, target = call['bash_evidence']
        if command.startswith(('python ', 'python3 ')):
            work = scripts.parent / 'cell/work' / Path(cwd).relative_to('/cell/work')
            if any(p.suffix in ('.py', '.pyc', '.so') or (p / '__init__.py').exists()
                   for base in (work, work / 'src') if base.is_dir() for p in base.iterdir()):
                raise Undetermined('Python startup can import mutable checkout code')
        path = product_target(scripts.parent, cwd, target) if target else None
        # Existing plain files keep their permissions. A new file's mode depends on the live umask.
        if path:
            if expected != 0 or (path.exists() and not path.is_file()):
                raise Undetermined('unobserved mode or partial Bash write')
            if not path.exists():
                created.add(path)  # no later write: the sealed final tree independently binds its mode
        proposed = None
        if inp['command'].strip().startswith('cd '):
            dest = inp['command'].strip()[3:].split('&&', 1)[0].strip()
            proposed = Path(cwd) / dest
            if '..' in proposed.parts or not proposed.is_relative_to('/cell/work'):
                proposed = None  # run and observe physical pwd, even for a failed cd
            if proposed and proposed != Path('/cell/work') and not product_target(scripts.parent, cwd, dest).is_dir():
                raise Undetermined('unproved cd destination')
        if parent not in shells:
            shells[parent] = Shell(['docker', 'exec', '-i', container, 'bash', '--noprofile', '--norc'])
            stack.callback(shells[parent].close)
        script = scripts / f"{call['line']}.sh"
        script.write_text(inp['command'] + '\n')
        limit = min(600, max(1, (inp.get('timeout') or 120000) // 1000))
        original = path.read_bytes() if path and path.is_file() else b''
        shells[parent].run('/q9/' + script.name, expected, limit)
        if command.startswith('cd ') and (proposed is None or shells[parent].cwd != str(proposed)):
            raise Undetermined('cd destination differs')
        verify_diff(detail, path, original, scripts.parent)
        return
    if name in ('Write', 'Edit'):
        if block.get('is_error'):
            raise Undetermined('failed edit without a proved postimage')
        if not Path(inp['file_path']).is_absolute():
            raise Undetermined('file tool path has no absolute anchor')
        path = product_target(scripts.parent, cwd, inp['file_path'])
        if path in created or (path.exists() and not path.is_file()):
            raise Undetermined('file creation mode is unobserved')
        if not path.exists():
            created.add(path)
        if (not isinstance(detail, dict) or 'originalFile' not in detail or detail.get('userModified')
                or detail.get('filePath') != inp['file_path']):
            raise Undetermined('missing or modified file operation evidence')
        if name == 'Write':
            if detail.get('content') != inp['content']:
                raise Undetermined('Write postimage differs from requested content')
        elif (detail.get('oldString') != inp['old_string'] or detail.get('newString') != inp['new_string']
              or detail.get('replaceAll', False) != inp.get('replace_all', False)):
            raise Undetermined('Edit result differs from requested replacement')
        original = detail['originalFile']
        if (original is None) != (not path.exists()):
            raise Undetermined('recorded preimage existence differs')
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
    if any(r.get('cwd', '/cell/work') != '/cell/work' for _, r in rows
           if r.get('type') == 'system' and r.get('subtype') == 'init'):
        raise Undetermined('unproved initial working directory')
    calls, results, _ = reviews.claude_tools(rows)
    cut_line = calls[cut]['line']
    child_counts = Counter(c['parent'] for c in calls.values())
    end = 0
    for key, call in calls.items():
        if call['name'] in ('Task', 'Agent'):
            _, detail, _ = results.get(key, ({}, None, None))
            if not (isinstance(detail, dict) and detail.get('status') == 'completed'
                    and detail.get('totalToolUseCount') == child_counts[key]):
                raise Undetermined('child tool history is incomplete')
        modifies = call['name'] in ('Write', 'Edit', 'MultiEdit', 'NotebookEdit')
        if call['name'] == 'Bash':
            try:
                call['bash_evidence'] = bash_evidence(call, results.get(key))
            except Undetermined as exc:
                raise Undetermined(f"line {call['line']}: {exc}") from exc
            modifies = call['bash_evidence'][1] is not None or call['input']['command'].strip().startswith('cd ')
        if modifies:
            if key not in results or call['line'] <= end or results[key][2] <= call['line']:
                raise Undetermined('missing or overlapping file operation')
            end = results[key][2]
            if call['line'] < cut_line <= end or call['line'] == cut_line and key != cut:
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
        shells, created = {}, set()
        with ExitStack() as stack:
            for key, call in calls.items():
                if key == cut:
                    selected(root, baseline).rename(root / 'pre/snapshot')
                if call['name'] in ('Task', 'Agent') and call['parent'] in shells and shells[call['parent']].cwd != '/cell/work':
                    raise Undetermined('unproved child working directory')
                try:
                    apply_call(name, scripts, call, results.get(key), shells, stack, created)
                except Undetermined as exc:
                    raise Undetermined(f"line {call['line']}: {exc}") from exc
        final = check.packet.tree(selected(root, baseline))
    finally:
        # Fail visibly on unproved teardown, including daemon loss.
        removed = subprocess.run(['docker', 'rm', '-f', name], capture_output=True, text=True, timeout=60)
        if removed.returncode and 'no such container' not in removed.stderr.lower():
            raise RuntimeError(f'Q9 container teardown unproved for {name}')
    if not (cell / 'snapshot').is_dir() or final != check.packet.tree(cell / 'snapshot'):
        raise Undetermined('replayed final product differs from graded snapshot')
    if not (root / 'pre/snapshot').is_dir():
        raise Undetermined('review boundary missing')
    before = check.packet.tree(root / 'pre/snapshot')
    return dict(before_tree_sha256=hashlib.sha256(json.dumps(before, sort_keys=True).encode()).hexdigest(),
                changed_paths=sorted(p for p in before.keys() | final.keys() if before.get(p) != final.get(p)))


def outcomes(checks, witnesses, probe):
    if (type(checks['product_check_pass']) is not bool or not isinstance(checks['scope_violations'], list)
            or not all(isinstance(p, str) for p in checks['scope_violations'])
            or not all(type(p['exit_code']) is int for p in checks['public'])
            or not all(isinstance(p['id'], str) and p['status'] in ('PASS', 'FAIL', 'NOT_TRIGGERED') for p in checks['oracle'])
            or any(type(value) is not bool and value not in ('unresolved', 'not_applicable') for value in witnesses.values())
            or probe not in (None, 'other', 'unassessable', 'json_error_400', 'html_400')):
        raise Undetermined('malformed grading rows')
    return dict(product=checks['product_check_pass'], scope=checks['scope_violations'],
                public=[p['exit_code'] == 0 for p in checks['public']],
                oracle={row['id']: row['status'] for row in checks['oracle']},
                witnesses=witnesses, probe=probe)


def run_cell(cell, task, runtime, starts, root, judge, witnesses, probes):
    name = cell.name
    if starts.get('reviewed') is None:
        raise Undetermined('unresolved review starts')
    stdout = cell / 'run/stdout'
    rows, digest = reviews.transcript(stdout)
    if digest != starts['stdout_sha256']:
        raise Undetermined('review census transcript changed')
    if not starts['complete_transcript']:
        raise Undetermined('incomplete owner transcript')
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
    if any(c['line'] is None and c['review'] is not False for c in calls.values()):
        raise Undetermined('unlocated possible review start')
    line, cut = min((c['line'], key) for key, c in calls.items() if c['started'] and c['review'])
    if any(k != cut and c['review'] is not False and c['line'] <= line for k, c in calls.items()):
        raise Undetermined('unresolved launch before the first confirmed review')
    source = calls[cut].get('source')
    tree_record, missing = cut_grade.observed(cell, root, rows, line, cut, source)
    if tree_record is None:
        if source != 'Agent/Task':
            raise Undetermined(f'{missing}; external review has no replayable child stream')
        try:
            tree_record = reconstruct(cell, runtime, cut, root, rows)
        except Undetermined as exc:
            raise Undetermined(f'{missing}; transcript fallback: {exc}') from exc
        tree_record.update(evidence='verified transcript replay', snapshot_missing=missing)
    else:
        final_tree = check.packet.tree(cell / 'snapshot')
        before = check.packet.tree(root / 'pre/snapshot')
        tree_record.update(before_tree_sha256=hashlib.sha256(json.dumps(before, sort_keys=True).encode()).hexdigest(),
                           changed_paths=sorted(p for p in before.keys() | final_tree.keys()
                                                if before.get(p) != final_tree.get(p)))
    if not tree_record['changed_paths']:
        return dict(state='same tree', cut=cut, before=final, after=final, **tree_record)
    pre = root / 'pre'
    shutil.copy2(cell / 'baseline.json', pre / 'baseline.json')
    checks = check.check(pre, runtime)
    if len(checks['public']) != len(final['public']):
        raise Undetermined('public check inventory differs')
    failures = recheck.failed(checks)
    if failures:
        if task not in recheck.TASKS:
            raise Undetermined('failed pre-review row without a timing recheck')
        reruns = recheck.recheck_cell(runtime, pre, task)
        if any(reruns[row]['reruns'] != ['FAIL', 'FAIL'] for row in failures):
            raise Undetermined('failed pre-review row varied across timing rechecks')
        tree_record['timing_recheck'] = reruns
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
    # An absent report affects only cells that need it (e.g. B5 has no witnesses or probe).
    reports = []
    for file in ('review-starts.json', 'witnesses.json', 'probes.json'):
        try:
            data = json.loads((out / file).read_text())
            if not isinstance(data, dict):
                raise ValueError('expected a report keyed by cell or witness')
        except (OSError, ValueError) as exc:
            print(f'{file} unavailable ({type(exc).__name__})', flush=True)
            data = {}
        reports.append(data)
    starts, witnesses, probes = reports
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
        except Exception as exc:
            # Each cell has independent evidence and a unique container. Preserve the fault for the lead.
            records[name] = dict(state='undetermined', reason=f'{type(exc).__name__}: {exc}')
        print(name, records[name]['state'], flush=True)
    (out / 'pre-review.json').write_text(json.dumps(records, indent=2) + '\n')


if __name__ == '__main__':
    main()

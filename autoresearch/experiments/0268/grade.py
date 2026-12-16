"""Grade 0268's cells after the last one ran: grade.py RUNTIME candidates [CELLS] | grade.py RUNTIME [CELLS].
CELLS defaults to cells.tsv. The second form starts the assessor model; nothing else here runs a model.

candidates  every review candidate of the graded cells (records.candidates) goes to <root>/review-candidates.json, and
            each one without a label is printed; the lead labels them in <root>/review-labels.json as
            {"<cell>": {"<candidate id>": true | false}}, true for a review.
(default)   per graded cell, into <cell>/grade.json, each item once: the task's harm witnesses (D4, F10) and the
            malformed-JSON and quantity probes (F10, F11), each twice; costs; hehehe's coupling score (H, HL); for a
            labelled reviewed cell the tree before the first review (DESIGN "The stage inside a run"), graded with the
            same rows, witnesses and probes twice, and the final tree's rows once more; one blinded assessor. Only
            a valid assessor verdict is the assessment; any other record is kept under assessment_failures and tried
            again on the next run. A Codex account fault ends the assessor for this run with one line; the rest goes on.
"""
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


if __name__ == '__main__':
    os.environ['NX01_0267_RUNTIME'] = str(Path(sys.argv[1]).resolve())  # 0267's judge reads its runtime at import
judge = load('judge0268', HERE.parent / '0267/results/operator/judge.py')
run = load('run0268g', HERE / 'run.py')
records, check, packet, prior, assess, quota = run.records, run.check, run.packet, run.prior, run.prior.assess, run.quota
RUNTIME = judge.CONFIG
ASSESSOR = dict(engine='codex', model='gpt-6-astra', effort='high')
QTY = HERE / 'probe-qty.js'
COUPLING = re.compile(r'Final coupling score[*_`:\s]*\d+(\.\d+)?\s*/\s*10')  # Markdown around it allowed
WITNESSES = {task: [judge.frozen(stem) for stem in judge.HARM if judge.WITNESSES[stem][0] == task] for task in ('D4', 'F10')}


def manifests(out):
    folders = sorted((out / 'copies').iterdir(), key=lambda p: int(p.name))
    return [json.loads((folder / 'manifest.json').read_text()) for folder in folders]


def times(manifest):
    """When a copy's changes were made: each file's mtime, and the copy time for a deletion (made before it)."""
    return [f['mtime_ns'] / 1e9 for f in manifest['files'].values()] + [manifest['copied_at']] * len(manifest['deleted'])


def cut(found, t):
    """The last copy whose changes were all made before t (copies in order, each before t), or None when that tree
    cannot be fixed: the next copy holds a change made before t beside later ones, or a deletion that may be either."""
    n = -1
    for manifest in found:
        if any(x >= t for x in times(manifest)):
            break
        n += 1
    following = found[n + 1] if 0 <= n < len(found) - 1 else None
    if n < 0 or following and (any(f['mtime_ns'] / 1e9 < t for f in following['files'].values())
                               or following['deleted'] and found[n]['copied_at'] < t):
        return None
    return n


def last_edit(found):
    return max((x for manifest in found[1:] for x in times(manifest)), default=None)


def stage_tree(out, n, allowed):
    """The final tree with its allowed files as they stood in copy n; built aside, then moved into place once."""
    dest = out / 'grade-stage' / f'copy-{n}'
    if dest.is_dir():
        return dest
    state = {}
    for k, manifest in enumerate(manifests(out)[:n + 1]):
        state.update({name: out / 'copies' / str(k) / 'files' / name for name in manifest['files']})
        for name in manifest['deleted']:
            state.pop(name, None)
    temp = dest.with_name(f'.{dest.name}.{time.time_ns()}')
    shutil.copytree(out / 'snapshot', temp, symlinks=True)
    for name in packet.tree(temp):
        if packet.allowed(name, allowed) and name not in state:
            (temp / name).unlink()
    for name, source in state.items():
        (temp / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, temp / name)
    temp.rename(dest)
    return dest


def rows(tree, task):
    """Public checks and hidden rows once more, under the host check lock."""
    with open(RUNTIME['check_lock'], 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = check.evaluate(tree, task, RUNTIME)
    return dict(public=all(r['exit_code'] == 0 for r in result['public']),
                rows={r['id']: r['status'] for r in result['rows']})


def agreed(attempts):
    classes = {a['class'] for a in attempts}
    return classes.pop() if len(classes) == 1 and 'unassessable' not in classes else 'unresolved'


def qty_once(tree, task, name, container):
    probe = judge.WITNESS_DIR / judge.PROBE[0]  # probe-qty.js reuses its request helpers
    if hashlib.sha256(probe.read_bytes()).hexdigest() != judge.PROBE[1]:
        raise ValueError(f'{probe}: bytes differ from the frozen probe sha256')
    with tempfile.TemporaryDirectory(prefix='qty-', dir=judge.SCRATCH) as temp:
        work, staged = Path(temp) / 'work', Path(temp) / 'witness'
        shutil.copytree(tree, work, symlinks=True)
        staged.mkdir()
        for path in (QTY, probe):
            shutil.copyfile(path, staged / path.name)
        done, cleanup_error, invalid = judge.docker_attempt(name, container, [
            '--network', 'none', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--user', '501:501',
            '--mount', f'type=bind,src={work},dst=/work', '--mount', f'type=bind,src={staged},dst=/witness,readonly',
            '-w', '/work', '-e', 'HOME=/tmp', RUNTIME['image'], 'node', f'/witness/{QTY.name}', task], 60)
    if invalid or isinstance(done, subprocess.TimeoutExpired) or done.returncode:
        return {'class': 'unassessable', 'detail': invalid or str(done)[-800:], 'cleanup_error': cleanup_error}
    try:
        result = json.loads(done.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError) as exc:
        result = {'class': 'unassessable', 'detail': str(exc)}
    return result


def outcomes(tree, task, name):
    """Witnesses and probes on one tree, each twice."""
    found = {w.stem: judge.two_passes(w, tree, name, [], lambda attempts: None) for w in WITNESSES.get(task, ())}
    if task in ('F10', 'F11'):
        for probe, once in (('malformed-json', judge.probe_once), ('qty', qty_once)):
            attempts = [once(tree, task, name, f'{probe}-{name}-{i}') for i in range(2)]
            found[probe] = dict(attempts=attempts, result=agreed(attempts))
    return found


def cost(out, plan, verdict, reviews):
    """Input after the last product edit, and the review stage's input: the reviewers' own input plus the owner calls
    that launched them and read their results, each counted once. A missing part leaves the value None. A call is
    timed by when it was issued (records), so the call that made the last edit is not after it."""
    threads, trace = records.codex_threads(out), records.traced(out)
    calls = [(c['t'], c['input']) for c in records.claude_calls(out)] + [
        (c['t'], c['input']) for thread in threads.values() for c in thread['calls']] + [
        (c['t'], c['input']) for s in trace['sessions'] for c in s['calls'] if c['thread'] not in threads]
    edit, total = last_edit(manifests(out)), verdict['usage']['input_tokens']
    owner_calls = {(r[f'{k}_call'], r[f'{k}_input']) for r in reviews for k in ('launch', 'read')}
    stage = (None if any(None in pair for pair in owner_calls) or any(r['input'] is None for r in reviews) else
             sum(r['input'] for r in reviews) + sum(i for _, i in owner_calls))
    after = None if edit is None or total is None or any(None in c for c in calls) else sum(i for t, i in calls if t > edit)
    return dict(last_edit=edit, after_edit_input=after, stage_input=stage,
                stage_share=None if stage is None or not total else stage / total)


def coupling(out):
    """hehehe's architecture gate record: a final coupling score in any file under a `.hehehe` folder of the cell."""
    for root in ('cell', 'tmp'):
        for folder in (out / root).rglob('.hehehe'):
            for path in folder.rglob('*'):
                if path.is_file() and COUPLING.search(path.read_text(errors='replace')):
                    return True
    return False


def assessment(out):
    """0267's blinded assessor prompt with one seat, gpt-6-astra high, on a copy of the Codex login removed after:
    (its record, an account fault or None). Every attempt's folder is kept as assessment.<n>, one an interrupted run
    left included."""
    kept = lambda: out / f'assessment.{len(list(out.glob("assessment.*"))) + 1}'
    if (out / 'assessment').exists():
        (out / 'assessment').rename(kept())
    data, _, blocked = prior.codex_login(RUNTIME)
    if blocked:
        return dict(complete=None, error=blocked), blocked
    auth = Path(RUNTIME['scratch']) / f'assess-auth-{time.time_ns()}'
    auth.mkdir(mode=0o700)
    try:
        (auth / 'codex.json').touch(mode=0o600)
        (auth / 'codex.json').write_bytes(data)
        assess.TASKS = dict(assess.TASKS, assessors=[ASSESSOR])
        record = assess.assess(out, dict(RUNTIME, auth=str(auth)))[0]
    finally:
        shutil.rmtree(auth, ignore_errors=True)
    hits = quota.classify(out)['assessment']
    folder = kept()
    (out / 'assessment').rename(folder)
    return dict(record, folder=folder.name), f'{hits[0]["kind"]} ({hits[0]["path"]})' if hits else None


def graded(cells_path):
    out = Path(RUNTIME['output'])
    for line in Path(cells_path).read_text().splitlines():
        name = line.split('\t')[0]
        verdict = out / name / 'verdict.json'
        if verdict.is_file() and json.loads(verdict.read_text())['status'] == 'GRADED':
            yield out / name, json.loads((out / name / 'plan.json').read_text()), json.loads(verdict.read_text())


def candidates(cells_path):
    root = Path(RUNTIME['output']).parent
    labels = judge.read(root / 'review-labels.json')
    found = {out.name: records.candidates(out, plan) for out, plan, _ in graded(cells_path)}
    (root / 'review-candidates.json').write_text(json.dumps(found, indent=1))
    for cell, items in found.items():
        for item in items:
            if item['id'] not in labels.get(cell, {}):
                print(f'=== {cell} {item["kind"]} {item["id"]}\n{item["text"][:1500]}\n')


def grade(cells_path):
    root = Path(RUNTIME['output']).parent
    labels = judge.read(root / 'review-labels.json')
    judge.SCRATCH.mkdir(parents=True, exist_ok=True)
    stopped = None  # the assessor's account fault: no more assessor runs this time
    for out, plan, verdict in graded(cells_path):
        path, task, name = out / 'grade.json', plan['task'], out.name
        result = judge.read(path)

        def item(key, make):
            if key not in result:
                result[key] = make()
                run.write(path, result)
            return result[key]

        item('final', lambda: outcomes(out / 'snapshot', task, name))
        if plan['arm'] in ('H', 'HL'):
            item('coupling', lambda: coupling(out))
        found, marks = records.candidates(out, plan), labels.get(name, {})
        if all(c['id'] in marks for c in found):
            reviews = [c for c in found if marks[c['id']] is True]
            first = min((c['t'] for c in reviews), default=None)
            item('cost', lambda: cost(out, plan, verdict, reviews))
            item('stage', lambda: dict(reviewed=bool(reviews), first=first, copy=None if first is None or verdict[
                'watcher']['errors'] or not verdict['tree']['checkout'] else cut(manifests(out), first)))
            if result['stage']['copy'] is not None:
                tree = stage_tree(out, result['stage']['copy'], check.task(task)['allowed'])
                item('stage_rows', lambda: [rows(tree, task) for _ in range(2)])
                item('stage_outcomes', lambda: outcomes(tree, task, f'{name}-stage'))
                item('final_rows', lambda: rows(out / 'snapshot', task))
        else:
            print(f'{name}: review candidates without a label; cost and stage wait for them', flush=True)
        if 'assessment' not in result and stopped is None:
            found, stopped = assessment(out)
            result.update({'assessment': found} if isinstance(found.get('complete'), bool) else
                          {'assessment_failures': result.get('assessment_failures', []) + [found]})
            run.write(path, result)
            if stopped:
                print(f'STOPPED the assessor: Codex account: {stopped}. Renew that login or wait for its limit to '
                      'reset, then run grade.py again.', flush=True)
        print(f'{name}: graded' + ('' if 'assessment' in result else ', assessment missing'), flush=True)


if __name__ == '__main__':
    if sys.argv[2:3] == ['candidates']:
        candidates(sys.argv[3] if len(sys.argv) > 3 else HERE / 'cells.tsv')
    else:
        grade(sys.argv[2] if len(sys.argv) > 2 else HERE / 'cells.tsv')

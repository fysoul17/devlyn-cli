"""Grade 0268's cells after the last one ran: grade.py RUNTIME [CELLS]. Never dispatches models.

For each graded cell in CELLS (default cells.tsv), into <cell>/grade.json, each kept once made: the public checks and
hidden rows a second time, the witnesses (D4, F10) and the malformed-JSON and quantity probes (F10, F11), each twice,
and hehehe's coupling score (H); and the input by class, made on every run so a corrected records.CLASSES applies.
It prints each cell's input by class, unmatched commands and sessions other than the owner, for <root>/reviews.json.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import run

HERE = Path(__file__).resolve().parent
if __name__ == '__main__':
    os.environ['NX01_0267_RUNTIME'] = str(Path(sys.argv[1]).resolve())  # 0267's judge reads its runtime at import
judge = run.load('judge0268', HERE.parent / '0267/results/operator/judge.py')
records, check = run.records, run.check
RUNTIME = judge.CONFIG
QTY = HERE / 'probe-qty.js'
# Markdown around it and a bracketed note before the number allowed, as hehehe's done-criteria template writes it
COUPLING = re.compile(r'Final coupling score[*_`]*(\s*\([^)\n]*\))?[*_`:\s]*\d+(\.\d+)?\s*/\s*10')
WITNESSES = {task: [judge.frozen(stem) for stem in judge.HARM if judge.WITNESSES[stem][0] == task] for task in ('D4', 'F10')}


def rows(tree, task):
    """Public checks and hidden rows once more, under the host check lock."""
    with open(RUNTIME['check_lock'], 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = check.evaluate(tree, task, RUNTIME)
    return dict(public=run.commands(result['public']), rows={r['id']: r['status'] for r in result['rows']})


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


def coupling(out):
    """hehehe's architecture gate record: a final coupling score in any file under a `.hehehe` folder of the cell."""
    for root in ('cell', 'tmp'):
        for folder in (out / root).rglob('.hehehe'):
            for path in folder.rglob('*'):
                if path.is_file() and COUPLING.search(path.read_text(errors='replace')):
                    return True
    return False


def clip(text, n=1500):
    """A text bounded on its own: its start and its end."""
    text = str(text or '')
    return text if len(text) <= 2 * n else f'{text[:n]}\n[... {len(text) - 2 * n} characters left out ...]\n{text[-n:]}'


def report(name, verdict, found, trace, owner):
    total = found['input'] or 1
    print(f'== {name} input by class, of {found["input"]:,}{"" if verdict["usage"]["complete"] else " (at least)"}: '
          + ', '.join(f'{k} {v:,} ({v / total:.0%})' for k, v in sorted(found['classes'].items(), key=lambda kv: -kv[1])))
    for said in found['unmatched']:
        print(f'unmatched: {clip(said, 200)}')
    for thread, record in trace['threads'].items():
        if thread != owner:
            spent = sum(c['input'] or 0 for c in trace['calls'] if c['thread'] == thread)
            spawn = {k: '<encrypted>' if str(v).startswith('gAAAAA') else v for k, v in (record['spawn'] or {}).items()}
            print(f'-- session {thread}, {spent:,} input\nspawn arguments: {clip(json.dumps(spawn) if spawn else "none")}\n'
                  f'first prompt: {clip(record["prompt"])}\nfinal answer: {clip(record["answer"])}')


def grade(cells_path):
    judge.SCRATCH.mkdir(parents=True, exist_ok=True)
    for name in (line.split('\t')[0] for line in Path(cells_path).read_text().splitlines()):
        out = Path(RUNTIME['output']) / name
        verdict = judge.read(out / 'verdict.json')
        if verdict.get('status') != 'GRADED':
            continue
        plan = json.loads((out / 'plan.json').read_text())
        path, task = out / 'grade.json', plan['task']
        result = judge.read(path)
        for key, make in (('rows', lambda: rows(out / 'snapshot', task)), ('final', lambda: outcomes(out / 'snapshot', task, name)),
                          ('coupling', lambda: coupling(out))):
            if key not in result and (key != 'coupling' or plan['arm'] == 'H'):
                result[key] = make()
                run.write(path, result)
        trace, owner = records.read(out), records.owner_id(out)
        result['breakdown'] = records.breakdown(trace, owner, plan['arm'])
        run.write(path, result)
        report(name, verdict, result['breakdown'], trace, owner)


if __name__ == '__main__':
    grade(sys.argv[2] if len(sys.argv) > 2 else HERE / 'cells.tsv')

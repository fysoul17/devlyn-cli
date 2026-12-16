"""Grade 0268's cells after the last one ran: grade.py RUNTIME [CELLS]. Never dispatches models.

For each graded cell in CELLS (default cells.tsv), into <cell>/grade.json: public checks and hidden rows once more, the
witnesses (D4, F10) and the malformed-JSON and quantity probes (F10, F11) twice, each pass kept as it ends and not run
again, and the input by the classes in <root>/labels.json "calls". Every owner call of D and H goes to <root>/calls.json
to be classed; it prints each cell's input by class, other sessions ("reviews") and .hehehe folders ("coupling").
"""
import contextlib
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
HEREDOC = re.compile(r"(<<-?\s*(['\"]?)(\w+)\2[^\n]*\n)(.*?)(^[ \t]*\3(?=`|$))", re.S | re.M)  # ` ends a code cell's string
PATCH, HUNK = re.compile(r'\*\*\* Begin Patch.*?(\*\*\* End Patch|$)', re.S), re.compile(r'(\n(?!\*\*\* )[^\n]*)+')
ENCRYPTED = re.compile(r'gAAAAA[\w=-]+')
WITNESSES = {task: [judge.frozen(stem) for stem in judge.HARM if judge.WITNESSES[stem][0] == task] for task in ('D4', 'F10')}


def rows(tree, task):
    """Public checks and hidden rows once more, under the host check lock."""
    with open(RUNTIME['check_lock'], 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = check.evaluate(tree, task, RUNTIME)
    return dict(public=run.commands(result['public']), rows={r['id']: r['status'] for r in result['rows']})


def agreed(attempts):
    """A probe's result: the class both attempts gave, else fail when both failed, each its own way."""
    classes = {a['class'] for a in attempts}
    return (classes.pop() if len(classes) == 1 and 'unassessable' not in classes
            else 'fail' if classes <= {'html_400', 'other', 'fail'} else 'unresolved')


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
        return json.loads(done.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError) as exc:
        return {'class': 'unassessable', 'detail': str(exc)}


def outcomes(tree, task, name, passes, save):
    """Witnesses and probes on one tree, each twice. Each pass or attempt goes to save(key, attempts) as it ends; those
    in passes (key: attempts) are not run again."""
    found = {w.stem: judge.two_passes(w, tree, name, passes.get(w.stem, []), lambda a, key=w.stem: save(key, a))
             for w in WITNESSES.get(task, ())}
    if task in ('F10', 'F11'):
        for probe, once in (('malformed-json', judge.probe_once), ('qty', qty_once)):
            attempts = passes.get(probe, [])
            for i in range(len(attempts), 2):
                attempts = attempts + [once(tree, task, name, f'{probe}-{name}-{i}')]
                save(probe, attempts)
            found[probe] = dict(attempts=attempts, result=agreed(attempts))
    return found


def clip(text, n=1500):
    """A text bounded on its own: its start and its end."""
    text = str(text or '')
    return text if len(text) <= 2 * n else f'{text[:n]}\n[... {len(text) - 2 * n} characters left out ...]\n{text[-n:]}'


def shown(said, n=3000):
    """One thing a call ran, as written (a function tool's arguments decoded, encrypted texts hidden), bounded on its
    own: past 2n characters, heredoc and patch bodies are cut first, then its middle."""
    with contextlib.suppress(ValueError, AttributeError):  # a code cell's source or a patch is no JSON object
        said = '\n'.join(f'{k}: {v}' for k, v in json.loads(said).items())
    said = ENCRYPTED.sub('<encrypted>', said)
    if len(said) > 2 * n:
        said = HEREDOC.sub(lambda m: f'{m[1]}[... {len(m[4])} characters left out ...]\n{m[5]}', said)
        said = PATCH.sub(lambda m: HUNK.sub(lambda b: f'\n[... {b[0].count("\n")} patch lines left out ...]', m[0]), said)
    return clip(said, n)


def report(name, verdict, found, trace, owner):
    if found is None:
        print(f'== {name} input by class: none until labels.json "calls" classes each of its calls in calls.json')
    else:  # a class has input only when the run has
        print(f'== {name} input by class, of {found["input"]:,}{"" if verdict["usage"]["complete"] else " (at least)"}: '
              + ', '.join(f'{k} {v:,} ({v / found["input"]:.0%})' for k, v in sorted(found['classes'].items(), key=lambda kv: -kv[1])))
    for thread, record in trace['threads'].items():
        if thread != owner:
            spent = sum(c['input'] or 0 for c in trace['calls'] if c['thread'] == thread)
            print(f'-- session {thread} (task {record["task"]}), {spent:,} input\nfirst prompt: {clip(record["prompt"])}\n'
                  f'final answer: {clip(record["answer"])}')


def grade(cells_path):
    judge.SCRATCH.mkdir(parents=True, exist_ok=True)
    root, calls = Path(RUNTIME['output']).parent, []
    labels = judge.read(root / 'labels.json').get('calls', {})
    for name in (line.split('\t')[0] for line in Path(cells_path).read_text().splitlines()):
        out = Path(RUNTIME['output']) / name
        verdict = judge.read(out / 'verdict.json')
        if verdict.get('status') != 'GRADED':
            continue
        plan = json.loads((out / 'plan.json').read_text())
        path, task, arm = out / 'grade.json', plan['task'], plan['arm']
        result = judge.read(path)

        def save(key, attempts):
            result.setdefault('passes', {})[key] = attempts
            run.write(path, result)
        if 'rows' not in result:
            result['rows'] = rows(out / 'snapshot', task)
            run.write(path, result)
        if 'final' not in result:
            result['final'] = outcomes(out / 'snapshot', task, name, result.get('passes', {}), save)
        trace, owner = records.read(out), records.owner_id(out)
        calls += [dict(cell=name, n=n, arm=arm, task=task, ran=[dict(tool=tool, input=shown(said)) for tool, said in call['ran']])
                  for n, call in enumerate((c for c in trace['calls'] if c['thread'] == owner), 1) if arm != 'A']
        result['breakdown'] = records.breakdown(trace, owner, arm, labels.get(name, {}))
        run.write(path, result)
        report(name, verdict, result['breakdown'], trace, owner)
        for folder in (folder for where in ('cell', 'tmp') for folder in (out / where).rglob('.hehehe')):
            print(f'hehehe records: {folder}')
    run.write(root / 'calls.json', calls)


if __name__ == '__main__':
    grade(sys.argv[2] if len(sys.argv) > 2 else HERE / 'cells.tsv')

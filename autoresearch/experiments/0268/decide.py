"""DESIGN's labels and predictions from the graded cells: decide.py RUNTIME. Never dispatches models.

Reads each cell's verdict.json and grade.json and what the lead judged by reading, <root>/labels.json: "reviews"
{"<D cell>": true | false}, a session other than the owner reviewed the change (P4), and "coupling" {"<H feature cell>":
true | false}, hehehe recorded an actual coupling score (P6); writes results/decision.json and decision.txt. A cell
without a graded, proved verdict is missing: a label or count is decided only when every completion agrees. A lower
bound on input ("at least") feeds D's and H's cost ratio, a larger value only strengthening it, and leaves A Not decided.
"""
from itertools import combinations, product
import json
from math import exp, log
from pathlib import Path
from statistics import median
import sys

HERE = Path(__file__).resolve().parent
TASKS, FEATURES, HARNESSES = ('D4', 'F10', 'F11'), ('F10', 'F11'), ('D', 'H')
NOT = 'Not decided'
UNDECIDABLE = ('whether either harness completes more or less often than bare, short of that gap',
               'whether taking a candidate out loses anything', 'what a review step contributes', 'anything on Claude')
P7 = ('resume', 'backend-architecture', 'architecture-metrics', 'observability')


def read(path):
    return json.loads(path.read_text()) if path.is_file() else None


def cells(runtime, cells_path):
    out = Path(runtime['output'])
    for line in Path(cells_path).read_text().splitlines():
        name, task, arm = line.split('\t')[:3]
        verdict, grade = read(out / name / 'verdict.json'), read(out / name / 'grade.json') or {}
        cell = dict(name=name, task=task, arm=arm, grade=grade, record=verdict, verdict=None, input=None, complete=None, checks=None,
                    all_checks=None, shares=None, faults=[read(p / 'fault.json') for p in sorted(out.glob(f'{name}.fault-*'))])
        if verdict and verdict['status'] == 'GRADED' and verdict['treatment']['proved']:
            checks, usage, found = verdict['checks'], verdict['usage'], grade.get('breakdown')
            cell.update(verdict=verdict, input=usage['input_tokens'], complete=usage['complete'],
                        checks=checks['public_pass'] and all(r['status'] == 'PASS' for r in checks['oracle']),
                        all_checks=checks['product_check_pass'],
                        shares={k: v / found['input'] for k, v in found['classes'].items()}
                        if found and usage['complete'] and found['input'] else None)
        yield cell


def permutation(groups):
    """Exact two-sided permutation test over every within-task reassignment of the arms. groups: one (x, a) pair of
    value lists per task; the statistic is the sum over tasks of mean(x) - mean(a). Returns (statistic, p)."""
    observed, combined = 0.0, [0.0]
    for x, a in groups:
        pooled, k = list(x) + list(a), len(x)
        total = sum(pooled)
        observed += sum(x) / k - sum(a) / len(a)
        diffs = [s / k - (total - s) / len(a) for s in map(sum, combinations(pooled, k))]
        combined = [c + d for c in combined for d in diffs]
    return observed, sum(abs(s) >= abs(observed) - 1e-9 for s in combined) / len(combined)


def bounds(test, *groups):
    """A count predicate over groups of values that may be missing (None): its answer when every possible count of the
    missing ones agrees."""
    ranges = [range(sum(v is True for v in g), sum(v is True or v is None for v in g) + 1) for g in groups]
    answers = {test(*counts) for counts in product(*ranges)}
    return answers.pop() if len(answers) == 1 else NOT


def shared(runs, share, least, present=0):
    """Whether the median over runs of share(classes) is at least `least`, the class present in at least `present`
    runs; runs without a complete breakdown are taken at both extremes (none of their input, all of it)."""
    answers = set()
    for fill in (0.0, 1.0):
        values = [share(c['shares']) if c['shares'] else fill for c in runs]
        answers.add(median(values) >= least and sum(v > 0 for v in values) >= present)
    return answers.pop() if len(answers) == 1 else NOT


def pick(table, arm, tasks=TASKS):
    return [c for c in table if c['arm'] == arm and c['task'] in tasks]


def absent(table, arm):
    return [f'{a} {t}: no runs' for t in TASKS for a in (arm, 'A') if not pick(table, a, (t,))]


def cost(table, arm):
    """'Costs more than bare' for arm against A: per-task median input ratios, their geometric mean and the
    permutation p on log input; any missing run, or a lower bound in A, leaves it Not decided."""
    runs = pick(table, arm) + pick(table, 'A')
    entry = dict(label=NOT, missing=[c['name'] for c in runs if not c['input']] + absent(table, arm),
                 at_least=[c['name'] for c in runs if c['input'] and not c['complete']])
    if entry['missing'] or any(c['arm'] == 'A' and c['name'] in entry['at_least'] for c in runs):
        return entry
    inputs = lambda a, task: [c['input'] for c in pick(table, a, (task,))]
    ratios = {t: median(inputs(arm, t)) / median(inputs('A', t)) for t in TASKS}
    groups = [([log(v) for v in inputs(arm, t)], [log(v) for v in inputs('A', t)]) for t in TASKS]
    geomean, p = exp(sum(map(log, ratios.values())) / len(ratios)), permutation(groups)[1]
    return dict(entry, ratios=ratios, geomean=geomean, p=p, label='Costs more than bare' if geomean >= 1.25 and p < 0.05 else NOT)


def gap(table, arm):
    """'Large completion gap seen' for arm against A: the same test on the runs passing all checks with nothing
    outside scope, decided over every completion of the missing runs."""
    unknown = [c['name'] for c in pick(table, arm) + pick(table, 'A') if c['all_checks'] is None]
    if absent(table, arm):
        return dict(label=NOT, missing=unknown + absent(table, arm))
    answers, p = set(), None
    for fill in product((False, True), repeat=len(unknown)):
        value = dict(zip(unknown, fill))
        passes = lambda runs: [float(value.get(c['name'], c['all_checks'])) for c in runs]
        p = permutation([(passes(pick(table, arm, (t,))), passes(pick(table, 'A', (t,)))) for t in TASKS])[1]
        answers.add(p < 0.05)
    return dict(label='Large completion gap seen' if answers == {True} else NOT, missing=unknown, p=None if unknown else p,
                passes={a: sum(bool(c['all_checks']) for c in pick(table, a)) for a in (arm, 'A')})


def defects(cell):
    """DESIGN "Defect shown in run N": the same public command, hidden row, witness or probe failing twice on the run's
    final tree (both readings of the checks, both passes of a witness, both attempts of a probe, each its own way)."""
    verdict, grade = cell['verdict'], cell['grade']
    if verdict is None or 'rows' not in grade or 'final' not in grade:
        return None
    checks, again = verdict['checks'], grade['rows']
    found = [f'public check {c}' for c, ok in checks['public'].items() if not ok and again['public'].get(c) is False]
    found += [f'hidden row {r["id"]}' for r in checks['oracle'] if r['status'] == 'FAIL' and again['rows'].get(r['id']) == 'FAIL']
    return found + [f'{k}: {v["result"]}' for k, v in grade['final'].items() if v['result'] in (True, 'html_400', 'other', 'fail')]


def candidates(table, arm):
    """DESIGN "Candidate to take out": each class but work and mixed with at least 10% of the run's input at the median of
    the arm's six runs, present in at least four; for H also on its four feature runs alone, present in at least three."""
    runs, found = pick(table, arm), {}
    for name in sorted({k for c in runs if c['shares'] for k in c['shares']} - {'work', 'mixed'}):
        share = lambda classes, name=name: classes.get(name, 0.0)
        rules = [shared(runs, share, 0.10, 4)] + ([shared(pick(table, arm, FEATURES), share, 0.10, 3)] if arm == 'H' else [])
        found[name] = dict(label='Candidate to take out' if True in rules else NOT if NOT in rules else 'no',
                           median_share=median(c['shares'].get(name, 0.0) for c in runs if c['shares']))
    return found


def within(entry, low, high=float('inf')):
    """A ratio prediction low <= geometric mean <= high; an "at least" ratio decides it only when every larger one
    gives the same answer."""
    if 'geomean' not in entry:
        return NOT
    ratio = entry['geomean']
    if not entry['at_least']:
        return low <= ratio <= high
    return False if ratio > high else True if ratio >= low and high == float('inf') else NOT


def predictions(table, labels, judged):
    measured = lambda c, value: value if c['verdict'] else None
    html = lambda c: measured(c, c['grade'].get('final', {}).get('malformed-json', {}).get('result', 'unresolved'))
    return dict(
        P1={arm: bounds(lambda n: n >= 5, [c['checks'] for c in pick(table, arm)]) for arm in ('A', 'D', 'H')},
        P2=within(labels['H cost'], 2.5), P3=within(labels['D cost'], 2.0, 4.0),
        P4=bounds(lambda n: 1 <= n <= 3, [measured(c, judged.get('reviews', {}).get(c['name'])) for c in pick(table, 'D')]),
        P5=bounds(lambda n: n >= 3, [None if html(c) in (None, 'unresolved') else html(c) == 'html_400'
                                     for arm in ('A', 'D', 'H') for c in pick(table, arm, FEATURES)]),
        P6=bounds(lambda n: n >= 3, [measured(c, judged.get('coupling', {}).get(c['name'])) for c in pick(table, 'H', FEATURES)]),
        P7=shared(pick(table, 'H', FEATURES), lambda classes: sum(classes.get(k, 0.0) for k in P7), 0.15),
        P8=shared(pick(table, 'D'), lambda classes: classes.get('devlyn', 0.0), 0.10))


def decide(runtime, cells_path):
    table = list(cells(runtime, cells_path))
    labels = {f'{arm} {kind}': make(table, arm) for arm in HARNESSES for kind, make in (('cost', cost), ('gap', gap), ('candidates', candidates))}
    runs = {c['name']: dict(  # every attempt that ran an owner keeps its usage, measured or not
        task=c['task'], arm=c['arm'], measured=c['verdict'] is not None, usage=(c['record'] or {}).get('usage'),
        seconds=(c['record'] or {}).get('seconds'), shares=c['shares'], defects=defects(c), faults=c['faults'],
        outside_scope=c['verdict']['checks']['scope_violations'] if c['verdict'] else None,
        why=None if c['verdict'] else 'no verdict' if not c['record'] else
        'treatment not proved' if c['record']['status'] == 'GRADED' else c['record']['status']) for c in table}
    return dict(runs=runs, labels=labels, predictions=predictions(table, labels, read(Path(runtime['output']).parent / 'labels.json') or {}),
                undecidable=UNDECIDABLE)


def text(result):
    lines = ['== runs']
    for name, run in result['runs'].items():
        shares = ', '.join(f'{k} {v:.0%}' for k, v in sorted((run['shares'] or {}).items(), key=lambda kv: -kv[1]))
        usage = run['usage']
        cost = (f'input {"" if usage["complete"] else "at least "}{usage["input_tokens"]:,} output {usage["output_tokens"]:,} '
                f'seconds {run["seconds"]:.0f} calls {usage["calls"]}') if usage else 'no usage'
        lines.append(f'{name}: {cost} | ' + (f'{shares or "no breakdown"} | defects {run["defects"]} | outside scope '
                                             f'{run["outside_scope"]}' if run['measured'] else f'not measured: {run["why"]}'))
        lines += [f'  fault: {f["reason"]} account={f["account"]} seconds={f["seconds"] and round(f["seconds"])} usage={f["usage"]}' for f in run['faults']]
    lines.append('== labels')
    for key, entry in result['labels'].items():
        if key.endswith('candidates'):
            lines += [f'{key} {name}: {e["label"]} (median share {e["median_share"]:.0%})' for name, e in entry.items()]
        else:
            ratios = ' '.join(f'{t} {r:.2f}' for t, r in entry.get('ratios', {}).items())
            lines.append(f'{key}: {entry["label"]}' + (f' | ratios {ratios} geomean {"at least " if entry["at_least"] else ""}'
                                                       f'{entry["geomean"]:.2f}' if ratios else '')
                         + f' | {json.dumps({k: v for k, v in entry.items() if k not in ("label", "ratios", "geomean")})}')
    lines += ['== predictions'] + [f'{key}: {json.dumps(value)}' for key, value in result['predictions'].items()]
    lines += ['== not decidable at this size'] + [f'- {line}' for line in result['undecidable']]
    return '\n'.join(lines) + '\n'


if __name__ == '__main__':
    decision = decide(json.loads(Path(sys.argv[1]).read_text()), HERE / 'cells.tsv')
    (HERE / 'results').mkdir(exist_ok=True)
    (HERE / 'results/decision.json').write_text(json.dumps(decision, indent=1, default=str) + '\n')
    (HERE / 'results/decision.txt').write_text(text(decision))
    print(text(decision), end='')

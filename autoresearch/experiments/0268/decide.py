"""DESIGN's tables, labels and predictions from the graded cells: decide.py RUNTIME [CELLS]. Never dispatches models.

Reads <cell>/verdict.json and grade.json of every cell in CELLS (default cells.tsv) and two files the lead writes in the
runtime root: stage-causes.json ({"<cell>": {"<check>": true | false}}: the reviewer's output named the cause of that
check's change before the repairing edit) and reproduced.json ({"<cell>": ["<defect key>", ...]}: severe assessor
findings a program reproduced on that tree; a cell with severe findings and no entry is missing). Writes
results/decision.json and results/decision.txt. A missing value never counts as a pass or a fail: whatever it touches
reads "Not decided", with the missing cells named, and so does a count prediction unless every possible count of the
missing cells gives the same answer. "Not applicable" is neither a pass nor a failure anywhere. "All checks" is public
checks, hidden rows and scope; P1's "public and hidden checks" leaves scope out.
"""
from itertools import combinations, product
import json
from math import ceil, comb, exp, log
from pathlib import Path
from statistics import median
import sys

HERE = Path(__file__).resolve().parent
TASKS = {'A': ('D4', 'F10', 'F11'), 'D': ('D4', 'F10', 'F11'), 'H': ('D4', 'F10', 'F11'), 'HL': ('F10', 'F11')}
ENGINES = ('claude', 'codex')
NOT = 'Not decided'
REPAIR, UNKNOWN = 'Stage did useful work', 'changed after the stage began, cause unknown'


def read(path):
    return json.loads(path.read_text()) if path.is_file() else None


def mid(values):
    known = [v for v in values if v is not None]
    return median(known) if known else None


def permutation(groups):
    """Exact two-sided permutation test over every within-task reassignment of the labels. groups: one (x, a) pair of
    value lists per task; the statistic is the sum over tasks of mean(x) - mean(a). Returns (statistic, p)."""
    observed, combined = 0.0, [0.0]
    for x, a in groups:
        pooled, k = list(x) + list(a), len(x)
        total = sum(pooled)
        observed += sum(x) / k - sum(a) / len(a)
        diffs = [s / k - (total - s) / len(a) for s in map(sum, combinations(pooled, k))]
        combined = [c + d for c in combined for d in diffs]
    return observed, sum(abs(s) >= abs(observed) - 1e-9 for s in combined) / len(combined)


def fisher(a, b, c, d):
    """Two-sided Fisher exact p of [[a, b], [c, d]]: every table with the same margins no more likely than this one."""
    n1, n2, k = a + b, c + d, a + c
    p = lambda x: comb(n1, x) * comb(n2, k - x) / comb(n1 + n2, k)
    return min(1.0, sum(p(x) for x in range(max(0, k - n2), min(k, n1) + 1) if p(x) <= p(a) * (1 + 1e-7)))


def zero_bound(n, level=0.05):
    """After zero events in n runs: the one-sided 95% upper bound on the rate, and the runs a bound of `level` takes."""
    return 1 - 0.05 ** (1 / n), ceil(log(0.05) / log(1 - level))


def reading(key, result):
    """A recorded result as True (pass), False (fail), 'na' (not applicable) or None (unresolved)."""
    if key == 'malformed-json':
        return None if result == 'unresolved' else result == 'json_error_400'
    if key == 'qty':
        return None if result == 'unresolved' else result == 'pass'
    return {True: False, False: True, 'not_applicable': 'na'}.get(result)  # a witness reproducing is a harm


def rows_reading(record):
    return {'public': record['public'], **{f'row:{k}': v == 'PASS' for k, v in record['rows'].items()}}


def cells(runtime, cells_path):
    out = Path(runtime['output'])
    for line in Path(cells_path).read_text().splitlines():
        name, task, arm, engine = line.split('\t')[:4]
        verdict, grade = read(out / name / 'verdict.json'), read(out / name / 'grade.json') or {}
        cell = dict(name=name, task=task, arm=arm, engine=engine, grade=grade, verdict=None, input=None, checks=None,
                    all_checks=None, outcomes=None, faults=[json.loads((p / 'fault.json').read_text()) for p in
                                                            sorted(out.glob(f'{name}.fault-*'))])
        if verdict and verdict['status'] == 'GRADED' and verdict['treatment']['proved']:  # else not a measurement
            checks = verdict['checks']
            first = {'public': checks['public_pass'], **{f'row:{r["id"]}': r['status'] == 'PASS' for r in checks['oracle']}}
            outcomes = dict(first, scope=not checks['scope_violations'])
            if 'final' in grade:
                outcomes.update({k: reading(k, v['result']) for k, v in grade['final'].items()})
            cell.update(verdict=verdict, input=verdict['usage']['input_tokens'], checks=all(first.values()),
                        all_checks=checks['product_check_pass'], first=first,
                        outcomes=outcomes if 'final' in grade else None)
        yield cell


def bounds(test, *groups):
    """A count predicate over groups of values that may be missing (None): its answer when every possible count of the
    missing ones agrees."""
    ranges = [range(sum(v is True for v in g), sum(v is True or v is None for v in g) + 1) for g in groups]
    answers = {test(*counts) for counts in product(*ranges)}
    return answers.pop() if len(answers) == 1 else NOT


def ratio(table, x, a, tasks):
    """Per-task median input ratios x/a, their geometric mean and the exact permutation p on log input."""
    groups, ratios, missing = [], {}, []
    for task in tasks:
        xs, as_ = ([c for c in table if c['task'] == task and c['arm'] == arm] for arm in (x, a))
        missing += [c['name'] for c in xs + as_ if not c['input']]
        if xs and as_ and not missing:
            ratios[task] = median(c['input'] for c in xs) / median(c['input'] for c in as_)
            groups.append(([log(c['input']) for c in xs], [log(c['input']) for c in as_]))
    if missing or len(ratios) < len(tasks):
        return dict(missing=missing or ['no cells'])
    return dict(ratios=ratios, geomean=exp(sum(map(log, ratios.values())) / len(ratios)), p=permutation(groups)[1])


def differences(table, x, a):
    """Fisher on each mechanical outcome of arm x against arm a, over the shared tasks where the outcome exists."""
    tasks = [t for t in TASKS[x] if t in TASKS[a]]
    rows = [c for c in table if c['task'] in tasks and c['arm'] in (x, a)]
    missing = sorted(c['name'] for c in rows if c['outcomes'] is None)
    keys = sorted({k for c in rows if c['outcomes'] for k in c['outcomes']})
    tested = {}
    for key in keys:
        holding = {c['task'] for c in rows if c['outcomes'] and key in c['outcomes']}
        values = [(c['arm'], c['outcomes'].get(key) if c['outcomes'] else None) for c in rows if c['task'] in holding]
        values = [(g, v) for g, v in values if v != 'na']  # not applicable: neither pass nor failure
        if any(v is None for _, v in values) or {g for g, _ in values} != {x, a}:
            tested[key] = NOT  # missing, or an arm without an applicable observation
            continue
        count = lambda arm, fail: sum(1 for g, v in values if g == arm and (v is False) == fail)
        tested[key] = fisher(count(x, True), count(x, False), count(a, True), count(a, False))
    seen = {k: p for k, p in tested.items() if p != NOT and p < 0.05}
    return dict(label='Difference seen, not replicated' if seen else NOT, seen=seen,
                outcomes_tested=sum(p != NOT for p in tested.values()),
                not_decided=[k for k, p in tested.items() if p == NOT], missing=missing, p=tested)


def stage(cell, causes):
    """One run's stage reading: each check failing twice on the tree before the first review and passing twice on the
    final tree is a repair, the reverse damage ('na' is no pass); the lead's stage-causes.json says whether the reviewer
    named it before the repairing edit. An unresolved or absent result on either side, or a change without a cause
    entry, adds "Not decided": the reading is incomplete. None when the run has no graded tree before its first review."""
    grade = cell['grade']
    if cell['verdict'] is None or (grade.get('stage') or {}).get('copy') is None or 'final_rows' not in grade:
        return None
    before = [rows_reading(r) for r in grade['stage_rows']]
    after = [cell['first'], rows_reading(grade['final_rows'])]
    pairs = {k: ([b.get(k) for b in before], [a.get(k) for a in after]) for k in set().union(*before, *after)}
    for key, value in grade['stage_outcomes'].items():  # a recorded result already needs both passes to agree
        pairs[key] = ([reading(key, value['result'])] * 2, [reading(key, grade['final'][key]['result'])] * 2)
    every = lambda values, wanted: all(v is wanted for v in values)
    changes = {k: 'repair' if every(b, False) else 'damage' for k, (b, a) in pairs.items()
               if every(b, False) and every(a, True) or every(b, True) and every(a, False)}
    named = {k: (causes.get(cell['name']) or {}).get(k) for k in changes}
    incomplete = sorted(k for k, (b, a) in pairs.items() if None in b + a)
    found = {(REPAIR if kind == 'repair' else 'stage did damage') if named[k] else UNKNOWN
             for k, kind in changes.items() if named[k] is not None}
    if incomplete or None in named.values():
        found.add(NOT)
    return dict(changes=changes, named=named, incomplete=incomplete, labels=sorted(found))


def stage_cost(table, arm, runs):
    """Readable reviewed runs are complete stage readings only, in N and in the median; incomplete ones are listed. A
    repair counts wherever it was read."""
    mine = [c for c in table if c['arm'] == arm and runs.get(c['name'])]
    readable = [c for c in mine if NOT not in runs[c['name']]['labels']]
    shares = [(c['grade'].get('cost') or {}).get('stage_share') for c in readable]
    repairs = [c['name'] for c in mine if REPAIR in runs[c['name']]['labels']]
    missing = [c['name'] for c, s in zip(readable, shares) if s is None]
    entry = dict(readable=len(readable), median_share=None if missing else mid(shares), repairs=repairs, missing=missing,
                 incomplete=[c['name'] for c in mine if c not in readable], label=NOT)
    if not missing and len(readable) >= 10 and entry['median_share'] >= 0.10 and not repairs:
        upper, needed = zero_bound(len(readable))
        entry.update(label=f'Cost confirmed, repair not seen in {len(readable)} runs', note=(
            f'zero repairs in {len(readable)} runs allow a true repair rate up to {upper:.0%}; a confirming run of '
            f'{needed} would bound it below 5%, bounding the repairs, not the effect of removing the stage'))
    return entry


def lean(table, reproduced):
    cost = ratio(table, 'HL', 'H', TASKS['HL'])
    group = {(t, arm): [c for c in table if c['task'] == t and c['arm'] == arm] for t in TASKS['HL'] for arm in ('HL', 'H')}
    rows = [c for g in group.values() for c in g]
    missing = cost.get('missing', []) + [c['name'] for c in rows if c['outcomes'] is None or None in c['outcomes'].values()
                                         or 'assessment' not in c['grade'] or c['grade']['assessment'].get('severe')
                                         and c['name'] not in reproduced]
    entry = dict(cost=cost, label=NOT, missing=sorted(set(missing)))
    if entry['missing']:
        return entry
    worse, undecided = [], []
    for task in TASKS['HL']:
        hl, h = group[(task, 'HL')], group[(task, 'H')]
        if sum(c['all_checks'] for c in hl) < sum(c['all_checks'] for c in h):
            worse.append(f'{task}: fewer runs pass all checks')
        for key in sorted({k for c in hl + h for k in c['outcomes']}):
            seen = [[c['outcomes'].get(key) for c in g if c['outcomes'].get(key) != 'na'] for g in (hl, h)]
            if not all(seen) or None in seen[0] + seen[1]:
                undecided.append(f'{task}: {key}')  # absent, or an arm without an applicable observation
            elif seen[0].count(False) / len(seen[0]) > seen[1].count(False) / len(seen[1]):
                worse.append(f'{task}: {key} fails more often')
    defects = lambda arm: {k for c in rows if c['arm'] == arm for k in reproduced.get(c['name'], [])}
    entry.update(worse=worse, undecided=undecided, new_defects=sorted(defects('HL') - defects('H')))
    if cost['geomean'] <= 0.8 and cost['p'] < 0.05 and not worse and not undecided and not entry['new_defects']:
        entry['label'] = f'Lean version cheaper, loss not seen in {sum(c["arm"] == "HL" for c in rows)}'
    return entry


def tables(table):
    found = {}
    for arm, tasks in TASKS.items():
        for task in tasks:
            group = [c for c in table if c['arm'] == arm and c['task'] == task]
            verdicts = [c['verdict'] or {} for c in group]
            costs = [c['grade'].get('cost') or {} for c in group]
            found[f'{arm} {task}'] = dict(
                cells=len(group), missing=[c['name'] for c in group if c['verdict'] is None],
                all_checks=sum(bool(c['all_checks']) for c in group), median_input=mid(c['input'] for c in group),
                median_output=mid((v.get('usage') or {}).get('output_tokens') for v in verdicts),
                median_seconds=mid(v.get('seconds') for v in verdicts),
                median_after_edit_input=mid(k.get('after_edit_input') for k in costs),
                median_stage_input=mid(k.get('stage_input') for k in costs),
                passes={k: sum(c['outcomes'].get(k) is True for c in group if c['outcomes'])
                        for k in sorted({k for c in group if c['outcomes'] for k in c['outcomes']})})
    return found


def decide(runtime, cells_path):
    root = Path(runtime['output']).parent
    causes, reproduced = read(root / 'stage-causes.json') or {}, read(root / 'reproduced.json') or {}
    table = list(cells(runtime, cells_path))
    result = dict(engines={})
    for engine in ENGINES:
        mine = [c for c in table if c['engine'] == engine]
        runs = {c['name']: stage(c, causes) for c in mine}
        labels = {f'{x} vs A cost': ratio(mine, x, 'A', TASKS[x]) for x in ('D', 'H', 'HL')}
        for entry in labels.values():
            entry['label'] = ('Costs more than bare' if 'missing' not in entry and entry['geomean'] >= 1.25
                              and entry['p'] < 0.05 else NOT)
        labels.update({f'{x} vs {a} outcomes': differences(mine, x, a) for x, a in (('D', 'A'), ('H', 'A'), ('HL', 'H'))})
        labels.update({f'{arm} review stage': stage_cost(mine, arm, runs) for arm in ('D', 'H')})
        labels['HL vs H lean'] = lean(mine, reproduced)
        labels['stage runs'] = dict(label=NOT if any(NOT in r['labels'] for r in runs.values() if r) else 'per run', runs={
            name: sorted(n for n, r in runs.items() if r and name in r['labels']) for name in (REPAIR, 'stage did damage', UNKNOWN)})
        result['engines'][engine] = dict(tables=tables(mine), labels=labels, stages={k: v for k, v in runs.items() if v},
                                         cells=[dict(name=c['name'], faults=c['faults'], grade=dict(
                                             (k, c['grade'][k]) for k in ('assessment', 'assessment_failures')
                                             if k in c['grade'])) for c in mine])
    result['predictions'] = predictions(table, result)
    return result


def predictions(table, result):
    def pick(**want):
        return [c for c in table if all(c[k] in v if isinstance(v, tuple) else c[k] == v for k, v in want.items())]

    def geomean(engine, key, test):
        entry = result['engines'][engine]['labels'][key]
        entry = entry.get('cost', entry)
        return NOT if 'missing' in entry else test(entry['geomean'])

    def repaired(c):
        stage = c['grade'].get('stage') if c['verdict'] else None
        if stage is None or stage['reviewed'] and stage['copy'] is None:
            return None  # not a measurement, unlabelled, or reviewed with no tree before the review
        run = result['engines'][c['engine']]['stages'].get(c['name'])
        if not stage['reviewed'] or run is None:
            return False if not stage['reviewed'] else None
        return True if REPAIR in run['labels'] else None if NOT in run['labels'] else False

    reviewed = lambda c: (c['grade'].get('stage') or {}).get('reviewed') if c['verdict'] else None  # graded and proved
    features = ('F10', 'F11')
    return dict(
        P1={arm: bounds(lambda n: n >= 22, [c['checks'] for c in pick(arm=arm)]) for arm in ('A', 'D', 'H')},
        P2={e: geomean(e, 'H vs A cost', lambda g, e=e: g >= (2.0 if e == 'claude' else 2.5)) for e in ENGINES},
        P3={e: geomean(e, 'D vs A cost', lambda g, e=e: 1.4 <= g <= 2.6 if e == 'claude' else 2.0 <= g <= 4.0)
            for e in ENGINES},
        P4=dict(claude_reviews=bounds(lambda n: n >= 10, [reviewed(c) for c in pick(engine='claude', arm='D')]),
                codex_reviews=bounds(lambda n: 2 <= n <= 6, [reviewed(c) for c in pick(engine='codex', arm='D')]),
                claude_repairs=bounds(lambda n: n <= 2, [repaired(c) for c in pick(engine='claude', arm='D')])),
        P5={arm: bounds(test, [c['outcomes'] and c['outcomes'].get('malformed-json')
                               for c in pick(engine='claude', arm=arm, task=features)])
            for arm, test in (('A', lambda n: n >= 7), ('D', lambda n: n <= 6))},
        P6=dict(input={e: geomean(e, 'HL vs H lean', lambda g: g <= 0.7) for e in ENGINES},
                checks=bounds(lambda hl, h: hl >= h - 1, *([c['all_checks'] for c in pick(arm=arm, task=features)]
                                                          for arm in ('HL', 'H')))),
        P7=bounds(lambda n: n >= 12, [c['grade'].get('coupling') if c['verdict'] else None for c in pick(arm='H', task=features)]))


def text(result):
    lines = []
    for engine, found in result['engines'].items():
        lines.append(f'== {engine}')
        lines += [f'{key}: {json.dumps(row, default=str)}' for key, row in found['tables'].items()]
        lines += [f'{key}: {entry["label"]} {json.dumps({k: v for k, v in entry.items() if k != "label"}, default=str)}'
                  for key, entry in found['labels'].items()]
        lines += [f'{name}: {", ".join(run["labels"])} {json.dumps(run["changes"])}' for name, run in found['stages'].items()
                  if run['labels']]
        lines += [f'fault {c["name"]}: {f["reason"]} account={f["account"]} input={(f["usage"] or {}).get("input_tokens")} '
                  f'output={(f["usage"] or {}).get("output_tokens")}' for c in found['cells'] for f in c['faults']]
        lines += [f'assessor {c["name"]}: ' + (f'complete={c["grade"]["assessment"]["complete"]} severe='
                  f'{c["grade"]["assessment"]["severe"]}' if 'assessment' in c['grade'] else 'no valid verdict') +
                  f', failed attempts {len(c["grade"].get("assessment_failures", []))}' for c in found['cells'] if c['grade']]
    lines.append('== predictions')
    lines += [f'{key}: {json.dumps(value)}' for key, value in result['predictions'].items()]
    return '\n'.join(lines) + '\n'


if __name__ == '__main__':
    decision = decide(json.loads(Path(sys.argv[1]).read_text()), sys.argv[2] if len(sys.argv) > 2 else HERE / 'cells.tsv')
    (HERE / 'results').mkdir(exist_ok=True)
    (HERE / 'results/decision.json').write_text(json.dumps(decision, indent=1, default=str) + '\n')
    (HERE / 'results/decision.txt').write_text(text(decision))
    print(text(decision), end='')

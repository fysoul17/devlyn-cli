"""DESIGN "Cells": the chance that the cost label shows a true input ratio, by size: power.py prints the table and
the lean figure. Never dispatches models. 0267's archived Codex log inputs, centred per task and arm, are resampled;
a draw shows the label when decide.py's rule holds (geometric mean of per-task median ratios at least 1.25,
permutation p below 0.05); the lean figure asks it of a true 0.7x at most 0.8. Each generator is seeded by its case.
"""
import json
from math import exp, log
from pathlib import Path
import random
import re
from statistics import mean, median, stdev

import decide

ARCHIVE = Path.home() / '.local/share/nx01/archive/reports-0267/output'
DRAWS = 2000


def residuals():
    found = {}
    for path in sorted(ARCHIVE.glob('verdict-c*-codex-*-r*.json')):
        match = re.search(r'-(D4|F10|F11)-codex-([AB])-r\d\.json$', path.name)
        tokens = json.loads(path.read_text()).get('input_tokens') if match else None
        if tokens:
            found.setdefault(match.groups(), []).append(log(tokens))
    return [x - mean(logs) for _, logs in sorted(found.items()) for x in logs]


def chance(spread, tasks, repeats, ratio, shown):
    draw, hits = random.Random(f'{tasks}x{repeats}@{ratio}').choice, 0
    for _ in range(DRAWS):
        groups = [([log(ratio) + draw(spread) for _ in range(repeats)], [draw(spread) for _ in range(repeats)])
                  for _ in range(tasks)]
        found = exp(mean(log(median(map(exp, x)) / median(map(exp, a))) for x, a in groups))
        hits += shown(found) and decide.permutation(groups)[1] < 0.05
    return hits / DRAWS


if __name__ == '__main__':
    spread = residuals()
    print(f'{len(spread)} archived Codex cells, pooled log SD {stdev(spread):.2f}\n')
    print('| Size per arm | Chance to show a true 1.5x | 2x | 3x |\n|---|---|---|---|')
    for tasks, repeats in ((2, 2), (3, 2), (3, 3)):
        print(f'| {tasks} tasks x {repeats} | ' + ' | '.join(
            f'{chance(spread, tasks, repeats, r, lambda g: g >= 1.25):.0%}' for r in (1.5, 2, 3)) + ' |')
    print(f'\nA lean hehehe, 2 tasks x 3: a true 0.7x shows in {chance(spread, 2, 3, 0.7, lambda g: g <= 0.8):.0%}')

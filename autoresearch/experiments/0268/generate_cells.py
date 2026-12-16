"""DESIGN "Launch": generate_cells.py writes cells.tsv (18 rows of name, task, arm, engine, repeat; the slots take D4,
F10 and F11 in turn, each task's two A, two D and two H shuffled task by task with random.Random(268)) and smoke.tsv.
"""
from collections import Counter
from pathlib import Path
import random

HERE = Path(__file__).resolve().parent
TASKS, ARMS = ('D4', 'F10', 'F11'), ('A', 'A', 'D', 'D', 'H', 'H')


def generate(seed=268):
    shuffle, orders = random.Random(seed).shuffle, {}
    for task in TASKS:
        orders[task] = list(ARMS)
        shuffle(orders[task])
    rows, repeats = [], Counter()
    for slot in range(len(ARMS)):
        for task in TASKS:
            arm = orders[task][slot]
            repeats[task, arm] += 1
            rows.append((f'c{len(rows) + 1:03d}-{task}-codex-{arm}-r{repeats[task, arm]}', task, arm, 'codex', repeats[task, arm]))
    return rows, [(f'smoke-codex-{arm}', 'SMOKE', arm, 'codex', 0) for arm in ('A', 'D', 'H')]


if __name__ == '__main__':
    cells, smoke = generate()
    for name, rows in (('cells.tsv', cells), ('smoke.tsv', smoke)):
        (HERE / name).write_text(''.join('\t'.join(map(str, row)) + '\n' for row in rows))

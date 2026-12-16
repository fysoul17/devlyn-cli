"""Freeze 0268's schedule (DESIGN "Cells"): generate_cells.py writes cells.tsv and smoke.tsv. Runs nothing.

cells.tsv: 2 engines x (A, D, H on D4, F10, F11 + HL on F10, F11) x 4 repeats = 88 rows of name, task, arm, engine,
repeat; repeat by repeat and task by task, the order inside each block shuffled with random.Random(268). run.py gives
each engine its own queue in this order. smoke.tsv: the SMOKE task for A, D, H and HL on both engines.
"""
from pathlib import Path
import random

HERE = Path(__file__).resolve().parent
ENGINES = ('claude', 'codex')
ARMS = {'D4': ('A', 'D', 'H'), 'F10': ('A', 'D', 'H', 'HL'), 'F11': ('A', 'D', 'H', 'HL')}


def generate(seed=268):
    shuffle, rows = random.Random(seed).shuffle, []
    for repeat in range(1, 5):
        for task, arms in ARMS.items():
            block = [(task, arm, engine) for engine in ENGINES for arm in arms]
            shuffle(block)
            for _, arm, engine in block:
                rows.append((f'c{len(rows) + 1:03d}-{task}-{engine}-{arm}-r{repeat}', task, arm, engine, repeat))
    smoke = [(f'smoke-{engine}-{arm}', 'SMOKE', arm, engine, 0) for engine in ENGINES for arm in ('A', 'D', 'H', 'HL')]
    return rows, smoke


if __name__ == '__main__':
    cells, smoke = generate()
    for name, rows in (('cells.tsv', cells), ('smoke.tsv', smoke)):
        (HERE / name).write_text(''.join('\t'.join(map(str, row)) + '\n' for row in rows))

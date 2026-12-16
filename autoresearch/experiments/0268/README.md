# 0268 operator steps

[DESIGN.md](DESIGN.md) is the design. `R=~/.local/share/nx01/0268-live`; run each step from this folder.

1. `python3 -m pytest -q test_0268.py`: pure logic tests, no Docker and no model.
2. `python3 setup.py --root $R --codex-auth <absolute path of the Codex login>`: sources, control tree (packages D and H), image and `$R/runtime.json`; rerun it until it prints no `REFUSED`. A control tree built before the cut still holds package HL and is refused: remove `$R/control` and `$R/control.manifest.json` once, then rerun.
3. `python3 run.py $R/runtime.json smoke.tsv`: A, D and H on the SMOKE task (models start here).
4. In each `$R/output/smoke-codex-*/verdict.json` read `status` GRADED, `treatment.proved` true and `usage.complete` true; stop on any miss.
5. `python3 run.py $R/runtime.json cells.tsv --workers 2`: the 18 cells in order; `touch $R/stop` ends it between cells, and a rerun skips finished cells. A fault stops the run with the cell, the reason and what to do.
6. `python3 grade.py $R/runtime.json`: witnesses and probes on every graded cell, the input by class, and every session other than the owner. Check the unmatched lines it prints (a wrong row of `records.CLASSES` shows there; grade.py can be rerun after a fix), then write `$R/reviews.json` as `{"<cell>": true|false}` for the D cells (true: a session other than the owner reviewed the change).
7. `python3 decide.py $R/runtime.json`: writes `results/decision.json` and `results/decision.txt`; every "Not decided" names what is missing.
8. `python3 power.py`: DESIGN's power table from the 0267 archive.

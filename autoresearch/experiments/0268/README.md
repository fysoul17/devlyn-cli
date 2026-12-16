# 0268 operator steps

[DESIGN.md](DESIGN.md) is the design. `R=~/.local/share/nx01/0268-live`; run each step from this folder.

1. `python3 -m pytest -q test_0268.py`: pure logic tests, no Docker and no model.
2. `python3 setup.py --root $R --codex-auth <absolute path of the Codex login>`: sources, control trees, image and `$R/runtime.json`; rerun it until it prints no `REFUSED`.
3. `python3 run.py $R/runtime.json smoke.tsv`: the eight SMOKE cells (models start here).
4. In each `$R/output/smoke-*/verdict.json` read `status` GRADED, `treatment.proved` true (D: `devlyn_status`; H, HL: `skill_text`), `usage.input_tokens` set and `watcher.copies` above 1; stop on any miss.
5. Commit any fix the smoke needed; DESIGN.md's predictions stay as the commit that added this folder froze them.
6. `python3 run.py $R/runtime.json cells.tsv --workers 2`: the 88 cells; `touch $R/stop` ends it between cells, and a rerun skips finished cells.
7. `python3 grade.py $R/runtime.json candidates`: label every printed candidate in `$R/review-labels.json` as `{"<cell>": {"<id>": true|false}}` (true: a review).
8. `python3 grade.py $R/runtime.json`: witnesses, probes, costs, stage trees and the one assessor (a model) on every graded cell; rerun after more labels.
9. Write `$R/stage-causes.json` for each stage change decide.py would print, and `$R/reproduced.json` for every severe assessor finding a program reproduced (`[]` when none did).
10. `python3 decide.py $R/runtime.json`: writes `results/decision.json` and `results/decision.txt`; every "Not decided" names what is missing.

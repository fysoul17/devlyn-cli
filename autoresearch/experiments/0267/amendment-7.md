# 0267 Amendment 7 (2026-12-05)

[Amendment 6](amendment-6.md) archived the first attempt of c072-D4-claude-B-r7 as `c072-D4-claude-B-r7.stop-1`. That attempt's locator stopped on two accepted receipts of one tree and chose none, so its verdict records `scope_violations` null and a `scope_error`. The registered harm rule (`decide.py` `harm_line`) needs three things for every attempt that ran an owner, final or archived:

- its scope result;
- its name in its slot's harm check entry;
- a result for every harm witness of its task on its own tree.

Without a graded tree the attempt has no scope result and no witness result, so Claude's harm line would end `NOT_FINISHED`, naming it.

## The step

After the last cell, the lead runs one host step. Both lanes must have ended with `complete` and neither may be running, and the step runs before README step 19. It gives the attempt its graded tree and scope result through `run_cell.stop_evidence`, the function that takes them for every STOP whose owner ran once its teardown is proved. It uses the locator under Amendment 6's rule. Under that rule the locator selects receipt `6cac994e034d2ce19382526a`, with `47a22de29709c24a9b7088f1` as its one duplicate. Amendment 6 read that on 2026-12-04, and a copy of the archive gave the same on 2026-12-05.

```sh
python3 $X/amendment7.py "$R/runtime-smoke.json" c072-D4-claude-B-r7.stop-1
```

The step needs no Docker, model or login. Exit codes:

- **0**: the tree and scope result were taken.
- **1**: refused. Nothing was written, and the reason is printed.
- **2**: begun, but no tree and scope result were taken. The reason is printed, and a second run refuses on what was left. Steps 19-28 wait until the lead has looked.

## What it writes

It writes only into `output/c072-D4-claude-B-r7.stop-1/`:

- `snapshot/`: the selected commit's tree;
- `snapshot.json`: the selection;
- `checks.json`: `scope_violations` and `changed`.

The archived verdict, `verdict-c072-D4-claude-B-r7.stop-1.json`, keeps its bytes. Its SHA-256 `7dc3d0fd56ec06867e2510529b0b34253b99905144a470ed923598bd234da9d6` is the driver's receipt that c072 has spent its one amended redispatch (`driver.py` `amended_retry_archived`). After the step c072 therefore still gets no redispatch, and no latch on it can be cleared.

Because the verdict has no scope result, `decide.py` reads this attempt's scope result from its `checks.json`. That is the only reader change. The other readers already find the attempt the way they find the archives of c095 and c100:

- `judge.py run-all` runs the witnesses on every archived folder with a graded tree.
- `harm_check.py` checks every archived folder.
- `fc_judge.py` reads the owner status in the archived verdict and the witness results on the tree.
- `recheck.py`, `replay.py` and `reviews.py` read final attempts only.

## Refusals

The step refuses, writing nothing, unless all of these hold:

- the attempt named is `c072-D4-claude-B-r7.stop-1`;
- its archived verdict has the SHA-256 above and records a `CLEAN` teardown;
- its folder holds none of `snapshot`, `snapshot.json`, `checks.json` and `snapshot.partial`;
- the amended locator selects the receipt above, with exactly the one duplicate above;
- each lane's last event is `complete` over its 80 measured slots, and its lock is free.

It holds both lanes' locks until it ends, so no lane can start meanwhile. A second run refuses on the evidence the first one wrote.

## Independence

The step depends only on the apparatus fault, the locator STOP. It never depends on a product outcome: it runs whatever the slot's second attempt shows. The orchestrator does not read the attempt's evidence. The step prints only whether it took the tree and scope result. The witnesses, the harm check and the judges read them in steps 19-28, as they read every other attempt's.

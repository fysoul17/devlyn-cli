# 0267 Amendment 7 (2026-12-05)

[Amendment 6](amendment-6.md) archived the first attempt of c072-D4-claude-B-r7 as `c072-D4-claude-B-r7.stop-1`. That attempt's locator stopped on two accepted receipts of one tree and chose none, so its verdict records `scope_violations` null and a `scope_error`. The registered harm rule (`decide.py` `harm_line`) needs three things for every attempt that ran an owner, final or archived:

- its scope result;
- its name in its slot's harm check entry;
- a result for every harm witness of its task on its own tree.

Without a graded tree the attempt has no scope result and no witness result, so Claude's harm line would end `NOT_FINISHED`, naming it.

## The step

After the last cell, the lead runs one host step. Every measured slot must have a final verdict and no lane may be running, and the step runs before README step 19. It gives the attempt its graded tree and scope result through `run_cell.stop_evidence`, the function that takes them for every STOP whose owner ran once its teardown is proved. The locator selects the tree once, under Amendment 6's rule: receipt `6cac994e034d2ce19382526a`, with `47a22de29709c24a9b7088f1` as its one duplicate. Amendment 6 read that on 2026-12-04, and copies of the archive gave the same on 2026-12-05. The step writes that selection's tree and `snapshot.json` as `locate.locate` writes them, and `stop_evidence` takes the selection as given, so nothing selects twice.

```sh
python3 $X/amendment7.py "$R/runtime-smoke.json" c072-D4-claude-B-r7.stop-1
```

The step needs no Docker, model or login. Exit codes:

- **0**: the tree and scope result were taken.
- **1**: refused. Nothing was written, and the reason is printed.
- **2**: begun, but no tree and scope result were taken. The reason is printed. A tree it wrote is moved to `snapshot.partial`, as `stop_evidence` moves a tree it does not take, so no grader reads it. A second run refuses on what was left. Steps 19-28 wait until the lead has looked. An interrupted run counts as 2.

## What it writes

It writes only into `output/c072-D4-claude-B-r7.stop-1/`:

- `snapshot/`: the selected commit's tree;
- `snapshot.json`: the selection;
- `checks.json`: `scope_violations` and `changed`.

The archive is pinned and the computation is deterministic, so the step pins what it writes. A rehearsal on a fresh copy of the archive gave the pins on 2026-12-05, through `stop_evidence`'s ordinary path (`locate.locate`, then `check.scope`):

| Output | Pin |
| --- | --- |
| `snapshot/` (`run_cell.tree_sha256` without directory modes, which follow the umask) | `322c2b6ddaa30851703059d5190e2aa96e55fbb835b9fda9935db499ca6214c0` |
| `snapshot.json` (SHA-256) | `a52fbf51a5ccfa345a02385347a10351dc3a031c04279b6e2b4b6cffd90b27d0` |
| `checks.json` (SHA-256) | `b8eca4d524dafaf7a333a2831d84d3685d7cd2119f6586ee5943676c4572a84f` |

The step exits 0 only when all three match. A read error that a scan hides cannot then end in exit 0 with a wrong result.

The archived verdict, `verdict-c072-D4-claude-B-r7.stop-1.json`, keeps its bytes. Its SHA-256 `7dc3d0fd56ec06867e2510529b0b34253b99905144a470ed923598bd234da9d6` is the driver's receipt that c072 has spent its one amended redispatch (`driver.py` `amended_retry_archived`). After the step c072 therefore still gets no redispatch, and no latch on it can be cleared.

Because the verdict has no scope result, `decide.py` reads this attempt's scope result from its `checks.json`. It does so for this attempt only, and only when the verdict has the pinned STOP digest and `checks.json` the pin above. Every other attempt, and any other bytes, read as before. That is the only reader change. The other readers already find the attempt the way they find the archives of c095 and c100:

- `judge.py run-all` runs the witnesses on every archived folder with a graded tree.
- `harm_check.py` checks every archived folder.
- `fc_judge.py` reads the owner status in the archived verdict and the witness results on the tree.
- `recheck.py`, `replay.py` and `reviews.py` read final attempts only.

## Refusals

The step refuses, writing nothing, unless all of these hold:

- no driver process holds its lane's lock (`smoke`, `claude` or `codex`);
- every measured slot in `cells.tsv` has a final verdict (`COMPLETE` or `PRODUCT_INCOMPLETE`; only the status is read);
- the attempt named is `c072-D4-claude-B-r7.stop-1`;
- its archived verdict has the SHA-256 above and records a `CLEAN` teardown;
- its folder holds none of `snapshot`, `snapshot.json`, `checks.json` and `snapshot.partial` (an entry counts as absent only when `lstat` says it does not exist);
- its folder is as the STOP left it: `run_cell.tree_sha256` gives Amendment 6 repair 1's pin `1e6177a159095769254643d0eed9105579c28f5d947199cc06e8ca9f6aaeb6a5`, so the receipts, the baseline and everything else the step reads are the bytes the run left;
- the amended locator selects the receipt above, with exactly the one duplicate above.

It holds the three locks until it ends, so no lane can start meanwhile. A second run refuses on the evidence the first one wrote.

## Independence

The step depends only on the apparatus fault, the locator STOP. It never depends on a product outcome: it runs whatever the slot's second attempt shows. The orchestrator does not read the attempt's evidence. The step prints whether it took the tree and scope result, and the reason when it did not; it never prints their content. The witnesses, the harm check and the judges read them in steps 19-28, as they read every other attempt's.

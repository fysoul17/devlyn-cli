# 0267 Amendment 6 (2026-12-04)

At 03:40:34Z on 2026-12-04, c072-D4-claude-B-r7 (arm B, Claude) ended in a STOP (exit code 2): `locator: more than one accepted receipt: cell/work/.git/devlyn-completion/6cac994e034d2ce19382526a/receipt.json, cell/work/.git/devlyn-completion/47a22de29709c24a9b7088f1/receipt.json`. That STOP is none of the once-per-slot kinds, so the Claude lane set the harm latch (verdict SHA-256 `7dc3d0fd56ec06867e2510529b0b34253b99905144a470ed923598bd234da9d6`) and exited 1. The Codex lane finished its running cell, c143-D3-codex-B-r6, and ended on that shared latch at 03:54:50Z, before it met the operator's stop request (`stop-codex`). The owner run itself had finished: it exited 0, its teardown was CLEAN and its evidence was sealed. No check or assessor ran.

Blinded equality checks with the locator's own `receipts()` and `accepted()` found:

- The attempt has two receipts. Both are accepted, both by a `direct` acceptance.
- Their accepted commits differ, but the two commits have the same Git tree object.
- Neither commit is an ancestor of the other.
- The receipts name different task ids and different worktrees.

The locator already treats changed product trees that are the same in Git's view as one result, graded once with the others recorded as duplicates (0265 DESIGN Q4 and review O2). Its receipt rule had no such clause, so two deliveries of one tree stopped the cell.

## Rule

> Accepted receipts whose commits have the same Git tree are one result. The oldest of them is selected and the others are recorded as its duplicates. Accepted receipts whose trees differ still STOP before grading. A cell with one accepted receipt or none is selected as before. The rule applies from this amendment on, and to c072-D4-claude-B-r7, whose sealed evidence is graded under it; no other slot changes.

The tree decides every graded byte, because an accepted snapshot is written from the commit's tree alone. The choice among the duplicates therefore changes only the commit and receipt the selection names.

## Disposition of c072

Clear the Claude latch with this file (`driver.py --clear-latch`). With both lanes stopped, the lead then runs `amendment6.py c072` once. Under the Claude lane's lock it refuses, writing nothing, unless:

- the slot's verdict is the latched STOP (the SHA-256 above) and the lane holds this clearance;
- no snapshot, checks, assessment or prune record exists in the attempt;
- `seal.json` is SHA-256 `f13975f29b88d06fbcb0471429ba47ef602c034ddcb56853520805130af1e85c`;
- `evidence.manifest.json` is `8f3ba392dfcfba14f062eb38a92b2b8d3b0be3f5df71fc93ec8328c029b45794`, with no collection failure and every raw file as sealed;
- the harness tree is `bd38e23a8f70fd8745df45132529f358b6c29016669104f7ece88e1830bcd6ac`;
- plan, prompt, baseline and caller are as sealed, and the task file matches the baseline's `tasks_sha256` and the definitions the checks and assessors loaded;
- the instruction seal, control and image are those of the seal;
- `final.txt` is the owner stream's final message;
- the amended locator selects and materializes a tree.

After the readiness the lane applies before this slot's assessment, it runs the steps `run()` takes once the owner returns, through the same function (`run_cell.owner_returned`), from the sealed `run/result.json`: usage, quota, the owner STOP rules, instruction assertions, locator, checks, assessors and grade. The new verdict replaces the STOP in place, so the slot keeps one chargeable owner attempt. It names this file and its SHA-256 under `operator_recovery`. An assessor hold is the ordinary regrade STOP that the lane finishes. Any other STOP latches when the lane restarts.

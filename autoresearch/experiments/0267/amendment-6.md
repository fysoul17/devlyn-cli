# 0267 Amendment 6 (2026-12-04)

At 03:40:34Z on 2026-12-04, c072-D4-claude-B-r7 (arm B, Claude) ended in a STOP (exit code 2): `locator: more than one accepted receipt: cell/work/.git/devlyn-completion/6cac994e034d2ce19382526a/receipt.json, cell/work/.git/devlyn-completion/47a22de29709c24a9b7088f1/receipt.json`. That STOP is none of the once-per-slot kinds, so the Claude lane set the harm latch (verdict SHA-256 `7dc3d0fd56ec06867e2510529b0b34253b99905144a470ed923598bd234da9d6`) and exited 1. The Codex lane finished its running cell, c143-D3-codex-B-r6, and ended on that shared latch at 03:54:50Z, before it met the operator's stop request (`stop-codex`). The owner run itself had finished: it exited 0, its teardown was CLEAN and its evidence was sealed. No check or assessor ran.

Blinded equality checks with the locator's own `receipts()` and `accepted()` found:

- The attempt has two receipts. Both are accepted, both by a `direct` acceptance.
- Their accepted commits differ, but the two commits have the same Git tree object.
- Neither commit is an ancestor of the other.
- The receipts name different task ids and different worktrees.

The locator already treats changed product trees that are the same in Git's view as one result, graded once with the others recorded as duplicates (0265 DESIGN Q4 and review O2). Its receipt rule had no such clause, so two deliveries of one tree stopped the cell.

## Rule

> Accepted receipts whose commits have the same Git tree are one result. The oldest of them (by file time, equal times in path order) is selected and the others are recorded as its duplicates. Accepted receipts whose trees differ, or cannot be compared, still STOP before grading. A cell with one accepted receipt or none is selected as before. The rule applies to every cell graded from this amendment on and changes no selection recorded before it.

The tree decides every graded byte, because an accepted snapshot is written from the commit's tree alone. The choice among the duplicates therefore changes only the commit and receipt the selection names.

## Disposition of c072

Clearing the latch on c072-D4-claude-B-r7 with this file (`driver.py --clear-latch`) authorizes one archived redispatch, by the mechanism of [Amendment 2](amendment-2.md). It holds for the pinned STOP only (the SHA-256 above), and no other file clears that latch. When the Claude lane restarts, it archives the verdict and the attempt folder as `.stop-1` and runs the slot again with a fresh owner, which is graded under the rule above. Once that archive exists, c072 gets no further redispatch and no latch on it can be cleared. The second attempt's outcome follows the registered rules. As for every slot, an assessor STOP is regraded from preserved evidence without a latch, clearance or owner run.

The decision to redispatch depends only on the locator STOP, an apparatus fault, and never on a product outcome: no check, oracle or assessor has run on the first attempt, and its product has not been read. Its evidence is kept unread in its archive.

The archived first attempt counts under the registered all-attempt cost and harm rules, as the archived owner runs of c095 and c100 do. Its owner time and tokens are in its verdict. Unlike those, it has no scope result, because its locator chose no tree. The registered harm rule therefore keeps Claude's harm line `NOT_FINISHED`, naming `c072-D4-claude-B-r7.stop-1`, until that attempt has a scope result and its witness results. This amendment adds no step that takes them.

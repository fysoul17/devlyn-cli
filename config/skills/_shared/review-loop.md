# Review loop

Principle 4's forms: fill them into the prompts, all a started run sees. Commit the candidate, run the checks on that commit, review that commit. Uncommitted work stays frozen from the checks until the review ends.

## Builder brief

The request and its acceptance, then the contract, written before code:

| Invariant, in one sentence | The one place it holds | Consumers and entry points, found by search | Check that proves it |
|---|---|---|---|

Stateful behavior adds a closed table: a row per state, a column per event (start, stop, restart, duplicate, out of order, failure), each cell the next state or "refused".

The builder adds the consumers it finds, then builds, type-checks, lints and tests the packages it touched.

## Review prompt

Write the whole change to a file in your temporary folder, never in the checkout (`git diff --binary <base> <head>`; for uncommitted work, the diff against `HEAD` with the new files). A reviewer that cannot read it there gets the diff in its prompt. Hand each reviewer this, never the working conversation or the author's reasoning:

```text
Review the change <base commit>..<head commit> in <checkout>. Run only commands that read; edit, build and test nothing. <diff file> holds the whole change, and deleted lines are only there.
Request and acceptance: <...>
Contract: <the builder brief's table>
Checks that ran on <head commit>: <commands and results>
Families and rejections so far (later passes): <the handoff>

Report each CRITICAL or HIGH finding as one violated invariant:
- family: one above, or new with a short id
- invariant: one sentence
- cases: every failing input or state you find, with its wrong result
- where it must hold: the one place that makes every case impossible
- severity by its worst case: CRITICAL for a security hole; HIGH for wrong behavior or results, or lost or corrupted data. A finding without a concrete case is MEDIUM or lower.
On a later pass, for each family: which case is missing, and which other invariant does its repair endanger? Read the enforcing place and its callers, not only the diff. Settle each rejection: accept its reason, or name the case it gets wrong.
Propose no patches. End with CLEAN, or the number of CRITICAL and HIGH findings.
```

A repair needs the checks again, and another pass only when it answers a CRITICAL or HIGH. A new requirement is a new change with its own review. A drained task's required review records still name its final commit ([executor.md](../devlyn-ideate/references/executor.md)).

## Repair brief

Consolidate the findings by invariant. A recorded family that fails again counts for itself, whoever broke it; only a new defect goes to the family whose repair caused it. A family's rung is the number of passes it has failed:

| Rung | Repair |
|---|---|
| 1 | the steps below |
| 2 | replace the mechanism with a closed one, keeping the promised behavior; delete the earlier repair |
| 3 | one fresh builder rebuilds the slice from the handoff, not from the failed code |
| 4 and up | park the slice |

1. Reproduce the reported case in a failing test.
2. Add the invariant's other entry points, states and inputs, from a search and the state table.
3. Enforce the invariant at its one place; delete per-surface copies and what produces the cases.
4. Prove it with one table test over every case, plus the valid case that must still pass; delete the per-case tests it replaces.

The executor climbs rungs 1 to 3 itself and hands nothing on: rung 3's builder is a new subagent or run, and the executor still checks the slice, has it reviewed and delivers. A finding whose place the task may not change (check-only, out of scope) parks at once.

**Handoff**: the record; each family's invariant, cases, rung, enforcing place and mechanisms tried; each rejection's reason; the exact reviewers used. Rungs carry over.

**Parking**: the user's session says so in one line and delivers the rest without the slice. Once nothing else can run, it gives each slice parked in it one retry, as direct work: same requirements, acceptance and delivery, a new worktree, a fresh builder, the handoff, an untried mechanism, the finding's place in scope, a task name and branch no queue row has. The retry starts from the delivery target; for a local-only loop, from its report's `Bring into` target, else the branch the loop was added on, and its own branch becomes the one to bring in. Blocked tasks go along when that base holds their other prerequisites; report the others. A failed retry is reported as parked, with its handoff. Only the user can ask for another, or for a slice an earlier session parked.

## Record

One line per pass:

```text
Review 1: 2 HIGH (send-dedupe, rung 1; path-case, rejected); fixed
  path-case: no supported store ignores case
Review 2: 1 HIGH (send-dedupe, rung 2); fixed
Review 3: clean
```

Whoever opens or sees the pull request puts it in the body; work that stays local has it in the final report, never in a commit made after the review. The outcome is `fixed` or `parked`; a rejection's reason goes below.

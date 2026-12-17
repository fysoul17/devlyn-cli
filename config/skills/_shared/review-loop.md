# Review loop

Principle 4's forms. A run you start sees only its prompt: fill the form into it. Commit the candidate, run the checks on that commit, review that commit. Work that may not be committed stays frozen from the checks until the review ends.

## Builder brief

The request and its acceptance, then the contract, written before code:

| Invariant, in one sentence | The one place it holds | Consumers and entry points, found by search | Check that proves it |
|---|---|---|---|

Stateful behavior adds a closed table: a row per state, a column per event (start, stop, restart, duplicate, out of order, failure), each cell the next state or "refused".

The builder adds the consumers its own search finds, then builds, type-checks, lints and tests the packages it touched.

## Review prompt

Write the whole change to a file in your session's temporary folder, never in the checkout (`git diff --binary <base> <head>`; for uncommitted work, the diff against `HEAD` with the new files). A reviewer that cannot read it there gets the diff in its prompt. Hand each reviewer this, never the working conversation or the author's reasoning:

```text
Review the change <base commit>..<head commit> in <checkout>. Run only commands that read; edit, build and test nothing. <diff file> holds the whole change, and deleted lines are only there.
Request and acceptance: <...>
Contract: <the builder brief's table>
Checks that ran on <head commit>: <commands and results>
Families so far (later passes): <each with its invariant, rung, cases, the place that now enforces it and the test>
Rejected so far (later passes): <each finding with its reason>

Report each CRITICAL or HIGH finding as one violated invariant:
- family: one above, or new with a short id
- invariant: one sentence
- cases: every failing input or state you find, with its wrong result
- where it must hold: the one place that makes every case impossible
- severity by its worst case: CRITICAL for a security hole; HIGH for wrong behavior or results, or lost or corrupted data. A finding without a concrete case is MEDIUM or lower.
On a later pass, for each family: which case is missing, and which other invariant does its repair endanger? Read the enforcing place and its callers, not only the diff. Settle each rejection: accept its reason, or name the case it gets wrong.
Propose no patches. End with CLEAN, or the number of CRITICAL and HIGH findings.
```

A source change after the review needs the checks again, and another pass only when it answers a CRITICAL or HIGH. Where a drained task's contract requires review records, they must still name its final commit ([executor.md](../devlyn-ideate/references/executor.md)).

## Repair brief

Consolidate the findings by invariant. A defect a repair caused belongs to the family that repair was for, whatever the reviewer calls it. A family counts once per failed pass, and that count is its rung:

| Rung | Repair |
|---|---|
| 1 | the steps below |
| 2 | replace the mechanism with a closed one, keeping the promised behavior; delete the earlier repair |
| 3 | one fresh builder rebuilds the slice from the handoff, not from the failed code |
| 4 and up | park the slice: it does not ship, the rest moves on, the user is told in one line, a later run retries it |

1. Reproduce the reported case in a failing test.
2. Add every other entry point, state and input of the invariant, found by search and in the state table.
3. Enforce the invariant at its one place; delete per-surface copies and what produces the cases. Input the design must still take is refused when not recognized.
4. Prove it with one table test over every case, plus the valid case that must still pass; delete the per-case tests it replaces.

The executor climbs rungs 1 to 3 itself. Rung 3's builder is a new subagent or run; the executor still checks its slice, has it reviewed and delivers, so nothing is handed on.

**Handoff**, to that builder or a retry: every family with its invariant, cases, rung and the mechanisms tried, the rejections with their reasons, and the exact reviewers used. Rungs carry over, so a parked family that fails in its retry parks again.

**Parking**: a drained task is the slice, and its executor submits it as failed ([executor.md](../devlyn-ideate/references/executor.md)); the session that runs the drain adds the retry. In direct work the lead ships the independent slices as their own pull requests, names the parked one in its final report and, where the project has an ideate queue, adds its retry there.

## Record

One line per pass:

```text
Review 1: 1 CRITICAL, 2 HIGH (send-dedupe, rung 1; store-write, rung 1; path-case, rejected); fixed
  path-case: no supported store holds two names that differ only by case
Review 2: 1 HIGH (send-dedupe, rung 2); fixed
Review 3: clean
```

It goes in the pull request body (with `gh pr edit` where `task-complete.py` opened it) or, for work that stays local, in the final report; never in a commit made after the review. The outcome is `fixed` or `parked`; a rejected finding's reason goes on a line below.

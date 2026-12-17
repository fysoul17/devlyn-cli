# Review loop

Principle 4's forms. A run you start sees only its prompt: fill the form into it. One order holds everywhere: commit the candidate, run the checks on that commit, review that commit. Work that may not be committed is its own candidate: nothing edits the working tree from the checks until the review ends.

## Builder brief

The request and its acceptance, then the contract, written before code:

| Invariant, in one sentence | The one place it holds | Consumers and entry points, found by search | Check that proves it |
|---|---|---|---|

Stateful behavior adds a closed table: a row per state, a column per event (start, stop, restart, duplicate, out of order, failure), each cell the next state or "refused".

The builder adds every consumer its own search finds. Its checks are those of what it touched: build, type check, lint and the touched packages' tests.

## Review prompt

Write the whole change to `.devlyn/review.diff` in the checkout the reviewer reads (`git diff --binary <base> <head>`; for uncommitted work, the diff against `HEAD` with the new files), since not every reviewer can run Git. Hand each reviewer this, never the working conversation or the author's reasoning:

```text
Review the change <base commit>..<head commit> in <checkout>, read-only: do not edit, build or run anything. <checkout>/.devlyn/review.diff holds all of it, and deleted lines are only there.
Request and acceptance: <...>
Contract: <the builder brief's table>
Checks that ran on <head commit>: <commands and results>
Families so far (later passes): <each with its invariant, rung, cases, the place that now enforces it and the test>
Rejected so far (later passes): <each finding with its reason>

Report each CRITICAL or HIGH finding as one violated invariant:
- family: one above, or new with a short id
- invariant: one sentence
- cases: every case of it you find (input or state, then the wrong result), not only the first
- where it must hold: the one place that makes every case impossible
- severity by its worst case: CRITICAL for a security hole; HIGH for wrong behavior or results, or lost or corrupted data. A finding without a concrete case is MEDIUM or lower.
On a later pass, for each family: which case is missing, and which other invariant does its repair endanger? Read the enforcing place and its callers, not only the diff. Settle each rejection: accept its reason, or name the case it gets wrong.
Propose no patches. End with CLEAN, or the number of CRITICAL and HIGH findings.
```

A later commit that only settles MEDIUM or LOW findings needs the checks again, not another pass.

## Repair brief

Whoever consolidates the findings names the families. A defect a repair caused belongs to the family that repair was for, whatever the reviewer calls it, and a family counts once per pass. Each family is one repair, and its rung is the number of passes it has failed:

| Rung | Repair |
|---|---|
| 1 | the steps below |
| 2 | replace the mechanism with a closed one (a fact read, not inferred; a closed form, not a parser; a synchronous step, not a background one; a limit per thing, not one shared knob), keeping the promised behavior; delete the earlier repair |
| 3 | a fresh run rebuilds that slice alone from the request, the contract and the cases gathered, not from the failed code |
| 4 | park the slice: it does not ship, the rest moves on, the user is told in one line, and a fresh rebuild is retried later without being asked |

Rungs 3 and 4 belong to the outer owner, the lead of direct work or the drain, never to the executor it started: that executor returns the invariant, every case and the mechanisms tried, and exits. A drain takes them as a `parked` blocker and does the rest (`devlyn-ideate/references/executor.md`). A lead starts the fresh run itself; to park, it ships the independent slices as their own pull requests, names the parked one in its report and retries it before it ends the request.

1. Reproduce the reported case in a failing test.
2. Add every other entry point, state and input of the invariant, found by search and in the state table.
3. Enforce the invariant at its one place; delete per-surface copies and what produces the cases. Input the design must still take is refused when not recognized.
4. Prove it with one table test over every case, plus the valid case that must still pass; delete the per-case tests it replaces.

## Record

One line per pass, in the pull request body, or in the commit body of work that stays local:

```text
Review 1: 1 CRITICAL, 2 HIGH (send-dedupe, rung 1; store-write, rung 1; path-case, rejected); fixed
  path-case: no supported store holds two names that differ only by case
Review 2: 1 HIGH (send-dedupe, rung 2); fixed
Review 3: clean
```

The outcome is `fixed`, or `parked` when a family reached rung 4; a rejected finding's reason goes on a line below. Where `task-complete.py` opens the pull request, hand it these lines as `record`, in the acceptance file or a drained task's submission. `scorecard.py` reads them.

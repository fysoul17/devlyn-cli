# Review loop

The forms for a change that is reviewed (the session rules say which); the brief lines below go in every implementing brief. Fill the forms into the prompts, quoting every rule a prompt needs, never a rule's number. Run the checks on the candidate, one commit on its base; then the reviewers the user requires, else (also when none of them can start) one who has not seen the author's reasoning, review it; uncommitted work stays frozen through both. A repair amends the task's own commit, never its base (a drained task's `inputs_sha`), or, without one, is the first; nothing a review turned down is pushed.

## Builder brief

Every brief that starts someone to implement begins with these lines, word for word (the third only for work on a task branch):

```text
Send independent reads and searches together, in one step.
Read and return the lines that decide, never a whole file, log or command output.
Commit each finished step on <task branch>; when the checks pass, make them one commit on its base. Push nothing.
Message the lead only when done or blocked; a blocker comes with what you tried.
Before done, run: <checks>. Report each command with its real result, and what you did not verify.
```

Then the request in the user's own words and its acceptance and, for a reviewed change, the contract, written before code:

| Invariant, in one sentence | Who requires it, and where | The one place it holds | Consumers and entry points, found by search | Check that proves it |
|---|---|---|---|---|

Who requires a limit: `user`, only the user's own quoted words or a decision shown by the question they were asked and their answer, never a paraphrase or the rest of a document they approved; `base`, code (file:line), permissions, real limits or safety; `ours`, only where a named plan line, note, review or brief shows one of us added it, not merely carried it. Without proof, mark it unattributed and keep it. Briefing or briefed, keep the user's words quoted apart from additions; pass this definition on.

Stateful behavior adds a closed table: a row per state, a column per event (start, stop, restart, duplicate, out of order, failure), each cell the next state or "refused".

The builder adds consumers it finds, then builds, type-checks, lints and tests the touched packages.

## Review prompt

Write the whole change to a file in your temporary folder, never in the checkout (`git diff --binary <base> <head>`; uncommitted: against `HEAD`, with new files). A reviewer that cannot read it there gets it in the prompt. Hand each reviewer this, never the conversation or the author's reasoning:

```text
Review the change <base commit>..<head commit> in <checkout>. Run only commands that read; edit, build and test nothing. <diff file> holds the whole change, deleted lines included.
Request, in the user's own words, and acceptance: <...>
Contract: <the builder brief's table>
Who requires a limit: `user`, only the user's own quoted words or a decision shown by the question they were asked and their answer, never a paraphrase or the rest of a document they approved; `base`, code (file:line), permissions, real limits or safety; `ours`, only where a named plan line, note, review or brief shows one of us added it, not merely carried it. Without proof, mark it unattributed and keep it.
Repairs: Each repair first drops premises of ours the request holds without, its own included. A price (tokens, a request, latency) is no finding when the base's closest behaviour of the same kind pays it too (a new tool call against an existing one): decide it yourself, with one line why. Harm is judged by the base's actual outcome for the same user input and state: harm it gives is pre-existing; any other stays a finding until the user explicitly accepts that named harm. Safety, permissions and real limits are never waived.
Checks that ran on <head commit>: <commands and results>
Families and rejections so far (later passes): <the handoff>
Repair since the last pass (pass 3 on): <diff file of <commit that pass reviewed>..<head commit>>

First the contract: name each `ours` row the request holds without, and each source that does not show its row.
Read the enforcing place and its callers, not only the diff.
Then report each CRITICAL or HIGH finding as one violated invariant:
- family: one above, or new with a short id
- invariant: one sentence, and who requires it
- cases: every failing input or state you find, with its wrong result and what the base gives the same input and state (file:line)
- where it must hold: the one place that makes every case impossible
- severity by its worst case, under the Repairs line: CRITICAL for a security hole; HIGH for wrong behavior or results, or lost or corrupted data. A finding without a concrete case is MEDIUM or lower.
On pass 2, also for each family: which case is missing, and which other invariant does its repair endanger? Settle each rejection and dropped premise once: accept its reason, or name the case it gets wrong.
From pass 3 on, read only the repair since the last pass and what it calls: report each CRITICAL or HIGH it causes or leaves open, in a family above or new; in code it did not touch, only a CRITICAL. Raise no settled rejection again.
Propose no patches. End with CLEAN, or the number of CRITICAL and HIGH findings.
```

A spec or plan gets this prompt with the document in place of the change, twice at most: one pass to find, one to check the repair. It is never reviewed to clean or rebuilt: what is still CRITICAL or HIGH becomes a contract row with its cases for the code's review, or one question to the user when it changes what the request gets.

A repair needs the checks again, and another pass only when it answers a CRITICAL or HIGH or a drained task's contract wants its final commit reviewed ([executor.md](../devlyn-ideate/references/executor.md)). A new requirement is a new change with its own review.

## Repair brief

Put the review prompt's "Who requires a limit" and "Repairs" lines in every repair brief, word for word. Decide every finding before any repair, by the Repairs line and the user's own words. Repair only what stays CRITICAL or HIGH: each is one violated invariant, enforced at its one place for every case, with one test, or rejected with its reason. A note below HIGH changes nothing; it goes in the report. No repair may reject input the request allows or drop behavior it asks for.

Consolidate the findings by invariant. A recorded family that fails again counts for itself, whoever broke it; a new defect goes to the family whose repair caused it. A family's rung is the number of passes it has failed:

| Rung | Repair |
|---|---|
| 1 | the steps below |
| 2 | replace the mechanism with a closed one, keeping the promised behavior; delete the earlier repair |
| 3 | one fresh builder rebuilds the slice from the handoff, not the failed code |
| 4 and up | park the slice |

1. Reproduce the reported case in a failing test.
2. Add the invariant's other entry points, states and inputs, from a search and the state table.
3. Enforce the invariant at its one place; delete per-surface copies and what produces the cases.
4. Prove it with one table test over every case and the valid case that must still pass; delete the tests it replaces.

The executor climbs rungs 1 to 3 itself: rung 3's builder is a new subagent or run, and checks, review and delivery stay its own. A finding whose place the task may not change (check-only, out of scope) parks at once.

**Handoff**: the record; each family's invariant, who requires it, cases, rung, enforcing place and mechanisms tried; each rejection's reason; each accepted harm with the question and quoted answer; the exact reviewers used. Rungs carry over.

**Parking**: the user's session says so in one line and delivers the rest. Once nothing else can run, it retries each slice parked in it once, in turn, as direct work: same requirements, checks and delivery, minus limits of ours that forbade the finding's place; new worktree, fresh builder, the handoff, an untried mechanism, a task name and branch no queue row has. It starts from the delivery target; for a local-only loop, from the report's `Bring into` target, else the branch the loop was added on. A local-only loop's retry stays on its own branch: if it passes, the report's command targets it, also when the loop had none; if it fails, the loop's command stands. Blocked tasks go along when that base holds their other prerequisites; report the others, and a failed retry as parked, with its handoff. Only the user can ask for another, or for a slice an earlier session parked.

## Record

One line per pass:

```text
Review 1: 2 HIGH (send-dedupe, rung 1; path-case, rejected); fixed
  path-case: no supported store ignores case
Review 2: 1 HIGH (send-dedupe, rung 2); fixed
Review 3: clean
```

Whoever opens or sees the pull request puts it in the body; for local work, the final report has it. Never commit it. The outcome is `fixed` or `parked`; rejection reasons, dropped premises and accepted harms with what remains go below; the user's words stay in the handoff.

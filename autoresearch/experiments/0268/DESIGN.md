# 0268 · Bare, hehehe and devlyn-cli on Codex: what each harness costs, and which stages could go

The owner asked (2026-12-16) for evidence-based feedback on hehehe, a minimal new measurement of our own harness beside it, and a look at what either harness could drop. Claude Fable 5.2 and GPT Astra 6.3 designed it independently and agreed on an 88-cell plan for two engines. Before any measured cell the owner changed the scope the same day: Astra's Codex-first plan, at the smallest size that still answers. This file is that version. The 88-cell text and its runner are in this branch at `add00d4e`. A Claude lane is the owner's decision after this result; the cell list, arms and labels are written per engine so one can be added.

## Why

- 0267 found no completion difference between bare and devlyn-cli 4.3.36, and on Codex at least 3.37 times the input per check-complete development slot ([result](../0267/RESULT.md)).
- In 0267's archived Codex cells, harness reading plus delivery took an estimated 33-52% of the harness arm's input, by task.
- hehehe 0.4.0 has never been compared with a bare session.

Strongest counter: three small tasks near their ceiling can show that a harness costs more, and hardly that it helps.

## Cells: 18

| Arm | Condition |
|---|---|
| A | Codex started raw |
| D | The same arguments through `devlyn run` of the published devlyn-cli 4.3.38 |
| H | hehehe 0.4.0 installed by its own installer, the prompt starting with its skill |

Three arms x D4, F10, F11 x 2 repeats. The owner is gpt-6.3-astra xhigh, native children at the same seat by default, Codex 0.177.3.

Why this is the smallest size (`power.py`, resampling the spread of 0267's Codex cells, pooled log SD 0.24):

| Size per arm | Chance to show a true 1.5x | 2x | 3x |
|---|---|---|---|
| 2 tasks x 2 | 0 | 0 | 0 |
| 3 tasks x 2 | 74% | 97% | 100% |
| 3 tasks x 3 | 89% | 100% | 100% |

With two tasks and two repeats the permutation test cannot reach 0.05 at all. hehehe's spread is unknown, so its chance may be lower.

**No removal arm.** A lean hehehe (two feature tasks, three repeats) needs eight more cells, would show a true 0.7x saving only about two times in three, and six runs could say nothing about loss. Astra's D-minus removes a review that Codex started in 14 of 40 cells in 0267, so it would often remove nothing. This run finds the candidates from the runs themselves (below); testing one is a later, separate run. Nothing here returns to the sentence- and clause-ablation line stopped on 2026-11-15.

**No model assessor and no before/after reading of a review.** Neither could decide anything with two runs per task.

## Launch

All arms get 0267's task frame and caller contract, then this paragraph:

> Leave the finished change uncommitted in this checkout. Do not commit, create a branch or create a worktree. A tool's own files under `.devlyn/` or `.hehehe/` do not count as changes.

H prompts start with `$hehehe:resolve ` for D4 and `$hehehe:full-resolve ` for F10 and F11, as hehehe's README shows. Its completion gate and independent evaluation stay off, as it ships. The hold switches off devlyn's delivery and hehehe's worktrees, so neither is measured. The cells hold a Codex login only: a Claude command started inside one cannot reach a model.

The eighteen slots take the tasks in turn; each task's six slots get the arms (two A, two D, two H) in one random order from a fixed seed, so the tests below shuffle exactly what was shuffled. The watchdog is 2,700 s. An attempt whose owner did not start, or in which any session met an account limit, a failed login, an API outage or a failed model call, is a fault: it is archived whole, the run stops, and the operator starts it again once the cause is gone. A cell whose second attempt fails for a cause other than an account is missing. Every attempt that ran an owner is kept and its usage reported.

## Outcomes

On the final tree, without a model: public checks, hidden rows and changes outside the allowed paths; the frozen D4 and F10 witnesses, twice; the malformed-JSON class on F10 and F11, twice; the quantity probe, twice (`qty: 1.5` accepted by F10, refused by F11 with `400 invalid_batch`, the store unchanged).

Cost per run: input (cached and children included), output, owner seconds, number of model calls.

**Where the input went, per run (an estimate).** Codex often puts harness steps and product work into one command, so no text pattern can tell them apart. After the run, every owner call of D and H is read and gets one class by this rule, frozen here: a call belongs to a harness part only if everything it did was for that part, so that taking the part out would take the call out. In D the parts are devlyn's files and scripts, and delivery; in H they are each hehehe skill by name, and the run records under `.hehehe/`. A call that also read, changed or checked the product is mixed. Everything else is work. GPT Astra 6.3 classes the calls in a fresh read-only session from the commands alone, and the lead checks every call it put in a part. Sessions other than the owner are their own class. Every input token is counted once: in each call, text an earlier call loaded for a class, and text injected at the start (at four characters a token), belongs to that class, and the rest of the call's input to the call's own class. The classes add up to the measured input. Because mixed calls stay apart, a part's share is a low estimate.

**Proof of treatment, per cell.** Model and effort from the runtime records; devlyn's status line in D; the full text of the named hehehe skill in H; neither harness in A. A cell without its proof is not a measurement.

## Labels

| Words | Condition |
|---|---|
| Costs more than bare | geometric mean of the per-task median input ratios at least 1.25, and an exact permutation test on log input, shuffled within task, two-sided p < 0.05. Each task's ratio is printed. An unfinished call in D or H leaves a lower bound, printed as "at least" |
| Large completion gap seen | the same test on the number of runs that pass all public and hidden checks with nothing outside scope, p < 0.05. That takes a gap of at least five of six |
| Defect shown in run N | the same check command, hidden row, witness or probe fails twice on that run's final tree. Named, never counted as a rate. Changes outside the allowed paths are listed beside it |
| Candidate to take out | a class other than work and mixed with at least 10% of the run's input at the median of the arm's six runs, present in at least four; for H also on its four feature runs alone, present in at least three. The skill or file group is named |
| Not decided | a cost or gap label without its condition |

**Not decidable at this size**, and printed as such: whether either harness completes more or less often than bare, short of that gap; whether taking a candidate out loses anything; what a review step contributes; anything on Claude.

## Predictions

Frozen by the commit that registers this file, before any measured cell. A count over runs is answered only when every possible value of the unknown runs gives the same answer. P5, about malformed JSON, was withdrawn before the freeze: the reader could misread a run whose two attempts differ. The raw attempts are reported instead.

- P1. A, D and H each pass all public and hidden checks in at least 5 of 6 runs.
- P2. H/A input is at least 2.5x.
- P3. D/A input is between 2.0x and 4.0x.
- P4. D starts a session that reviews the change in 1 to 3 of 6 runs.
- P6. H records an actual coupling score, not only a project profile, in at least 3 of 4 feature runs.
- P7. In H's feature runs, the skills resume, backend-architecture, architecture-metrics and observability together take at least 15% of the input at the median.
- P8. In D, devlyn's own files and scripts take at least 10% of the input at the median.

Ratios are geometric means of the per-task median input ratios.

## Limits

Three small tasks, two repeats, one engine, single sessions with delivery held. devlyn's delivery and queue, hehehe's worktrees, browser checks, resume and multi-session work are not measured. The host is shared, so seconds are descriptive. Comparisons with 0267 are descriptive: the harness version, the CLI and the model changed.

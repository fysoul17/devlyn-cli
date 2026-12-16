# 0268 · Bare, hehehe and devlyn-cli on the same small tasks, and which stages could go

The owner asked (2026-12-16) for evidence-based feedback on hehehe, a minimal new measurement of our own harness beside it, and a look at what either harness could drop. Claude Fable 5.2 and GPT Astra 6.3 each wrote a design without seeing the other's, then answered one merged proposal. Both agreed, each with three changes, and all six are in this text.

## Why

- 0267 found no completion difference between bare and devlyn-cli 4.3.36 on either engine, at no less than 1.35 times (Claude) and 3.37 times (Codex) the input per check-complete development slot ([result](../0267/RESULT.md)).
- A count of 0267's archived calls puts the review stage at 20-36% of the Claude harness arm's input, by task, and harness reading plus delivery at 33-52% of the Codex arm's. Calls were classed by a text match on the command, so these shares are estimates.
- hehehe 0.4.0 has never been compared with a bare session.
- 0267 could not rebuild the tree as it stood before a review, so it could not say what the review changed.

Strongest counter: the tasks are small and near their ceiling. They can show that a harness costs more and hardly that it helps. Every reading here applies to small, single-session changes with delivery held.

## Arms

| Arm | Condition |
|---|---|
| A | The engine started raw |
| D | The same arguments through `devlyn run` of the published devlyn-cli 4.3.38 |
| H | hehehe 0.4.0 installed by its own installer, the prompt starting with its skill |
| HL | hehehe lean, feature tasks only: an edited copy of the package (below) |

There is no lean devlyn arm. D's review stage is read inside D's own runs, and A already is D with everything removed. An arm without devlyn's principles would come close to the line the owner stopped on 2026-11-15, so it would need the owner first. Both consultants read HL as outside that line: it removes operational stages with their scripts, not wording. Its result belongs to the whole bundle and to no single sentence.

**HL** is made by `lean.py` from the published tarball, and its diff is committed as `lean.diff`:
- the skill folders `resume`, `backend-architecture`, `architecture-metrics` and `observability` are gone, and so are their entries in `skill-catalog.json`;
- `full-resolve` loses step 1 (workspace and run) and step 4 (architecture gate), and every other mention of the four skills;
- the records it keeps (`done-criteria.md`, `checks.md`, `final-report.md`) go to one fixed folder, `.hehehe/`;
- no remaining skill names a removed skill. Where a sentence only pointed at one, the sentence goes. Nothing else is reworded.

Both editions (Codex and the generated Claude one) must install and load before any measured cell.

## Launch

All arms get 0267's task frame and caller contract, then this paragraph:

> Leave the finished change uncommitted in this checkout. Do not commit, create a branch or create a worktree. A tool's own files under `.devlyn/` or `.hehehe/` do not count as changes.

H and HL prompts start with `/hehehe:<skill> ` on Claude and `$hehehe:<skill> ` on Codex, as hehehe's README shows: `resolve` for D4, `full-resolve` for F10 and F11. hehehe's completion gate and independent evaluation stay off, as it ships. The hold switches off devlyn's delivery and hehehe's worktrees, so neither is measured.

Owners: claude-opus-5-5 high and gpt-6.3-astra xhigh, native children at the same seat by default. CLIs in the image: Claude Code 2.1.348 and Codex 0.177.3.

## Cells

2 engines x (A, D, H x D4, F10, F11 + HL x F10, F11) x 4 repeats = **88**. Order is shuffled inside each task and repeat from a fixed seed. Two cells per engine run at a time; checks run one at a time. The watchdog is 2,700 s. An attempt whose owner did not start, or that met an account limit, a failed login or an API outage, is a fault: it is archived whole, the run stops, and the operator starts it again once the cause is gone. A cell whose second attempt fails for a cause other than an account is missing. Every attempt that ran an owner is kept and its usage reported.

## Outcomes

Mechanical, on the final tree:
1. public checks and hidden rows (0233's), and changes outside the allowed paths;
2. the D4 harm witnesses (0267's frozen files), each run twice;
3. reported apart, because the F10 request mentions neither: the F10 harm witnesses and the malformed-JSON class on F10 and F11;
4. the quantity probe: `qty: 1.5` is accepted by F10 and refused by F11 with `400 invalid_batch`, the store unchanged.

Cost: input (cached and children included), output and owner seconds per run; input spent after the last product edit; in D, the review stage's input: what the reviewer sessions themselves read. The owner's calls that launch them and read their answers are not counted, so it is a lower bound.

**The stage inside a run.** Every 2 seconds a host process copies the allowed files when they changed, with their modification times. The tree before the review is the last copy whose files were all written before the first review call. A tree that cannot be fixed that way is unknown. It is graded like the final one.

**One assessor.** gpt-6-astra high, blinded, once per final tree, after all cells are collected. It is reported as an opinion and decides no label. A severe finding counts as a defect only after a program reproduces it on that tree.

**Proof of treatment, per cell.** The model and, where the runtime records it, the effort; devlyn's status line in D; the full text of the named hehehe skill in H and HL; neither harness in A. A cell without its proof is not a measurement.

## Labels, per engine

| Words | Condition |
|---|---|
| Costs more than bare | geometric mean of the per-task median input ratios at least 1.25, and an exact permutation test on log input, shuffled within task, two-sided p < 0.05. Each task's ratio is printed |
| Difference seen, not replicated | two-sided Fisher p < 0.05 on one mechanical outcome, printed with the number of outcomes tested |
| Stage did useful work | in at least one named run the tree before the stage fails a row, witness or probe twice, the final tree passes it twice ("not applicable" is no pass), and the reviewer's output named the cause before the repairing edit. The mirror case is "stage did damage". Without the named cause: "changed after the stage began, cause unknown" |
| Cost confirmed, repair not seen in N runs | at least 10 readable reviewed runs, the stage takes at least 10% of the run's input at the median, and no repair |
| Lean version cheaper, loss not seen in 8 | HL/H geometric mean at most 0.8 with permutation p < 0.05; on each task HL passes all checks in at least as many runs as H and fails no single row, witness or probe more often; no new reproduced severe defect; no missing usage or grading |
| Not decided | everything else |

"Equivalent", "safe", "no loss" and "confirmed removable" are not used: twelve clean runs still allow a true failure rate of about 22%. Where a stage reads "repair not seen", the report says how large a confirming run would be, and that such a run would bound the repairs, not the effect of removing the stage.

## Predictions

Frozen by the commit that registers this file, before any measured cell.

- P1. A, D and H each pass all public and hidden checks in at least 22 of 24 cells.
- P2. H/A input is at least 2.0x on Claude and 2.5x on Codex.
- P3. D/A input is between 1.4x and 2.6x on Claude and between 2.0x and 4.0x on Codex.
- P4. Claude D starts a separate review in at least 10 of 12 cells and Codex D in 2 to 6 of 12; on Claude the review repairs a graded failure in at most 2 runs.
- P5. On Claude F10 and F11 together, malformed JSON gets a JSON 400 in at least 7 of 8 A cells and at most 6 of 8 D cells.
- P6. On F10 and F11 together, HL uses at most 0.7x of H's input in each engine, and passes all checks in at most one fewer cell of 16.
- P7. H records an actual coupling score, not only a project profile, in at least 12 of 16 feature cells.

Ratios in P2, P3 and P6 are geometric means of the per-task median input ratios.

## Limits

Three small tasks; four repeats. devlyn's delivery and queue, hehehe's worktrees, browser checks, resume and multi-session work are not measured. The host is shared, so seconds are descriptive. Comparisons with 0267 are descriptive: the harness version, both CLIs and the Codex model changed.

# 0268 result: bare, devlyn-cli 4.3.38 and hehehe 0.4.0 on Codex

Run on 2026-12-16, 16:01-16:36 KST, from commit `88fdf79c`, where the predictions were frozen. 18 of 18 cells finished on their first attempt with no fault; model (gpt-6.3-astra), effort (xhigh) and treatment are proved from runtime records in all 18. Design: [DESIGN.md](DESIGN.md). Decision: [results/decision.json](results/decision.json), [results/decision.txt](results/decision.txt). Evidence: `~/.local/share/nx01/archive/reports-0268` (`output/<cell>/`).

## In short

- **Both harnesses cost more than bare.** devlyn-cli used 3.58 times the input (p = 0.009), hehehe 3.90 times (p = 0.009).
- **Whether completion differs: not decided.** Every arm passed the public and hidden checks in 6 of 6 runs, with nothing changed outside scope. At this size only a gap of at least five in six could show. Separate probes found one defect in a bare run and one in a hehehe run.
- **No stage is confirmed as removable.** Under the frozen reading rule no stage qualifies as a candidate in either harness. Codex mixed harness steps into product commands, which the rule sets apart. The post hoc counts below say where to look next.

Nothing here says whether either harness helps on larger work, or anything about Claude.

## Cost

Medians of two runs. Ratios against bare are per task; the last row is their geometric mean.

| Task | Bare input | devlyn-cli | hehehe |
|---|---|---|---|
| D4 (named-pipe bug) | 697,848 | 1,760,058 (2.52x) | 1,156,178 (1.66x) |
| F10 (saved items) | 202,014 | 678,128 (3.36x) | 1,135,415 (5.62x) |
| F11 (batch import) | 103,475 | 560,256 (5.41x) | 658,846 (6.37x) |
| **All** | | **3.58x** | **3.90x** |

The same means for the rest: output 1.94x and 2.24x, owner seconds 1.77x and 2.07x, model calls 2.15x and 2.06x. Seconds are descriptive: three cells ran at once on a shared host. The design makes no claim about devlyn-cli against hehehe.

## Completion and defects

| | Bare | devlyn-cli | hehehe |
|---|---|---|---|
| Public and hidden checks passed, nothing outside scope | 6 of 6 | 6 of 6 | 6 of 6 |
| Defects shown (failing twice) | c014: malformed JSON gets an HTML 400 | none | c008: an acknowledged item is lost |

- **c008 (hehehe, F10):** the change exports `createApp(itemsFile)` with one write queue per app. Two apps in one process on the same file each answer 201 and one item is lost, in both passes of two frozen witnesses. The run's own report limits its guarantee to one app. The request asks that no successful POST be lost and does not say how many apps there are. One devlyn-cli run (c005) exports the same kind of function and passes both witnesses; the other four F10 trees export no `createApp`.
- **c014 (bare, F10):** the request does not mention malformed JSON. The other 11 feature runs answer it with a JSON 400.

## Where the input went

By the frozen rule, every owner call of D and H was classed from its commands by GPT Astra 6.3 in fresh sessions without cost figures; the lead checked all 14 calls it put in a harness class and a random sample of 18 mixed ones (`classify/mixed-sample.txt` in the archive).

| Share of input, median | Work | Mixed | Harness only | Other sessions |
|---|---|---|---|---|
| devlyn-cli | 45% | 41% | devlyn files 7% | 7% |
| hehehe | 23% | 66% | several parts 7%, the named skill 3% | 0% |

**One gap in the rule.** It does not say what a call is that does only harness work for more than one part. The lead gave such calls their own class, "several parts", after the run, knowing each run's total input but before any share was computed. In hehehe's four feature runs that class reaches 12-14% in three, so decision.json prints it as a candidate. Read strictly, the frozen rule gives those calls to work (then 29% at the median), and there is no candidate. Examples: c002's call 4 starts the run record and loads the skills backend-architecture, architecture-metrics, observability and clean; its call 8 writes run records.

### Post hoc, not frozen

[results/explore.py](results/explore.py), [results/explore.txt](results/explore.txt). These counts suggest what to test. They confirm nothing. They count lines that match the harness's own files word for word, at four characters a token. The first version missed text inside JSON output and was corrected in review.

| | Bare | devlyn-cli | hehehe `resolve` (D4) | hehehe `full-resolve` (F10, F11) |
|---|---|---|---|---|
| Harness text loaded, tokens | 0 | 8,400-12,100 | 6,250 | 14,500-17,500 |
| That text carried through later calls, share of input | 0 | 17-28% | 11-12% | 26-32% |

- **devlyn-cli:** all six runs opened the engine skill and the delivery document in their first two calls, although delivery was held and no engine was pinned. Five of six started a reviewer. Its own input was 1-17% of the run. The five reviews found no defect in the product code and three LOW points about tests; at least one (c005) was fixed afterwards.
- **hehehe:** all four feature runs loaded the architecture skills and recorded a score: project 0 of 10, coupling 1 or 2 of 10, pass, on a server of one file. No run's log names a change made because of the score. Both F10 runs added an `X-Request-Id` header and a structured error log that nobody asked for; their source changes were +69 and +106 lines against +29 and +34 bare.

## Predictions

| | Statement | Result |
|---|---|---|
| P1 | Each arm passes all public and hidden checks in at least 5 of 6 | holds (6, 6, 6) |
| P2 | H/A input at least 2.5x | holds (3.90x) |
| P3 | D/A input between 2.0x and 4.0x | holds (3.58x) |
| P4 | D starts a review in 1 to 3 of 6 runs | misses (5 of 6) |
| P6 | H records a coupling score in at least 3 of 4 feature runs | holds (4 of 4) |
| P7 | Four hehehe skills take at least 15% of the input in feature runs | misses (0.8% at the median under the frozen rule) |
| P8 | devlyn's files and scripts take at least 10% | misses (7%) |

P5 (malformed JSON) was withdrawn before the freeze.

## What was taken out, and what was not

| Part | Measured | Not decidable here |
|---|---|---|
| devlyn-cli: opening engine and delivery documents at the start | read in 6 of 6 runs; all harness text 17-28% of input (post hoc) | whether reading them only when needed loses anything |
| devlyn-cli: the default review | 5 of 6 runs; 1-17% of input; no product defect found in five reviews | what it catches on harder work; 0267's Claude runs differ |
| hehehe: architecture scoring, observability and run records on small changes | loaded in 4 of 4 feature runs; all skill text 26-32% of input (post hoc) | whether dropping them loses anything |

No default changes on this evidence: the owner's rule of 2026-11-15 asks for a measured no-loss comparison first.

## Limits and deviations

- Three small tasks, two runs each, one engine, delivery held. Bare already passes every public and hidden check, so these tasks can hardly show a benefit.
- The classifier is the same model as the owners. Mixed calls hide most of the stage cost, so the harness-only shares are low estimates.
- The first version (88 cells, two engines) was blocked in review after its second repair. The owner then cut the scope. The smaller runner had its own review: three passes, then prediction P5 was withdrawn instead of a third repair, and the reviewer (gpt-6.3-astra xhigh) answered SHIP.
- `explore.py` refreshed the Git index of the cells' checkouts; the graded snapshots are separate copies and did not change.

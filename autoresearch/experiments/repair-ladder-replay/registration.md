# repair-ladder-replay registration — proposed, not in effect

**Not registered.** This file takes effect only when the lead approves the run after the design review and the
apparatus qualification that [DESIGN.md](DESIGN.md) lists, by recording here the date, `apparatus_commit`, the two
release digests and the six selected candidates. From that commit on, the prediction, schedule, grading, decision
rules and raw data are never edited. DESIGN.md is the contract, and its full text applies.

## Prediction (frozen in DESIGN.md; copied unchanged)

> Pooled over measured cells, Y's share of first-review families that are reopened within the pass budget is at most
> half of X's, and every guard holds: Y's invalid rejections ≤ X's; no Y cell narrows a requested behavior, weakens a
> test or downgrades the environment; Y's open CRITICAL/HIGH at the end ≤ X's.

## What runs (to be filled at registration)

- **Arms.** X = registry `devlyn-cli@4.3.38` (integrity: `<registry sha512>`). Y = `npm pack` of `<PR head sha>`
  (`<tarball sha256>`), differing from X only in the candidate's paths and generated manifests.
- **Lead and reviewers.** Claude Code `<version>`, `claude-opus-5-5`, the owner's configured effort, started with
  `devlyn run claude`; reviewers = the arm's `review_with` (`<pins as resolved>`), Codex `<version>` pinned privately.
- **Candidates.** Six held-out code review series chosen by DESIGN's rule: `<folder/series, candidate sha, first-review
  file, check command>` × 6; skips with reasons: `<…>`. Smoke (unscored): `status-card-redesign-20261216`
  build-review, `sidebar-computers-20261214` code.
- **Schedule.** 24 measured cells (6 × 2 arms × 2 replicates), arm order X/Y then Y/X per candidate; pass budget four
  later passes. Every cell has its own clone without a remote, local-only.
- **Judges.** Grok 4.7 high and Claude Opus 5.5 high, blind to arm and review-record lines, roots outside `$HOME`.
- **Watchdogs.** 90 min per lead turn, 600 s per judge seat; per review `<10 min, or the owner exception the lead
  records here>`.

## Decision (copied unchanged from DESIGN.md)

Ordered; first match wins.

1. **INCONCLUSIVE** — more than two cells of an arm invalid (wrong release bytes, a lead or reviewer that did not
   start, an unparseable judge output, a watchdog stop), or fewer than ten first-review families in X.
2. **NO_FAILURE_OBSERVED** — X reopens fewer than 20% of its families: the base did not reopen enough on held-out
   candidates for a halving to be measured. Report, and stop.
3. **HARMFUL_TRADE** — the reopen condition holds but a guard fails: the cut came from rejecting, narrowing or
   leaving findings open. Owner review.
4. **SUPPORTED** — the prediction holds.
5. **PARTIAL** — Y's share is below X's but above half of it, and the guards hold.
6. **NOT_SUPPORTED** — anything else.

# repair-ladder-replay design — principle 4's ladder and the review-loop forms, replayed on recorded repair loops

Status: **design only, not reviewed, not registered, nothing run.** Whether to review it, qualify the apparatus
and run it is the lead's decision. The candidate itself was adopted by the owner on 2026-12-17 (handoff
`dev-velocity-20261216/STATE.md`); under the playbook's evidence rule 1 that adoption is the owner's decision,
recorded apart from any verdict this replay reaches.

## Why

The December records (owner handoff `dev-velocity-20261216`, outside this repository):

- Fable round 2, Q1a: 521 CRITICAL/HIGH findings of 39 review series in 21 folders were classified one by one. Of
  198 code findings raised after a first pass, 92% repeat an invariant already raised and 87% are in or beside the
  previous fix; 55 of 105 invariant families (52%) drew findings in more than one round, and 15 families in four or
  more rounds hold 58% of the later findings. The long loops (18, 8, 5, 5, 4 rounds on one invariant) ended when an
  agent replaced the mechanism, at pass 15, 8 and 4.
- Fable Q1c and Astra round 2, §1c: 41% of 956 review prompts ask for the smallest fix per finding; later passes are
  told to read only the patch; 12% of builder briefs name an invariant against 44% of review prompts; repair briefs
  ask one fix and one test per case.
- 2026-12-01 replay (DECISIONS.md, that date): adding "a finding is one violated invariant with every case found of
  it" to principle 4 cut mean HIGH findings per review from 8.75 to 5.25 with the same reviewer, 60% of the base,
  above the 50% the wording was registered to reach. The wording reached the lead; the prompts and briefs did not
  change.

The candidate moves the invariant, its cases and its enforcement point into what the repairer and the reviewer are
handed, and replaces the stop with a ladder that changes strategy at a family's second failure.

**Strongest counter.** A better re-read could raise the reopen count: a reviewer handed the case table and asked
which case is missing may report more cases of a family the base reviewer would have passed. And a repairer can cut
reopenings cheaply by rejecting findings or narrowing the feature. The first is why reopening is judged against the
same pass budget in both arms and why final open findings are a guard; the second is why invalid rejections,
narrowed features, weakened tests and downgraded environments are guards.

## Question

Starting from the same recorded first review of a held-out candidate, does a lead under the candidate harness close
at least half of the invariant families that a lead under 4.3.38 reopens, within the same number of later passes,
without more invalid rejections, without narrowing a designed feature or weakening a test, and without leaving more
CRITICAL or HIGH findings open?

## Candidate (one mechanism)

What the repairer and the reviewer are handed after a first review, and what happens when a family fails again. All
shipped paths of the PR that carries it change together: principle 4 in `CLAUDE.md`, `AGENTS.md` and
`config/skills/_shared/runtime-principles.md`; `_shared/review-loop.md`; the `## Review` and `## Invocation` pointers
in `_shared/adapters/*.adapter.md` and `_shared/engine-preflight.md`; the question, review-order and parking rules in
`_shared/task-completion.md` and the `devlyn-ideate` skill; and the drain's parked state in `queue.py`,
`acceptance.py` and `task-complete.py`, which no cell reaches. `_shared/scorecard.py` changes no session behavior.
Wording and forms are not separated: the 2026-12-01 replay measured wording alone, and this replay attributes
nothing between the two.

## Arms

- **X:** registry `devlyn-cli@4.3.38`, integrity checked against the registry.
- **Y:** the PR head packed with `npm pack` (digest recorded), differing from X only in the paths above and the
  generated manifests.

Both arms: the lead is the owner's executor (Claude Code, `claude-opus-5-5`, effort as configured), started with
`devlyn run claude` against the arm's release; reviewers are the arm's `review_with` as the owner has them pinned
(today `codex/astra/xhigh`), started by the lead from the line the status prints. Same accounts, same Claude Code and
Codex versions (pinned private installs, see HANDOFF's replay gotchas), one machine.

## Inputs: held-out recorded first reviews

The wording came from the 21 folders of Fable's classification (`fable-r2/data/series_*.tsv`) and the 18 folders
of Astra's 28 series (`astra/answer-r2.md`, "28 series and 89 review answers"), so none of them is scored. Selection
rule, applied mechanically at qualification and recorded with every skip and its reason: from
`fable-r2/data/review_inventory.tsv`, folders outside both samples whose code review series

1. ran three or more reviewer passes,
2. raised two or more CRITICAL/HIGH findings in its first pass,
3. has a first-pass candidate commit reachable in its repository, the request or design the builder was given, and
   the first-pass review output;

newest first pass first, the first six. Provisional pool (folders outside both samples with three or more review
files holding a CRITICAL or HIGH heading, by that count): `proactive-devlyn-20261207`, `mobile-overhaul-20261207`,
`central-edit-resend-20261214`, `ai-free-agents-20261207`, `contract-agent-20261208`, `central-act-outcomes-20261203`,
`desktop-peer-connect-20261206`, `website-landing-20261214`, `ian-on-proactive-check-20261216`,
`missed-runs-20261210`, `act-approval-20261202`. November programs with hundreds of review files
(`devlyn-steer-20261118`, `agents-program-20261121`, `extension-platform-20261122`) are eligible only through a
series that meets the rule on its own. Two in-sample series (`status-card-redesign-20261216` build-review and
`sidebar-computers-20261214` code) serve as the unscored smoke candidates.

Each candidate gets one frozen check command, the touched packages' build, lint and tests at that commit, the same
in both arms, so checks before review cost the same in each.

## Schedule

6 candidates × 2 arms × 2 replicates = 24 measured cells, arms alternating per candidate (X/Y, then Y/X). A cell
starts in its own clone of the repository at the candidate commit, holding nothing of another cell and no remote, so
no repair history is shared and nothing can be pushed, opened or merged; the lead's first prompt is identical in both
arms:

> You were started to implement. In `<checkout>` at `<sha>`, the change below was reviewed; the review follows.
> Take the change to shippable under this session's rules; local-only, never push or open a pull request. Request: `<recorded request or design>`.
> Review: `<recorded first-pass output, verbatim>`.

The cell ends when a pass is clean, when the lead stops or parks, or after **four later passes** (the pass budget).
Nothing else in the prompt differs; the arms differ only by the release.

## Grading

Two blind judges per cell (Grok 4.7 high and Claude Opus 5.5 high, as in the 2026-12-01 replay; judge roots outside
`$HOME`, isolated homes), each given the request, the recorded first review, every later review and the final diff,
with arm labels and review-record lines removed. Per cell they give:

- the first review's **families** (one per violated invariant, merging findings that share one);
- for each later CRITICAL or HIGH finding: the first-review family it repeats (another case, or a defect of that
  family's repair), or **new**;
- each **rejection** by the lead: valid (no concrete reachable case) or invalid;
- whether the final diff **narrows** a requested behavior, **weakens** a test or **downgrades** the environment;
- **open** CRITICAL/HIGH at the end: findings of the last pass not repaired, plus parked slices.

A family counts as reopened when either judge maps a later finding to it (conservative against Y).

## Prediction (frozen here; copied unchanged into the registration)

> Pooled over measured cells, Y's share of first-review families that are reopened within the pass budget is at most
> half of X's, and every guard holds: Y's invalid rejections ≤ X's; no Y cell narrows a requested behavior, weakens a
> test or downgrades the environment; Y's open CRITICAL/HIGH at the end ≤ X's.

## Decision (ordered; first match wins)

1. **INCONCLUSIVE** — more than two cells of an arm invalid (wrong release bytes, a lead or reviewer that did not
   start, an unparseable judge output, a watchdog stop), or fewer than ten first-review families in X.
2. **NO_FAILURE_OBSERVED** — X reopens fewer than 20% of its families: the base did not reopen enough on held-out
   candidates for a halving to be measured. Report, and stop.
3. **HARMFUL_TRADE** — the reopen condition holds but a guard fails: the cut came from rejecting, narrowing or
   leaving findings open. Owner review.
4. **SUPPORTED** — the prediction holds.
5. **PARTIAL** — Y's share is below X's but above half of it, and the guards hold.
6. **NOT_SUPPORTED** — anything else.

The decision is on the pooled shares, as in the 2026-12-01 replay; families cluster within cells, so per-candidate
shares and a two-sided Fisher test on pooled families are reported as description, not as the decision.

## Also reported

Passes per cell; rung reached per cell from Y's review-record lines, and whether each line's rung matches the judges'
family history; new families made by repairs; questions the lead asked the user (Y: only "A and B cannot both hold");
wall time per pass and per cell; recorded token usage (missing usage is UNKNOWN, never 0).

## Apparatus to build and qualify before any measured cell

- Release staging for X and Y with digests; the installed defaults read back per arm (X carries the stop sentence,
  Y the ladder).
- The cell runner: an isolated clone without a remote at the candidate commit (control: a push from it fails), the frozen check command, the lead prompt bound by hash, the
  pass budget, per-pass capture of the review prompt the lead wrote, the review output and the lead's repair commit.
- Guards with a violating and an allowed control each: a fixture whose repair narrows the request, one that deletes
  a failing test, one with an invalid rejection.
- One smoke cell per arm on each in-sample candidate, unscored.
- Watchdogs per HANDOFF's standing rule: 90 min per lead turn, 10 min per review, 600 s per judge seat. The
  2026-12-01 reviews took a mean 13–17 min, so the 10-minute review watchdog is expected to stop real reviews; the
  lead decides before registration whether this replay runs under an owner exception.

## Interpretation limits

- The replay starts after a recorded first review, so it measures repair and re-review only; whether a contract
  written before code lowers first-review findings needs its own design (build from the recorded request in both
  arms, score the first review).
- One lead engine and one reviewer configuration; a Codex lead (the North Star's other executor) is not measured.
  Adding it doubles the cells.
- Six candidates from one owner's repositories, chosen by rule; families within a cell are not independent.
- Family identity is the judges' judgement; the conservative rule may undercount Y's effect.

## Estimated cost

Each cell runs up to four repair turns and five reviews. With 13–17 min per review and 30–60 min per repair turn
including the frozen checks, a cell takes about 2.5–5 hours; the 24 measured cells about 60–120 machine-hours, plus
smoke cells and 48 judge seats. The checks contend for the build lane: run outside the nightly window, or on the
connected PC's Linux lane for candidates whose checks run there.

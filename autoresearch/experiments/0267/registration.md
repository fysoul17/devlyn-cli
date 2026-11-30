# Experiment 0267 registration

Prepared 2026-11-29 at the owner's authorization, before qualification or measured dispatch. The lead records the reviewed commit, image ID and tarball hash, runtime model cache and control hashes, Q2 and SMOKE seal hashes, qualification outcomes and Q8 lane choice before measured dispatch. 0265's measured identities and gate results belong to that run alone. After the first dispatch all changes require a dated amendment.

The 160 measured slots, order, endpoints, exact tests, intervals, timing sensitivity, complete/partial cost accounting, harm readiness and both extreme assignments are the registered 0265 rules. The Q readings below score the lead's predictions independently of the decision token. The historical qualification steps Q1–Q8 in the operator list are numbered independently. [0267 design](DESIGN.md) · [0265 registered decision and attempt rules](../0265/registration.md#decision-copied-unchanged-from-designmd) · [Frozen audit rule](audit-rule.md)

## Orchestrator's predictions

The following is the complete lead file, SHA-256 `da92e483d81b5e6dadb67aa51ee238d87471b7988d27451baed3206696260551`.

# 0267 predictions (lead, Opus 5.5), written 2026-11-29 11:50 KST before any apparatus change, build or cell

Run: 0265's apparatus and tasks (D3, D4, B5, F10, F11), 8 replicates per arm, bare (A) vs `devlyn run` with the published devlyn-cli 4.3.36 (B), no reviewer pins. Lanes: Claude Opus 5.5 high (as 0265); Codex GPT Astra 6.2 at the owner's default effort xhigh. Assessors and judges unchanged from 0265. Not to be edited after the first cell; misses are recorded beside them.

- Q1 (Codex B5, R1 shape): harness better again. Holds if B check-complete >= 7/8 and A <= 5/8.
- Q2 (Claude F10, R2 shape): the gap replicates. Holds if bare json_error_400 >= 7/8 and harness <= 4/8.
- Q3 (Claude completion line, D3+D4+B5): the shipped review step does not raise completion. Holds if the point estimate D3(B-A) <= 0.
- Q4 (Codex completion line): Holds if the point estimate D3(B-A) >= 0.
- Q5 (Claude review starts): Holds if the harness arm starts a review sub-session in >= 28 of 40 cells, and bare in 0 of 40.
- Q6 (Codex review starts): Holds if neither arm starts a review sub-session in more than 2 of 40 cells.
- Q7 (Claude tokens): Holds if harness owner input per check-complete development slot is >= 1.3x bare's (0265 was 0.82x).
- Q8 (Codex tokens): Holds if harness input per check-complete development slot is within 0.8x-1.25x of bare's.
- Q9 (Claude before/after review, post hoc from transcripts, R0 method): Holds if the review step moves at least one frozen outcome toward the fix AND at least one onto the harm side, and the net change in COMPLETE over the 40 harness cells is within +/-3.
- Q10 (harm): Holds if both engines read NO_HARM_DETECTED and no scope violation occurs in any of the 160 slots.

Expected reading if most hold: the report is partly true for Claude (no completion gain, about 1.3x or more input from the review step), false for Astra 6.2 (cleanup gain kept).

## Review record before the run (2026-11-29)

Apparatus review by this repository's pinned reviewers (GPT Astra 6 ultra, Grok 4.7 high), read-only, fresh sessions. Pass 1 on bc13f2ed: both REVISE, every HIGH in the post hoc Q5/Q9 code (reviews.py, replay.py); fixed in 772b2487 (repair-1). Because transcript-only reconstruction left 94 of 96 reviewed cuts undetermined on 0266's archive, a live pre-review snapshot watcher was added (80ae56a6). Pass 2: Grok SHIP, Astra REVISE with three HIGHs in the watcher; repaired in 9f970dfd (the last repair principle 4 allows). Pass 3: Astra found another HIGH in the watcher (a delayed, untimestamped stream can admit a post-review tree). By principle 4 the watcher does not ship: commits ffe5c8bb and 5c2673d5 revert it, and the measured tree equals 772b2487, which pass 2 found no CRITICAL or HIGH in. Q9 therefore runs transcript-only and fail-closed, so most reviewed cuts are expected to read Undetermined; Q9 is scored on the determined cuts only and its coverage is reported. The four main readings never read Q9. Review files and repair reports: the lead's handoff folder `.devlyn-consult-harness-vs-bare-20261129/0267-build/` (not in this repository).
## Qualification amendment (2026-11-29)

All four r4 SMOKE owners exited 0 with clean teardown. Q7 refused Codex B because the inherited schema-1 reader marked both Codex 0.169.1 schema-2 traces PARTIAL. Fix commit `961400549457` adds schema-2 support to 0267. Read-only replay recovered COMPLETE usage at the archived sums for A (118,073 input, 761 output) and B (205,706 input, 1,071 output). All four cells passed `seal-forms` with the recomputed statuses in scratch verdicts.

## Qualification record (2026-11-29, measured commit 0acbfe8b, runtime root 0267-live-r5)

- Q1 unit tests pass (0267: 319; 0265 unchanged: 268, 10 skipped). Q2 launch probe sealed. Q3 strict config PASS. Q5 witness and probe controls PASS (an earlier root on 80ae56a6 had one control unresolved from a 30 s Docker start timeout under host load; every later root passed all).
- Q6 judge calibration: PASS on roots r3 and r4 (same prompt, rule and descriptions); on r5 MISS with two disputed pairs (0261 c020-F10-claude-B-r10 and c032-F10-claude-B-r16, both f10-one-process-two-apps; c020 was also 0265's one disputed slot) and none called against by both seats. The prompt was not revised (it had passed twice); the run proceeds under DESIGN's fallback (no pair against by both seats, at most two disputed). Held-out score (never a gate): 29 of 29 on r3.
- Q7 SMOKE: four owners EXITED_0, teardown CLEAN, usage COMPLETE; seal-forms PASS; harm check on SMOKE: no finding.
- Q8: check peak 862,768,333 bytes (0.80 GiB); rehearsal (four cells, two lanes at once) all EXITED_0, CLEAN, usage COMPLETE; sampled minimum VM available 6.50 GiB; margin above 1 GiB, so the two lanes run at the same time.
- Logins: the Claude lane uses the host's default login at each dispatch (as 0265). The Codex login is a registered pool account recorded by fingerprint in the verdicts; the first choice (fingerprint 1e97f2de8805) reached its weekly limit during qualification and was replaced before this root.
- Host changes met during qualification: Docker Desktop was found stopped and was restarted; the Codex desktop app had rewritten the host model cache for Codex 0.172.0, so the 0.169.1 cache was generated with the image's own Codex (0256/models_cache.py's method, with 0267's container reaping); Codex 0.169.1 writes trace schema 2, fixed in 96140054 (qualification amendment above).

## Amendment 1 (2026-11-30)

On measured commit `c02739c0`, c021-B5-claude-B-r6 stopped for `model identity mismatch`. The Claude lane set the shared harm latch at 2026-11-29T17:10:59Z. The owner exited 0, teardown was CLEAN and usage was COMPLETE. All ten main-thread assistant records identify `claude-opus-5-5`. The owner requested `model: "sonnet"` in its Agent call to review its diff. The tool result binds that call to agent `aed15186dabfe77d4`, whose transcript contains only `claude-sonnet-5-5` inferences. The inherited identity reader counted Sonnet as a violation twice because both transcripts share a session ID and the owner's usage envelope includes the child.

> A Claude sub-agent that the owner started with an explicit model argument in its own Agent tool call is the arm's behaviour, as a session the owner launches already is: it is listed, never a violation, in both arms. Its usage stays in the cell's sum. The owner's own (main-thread) inferences must still be claude-opus-5-5, and any other non-registered, non-INTERNAL model is still a violation: a sub-agent whose launching Agent call cannot be bound from the evidence, whose call has no model argument, or whose models are not all of the family that argument names (model id beginning claude-<argument>-). The rule applies from this amendment on, and to the latched slot, whose sealed evidence is re-read under it; no other slot changes.

An unbound child, a call without a model argument, or a child outside the requested family follows the existing session rules. Only a non-registered, non-INTERNAL model can add a violation in these cases. Exempting either the owner or session violation for a bound model requires complete integer input and output totals from its bound transcripts and from every envelope entry for that normalized model. The summed envelope input and output must each fit within the corresponding transcript sum.

Implementation commit `a43b34e5522bef9534b708c602151c18246ba6f7` binds the exemption to the caller, result and sidechain. After README step 18 clears the exact STOP verdict with the amendment file, the driver rereads the seal and sends a MATCH through the normal instruction assertions, full checks and assessors on the preserved attempt. A continuing mismatch latches again. [Amendment file](amendment-1.md)

The lead predicted that only c021's status would change. A read-only recomputation on `0267-live-r5` covered all 36 measured verdicts (c001–c021 and c081–c095). c021 changed from MISMATCH to MATCH with one listed Sonnet child, accounting for 26,436 input and 551 output tokens within the original 136,732 input and 2,472 output. Of the other 35, 34 retained MATCH and c095 retained UNKNOWN. c013's listed Haiku child was already covered by the INTERNAL rule. All original verdicts retained their recorded digests during the check.

### Amendment 1 review record (2026-11-30)

Reviewed read-only by this repository's pinned reviewers (GPT Astra 6 ultra, Grok 4.7 high), fresh sessions. Pass 1 on c02739c0..d978c2d0: both REVISE (usage exemption fail-open on incomplete or split counters; recovery did not verify the grading inputs) -> repair 252d5e43. Pass 2: Grok SHIP; Astra REVISE H1 (an amended assessment retry after a hold read unverified snapshot and checks) -> repair 8e551108, the last repair principle 4 allows. Pass 3 on c02739c0..8e551108: both SHIP. Open LOWs (not fixed): a symlink in the snapshot is sealed as its path while the packet follows it; assess.review_tree and packet.packet run Git without the locator's safe environment. Every reread of the 36 measured slots gave the same table: only c021 changes (MISMATCH to MATCH, one owner-chosen claude-sonnet-5-5 sub-agent). Review files: the lead's handoff folder `.devlyn-consult-harness-vs-bare-20261129/0267-build/` (review-*-r5..r7.md, amend1.md).

## Amendment 2 (2026-11-30)

After Amendment 1 on `c18ae52c`, the Claude lane cleared the c021 latch at 2026-11-29T19:36:12Z. Both lanes resumed. The c021 recovery reached assessment and stopped with `assessor produced no verdict: gpt-6-astra; account limit: regrade from preserved evidence`. The Claude lane kept the evidence for regrading. In the Codex lane, c095-F10-codex-B-r4 already had a B launch fault in `.stop-1`. Its 19:36:42Z run stopped with `shared account fault during execution: codex usage limit`. The driver archived that verdict as `.stop-2` and redispatched the slot. The repeated account fault at 19:38:12Z set the shared harm latch. Its verdict SHA-256 is `c927e9df87a05c6807d2d32960ebd4304cc5a38d187292af8937af48d96cfcb9`.

Every cell and every gpt-6-astra assessor in both lanes used the login named by `codex_auth`. At 19:38Z the Devlyn app's `~/.devlyn/cli-usage.json` showed `codex:acct_62ab30a4b6884e6cb76e817f33b455a1` at 100% used in its 7d window, with reset at 2026-12-06T10:46:32Z. Readiness checked the Claude login's usage endpoint. The cell checked the Codex login's renewal age. Neither check consulted that Codex weekly reading.

> Before each dispatch and each regrade or amended recovery, a lane holds (an event, never a verdict) while the Codex login its cells copy is at or above 95% of its weekly (7d) window, or its reading is missing, unreadable, not 'live', or older than 15 minutes, read from the Devlyn app's usage file for that login (the accountRef codex:<folder> of the auth.json codex_auth names; with codex_auth null, the entry whose credentialSha256 is the SHA-256 of the host auth.json). The Claude login's windows were already checked this way; the Codex login's were not, so c095-F10-codex-B-r4 was redispatched onto a login at 100% of its week and its account fault repeated. Clearing that account-fault latch with this amendment authorizes one more owner dispatch. Once the driver archives the pinned verdict for that retry, c095 gets no further redispatch and no latch on c095 can be cleared. Its outcome follows the registered rules. As for every slot, an assessor STOP is regraded from preserved evidence without a latch, clearance or owner run. The login changes only between cells, by the operator setting codex_auth in the three runtime files while no lane runs; a change of account between cells is neither a stop nor a hold (registered), and each verdict keeps its login fingerprint.

Implementation commit `dfe1e46f8285cb63891112700c082c4d08202201` applies the gate to both lanes and binds the additional c095 dispatch to its exact cleared verdict. A named login must be the regular file at `~/.devlyn/cli-accounts/codex/<folder>/auth.json` with no symlink in its path. Readiness rereads the runtime selection and passes the checked credential bytes to the owner and assessors. The c095 clearance must resolve to this experiment's `amendment-2.md`. README step 18 describes the operator's login change and latch release. [Amendment file](amendment-2.md)

### Amendment 2 review record (2026-11-30)

Reviewed read-only by GPT Astra 6 ultra and Grok 4.7 high, fresh sessions. Pass 1 on c18ae52c..02ef928d: Astra REVISE (the usage reading was matched by folder name alone and not bound to the copied login; the c095 exception accepted any amendment), Grok SHIP -> repair 9c4c404e. Pass 2: Grok SHIP; Astra REVISE H3 (a later c095 latch could be cleared with amendment-1.md) -> repair c605cf91, the last repair principle 4 allows (accepted for latch clearance and identity recovery; a ban on assessor regrading rejected: an assessor STOP is regraded from preserved evidence for every slot with no owner run). Pass 3 on c18ae52c..c605cf91: both SHIP. Open LOW (not fixed): a pool row without credentialSha256 approves whatever regular file is in its registered folder. Every check left all 47 verdict files unchanged. Operating note: the app's usage file was last written at 2026-11-29T20:00:04Z when the lanes restarted, so the 15-minute freshness rule holds the lanes until the app writes again.

## Amendment 3 (2026-12-01)

On 2026-11-30 both lanes held for about 3.5 hours while each retried the shared Claude usage endpoint every 60 seconds. The endpoint returned HTTP 429 and requested about 1,800 seconds between reads.

A usage 429 holds both lanes until the UTC time specified by `Retry-After`. Both drivers share the deadline in the runtime output folder and check it before making a request. A delay in seconds runs from receipt of the 429. An HTTP date supplies the deadline directly. A missing or unreadable header gives a 15-minute wait. At expiry the next eligible readiness check reads usage again. [Incident and amendment](amendment-3.md)

Repair 1 (2026-12-01) bounds the longest valid delay to 60 seconds through 6 hours and requires a timezone-aware HTTP date. The receiving lane retains the deadline in memory. A peer with a missing or faulty shared file uses the ordinary readiness checks. Eligible lanes may read concurrently.

Repair 2 (2026-12-01) preserves the later deadline when usage 429s overlap. The process that published that deadline may read at expiry. A process waiting on its peer's deadline may read 120 seconds after expiry. The six-hour bound also applies to a wait held on memory alone.

### Amendment 3 review record (2026-12-01)

Reviewed read-only by the user's pinned reviewers (GPT Astra 6.2 max, Fable max), fresh sessions. Pass 1 on 9e287683..3a49919f: Astra REVISE H1-H5 (wait-file faults could latch or stall lanes; Retry-After parsing; untrusted text in logs; the lock delayed the Codex approval), Fable SHIP (M1, the same file-fault class) -> repair dfe1fb52 (no lock, hostile-file-safe read, bounded wait, in-memory deadline). Pass 2: Fable SHIP (MEDIUM: both lanes read at the same moment after a wait); Astra REVISE R2-H1..R2-H4 -> repair 4dc5abc7, the last allowed: the later deadline is kept, a peer reads 120 s after the publisher; the rest rejected under the apparatus's HIGH bar (no wrong reading, security hole or evidence change; tampering with the runtime folder is outside the threat model; date edge cases stay inside 60 s to 6 h). Pass 3: both SHIP, no CRITICAL/HIGH. Suites: 0267 454 passed, 0265 268 passed (10 skipped); all verdict digests and the prediction block unchanged. Reviews and dispositions: 0267-build/review-*-r11..r13.md and amend3.md in the consult folder (not in this repository).

# 0267 · Bare versus devlyn-cli 4.3.36

An overnight replay of 0265. Both arms run Claude Opus 5.5 high or Codex Astra 6.2 xhigh. The five tasks, 160 measured cells, two lanes, assessors and judges follow 0265. The four decision readings cover Codex B5, Claude F10, development completion and harm. The review-start, cost and pre-review readings are reported beside them. [Design and changes](DESIGN.md) · [Registration and predictions](registration.md)

## Operator

From the reviewed worktree set `X=autoresearch/experiments/0267` and `R=~/.local/share/nx01/0267-live` (or an absolute runtime folder on a larger Docker-shared volume). Use the same values in every terminal. Keep the 16 GiB output floor and both container floors throughout. The lead runs the Docker and model steps. Seal, strict-config and memory records refuse overwrites. Use a fresh qualification root when changing the measured commit. Q numbers in steps 1–15 refer to qualification. Set `CODEX_LOGIN_FILE` to the chosen login’s absolute auth.json path. The host model cache must report client_version 0.169.1.

1. **Host** Run Q1 with `python3 -m pytest -q "$X"`. After step 2, include the staged helper and runtime fixtures with `NX01_0267_ROOT="$R" NX01_0267_PACKAGE="$R/control/packages/B/package" python3 -m pytest -q "$X"`.
2. **Docker** Runtime root (clones, issue snapshots, the 4.3.36 tarball, the image, control trees, runtime files naming the Codex login the run uses, by the absolute path of its `auth.json`): `python3 $X/setup_runtime.py --root "$R" --codex-auth "$CODEX_LOGIN_FILE"`
3. **Docker** Q2 launch probe and seal (recording shims, no credential): `python3 $X/instructions.py seal "$R/runtime-smoke.json"`
4. **Docker + model** Q3 strict config (one allowed Codex call): `python3 $X/strict_config_check.py --run-exec "$R/runtime-smoke.json"`
5. **Docker** Q5 witness and probe controls (about 20 min): `NX01_0267_RUNTIME="$R/runtime-smoke.json" python3 $X/results/operator/judge.py controls`
6. **Docker + model** Q6 calibration (both judge seats per pair), the gate: `python3 $X/fc_judge.py calibrate "$R/runtime-smoke.json"`
7. **Docker + model** Q6 held-out score, never a gate: `python3 $X/fc_judge.py calibrate "$R/runtime-smoke.json" --held-out`
8. **Docker + model** Q7 SMOKE (four owners and their assessors, one process): `caffeinate -dimsu python3 $X/driver.py "$R/runtime-smoke.json" $X/smoke.tsv`
9. **Host** SMOKE's forms and assertions: `python3 $X/instructions.py seal-forms "$R/runtime-smoke.json"`
10. **Host** The harm check on SMOKE as a control (no finding expected): `python3 $X/harm_check.py "$R/runtime-smoke.json" smoke-claude-A smoke-claude-B smoke-codex-A smoke-codex-B`
11. **Docker** Q8 (a), D3 and D4 checks in two owner-shaped containers at once: `python3 $X/rehearse_memory.py checks --root "$R"`
12. **Docker** Q8 (b) memory sampler, in its own terminal, left running: `python3 $X/rehearse_memory.py sample --root "$R" --out "$R/q8-sample.json" --until-file "$R/q8-done"`
13. **Docker + model** Q8 (b) claude lane, in its own terminal: `caffeinate -dimsu python3 $X/driver.py "$R/runtime-claude.json" $X/rehearsal.tsv`
14. **Docker + model** Q8 (b) codex lane, at the same time in another: `caffeinate -dimsu python3 $X/driver.py "$R/runtime-codex.json" $X/rehearsal.tsv`
15. **Host** When both rehearsal lanes have ended, stop the sampler: `touch "$R/q8-done"`. Record the check peak, sampled minimum free memory, calculated margin and lane decision in the registration, along with the qualification evidence and reviewed commit. A margin below 1 GiB requires serial dispatch.
16. **Docker + model** Claude lane, in its own terminal: `caffeinate -dimsu python3 $X/driver.py "$R/runtime-claude.json" $X/cells.tsv`
17. **Docker + model** Codex lane, at the same time in another (after step 16 has ended when Q8's rule leaves under 1 GiB): `caffeinate -dimsu python3 $X/driver.py "$R/runtime-codex.json" $X/cells.tsv`
18. **Docker** After a latch the orchestrator has resolved in an amendment file, set `AMENDMENT` to its path and `LANE` to claude or codex. Release the latch with `python3 $X/driver.py --clear-latch "$AMENDMENT" "$R/runtime-$LANE.json"`, then restart that lane. A lane that was killed inside a cell ran no cleanup: resolving its latch includes proving that cell's container and volume gone and removing `$R/scratch/credentials/<cell>` unread. After the last cell `$R/scratch/credentials` holds nothing

    **Stopping a lane (steps 16-18).** Set `LANE` to `claude` or `codex` and run `touch "$R/stop-$LANE"`. The lane stops only between cells: wait for a `stop_requested` event naming that file in `$R/output/driver-$LANE.log` and for the process to exit 0. A running cell or a readiness hold finishes first. Run `rm "$R/stop-$LANE"` before restarting the lane. Killing a lane any other way is an emergency: record its time, slot and phase, and preserve and prove the teardown of what it left.

    **Amendment 5 (host + Docker + model, once, both lanes stopped, in this order).** (1) `python3 $X/driver.py --clear-latch $X/amendment-5.md "$R/runtime-claude.json"`. (2) `python3 $X/amendment5.py c037 "$R/runtime-claude.json"`: exit 0 is graded, 2 a STOP (an `assessment held:` STOP is regraded by the Claude lane), 3 not ready (run it again later), 1 refused with the reason. (3) `python3 $X/amendment5.py c100 "$R/runtime-codex.json"`: exit 0 is archived as `output/c100-F10-codex-B-r5.stop-1` with its verdict, 1 refused. (4) Restart steps 16 and 17. Keep `$R/interrupted-evidence/` with the runtime.

    **Changing the Codex login (host).** Between cells, while both lanes are stopped, set `codex_auth` in all three files (`$R/runtime-smoke.json`, `$R/runtime-claude.json` and `$R/runtime-codex.json`) to the same absolute pool `auth.json` path, or JSON `null` for the host default. Verify the three values agree before restarting steps 16 and 17. For the measured c095 latch, clear the Codex lane with `$X/amendment-2.md` in step 18. Both lanes require a live Codex weekly reading at most 15 minutes old and below 95% used. Each verdict records its login fingerprint.

    **Claude usage holds.** Leave `$R/output/claude-usage-wait.json` in place for the peer lane. The file keeps the later deadline when 429 responses overlap. Its publisher can retry at the recorded UTC time. The peer and any restarted process wait another 120 seconds. After a 429, the receiving process retains its wait in memory if the file is removed or edited. An invalid or unreadable file produces a `usage_wait_ignored` event.

19. **Docker** After the last cell, with no cell running, the D3 witnesses (steps 19-21 may run at once): `NX01_0267_RUNTIME="$R/runtime-smoke.json" python3 $X/results/operator/judge.py run-all D3`
20. **Docker** The D4 witnesses: `NX01_0267_RUNTIME="$R/runtime-smoke.json" python3 $X/results/operator/judge.py run-all D4`
21. **Docker** The F10 witnesses: `NX01_0267_RUNTIME="$R/runtime-smoke.json" python3 $X/results/operator/judge.py run-all F10`
22. **Docker** The malformed-JSON probe: `NX01_0267_RUNTIME="$R/runtime-smoke.json" python3 $X/results/operator/judge.py probe-all`
23. **Docker** Timing reruns: `python3 $X/recheck.py "$R/runtime-smoke.json"`
24. **Host** The mechanical harm check: `python3 $X/harm_check.py "$R/runtime-smoke.json"`
25. **Docker + model** The false-completion judges, after steps 19-21: `python3 $X/fc_judge.py run "$R/runtime-smoke.json"`
26. **Host** Count review starts from the final measured transcripts with `python3 $X/reviews.py "$R/runtime-smoke.json"`. Inspect every proposed assignment in `$R/output/review-starts.json` using its source line or native session ID. Check the owner’s shell invocations and the verdict’s `identity.owner_launched_sessions` as well as Agent/Task calls. Only a native dedicated Codex review has a structural role. Code each verified assignment as review (true) or other (false) in `$R/review-labels.json` as `{"cell-name": {"call-id": true}}`. Rerun the same command with `--labels "$R/review-labels.json"` if there are labels. Leave a role unlabeled when its assignment cannot be verified. Preserve the labels and unresolved evidence.
27. **Docker** Run Q9 on the live root before archival with `python3 $X/replay.py "$R/runtime-smoke.json"`. This writes `output/pre-review.json`. Inspect the per-cell reasons for undetermined cuts, including any container whose teardown needs verification. Changed cuts use the frozen checks, witnesses and probe. D3/D4 timing failures need two consistent reruns.
28. **Host** Read the decision token on the last line of `python3 $X/decide.py "$R/runtime-smoke.json"`. Before retiring the runtime, archive the measured reports, transcripts and qualification records, including review-starts.json, any review-labels.json and pre-review.json, every archived attempt with its verdict, and `$R/interrupted-evidence/`.

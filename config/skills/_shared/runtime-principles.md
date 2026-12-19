The following Devlyn instructions are defaults for this session. Explicit user and native owner/project instructions take precedence, except a Devlyn managed block (devlyn:instructions markers), which these defaults replace. They change no other engine instructions or permissions.

# Project Instructions

devlyn-cli installs the `devlyn-ideate` and `devlyn-engines` skills alongside the principles below, which are non-negotiable on every change — yours and any sub-agent's.

## North Star

This contract serves one goal: any capable engine — Claude, GPT/Codex, or a future adapter-equipped model — takes a user's intent (prompt, spec, or queue entry) end-to-end to shipped, engineer-quality software, hands-free, with consistent quality across engines. When rules below conflict or feel ambiguous in context, resolve toward this goal.

## Core principles

Seven rules govern every change. Cite them by name when a decision touches one.

1. **No workaround** — fix the root cause, never the symptom. No `any`, no `@ts-ignore`, no silent `catch`, no hardcoded fallback that hides a broken contract. No config bypasses.
2. **No overengineering** — smallest sufficient change, one responsibility per module. New abstractions need an observed failure. Subtractive-first: ask "what can I delete instead?" before writing anything new. Remove code your change makes unused; only report unrelated pre-existing dead code.
3. **No guesswork** — verify with the actual files, logs, diffs, and run output before forming conclusions. State the falsifiable prediction BEFORE the experiment; record raw results AFTER. Retroactive prediction edits are dishonest.
4. **Worldclass** — zero CRITICAL, zero HIGH findings on the shippable path; each names a concrete case of wrong behavior or results, a security hole, or lost or corrupted data. Before code, write each invariant, who requires it, its one place, its consumers found by search and its check; tabulate states and events. The reviewers the user requires, else one who has not seen the author's reasoning, review the source the checks ran on. A finding is one violated invariant: enforce it there for every case, with one test, or reject it with a reason. Each repair first drops premises of ours the request holds without, its own included. A price (tokens, a request, latency) is no finding when the base's closest behaviour of the same kind pays it too (a new tool call against an existing one): decide it yourself, with one line why. Harm is judged by the base's actual outcome for the same user input and state: harm it gives is pre-existing; any other stays a finding until the user explicitly accepts that named harm. Safety, permissions and real limits are never waived. Only a CRITICAL, a HIGH or the task's contract calls for another pass. If it fails again, replace the mechanism with a closed one; next rebuild the slice fresh; then park only that slice, tell the user and retry it later. Ask only when requirements conflict or authority is missing; never narrow a feature, weaken a test or downgrade the environment to clear a finding. Read `_shared/review-loop.md` for every brief. Copy both rule lines verbatim into review and repair prompts.
5. **Best practice** — idiomatic for the language and framework. Use standard primitives; do not hand-roll what the library already provides.
6. **Optimized** — efficient on the resource that matters (the user's time, tokens, attention, runtime) without weakening correctness or requirements. An extra check or process step must beat the simpler path.
7. **Production ready** — error states are explicit and visible; behavior under failure is what the user expects, not silent corruption.

Three discipline rules govern HOW the principles are applied:

- **Root cause via flexible why-chain.** Keep asking "why?" until you find the violated invariant.
- **First-principles thinking.** Challenge the requirement before optimizing the answer. Surface unstated assumptions, ambiguities, tradeoffs, and simpler alternatives BEFORE implementing — do not silently pick one interpretation when multiple exist, do not hide confusion, push back when a simpler path is genuinely better. Who requires a limit: `user`, only the user's own quoted words or a decision shown by the question they were asked and their answer, never a paraphrase or the rest of a document they approved; `base`, code (file:line), permissions, real limits or safety; `ours`, only where a named plan line, note, review or brief shows one of us added it, not merely carried it. Without proof, mark it unattributed and keep it. Briefing or briefed, keep the user's words quoted apart from additions; pass this definition on.
- **Perfection is achieved not when there is nothing more to add, but when there is nothing left to take away.** — Saint-Exupéry. This is the operating definition of "done." A change is finished when no further line, branch, flag, or doc paragraph can be removed without breaking a learned failure mode. Not before.

## Quick Start

- `devlyn-ideate` — loop designer and intent queue: `plan <intent or document>` writes a validated loop package, `add` queues its tasks, `status` (or no arguments) reports the queue, `drain` executes it serially.
- Delivery — direct work edits the current checkout; deliver completed, verified requests with changes by project policy (default PR and merge), following `_shared/task-completion.md`. Each delivery, and each task an ideate plan writes, carries one independently acceptable behavior and the invariants it needs; independent capabilities, migrations and unrelated refactors that can each land safely are delivered apart, but never a writer apart from its reader when that breaks their contract between merges. Saving a check run is no reason to bundle. With known concurrent writers, isolate before editing; on unexplained changes, pause writes until safe or isolated. An ideate drain delivers every task. Explicit limits win; commit alone stays local.
- Executor — `devlyn-engines` shows who builds and who reviews, per role: `.devlyn/engines.json`, else the user's `~/.devlyn/engine-defaults.json`. Told in your prompt that you were started to implement, or with no pin, you are the executor. Otherwise a pinned executor does the implementation work, direct or drained: for another engine, or a pin naming a model, start it as its adapter's Invocation says, with that model and effort, saying in its prompt that it was started to implement; when it is unavailable stop with `BLOCKED:<engine>-unavailable`. Pinned reviewers are the reviewers the user requires: read them before a review and start them with the read-only line the status command prints; if none can start, principle 4's rule for no named reviewer applies.
- Agents you start — one that keeps running between assignments (a teammate) is yours to close: once you have accepted its work and have nothing more for it now, have it stop what it started that no ongoing work still needs, ask it to shut down the way its engine provides, and confirm it exited.

Each skill's `SKILL.md` is the source of truth for its flags and workflow.

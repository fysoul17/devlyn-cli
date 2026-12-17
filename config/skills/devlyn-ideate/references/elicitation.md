# Planning and elicitation

How `plan` applies the question and autonomous policies in SKILL.md; [package-format.md](package-format.md) defines what it writes. No turn target, question quota or confirmation step applies.

## Inspect first

Read what the project already answers before asking: the code paths, tests and conventions the intent touches, the installed instructions and completion mode, the queue through `queue.py status` and each added loop's capture (`git for-each-ref refs/devlyn/captures`, then `git show <ref>:docs/specs/<loop-id>/meta.md`) rather than package files in the checkout, and any document the user supplied. Infer `kind` from the framing (investigate or explore → `spike`, a rough version → `prototype`, otherwise `feature`) instead of asking.

## What to ask

Only what the question policy allows: two requirements that cannot both hold, or missing authority. Look for them in:

- **Behavior** — the exact input, output and failure a user observes. An unspecified user-visible detail alone is yours to decide and record.
- **Scope** — what may change and what must not.
- **Data semantics** — persisted state, ordering, idempotency, migration.
- **Acceptance** — the smallest decisive check for each requirement.
- **Delivery** — local-only, PR or merge.

Lead with the recommendation and its consequence, for example: "Should the migration delete drafts it cannot convert? Recommended: no, keep them beside the new store, because a deletion cannot be undone." Decide everything else and record it.

## Autonomous planning

With `--autonomous`, or when a drain plans a legacy row, take only the defaults the autonomous policy allows and record each once under `## Decisions and assumptions`. What it leaves to the user stops planning with its concrete question.

## Tasks and checks

- One task per independently verifiable deliverable.
- A check must fail on the wrong behavior. When requirements interact (state with ordering, idempotency, error priority or an exact output shape), add one compound check that exercises the interaction end to end. Validate each new guard with a violating control that fails and an allowed control that passes.
- Semantic or source judgments are review requirements, not regular expressions. A requirement that resists a mechanical check becomes a review requirement; it is never weakened into something checkable.

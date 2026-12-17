# Review loop

The forms principle 4 hands to whoever builds, reviews and repairs a change. A run you start sees only its prompt: fill the form into it.

## Builder brief

The request and its acceptance, then the contract, written before code:

| Invariant, in one sentence | The one place it holds | Consumers and entry points, found by search | Check that proves it |
|---|---|---|---|

Stateful behavior adds a closed table: a row per state, a column per event (start, stop, restart, duplicate, out of order, failure), each cell the next state or "refused". A pair the table lacks is refused by construction.

The builder adds every consumer its own search finds and enforces each invariant at its one place, never once per surface. Before review it commits and runs the checks of what it touched: build, type check, lint and the touched packages' tests. Review reads that commit; a later edit needs the checks again.

## Review prompt

Hand each reviewer this, never the working conversation or the author's reasoning:

```text
Review commit <sha> in <checkout>, read-only: do not edit, build or run anything.
Request and acceptance: <...>
Contract: <the builder brief's table>
Checks that ran on <sha>: <commands and results>
Known families (later passes): <each family id with its invariant>
Repairs (later passes): <per family: invariant, enforcement point, case table, test>

Report each CRITICAL or HIGH finding as one violated invariant:
- family: a known family id, or new with a short id
- invariant: one sentence
- cases: every case of it you find (input or state, then the wrong result), not only the first
- where it must hold: the one place that makes every case impossible
- severity by its worst case: CRITICAL for a security hole; HIGH for wrong behavior or results, or lost or corrupted data. A finding without a concrete case is MEDIUM or lower.
On a later pass, for each repair: which case of its invariant is missing from its table, and which other invariant does it endanger? Read its enforcement point and that point's callers, not only the diff.
Propose no patches. End with CLEAN, or the number of CRITICAL and HIGH findings.
```

## Repair brief

One brief per invariant family; findings that share an invariant are one repair. Before writing it, the ledger gives the family's rung:

| Rung | When | Repair |
|---|---|---|
| 1 | the family's first finding | the six steps below |
| 2 | it draws another finding: another case, or a defect of its repair | replace the mechanism with a closed one (a fact read, not inferred; a closed form, not a parser; a synchronous step, not a background one; a limit per thing, not one shared knob), keeping the promised behavior; delete the earlier repair |
| 3 | again | a fresh run rebuilds that slice alone from the request, the contract and the ledger's cases, not from the failed code |
| 4 | again | park the slice: it does not ship and is not offered; the rest moves on; tell the user in one line; retry it automatically later as a fresh rebuild from the ledger |

1. Reproduce: a test that fails on the reported case.
2. Find the siblings: every other entry point, state and input of the invariant, by search and from the state table, each added to the case table.
3. Enforce the invariant at its one place; delete per-surface copies.
4. Remove what produces the cases (an inference, a reader of open input, a background step, a knob shared by two limits); where the design needs it, close it: refuse what it does not recognize.
5. Prove it: one table test over every case that fails before and passes after, plus the valid case that must still pass; delete the per-case tests it replaces.
6. Run the checks, record the finding in the ledger, and hand the next pass the invariant, the enforcement point and the case table.

## Ledger

One JSON line per CRITICAL or HIGH finding, and one per review pass with none, kept in the change's Git common directory under `devlyn-ledger/`. A change keeps one name for its whole life (its first branch, or a drained task's identity): a rebuild and a retry write to the same ledger. Write only through the helper, which stamps the time and the rung and refuses a disposition the rung does not allow (`DEVLYN_SHARED_DIR` is the caller's; opened directly, it is the folder that holds this file):

```sh
python3 "$DEVLYN_SHARED_DIR/ledger.py" rung --change <change> --family <id> --round <n>
python3 "$DEVLYN_SHARED_DIR/ledger.py" add --change <change> '{"round": 2, "family": "send-dedupe", "severity": "HIGH", "category": "interleaving", "on_fix": true, "disposition": "repaired", "invariant": "a send is delivered once", "cases": ["resend after restart", "two sends racing"]}'
python3 "$DEVLYN_SHARED_DIR/ledger.py" add --change <change> '{"round": 3, "clean": true}'
```

`category` is one of `consumer` (another surface, entry point, layer or stored data that must agree), `interleaving` (order, concurrency, restart, duplicate or interrupted steps), `edge-input` (malformed, hostile or unusual but valid input), `logic`, `security`, `intent` (not what was asked) and `compiler` (a build, type check, lint or test fails). `on_fix` says whether the finding is in or beside the previous repair. `disposition` is `repaired` (`parked` at rung 4) or `rejected` with a `reason`. `scorecard.py` reads these ledgers beside the repository's history.

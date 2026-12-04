"""0267 Amendment 6: the one-time operator command for the attempt the locator stopped on 2026-12-04.

  amendment6.py c072 <runtime-claude.json>   grade c072-D4-claude-B-r7, whose owner had finished with two accepted
                                             deliveries of one Git tree, from its preserved evidence through
                                             run_cell.owner_returned, the steps run() takes after it

The lead runs it by hand while both lanes are stopped; no lane start runs it. It holds the Claude lane's lock and
refuses, writing nothing, unless the slot's verdict is exactly the latched STOP, that latch is cleared with
amendment-6.md and the evidence matches what was read on 2026-12-04 (the pins below, also named in amendment-6.md).
The verdict replaces the STOP in place: one chargeable owner attempt. Exit 0: graded; 2: the new verdict is a STOP (an
assessor hold is the ordinary REGRADE STOP the lane's regrade finishes); 3: not ready (the lane's own hold, as an
event); 1: refused.
"""
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
AMENDMENT = HERE / 'amendment-6.md'
# Amendment 5's lane lock, refusals and evidence checks; its commands and pins are not used.
_spec = importlib.util.spec_from_file_location('amendment6_amendment5', HERE / 'amendment5.py')
prior = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(prior)
driver, cell, Refused, require = prior.driver, prior.cell, prior.Refused, prior.require
SLOT, PREVIOUS = 'c072-D4-claude-B-r7', 'c071-D4-claude-A-r7'  # PREVIOUS: the other half of its block (cells.tsv)
# Read-only digests of the latched verdict and its preserved evidence (2026-12-04). The harness is pinned for the
# reason amendment5.py gives.
C072 = dict(verdict='7dc3d0fd56ec06867e2510529b0b34253b99905144a470ed923598bd234da9d6',
            seal='f13975f29b88d06fbcb0471429ba47ef602c034ddcb56853520805130af1e85c',
            manifest='8f3ba392dfcfba14f062eb38a92b2b8d3b0be3f5df71fc93ec8328c029b45794',
            harness='bd38e23a8f70fd8745df45132529f358b6c29016669104f7ece88e1830bcd6ac')
# Files the recovery itself writes; one already present means an earlier pass started and needs investigation.
LATER = ('snapshot', 'snapshot.json', *prior.C037_LATER)


def verify(out, runtime):
    """What run()'s steps after the owner read, as sealed: seal, plan, prompt, baseline and caller; the task file and
    the definitions check and assess loaded; the instruction seal, control and image; raw evidence; the harness;
    final.txt; and that the amended locator selects and materializes a tree. Returns the owner's record."""
    prior.pinned(out / 'seal.json', C072['seal'])
    seal = cell.verify_amendment_inputs(out)
    baseline = json.loads((out / 'baseline.json').read_text())
    tasks = cell.prepare.TASKS_PATH.read_bytes()
    require(hashlib.sha256(tasks).hexdigest() == baseline['tasks_sha256']
            and cell.check.TASKS == json.loads(tasks) == cell.assess.TASKS,
            'tasks.json differs from the sealed baseline or the loaded grading definitions')
    prior.pinned(Path(runtime['output']).parent / 'instructions.seal.json', seal['instructions_seal_sha256'])
    prior.pinned(Path(runtime['control'] + '.manifest.json'), seal['control_manifest_sha256'])
    require(runtime['image'] == seal['image'] and cell.control_unchanged(runtime), 'image or control differs from the seal')
    prior.verify_manifest(out, C072['manifest'])
    prior.harness(out, C072['harness'])
    plan = json.loads((out / 'plan.json').read_text())
    final = cell.cell_run.base.final_message(cell.cell_run.lines(out / 'run/stdout'), plan['engine'])
    require((out / 'final.txt').is_file() and (out / 'final.txt').read_text() == final,
            'final.txt differs from the owner stream')
    with tempfile.TemporaryDirectory() as temp:
        cell.locate.materialize(out, cell.locate.select(out, baseline), Path(temp) / 'snapshot')
    return json.loads((out / 'run/result.json').read_text())


def recover(runtime_path):
    lane = prior.lane_lock(runtime_path, 'claude')
    try:
        try:
            lane.assert_active()
        except driver.Stopped as exc:
            raise Refused(str(exc)) from None
        require(lane.verdict_sha(SLOT) == C072['verdict'], f'{SLOT}: its verdict is not the latched STOP')
        cleared = dict(cell=SLOT, amendment=str(AMENDMENT.resolve()), verdict_sha256=C072['verdict'])
        require(cleared in lane.state.get('cleared_latches', ()), f'{SLOT}: its latch is not cleared with amendment-6.md')
        out = lane.output / SLOT
        for later in LATER:
            require(not os.path.lexists(out / later), f'{SLOT}: {later} exists; an earlier pass started')
        owner = prior.verified(verify, out, lane.runtime)
        record = dict(prior.base_record(out), operator_recovery=dict(
            amendment=AMENDMENT.name, amendment_sha256=cell.digest(AMENDMENT),
            at=datetime.datetime.now(datetime.timezone.utc).isoformat()))
        if not lane.ready(1500, SLOT, PREVIOUS):  # the readiness the lane applies before this slot's assessment
            print(f'{SLOT}: not ready: {lane.state.get("current")}', file=sys.stderr)
            return 3
        rc = cell.owner_returned(out, lane.runtime, lane.output / f'verdict-{SLOT}.json', record, owner,
                                 lambda _out: (C072['manifest'], []), codex_auth_bytes=lane.approved_codex)
        lane.event('amendment6_recovered', cell=SLOT, rc=rc)
        return rc
    finally:
        lane.lock.close()


if __name__ == '__main__':
    if len(sys.argv) != 3 or sys.argv[1] != 'c072':
        sys.exit(__doc__)
    try:
        sys.exit(recover(sys.argv[2]))
    except Refused as exc:
        print(f'REFUSED: {exc}', file=sys.stderr)
        sys.exit(1)

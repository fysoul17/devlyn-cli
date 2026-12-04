"""0267 Amendment 6: the one-time operator command for the attempt the locator stopped on 2026-12-04.

  amendment6.py c072 <runtime-claude.json>   grade c072-D4-claude-B-r7, whose owner had finished with two accepted
                                             deliveries of one Git tree, from its preserved evidence through
                                             run_cell.owner_returned, the steps run() takes after it

The lead runs it by hand while both lanes are stopped; no lane start runs it. Under the Claude lane's lock it refuses,
writing nothing, unless the slot's verdict is exactly the latched STOP, that latch is cleared with amendment-6.md and the
evidence matches what was read on 2026-12-04 (the pins below, also named in amendment-6.md). From the moment it acts the
lane holds a harm latch, which stops both lanes; only a proved replacement of the STOP lifts it. The verdict replaces the
STOP in place: one chargeable owner attempt. Exit 0: graded; 2: the new verdict is a STOP (an assessor hold is the
ordinary REGRADE STOP the lane's regrade finishes); 3: not ready (the lane's own hold, as an event); 1: refused; 4: it
began and the STOP is not proved replaced, so the latch stays and both lanes stay stopped.
"""
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

HERE = Path(__file__).resolve().parent
AMENDMENT = HERE / 'amendment-6.md'
AMENDMENT_SHA256 = '7ce80ae8e8fcdf0ee6f87e3fbf4bafdf6e62a0d9b739e68868992254270063d2'  # the reviewed text
# Amendment 5's lane lock, refusals and evidence checks; its commands and pins are not used.
_spec = importlib.util.spec_from_file_location('amendment6_amendment5', HERE / 'amendment5.py')
prior = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(prior)
driver, cell, Refused, require = prior.driver, prior.cell, prior.Refused, prior.require
SLOT, PREVIOUS = 'c072-D4-claude-B-r7', 'c071-D4-claude-A-r7'  # PREVIOUS: the other half of its block (cells.tsv)
# Read-only digests of the latched verdict and its preserved evidence (2026-12-04). The harness is pinned for the
# reason amendment5.py gives. attempt: the whole folder as the STOP left it (run_cell.tree_sha256), because the manifest
# lists regular files only and the steps after the owner follow links and list folders. receipts: the one the amended
# locator selects and its duplicate, whose order is their file times, which no digest holds.
C072 = dict(verdict='7dc3d0fd56ec06867e2510529b0b34253b99905144a470ed923598bd234da9d6',
            seal='f13975f29b88d06fbcb0471429ba47ef602c034ddcb56853520805130af1e85c',
            manifest='8f3ba392dfcfba14f062eb38a92b2b8d3b0be3f5df71fc93ec8328c029b45794',
            harness='bd38e23a8f70fd8745df45132529f358b6c29016669104f7ece88e1830bcd6ac',
            attempt='1e6177a159095769254643d0eed9105579c28f5d947199cc06e8ca9f6aaeb6a5',
            receipts=['cell/work/.git/devlyn-completion/6cac994e034d2ce19382526a/receipt.json',
                      'cell/work/.git/devlyn-completion/47a22de29709c24a9b7088f1/receipt.json'])


class Lane(driver.Driver):
    """The Claude lane's driver, which refuses the command instead of writing an event while `recording` is false: its
    constructor and assert_active can reconcile state, latch or stop, and a refusal writes nothing."""
    recording = False

    def event(self, kind, **fields):
        require(self.recording, f'the lane would record {kind}: {fields.get("reason", fields)}')
        super().event(kind, **fields)


def regular(path):
    """A real file with no other name, so reading or writing it reaches nothing else."""
    info = path.lstat()
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def latched_stop(output):
    """The reviewed amendment, the lane's lock file, the latched STOP as the slot's only attempt, its effective clearance
    (the slot's latest, which is the one Driver.cleared_amendment resolves) and the seven days."""
    require(cell.digest(AMENDMENT) == AMENDMENT_SHA256, 'amendment-6.md differs from the reviewed text')
    require(regular(output / 'driver-claude.lock'), 'driver-claude.lock is no regular file')
    verdict = output / f'verdict-{SLOT}.json'
    require(verdict.is_file() and regular(verdict) and cell.digest(verdict) == C072['verdict'],
            f'{SLOT}: its verdict is not the latched STOP')
    archived = sorted(n for n in os.listdir(output) if n.startswith((f'{SLOT}.', f'verdict-{SLOT}.')) and n != verdict.name)
    require(not archived, f'{SLOT}: an archived attempt exists: {", ".join(archived)}')
    state = json.loads((output / 'driver-status-claude.json').read_text())
    cleared = dict(cell=SLOT, amendment=str(AMENDMENT.resolve()), verdict_sha256=C072['verdict'])
    require([c for c in state.get('cleared_latches', ()) if c['cell'] == SLOT][-1:] == [cleared],
            f'{SLOT}: its latch is not cleared with amendment-6.md')
    first = datetime.datetime.fromisoformat(state['first_smoke_dispatch'])
    require(datetime.datetime.now(datetime.timezone.utc) < first + datetime.timedelta(days=7), 'the seven days have passed')


def verify(out, runtime):
    """What run()'s steps after the owner read, as sealed: seal, plan, prompt, baseline and caller; the task file and
    the definitions check and assess loaded; the instruction seal, control and image; raw evidence; the harness;
    final.txt; that the amended locator selects the pinned receipt, with its duplicate, and materializes its tree; and the
    attempt folder itself: nothing of an earlier pass in it, and no link or second name that was not there. Returns the
    owner's record."""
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
    selection = cell.locate.select(out, baseline)
    require([selection.get('receipt'), *selection.get('duplicates', ())] == C072['receipts'],
            'the locator does not select the pinned receipt and its duplicate')
    with tempfile.TemporaryDirectory() as temp:
        cell.locate.materialize(out, selection, Path(temp) / 'snapshot')
    require(cell.tree_sha256(out) == C072['attempt'], 'the attempt folder is not as the STOP left it')
    require(regular(out / 'usage.json'), 'usage.json has another name')  # the one preserved file written in place
    return json.loads((out / 'run/result.json').read_text())


def active(lane):
    try:
        prior.verified(lane.assert_active)
    except driver.Stopped as exc:
        raise Refused(str(exc)) from None


def recover(runtime_path):
    runtime = prior.verified(lambda: json.loads(Path(runtime_path).read_text()))
    require(runtime.get('lane') == 'claude', 'this command takes the claude lane runtime')
    output = Path(runtime['output'])
    out, verdict = output / SLOT, output / f'verdict-{SLOT}.json'

    def admitted():
        prior.verified(latched_stop, output)
        return prior.verified(verify, out, runtime)
    admitted()
    try:
        lane = Lane(runtime_path, [])
    except RuntimeError as exc:  # the lock is held
        raise Refused(str(exc)) from None
    try:
        owner = admitted()  # again: under the lock no lane can change it
        active(lane)
        recovery = dict(amendment=AMENDMENT.name, amendment_sha256=AMENDMENT_SHA256,
                        at=datetime.datetime.now(datetime.timezone.utc).isoformat())
        record = dict(prior.base_record(out), operator_recovery=recovery)
        lane.recording = True
        ready = lane.ready(1500, SLOT, PREVIOUS)  # the readiness the lane applies before this slot's assessment
        lane.recording = False
        active(lane)  # a latch or the deadline can have come meanwhile, as before any dispatch
        if not ready:
            print(f'{SLOT}: not ready: {lane.state.get("current")}', file=sys.stderr)
            return 3
        lane.recording = True
        prior.verified(lane.latch, None, f'{SLOT}: its Amendment 6 recovery began and its verdict is not proved')
        try:
            rc = cell.owner_returned(out, runtime, verdict, record, owner, lambda _out: (C072['manifest'], []),
                                     expected_account=lane.approved_account, codex_auth_bytes=lane.approved_codex)
            if (cell.digest(verdict) == C072['verdict']
                    or json.loads(verdict.read_text()).get('operator_recovery') != recovery):
                raise ValueError(f'{verdict.name} was not replaced')
            del lane.state['harm_latch']
            lane.event('amendment6_recovered', cell=SLOT, rc=rc)
        except Exception as exc:  # whatever it was, the STOP may stand: the latch stays, as for a lane's own end
            print(f'{SLOT}: NOT FINISHED: {type(exc).__name__}: {exc}. Both lanes stay stopped by the Claude lane\'s '
                  'harm latch; do not restart them', file=sys.stderr)
            return 4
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

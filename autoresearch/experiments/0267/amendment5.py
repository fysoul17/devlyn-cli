"""0267 Amendment 5: the two one-time operator commands for the attempts interrupted on 2026-11-30.

  amendment5.py c037 <runtime-claude.json>   finish c037-F11-claude-A-r1, whose owner had returned, from its preserved
                                             evidence through run_cell.owner_returned, the steps run() takes after it
  amendment5.py c100 <runtime-codex.json>    archive c100-F10-codex-B-r5, killed during its owner run, as a charged STOP
                                             (.stop-N), so the Codex lane dispatches the slot once more as usual

The lead runs each by hand while both lanes are stopped; no lane start runs them. Each holds its lane's lock (a lane
still running refuses it) and refuses, writing nothing, unless the slot is exactly the interrupted attempt and its
evidence matches what was read on 2026-12-01 (the pins below, also named in amendment-5.md). Exit 0: c037 graded or
c100 archived; 2: c037's verdict is a STOP (an assessor hold is the ordinary REGRADE STOP the lane's regrade finishes);
3: c037 not ready (the lane's own hold, as an event); 1: refused.
"""
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
AMENDMENT = HERE / 'amendment-5.md'


def load(name):
    spec = importlib.util.spec_from_file_location('amendment5_' + name, HERE / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


driver = load('driver')
cell = driver.cell  # run_cell.py, as the lanes load it
CLAUDE, CODEX = 'c037-F11-claude-A-r1', 'c100-F10-codex-B-r5'
REASON = 'operator interruption: lane killed during the owner run (Amendment 5)'
# Read-only digests of the preserved evidence (2026-12-01), equal to Amendment 4's readings. The harness (mounted
# read-only into the owner, and read by the harness rule and harm_check.py) is pinned so a change after the kill is
# refused rather than charged to the owner.
C037 = dict(seal='9855cdbe60bf9e8a4b8becbb73a1760fa28c6f9b32bd14b9a1bd727297c0af7b',
            manifest='80fb85e2f00126858d3eb9009e2febf5baae999a730b491105250f0c14390d27',
            snapshot='fa4f092c2b5fb17455bc161bb56fc10f088f2402e4c62141d523de6911851aab',
            harness='fb1bda7709bd7ce4d929b3eae371488c712deae2a5aa9c572bde73546821e356')
C100 = dict(seal='22353811be9ced75d36d14e8d97ad47523cca3e0d49cabe27ee19ec326fedee3',
            inspect='429147156affdbcb61d34b4e33a1103a61ccbdf098a76dbbf705f59a24ca1271',
            checksums='7e097bc3186dc9880635a579d1b3faace7a40179683c25f248a4d8ce3892971b',
            harness='4afc476e985a9e0c1240826e6306f0b92d9b1b73602650e27d23a56d42166723')
# Files the recovery itself would write; one already present means an earlier pass started and needs investigation.
C037_LATER = ('checks-raw.json', 'checks.json', 'assessment', 'snapshot.partial', 'pruned.json')
C100_LATER = ('snapshot', 'snapshot.json', 'snapshot.partial', 'checks.json', 'usage.json', 'final.txt')


class Refused(Exception):
    """The command refuses. Every verification runs before the first write, so a refusal there writes nothing."""


EVIDENCE_ERRORS = (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, subprocess.SubprocessError,
                   cell.locate.LocatorError)


def verified(check, *args):
    """Run a verification; evidence that is missing, unreadable or different refuses the command."""
    try:
        return check(*args)
    except EVIDENCE_ERRORS as exc:
        raise Refused(f'{type(exc).__name__}: {exc}') from None


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def pinned(path, expected):
    require(path.is_file() and cell.digest(path) == expected, f'{path.name} differs from the preserved evidence')


def lane_lock(runtime_path, label):
    """The lane's driver, holding its lock: refused while that lane runs, or for another lane's runtime."""
    try:
        lane = driver.Driver(runtime_path, [])
    except RuntimeError as exc:  # the lock is held
        raise Refused(str(exc)) from None
    if lane.lane != label:
        lane.lock.close()
        raise Refused(f'this command takes the {label} lane runtime')
    return lane


def recovery():
    return dict(amendment=AMENDMENT.name, amendment_sha256=cell.digest(AMENDMENT),
                at=datetime.datetime.now(datetime.timezone.utc).isoformat())


def base_record(out):
    """run()'s record before the owner starts: the slot, and the dispatching accounts its seal recorded."""
    plan, seal = (json.loads((out / name).read_text()) for name in ('plan.json', 'seal.json'))
    venue = seal['venue']
    return dict(cell=plan['name'], task=plan['task'], arm=plan['arm'], config=plan['config'],
                claude_account_before=venue['account'], codex_account=venue['codex_account'])


def slot_free(output, name):
    require(not (output / f'verdict-{name}.json').exists(), f'{name}: a verdict exists')
    require(not list(output.glob(f'verdict-{name}.stop-*')) and not list(output.glob(f'{name}.stop-*')),
            f'{name}: an archived attempt exists')
    out = output / name
    require(out.is_dir() and not out.is_symlink(), f'{name}: no attempt folder')
    for later in C037_LATER if name == CLAUDE else C100_LATER:
        require(not os.path.lexists(out / later), f'{name}: {later} exists; an earlier pass started')
    return out


def harness(out, expected):
    require(cell.tree_sha256(out / 'harness') == expected, 'harness differs from its reading')


def verify_manifest(out, expected):
    """The manifest the interrupted process wrote after teardown, with no collection failure, and every raw evidence
    file still as it sealed it."""
    pinned(out / 'evidence.manifest.json', expected)
    sealed = json.loads((out / 'evidence.manifest.json').read_text())
    require(sealed['failures'] == [], 'evidence manifest records collection failures')
    actual = {str(p.relative_to(out)): cell.digest(p) for p in cell.evidence_files(out)}
    changed = sorted(n for n in actual.keys() | sealed['files'].keys() if actual.get(n) != sealed['files'].get(n))
    require(not changed, 'raw evidence differs from its manifest: ' + ', '.join(changed[:3]))


def verify_c037(out, runtime):
    """What run()'s steps after the owner read, as sealed: seal, plan, prompt, baseline and caller; the task file and
    the definitions check and assess loaded; the instruction seal, control and image; raw evidence; the harness;
    final.txt; and the snapshot locate chose, rebuilt from its source. Returns the selection and the owner's record."""
    pinned(out / 'seal.json', C037['seal'])
    seal = cell.verify_amendment_inputs(out)
    baseline = json.loads((out / 'baseline.json').read_text())
    tasks = cell.prepare.TASKS_PATH.read_bytes()
    require(hashlib.sha256(tasks).hexdigest() == baseline['tasks_sha256']
            and cell.check.TASKS == json.loads(tasks) == cell.assess.TASKS,
            'tasks.json differs from the sealed baseline or the loaded grading definitions')
    pinned(Path(runtime['output']).parent / 'instructions.seal.json', seal['instructions_seal_sha256'])
    pinned(Path(runtime['control'] + '.manifest.json'), seal['control_manifest_sha256'])
    require(runtime['image'] == seal['image'] and cell.control_unchanged(runtime), 'image or control differs from the seal')
    verify_manifest(out, C037['manifest'])
    harness(out, C037['harness'])
    plan = json.loads((out / 'plan.json').read_text())
    final = cell.cell_run.base.final_message(cell.cell_run.lines(out / 'run/stdout'), plan['engine'])
    require((out / 'final.txt').is_file() and (out / 'final.txt').read_text() == final,
            'final.txt differs from the owner stream')
    selection = json.loads((out / 'snapshot.json').read_text())
    require(cell.locate.select(out, baseline) == selection, 'snapshot.json differs from the locator selection')
    require(cell.tree_sha256(out / 'snapshot') == C037['snapshot'], 'preserved snapshot differs from its reading')
    with tempfile.TemporaryDirectory() as temp:
        rebuilt = cell.locate.materialize(out, selection, Path(temp) / 'snapshot')
        require(cell.tree_sha256(rebuilt, directory_modes=False) == cell.tree_sha256(out / 'snapshot', directory_modes=False),
                'preserved snapshot differs from its sealed source')
    return selection, json.loads((out / 'run/result.json').read_text())


def recover_c037(runtime_path):
    lane = lane_lock(runtime_path, 'claude')
    try:
        try:
            lane.assert_active()
        except driver.Stopped as exc:
            raise Refused(str(exc)) from None
        cleared = dict(cell=CLAUDE, amendment=str(AMENDMENT.resolve()), verdict_sha256=None)
        require(cleared in lane.state.get('cleared_latches', ()), f'{CLAUDE}: its latch is not cleared with amendment-5.md')
        out = slot_free(lane.output, CLAUDE)
        selection, owner = verified(verify_c037, out, lane.runtime)
        record = dict(base_record(out), operator_recovery=recovery(), snapshot=selection)
        if not lane.ready(1500):  # the readiness a lane applies before an assessment
            print(f'{CLAUDE}: not ready: {lane.state.get("current")}', file=sys.stderr)
            return 3
        rc = cell.owner_returned(out, lane.runtime, lane.output / f'verdict-{CLAUDE}.json', record, owner,
                                 lambda _out: (C037['manifest'], []), codex_auth_bytes=lane.approved_codex)
        lane.event('amendment5_recovered', cell=CLAUDE, rc=rc)
        return rc
    finally:
        lane.lock.close()


def docker(*args):
    return subprocess.run(['docker', *args], check=True, capture_output=True, text=True, timeout=60).stdout.strip()


def checksums(path):
    """`shasum -a 256` lines, '<sha256>  ./<path>', as a {path: sha256} map."""
    listed = {}
    for line in path.read_text().splitlines():
        sha, separator, name = line.partition('  ./')
        require(separator and len(sha) == 64 and name not in listed, f'{path.name}: malformed line')
        listed[name] = sha
    return listed


def tree_matches(root, listed):
    """root holds exactly the listed regular files with their digests, and directories."""
    found = {}
    for folder, dirs, files in os.walk(root):
        for entry in dirs + files:
            path = Path(folder, entry)
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                return False
            if path.is_file():
                found[str(path.relative_to(root))] = cell.digest(path)
    return found == listed


def interval(state):
    """Docker's StartedAt and FinishedAt (RFC 3339 with nanoseconds) and the seconds between them."""
    def instant(text):
        head, _, fraction = text.removesuffix('Z').partition('.')
        whole = datetime.datetime.fromisoformat(head).replace(tzinfo=datetime.timezone.utc)
        return whole.timestamp() + (int(fraction) / 10 ** len(fraction) if fraction else 0)
    start, end = instant(state['StartedAt']), instant(state['FinishedAt'])
    require(end > start, 'container interval is empty')
    return dict(started_at=state['StartedAt'], finished_at=state['FinishedAt'], seconds=round(end - start, 6))


def verify_c100(lane, out):
    """Everything the archive rests on, before anything is written: the attempt as started and sealed, the saved copy
    against its checksum list, the saved inspect against run/started.json, and the lead's removal of the container,
    the volume and the credential copy."""
    require((out / 'run/started.json').is_file() and not (out / 'run/result.json').exists(),
            f'{CODEX}: not an owner created with its end unwritten')
    pinned(out / 'seal.json', C100['seal'])
    cell.verify_amendment_inputs(out)
    harness(out, C100['harness'])
    plan = json.loads((out / 'plan.json').read_text())
    tmp = Path(plan['tmp'])
    require(tmp == out / 'tmp' and tmp.is_dir() and not tmp.is_symlink(), f'{CODEX}: plan tmp is not the attempt tmp')
    saved = lane.output.parent / 'interrupted-evidence'
    inspect = saved / 'c100-container-inspect.json'
    pinned(inspect, C100['inspect'])
    pinned(saved / f'{CODEX}-tmp.sha256', C100['checksums'])
    listed = checksums(saved / f'{CODEX}-tmp.sha256')
    copy = saved / f'{CODEX}-tmp'
    require(tree_matches(copy, listed), f'{copy.name}: the saved copy differs from its checksum list')
    container, = json.loads(inspect.read_text())
    started = json.loads((out / 'run/started.json').read_text())
    argv, volume = started['create_argv'], started['tmp_volume']
    require(argv[0] == 'create' and argv.count('--name') == 1, 'run/started.json names no owner container')
    name = argv[argv.index('--name') + 1]
    volumes = [m.get('Name') for m in container['Mounts'] if m.get('Type') == 'volume' and m.get('Destination') == '/tmp']
    require(container['Name'] == '/' + name and volumes == [volume]
            and f'type=volume,src={volume},dst=/tmp' in argv, 'the inspect names another container or volume')
    state = container['State']
    require(type(state['ExitCode']) is int and state['Status'] == 'exited' and state['Running'] is False
            and state['Pid'] == 0, 'the inspected owner had not stopped')
    ran = interval(state)
    # The lead removed the container, its volume (after copying it) and the credential copy by hand: verify.
    require(not docker('ps', '-aq', '--no-trunc', '--filter', f'name=^/{name}$'), f'container {name} still exists')
    require(not docker('volume', 'ls', '-q', '--filter', f'name=^{volume}$'), f'volume {volume} still exists')
    require(not os.path.lexists(Path(lane.runtime['scratch']) / 'credentials' / CODEX), 'credential copy remains')
    if any(tmp.iterdir()):  # a pass that ended after its restore
        require(tree_matches(tmp, listed), f'{CODEX}: tmp holds neither nothing nor the verified copy')
    return tmp, copy, listed, name, volume, state, ran


def archive_c100(runtime_path):
    lane = lane_lock(runtime_path, 'codex')
    try:
        out = slot_free(lane.output, CODEX)
        tmp, copy, listed, name, volume, state, ran = verified(verify_c100, lane, out)
        exit_code = state['ExitCode']
        # Where preserve_tmp would have put /tmp: plan['tmp'], its root taking the volume root's mode.
        if not any(tmp.iterdir()):
            shutil.copytree(copy, tmp, symlinks=True, dirs_exist_ok=True)
            require(tree_matches(tmp, listed), f'{CODEX}: the restored tmp differs from its checksum list')
        # A refusal from here on leaves the verified tmp and the manifest, which a second pass accepts and rewrites.
        sealed, failures = cell.seal_after_teardown(out)
        require(not failures, 'evidence collection failed: ' + '; '.join(failures[:3]))
        try:
            cell.locate.select(out, json.loads((out / 'baseline.json').read_text()))
        except cell.locate.LocatorError as exc:
            raise Refused(f'{CODEX}: locate cannot choose a tree: {exc}') from None
        try:
            recorded = cell.usage.record(out)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:  # as run(): recorded, never a stop
            recorded = dict(completeness=f'UNKNOWN ({type(exc).__name__}: {exc})', input_tokens=None, output_tokens=None)

        record = base_record(out)
        # run()'s "created, and its end not written" path: the owner is taken to have run.
        unrecorded = not (out / 'run/result.json').is_file() and (out / 'run/started.json').is_file()
        record.update(owner_ran=unrecorded, status='STOP', reason=REASON, operator_recovery=recovery(),
                      owner_status='EXITED_0' if exit_code == 0 else 'EXITED_NONZERO',
                      container=dict(oom_killed=state['OOMKilled'], exit_code=exit_code),
                      oom_killed=state['OOMKilled'] is True, owner_seconds=None,
                      owner_seconds_unknown='the lane was killed before run/result.json recorded the owner interval',
                      container_interval=ran, teardown='CLEAN',
                      teardown_by=dict(operator='the lead, by hand, after saving the inspect and copying the volume',
                                       container=name, volume=volume, credential_copy='removed unread',
                                       tmp=f'restored from {copy.name}: {len(listed)} files match its checksum list'),
                      usage=recorded['completeness'], input_tokens=recorded['input_tokens'],
                      output_tokens=recorded['output_tokens'], evidence_manifest_sha256=sealed)
        if record['owner_ran']:
            record = cell.stop_evidence(out, record, proved=record['teardown'] == 'CLEAN')
        verdict = lane.output / f'verdict-{CODEX}.json'
        require(cell.write_verdict(verdict, record) == 2 and verdict.is_file(), f'{verdict.name} could not be written')
        number = driver.archive(lane.output, CODEX)
        lane.event('amendment5_archived', cell=CODEX, archive=f'{CODEX}.stop-{number}')
        return 0
    finally:
        lane.lock.close()


if __name__ == '__main__':
    commands = dict(c037=recover_c037, c100=archive_c100)
    if len(sys.argv) != 3 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    try:
        sys.exit(commands[sys.argv[1]](sys.argv[2]))
    except Refused as exc:
        print(f'REFUSED: {exc}', file=sys.stderr)
        sys.exit(1)

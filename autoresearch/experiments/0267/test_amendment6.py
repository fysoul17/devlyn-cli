"""Amendment 6's operator command on a fixture attempt, in test_amendment5.py's style: the real driver, run_cell and
locate run; Docker, the owner, the checks and the assessors are its fakes. c072, stopped by the receipt rule as it was
on 2026-12-04 and recovered, gives the verdict the slot has when the amended locator selects at once."""
import contextlib
import datetime
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from unittest import mock

import pytest

HERE = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location('test_amendment6_' + name, HERE / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


amendment6, decide, fakes = load('amendment6'), load('decide'), load('test_amendment5')
driver, runner = amendment6.driver, amendment6.cell
fakes.driver, fakes.runner = driver, runner  # its fakes patch the modules the command under test runs
SLOT, ROW = amendment6.SLOT, [amendment6.SLOT, 'D4', 'B', 'claude', '7']
RECEIPTS = [f'cell/work/.git/devlyn-completion/{key}/receipt.json' for key in ('b', 'a')]  # oldest first
STOPPED = 'more than one accepted receipt: ' + ', '.join(RECEIPTS)


@pytest.fixture
def template(tmp_path):
    """The attempt as its owner left it: two accepted direct deliveries of one tree, as different commits."""
    out = fakes.prepared(tmp_path / 'template' / SLOT, SLOT, 'D4', 'B', 'claude', 'claude')
    work, allocation = out / 'cell/work', json.loads((out / 'baseline.json').read_text())['allocation_sha']
    commits = []
    for i, name in enumerate(RECEIPTS):
        fakes.git(work, 'checkout', '-q', '--detach', allocation)
        (work / 'server/index.js').write_text('module.exports = 2;\n')
        fakes.git(work, '-c', 'user.name=f', '-c', 'user.email=f@f', 'commit', '-qam', f'delivery {i}')
        commits.append(runner.locate.git(work, 'rev-parse', 'HEAD'))
        (out / name).parent.mkdir(parents=True)
        (out / name).write_text(json.dumps(dict(
            allocation='owned', baseline=allocation, anchor='/cell/work', task=f't{i}', worktree=f'/cell/t{i}',
            source_sha=commits[i], acceptance=dict(kind='direct', task=f't{i}', source_sha=commits[i]))))
        os.utime(out / name, (1000 + i, 1000 + i))
    (out / 'tmp/pytest-0').mkdir()  # links the owner's processes left, as in the live attempt
    (out / 'tmp/pytest-0/current').symlink_to('/absent')
    assert commits[0] != commits[1]
    return out


def ready(result=True, during=lambda: None):
    """Driver.ready() answering result, with the logins it approves, after whatever happens meanwhile (during)."""
    calls = []

    def fake(self, *args):
        calls.append(args)
        self.approved_account, self.approved_codex = (fakes.ASSESSOR['account'], b'approved login') if result else (None, None)
        self.event('renewed' if result else 'hold', reason='the lane records what readiness did')
        during()
        return result
    return mock.patch.object(driver.Driver, 'ready', fake), calls


def days_ago(days):
    return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).isoformat()


def run(root, template):
    root.mkdir()
    fakes.common(root)
    path = fakes.runtime(root, 'claude')
    with fakes.edges(root, template):
        return path, runner.run(path, SLOT, 'D4', 'B', 'claude', expected_account=fakes.VENUE['account'])


def verdict(root):
    return json.loads((root / 'output' / f'verdict-{SLOT}.json').read_text())


@pytest.fixture
def at_once(tmp_path, template):
    _, rc = run(tmp_path / 'at-once', template)
    assert rc == 0
    return verdict(tmp_path / 'at-once')


@pytest.fixture
def stopped(tmp_path, template, monkeypatch):
    """The latched STOP of the unamended receipt rule, cleared with amendment-6.md, and the pins read from it."""
    root = tmp_path / 'stopped'
    with mock.patch.object(runner.locate, 'select', side_effect=runner.locate.LocatorError(STOPPED)):
        path, rc = run(root, template)
    out, before = root / 'output' / SLOT, verdict(root)
    assert (rc, before['reason'], before['scope_error']) == (2, 'locator: ' + STOPPED, STOPPED)
    (root / 'output/driver-status-claude.json').write_text(json.dumps(dict(
        renewed_expiries=[], split_blocks=[], split_wait={}, first_smoke_dispatch=days_ago(5))))
    monkeypatch.setattr(amendment6, 'C072', dict(verdict=runner.digest(root / 'output' / f'verdict-{SLOT}.json'),
                                                seal=runner.digest(out / 'seal.json'),
                                                manifest=runner.digest(out / 'evidence.manifest.json'),
                                                harness=runner.tree_sha256(out / 'harness'),
                                                attempt=runner.tree_sha256(out), receipts=RECEIPTS))
    lane = driver.Driver(path, [ROW])
    with pytest.raises(driver.Stopped):
        lane.run()
    assert lane.state['harm_latch'] == dict(cell=SLOT, reason='STOP locator: ' + STOPPED,
                                            verdict_sha256=amendment6.C072['verdict'])
    lane.clear_latch(amendment6.AMENDMENT)
    lane.lock.close()
    return root, path, out


def status(root):
    return json.loads((root / 'output/driver-status-claude.json').read_text())


def events(root):
    return [json.loads(line)['event'] for line in (root / 'output/driver-claude.log').read_text().splitlines()]


def without_recovery(record):
    return {k: v for k, v in record.items() if k != 'operator_recovery'}


def test_c072_recovery_gives_the_verdict_of_the_amended_locator(stopped, at_once, template):
    root, path, out = stopped
    patch, calls = ready()
    with fakes.edges(root, template) as (checks, assessors), patch, \
            mock.patch.object(runner, 'assessment_snapshot', return_value=(fakes.ASSESSOR, None)) as login:
        assert amendment6.recover(path) == 0
    recovered = verdict(root)
    assert without_recovery(recovered) == at_once
    assert recovered['status'] == 'COMPLETE' and 'amendment' not in recovered and 'scope_error' not in recovered
    assert (recovered['snapshot']['receipt'], recovered['snapshot']['duplicates']) == (RECEIPTS[0], RECEIPTS[1:])
    assert json.loads((out / 'snapshot.json').read_text()) == recovered['snapshot']
    assert (out / 'snapshot/server/index.js').read_text() == 'module.exports = 2;\n'
    recovery = recovered['operator_recovery']
    assert set(recovery) == {'amendment', 'amendment_sha256', 'at'}
    assert (recovery['amendment'], recovery['amendment_sha256']) == (
        'amendment-6.md', runner.digest(amendment6.AMENDMENT))
    assert calls == [(1500, SLOT, amendment6.PREVIOUS)]
    checks.assert_called_once()
    assessors.assert_called_once()
    assert login.call_args.args[1] == b'approved login'
    assert events(root)[-3:] == ['renewed', 'harm_latch', 'amendment6_recovered']
    assert 'harm_latch' not in status(root)
    # In place: one chargeable owner attempt, no archive, and the restarted lane skips the finished slot.
    assert not list((root / 'output').glob('*.stop-*'))
    row = decide.load(root / 'output', [ROW])[SLOT]
    assert row['attempts'] == [dict(wall=812.5, input=120, output=7, usage=True)] and row['archived'] == {}
    lane = driver.Driver(path, [ROW])
    with mock.patch.object(runner, 'run', side_effect=AssertionError('owner redispatched')):
        lane.run()
    lane.lock.close()


@pytest.mark.parametrize('assessor, reason', [
    ((None, 'token expires in 10s'), 'token expires in 10s'),
    ((dict(fakes.ASSESSOR, account=['another', 'org']), None), 'account changed after reserve check')])
def test_c072_assessor_hold_is_finished_by_the_lanes_regrade(stopped, at_once, template, assessor, reason):
    root, path, out = stopped
    patch, _ = ready()
    with fakes.edges(root, template, assessor=assessor) as (_, assessors), patch:
        assert amendment6.recover(path) == 2
    assessors.assert_not_called()
    held = verdict(root)
    assert held['reason'] == 'assessment held: ' + reason and 'harm_latch' not in status(root)
    lane = driver.Driver(path, [ROW])
    with fakes.edges(root, template) as (checks, assessors), mock.patch.object(lane, 'ready', return_value=True), \
            mock.patch.object(runner, 'run', side_effect=AssertionError('owner redispatched')):
        lane.run()
    lane.lock.close()
    checks.assert_not_called()  # the regrade reads the checks the recovery wrote
    assessors.assert_called_once()
    assert {k: v for k, v in without_recovery(verdict(root)).items() if k != 'regraded'} == at_once


CHANGED = 'the attempt folder is not as the STOP left it'
REFUSALS = {
    # The lane, its lock and its state
    'lock held': 'driver-claude.lock is held', 'codex lane': 'takes the claude lane runtime',
    'no output folder': 'driver-claude.lock', 'no lock file': 'driver-claude.lock',
    'lane latched': 'harm latch in lane claude', 'peer latched': 'harm latch in lane codex',
    'deadline passed': 'the seven days have passed', 'another verdict after the deadline': 'not the latched STOP',
    'other caps': 'would record harm_latch: lane claude failed while it was set up: ValueError: registration caps',
    'SMOKE start unreconciled': 'would record first_smoke_dispatch',
    'SMOKE start malformed': 'would record harm_latch: lane claude failed while it was set up: ValueError',
    # The STOP and its effective clearance
    'no verdict': 'not the latched STOP', 'another verdict': 'not the latched STOP',
    'linked verdict': 'not the latched STOP', 'amendment changed': 'amendment-6.md differs from the reviewed text',
    'not cleared': 'not cleared with amendment-6.md', 'cleared with another amendment': 'not cleared with amendment-6.md',
    'another verdict cleared': 'not cleared with amendment-6.md',
    'cleared again with another amendment': 'not cleared with amendment-6.md',
    'another verdict cleared later': 'not cleared with amendment-6.md',
    # An earlier pass or attempt, and aliases
    'pass started': CHANGED, 'assessment archived': CHANGED,
    'verdict archived': f'an archived attempt exists: verdict-{SLOT}.stop-1.json',
    'attempt archived': f'an archived attempt exists: {SLOT}.stop-1',
    'no attempt folder': 'seal.json differs', 'linked attempt folder': f'{SLOT} is not a preserved directory',
    'linked usage': CHANGED, 'usage with another name': 'usage.json has another name',
    'linked session': CHANGED, 'linked sessions folder': CHANGED, 'empty trace folder': CHANGED,
    '.devlyn linked in tmp': CHANGED,
    # The sealed evidence
    'seal changed': 'seal.json differs', 'prompt changed': 'prompt.txt differs from its seal',
    'caller changed': 'caller.json differs', 'tasks changed': 'tasks.json differs',
    'instruction seal changed': 'instructions.seal.json differs', 'control changed': 'control.manifest.json differs',
    'image changed': 'image or control differs', 'manifest changed': 'evidence.manifest.json differs',
    'raw evidence changed': 'raw evidence differs from its manifest: run/stdout',
    'receipt added': 'raw evidence differs from its manifest: cell/work/.git/devlyn-completion/c/receipt.json',
    'harness changed': 'harness differs', 'final.txt changed': 'final.txt differs',
    'receipt times swapped': 'does not select the pinned receipt', 'locator stops': 'LocatorError: ' + STOPPED}


def arrange(case, root, path, out, monkeypatch, tmp_path):
    """Bring the cleared STOP into the named state. Returns the runtime file the command gets."""
    output, state_path = root / 'output', root / 'output/driver-status-claude.json'
    verdict_path, state, runtime = output / f'verdict-{SLOT}.json', status(root), json.loads(path.read_text())
    cleared, = state['cleared_latches']
    other = output / 'c070-D3-claude-B-r7'  # another slot's attempt, which an alias would reach
    other.mkdir()
    shutil.copy(out / 'usage.json', other)

    def lane_state(**changes):
        state_path.write_text(json.dumps(dict(state, **changes)))

    def clearances(*items):
        lane_state(cleared_latches=list(items))

    def smoke_start(value):
        (output / 'smoke-claude-A/run').mkdir(parents=True)
        (output / 'smoke-claude-A/run/started.json').write_text(json.dumps(dict(started_at=value)))

    def tasks_changed():
        (tmp_path / 'tasks.json').write_text(runner.prepare.TASKS_PATH.read_text() + '\n')
        monkeypatch.setattr(runner.prepare, 'TASKS_PATH', tmp_path / 'tasks.json')

    def another_verdict():
        verdict_path.write_text(json.dumps(dict(verdict(root), reason='locator: other')))

    def linked(target, name, make=os.symlink):
        (out / name).parent.mkdir(parents=True, exist_ok=True)
        (out / name).unlink(missing_ok=True)
        make(target, out / name)

    def receipt_added():
        (out / 'cell/work/.git/devlyn-completion/c').mkdir()
        (out / 'cell/work/.git/devlyn-completion/c/receipt.json').write_text('{}')

    actions = {
        'lock held': lambda: None, 'codex lane': lambda: None,
        'no output folder': lambda: path.write_text(json.dumps(dict(runtime, output=str(root / 'absent')))),
        'no lock file': lambda: (output / 'driver-claude.lock').unlink(),
        'lane latched': lambda: lane_state(harm_latch=dict(cell=SLOT, reason='r', verdict_sha256=None)),
        'peer latched': lambda: (output / 'driver-status-codex.json').write_text('{"harm_latch": {"cell": null}}'),
        'deadline passed': lambda: lane_state(first_smoke_dispatch=days_ago(7)),
        'another verdict after the deadline': lambda: (lane_state(first_smoke_dispatch=days_ago(7)), another_verdict()),
        'other caps': lambda: path.write_text(json.dumps(dict(runtime, caps=dict(seven_day=99, five_hour=95)))),
        'SMOKE start unreconciled': lambda: smoke_start(1), 'SMOKE start malformed': lambda: smoke_start('today'),
        'no verdict': lambda: verdict_path.rename(output / 'verdict-c070-D3-claude-B-r7.json'),
        'another verdict': another_verdict,
        'linked verdict': lambda: verdict_path.symlink_to(verdict_path.rename(tmp_path / 'verdict.json')),
        'amendment changed': lambda: monkeypatch.setattr(amendment6, 'AMENDMENT_SHA256', '0' * 64),
        'not cleared': clearances,
        'cleared with another amendment': lambda: clearances(dict(cleared, amendment=str(HERE / 'amendment-5.md'))),
        'another verdict cleared': lambda: clearances(dict(cleared, verdict_sha256='0' * 64)),
        'cleared again with another amendment': lambda: clearances(
            cleared, dict(cleared, amendment=str(HERE / 'amendment-5.md'))),
        'another verdict cleared later': lambda: clearances(cleared, dict(cleared, verdict_sha256='0' * 64)),
        'pass started': lambda: (out / 'snapshot').mkdir(),
        'assessment archived': lambda: (out / 'assessment.stop-1').mkdir(),
        'verdict archived': lambda: shutil.copy(verdict_path, output / f'verdict-{SLOT}.stop-1.json'),
        'attempt archived': lambda: (output / f'{SLOT}.stop-1').mkdir(),
        'no attempt folder': lambda: out.rename(out.with_name('elsewhere')),
        'linked attempt folder': lambda: out.symlink_to(out.rename(out.with_name('elsewhere'))),
        'linked usage': lambda: linked(other / 'usage.json', 'usage.json'),
        'usage with another name': lambda: linked(other / 'usage.json', 'usage.json', os.link),
        'linked session': lambda: linked(other / 'usage.json', 'home/.claude/projects/s.jsonl'),
        'linked sessions folder': lambda: linked(other, 'home/.codex/sessions'),
        'empty trace folder': lambda: (out / 'cell/trace/trace-x').mkdir(),
        '.devlyn linked in tmp': lambda: linked(other, 'tmp/a/.devlyn'),
        'seal changed': lambda: (out / 'seal.json').write_text((out / 'seal.json').read_text() + ' '),
        'prompt changed': lambda: (out / 'prompt.txt').write_text('another task'),
        'caller changed': lambda: (out / 'harness/caller.json').write_text('{}'),
        'tasks changed': tasks_changed,
        'instruction seal changed': lambda: (root / 'instructions.seal.json').write_text('{}'),
        'control changed': lambda: (root / 'control.manifest.json').write_text('{}'),
        'image changed': lambda: path.write_text(json.dumps(dict(runtime, image='sha256:other'))),
        'manifest changed': lambda: (out / 'evidence.manifest.json').write_text('{"files": {}, "failures": []}'),
        'raw evidence changed': lambda: (out / 'run/stdout').write_text(''),
        'receipt added': receipt_added,
        'harness changed': lambda: (out / 'harness/roles.json').write_text('{}'),
        'final.txt changed': lambda: (out / 'final.txt').write_text('Something else.'),
        'receipt times swapped': lambda: [os.utime(out / name, (2000 - i, 2000 - i)) for i, name in enumerate(RECEIPTS)],
        'locator stops': lambda: monkeypatch.setattr(
            runner.locate, 'select', mock.Mock(side_effect=runner.locate.LocatorError(STOPPED)))}
    assert actions.keys() == REFUSALS.keys()
    actions[case]()
    return fakes.runtime(root, 'codex') if case == 'codex lane' else path


@pytest.mark.parametrize('case', REFUSALS)
def test_c072_refusals_write_nothing(stopped, template, monkeypatch, tmp_path, case):
    root, path, out = stopped
    path = arrange(case, root, path, out, monkeypatch, tmp_path)
    with contextlib.closing(driver.Driver(path, []).lock) if case == 'lock held' else contextlib.nullcontext():
        before = runner.tree_sha256(root)
        patch, calls = ready()
        with fakes.edges(root, template) as (checks, assessors), patch, pytest.raises(amendment6.Refused) as refused:
            amendment6.recover(path)
        assert REFUSALS[case] in str(refused.value)
        checks.assert_not_called()
        assessors.assert_not_called()
        assert calls == [] and runner.tree_sha256(root) == before  # the whole runtime: no folder, lock or event either


def test_c072_is_checked_again_under_the_lock(stopped, template, monkeypatch):
    """A lane that held the lock between the checks and the command's own hold of it may have changed the slot."""
    root, path, out = stopped

    class Later(amendment6.Lane):
        def __init__(self, *args):
            (out / 'snapshot').mkdir()
            super().__init__(*args)
    monkeypatch.setattr(amendment6, 'Lane', Later)
    patch, calls = ready()
    with fakes.edges(root, template), patch, pytest.raises(amendment6.Refused, match=CHANGED):
        amendment6.recover(path)
    assert calls == [] and 'harm_latch' not in status(root)


def test_c072_not_ready_is_the_lanes_hold_and_nothing_else(stopped, template, capsys):
    root, path, out = stopped
    evidence, before = runner.tree_sha256(out), verdict(root)
    patch, calls = ready(False)
    with fakes.edges(root, template) as (checks, _), patch:
        assert amendment6.recover(path) == 3
    checks.assert_not_called()
    assert calls == [(1500, SLOT, amendment6.PREVIOUS)] and f'{SLOT}: not ready' in capsys.readouterr().err
    assert (events(root)[-1], runner.tree_sha256(out), verdict(root)) == ('hold', evidence, before)
    assert 'harm_latch' not in status(root)


@pytest.mark.parametrize('answer', [True, False])
@pytest.mark.parametrize('change, said', [('deadline', '7-day deadline reached'), ('peer latch', 'harm latch in lane codex')])
def test_c072_acts_on_readiness_only_while_the_lanes_are_active(stopped, template, monkeypatch, change, said, answer):
    root, path, out = stopped
    evidence, before = runner.tree_sha256(out), verdict(root)

    def during():
        if change == 'peer latch':
            (root / 'output/driver-status-codex.json').write_text('{"harm_latch": {"cell": null, "reason": "r"}}')
        else:
            clock = mock.Mock(wraps=datetime.datetime)
            clock.now.return_value = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=3)
            monkeypatch.setattr(driver, 'datetime', mock.Mock(wraps=datetime, datetime=clock))
    patch, _ = ready(answer, during)
    with fakes.edges(root, template) as (checks, assessors), patch, pytest.raises(amendment6.Refused, match=said):
        amendment6.recover(path)
    checks.assert_not_called()
    assessors.assert_not_called()
    assert events(root)[-1] == ('renewed' if answer else 'hold')  # readiness's own event; the refusal adds none
    assert (runner.tree_sha256(out), verdict(root), 'harm_latch' in status(root)) == (evidence, before, False)


@pytest.mark.parametrize('fault', ['verdict write refused', 'held verdict write refused', 'checks raise', 'interrupted'])
def test_c072_unproved_verdict_keeps_both_lanes_stopped(stopped, template, capsys, fault):
    root, path, out = stopped
    target, replace = root / 'output' / f'verdict-{SLOT}.json', os.replace

    def refused(source, destination, **kwargs):
        if Path(destination) == target:
            raise OSError(28, 'No space left on device')
        return replace(source, destination, **kwargs)
    checks = {'checks raise': mock.Mock(side_effect=TypeError('broken')),
              'interrupted': mock.Mock(side_effect=KeyboardInterrupt)}.get(fault, fakes.evaluated)
    assessor = (None, 'held') if 'held' in fault else (fakes.ASSESSOR, None)
    patch, _ = ready()
    with fakes.edges(root, template, check=checks, assessor=assessor), patch, \
            mock.patch.object(os, 'replace', refused if 'write' in fault else replace):
        if fault == 'interrupted':
            with pytest.raises(KeyboardInterrupt):
                amendment6.recover(path)
        else:
            assert amendment6.recover(path) == 4
            said = capsys.readouterr().err
            assert 'NOT FINISHED' in said and 'Both lanes stay stopped' in said
    assert runner.digest(target) == amendment6.C072['verdict']
    assert events(root)[-1] == 'harm_latch' and status(root)['harm_latch']['cell'] is None
    for lane_path in (path, fakes.runtime(root, 'codex')):  # the STOP's clearance does not free either lane
        lane = driver.Driver(lane_path, [ROW, ['c143-D3-codex-B-r6', 'D3', 'B', 'codex', '6']])
        with pytest.raises(driver.Stopped, match='harm latch in lane claude'):
            lane.run()
        lane.lock.close()
    with pytest.raises(amendment6.Refused, match=CHANGED):  # nor does a second pass
        amendment6.recover(path)


def test_command_line_takes_c072_only_and_exits_non_zero_on_a_refusal(stopped):
    root, path, _ = stopped
    before = runner.tree_sha256(root)
    for slot, said in (('c073', 'amendment6.py c072 <runtime-claude.json>'),
                       ('c072', f'REFUSED: {SLOT}: its verdict is not the latched STOP')):  # the fixture's, not the live one
        done = subprocess.run([sys.executable, '-B', str(HERE / 'amendment6.py'), slot, str(path)], capture_output=True, text=True)
        assert (done.returncode, done.stdout) == (1, '') and said in done.stderr
    assert runner.tree_sha256(root) == before


def test_previous_is_the_other_half_of_the_slots_block():
    rows = driver.rows([str(HERE / 'cells.tsv')])
    i = next(i for i, row in enumerate(rows) if row[0] == SLOT)
    before, row = rows[i - 1], rows[i]
    assert row == ROW and before[0] == amendment6.PREVIOUS and (before[1], before[3], before[-1]) == (row[1], row[3], row[-1])


def test_the_reviewed_amendment_names_every_pin():
    text = amendment6.AMENDMENT.read_text()
    assert runner.digest(amendment6.AMENDMENT) == amendment6.AMENDMENT_SHA256
    receipts = amendment6.C072['receipts']
    assert all(pin in text for pin in [*receipts, *(v for v in amendment6.C072.values() if v is not receipts)])

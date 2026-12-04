"""Amendment 6's operator command on a fixture attempt, in test_amendment5.py's style: the real driver, run_cell and
locate run; Docker, the owner, the checks and the assessors are its fakes. c072, stopped by the receipt rule as it was
on 2026-12-04 and recovered, gives the verdict the slot has when the amended locator selects at once."""
import importlib.util
import json
import os
from pathlib import Path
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
    assert commits[0] != commits[1]
    return out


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
    assert not any(os.path.lexists(out / name) for name in amendment6.LATER)
    monkeypatch.setattr(amendment6, 'C072', dict(verdict=runner.digest(root / 'output' / f'verdict-{SLOT}.json'),
                                                seal=runner.digest(out / 'seal.json'),
                                                manifest=runner.digest(out / 'evidence.manifest.json'),
                                                harness=runner.tree_sha256(out / 'harness')))
    lane = driver.Driver(path, [ROW])
    with pytest.raises(driver.Stopped):
        lane.run()
    assert lane.state['harm_latch'] == dict(cell=SLOT, reason='STOP locator: ' + STOPPED,
                                            verdict_sha256=amendment6.C072['verdict'])
    lane.clear_latch(amendment6.AMENDMENT)
    lane.lock.close()
    return root, path, out


def without_recovery(record):
    return {k: v for k, v in record.items() if k != 'operator_recovery'}


def test_c072_recovery_gives_the_verdict_of_the_amended_locator(stopped, at_once, template):
    root, path, out = stopped
    patch, calls = fakes.ready()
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
    assert json.loads((root / 'output/driver-claude.log').read_text().splitlines()[-1])['event'] == 'amendment6_recovered'
    # In place: one chargeable owner attempt, no archive, and the restarted lane skips the finished slot.
    assert not list((root / 'output').glob('*.stop-*'))
    row = decide.load(root / 'output', [ROW])[SLOT]
    assert row['attempts'] == [dict(wall=812.5, input=120, output=7, usage=True)] and row['archived'] == {}
    lane = driver.Driver(path, [ROW])
    with mock.patch.object(runner, 'run', side_effect=AssertionError('owner redispatched')):
        lane.run()
    lane.lock.close()


def test_c072_assessor_hold_is_finished_by_the_lanes_regrade(stopped, at_once, template):
    root, path, out = stopped
    patch, _ = fakes.ready()
    with fakes.edges(root, template, assessor=(None, 'token expires in 10s')), patch:
        assert amendment6.recover(path) == 2
    held = verdict(root)
    assert held['reason'] == 'assessment held: token expires in 10s'
    lane = driver.Driver(path, [ROW])
    with fakes.edges(root, template) as (checks, assessors), mock.patch.object(lane, 'ready', return_value=True), \
            mock.patch.object(runner, 'run', side_effect=AssertionError('owner redispatched')):
        lane.run()
    lane.lock.close()
    checks.assert_not_called()  # the regrade reads the checks the recovery wrote
    assessors.assert_called_once()
    assert {k: v for k, v in without_recovery(verdict(root)).items() if k != 'regraded'} == at_once


REFUSALS = {'lock held': 'driver-claude.lock is held', 'codex lane': 'takes the claude lane runtime',
            'lane latched': 'harm latch in lane claude', 'no verdict': 'not the latched STOP',
            'another verdict': 'not the latched STOP', 'not cleared': 'not cleared with amendment-6.md',
            'cleared with another amendment': 'not cleared with amendment-6.md',
            'another verdict cleared': 'not cleared with amendment-6.md', 'pass started': 'snapshot exists',
            'no attempt folder': 'seal.json differs', 'seal changed': 'seal.json differs',
            'prompt changed': 'prompt.txt differs from its seal', 'caller changed': 'caller.json differs',
            'tasks changed': 'tasks.json differs', 'instruction seal changed': 'instructions.seal.json differs',
            'control changed': 'control.manifest.json differs', 'image changed': 'image or control differs',
            'manifest changed': 'evidence.manifest.json differs',
            'raw evidence changed': 'raw evidence differs from its manifest: run/stdout',
            'receipt added': 'raw evidence differs from its manifest: cell/work/.git/devlyn-completion/c/receipt.json',
            'harness changed': 'harness differs', 'final.txt changed': 'final.txt differs',
            'locator stops': 'LocatorError: ' + STOPPED}


@pytest.mark.parametrize('case', [*REFUSALS, 'not ready'])
def test_c072_refusals_write_nothing(stopped, template, monkeypatch, tmp_path, case):
    root, path, out = stopped
    output, status = root / 'output', root / 'output/driver-status-claude.json'
    state, holder = json.loads(status.read_text()), None
    cleared, = state['cleared_latches']
    if case == 'lock held':
        holder = driver.Driver(path, [])
    elif case == 'codex lane':
        path = fakes.runtime(root, 'codex')
    elif case == 'lane latched':
        status.write_text(json.dumps(dict(state, harm_latch=dict(cell=SLOT, reason='r', verdict_sha256=None))))
    elif case == 'no verdict':  # another slot's STOP is the one on record
        (output / f'verdict-{SLOT}.json').rename(output / 'verdict-c070-D3-claude-B-r7.json')
    elif case == 'another verdict':
        (output / f'verdict-{SLOT}.json').write_text(json.dumps(dict(verdict(root), reason='locator: other')))
    elif case == 'not cleared':
        status.write_text(json.dumps(dict(state, cleared_latches=[])))
    elif case == 'cleared with another amendment':
        status.write_text(json.dumps(dict(state, cleared_latches=[dict(cleared, amendment=str(HERE / 'amendment-5.md'))])))
    elif case == 'another verdict cleared':
        status.write_text(json.dumps(dict(state, cleared_latches=[dict(cleared, verdict_sha256='0' * 64)])))
    elif case == 'pass started':
        (out / 'snapshot').mkdir()
    elif case == 'no attempt folder':
        out.rename(out.with_name('elsewhere'))
    elif case == 'seal changed':
        (out / 'seal.json').write_text((out / 'seal.json').read_text() + ' ')
    elif case == 'prompt changed':
        (out / 'prompt.txt').write_text('another task')
    elif case == 'caller changed':
        (out / 'harness/caller.json').write_text('{}')
    elif case == 'tasks changed':
        other = tmp_path / 'tasks.json'
        other.write_text(runner.prepare.TASKS_PATH.read_text() + '\n')
        monkeypatch.setattr(runner.prepare, 'TASKS_PATH', other)
    elif case == 'instruction seal changed':
        (root / 'instructions.seal.json').write_text('{}')
    elif case == 'control changed':
        (root / 'control.manifest.json').write_text('{}')
    elif case == 'image changed':
        path.write_text(json.dumps(dict(json.loads(path.read_text()), image='sha256:other')))
    elif case == 'manifest changed':
        (out / 'evidence.manifest.json').write_text('{"files": {}, "failures": []}')
    elif case == 'raw evidence changed':
        (out / 'run/stdout').write_text('')
    elif case == 'receipt added':
        (out / 'cell/work/.git/devlyn-completion/c').mkdir()
        (out / 'cell/work/.git/devlyn-completion/c/receipt.json').write_text('{}')
    elif case == 'harness changed':
        (out / 'harness/roles.json').write_text('{}')
    elif case == 'final.txt changed':
        (out / 'final.txt').write_text('Something else.')
    elif case == 'locator stops':
        monkeypatch.setattr(runner.locate, 'select', mock.Mock(side_effect=runner.locate.LocatorError(STOPPED)))
    if not holder:
        driver.Driver(path, []).lock.close()  # the lane's lock file exists, as on the live root
    before = runner.tree_sha256(output)
    patch, calls = fakes.ready(case != 'not ready')
    with fakes.edges(root, template) as (checks, assessors), patch:
        if case == 'not ready':
            assert amendment6.recover(path) == 3
        else:
            with pytest.raises(amendment6.Refused) as refused:
                amendment6.recover(path)
            assert REFUSALS[case] in str(refused.value)
    checks.assert_not_called()
    assessors.assert_not_called()
    assert calls == ([(1500, SLOT, amendment6.PREVIOUS)] if case == 'not ready' else [])
    if holder:
        holder.lock.close()
    assert runner.tree_sha256(output) == before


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

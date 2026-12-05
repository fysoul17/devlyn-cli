"""Amendment 7's host step on a fixture archive shaped like c072-D4-claude-B-r7.stop-1: two accepted direct receipts
with the pinned names whose commits have one Git tree, and its locator STOP verdict (the pin is that fixture verdict's
digest). The real driver, run_cell, locate and check run, and nothing is faked but the pin. Each refusal leaves the
runtime root as it was. The step takes the graded tree and scope result once, the verdict keeps its bytes (the
driver's receipt), and the readers of steps 19-28 then find the attempt as they find other archived attempts."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent


def load(name, path):
    spec = importlib.util.spec_from_file_location('test_amendment7_' + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


amendment7 = load('amendment7', HERE / 'amendment7.py')
driver, runner = amendment7.driver, amendment7.cell
decide = load('decide', HERE / 'decide.py')
harm_check = load('harm_check', HERE / 'harm_check.py')
fc_judge = load('fc_judge', HERE / 'fc_judge.py')
SLOT, ATTEMPT = driver.AMENDED_LOCATOR_SLOT, amendment7.ATTEMPT
OLDER, NEWER = '6cac994e034d2ce19382526a', '47a22de29709c24a9b7088f1'
LIVE_PIN = driver.AMENDED_LOCATOR_STOP


def git(work, *args):
    return subprocess.run(['git', '-C', str(work), *args], check=True, capture_output=True, text=True).stdout.strip()


def snapshot_of(root):
    """Every entry under root: its type, mode, bytes or link target and modification time."""
    found = {}
    for path in sorted(root.rglob('*')):
        info = path.lstat()
        content = (os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else None)
        found[str(path.relative_to(root))] = (info.st_mode, info.st_mtime_ns, content)
    return found


class Fixture(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        self.output = self.root / 'output'
        self.output.mkdir()
        self.runtime = self.root / 'runtime-smoke.json'
        self.runtime.write_text(json.dumps(dict(output=str(self.output), image='test-image')))
        for lane in amendment7.LANES:
            (self.output / f'driver-{lane}.lock').touch()
            self.status(lane, dict(event='complete', cells=80))
        self.out = self.archive(('two\n', 'two\n'))
        self.verdict = self.output / f'verdict-{ATTEMPT}.json'
        self.stop()

    def status(self, lane, current, **state):
        (self.output / f'driver-status-{lane}.json').write_text(json.dumps(dict(state, current=current)))

    def archive(self, texts, names=(OLDER, NEWER)):
        """The archived attempt: an allocation, one delivery per text on its own branch with an accepted direct receipt
        under the given name (the first the oldest), and the baseline the locator and the scope check read."""
        out = self.output / ATTEMPT
        shutil.rmtree(out, ignore_errors=True)
        work = out / 'cell/work'
        (work / 'src/click').mkdir(parents=True)
        (work / 'src/click/utils.py').write_text('one\n')
        git(work, 'init', '-q', '-b', 'main')
        git(work, 'add', '-A')
        commit = ('-c', 'user.name=P', '-c', 'user.email=p@localhost', 'commit', '-qam')
        git(work, *commit, 'allocation')
        allocation = git(work, 'rev-parse', 'HEAD')
        with tempfile.TemporaryDirectory() as temp:
            files = runner.locate.packet.tree(runner.locate.raw_tree(['git', '-C', str(work)], allocation, Path(temp)))
        (out / 'baseline.json').write_text(json.dumps(dict(task='D4', allocation_sha=allocation, files=files)))
        for i, (text, name) in enumerate(zip(texts, names)):
            git(work, 'checkout', '-q', '-b', f'task/t{i}', allocation)
            (work / 'src/click/utils.py').write_text(text)
            git(work, *commit, f'delivery {i}')
            sha = git(work, 'rev-parse', 'HEAD')
            receipt = work / f'.git/devlyn-completion/{name}/receipt.json'
            receipt.parent.mkdir(parents=True)
            receipt.write_text(json.dumps(dict(
                allocation='owned', baseline=allocation, anchor='/cell/work', task=f't{i}', worktree=f'/cell/t{i}',
                source_sha=sha, acceptance=dict(kind='direct', task=f't{i}', source_sha=sha))))
            os.utime(receipt, (1000 + i, 1000 + i))
        git(work, 'checkout', '-q', 'main')
        return out

    def stop(self, **fields):
        """The archived locator STOP as finish() wrote it, and the pin set to its digest."""
        reason = (f'locator: more than one accepted receipt: cell/work/.git/devlyn-completion/{OLDER}/receipt.json, '
                  f'cell/work/.git/devlyn-completion/{NEWER}/receipt.json')
        record = dict(cell=SLOT, task='D4', arm='B', config='claude', owner_status='EXITED_0', owner_seconds=900.0,
                      teardown='CLEAN', owner_ran=True, status='STOP', reason=reason, scope_violations=None,
                      scope_error=reason.removeprefix('locator: ')) | fields
        self.verdict.write_text(json.dumps(record, indent=2))
        pin = mock.patch.object(driver, 'AMENDED_LOCATOR_STOP', driver.digest(self.verdict))
        pin.start()
        self.addCleanup(pin.stop)

    def step(self, name=ATTEMPT):
        return amendment7.main(self.runtime, name)

    def refused(self, reason, name=ATTEMPT):
        before = snapshot_of(self.root)
        with self.assertRaises(amendment7.Refused) as refusal:
            self.step(name)
        self.assertIn(reason, str(refusal.exception))
        self.assertEqual(snapshot_of(self.root), before)


class Step(Fixture):
    # ------------------------------------------------------------------------------------------------ success

    def test_takes_the_graded_tree_and_scope_once_and_keeps_the_verdict(self):
        pinned = self.verdict.read_bytes()
        self.assertEqual(self.step(), 0)
        selection = json.loads((self.out / 'snapshot.json').read_text())
        self.assertEqual((selection['kind'], selection['receipt'], selection['duplicates']),
                         ('accepted', amendment7.SELECTED, [amendment7.DUPLICATE]))
        self.assertEqual((self.out / 'snapshot/src/click/utils.py').read_text(), 'two\n')
        changed, violations = runner.check.scope(self.out)
        self.assertEqual(json.loads((self.out / 'checks.json').read_text()),
                         dict(scope_violations=violations, changed=changed))
        self.assertFalse((self.out / 'snapshot.partial').exists())
        self.assertEqual(self.verdict.read_bytes(), pinned)  # the driver's receipt
        self.refused('evidence already present: snapshot, snapshot.json, checks.json')

    def test_the_spent_redispatch_receipt_holds_after_the_step(self):
        """Amendment 6's mechanism: with the clearance recorded, the archive's digest still marks c072's one amended
        redispatch as spent, so a later STOP on the slot is not redispatched and no latch on it can be cleared."""
        self.status('claude', dict(event='complete', cells=80), cleared_latches=[dict(
            cell=SLOT, amendment=str(HERE / 'amendment-6.md'), verdict_sha256=driver.AMENDED_LOCATOR_STOP)])
        runtime = self.root / 'runtime-claude.json'
        runtime.write_text(json.dumps(dict(output=str(self.output), lane='claude', renewal_lock=str(self.root / 'r'),
                                           caps=dict(seven_day=95, five_hour=95))))
        self.assertEqual(self.step(), 0)
        lane = driver.Driver(runtime, [])
        try:
            self.assertTrue(lane.amended_retry_archived(SLOT))
            self.assertFalse(lane.redispatch(SLOT, dict(status='STOP', reason='locator: more than one accepted')))
        finally:
            lane.lock.close()

    def test_a_graded_tree_other_than_the_verified_selection_is_not_taken(self):
        select = runner.locate.select
        verified = []

        def changed(out, baseline):  # the second reading, stop_evidence's own, differs from the first
            verified.append(select(out, baseline))
            return verified[-1] if len(verified) == 1 else dict(verified[-1], duplicates=[])
        with mock.patch.object(runner.locate, 'select', changed):
            self.assertEqual(self.step(), 2)
        self.assertEqual(len(verified), 2)
        self.refused('evidence already present: snapshot, snapshot.json, checks.json')

    def test_evidence_not_taken_is_reported_and_a_second_run_refuses(self):
        with mock.patch.object(runner.check, 'scope', side_effect=OSError('disk')):
            self.assertEqual(self.step(), 2)
        # unchosen moved the materialized tree aside; the selection it was made from stays
        self.assertEqual([e for e in amendment7.EVIDENCE if (self.out / e).exists()],
                         ['snapshot.json', 'snapshot.partial'])
        self.refused('evidence already present: snapshot.json, snapshot.partial')

    def test_a_fault_stop_evidence_raises_after_its_first_write_exits_2(self):
        """Not 1, which says nothing was written: the tree and selection are on disk, and a second run refuses."""
        with mock.patch.object(runner.check, 'scope', side_effect=KeyError('task')):  # not caught by stop_evidence
            self.assertEqual(self.step(), 2)
        self.refused('evidence already present: snapshot, snapshot.json')

    # ------------------------------------------------------------------------------------------------ refusals

    def test_refuses_another_slot(self):
        for name in (SLOT, f'{SLOT}.stop-2', 'c095-F10-codex-B-r4.stop-1', 'c140-D4-codex-B-r5.stop-1'):
            with self.subTest(name=name):
                self.refused(f'this step takes {ATTEMPT} only', name)

    def test_refuses_another_verdict(self):
        with mock.patch.object(driver, 'AMENDED_LOCATOR_STOP', LIVE_PIN):
            self.refused('is not the pinned STOP')  # the fixture's bytes under the live pin
        self.verdict.write_text(self.verdict.read_text() + '\n')
        self.refused('is not the pinned STOP')
        self.verdict.unlink()
        self.refused('is not the pinned STOP')

    def test_refuses_a_teardown_not_recorded_clean(self):
        for teardown in ('FAILED', None):
            with self.subTest(teardown=teardown):
                self.stop(teardown=teardown)
                self.refused('teardown not recorded as CLEAN')

    def test_refuses_when_evidence_is_present(self):
        for entry in amendment7.EVIDENCE:
            with self.subTest(entry=entry):
                path = self.out / entry
                path.mkdir() if entry in ('snapshot', 'snapshot.partial') else path.write_text('{}')
                self.refused(f'evidence already present: {entry}')
                shutil.rmtree(path) if path.is_dir() else path.unlink()
        (self.out / 'checks.json').symlink_to(self.root / 'absent')
        self.refused('evidence already present: checks.json')

    def test_refuses_another_selection(self):
        cases = (('two trees', ('two\n', 'three\n'), (OLDER, NEWER), 'LocatorError: more than one accepted receipt'),
                 ('times swapped', ('two\n', 'two\n'), (NEWER, OLDER), 'does not select the pinned receipt'),
                 ('another receipt', ('two\n', 'two\n'), ('d' * 24, NEWER), 'does not select the pinned receipt'),
                 ('no duplicate', ('two\n',), (OLDER,), 'does not select the pinned receipt'),
                 ('a third receipt', ('two\n', 'two\n', 'two\n'), (OLDER, NEWER, 'c' * 24),
                  'does not select the pinned receipt'))
        for label, texts, names, reason in cases:
            with self.subTest(label):
                self.out = self.archive(texts, names)
                self.refused(reason)

    def test_refuses_no_archived_folder(self):
        shutil.rmtree(self.out)
        self.refused('no archived attempt folder')
        (self.output / ATTEMPT).symlink_to(self.root)
        self.refused('no archived attempt folder')

    def test_refuses_while_a_lane_runs(self):
        runtime = self.root / 'runtime-codex.json'
        runtime.write_text(json.dumps(dict(output=str(self.output), lane='codex', renewal_lock=str(self.root / 'r'),
                                           caps=dict(seven_day=95, five_hour=95))))
        lane = driver.Driver(runtime, [])  # the real lane's lock
        try:
            self.refused('lane codex is running')
        finally:
            lane.lock.close()
        with open(self.output / 'driver-claude.lock', 'rb') as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.refused('lane claude is running')

    def test_refuses_a_lane_not_complete(self):
        for lane in amendment7.LANES:
            for current in (dict(event='run', cell='c160-F11-codex-B-r8', rc=0), dict(event='stop_requested'),
                            dict(event='stop', cells=80), dict(event='complete', cells=2), {}):  # 2: the rehearsal's
                with self.subTest(lane=lane, current=current):
                    self.status(lane, current)
                    self.refused(f'lane {lane} is not complete')
            self.status(lane, dict(event='complete', cells=80))
        (self.output / 'driver-status-codex.json').unlink()
        self.refused('driver-status-codex.json')
        (self.output / 'driver-codex.lock').unlink()
        self.refused('lane codex has no lock file')  # and none is created


class Readers(Fixture):
    """Steps 19-28's readers find the attempt the way they find other archived attempts: judge.py and fc_judge.py by
    its graded tree, harm_check.py by its folder, decide.py by its scope result."""

    def judge(self):
        with mock.patch.dict(os.environ, {'NX01_0267_RUNTIME': str(self.runtime)}):
            return load('judge', HERE / 'results/operator/judge.py')

    def test_readers_include_the_attempt(self):
        row = [SLOT, 'D4', 'B', 'claude', '7']
        charged = decide.load(self.output, [row])[SLOT]['attempts']
        before = decide.load(self.output, [row])[SLOT]['trees']['stop-1']
        self.assertEqual((before['tree'], before['scope']), (ATTEMPT, None))
        self.assertEqual(self.judge().graded_attempts(SLOT), ([], [SLOT, ATTEMPT]))
        self.assertEqual(self.step(), 0)
        judge = self.judge()
        self.assertEqual(judge.graded_attempts(SLOT), ([ATTEMPT], [SLOT]))  # run-all runs its witnesses
        self.assertIn(self.out, harm_check.attempts(self.output, SLOT))
        self.assertIn(self.out, fc_judge.attempts(self.output, SLOT))
        self.assertTrue(fc_judge.reported(self.output, self.out))
        with self.assertRaises(SystemExit) as unjudged:  # a graded tree needs its witnesses before the judges
            fc_judge.entries_of({}, self.out, 'D4')
        self.assertIn('run judge.py run-all first', str(unjudged.exception))
        after = decide.load(self.output, [row])[SLOT]
        self.assertEqual(after['trees']['stop-1'], dict(
            tree=ATTEMPT, owner_status='EXITED_0', scope=json.loads((self.out / 'checks.json').read_text())[
                'scope_violations'], scope_error=json.loads(self.verdict.read_text())['scope_error']))
        self.assertEqual(after['attempts'], charged)  # charged once, as before


if __name__ == '__main__':
    unittest.main()

"""Amendment 7's host step on a fixture archive shaped like c072-D4-claude-B-r7.stop-1: two accepted direct receipts
with the pinned names whose commits have one Git tree, and its locator STOP verdict. The pins are this fixture's: the
verdict's digest, the folder's, and what stop_evidence's ordinary path (locate.locate, then check.scope) writes on a
copy of the folder. The real driver, run_cell, locate and check run, and nothing else is faked. Each refusal leaves the
runtime root as it was. The step takes the graded tree and scope result once, from one selection, and only as
rehearsed; the verdict keeps its bytes (the driver's receipt); and the readers of steps 19-28 then find the attempt as
they find other archived attempts."""
import errno
import fcntl
import importlib.util
import io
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
driver, runner, decide = amendment7.driver, amendment7.cell, amendment7.decide
harm_check = load('harm_check', HERE / 'harm_check.py')
fc_judge = load('fc_judge', HERE / 'fc_judge.py')
SLOT, ATTEMPT = driver.AMENDED_LOCATOR_SLOT, amendment7.ATTEMPT
OLDER, NEWER = '6cac994e034d2ce19382526a', '47a22de29709c24a9b7088f1'
LIVE_PIN, LIVE_SCOPE = driver.AMENDED_LOCATOR_STOP, decide.AMENDED_SCOPE  # before any fixture pin
MEASURED = [row[0] for row in driver.rows([str(HERE / 'cells.tsv')])]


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
        for name in MEASURED:
            self.final(name, 'COMPLETE')
        self.out = self.archive(('two\n', 'two\n'))
        self.verdict = self.output / f'verdict-{ATTEMPT}.json'
        self.stop()
        self.pin()

    def patch(self, target, attribute, value):
        patch = mock.patch.object(target, attribute, value)
        patch.start()
        self.addCleanup(patch.stop)

    def final(self, name, status):
        """A measured slot's verdict: only its status is read."""
        (self.output / f'verdict-{name}.json').write_text(json.dumps(dict(status=status)))

    def archive(self, texts, names=(OLDER, NEWER)):
        """The archived attempt: an allocation, one delivery per text on its own branch (the text in an allowed file,
        and a file outside the allowed paths) with an accepted direct receipt under the given name (the first the
        oldest), and the baseline the locator and the scope check read."""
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
            (work / 'notes.txt').write_text('outside the allowed paths\n')
            git(work, 'add', '-A')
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
        """The archived locator STOP as finish() wrote it, and the driver's pin set to its digest."""
        reason = (f'locator: more than one accepted receipt: cell/work/.git/devlyn-completion/{OLDER}/receipt.json, '
                  f'cell/work/.git/devlyn-completion/{NEWER}/receipt.json')
        record = dict(cell=SLOT, task='D4', arm='B', config='claude', owner_status='EXITED_0', owner_seconds=900.0,
                      teardown='CLEAN', owner_ran=True, status='STOP', reason=reason, scope_violations=None,
                      scope_error=reason.removeprefix('locator: ')) | fields
        self.verdict.write_text(json.dumps(record, indent=2))
        self.patch(driver, 'AMENDED_LOCATOR_STOP', driver.digest(self.verdict))

    def pin(self):
        """The folder's pin, and what stop_evidence's ordinary path writes on a copy of it: the step's OUTPUTS and the
        checks.json digest decide.py takes, beside the verdict's."""
        with tempfile.TemporaryDirectory() as temp:
            reference = Path(temp) / ATTEMPT
            shutil.copytree(self.out, reference, symlinks=True)
            self.assertNotIn('scope_error', runner.stop_evidence(reference, {}))
            outputs = amendment7.outputs(reference)
        self.patch(amendment7, 'ARCHIVE', runner.tree_sha256(self.out))
        self.patch(amendment7, 'OUTPUTS', outputs)
        self.patch(decide, 'AMENDED_SCOPE', (ATTEMPT, driver.AMENDED_LOCATOR_STOP, outputs['checks.json']))

    def step(self, name=ATTEMPT):
        return amendment7.main(self.runtime, name)

    def refused(self, reason, name=ATTEMPT):
        before = snapshot_of(self.root)
        with self.assertRaises(amendment7.Refused) as refusal:
            self.step(name)
        self.assertIn(reason, str(refusal.exception))
        self.assertEqual(snapshot_of(self.root), before)

    def not_taken(self, reason):
        """Exit 2 with the reason printed. The graded tree, if any, is out of the graders' way (snapshot.partial), and a
        second run refuses on what is left."""
        with mock.patch('sys.stderr', new_callable=io.StringIO) as printed:
            self.assertEqual(self.step(), 2)
        self.assertIn(reason, printed.getvalue())
        self.assertFalse((self.out / 'snapshot').exists())
        left = [entry for entry in amendment7.EVIDENCE if os.path.lexists(self.out / entry)]
        self.refused('evidence already present: ' + ', '.join(left))
        return left

    def scope(self):
        """decide.py's scope result for the attempt."""
        return decide.load(self.output, [[SLOT, 'D4', 'B', 'claude', '7']])[SLOT]['trees']['stop-1']['scope']


class Step(Fixture):
    # ------------------------------------------------------------------------------------------------ success

    def test_takes_the_graded_tree_and_scope_once_and_keeps_the_verdict(self):
        pinned = self.verdict.read_bytes()
        self.assertEqual(self.step(), 0)
        self.assertEqual(amendment7.outputs(self.out), amendment7.OUTPUTS)  # as stop_evidence's ordinary path writes
        selection = json.loads((self.out / 'snapshot.json').read_text())
        self.assertEqual((selection['kind'], selection['receipt'], selection['duplicates']),
                         ('accepted', amendment7.SELECTED, [amendment7.DUPLICATE]))
        self.assertEqual((self.out / 'snapshot/src/click/utils.py').read_text(), 'two\n')
        changed, violations = runner.check.scope(self.out)
        self.assertEqual(json.loads((self.out / 'checks.json').read_text()),
                         dict(scope_violations=['notes.txt'], changed=['notes.txt', 'src/click/utils.py']))
        self.assertEqual((changed, violations), (['notes.txt', 'src/click/utils.py'], ['notes.txt']))
        self.assertFalse((self.out / 'snapshot.partial').exists())
        self.assertEqual(self.verdict.read_bytes(), pinned)  # the driver's receipt
        self.refused('evidence already present: snapshot, snapshot.json, checks.json')

    def test_selects_once_and_hands_the_selection_to_stop_evidence(self):
        select, read = runner.locate.select, []

        def counted(out, baseline):
            read.append(out)
            return select(out, baseline)
        with mock.patch.object(runner.locate, 'select', counted), \
                mock.patch.object(runner.locate, 'locate', side_effect=AssertionError('a second selection')):
            self.assertEqual(self.step(), 0)
        self.assertEqual(read, [self.out])

    def test_the_spent_redispatch_receipt_holds_after_the_step(self):
        """Amendment 6's mechanism: with the clearance recorded, the archive's digest still marks c072's one amended
        redispatch as spent, so a later STOP on the slot is not redispatched and no latch on it can be cleared."""
        (self.output / 'driver-status-claude.json').write_text(json.dumps(dict(cleared_latches=[dict(
            cell=SLOT, amendment=str(HERE / 'amendment-6.md'), verdict_sha256=driver.AMENDED_LOCATOR_STOP)])))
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

    # ---------------------------------------------------------------------------------- past the first write

    def test_a_scope_fault_stop_evidence_handles_is_not_taken(self):
        with mock.patch.object(runner.check, 'scope', side_effect=OSError('disk')):
            self.assertEqual(self.not_taken(': disk\n'), ['snapshot.json', 'snapshot.partial'])

    def test_a_fault_stop_evidence_raises_is_not_taken(self):
        with mock.patch.object(runner.check, 'scope', side_effect=KeyError('task')):  # not caught by stop_evidence
            self.assertEqual(self.not_taken("KeyError: 'task'"), ['snapshot.json', 'snapshot.partial'])

    def test_a_materialization_fault_is_not_taken(self):
        def failing(command, commit, dest):
            (dest / 'src').mkdir()
            raise runner.locate.LocatorError('git cat-file failed: EIO')
        with mock.patch.object(runner.locate, 'raw_tree', failing):
            self.assertEqual(self.not_taken('LocatorError: git cat-file failed: EIO'), ['snapshot.partial'])

    def test_a_scope_result_other_than_its_rehearsal_is_not_taken(self):
        """Review H1: a scan error that Path.rglob suppresses hides entries from check.scope, here the file outside the
        allowed paths, so its count drops to zero. The step exits 2 instead, and decide.py does not take that
        checks.json."""
        tree, baseline = runner.check.packet.tree, json.loads((self.out / 'baseline.json').read_text())['files']

        def hidden(work):
            return {name: entry for name, entry in tree(work).items() if name in baseline}
        with mock.patch.object(runner.check.packet, 'tree', hidden):
            self.assertEqual(self.not_taken('differs from its rehearsal: checks.json'),
                             ['snapshot.json', 'checks.json', 'snapshot.partial'])
        self.assertIsNone(self.scope())

    def test_a_graded_tree_other_than_its_rehearsal_is_not_taken(self):
        written = runner.locate.raw_tree

        def other(command, commit, dest):  # no error, another tree with the same changed path
            written(command, commit, dest)
            (dest / 'src/click/utils.py').write_text('other\n')
            return dest
        with mock.patch.object(runner.locate, 'raw_tree', other):
            self.not_taken('differs from its rehearsal: snapshot\n')

    def test_a_selection_written_other_than_its_rehearsal_is_not_taken(self):
        select = runner.locate.select

        def listed(out, baseline):  # the pinned receipt and duplicate, with another candidate list
            return dict(select(out, baseline), candidates=[])
        with mock.patch.object(runner.locate, 'select', listed):
            self.not_taken('differs from its rehearsal: snapshot.json\n')

    def test_a_tree_that_cannot_be_moved_aside_is_reported(self):
        written = runner.locate.raw_tree

        def other(command, commit, dest):
            written(command, commit, dest)
            (dest / 'extra').write_text('')
            return dest
        rename = Path.rename

        def failing(path, target):
            if path == self.out / 'snapshot':
                raise OSError(errno.EIO, 'Input/output error')
            return rename(path, target)
        with mock.patch.object(runner.locate, 'raw_tree', other), mock.patch.object(Path, 'rename', failing), \
                mock.patch('sys.stderr', new_callable=io.StringIO) as printed:
            self.assertEqual(self.step(), 2)
        self.assertIn('; snapshot not moved aside: [Errno 5] Input/output error', printed.getvalue())
        self.refused('evidence already present: snapshot, snapshot.json, checks.json')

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

    def test_refuses_when_presence_cannot_be_read(self):
        """Review H1: an lstat error other than FileNotFoundError is no absence."""
        lstat = Path.lstat

        def failing(path, *args, **kwargs):
            if path == self.out / 'checks.json':
                raise OSError(errno.EIO, 'Input/output error')
            return lstat(path, *args, **kwargs)
        with mock.patch.object(Path, 'lstat', failing):
            self.refused('OSError: [Errno 5] Input/output error')

    def test_refuses_a_folder_not_as_the_stop_left_it(self):
        """Review H1: the receipts, the baseline and everything else the step reads are the bytes the run left."""
        baseline = self.out / 'baseline.json'
        text, mode = baseline.read_text(), baseline.stat().st_mode
        baseline.write_text(text.replace('"D4"', '"D3"'))
        self.refused('the folder is not as the STOP left it')
        baseline.write_text(text)
        baseline.chmod(0o600)
        self.refused('the folder is not as the STOP left it')
        baseline.chmod(mode)
        (self.out / 'tmp').mkdir()
        self.refused('the folder is not as the STOP left it')
        (self.out / 'tmp').rmdir()
        self.assertEqual(runner.tree_sha256(self.out), amendment7.ARCHIVE)
        self.out = self.archive(('three\n', 'three\n'))  # the same receipt paths, bound to another tree
        self.refused('the folder is not as the STOP left it')
        shutil.rmtree(self.out)
        self.refused('is not a preserved directory')
        (self.output / ATTEMPT).symlink_to(self.root)
        self.refused('is not a preserved directory')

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
                self.patch(amendment7, 'ARCHIVE', runner.tree_sha256(self.out))  # the selection check refuses
                self.refused(reason)

    def test_refuses_while_a_lane_runs(self):
        runtime = self.root / 'runtime-codex.json'
        runtime.write_text(json.dumps(dict(output=str(self.output), lane='codex', renewal_lock=str(self.root / 'r'),
                                           caps=dict(seven_day=95, five_hour=95))))
        lane = driver.Driver(runtime, [])  # the real lane's lock
        try:
            self.refused('lane codex is running')
        finally:
            lane.lock.close()
        for name in ('smoke', 'claude'):
            with self.subTest(lane=name), open(self.output / f'driver-{name}.lock', 'rb') as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.refused(f'lane {name} is running')

    def test_refuses_a_lane_without_its_lock_file(self):
        for lane in amendment7.LANES:
            with self.subTest(lane=lane):
                lock = self.output / f'driver-{lane}.lock'
                lock.unlink()
                self.refused(f'lane {lane} has no lock file')  # and none is created
                lock.touch()

    def test_refuses_until_every_measured_slot_is_final(self):
        """Review H1: a lane's `complete` event counts the rows it was given, so the verdicts decide. Each lane's
        status file says complete here, and every slot but one is final."""
        for lane in ('claude', 'codex'):
            (self.output / f'driver-status-{lane}.json').write_text(json.dumps(dict(
                current=dict(event='complete', cells=80))))
        for name in (SLOT, MEASURED[-1]):
            path = self.output / f'verdict-{name}.json'
            for text, reason in ((json.dumps(dict(status='STOP')), f'{name} has no final verdict'),
                                 ('{}', f'{name} has no final verdict'), ('{', 'JSONDecodeError'),
                                 (None, 'FileNotFoundError')):
                with self.subTest(name=name, text=text):
                    path.unlink() if text is None else path.write_text(text)
                    self.refused(reason)
            self.final(name, 'PRODUCT_INCOMPLETE')
        self.assertEqual(self.step(), 0)


class Readers(Fixture):
    """Steps 19-28's readers find the attempt the way they find other archived attempts: judge.py and fc_judge.py by
    its graded tree, harm_check.py by its folder, decide.py by its scope result."""

    def judge(self):
        with mock.patch.dict(os.environ, {'NX01_0267_RUNTIME': str(self.runtime)}):
            return load('judge', HERE / 'results/operator/judge.py')

    def test_the_live_pins_agree(self):
        self.assertEqual(LIVE_SCOPE[:2], ('c072-D4-claude-B-r7.stop-1', LIVE_PIN))
        self.assertEqual(LIVE_SCOPE[0], ATTEMPT)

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
        (self.out / 'checks.json').write_text((self.out / 'checks.json').read_text() + '\n')
        self.assertIsNone(self.scope())  # decide.py takes only the pinned bytes


if __name__ == '__main__':
    unittest.main()

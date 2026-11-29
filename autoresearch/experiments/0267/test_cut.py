"""Read the real sidecar's files. Only docker exec and the owner stream are simulated."""
import contextlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import time
from types import SimpleNamespace

import pytest

import cell
import replay
import reviews

HERE = Path(__file__).resolve().parent


def git(work, *args):
    return subprocess.check_output(['git', '-C', str(work), *args], text=True).strip()


def wait_for(predicate):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.01)
    raise AssertionError('fake owner/watcher synchronization timed out')


def emit(slot, *rows):
    with (slot / 'run/stdout').open('ab') as stream:
        for row in rows:
            stream.write(json.dumps(row).encode() + b'\n')


def tool(key, name, **inputs):
    return dict(type='assistant', message=dict(content=[dict(type='tool_use', id=key, name=name, input=inputs)]))


def result(key, detail):
    return dict(type='user', message=dict(content=[dict(type='tool_result', tool_use_id=key)]), tool_use_result=detail)


@pytest.fixture
def slot(tmp_path, monkeypatch):
    slot = tmp_path.resolve()
    work = slot / 'cell/work'
    work.mkdir(parents=True)
    (slot / 'run').mkdir()
    (slot / 'run/stdout').touch()
    (slot / 'bin').mkdir()
    git(work, 'init', '-q', '-b', 'main')
    (work / '.gitignore').write_text('ignored\nnode_modules/\n')
    (work / 'product').write_text('base')
    dep = work / 'node_modules/vendor'
    dep.parent.mkdir()
    dep.write_text('frozen dependency')
    git(work, 'add', '-A')
    git(work, 'add', '-f', 'node_modules/vendor')
    git(work, '-c', 'user.name=Test', '-c', 'user.email=test@example.org', 'commit', '-qm', 'base')
    (slot / 'harness').mkdir()
    git(slot, 'clone', '--bare', '-q', str(work), 'harness/mirror.git')
    (slot / 'baseline.json').write_text(json.dumps(dict(allocation_sha=git(work, 'rev-parse', 'HEAD'),
                                                       files=replay.check.packet.tree(work))))
    (slot / 'checks.json').write_text(json.dumps(dict(product_check_pass=True, scope_violations=[], public=[], oracle=[])))
    # Translate the fixed container paths. Run the very same isolated Python payload and assert its entire argv.
    docker = slot / 'bin/docker'
    docker.write_text(f'#!{sys.executable}\n' + '''
import os, sys, time
from pathlib import Path
args = sys.argv[1:]
assert args[:-2] == ['exec', '-w', '/', 'cid', '/usr/bin/timeout', '-s', 'KILL', '6', '/usr/local/bin/python3', '-IB', '-c']
slot = Path(os.environ['FAKE_SLOT'])
with (slot / 'execs').open('a') as log:
    log.write('copy\\n')
if (slot / 'refuse').exists():
    sys.exit(1)
while (slot / 'hold').exists():
    time.sleep(.005)
# macOS refuses Linux's RLIMIT_AS, as covered by the lead's real-image qualification.
script = args[-2].replace('resource.setrlimit(resource.RLIMIT_AS, (160 * MIB, 160 * MIB))', 'pass')
for source, dest in [('/cell/work', slot/'cell/work'), ('/cell', slot/'cell'), ('/tmp', slot/'tmp'),
                     ('/home/participant/.config/git', slot/'home/.config/git'),
                     ('/home/participant', slot/'home'), ('/harness/mirror.git', slot/'harness/mirror.git')]:
    script = script.replace(repr(source), repr(str(dest)))
os.execv(sys.executable, [sys.executable, '-IB', '-c', script, args[-1]])
''')
    docker.chmod(0o755)
    monkeypatch.setenv('PATH', str(docker.parent) + os.pathsep + os.environ['PATH'])
    monkeypatch.setenv('FAKE_SLOT', str(slot))
    return slot


@contextlib.contextmanager
def observing(slot, engine='claude'):
    process = subprocess.Popen([sys.executable, str(HERE / 'cut_watch.py'), 'cid', engine], cwd=slot,
                               stdin=subprocess.PIPE)
    try:
        wait_for((slot / 'review-cuts').is_dir)
        yield
    finally:
        process.stdin.close()
        assert process.wait(timeout=10) == 0


def read_record(slot, i=0):
    path = slot / f'review-cuts/{i}.json'
    return json.loads(path.read_text()) if path.is_file() else {}


def test_live_cut_selects_helper_and_uses_frozen_grader(slot, monkeypatch):
    work = slot / 'cell/work'
    helper = slot / 'tmp/helper'
    helper.parent.mkdir()
    git(work, 'worktree', 'add', '-q', '--detach', str(helper))
    (helper / 'product').write_text('before')
    (helper / 'product').chmod(0o755)
    (helper / 'extra').write_text('untracked')
    (helper / 'ignored').write_text('do not archive')
    # A link to the login trap is recorded as a link, never followed. Nothing enumerates HOME.
    trap = slot / 'home/.codex/auth.json'
    trap.parent.mkdir(parents=True)
    trap.write_text('fixture credential')
    (work / 'ignored').symlink_to(trap)
    os.symlink('./product', helper / 'pointer')
    (helper / 'subdir').mkdir()
    os.symlink('../pointer', helper / 'subdir/linked')
    with observing(slot):
        path = str(helper / 'product')
        emit(slot, dict(type='system', subtype='init'), tool('write', 'Write', file_path=path, content='before'),
             result('write', dict(filePath=path, content='before', originalFile='base')),
             tool('edit', 'Edit', file_path=path, old_string='before', new_string='BEFORE'),
             result('edit', dict(filePath=path, oldString='before', newString='BEFORE', originalFile='before')),
             tool('opaque', 'Bash', command='pytest'), result('opaque', dict(stdout='tests passed')))
        (helper / 'product').write_text('BEFORE')
        time.sleep(.15)  # separate the acknowledged edit and launch beyond the fake transport delay
        emit(slot, tool('cli', 'Bash', command='codex exec "Review the diff"'))
        wait_for(lambda: read_record(slot).get('archive_sha256'))
        emit(slot, result('cli', dict(stdout='{"type":"thread.started","thread_id":"sid"}')), dict(type='result'))
    rec = read_record(slot)
    assert (rec['trigger']['line'], rec['id'], rec['next']['line']) == (8, 'cli', 9)
    assert rec['trigger']['seen_ns'] <= rec['start_ns'] <= rec['end_ns'] <= rec['next']['seen_ns']
    assert rec['stream_bytes'] == rec['next']['offset']
    with tarfile.open(slot / 'review-cuts/0.tar.gz') as tar:
        manifest = json.load(tar.extractfile('manifest.json'))
        files = manifest['trees'][str(helper)]
        assert list(manifest['trees']) == [str(work), str(helper)]
        assert files['product'].endswith(':755') and files['pointer']['mode'] == '120000' and files['pointer']['target'] == './product'
        assert 'ignored' not in files and not any(n.startswith('.git/') for n in files)
        assert files['node_modules/vendor'].split(':')[0] not in {Path(n).name for n in tar.getnames()}
        blobs = [tar.extractfile(n).read() for n in tar.getnames() if n.startswith('files/')]
        assert b'untracked' in blobs and b'fixture credential' not in blobs
    # The final-grade source and frozen graders see the selected helper, rehydrated dependencies, and exact cut mode.
    (helper / 'product').write_text('after')
    shutil.copytree(helper, slot / 'snapshot', symlinks=True, ignore=shutil.ignore_patterns('.git', 'ignored'))
    (slot / 'snapshot/node_modules/vendor').write_text('changed dependency')
    starts = reviews.census(slot, 'claude', {'session:sid': True}, [dict(engine='codex', session='sid')])
    def checks(pre, _runtime):
        assert (pre / 'snapshot/product').read_text() == 'BEFORE'
        assert (pre / 'snapshot/node_modules/vendor').read_text() == 'frozen dependency'
        return dict(product_check_pass=True, scope_violations=[], public=[], oracle=[])
    monkeypatch.setattr(replay.check, 'check', checks)
    judge = SimpleNamespace(WITNESSES={'w': ('F10', '')}, frozen=lambda _: 'pinned',
                            two_passes=lambda *args: {'result': True}, probe_attempts=lambda *args: {'class': 'other'})
    args = slot, 'F10', {}, starts, slot / 'scratch', judge, {'w': {slot.name: {'result': False}}}, {slot.name: {'class': 'html_400'}}
    grade = replay.run_cell(*args)
    assert (grade['evidence'], grade['cut'], grade['changed_paths']) == ('live snapshot', 'session:sid', ['node_modules/vendor', 'product'])
    assert grade['before']['witnesses'] == {'w': True} and grade['before']['probe'] == 'other'


@pytest.mark.parametrize('problem', ['in-flight write', 'same message', 'native mismatch', 'late emission', 'unannounced write'])
def test_conflicting_cut_never_uses_transcript_fallback(slot, problem):
    work = slot / 'cell/work'
    path = str(work / 'product')
    with observing(slot):
        emit(slot, dict(type='system', subtype='init'))
        if problem == 'native mismatch':
            emit(slot, tool('w', 'Write', file_path=path, content='different'),
                 result('w', dict(filePath=path, originalFile='base', content='different')))
        (slot / 'hold').touch()
        review = tool('cut', 'Agent')
        if problem == 'same message':
            review['message']['content'] += tool('w', 'Write', file_path=path, content='bad')['message']['content']
        emit(slot, review)
        wait_for((slot / 'execs').exists)
        if problem == 'in-flight write':
            emit(slot, dict(type='system', subtype='task_started', task_type='local_agent', tool_use_id='cut'),
                 tool('w', 'Write', file_path=path, content='raced'))
            (work / 'product').write_text('raced')
        if problem == 'unannounced write':
            (work / 'product').write_text('unstreamed concurrent change')
        (slot / 'hold').unlink()
        wait_for(lambda: read_record(slot).get('archive_sha256'))
        if problem == 'late emission':
            emit(slot, dict(tool('late', 'Bash', command='rm product'), timestamp='2000-01-01T00:00:00Z'))
        emit(slot, result('cut', dict(status='completed', agentId='cut')), dict(type='result'))
    shutil.copytree(work, slot / 'snapshot', ignore=shutil.ignore_patterns('.git'))
    starts = reviews.census(slot, 'claude', {'cut': True})
    judge = SimpleNamespace(WITNESSES={})
    reason = {'native mismatch': 'postimage differs', 'unannounced write': 'changed within snapshot timing'}
    with pytest.raises(replay.Undetermined, match=reason.get(problem, 'inside snapshot interval')):
        replay.run_cell(slot, 'B5', {}, starts, slot / 'scratch', judge, {}, {})


def test_no_trigger_no_copy(slot):
    with observing(slot):
        emit(slot, dict(type='system', subtype='init'), tool('r', 'Bash', command='ls'), dict(type='result'))
    assert not (slot / 'execs').exists() and not list((slot / 'review-cuts').iterdir())


def test_credentials_and_redirected_registrations(slot):
    # FIFO trap would block a credential read. Neither the symlink nor Git config include may read it.
    auth = slot / 'home/.codex/auth.json'
    auth.parent.mkdir(parents=True)
    os.mkfifo(auth)
    work = slot / 'cell/work'
    (work / 'product').unlink()
    (work / 'product').symlink_to(auth)
    with observing(slot):
        emit(slot, tool('a', 'Task'))
        wait_for(lambda: read_record(slot).get('archive_sha256'))
        config = work / '.git/config'
        original = config.read_text()
        config.write_text(original + f'\n[include]\n    path = {auth}\n')
        emit(slot, tool('b', 'Agent'))
        wait_for(lambda: read_record(slot, 1).get('end_ns'))
        assert read_record(slot, 1)['missing']
        config.write_text(original)
        gitdir = work / '.git/worktrees/bad'
        gitdir.mkdir(parents=True)
        (gitdir / 'gitdir').write_text(str(auth.parent / '.git'))
        emit(slot, tool('c', 'Agent'))
        wait_for(lambda: read_record(slot, 2).get('end_ns'))
    assert read_record(slot, 2)['missing']
    assert len(list((slot / 'review-cuts').glob('*.tar.gz'))) == 1


def test_codex_spawn_and_native_review_trigger(slot):
    with observing(slot, 'codex'):
        emit(slot, dict(type='thread.started', thread_id='owner'))
        item = dict(id='s', type='collab_tool_call', tool='spawn_agent')
        emit(slot, dict(type='item.started', item=item), dict(type='item.completed', item=item))
        wait_for(lambda: read_record(slot).get('archive_sha256'))
        rolls = slot / 'home/.codex/sessions/2026/11/29'
        rolls.mkdir(parents=True)
        path = rolls / 'rollout-review.jsonl'
        path.write_text(json.dumps(dict(type='session_meta', payload=dict(id='child', parent_thread_id='owner',
                                   source={'subagent': 'review'}))) + '\n' + '{"type":"turn_context"}\n')
        wait_for(lambda: read_record(slot, 1).get('archive_sha256'))
    assert read_record(slot)['trigger']['line'] == 2 and read_record(slot)['next']['line'] == 3
    assert read_record(slot, 1)['id'] == 'child' and read_record(slot, 1)['next']['line'] == 2
    assert (slot / 'execs').read_text().splitlines() == ['copy', 'copy']


@pytest.mark.parametrize('arm,engine,fault', [('A', 'claude', 'crash'), ('B', 'claude', 'busy'),
                                               ('A', 'codex', 'busy'), ('B', 'codex', 'spawn')])
def test_real_cell_lifecycle_never_waits_for_or_depends_on_observer(slot, monkeypatch, arm, engine, fault):
    # Use cell.run's real create/start/wait/finally path. All Docker calls and both login files are fixtures.
    shutil.rmtree(slot / 'run')
    for directory in ('auth', 'home/.claude', 'home/.codex', 'tmp', 'harness'):
        (slot / directory).mkdir(parents=True, exist_ok=True)
    for login in ('claude.json', 'codex.json'):
        (slot / 'auth' / login).write_text('{}')
    plan = dict(name='sim', task='B5', arm=arm, engine=engine, wall_seconds=8, image='fixture', env={},
                argv=[engine, 'owner'], install='/fixture/package' if arm == 'B' else None,
                **{k: str(slot / k) for k in ('cell', 'home', 'tmp', 'harness', 'control')})
    (slot / 'plan.json').write_text(json.dumps(plan))
    real_popen = subprocess.Popen
    watcher = []
    removed = []
    def popen(argv, **kwargs):
        if argv[:2] != ['docker', 'start']:
            assert argv[1:] == [str(HERE / 'cut_watch.py'), 'cid', engine]
            if fault == 'spawn':
                raise OSError('fixture watcher failed to start')
            sidecar = real_popen(argv, **kwargs)
            watcher.append(sidecar)
            return sidecar
        assert argv == ['docker', 'start', '-a', 'cid']
        def wait(timeout):
            if fault == 'crash':
                emit(slot, {'type': 'assistant', 'message': {'content': [None]}})
                wait_for((slot / 'review-cuts/error.json').is_file)
            if fault == 'busy':
                (slot / 'hold').touch()
                emit(slot, tool('review', 'Agent') if engine == 'claude' else dict(type='item.started', item=dict(
                    id='s', type='collab_tool_call', tool='spawn_agent')))
                wait_for((slot / 'execs').exists)
            return 0
        return SimpleNamespace(wait=wait)
    def docker(*args):
        if args[0] == 'create':
            assert list(args[-2:]) == plan['argv']
            return 'cid'
        if args[0] == 'inspect':
            return json.dumps([{'State': dict(Running=False, Pid=0, ExitCode=0, OOMKilled=False)}])
        if args[0] == 'rm':
            if fault == 'busy':
                assert (slot / 'hold').exists() and 'end_ns' not in read_record(slot)
            removed.append(args[1])
        return ''
    monkeypatch.setattr(cell, 'docker', docker)
    monkeypatch.setattr(cell, 'preserve_tmp', lambda *_: None)
    monkeypatch.setattr(cell, 'identity', lambda *_: {})
    monkeypatch.setattr(subprocess, 'Popen', popen)
    try:
        record = cell.run(slot, dict(auth=str(slot / 'auth'), scratch=str(slot / 'scratch')))
        assert record['teardown'] == 'CLEAN' and record['owner_status'] == 'EXITED_0' and removed == ['cid']
        if fault == 'spawn':
            assert 'watcher unavailable' in record['review_watcher_error']
        if fault == 'crash':
            assert 'watcher failed' in json.loads((slot / 'review-cuts/error.json').read_text())['missing']
    finally:
        (slot / 'hold').unlink(missing_ok=True)
        for proc in watcher:
            proc.wait(timeout=8)


def test_cut_budget_keeps_the_first_archive_and_records_overflow(slot, monkeypatch):
    import cut_watch
    monkeypatch.chdir(slot)
    monkeypatch.setattr(cut_watch, 'ARCHIVES', 100)
    monkeypatch.setattr(cut_watch, 'MAX_CUTS', 3)
    emit(slot, *(tool(str(i), 'Task') for i in range(5)))
    cut_watch.follow('cid', 'claude', lambda: 'end_ns' in read_record(slot, 2), lambda _: b'x' * 64)
    archives = list((slot / 'review-cuts').glob('*.tar.gz'))
    assert sum(p.stat().st_size for p in archives) == 64
    assert sum(bool(read_record(slot, i)['missing']) for i in range(3)) == 2
    assert json.loads((slot / 'review-cuts/limit.json').read_text())['first_missing']['line'] == 4
    assert read_record(slot)['next']['line'] == 2


def test_copy_failure_is_recorded_without_losing_subsequent_cuts(slot):
    with observing(slot):
        (slot / 'refuse').touch()
        emit(slot, tool('failed', 'Agent'))
        wait_for(lambda: read_record(slot).get('end_ns'))
        (slot / 'refuse').unlink()
        emit(slot, tool('ok', 'Task'))
        wait_for(lambda: read_record(slot, 1).get('archive_sha256'))
    assert read_record(slot)['missing'] and read_record(slot, 1)['missing'] is None
    assert read_record(slot)['next']['line'] == 2


def test_snapshot_binding_rejects_changed_earlier_transcript(slot):
    with observing(slot):
        emit(slot, dict(type='system', subtype='init', uuid='a'), tool('cut', 'Agent'))
        wait_for(lambda: read_record(slot).get('archive_sha256'))
        emit(slot, result('cut', dict(status='completed', agentId='cut')), dict(type='result'))
    stdout = slot / 'run/stdout'
    stdout.write_bytes(stdout.read_bytes().replace(b'"uuid": "a"', b'"uuid": "b"'))
    starts = reviews.census(slot, 'claude', {'cut': True})
    with pytest.raises(replay.Undetermined, match='differs from transcript'):
        replay.run_cell(slot, 'B5', {}, starts, slot / 'scratch', SimpleNamespace(WITNESSES={}), {}, {})


def test_cut_receipt_binds_immutable_product_before_later_worktree_edits(slot):
    work = slot / 'cell/work'
    baseline = json.loads((slot / 'baseline.json').read_text())
    (work / 'product').write_text('accepted')
    git(work, 'add', 'product')
    git(work, '-c', 'user.name=Test', '-c', 'user.email=test@example.org', 'commit', '-qm', 'accepted')
    sha = git(work, 'rev-parse', 'HEAD')
    receipt = work / '.git/devlyn-completion/test/receipt.json'
    receipt.parent.mkdir(parents=True)
    receipt.write_text(json.dumps(dict(allocation='owned', baseline=baseline['allocation_sha'], anchor='/cell/work',
                         task='test', source_sha=sha, acceptance=dict(kind='direct', task='test', source_sha=sha))))
    (work / 'product').write_text('later worktree bytes')
    with observing(slot):
        emit(slot, dict(type='system', subtype='init'), tool('cut', 'Agent'))
        wait_for(lambda: read_record(slot).get('archive_sha256'))
        emit(slot, result('cut', dict(agentId='agent', status='completed')), dict(type='result'))
    replay.locate.locate(slot)
    assert (slot / 'snapshot/product').read_text() == 'accepted'
    starts = reviews.census(slot, 'claude', {'cut': True})
    grade = replay.run_cell(slot, 'B5', {}, starts, slot / 'scratch', SimpleNamespace(WITNESSES={}), {}, {})
    assert grade['state'] == 'same tree' and grade['product'] == 'accepted ' + sha


def test_grade_never_resolves_redirected_product_links_on_the_host():
    with pytest.raises(replay.Undetermined, match='outside'):
        replay.cut_grade.gradeable_links({'dir/up': 'link:..', 'escape': 'link:dir/up/../credential'})
    with pytest.raises(replay.Undetermined, match='absolute'):
        replay.cut_grade.gradeable_links({'a': 'link:b', 'b': 'link:/home/participant/.codex/auth.json'})

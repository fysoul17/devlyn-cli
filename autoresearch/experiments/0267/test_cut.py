"""Read the real sidecar's files. The host copy is real and the owner stream is simulated."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from types import SimpleNamespace

import pytest

import cell
import cut_copy
import cut_watch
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
    (slot / 'home').mkdir()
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
    # An owner at its PID limit must never receive even one observer process.
    docker = slot / 'bin/docker'
    docker.write_text('#!/bin/sh\necho "$@" >> "$FAKE_SLOT/execs"\nexit 1\n')
    docker.chmod(0o755)
    monkeypatch.setenv('PATH', str(docker.parent) + os.pathsep + os.environ['PATH'])
    monkeypatch.setenv('FAKE_SLOT', str(slot))
    yield slot
    assert not (slot / 'execs').exists(), 'watcher invoked Docker'


@contextlib.contextmanager
def observing(slot, engine='claude'):
    process = subprocess.Popen([sys.executable, str(HERE / 'cut_watch.py'), engine], cwd=slot,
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


def test_live_cut_reads_bind_without_docker_and_grades_selected_helper(slot, monkeypatch):
    work = slot / 'cell/work'
    helper = slot / 'cell/helper'
    git(work, 'worktree', 'add', '-q', '--detach', str(helper))
    admin = work / '.git/worktrees/helper'
    (admin / 'gitdir').write_text('/cell/helper/.git\n')
    (helper / '.git').write_text('gitdir: /cell/work/.git/worktrees/helper\n')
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
        path = '/cell/helper/product'
        emit(slot, dict(type='system', subtype='init'), tool('write', 'Write', file_path=path, content='before'),
             result('write', dict(filePath=path, content='before', originalFile='base')),
             tool('edit', 'Edit', file_path=path, old_string='before', new_string='BEFORE'),
             result('edit', dict(filePath=path, oldString='before', newString='BEFORE', originalFile='before')),
             tool('opaque', 'Bash', command='pytest'), result('opaque', dict(stdout='tests passed')))
        (helper / 'product').write_text('BEFORE')
        time.sleep(.15)  # separate the acknowledged edit and launch beyond the fake transport delay
        emit(slot, tool('cut', 'Agent'))
        wait_for(lambda: read_record(slot).get('archive_sha256'))
        emit(slot, result('cut', dict(agentId='cut', status='completed')), dict(type='result'))
    rec = read_record(slot)
    assert (rec['trigger']['line'], rec['id'], rec['next']['line']) == (8, 'cut', 9)
    assert rec['trigger']['seen_ns'] <= rec['start_ns'] <= rec['end_ns'] <= rec['next']['seen_ns']
    assert rec['stream_bytes'] == rec['next']['offset']
    with tarfile.open(slot / 'review-cuts/0.tar.gz') as tar:
        manifest = json.load(tar.extractfile('manifest.json'))
        files = manifest['trees']['/cell/helper']
        assert list(manifest['trees']) == ['/cell/work', '/cell/helper']
        assert files['product'].endswith(':755') and files['pointer']['mode'] == '120000' and files['pointer']['target'] == './product'
        assert 'ignored' not in files and not any(n.startswith('.git/') for n in files)
        assert files['node_modules/vendor'].split(':')[0] not in {Path(n).name for n in tar.getnames()}
        blobs = [tar.extractfile(n).read() for n in tar.getnames() if n.startswith('files/')]
        assert b'untracked' in blobs and b'fixture credential' not in blobs
    # The final-grade source and frozen graders see the selected helper, rehydrated dependencies, and exact cut mode.
    (helper / 'product').write_text('after')
    shutil.copytree(helper, slot / 'snapshot', symlinks=True, ignore=shutil.ignore_patterns('.git', 'ignored'))
    (slot / 'snapshot/node_modules/vendor').write_text('changed dependency')
    starts = reviews.census(slot, 'claude', {'cut': True})
    def checks(pre, _runtime):
        assert (pre / 'snapshot/product').read_text() == 'BEFORE'
        assert (pre / 'snapshot/node_modules/vendor').read_text() == 'frozen dependency'
        return dict(product_check_pass=True, scope_violations=[], public=[], oracle=[])
    monkeypatch.setattr(replay.check, 'check', checks)
    judge = SimpleNamespace(WITNESSES={'w': ('F10', '')}, frozen=lambda _: 'pinned',
                            two_passes=lambda *args: {'result': True}, probe_attempts=lambda *args: {'class': 'other'})
    args = slot, 'F10', {}, starts, slot / 'scratch', judge, {'w': {slot.name: {'result': False}}}, {slot.name: {'class': 'html_400'}}
    grade = replay.run_cell(*args)
    assert (grade['evidence'], grade['cut'], grade['changed_paths']) == ('live snapshot', 'cut', ['node_modules/vendor', 'product'])
    assert grade['before']['witnesses'] == {'w': True} and grade['before']['probe'] == 'other'


@pytest.mark.parametrize('problem', ['in-flight write', 'same message', 'native mismatch', 'late emission', 'unannounced write'])
def test_conflicting_cut_never_uses_transcript_fallback(slot, problem):
    work = slot / 'cell/work'
    path = '/cell/work/product'
    with observing(slot):
        emit(slot, dict(type='system', subtype='init'))
        if problem == 'native mismatch':
            emit(slot, tool('w', 'Write', file_path=path, content='different'),
                 result('w', dict(filePath=path, originalFile='base', content='different')))
        review = tool('cut', 'Agent')
        if problem == 'same message':
            review['message']['content'] += tool('w', 'Write', file_path=path, content='bad')['message']['content']
        if problem == 'unannounced write':
            review['timestamp'] = '2000-01-01T00:00:00Z'
            (work / 'product').write_text('unstreamed concurrent change')
        following = []
        if problem == 'in-flight write':
            following = [dict(type='system', subtype='task_started', task_type='local_agent', tool_use_id='cut'),
                         tool('w', 'Write', file_path=path, content='raced')]
            (work / 'product').write_text('raced')
        emit(slot, review, *following)
        wait_for(lambda: read_record(slot).get('end_ns'))
        if problem == 'late emission':
            emit(slot, dict(tool('late', 'Bash', command='rm product'), timestamp='2000-01-01T00:00:00Z'))
        emit(slot, result('cut', dict(status='completed', agentId='cut')), dict(type='result'))
    shutil.copytree(work, slot / 'snapshot', ignore=shutil.ignore_patterns('.git'))
    starts = reviews.census(slot, 'claude', {'cut': True})
    judge = SimpleNamespace(WITNESSES={})
    reason = {'native mismatch': 'postimage differs', 'unannounced write': 'changed or missing'}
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
    assert read_record(slot)['host_passes'] == read_record(slot, 1)['host_passes'] == 2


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
    removed, killed = [], []
    def popen(argv, **kwargs):
        if argv[:2] != ['docker', 'start']:
            assert argv[1:] == [str(HERE / 'cut_watch.py'), engine]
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
                wait_for((slot / 'review-cuts').is_dir)
                os.kill(watcher[0].pid, signal.SIGSTOP)
                emit(slot, tool('review', 'Agent') if engine == 'claude' else dict(type='item.started', item=dict(
                    id='s', type='collab_tool_call', tool='spawn_agent')))
            return 0
        return SimpleNamespace(wait=wait)
    def docker(*args):
        if args[0] == 'create':
            assert list(args[-2:]) == plan['argv']
            return 'cid'
        if args[0] == 'inspect':
            return json.dumps([{'State': dict(Running=fault == 'busy' and not killed, Pid=0, ExitCode=0, OOMKilled=False)}])
        if args[0] == 'kill':
            killed.append(args[1])
        if args[0] == 'rm':
            if fault == 'busy':
                assert killed == ['cid'] and 'end_ns' not in read_record(slot)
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
        for proc in watcher:
            if fault == 'busy':
                os.kill(proc.pid, signal.SIGCONT)
            proc.wait(timeout=8)


def test_cut_budget_keeps_the_first_archive_and_records_overflow(slot, monkeypatch):
    monkeypatch.chdir(slot)
    monkeypatch.setattr(cut_watch, 'ARCHIVES', 100)
    monkeypatch.setattr(cut_watch, 'MAX_CUTS', 3)
    emit(slot, *(tool(str(i), 'Task') for i in range(5)))
    cut_watch.follow('claude', lambda: 'end_ns' in read_record(slot, 2), lambda _: b'x' * 64)
    archives = list((slot / 'review-cuts').glob('*.tar.gz'))
    assert sum(p.stat().st_size for p in archives) == 64
    assert sum(bool(read_record(slot, i)['missing']) for i in range(3)) == 2
    assert json.loads((slot / 'review-cuts/limit.json').read_text())['first_missing']['line'] == 4
    assert read_record(slot)['next']['line'] == 2


def test_copy_failure_is_recorded_without_losing_subsequent_cuts(slot):
    with observing(slot):
        exclude = slot / 'cell/work/.git/info/exclude'
        saved = exclude.read_bytes()
        exclude.unlink()
        emit(slot, tool('failed', 'Agent'))
        wait_for(lambda: read_record(slot).get('end_ns'))
        exclude.write_bytes(saved)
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


def grade_cut(slot, label='cut', inventory=()):
    starts = reviews.census(slot, 'claude', {label: True}, inventory)
    return replay.run_cell(slot, 'B5', {}, starts, slot / 'scratch', SimpleNamespace(WITNESSES={}), {}, {})


def test_unreachable_worktree_is_missing_even_with_a_host_tmp_copy(slot):
    work = slot / 'cell/work'
    saved = slot / 'tmp/helper'
    saved.parent.mkdir()
    git(work, 'worktree', 'add', '-q', '--detach', str(saved))
    (work / '.git/worktrees/helper/gitdir').write_text('/tmp/helper/.git\n')
    (saved / '.git').write_text('gitdir: /cell/work/.git/worktrees/helper\n')
    (saved / 'product').write_text('only changed product')
    assert replay.locate.locate(slot)['path'] == 'tmp/helper'
    with observing(slot):
        emit(slot, dict(type='system', subtype='init'), tool('cut', 'Task'))
        wait_for(lambda: read_record(slot).get('end_ns'))
        emit(slot, result('cut', dict(agentId='child')), dict(type='result'))
    assert read_record(slot)['missing'] and not (slot / 'review-cuts/0.tar.gz').exists()
    with pytest.raises(replay.Undetermined, match='unavailable'):
        grade_cut(slot)


def test_external_launch_at_100_deletion_at_105_seen_at_110(slot, monkeypatch):
    monkeypatch.chdir(slot)
    seconds = 10**9
    init = dict(type='system', subtype='init')
    launch = dict(tool('cli', 'Bash', command='codex exec review'), timestamp='1970-01-01T00:01:40Z')
    emit(slot, init, launch)
    victim = slot / 'cell/work/scope-violation'
    victim.touch()
    victim.unlink()
    # Give the watcher's two agreeing passes the post-deletion filesystem clock.
    real_stamp = cut_copy.stamp
    monkeypatch.setattr(cut_copy, 'stamp', lambda st: (*real_stamp(st)[:-1], 105 * seconds))
    data = cut_copy.capture(cut_watch.ARCHIVES, 110 * seconds)
    replay.locate.locate(slot)
    end = (slot / 'run/stdout').stat().st_size
    done = result('cli', dict(stdout='{"type":"thread.started","thread_id":"sid"}'))
    emit(slot, done, dict(type='result'))
    prefix = hashlib.sha256()
    refs = []
    offset = 0
    for i, (raw, event) in enumerate(zip((slot / 'run/stdout').read_bytes().splitlines(True), (init, launch, done)), 1):
        prefix.update(raw)
        refs.append(dict(cut_watch.stamp(event, raw, i, offset), seen_ns=(110 if i <= 2 else 113) * seconds,
                         prefix_sha256=prefix.hexdigest()))
        offset += len(raw)
    folder = slot / 'review-cuts'
    folder.mkdir()
    (folder / '0.tar.gz').write_bytes(data)
    rec = dict(source='stdout', id='cli', trigger=refs[1], next=refs[2], start_ns=111 * seconds, end_ns=112 * seconds,
               stream_bytes=end, stdout_bytes=end, host_passes=2, missing=None, archive_sha256=hashlib.sha256(data).hexdigest())
    cut_watch.write(folder / '0.json', rec)
    monkeypatch.setattr(replay, 'reconstruct', lambda *_: pytest.fail('replayed external reviewer'))
    for archived in (True, False):
        if not archived:
            (folder / '0.json').unlink()
        with pytest.raises(replay.Undetermined, match='external review'):
            grade_cut(slot, 'cli')
        with pytest.raises(replay.Undetermined, match='external review'):
            grade_cut(slot, 'session:sid', [dict(engine='codex', session='sid')])


@pytest.mark.parametrize('origin', ['owner', 'parent_tool_use_id', 'isSidechain', 'repeat'])
def test_even_inspection_tool_use_inside_sampled_bytes_refuses_cut(slot, monkeypatch, origin):
    monkeypatch.chdir(slot)
    first = tool('first', 'Read')
    later = first if origin == 'repeat' else tool('read', 'Read')
    if origin in ('parent_tool_use_id', 'isSidechain'):
        later[origin] = 'cut' if origin == 'parent_tool_use_id' else True
    emit(slot, dict(type='system', subtype='init'), first, result('first', {}), tool('cut', 'Agent'))
    tail = json.dumps(later).encode() + b'\n'
    stdout = slot / 'run/stdout'
    def copying(trigger_ns):
        data = cut_watch.copy(trigger_ns)
        with stdout.open('ab') as stream:
            stream.write(tail[:8])  # Only part of the child event is visible at copy end.
        return data
    def stopped():
        if not read_record(slot).get('archive_sha256'):
            return False
        with stdout.open('ab') as stream:
            stream.write(tail[8:])
        emit(slot, result('cut', dict(agentId='child')), dict(type='result'))
        return True
    cut_watch.follow('claude', stopped, copying)
    rec = read_record(slot)
    assert rec['stdout_bytes'] == rec['next']['offset'] + 8
    with pytest.raises(replay.Undetermined, match='tool use inside snapshot interval'):
        grade_cut(slot)


@pytest.mark.parametrize('finished', [False, True])
def test_background_bash_must_end_before_the_trigger(slot, finished):
    launch = tool('bash', 'Bash', command='sleep 30', run_in_background=True)
    notification = dict(type='system', subtype='task_notification', task_id='job', status='completed')
    replay.locate.locate(slot)
    with observing(slot):
        emit(slot, dict(type='system', subtype='init'), launch, result('bash', dict(backgroundTaskId='job')))
        if finished:
            emit(slot, notification)
        emit(slot, tool('cut', 'Task'))
        wait_for(lambda: read_record(slot).get('archive_sha256'))
        if not finished:
            emit(slot, notification)
        emit(slot, result('cut', dict(agentId='child')), dict(type='result'))
    if finished:
        assert grade_cut(slot)['state'] == 'same tree'
    else:
        with pytest.raises(replay.Undetermined, match='background tool'):
            grade_cut(slot)


@pytest.mark.parametrize('change', ['info/exclude', 'index', 'ignored .gitignore', 'empty directory', 'only file',
                                     'missing tracked file', 'same-length rewrite', 'vendored bytes'])
def test_two_full_passes_reject_changed_or_missing_evidence(slot, monkeypatch, change):
    monkeypatch.chdir(slot)
    work = slot / 'cell/work'
    empty = work / 'src/newmodule'
    empty.mkdir(parents=True)
    ignored = work / 'ignored/.gitignore'
    ignored.parent.mkdir()
    ignored.write_text('old\n')
    only = empty / 'only.py'
    if change == 'only file':
        only.touch()
    if change == 'info/exclude':
        (work / 'scope-violation').touch()
    if change == 'missing tracked file':
        (work / 'product').unlink()
    # Simulate a filesystem with identical ctimes so metadata alone cannot prove byte equality.
    real_stamp = cut_copy.stamp
    monkeypatch.setattr(cut_copy, 'stamp', lambda st: (*real_stamp(st)[:-1], 1))
    original = cut_copy.scan
    def scan(blobs):
        sample = original(blobs)
        if blobs is not None:
            if change == 'info/exclude':
                with (work / '.git/info/exclude').open('a') as f:
                    f.write('scope-violation\n')
            elif change == 'index':
                git(work, 'update-index', '--assume-unchanged', 'product')
            elif change == 'ignored .gitignore':
                ignored.write_text('new\n')
            elif change == 'empty directory':
                empty.rmdir()
            elif change == 'only file':
                only.unlink()
            elif change == 'same-length rewrite':
                (work / 'product').write_text('BASE')
            elif change == 'vendored bytes':
                (work / 'node_modules/vendor').write_text('FROZEN dependency')
        return sample
    monkeypatch.setattr(cut_copy, 'scan', scan)
    emit(slot, dict(type='system', subtype='init'), tool('cut', 'Task'))
    with (slot / 'run/stdout').open('rb') as stream:
        data, rec = cut_watch.take(time.time_ns(), stream.fileno(), stream.fileno(),
                                   lambda t: cut_copy.capture(cut_watch.ARCHIVES, t))
    assert not data and rec['raced'] and rec['host_passes'] == 0
    folder = slot / 'review-cuts'
    folder.mkdir()
    cut_watch.write(folder / '0.json', dict(rec, source='stdout', id='cut', trigger={'line': 2}))
    emit(slot, result('cut', dict(agentId='child')), dict(type='result'))
    with pytest.raises(replay.Undetermined, match='changed or missing'):
        grade_cut(slot)


def test_bash_rewrite_after_native_write_conservatively_abstains(slot):
    work = slot / 'cell/work'
    path = '/cell/work/product'
    (work / 'product').write_text('after')
    replay.locate.locate(slot)
    with observing(slot):
        emit(slot, dict(type='system', subtype='init'), tool('w', 'Write', file_path=path, content='before'),
             result('w', dict(filePath=path, content='before', originalFile='base')),
             tool('bash', 'Bash', command='printf after > product'), result('bash', {}), tool('cut', 'Task'))
        wait_for(lambda: read_record(slot).get('archive_sha256'))
        emit(slot, result('cut', dict(agentId='child')), dict(type='result'))
    with pytest.raises(replay.Undetermined, match='postimage differs'):
        grade_cut(slot)


@pytest.mark.parametrize('change', ['info/exclude', 'empty directory', 'removed global ignore'])
def test_two_agreeing_passes_still_reject_selection_changed_since_trigger(slot, monkeypatch, change):
    monkeypatch.chdir(slot)
    work = slot / 'cell/work'
    only = work / 'src/newmodule/only.py'
    only.parent.mkdir(parents=True)
    only.touch()
    (work / 'scope-violation').touch()
    _, _, initial = cut_copy.scan(None)
    trigger_ns = max(stamp[-1] for stamp, _ in initial.values()) + 1
    if change == 'removed global ignore':
        ignore = slot / 'home/.config/git/ignore'
        ignore.parent.mkdir(parents=True)
        ignore.write_text('scope-violation\n')
        assert 'scope-violation' not in replay.locate.tree_files(slot, work)
        trigger_ns = time.time_ns()
        ignore.unlink()
    elif change == 'info/exclude':
        with (work / '.git/info/exclude').open('a') as f:
            f.write('scope-violation\n')
    else:
        only.unlink()
    assert cut_copy.scan(None) == cut_copy.scan(None)
    with pytest.raises(cut_copy.Changed, match='trigger interval'):
        cut_copy.capture(cut_watch.ARCHIVES, trigger_ns)

"""Amendment 5's operator commands on fixture attempts. The real driver, run_cell and locate run; Docker, the owner, the
checks and the assessors are fakes, so no container, keychain, network or model is touched. D3: c037 recovered after
an interruption during checks gives the uninterrupted run's verdict. D4: c100 archived as a charged STOP from its
saved evidence, and the slot dispatched once more under the ordinary rules."""
import contextlib
import copy
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
from unittest import mock

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('test_amendment5_module', HERE / 'amendment5.py')
amendment5 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(amendment5)
driver, runner = amendment5.driver, amendment5.cell
decide_spec = importlib.util.spec_from_file_location('test_amendment5_decide', HERE / 'decide.py')
decide = importlib.util.module_from_spec(decide_spec)
decide_spec.loader.exec_module(decide)
CLAUDE, CODEX = amendment5.CLAUDE, amendment5.CODEX
VENUE = dict(account=['dispatch', 'org'], token_seconds_left=5000, codex_account='codexaccount')
ASSESSOR = dict(account=['assessor', 'org'], token_seconds_left=4000, codex_account='codexaccount')
CHECKS = dict(product_check_pass=True, oracle=[dict(id='row', status='PASS')], scope_violations=[], changed=['server/index.js'],
              adjudication_needed=False, public=[])
ASSESSMENTS = [dict(route=dict(engine='claude', model='m1'), complete=True, severe=0, exit_code=0),
               dict(route=dict(engine='codex', model='m2'), complete=True, severe=0, exit_code=0)]


def git(work, *args):
    subprocess.run(['git', '-C', str(work), *args], check=True, capture_output=True)


def runtime(root, lane):
    path = root / f'runtime-{lane}.json'
    path.write_text(json.dumps(dict(
        output=str(root / 'output'), lane=lane, auth=str(root / 'auth'), control=str(root / 'control'),
        image='sha256:fixture', models_cache=str(root / 'models'), scratch=str(root / 'scratch'),
        renewal_lock=str(root / 'renewal.lock'), check_lock=str(root / 'check.lock'),
        caps=dict(seven_day=95, five_hour=95))))
    return path


def common(root):
    """The runtime root's shared files: the instruction seal, control manifest, models cache and auth copy."""
    (root / 'output').mkdir()
    (root / 'scratch/credentials').mkdir(parents=True)
    (root / 'auth').mkdir()
    (root / 'auth/claude.json').write_text(json.dumps({'claudeAiOauth': {'expiresAt': 4e12, 'accessToken': 'fake'}}))
    (root / 'models').write_text('models')
    (root / 'control').mkdir()
    (root / 'control.manifest.json').write_text(json.dumps(dict(packages=dict(B=dict(sha256='package')), manifests={})))
    (root / 'instructions.seal.json').write_text(json.dumps(dict(forms=dict(claude={}, codex={}),
                                                                 qualification=dict(status='PASS'))))


def prepared(out, name, task, arm, config, engine):
    """A prepared attempt: an allocation repository, its baseline and the sealed cell files."""
    work = out / 'cell/work'
    (work / 'server').mkdir(parents=True)
    (work / 'server/index.js').write_text('module.exports = 1;\n')
    git(work, 'init', '-q')
    git(work, 'add', '-A')
    git(work, '-c', 'user.name=f', '-c', 'user.email=f@f', 'commit', '-q', '-m', 'allocation')
    allocation = subprocess.run(['git', '-C', str(work), 'rev-parse', 'HEAD'], check=True, capture_output=True,
                                text=True).stdout.strip()
    snapshot = out / 'allocation'
    runner.locate.copy_tree(out, work, snapshot)
    files = runner.locate.packet.tree(snapshot)
    shutil.rmtree(snapshot)
    (out / 'harness').mkdir()
    (out / 'harness/caller.json').write_text('{"requirements": []}')
    for folder in ('home/.claude', 'home/.codex', 'tmp', 'cell/trace'):
        (out / folder).mkdir(parents=True, exist_ok=True)
    (out / 'home/.claude/settings.json').write_text('{}')
    (out / 'home/.codex/config.toml').write_text('')
    (out / 'prompt.txt').write_text('the task')
    (out / 'baseline.json').write_text(json.dumps(dict(
        task=task, files=files, allocation_sha=allocation, caller_sha256=runner.digest(out / 'harness/caller.json'),
        tasks_sha256=runner.digest(runner.prepare.TASKS_PATH))))
    (out / 'plan.json').write_text(json.dumps(dict(name=name, task=task, arm=arm, config=config, engine=engine,
                                                   tmp=str(out / 'tmp'))))
    return out


# ---------------------------------------------------------------- D3: c037

def owner(out, _runtime):
    """cell.run as it returns after a clean teardown: the stream, the product edit, run/result.json and final.txt."""
    stream = [dict(type='system', subtype='init', session_id='s'), dict(type='result', result='Done.')]
    (out / 'run').mkdir()
    (out / 'run/stdout').write_text(''.join(json.dumps(e) + '\n' for e in stream))
    (out / 'run/stderr').write_text('')
    (out / 'cell/work/server/index.js').write_text('module.exports = 2;\n')
    record = dict(source_sha256='cell', owner_status='EXITED_0', seconds=812.5, teardown='CLEAN',
                  container=dict(oom_killed=False, exit_code=0), identity=dict(status='MATCH', violations=[]))
    (out / 'run/result.json').write_text(json.dumps(record, indent=2))
    (out / 'final.txt').write_text('Done.')
    return record


def usage_record(out):
    usage = dict(completeness='COMPLETE', input_tokens=120, output_tokens=7, gaps=[])
    (out / 'usage.json').write_text(json.dumps(usage, indent=2))
    return usage


def evaluated(out, _runtime):
    (out / 'checks-raw.json').write_text('{}')
    (out / 'checks.json').write_text(json.dumps(CHECKS, indent=2))
    return CHECKS


@contextlib.contextmanager
def edges(root, template, *, check=evaluated, assessed=ASSESSMENTS, assessor=(ASSESSOR, None)):
    """Fakes for what run_cell reaches outside the attempt; everything else (locate, quota, launch and memory rules,
    instruction routing, the verdict writer) is the real code."""
    def prepare(_runtime, name, *_args):
        shutil.copytree(template, root / 'output' / name, symlinks=True)
        return root / 'output' / name
    with mock.patch.object(runner, 'image_identity', return_value=True), \
            mock.patch.object(runner, 'preflight', return_value=(VENUE, None)), \
            mock.patch.object(runner.prepare, 'prepare', side_effect=prepare), \
            mock.patch.object(runner.subprocess, 'check_output', return_value='commit'), \
            mock.patch.object(runner.cell_run, 'run', side_effect=owner), \
            mock.patch.object(runner.usage, 'record', side_effect=usage_record), \
            mock.patch.object(runner, 'harness_unchanged', return_value=True), \
            mock.patch.object(runner.instructions, 'check', return_value=[]), \
            mock.patch.object(runner.check, 'check', side_effect=check) as checks, \
            mock.patch.object(runner, 'assessment_snapshot', return_value=assessor), \
            mock.patch.object(runner.assess, 'assess', return_value=assessed) as assessors:
        yield checks, assessors


def killed(out, _runtime):
    raise KeyboardInterrupt('lane killed during checks')


def c037_root(root, template, *, interrupted=True):
    """The c037 slot run by run_cell.run: interrupted during its checks (the measured case), or run through."""
    common(root)
    path = runtime(root, 'claude')
    with edges(root, template, check=killed if interrupted else evaluated):
        if interrupted:
            with pytest.raises(KeyboardInterrupt):
                runner.run(path, CLAUDE, 'F11', 'A', 'claude', expected_account=VENUE['account'])
        else:
            assert runner.run(path, CLAUDE, 'F11', 'A', 'claude', expected_account=VENUE['account']) == 0
    return path


@pytest.fixture
def template(tmp_path):
    return prepared(tmp_path / 'template' / CLAUDE, CLAUDE, 'F11', 'A', 'claude', 'claude')


@pytest.fixture
def uninterrupted(tmp_path, template):
    root = tmp_path / 'uninterrupted'
    root.mkdir()
    c037_root(root, template, interrupted=False)
    return json.loads((root / 'output' / f'verdict-{CLAUDE}.json').read_text())


@pytest.fixture
def interrupted(tmp_path, template, monkeypatch):
    """The interrupted attempt, its lane latched as a restart latches it and cleared with amendment-5.md, and the
    pins read from it."""
    root = tmp_path / 'interrupted'
    root.mkdir()
    path = c037_root(root, template)
    out = root / 'output' / CLAUDE
    assert {p.name for p in out.iterdir()} >= {'snapshot', 'snapshot.json', 'evidence.manifest.json', 'usage.json'}
    assert not (root / 'output' / f'verdict-{CLAUDE}.json').exists() and not (out / 'checks.json').exists()
    monkeypatch.setattr(amendment5, 'C037', dict(seal=runner.digest(out / 'seal.json'),
                                                manifest=runner.digest(out / 'evidence.manifest.json'),
                                                snapshot=runner.tree_sha256(out / 'snapshot'),
                                                harness=runner.tree_sha256(out / 'harness')))
    lane = driver.Driver(path, [])
    lane.latch(CLAUDE, 'an attempt without a verdict (the lane was interrupted in it)')
    lane.clear_latch(amendment5.AMENDMENT)
    lane.lock.close()
    return root, path, out


def ready(result=True):
    calls = []

    def fake(self, *args):
        calls.append(args)
        self.approved_codex = b'approved login' if result else None
        return result
    return mock.patch.object(driver.Driver, 'ready', fake), calls


def without_recovery(verdict):
    return {k: v for k, v in verdict.items() if k != 'operator_recovery'}


def test_c037_recovery_gives_the_uninterrupted_verdict(interrupted, uninterrupted, template):
    root, path, out = interrupted
    patch, calls = ready()
    with edges(root, template) as (checks, assessors), patch, \
            mock.patch.object(runner, 'assessment_snapshot', return_value=(ASSESSOR, None)) as snapshot:
        assert amendment5.recover_c037(path) == 0
    verdict = json.loads((root / 'output' / f'verdict-{CLAUDE}.json').read_text())
    assert without_recovery(verdict) == uninterrupted
    assert verdict['status'] == 'COMPLETE' and verdict['owner_seconds'] == 812.5
    recovery = verdict['operator_recovery']
    assert (recovery['amendment'], recovery['amendment_sha256']) == (
        'amendment-5.md', runner.digest(amendment5.AMENDMENT))
    assert 'amendment' not in verdict
    assert calls == [(1500,)]
    checks.assert_called_once()
    assessors.assert_called_once()
    assert snapshot.call_args.args[1] == b'approved login'
    assert [e['event'] for e in json.loads('[' + ','.join(
        (root / 'output/driver-claude.log').read_text().splitlines()) + ']')][-1] == 'amendment5_recovered'
    # The restarted lane skips the finished slot.
    lane = driver.Driver(path, [[CLAUDE, 'F11', 'A', 'claude', '1']])
    with mock.patch.object(runner, 'run', side_effect=AssertionError('owner redispatched')):
        lane.run()
    lane.lock.close()


def test_c037_assessor_hold_is_finished_by_the_lanes_regrade(interrupted, uninterrupted, template):
    root, path, out = interrupted
    patch, _ = ready()
    with edges(root, template, assessor=(None, 'token expires in 10s')), patch:
        assert amendment5.recover_c037(path) == 2
    held = json.loads((root / 'output' / f'verdict-{CLAUDE}.json').read_text())
    assert held['reason'] == 'assessment held: token expires in 10s'
    lane = driver.Driver(path, [[CLAUDE, 'F11', 'A', 'claude', '1']])
    with edges(root, template) as (checks, assessors), mock.patch.object(lane, 'ready', return_value=True), \
            mock.patch.object(runner, 'run', side_effect=AssertionError('owner redispatched')):
        lane.run()
    lane.lock.close()
    verdict = json.loads((root / 'output' / f'verdict-{CLAUDE}.json').read_text())
    checks.assert_not_called()  # the regrade reads the checks the recovery wrote
    assessors.assert_called_once()
    assert {k: v for k, v in without_recovery(verdict).items() if k != 'regraded'} == uninterrupted
    assert json.loads((root / 'output' / f'verdict-{CLAUDE}.stop-1.json').read_text()) == held


def tree(root):
    return runner.tree_sha256(root)


C037_REFUSALS = {'lock held': 'driver-claude.lock is held', 'verdict present': 'a verdict exists',
                 'codex lane': 'takes the claude lane runtime', 'no attempt folder': 'no attempt folder',
                 'not cleared': 'not cleared with amendment-5.md', 'seal changed': 'seal.json differs',
                 'prompt changed': 'prompt.txt differs from its seal', 'tasks changed': 'tasks.json differs',
                 'raw evidence changed': 'raw evidence differs from its manifest: run/stdout',
                 'final.txt changed': 'final.txt differs', 'snapshot changed': 'preserved snapshot differs',
                 'snapshot mode changed': 'preserved snapshot differs', 'checks started': 'checks-raw.json exists',
                 'harness changed': 'harness differs',
                 'image changed': 'image or control differs'}


@pytest.mark.parametrize('case', ['lock held', 'verdict present', 'codex lane', 'no attempt folder', 'not cleared',
                                  'seal changed', 'prompt changed', 'tasks changed', 'raw evidence changed',
                                  'final.txt changed', 'snapshot changed', 'snapshot mode changed', 'checks started',
                                  'image changed', 'harness changed', 'not ready'])
def test_c037_refusals_write_nothing(interrupted, template, monkeypatch, tmp_path, case):
    root, path, out = interrupted
    holder = None
    if case == 'lock held':
        holder = driver.Driver(path, [])
    elif case == 'verdict present':
        (root / 'output' / f'verdict-{CLAUDE}.json').write_text('{"status": "STOP"}')
    elif case == 'codex lane':
        path = runtime(root, 'codex')
    elif case == 'no attempt folder':
        out.rename(out.with_name('elsewhere'))
    elif case == 'not cleared':
        status = root / 'output/driver-status-claude.json'
        status.write_text(json.dumps(dict(json.loads(status.read_text()), cleared_latches=[])))
    elif case == 'seal changed':
        seal = json.loads((out / 'seal.json').read_text())
        (out / 'seal.json').write_text(json.dumps(dict(seal, venue=dict(VENUE, account=['other']))))
    elif case == 'prompt changed':
        (out / 'prompt.txt').write_text('another task')
    elif case == 'tasks changed':
        other = tmp_path / 'tasks.json'
        other.write_text(runner.prepare.TASKS_PATH.read_text() + '\n')
        monkeypatch.setattr(runner.prepare, 'TASKS_PATH', other)
    elif case == 'raw evidence changed':
        (out / 'run/stdout').write_text('')
    elif case == 'final.txt changed':
        (out / 'final.txt').write_text('Something else.')
    elif case == 'snapshot changed':
        (out / 'snapshot/server/index.js').write_text('module.exports = 3;\n')
    elif case == 'snapshot mode changed':
        (out / 'snapshot/server').chmod(0o700)
    elif case == 'checks started':
        (out / 'checks-raw.json').write_text('{}')
    elif case == 'harness changed':
        (out / 'harness/roles.json').write_text('{}')
    elif case == 'image changed':
        path.write_text(json.dumps(dict(json.loads(path.read_text()), image='sha256:other')))
    if not holder:
        driver.Driver(path, []).lock.close()  # the lane's lock file exists, as on the live root
    before = tree(root / 'output') if case != 'lock held' else None
    patch, calls = ready(case != 'not ready')
    with edges(root, template) as (checks, assessors), patch:
        if case == 'not ready':
            assert amendment5.recover_c037(path) == 3
        else:
            with pytest.raises(amendment5.Refused) as refused:
                amendment5.recover_c037(path)
            assert C037_REFUSALS[case] in str(refused.value)
    checks.assert_not_called()
    assessors.assert_not_called()
    assert calls == ([(1500,)] if case == 'not ready' else [])
    if holder:
        holder.lock.close()
    else:
        assert tree(root / 'output') == before
    assert case == 'verdict present' or not (root / 'output' / f'verdict-{CLAUDE}.json').exists()


def test_owner_returned_is_run_tail():
    """run() hands the owner's record to owner_returned with the ordinary seal; nothing after cell.run is its own."""
    import inspect
    source = inspect.getsource(runner.run)
    tail = source[source.index('owner = cell_run.run(out, runtime)'):]
    assert tail.rstrip().endswith('return owner_returned(out, runtime, verdict_path, record, owner, seal_after_teardown,\n'
                                  '                          codex_auth_bytes=codex_auth_bytes)')
    assert 'usage.record' not in source and 'finish(' not in source


# ---------------------------------------------------------------- D4: c100

CONTAINER = 'devlyn-0231-' + '8d' * 16
VOLUME = 'devlyn-0233-tmp-' + '48' * 16
STARTED, FINISHED = '2026-11-30T16:38:12.664151714Z', '2026-11-30T16:38:44.485981298Z'
USAGE = dict(completeness='PARTIAL', input_tokens=49923, output_tokens=368, gaps=['one call without usage'])


@pytest.fixture
def c100(tmp_path, monkeypatch):
    """c100 as the lead left it: started, its owner's evidence, an empty tmp, the saved volume copy with its checksum
    list and the saved inspect; container, volume and credential copy removed."""
    root = tmp_path
    common(root)
    out = prepared(root / 'output' / CODEX, CODEX, 'F10', 'B', 'codex', 'codex')
    (out / 'run').mkdir()
    argv = ['create', '--init', '--name', CONTAINER, '--label', 'devlyn.task=0233',
            '--mount', f'type=volume,src={VOLUME},dst=/tmp', 'sha256:fixture', 'devlyn']
    (out / 'run/started.json').write_text(json.dumps(dict(source_sha256='cell', tmp_volume=VOLUME, create_argv=argv,
                                                          started_at=1796056692.445055)))
    (out / 'run/stdout').write_text('{"type": "thread.started"}\n')
    (out / 'run/stderr').write_text('')
    sessions = out / 'home/.codex/sessions/2026/11/30'
    sessions.mkdir(parents=True)
    (sessions / 'rollout.jsonl').write_text('{"type": "session_meta"}\n')
    (out / 'cell/work/server/index.js').write_text('module.exports = 2;\n')  # the owner's edit before the kill
    (out / 'seal.json').write_text(json.dumps(dict(
        venue=VENUE, image='sha256:fixture',
        cell={n: runner.digest(out / n) for n in ('plan.json', 'prompt.txt', 'baseline.json')})))
    saved = root / 'interrupted-evidence'
    copy_dir = saved / f'{CODEX}-tmp'
    (copy_dir / 'node-compile-cache/v22').mkdir(parents=True)
    for name, text in (('node-compile-cache/v22/00bf0630', 'compiled a'), ('node-compile-cache/v22/ffa931aa', 'b')):
        (copy_dir / name).write_text(text)
    copy_dir.chmod(0o1777)
    (saved / f'{CODEX}-tmp.sha256').write_text(''.join(
        f'{runner.digest(p)}  ./{p.relative_to(copy_dir)}\n' for p in sorted(copy_dir.rglob('*')) if p.is_file()))
    inspect = [dict(Name='/' + CONTAINER, Mounts=[dict(Type='bind', Destination='/cell'),
                                                  dict(Type='volume', Name=VOLUME, Destination='/tmp')],
                    State=dict(Status='exited', Running=False, Pid=0, ExitCode=143, OOMKilled=False,
                               StartedAt=STARTED, FinishedAt=FINISHED))]
    (saved / 'c100-container-inspect.json').write_text(json.dumps(inspect, indent=2))
    pin(monkeypatch, root)
    docker = mock.Mock(return_value='')
    monkeypatch.setattr(amendment5, 'docker', docker)
    return root, runtime(root, 'codex'), out, docker


def pin(monkeypatch, root):
    out, saved = root / 'output' / CODEX, root / 'interrupted-evidence'
    monkeypatch.setattr(amendment5, 'C100', dict(seal=runner.digest(out / 'seal.json'),
                                                inspect=runner.digest(saved / 'c100-container-inspect.json'),
                                                checksums=runner.digest(saved / f'{CODEX}-tmp.sha256'),
                                                harness=runner.tree_sha256(out / 'harness')))


@contextlib.contextmanager
def meter():
    def record(out):
        (out / 'usage.json').write_text(json.dumps(USAGE, indent=2))
        return USAGE
    with mock.patch.object(runner.usage, 'record', side_effect=record) as recorded:
        yield recorded


def test_c100_is_archived_from_its_evidence_and_the_slot_runs_once_more(c100):
    root, path, out, docker = c100
    output = root / 'output'
    with meter():
        assert amendment5.archive_c100(path) == 0
    assert not (output / f'verdict-{CODEX}.json').exists() and not out.exists()
    archived = output / f'{CODEX}.stop-1'
    verdict = json.loads((output / f'verdict-{CODEX}.stop-1.json').read_text())
    assert (verdict['status'], verdict['reason']) == ('STOP', amendment5.REASON)
    assert not verdict['reason'].startswith(driver.ONCE)
    assert (verdict['owner_ran'], verdict['owner_status'], verdict['container']) == (
        True, 'EXITED_NONZERO', dict(oom_killed=False, exit_code=143))
    assert (verdict['owner_seconds'], verdict['oom_killed'], verdict['teardown']) == (None, False, 'CLEAN')
    assert verdict['container_interval'] == dict(started_at=STARTED, finished_at=FINISHED, seconds=31.82183)
    assert (verdict['usage'], verdict['input_tokens'], verdict['output_tokens']) == ('PARTIAL', 49923, 368)
    assert verdict['teardown_by']['container'] == CONTAINER and verdict['teardown_by']['volume'] == VOLUME
    assert verdict['operator_recovery']['amendment_sha256'] == runner.digest(amendment5.AMENDMENT)
    assert (verdict['claude_account_before'], verdict['codex_account']) == (VENUE['account'], VENUE['codex_account'])
    assert verdict['snapshot']['kind'] == 'anchor' and verdict['changed'] == ['server/index.js']
    assert verdict['scope_violations'] == [] and 'scope_error' not in verdict
    assert (archived / 'snapshot/server/index.js').read_text() == 'module.exports = 2;\n'
    assert json.loads((archived / 'checks.json').read_text()) == dict(scope_violations=[], changed=['server/index.js'])
    copy_dir = root / 'interrupted-evidence' / f'{CODEX}-tmp'
    assert runner.tree_sha256(archived / 'tmp') == runner.tree_sha256(copy_dir)
    manifest = json.loads((archived / 'evidence.manifest.json').read_text())
    assert runner.digest(archived / 'evidence.manifest.json') == verdict['evidence_manifest_sha256']
    assert {'tmp/node-compile-cache/v22/00bf0630', 'run/started.json'} <= set(manifest['files'])
    assert docker.call_args_list == [mock.call('ps', '-aq', '--no-trunc', '--filter', f'name=^/{CONTAINER}$'),
                                     mock.call('volume', 'ls', '-q', '--filter', f'name=^{VOLUME}$')]
    # decide.py charges the archive like any .stop-N: unknown seconds, a lower-bound usage, no final report.
    row = decide.load(output, [(CODEX, 'F10', 'B', 'codex', '5')])[CODEX]
    assert row['attempts'] == [dict(wall=None, input=49923, output=368, usage=False)]
    assert row['trees'] == {'stop-1': dict(tree=f'{CODEX}.stop-1', owner_status='EXITED_NONZERO', scope=[],
                                           scope_error=None)}
    assert row['archived'] == {'stop-1': amendment5.REASON} and row['gap'] == 'no verdict'
    sums = decide.prior.report(decide.prior.sums([dict(complete=False, attempts=row['attempts'])]))
    assert (sums['wall'], sums['wall_lower_bound'], sums['input_lower_bound']) == (None, 0.0, 49923)
    # The Codex lane dispatches the slot once more; a later B launch fault still has its one redispatch.
    seal = json.loads((root / 'instructions.seal.json').read_text())
    assert seal['qualification']['status'] == 'PASS'
    launches = [dict(status='STOP', reason='B launch fault: run-package-missing', teardown='CLEAN',
                     identity={'status': 'UNKNOWN'}, owner_status='EXITED_1', owner_ran=False),
                dict(status='COMPLETE', scope_violations=[], teardown='CLEAN', identity={'status': 'MATCH'},
                     owner_status='EXITED_0', owner_ran=True)]
    called = []

    def run(_runtime, name, *_args, **_kwargs):
        called.append(name)
        (output / name).mkdir()
        verdict = launches.pop(0)
        runner.write_verdict(output / f'verdict-{name}.json', dict(verdict, cell=name))
        return 2 if verdict['status'] == 'STOP' else 0
    lane = driver.Driver(path, [[CODEX, 'F10', 'B', 'codex', '5']])
    with mock.patch.object(lane, 'ready', return_value=True), mock.patch.object(runner, 'run', side_effect=run), \
            mock.patch.object(driver.time, 'sleep'):
        lane.run()
    lane.lock.close()
    assert called == [CODEX, CODEX]
    assert sorted(p.name for p in output.glob(f'verdict-{CODEX}*')) == [
        f'verdict-{CODEX}.json', f'verdict-{CODEX}.stop-1.json', f'verdict-{CODEX}.stop-2.json']
    assert json.loads((output / f'verdict-{CODEX}.stop-1.json').read_text()) == verdict


def test_c100_restore_resumes_after_a_completed_copy(c100):
    root, path, out, _ = c100
    shutil.copytree(root / 'interrupted-evidence' / f'{CODEX}-tmp', out / 'tmp', symlinks=True, dirs_exist_ok=True)
    with meter():
        assert amendment5.archive_c100(path) == 0
    assert (root / 'output' / f'verdict-{CODEX}.stop-1.json').is_file()


C100_REFUSALS = {'lock held': 'driver-codex.lock is held', 'claude lane': 'takes the codex lane runtime',
                 'verdict present': 'a verdict exists', 'archive present': 'an archived attempt exists',
                 'result present': 'its end unwritten', 'seal changed': 'seal.json differs',
                 'copy differs from its list': 'saved copy differs', 'list changed': 'tmp.sha256 differs',
                 'extra file in copy': 'saved copy differs',
                 'inspect names another container': 'another container or volume',
                 'inspect names another volume': 'another container or volume',
                 'owner still running': 'had not stopped', 'container remains': 'still exists',
                 'volume remains': 'still exists', 'credential copy remains': 'credential copy remains',
                 'partial restore': 'tmp holds neither',
                 'harness changed': 'harness differs'}


@pytest.mark.parametrize('case', ['lock held', 'claude lane', 'verdict present', 'archive present', 'result present',
                                  'seal changed', 'copy differs from its list', 'list changed', 'extra file in copy',
                                  'inspect names another container', 'inspect names another volume',
                                  'owner still running', 'container remains', 'volume remains', 'credential copy remains',
                                  'partial restore', 'harness changed'])
def test_c100_refusals_write_nothing(c100, monkeypatch, case):
    root, path, out, docker = c100
    output, saved = root / 'output', root / 'interrupted-evidence'
    holder = None
    inspect_path = saved / 'c100-container-inspect.json'
    inspect = json.loads(inspect_path.read_text())
    if case == 'lock held':
        holder = driver.Driver(path, [])
    elif case == 'claude lane':
        path = runtime(root, 'claude')
    elif case == 'verdict present':
        (output / f'verdict-{CODEX}.json').write_text('{"status": "STOP"}')
    elif case == 'archive present':
        (output / f'verdict-{CODEX}.stop-1.json').write_text('{"status": "STOP"}')
    elif case == 'result present':
        (out / 'run/result.json').write_text('{}')
    elif case == 'seal changed':
        (out / 'seal.json').write_text((out / 'seal.json').read_text() + ' ')
    elif case == 'copy differs from its list':
        (saved / f'{CODEX}-tmp/node-compile-cache/v22/ffa931aa').write_text('c')
    elif case == 'list changed':
        (saved / f'{CODEX}-tmp.sha256').write_text('')
    elif case == 'extra file in copy':
        (saved / f'{CODEX}-tmp/unlisted').write_text('x')
    elif case == 'inspect names another container':
        inspect[0]['Name'] = '/devlyn-0231-other'
    elif case == 'inspect names another volume':
        inspect[0]['Mounts'][1]['Name'] = 'devlyn-0233-tmp-other'
    elif case == 'owner still running':
        inspect[0]['State'].update(Running=True, Pid=42)
    elif case == 'container remains':
        docker.side_effect = lambda *args: 'abc' if args[0] == 'ps' else ''
    elif case == 'volume remains':
        docker.side_effect = lambda *args: VOLUME if args[0] == 'volume' else ''
    elif case == 'credential copy remains':
        (root / 'scratch/credentials' / CODEX).mkdir()
    elif case == 'partial restore':
        (out / 'tmp/node-compile-cache').mkdir()
    elif case == 'harness changed':
        (out / 'harness/roles.json').write_text('{}')
    if case.startswith(('inspect', 'owner')):
        inspect_path.write_text(json.dumps(inspect, indent=2))
    if case not in ('seal changed', 'list changed', 'harness changed'):
        pin(monkeypatch, root)  # the pin reads the changed file, so the check that follows it is the one tested
    if not holder:
        driver.Driver(path, []).lock.close()  # the lane's lock file exists, as on the live root
    before = tree(output)
    with meter() as recorded, pytest.raises(amendment5.Refused) as refused:
        amendment5.archive_c100(path)
    assert C100_REFUSALS[case] in str(refused.value)
    recorded.assert_not_called()
    if holder:
        holder.lock.close()
    assert tree(output) == before
    assert not list(output.glob(f'{CODEX}.stop-*'))

"""Offline controls for review starts, the first-review cut and the record-only COMPLETE bound."""
import json
import subprocess

import pytest

import decide
import replay
import replay_edit
import reviews


def stream(cell, rows):
    path = cell / 'run/stdout'
    path.parent.mkdir(exist_ok=True)
    path.write_text(''.join(json.dumps(r) + '\n' for r in rows))


def call(key, name='Agent', description='Independent code review', parent=None):
    return dict(type='assistant', parent_tool_use_id=parent, message=dict(content=[dict(
        type='tool_use', id=key, name=name, input=dict(description=description))]))


def result(key, error=False):
    return dict(type='user', message=dict(content=[dict(type='tool_result', tool_use_id=key, is_error=error)]),
                tool_use_result=None if error else dict(status='completed', agentId=key))


def test_claude_counts_launched_reviews_only(tmp_path):
    rows = [dict(type='system', subtype='init'), call('a'), call('a'), call('nested', parent='a'),
            result('nested'), result('a'), call('bad'), result('bad', True),
            call('other', name='Task', description='Implement a fix'), result('other'), dict(type='result')]
    stream(tmp_path, rows)
    partial = reviews.census(tmp_path, 'claude', {})
    assert partial['confirmed'] == 1 and partial['starts'] is None and partial['reviewed'] is True
    done = reviews.census(tmp_path, 'claude', {'other': False})
    assert done['starts'] == 1 and list(done['calls']) == ['a', 'other']
    assert done['calls']['a']['line'] == 2
    stream(tmp_path, rows[:1])
    assert reviews.census(tmp_path, 'claude', {})['reviewed'] is None


def test_codex_spawn_is_bound_to_owner_and_receiver(tmp_path):
    def item(sender, receivers, status='completed', tool='spawn_agent'):
        return dict(type='item.completed', item=dict(type='collab_tool_call', tool=tool, status=status,
                    sender_thread_id=sender, receiver_thread_ids=receivers, prompt='Review the diff'))
    stream(tmp_path, [dict(type='thread.started', thread_id='owner'), item('owner', ['a']), item('owner', ['a']),
                      item('a', ['b']), item('foreign', ['c']), item('owner', ['failed'], 'failed'),
                      item('owner', ['a'], tool='wait'), dict(type='turn.completed')])
    assert reviews.census(tmp_path, 'codex', {})['starts'] is None
    home = tmp_path / 'home/.codex/sessions'
    home.mkdir(parents=True)
    (home / 'owner.jsonl').write_text(json.dumps(dict(type='session_meta', payload=dict(id='owner', source='exec'))) + '\n')
    observed = reviews.census(tmp_path, 'codex', {})
    assert observed['starts'] == 2 and set(observed['calls']) == {'a', 'b'}
    session = home / 'child.jsonl'
    session.write_text(json.dumps(dict(type='session_meta', payload=dict(id='extra', source=dict(
        subagent=dict(thread_spawn=dict(parent_thread_id='owner')))))) + '\n')
    assert reviews.census(tmp_path, 'codex', {})['starts'] is None
    assert reviews.census(tmp_path, 'codex', {'extra': False})['starts'] == 2
    session.write_text(json.dumps(dict(type='session_meta', payload=dict(id='extra', parent_thread_id='owner',
                                  source={'subagent': 'review'}))) + '\n')
    assert reviews.census(tmp_path, 'codex', {})['starts'] == 3


def test_before_tree_saves_cut_and_validates_final(tmp_path, monkeypatch):
    # Only the container transport is fake. The real locator selects and copies a real Git tree at both cuts.
    cell, scratch = tmp_path / 'cell', tmp_path / 'scratch'
    cell.mkdir()
    scratch.mkdir()
    mirror = cell / 'harness/mirror.git'
    mirror.mkdir(parents=True)
    def git(work, *args):
        return subprocess.run(['git', '-C', str(work), *args], capture_output=True, text=True, check=True).stdout.strip()
    base = tmp_path / 'source'
    base.mkdir()
    git(base, 'init', '-q', '-b', 'main')
    (base / 'x').write_text('base')
    git(base, 'add', 'x')
    git(base, '-c', 'user.name=test', '-c', 'user.email=test@localhost', 'commit', '-qm', 'base')
    baseline = dict(allocation_sha=git(base, 'rev-parse', 'HEAD'), files=replay.check.packet.tree(base))
    (cell / 'baseline.json').write_text(json.dumps(baseline))
    (cell / 'snapshot').mkdir()
    (cell / 'snapshot/x').write_text('final')
    package = tmp_path / 'control/packages/B/package'
    package.mkdir(parents=True)
    (package / 'release.json').write_text('{"version":"4.3.36"}')
    work = scratch / 'cell/work'
    def transport(*args, **kwargs):
        if 'clone' in args:
            git(work.parent, 'clone', '-q', str(base), str(work))
        elif 'rev-parse' in args:
            return subprocess.CompletedProcess([], 0, git(work, 'rev-parse', 'HEAD'))
        elif '/q9/edit.py' in args:
            op, data, original = json.loads(kwargs['input'])
            replay_edit.edit(work / 'x', op, data, original)
        return subprocess.CompletedProcess([], 0, '')
    monkeypatch.setattr(replay, 'docker', transport)
    real_run = subprocess.run
    monkeypatch.setattr(subprocess, 'run', lambda argv, **kw: subprocess.CompletedProcess(argv, 0, '', '')
                        if argv[:3] == ['docker', 'rm', '-f'] else real_run(argv, **kw))
    rows = [call('first', 'Write'), result('first'), call('cut'), result('cut'), call('last', 'Write'), result('last')]
    for idx, text in [(0, 'before'), (4, 'final')]:
        rows[idx]['message']['content'][0]['input'] = {'file_path': '/cell/work/x', 'content': text}
    record = replay.reconstruct(cell, {'control': str(tmp_path / 'control'), 'image': 'fake'}, 'cut', scratch,
                                list(enumerate(rows, 1)))
    assert record['changed_paths'] == ['x'] and len(record['before_tree_sha256']) == 64
    assert (scratch / 'pre/snapshot/x').read_text() == 'before'
    (cell / 'snapshot/x').write_text('different')
    other = tmp_path / 'other'
    other.mkdir()
    work = other / 'cell/work'
    with pytest.raises(replay.Undetermined, match='differs from graded snapshot'):
        replay.reconstruct(cell, {'control': str(tmp_path / 'control'), 'image': 'fake'}, 'cut', other,
                           list(enumerate(rows, 1)))


def test_replay_file_preimage(tmp_path):
    path = tmp_path / 'src/x'
    replay_edit.edit(path, 'Write', {'content': 'x x'}, None)
    edit = dict(old_string='x', new_string='y', replace_all=True)
    with pytest.raises(ValueError, match='preimage'):
        replay_edit.edit(path, 'Edit', edit, 'wrong')
    replay_edit.edit(path, 'Edit', edit, 'x x')
    assert path.read_text() == 'y y'


def test_q9_uses_final_grader_on_changed_cut(tmp_path, monkeypatch):
    from types import SimpleNamespace
    cell, scratch = tmp_path / 'slot', tmp_path / 'scratch'
    cell.mkdir()
    (scratch / 'pre/snapshot').mkdir(parents=True)
    stream(cell, [dict(type='system', subtype='init'), call('cut'), result('cut'), dict(type='result')])
    starts = reviews.census(cell, 'claude', {})
    checks = dict(product_check_pass=True, scope_violations=[], public=[dict(exit_code=0)], oracle=[])
    (cell / 'checks.json').write_text(json.dumps(checks))
    (cell / 'baseline.json').write_text('{}')
    monkeypatch.setattr(replay, 'reconstruct', lambda *args: dict(changed_paths=['x'], before_tree_sha256='hash'))
    monkeypatch.setattr(replay.check, 'check', lambda *args: dict(checks, product_check_pass=False))
    judge = SimpleNamespace(WITNESSES={'w': ('F10', 'pin')}, frozen=lambda stem: 'pinned-' + stem,
                            two_passes=lambda w, *args: {'result': w == 'pinned-w'},
                            probe_attempts=lambda *args: {'class': 'html_400'})
    args = (cell, 'F10', {}, starts, scratch, judge, {'w': {'slot': {'result': False}}}, {'slot': {'class': 'json_error_400'}})
    r = replay.run_cell(*args)
    assert r['cut'] == 'cut' and r['before']['product'] is False and r['after']['product'] is True
    assert r['before']['witnesses'] == {'w': True} and r['after']['witnesses'] == {'w': False}
    assert (r['before']['probe'], r['after']['probe']) == ('html_400', 'json_error_400')
    starts['calls']['maybe'] = dict(line=1, review=None, started=True)
    with pytest.raises(replay.Undetermined, match='before the first'):
        replay.run_cell(*args)
    with pytest.raises(replay.Undetermined, match='final grading'):
        replay.run_cell(*args[:-1], {})


def test_q9_counts_mechanical_shifts_without_inventing_a_pre_assessment():
    rows = {f'c{i}': dict(final=True, complete=True, config='claude', arm='B', task='D4') for i in range(40)}
    rec = {name: dict(state='no review') for name in rows}
    witnesses = dict.fromkeys(decide.WITNESSES['D4'], False)
    before = dict(product=True, public=[True], scope=[], oracle={'D4.1-2': 'FAIL'}, witnesses=witnesses)
    after = dict(before, oracle={'D4.1-2': 'PASS'}, witnesses={**witnesses, 'd4-writer-death': True})
    before['product'] = False
    rec['c0'] = dict(state='changed tree', before=before, after=after)
    effect = decide.review_effect(rows, rec)
    assert effect['fixes'] == ['c0/D4.1-2'] and effect['harms'] == ['c0/d4-writer-death']
    assert effect['holds'] and effect['net_complete_bounds'] == [1, 1]
    for i in (1, 2, 3):
        rec[f'c{i}'] = dict(state='undetermined')
    effect = decide.review_effect(rows, rec)
    assert effect['holds'] is None and effect['net_complete_bounds'] == [1, 4]


def test_review_prediction_boundaries():
    docs = {c: {'completion': {'missing': [], 'D': 0}, 'harm': {'reading': 'NO_HARM_DETECTED', 'scope': {}}}
            for c in decide.CONFIGS}
    readings = {k: dict(missing=[], counts=dict(A=5, B=7)) for k in ('R1', 'R2')}
    costs = {c: {arm: {'development': dict(final_slots=24, check_complete=24, input_complete=True, input=100)}
                 for arm in decide.ARMS} for c in decide.CONFIGS}
    reviews_by_engine = {c: {arm: dict(cells=n, missing=0) for arm, n in zip(decide.ARMS, pair)}
                         for c, pair in [('claude', (0, 28)), ('codex', (2, 2))]}
    def score():
        table = decide.predictions(readings, docs, costs, reviews_by_engine, {'holds': None})
        return table['Q5']['result'], table['Q6']['result']
    assert score() == ('HOLDS', 'HOLDS')
    reviews_by_engine['claude']['B']['cells'] = 27
    reviews_by_engine['codex']['A']['cells'] = 3
    assert score() == ('MISSES', 'MISSES')
    reviews_by_engine['claude']['B']['missing'] = 1
    assert score()[0] == 'UNSCORED'

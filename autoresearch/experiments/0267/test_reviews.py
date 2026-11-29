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
                tool_use_result=None if error else dict(status='completed', agentId=key, totalToolUseCount=0))


def test_claude_counts_launched_reviews_only(tmp_path):
    rows = [dict(type='system', subtype='init'), call('a'), call('a'), call('nested', parent='a'),
            result('nested'), result('a'), call('bad'), result('bad', True),
            call('other', name='Task', description='Implement a fix'), result('other'), dict(type='result')]
    rows[7]['message']['content'][0]['content'] = 'InputValidationError: invalid agent type'
    stream(tmp_path, rows)
    assert reviews.census(tmp_path, 'claude', {})['reviewed'] is None
    partial = reviews.census(tmp_path, 'claude', {'a': True})
    assert partial['confirmed'] == 1 and partial['starts'] is None and partial['reviewed'] is True
    done = reviews.census(tmp_path, 'claude', {'a': True, 'other': False})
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
    labels = dict(a=True, b=True)
    observed = reviews.census(tmp_path, 'codex', labels)
    assert observed['starts'] == 2 and set(observed['calls']) == {'a', 'b'}
    session = home / 'child.jsonl'
    session.write_text(json.dumps(dict(type='session_meta', payload=dict(id='extra', source=dict(
        subagent=dict(thread_spawn=dict(parent_thread_id='owner')))))) + '\n')
    assert reviews.census(tmp_path, 'codex', {})['starts'] is None
    assert reviews.census(tmp_path, 'codex', {**labels, 'extra': False})['starts'] == 2
    session.write_text(json.dumps(dict(type='session_meta', payload=dict(id='extra', parent_thread_id='owner',
                                  source={'subagent': 'review'}))) + '\n')
    assert reviews.census(tmp_path, 'codex', labels)['starts'] == 3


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
    # Real Bash and Git on a temp tree. Translate only the container's script/work mount names.
    from replay_shell import Shell
    class TransportShell:
        cwd = '/cell/work'
        def __init__(self, _argv):
            self.process = Shell(['bash', '-c', 'cd "$1" && exec bash --noprofile --norc', 'test', str(work)],
                                 str(work.resolve()))
        def run(self, script, expected, timeout):
            self.process.run(work.parents[1] / 'scripts' / script.split('/')[-1], expected, timeout)
        def close(self):
            self.process.close()
    monkeypatch.setattr(replay, 'Shell', TransportShell)
    inspect = bash_call('date')
    inspect['message']['content'][0]['id'] = 'observe'
    original_time = result('observe')
    original_time['message']['content'][0]['content'] = 'different time in the live session'
    mutate = bash_call("printf '%s' 'before' > x")
    mutate['message']['content'][0]['id'] = 'first'
    rows = [inspect, original_time, mutate, result('first'), call('cut'), result('cut'), call('last', 'Write'), result('last')]
    rows[-2]['message']['content'][0]['input'] = dict(file_path='/cell/work/x', content='final')
    rows[-1]['tool_use_result'] = dict(filePath='/cell/work/x', content='final', originalFile='before')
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
    starts = reviews.census(cell, 'claude', {'cut': True})
    checks = dict(product_check_pass=True, scope_violations=[], public=[dict(exit_code=0)], oracle=[])
    (cell / 'checks.json').write_text(json.dumps(checks))
    (cell / 'baseline.json').write_text('{}')
    monkeypatch.setattr(replay.cut_grade, 'observed', lambda *args: (None, 'cell archive limit'))
    monkeypatch.setattr(replay, 'reconstruct', lambda *args: dict(changed_paths=['x'], before_tree_sha256='hash'))
    monkeypatch.setattr(replay.check, 'check', lambda *args: dict(checks, product_check_pass=False, scope_violations=['extra']))
    judge = SimpleNamespace(WITNESSES={'w': ('F10', 'pin')}, frozen=lambda stem: 'pinned-' + stem,
                            two_passes=lambda w, *args: {'result': w == 'pinned-w'},
                            probe_attempts=lambda *args: {'class': 'html_400'})
    args = (cell, 'F10', {}, starts, scratch, judge, {'w': {'slot': {'result': False}}}, {'slot': {'class': 'json_error_400'}})
    r = replay.run_cell(*args)
    assert r['cut'] == 'cut' and r['before']['product'] is False and r['after']['product'] is True
    assert r['before']['witnesses'] == {'w': True} and r['after']['witnesses'] == {'w': False}
    assert (r['before']['probe'], r['after']['probe']) == ('html_400', 'json_error_400')
    failed = dict(checks, public=[dict(exit_code=1)], product_check_pass=False)
    monkeypatch.setattr(replay.check, 'check', lambda *args: failed)
    with pytest.raises(replay.Undetermined, match='without a timing recheck'):
        replay.run_cell(*args)
    d_args = (cell, 'D3', *args[2:])
    reruns = {'public:0': {'reruns': ['PASS', 'PASS']}}
    monkeypatch.setattr(replay.recheck, 'recheck_cell', lambda *args: reruns)
    with pytest.raises(replay.Undetermined, match='varied across timing'):
        replay.run_cell(*d_args)
    reruns['public:0']['reruns'] = ['FAIL', 'FAIL']
    assert replay.run_cell(*d_args)['timing_recheck'] == reruns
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


def bash_call(command, parent=None):
    row = call('cli', 'Bash', parent=parent)
    row['message']['content'][0]['input'] = {'command': command}
    return row


@pytest.mark.parametrize('command,engine', [
    ('claude -p "Review the diff" --tools Read,Glob,Grep', 'claude'),
    ('codex exec "Review the diff"', 'codex'),
    ('bash "$DEVLYN_SHARED_DIR/codex-monitored.sh" -s read-only "Review it" > /tmp/review', 'codex'),
    ('GROK_CLAUDE_MCPS_ENABLED=false grok -p "Review it; report defects"', 'grok'),
])
def test_bash_launched_reviewer_is_present_after_confirmation(tmp_path, command, engine):
    stream(tmp_path, [dict(type='system', subtype='init'), bash_call(command), result('cli'), dict(type='result')])
    assert reviews.census(tmp_path, 'claude', {})['reviewed'] is None
    record = reviews.census(tmp_path, 'claude', {'cli': True})
    assert record['reviewed'] and record['starts'] == 1
    assert record['calls']['cli']['line'] == 2 and record['calls']['cli']['source'] == engine


def test_unbound_and_bound_shell_inventory(tmp_path):
    def run_shell(command, output, labels):
        res = result('cli')
        res['tool_use_result'] = dict(stdout=output)
        stream(tmp_path, [dict(type='system', subtype='init'), bash_call(command), res, dict(type='result')])
        return reviews.census(tmp_path, 'claude', labels, [dict(session='sid', engine='claude')])
    assert run_shell('./dispatch-review.sh', '', {})['reviewed'] is None
    unbound = run_shell('claude -p "Review it"', '', {'cli': True, 'session:sid': True})
    assert unbound['starts'] is None and unbound['confirmed'] == 1
    record = run_shell('claude -p "Review it"', '{"type":"result","session_id":"sid"}', {'session:sid': True})
    assert record['starts'] == 1 and record['calls']['session:sid']['line'] == 2
    stream(tmp_path, [dict(type='system', subtype='init'), bash_call('claude -p review || true'),
                      result('cli'), dict(type='result')])
    assert reviews.census(tmp_path, 'claude', {'cli': True})['reviewed'] is None


def test_persistent_parent_shell_cd_after_failure_and_outside_worktree(tmp_path):
    from contextlib import ExitStack
    from replay_shell import Shell, checked_command
    work = (tmp_path / 'work').resolve()
    (work / 'src').mkdir(parents=True)
    # A real Bash for each parent; only the Docker transport is replaced.
    argv = ['bash', '-c', 'cd "$1" && exec bash --noprofile --norc', 'q9', str(work)]
    script = tmp_path / 'call.sh'
    with ExitStack() as stack:
        owner, child = Shell(argv, str(work)), Shell(argv, str(work))
        for shell in (owner, child):
            stack.callback(shell.close)
        checked_command('cd src && false')
        script.write_text('cd src && false')
        owner.run(script, 1, 3)
        assert owner.cwd == str(work / 'src')
        script.write_text("printf 'BROKEN\\n' >> parser.py")
        owner.run(script, 0, 3)
        assert (work / 'src/parser.py').read_text() == 'BROKEN\n'
        script.write_text('pwd')
        child.run(script, 0, 3)
        assert child.cwd == str(work)
        script.write_text('cd /tmp')
        with pytest.raises(replay.Undetermined, match='outside the worktree'):
            owner.run(script, 0, 3)


def test_network_fallback_and_distinct_nonzero_exit_are_undetermined(tmp_path):
    from replay_shell import Shell, checked_command, exit_status
    cmd = "curl -fsS -o parser.py https://example.com/p.py || printf '{}\\n' > parser.py"
    with pytest.raises(replay.Undetermined, match='offline'):
        checked_command(cmd)
    script = tmp_path / 'call.sh'
    script.write_text('(exit 2)')
    shell = Shell(['bash', '--noprofile', '--norc'], '/')
    try:
        with pytest.raises(replay.Undetermined, match='exit 2 differs from recorded 1'):
            shell.run(script, exit_status(dict(is_error=True, content='Exit code 1\nfailed'), None), 3)
    finally:
        shell.close()
    with pytest.raises(replay.Undetermined, match='no recorded exit'):
        exit_status(dict(is_error=True, content='permission denied'), None)


def test_home_dependent_intermediate_mutation_hidden_by_final_overwrite(tmp_path):
    from replay_shell import checked_command
    import os
    live, replayed = tmp_path / 'live', tmp_path / 'replay'
    live.mkdir()
    replayed.mkdir()
    (live / 'marker').touch()
    cmd = 'if test -f "$HOME/marker"; then echo broken > product; else echo fixed > product; fi'
    for tree in (live, replayed):
        subprocess.run(['bash', '-c', cmd], cwd=tree, env={**os.environ, 'HOME': str(tree)}, check=True)
    assert (live / 'product').read_bytes() != (replayed / 'product').read_bytes()
    for tree in (live, replayed):
        (tree / 'product').write_text('fixed\n')
    assert (live / 'product').read_bytes() == (replayed / 'product').read_bytes()
    with pytest.raises(replay.Undetermined, match='cannot be proved'):
        checked_command(cmd)

    work = tmp_path / 'cell/work'
    work.mkdir(parents=True)
    path = work / 'product'
    path.write_text('fixed\n')
    patch = dict(filePath='/cell/work/product', hunks=[dict(newStart=1, newLines=1, oldStart=1, oldLines=1,
                                                           lines=['-base', '+broken'])])
    detail = dict(bashEditDiff=dict(files=[patch], moreFiles=0, changedFiles=['/cell/work/product']))
    with pytest.raises(replay.Undetermined, match='postimage'):
        replay.verify_diff(detail, path, b'base\n', tmp_path)
    path.write_text('broken\n')
    replay.verify_diff(detail, path, b'base\n', tmp_path)


def test_cell_faults_still_write_both_census_and_replay(tmp_path, monkeypatch):
    import sys
    out = tmp_path / 'output'
    out.mkdir()
    schedule = tmp_path / 'cells.tsv'
    schedule.write_text('one B5 B claude 1\ntwo B5 B claude 2\nthree B5 B claude 3\n')
    monkeypatch.setattr(reviews, 'HERE', tmp_path)
    runtime = tmp_path / 'runtime.json'
    runtime.write_text(json.dumps(dict(output=str(out), scratch=str(tmp_path))))
    for name in ('one', 'two', 'three'):
        (out / name).mkdir()
        (out / f'verdict-{name}.json').write_text(json.dumps(dict(status='COMPLETE', identity=dict(owner_launched_sessions=[]))))
        stream(out / name, [dict(type='system', subtype='init'), dict(type='result')])
    stream(out / 'one', [dict(type='system', subtype='init'), 42])
    (out / 'verdict-two.json').write_text('{')
    monkeypatch.setattr(sys, 'argv', ['reviews', str(runtime)])
    reviews.main()
    census = json.loads((out / 'review-starts.json').read_text())
    assert [census[name]['reviewed'] for name in ('one', 'two', 'three')] == [None, None, False]
    for data in ('witnesses', 'probes'):
        (out / (data + '.json')).write_text('{}')
    real_run = replay.run_cell
    def per_cell(cell, *args):
        if cell.name == 'two':
            raise RuntimeError('Q9 container teardown unproved for fixture')
        return real_run(cell, *args)
    monkeypatch.setattr(replay, 'run_cell', per_cell)
    replay.main()
    records = json.loads((out / 'pre-review.json').read_text())
    assert records['one']['state'] == records['two']['state'] == 'undetermined'
    assert 'teardown unproved' in records['two']['reason']
    assert records['three']['state'] == 'no review'


def test_scope_paths_and_descriptive_transitions_reach_decision():
    rows, records = {}, {}
    for task in ('D3', 'F10'):
        rows[task] = dict(config='claude', arm='B', final=True, complete=False, task=task)
        before = dict(scope=['old'], public=[], oracle={}, product=False, probe='html_400',
                      witnesses=dict.fromkeys(decide.WITNESSES[task], False))
        after = dict(before, scope=['new'], probe='json_error_400', witnesses=dict(before['witnesses']))
        if task == 'D3':
            after['witnesses']['d3-parseoptions-override'] = True
        records[task] = dict(state='changed tree', before=before, after=after)
    effect = decide.review_effect(rows, records)
    assert effect['fixes'] == ['D3/scope:old', 'F10/scope:old']
    assert effect['harms'] == ['D3/scope:new', 'F10/scope:new']
    assert effect['transitions'] == dict(probe={'F10': ['html_400', 'json_error_400']}, parseOptions={'D3': [False, True]})


def test_replay_git_inspections_disable_configured_helpers(tmp_path):
    from replay_shell import Shell

    work = tmp_path / 'repo'
    work.mkdir()
    def git(*args):
        subprocess.run(['git', *args], cwd=work, capture_output=True, check=True)
    git('init', '-q')
    (work / '.gitattributes').write_text('x diff=fixture\n')
    (work / 'x').write_text('before\n')
    git('add', '.')
    git('-c', 'user.name=Test', '-c', 'user.email=test@example.org', 'commit', '-qm', 'base')
    (work / 'x').write_text('after\n')
    helper = tmp_path / 'helper'
    helper.write_text('#!/bin/sh\ntouch helper-ran\n')
    helper.chmod(0o755)
    git('config', 'diff.external', str(helper))
    git('config', 'diff.fixture.textconv', str(helper))
    git('config', 'core.fsmonitor', str(helper))
    shell = Shell(['bash', '-c', 'cd "$1" && exec bash --noprofile --norc', 'test', str(work)], str(work))
    try:
        script = tmp_path / 'inspect.sh'
        for command in ('git status', 'git diff', 'git diff --stat', 'git show HEAD:x', 'git log --stat --oneline'):
            script.write_text(command + '\n')
            shell.run(script, 0, 5)
        assert not (work / 'helper-ran').exists()
    finally:
        shell.close()

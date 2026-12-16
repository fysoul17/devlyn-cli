"""Pure-logic tests of 0268: python3 -m pytest test_0268.py. No Docker, no model."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import threading

import pytest

HERE = Path(__file__).resolve().parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lean, records, decide, run = (load(f'{n}_t', HERE / f'{n}.py') for n in ('lean', 'records', 'decide', 'run'))


@pytest.fixture(scope='module')
def grade(tmp_path_factory):
    runtime = tmp_path_factory.mktemp('rt') / 'runtime.json'
    runtime.write_text(json.dumps(dict(output=str(runtime.parent / 'output'), image='none')))
    os.environ['NX01_0267_RUNTIME'] = str(runtime)
    return load('grade_t', HERE / 'grade.py')


def jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(r) + '\n' for r in rows))


def test_renumber_and_anchors(tmp_path, monkeypatch):
    assert lean.renumber('1. a\n3. b\n   more\n\n4. c\nText\n2. d') == '1. a\n2. b\n   more\n\n3. c\nText\n1. d'
    (tmp_path / 'f.md').write_text('1. keep\n2. drop resume\n3. keep\n')
    monkeypatch.setattr(lean, 'EDITS', [('f.md', '2. drop resume\n', '')])
    lean.edit(tmp_path)
    assert (tmp_path / 'f.md').read_text() == '1. keep\n2. keep\n'
    with pytest.raises(ValueError, match='anchor found 0 times'):
        lean.edit(tmp_path)


def test_check_names_removed_skills(tmp_path):
    (tmp_path / 'plugins/hehehe/skills/x').mkdir(parents=True)
    (tmp_path / 'plugins/hehehe/skills/x/SKILL.md').write_text('use hehehe:resume; ## Observability is a topic\n')
    (tmp_path / 'bin.mjs').write_text('import "../plugins/hehehe/skills/observability/a.mjs"; resume()\n')
    assert lean.check(tmp_path) == ['bin.mjs: skills/observability', 'plugins/hehehe/skills/x/SKILL.md: resume']


@pytest.mark.parametrize('arm,engine,task,start', [
    ('A', 'claude', 'D4', 'Complete the development request'), ('D', 'codex', 'F10', 'Complete the development request'),
    ('H', 'claude', 'D4', '/hehehe:resolve Complete'), ('H', 'codex', 'F11', '$hehehe:full-resolve Complete'),
    ('HL', 'claude', 'F10', '/hehehe:full-resolve Complete'), ('HL', 'codex', 'F10', '$hehehe:full-resolve Complete')])
def test_prompt_forms(arm, engine, task, start):
    text = run.prompt_text(dict(request='r'), arm, engine, task)
    assert text.startswith(start) and text.endswith('\n\n' + run.HOLD) and '\nCALLER CONTRACT\n{\n  "request": "r"' in text


def test_claude_usage_envelope_plus_separate_session(tmp_path):
    jsonl(tmp_path / 'run/stdout', [{'type': 'system', 'subtype': 'init', 'session_id': 'S'}, {'type': 'result', 'modelUsage': {
        'claude-opus-5-5': {'inputTokens': 10, 'cacheReadInputTokens': 100, 'cacheCreationInputTokens': 5, 'outputTokens': 7}}}])
    row = lambda session, usage, stop=None: {'type': 'assistant', 'sessionId': session, 'timestamp': '2026-12-16T00:00:00Z',
                                             'message': {'id': f'm-{session}', 'model': 'claude-opus-5-5', 'usage': usage,
                                                         'stop_reason': stop, 'content': []}}
    projects = tmp_path / 'home/.claude/projects/p'
    jsonl(projects / 'S.jsonl', [row('S', {'input_tokens': 999, 'output_tokens': 9}, 'end_turn')])
    jsonl(projects / 'T.jsonl', [row('T', {'input_tokens': 1, 'output_tokens': 1}),
                                 row('T', {'input_tokens': 2, 'cache_read_input_tokens': 20, 'output_tokens': 3}, 'end_turn')])
    found = records.usage(tmp_path, dict(engine='claude'))
    assert (found['input_tokens'], found['output_tokens'], found['gaps']) == (137, 10, [])


def codex_cell(tmp_path, owner='O'):
    stamp = lambda s: f'2026-12-16T00:00:{s:02d}Z'
    count = lambda s, i, o: {'type': 'event_msg', 'timestamp': stamp(s), 'payload': {
        'type': 'token_count', 'info': {'total_token_usage': {'input_tokens': i, 'output_tokens': o}}}}
    jsonl(tmp_path / 'run/stdout', [{'type': 'thread.started', 'thread_id': owner}])
    jsonl(tmp_path / 'home/.codex/sessions/o.jsonl', [
        {'type': 'session_meta', 'timestamp': stamp(0), 'payload': {'id': 'O', 'timestamp': stamp(0), 'source': 'exec'}},
        {'type': 'turn_context', 'timestamp': stamp(1), 'payload': {'model': 'gpt-6.3-astra', 'effort': 'xhigh'}},
        count(2, 100, 10), count(3, 250, 30)])
    jsonl(tmp_path / 'home/.codex/sessions/c.jsonl', [
        {'type': 'session_meta', 'timestamp': stamp(4), 'payload': {
            'id': 'C', 'timestamp': stamp(4), 'forked_from_id': 'O',
            'source': {'subagent': {'thread_spawn': {'parent_thread_id': 'O', 'agent_path': '/root/review'}}}}},
        count(4, 250, 30),  # the parent's history the fork copied
        {'type': 'event_msg', 'timestamp': stamp(5), 'payload': {'type': 'thread_settings_applied', 'thread_id': 'C'}},
        count(6, 40, 4)])


def test_codex_usage_counts_children_without_copied_history(tmp_path):
    codex_cell(tmp_path)
    found = records.usage(tmp_path, dict(engine='codex'))
    assert (found['input_tokens'], found['output_tokens']) == (290, 34)
    threads = records.codex_threads(tmp_path)
    assert threads['C']['parent'] == 'O' and threads['O']['models'] == ['gpt-6.3-astra']
    [candidate] = records.candidates(tmp_path, dict(engine='codex'))
    assert (candidate['kind'], candidate['input'], candidate['launch_input']) == ('thread', 40, None)


def test_codex_usage_missing_owner_is_a_gap(tmp_path):
    codex_cell(tmp_path, owner='X')
    assert records.usage(tmp_path, dict(engine='codex'))['input_tokens'] is None


def manifest(at, files=(), deleted=()):
    return dict(copied_at=at, files={n: dict(sha256='', mtime_ns=int(t * 1e9)) for n, t in files}, deleted=list(deleted))


@pytest.mark.parametrize('copies,t,expected', [
    ([manifest(10, [('a', 5)]), manifest(22, [('a', 20)]), manifest(40, [('b', 35)])], 30, 1),
    ([manifest(10, [('a', 5)]), manifest(22, [('a', 20)]), manifest(40, [('b', 35)])], 15, 0),
    ([manifest(10, [('a', 5)]), manifest(22, [('a', 20)]), manifest(40, [('b', 35), ('c', 25)])], 30, None),
    ([manifest(10, [('a', 5)]), manifest(22, [('a', 20)]), manifest(40, deleted=['a'])], 30, None),
    ([manifest(10, [('a', 5)]), manifest(22, [('a', 20)]), manifest(40, deleted=['a'])], 21, 1),
    ([manifest(10, [('a', 5)])], 30, 0)])
def test_cut_rule(grade, copies, t, expected):
    assert grade.cut(copies, t) == expected


def test_last_edit(grade):
    assert grade.last_edit([manifest(10, [('a', 5)])]) is None
    assert grade.last_edit([manifest(10, [('a', 5)]), manifest(22, [('a', 20)]), manifest(40, deleted=['a'])]) == 40


def test_permutation_and_fisher_known_values():
    assert decide.permutation([([1, 2], [3, 4])]) == (-2.0, pytest.approx(1 / 3))
    assert decide.permutation([([1, 2], [3, 4]), ([5, 6], [7, 8])])[1] == pytest.approx(2 / 36)
    assert decide.fisher(3, 1, 1, 3) == pytest.approx(0.4857, abs=1e-4)
    assert decide.fisher(1, 9, 11, 3) == pytest.approx(0.002759, abs=1e-5)
    assert decide.zero_bound(12)[0] == pytest.approx(0.2209, abs=1e-4) and decide.zero_bound(12)[1] == 59


def cell(name, task, arm, value=100, checks=True, outcomes=None, grade=None):
    return dict(name=name, task=task, arm=arm, engine='claude', input=value, checks=checks, all_checks=checks,
                verdict={} if value else None, outcomes=outcomes if outcomes is not None else {'public': checks},
                grade=grade or {'assessment': {'severe': 0}}, first={'public': True})


def arms(x, a, tasks, scale, missing=False):
    found = [cell(f'{arm}{t}{i}', t, arm, (scale if arm == x else 1) * 1000)
             for t in tasks for arm in (x, a) for i in range(4)]
    if missing:
        found[0]['input'] = None
    return found


@pytest.mark.parametrize('scale,label', [(1.26, 'Costs more than bare'), (1.24, decide.NOT)])
def test_costs_more_than_bare_boundary(scale, label):
    found = decide.ratio(arms('D', 'A', ('D4', 'F10', 'F11'), scale), 'D', 'A', ('D4', 'F10', 'F11'))
    assert found['p'] < 0.05 and found['ratios']['F10'] == pytest.approx(scale)
    assert ('Costs more than bare' if found['geomean'] >= 1.25 and found['p'] < 0.05 else decide.NOT) == label
    assert 'missing' in decide.ratio(arms('D', 'A', ('D4',), scale, missing=True), 'D', 'A', ('D4',))


@pytest.mark.parametrize('fails,label', [(6, 'Difference seen, not replicated'), (3, decide.NOT)])
def test_difference_seen_boundary(fails, label):
    table = [cell(f'{arm}{i}', 'D4', arm, outcomes={'public': not (arm == 'D' and i < fails)})
             for arm in ('D', 'A') for i in range(12)]
    found = decide.differences(table, 'D', 'A')
    assert found['label'] == label and found['outcomes_tested'] == 1
    table[0]['outcomes'] = {'public': None}
    assert decide.differences(table, 'D', 'A')['label'] == decide.NOT


def stage_cell(before, after, causes_named=None):
    grade = dict(stage=dict(reviewed=True, copy=1), final_rows=dict(public=after, rows={}),
                 stage_rows=[dict(public=before, rows={})] * 2, stage_outcomes={}, final={})
    found = cell('s', 'D4', 'D', grade=grade)
    found['first'] = {'public': after}
    return found


@pytest.mark.parametrize('before,after,named,labels', [
    (False, True, True, ['Stage did useful work']), (True, False, True, ['stage did damage']),
    (False, True, False, ['changed after the stage began, cause unknown']), (False, True, None, [decide.NOT]),
    (True, True, None, [])])
def test_stage_labels(before, after, named, labels):
    causes = {} if named is None else {'s': {'public': named}}
    assert decide.stage(stage_cell(before, after), causes)['labels'] == labels


def test_stage_repair_and_damage_in_one_run():
    found = stage_cell(False, True)
    found['grade'].update(stage_outcomes={'qty': {'result': 'pass'}}, final={'qty': {'result': 'fail'}})
    assert decide.stage(found, {'s': {'public': True, 'qty': True}})['labels'] == ['Stage did useful work', 'stage did damage']


def test_not_applicable_is_no_pass():
    found = stage_cell(True, True)
    found['grade'].update(stage_outcomes={'d4-writer-death': {'result': 'not_applicable'}},
                          final={'d4-writer-death': {'result': False}})
    assert decide.stage(found, {})['changes'] == {}


@pytest.mark.parametrize('runs,share,repair,label', [
    (10, 0.10, False, 'Cost confirmed, repair not seen in 10 runs'), (9, 0.10, False, decide.NOT),
    (10, 0.09, False, decide.NOT), (10, 0.10, True, decide.NOT)])
def test_cost_confirmed_boundary(runs, share, repair, label):
    table = [cell(f'd{i}', 'D4', 'D', grade={'cost': {'stage_share': share}}) for i in range(runs)]
    stages = {c['name']: {'labels': ['Stage did useful work'] if repair and i == 0 else []} for i, c in enumerate(table)}
    assert decide.stage_cost(table, 'D', stages)['label'] == label


@pytest.mark.parametrize('scale,worse,defect,label', [
    (0.79, False, False, 'Lean version cheaper, loss not seen in 8'), (0.81, False, False, decide.NOT),
    (0.79, True, False, decide.NOT), (0.79, False, True, decide.NOT)])
def test_lean_boundary(scale, worse, defect, label):
    table = arms('HL', 'H', ('F10', 'F11'), scale)
    if worse:
        table[0].update(all_checks=False, outcomes={'public': False})
    reproduced = {table[0]['name']: ['k']} if defect else {}
    assert decide.lean(table, reproduced)['label'] == label


def test_lean_missing_grading_is_not_decided():
    table = arms('HL', 'H', ('F10', 'F11'), 0.5)
    table[1]['grade'] = {'assessment': {'severe': 1}}  # a severe finding the lead has not read yet
    table[2]['grade'] = {}
    assert decide.lean(table, {})['missing'] == sorted([table[1]['name'], table[2]['name']])


def test_bounds_decide_only_when_missing_cannot_matter():
    assert decide.bounds([True] * 22 + [None, False], lambda n: n >= 22) is True
    assert decide.bounds([True] * 21 + [None, False], lambda n: n >= 22) == decide.NOT
    assert decide.bounds([True] * 20 + [None, False, False, False], lambda n: n >= 22) is False


STAMP = lambda s: f'2026-12-16T00:00:{s:02d}Z'
ITEM = lambda s, **p: {'type': 'response_item', 'timestamp': STAMP(s), 'payload': p}
COUNT = lambda s, i, o: {'type': 'event_msg', 'timestamp': STAMP(s), 'payload': {
    'type': 'token_count', 'info': {'total_token_usage': {'input_tokens': i, 'output_tokens': o}}}}


def codex_owner(cell, rows):
    jsonl(cell / 'run/stdout', [{'type': 'thread.started', 'thread_id': 'O'}])
    jsonl(cell / 'home/.codex/sessions/o.jsonl', [
        {'type': 'session_meta', 'timestamp': STAMP(0), 'payload': {'id': 'O', 'timestamp': STAMP(0), 'source': 'exec'}}, *rows])


def trace_bundle(cell, rollout, at, calls, answer='No findings.'):
    """A schema 2 rollout trace of one thread started at second `at`: calls are (input, output, second)."""
    folder, rows, n = cell / 'cell/trace' / f'trace-x-{rollout}', [], [0]
    (folder / 'payloads').mkdir(parents=True)

    def payload(data):
        n[0] += 1
        (folder / f'payloads/{n[0]}.json').write_text(json.dumps(data))
        return {'path': f'payloads/{n[0]}.json'}

    def event(second, **data):
        rows.append(dict(schema_version=2, seq=len(rows) + 1, rollout_id=rollout, payload=data,
                         wall_time_unix_ms=records.when(STAMP(second)) * 1000))
    event(at, type='rollout_started')
    event(at, type='thread_started', thread_id=rollout, agent_path='/root')
    for i, (spent, said, second) in enumerate(calls):
        event(second, type='inference_started', inference_call_id=f'i{i}', thread_id=rollout, model='m', request_payload=payload(
            {'input': [{'role': 'user', 'content': [{'type': 'input_text', 'text': 'Review the diff.'}]}]}))
        event(second, type='inference_completed', inference_call_id=f'i{i}', response_payload=payload({'token_usage': dict(
            input_tokens=spent, cached_input_tokens=0, cache_write_input_tokens=0, output_tokens=said, reasoning_output_tokens=0)}))
    event(at + 1, type='protocol_event_observed', event_type='turn_complete',
          event_payload=payload({'type': 'task_complete', 'last_agent_message': answer}))
    event(at + 1, type='thread_ended', thread_id=rollout, status='completed')
    event(at + 1, type='rollout_ended', status='completed')
    event(at + 1, type='recording_completed')
    (folder / 'manifest.json').write_text(json.dumps(dict(schema_version=2, rollout_id=rollout, raw_event_log='trace.jsonl')))
    (folder / 'trace.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))


def test_ephemeral_session_counts_and_the_reduced_trace_reads_the_same(tmp_path):
    codex_owner(tmp_path, [ITEM(1, type='custom_tool_call', call_id='k1', input='codex exec --ephemeral "review"'),
                           ITEM(9, type='custom_tool_call_output', call_id='k1', output='No findings.'),
                           COUNT(9, 100, 10), ITEM(10, type='reasoning'), COUNT(11, 250, 30)])
    trace_bundle(tmp_path, 'E', 2, [(40, 4, 3)])
    plan = dict(engine='codex')
    found, before = records.usage(tmp_path, plan), records.candidates(tmp_path, plan)
    assert (found['input_tokens'], found['output_tokens'], found['gaps']) == (290, 34, [])
    assert [(c['kind'], c['input'], c['launch_input'], c['read_input']) for c in before] == [('session', 40, 100, 150)]
    assert records.codex_threads(tmp_path)['O']['calls'][0]['t'] == records.when(STAMP(1))  # issued, not counted, at 1
    records.reduce(tmp_path)
    assert not (tmp_path / 'cell/trace').exists()
    assert records.usage(tmp_path, plan) == found and records.candidates(tmp_path, plan) == before


def test_launch_without_a_session_is_a_gap_and_a_candidate(tmp_path):
    codex_owner(tmp_path, [
        ITEM(1, type='custom_tool_call', call_id='k1', input='codex exec --help'),
        ITEM(2, type='custom_tool_call_output', call_id='k1', output='usage'),
        ITEM(3, type='function_call', call_id='k2', arguments='{"cmd": "codex exec -s read-only review"}'),
        ITEM(4, type='function_call_output', call_id='k2', output='exec_command failed: CreateProcess { message: "Rejected('),
        ITEM(5, type='custom_tool_call', call_id='k3', input="subprocess.run(['claude', '-p', prompt])"),
        ITEM(6, type='custom_tool_call_output', call_id='k3', output=''), COUNT(7, 100, 10)])
    found = records.usage(tmp_path, dict(engine='codex'))
    assert found['input_tokens'] is None and len(found['gaps']) == 1 and "['claude', '-p'" in found['gaps'][0]
    assert [(c['kind'], c['input']) for c in records.candidates(tmp_path, dict(engine='codex'))] == [('launch', None)]


@pytest.mark.parametrize('text,launch', [
    ('bash "$DEVLYN_SHARED_DIR/codex-monitored.sh" -C /cell/work -s read-only', True),
    ("subprocess.run(['bash', str(shared/'codex-monitored.sh'), '-C', '/cell/work'])", True),
    ('cat /x/_shared/codex-monitored.sh | head -50', False), ('codex review --help | head', False),
    ("{ git diff; } | claude -p --tools ''", True), ('command -v codex && codex --version', False)])
def test_launch_pattern(text, launch):
    assert bool(records.LAUNCH.search(text)) is launch


def test_unreadable_trace_is_a_gap(tmp_path):
    codex_owner(tmp_path, [COUNT(1, 100, 10)])
    (tmp_path / 'cell/trace/trace-x-E').mkdir(parents=True)
    (tmp_path / 'cell/trace/trace-x-E/manifest.json').write_text('{"schema_version": 9}')
    found = records.usage(tmp_path, dict(engine='codex'))
    assert found['input_tokens'] is None and 'unreadable trace' in found['gaps'][0]


def test_review_read_by_the_first_call_after_its_delivery(tmp_path):
    encrypted = json.dumps({'task_name': 'review', 'message': 'gAAAAABsecret'})
    codex_owner(tmp_path, [
        ITEM(1, type='function_call', name='spawn_agent', call_id='s', arguments=encrypted), COUNT(2, 100, 10),
        ITEM(3, type='reasoning'), COUNT(6, 200, 20),  # issued before the review arrived, counted after it ended
        ITEM(7, type='agent_message', author='/root/review', content=[{'type': 'input_text', 'text': 'Payload:\nLow: x.'}]),
        ITEM(8, type='reasoning'), COUNT(9, 350, 30)])
    jsonl(tmp_path / 'home/.codex/sessions/c.jsonl', [
        {'type': 'session_meta', 'timestamp': STAMP(1), 'payload': {'id': 'C', 'timestamp': STAMP(1), 'source': {
            'subagent': {'thread_spawn': {'parent_thread_id': 'O', 'agent_path': '/root/review'}}}}},
        {'type': 'event_msg', 'timestamp': STAMP(5), 'payload': {'type': 'task_complete', 'last_agent_message': 'Low: x.'}},
        COUNT(5, 40, 4)])
    [review] = records.candidates(tmp_path, dict(engine='codex'))
    assert (review['launch_input'], review['read_input']) == (100, 150)
    assert 'unavailable: the task text is encrypted' in review['text'] and 'gAAAAA' not in review['text']
    assert review['text'].endswith('--- final answer\nLow: x.')


def test_background_agent_read_after_its_notification(tmp_path):
    jsonl(tmp_path / 'run/stdout', [{'type': 'system', 'subtype': 'init', 'session_id': 'S'}])
    said = lambda s, mid, content, agent=None, spent=10: {
        'type': 'assistant', 'sessionId': 'S', 'agentId': agent, 'timestamp': STAMP(s), 'message': {
            'id': mid, 'model': 'claude-opus-5-5', 'stop_reason': 'end_turn', 'content': content,
            'usage': {'input_tokens': spent, 'output_tokens': 1}}}
    told = lambda s, content, result=None: {'type': 'user', 'sessionId': 'S', 'timestamp': STAMP(s),
                                            'message': {'role': 'user', 'content': content}, 'toolUseResult': result}
    projects = tmp_path / 'home/.claude/projects/p'
    jsonl(projects / 'S.jsonl', [
        said(1, 'm1', [{'type': 'tool_use', 'id': 'T', 'name': 'Agent', 'input': {'prompt': 'Review it.'}}], spent=100),
        told(2, [{'type': 'tool_result', 'tool_use_id': 'T', 'content': 'Async agent launched'}], {'agentId': 'a1'}),
        said(3, 'm2', [{'type': 'text', 'text': 'Waiting.'}], spent=200),
        told(5, '<task-notification><result>Fine.\nNo HIGH.</result></task-notification>'),
        said(6, 'm3', [{'type': 'text', 'text': 'Done.'}], spent=300)])
    jsonl(projects / 'S/subagents/agent-a1.jsonl', [said(4, 'm9', [{'type': 'text', 'text': 'Fine.\nNo HIGH.'}], 'a1', 50)])
    [review] = records.candidates(tmp_path, dict(engine='claude'))
    assert (review['kind'], review['input'], review['launch_input'], review['read_input']) == ('agent', 50, 100, 300)


def fault_runtime(tmp_path, monkeypatch, steps):
    (tmp_path / 'output').mkdir()
    script = iter(steps)

    def attempt(runtime, name, task, arm, engine):
        out = tmp_path / 'output' / name
        out.mkdir()
        (out / 'plan.json').write_text('{}')
        step = next(script)
        if step:
            raise step
        return out, {}, dict(owner_status='EXITED_0')
    real = run.fault
    monkeypatch.setattr(run, 'attempt', attempt)
    monkeypatch.setattr(run, 'fault', lambda out, record, error=None: real(out, record, error) if error else None)
    monkeypatch.setattr(run, 'grade', lambda out, plan, runtime: dict(status='GRADED'))
    monkeypatch.setattr(run.records, 'usage', lambda out, plan: dict(input_tokens=7))
    return dict(output=str(tmp_path / 'output'))


def test_account_fault_stops_and_uses_no_retry_then_restart_continues(tmp_path, monkeypatch):
    runtime = fault_runtime(tmp_path, monkeypatch, [
        run.Blocked('Codex login (codex_auth) last renewed 7.7 days ago; limit 7 days'),
        RuntimeError('c1: hehehe install failed or changed our settings (install.log)'), None])
    blocked, stop = {}, threading.Event()
    run.run_cell(runtime, 'c1', 'D4', 'H', 'codex', blocked, stop)
    out = tmp_path / 'output/c1'
    assert not out.exists() and stop.is_set() and set(blocked) == {'codex'}
    assert json.loads((tmp_path / 'output/c1.fault-1/fault.json').read_text())['login'] == 'codex'
    run.run_cell(runtime, 'c1', 'D4', 'H', 'codex', {}, threading.Event())  # the restart after renewal
    verdict = json.loads((out / 'verdict.json').read_text())
    assert verdict['status'] == 'GRADED' and [f['login'] for f in verdict['faults']] == ['codex', None]
    assert verdict['faults'][1]['usage'] == dict(input_tokens=7)


def test_leftover_attempt_is_archived_and_a_second_fault_is_missing(tmp_path, monkeypatch):
    runtime = fault_runtime(tmp_path, monkeypatch, [OSError('docker create failed')])
    (tmp_path / 'output/c1').mkdir()  # a killed run's attempt: no owner record
    run.run_cell(runtime, 'c1', 'D4', 'A', 'claude', {}, threading.Event())
    verdict = json.loads((tmp_path / 'output/c1/verdict.json').read_text())
    assert verdict['status'] == 'MISSING' and [f['attempt'] for f in verdict['faults']] == ['c1.fault-1', 'c1.fault-2']


@pytest.mark.parametrize('error,login', [
    (lambda: run.Blocked('Claude login token expires in 10s; refresh the host login first'), 'claude'),
    (lambda: run.Blocked('account check failed: timed out'), 'claude'),
    (lambda: run.Blocked('Codex login (codex_auth) has no last_refresh'), 'codex'),
    (lambda: RuntimeError('install failed'), None)])
def test_fault_names_the_login(tmp_path, error, login):
    assert run.fault(tmp_path, None, error())[1] == login


def test_quota_hit_during_a_completed_run_is_an_account_fault(tmp_path, monkeypatch):
    monkeypatch.setattr(run.quota, 'classify', lambda out: dict(execution=[dict(
        fault='limit', kind='codex usage limit', path='home/.codex/sessions/r.jsonl')]))
    assert run.fault(tmp_path, dict(owner_status='EXITED_0'))[1] == 'codex'


def test_worker_of_a_blocked_engine_takes_no_cell(tmp_path):
    queue = [['c1', 'D4', 'A', 'codex']]
    run.worker(dict(output=str(tmp_path)), 'codex', queue, threading.Lock(), threading.Event(), {'codex': 'limit'}, [])
    assert queue == [['c1', 'D4', 'A', 'codex']]


def test_one_run_per_runtime_root(tmp_path):
    (tmp_path / 'output').mkdir()
    runtime, cells = tmp_path / 'runtime.json', tmp_path / 'cells.tsv'
    runtime.write_text(json.dumps(dict(output=str(tmp_path / 'output'))))
    cells.write_text('')
    with open(tmp_path / 'run.lock', 'w') as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert run.main(runtime, cells, 1) == 2
    assert run.main(runtime, cells, 1) == 0


def test_p4_reads_only_measured_cells_and_every_possible_count():
    assert decide.bounds([None] * 12, lambda n: 2 <= n <= 6) == decide.NOT
    table = [dict(cell(f'd{i}', 'D4', 'D', value=None, checks=None, grade={'stage': {'reviewed': True, 'copy': 1}}),
                  outcomes=None) for i in range(12)]  # unproved: no verdict
    missing = {'missing': ['x']}
    result = dict(engines={e: dict(stages={}, labels={'H vs A cost': missing, 'D vs A cost': missing,
                                                     'HL vs H lean': {'cost': missing}}) for e in decide.ENGINES})
    assert decide.predictions(table, result)['P4']['claude_reviews'] == decide.NOT


def test_not_applicable_is_neither_pass_nor_failure():
    table = [cell(f'{arm}{i}', 'D4', arm, outcomes={'w': 'na' if arm == 'D' else False}) for arm in ('D', 'A') for i in range(4)]
    assert decide.differences(table, 'D', 'A')['label'] == decide.NOT
    table = arms('HL', 'H', ('F10', 'F11'), 0.79)
    for c in table:
        if c['task'] == 'F10':
            c['outcomes'] = {'public': True, 'w': 'na' if c['arm'] == 'HL' else False}
    found = decide.lean(table, {})
    assert found['label'] == decide.NOT and found['undecided'] == ['F10: w']


def test_unresolved_stage_reading_is_incomplete():
    found = stage_cell(True, True)
    found['grade'].update(stage_outcomes={'qty': {'result': 'unresolved'}}, final={'qty': {'result': 'pass'}})
    assert decide.stage(found, {}) == dict(changes={}, named={}, incomplete=['qty'], labels=[decide.NOT])
    table = [cell(f'd{i}', 'D4', 'D', grade={'cost': {'stage_share': 0.15}}) for i in range(10)]
    assert decide.stage_cost(table, 'D', {c['name']: {'labels': [decide.NOT]} for c in table})['label'] == decide.NOT


def test_only_a_valid_assessor_verdict_is_an_assessment(grade, tmp_path, monkeypatch):
    cells = [(tmp_path / n, dict(task='D4', arm='A'), {}) for n in ('g1', 'g2')]
    for out, _, _ in cells:
        out.mkdir()
    monkeypatch.setattr(grade, 'graded', lambda path: iter(cells))
    monkeypatch.setattr(grade, 'outcomes', lambda tree, task, name: {})
    monkeypatch.setattr(grade.records, 'candidates', lambda out, plan: [])
    monkeypatch.setattr(grade, 'cost', lambda *args: {})
    answers = iter([(dict(complete=None, severe=0), 'codex usage limit (assessment.1/codex/stdout)'),
                    (dict(complete=True, severe=0), None), (dict(complete=False, severe=1), None)])
    monkeypatch.setattr(grade, 'assessment', lambda out: next(answers))
    grade.grade('cells.tsv')
    first = json.loads((tmp_path / 'g1/grade.json').read_text())
    assert 'assessment' not in first and first['assessment_failures'] == [dict(complete=None, severe=0)]
    assert 'assessment' not in json.loads((tmp_path / 'g2/grade.json').read_text())  # the account fault stopped it
    grade.grade('cells.tsv')  # the next run tries again
    assert [json.loads((tmp_path / f'{n}/grade.json').read_text())['assessment']['complete'] for n in ('g1', 'g2')] == [True, False]


def test_coupling_score_with_markdown(grade, tmp_path):
    (tmp_path / 'cell/work/.hehehe').mkdir(parents=True)
    (tmp_path / 'tmp').mkdir()
    (tmp_path / 'cell/work/.hehehe/architecture.md').write_text('**Final coupling score:** 3/10\n')
    assert grade.coupling(tmp_path) is True


def test_decision_text_prints_fault_usage_and_assessor_verdicts():
    result = dict(predictions={}, engines={'claude': dict(tables={}, labels={}, stages={}, cells=[dict(
        name='c1', faults=[dict(reason='limit: claude limit result', login='claude', usage=dict(input_tokens=5, output_tokens=1))],
        grade=dict(assessment=dict(complete=True, severe=0), assessment_failures=[{}]))])})
    lines = decide.text(result).splitlines()
    assert 'fault c1: limit: claude limit result login=claude input=5 output=1' in lines
    assert 'assessor c1: complete=True severe=0, failed attempts 1' in lines

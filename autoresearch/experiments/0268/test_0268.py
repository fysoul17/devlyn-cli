"""Pure-logic tests of 0268: python3 -m pytest test_0268.py. No Docker, no model."""
from compression import zstd
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import threading
import types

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


STAMP = lambda s: f'2026-12-16T00:00:{s:02d}Z'
COUNT = lambda s, i, o: {'type': 'event_msg', 'timestamp': STAMP(s), 'payload': {
    'type': 'token_count', 'info': {'total_token_usage': {'input_tokens': i, 'output_tokens': o}}}}


def codex_cell(tmp_path, owner='O'):
    """Rollouts of the owner O and its spawned child C; their counts are not what the cell counts (the trace is)."""
    jsonl(tmp_path / 'run/stdout', [{'type': 'thread.started', 'thread_id': owner}])
    jsonl(tmp_path / 'home/.codex/sessions/o.jsonl', [
        {'type': 'session_meta', 'timestamp': STAMP(0), 'payload': {'id': 'O', 'timestamp': STAMP(0), 'source': 'exec'}},
        {'type': 'turn_context', 'timestamp': STAMP(1), 'payload': {'model': 'gpt-6.3-astra', 'effort': 'xhigh'}},
        {'type': 'response_item', 'timestamp': STAMP(2), 'payload': {'type': 'function_call', 'name': 'spawn_agent',
                                                                     'arguments': '{"task_name": "review", "message": "gAAAAABsecret"}'}},
        COUNT(3, 999, 99)])
    jsonl(tmp_path / 'home/.codex/sessions/c.jsonl', [
        {'type': 'session_meta', 'timestamp': STAMP(4), 'payload': {
            'id': 'C', 'timestamp': STAMP(4), 'forked_from_id': 'O',
            'source': {'subagent': {'thread_spawn': {'parent_thread_id': 'O', 'agent_path': '/root/review'}}}}},
        {'type': 'event_msg', 'timestamp': STAMP(5), 'payload': {'type': 'thread_settings_applied', 'thread_id': 'C'}},
        {'type': 'event_msg', 'timestamp': STAMP(6), 'payload': {'type': 'task_complete', 'last_agent_message': 'Low: x.'}}])


def trace_bundle(cell, rollout, calls, schema=2, answer='No findings.', events=()):
    """A rollout trace bundle of schema 2 (payload files) or 3 (one zstd shard): calls are (thread, input, output,
    second), output None leaving that inference without a usage record; events are extra (type, fields, payload)."""
    folder, rows, shard = cell / 'cell/trace' / f'trace-x-{rollout}', [], []
    (folder / 'payloads').mkdir(parents=True)

    def payload(data):
        key, blob = f'raw_payload:{len(rows)}', json.dumps(data).encode()
        if schema == 2:
            (folder / f'payloads/{len(rows)}.json').write_bytes(blob)
            return {'path': f'payloads/{len(rows)}.json'}
        shard.append(struct.pack('<HQ', len(key), len(blob)) + key.encode() + blob)
        return {'raw_payload_id': key, 'kind': {'type': 'x'}, 'shard': 1}

    def event(second, **data):
        rows.append(dict(schema_version=schema, seq=len(rows) + 1, rollout_id=rollout, payload=data,
                         wall_time_unix_ms=records.when(STAMP(second)) * 1000))
    for thread in dict.fromkeys(c[0] for c in calls):
        event(calls[0][3], type='thread_started', thread_id=thread)
    for i, (thread, spent, said, second) in enumerate(calls):
        event(second, type='inference_started', inference_call_id=f'{rollout}{i}', thread_id=thread, request_payload=payload(
            {'input': [{'role': 'user', 'content': [{'type': 'input_text', 'text': 'Review the diff.'}]}]}))
        if said is not None:
            event(second, type='inference_completed', inference_call_id=f'{rollout}{i}', response_payload=payload(
                {'token_usage': dict(input_tokens=spent, cached_input_tokens=0, output_tokens=said)}))
    for kind, fields, data in events:
        key = 'event_payload' if kind == 'protocol_event_observed' else 'runtime_payload'
        event(calls[-1][3], type=kind, **fields, **{key: payload(data)})
    event(calls[-1][3], type='protocol_event_observed', event_type='turn_complete', event_payload=payload(
        {'type': 'turn_complete', 'last_agent_message': answer}))
    (folder / 'manifest.json').write_text(json.dumps(dict(schema_version=schema, rollout_id=rollout, raw_event_log='trace.jsonl',
                                                          payloads_dir='payloads')))
    jsonl(folder / 'trace.jsonl', rows)
    if schema == 3:
        (folder / 'payloads/000001.zst').write_bytes(zstd.compress(b''.join(shard)))


@pytest.mark.parametrize('schema', [2, 3])
def test_codex_usage_is_the_trace_owner_children_and_ephemeral_sessions(tmp_path, schema):
    codex_cell(tmp_path)
    trace_bundle(tmp_path, 'R', [('O', 100, 10, 1), ('C', 40, 4, 5), ('O', 150, 20, 7)], schema, answer='Done.')
    trace_bundle(tmp_path, 'E', [('E', 30, 3, 8)], schema)  # an ephemeral codex exec: no rollout
    found = records.usage(tmp_path, dict(engine='codex'))
    assert (found['input_tokens'], found['output_tokens'], found['gaps']) == (320, 37, [])
    assert records.codex_threads(tmp_path)['O']['models'] == ['gpt-6.3-astra']
    thread, session = records.candidates(tmp_path, dict(engine='codex'))
    assert (thread['kind'], thread['input'], thread['answer']) == ('thread', 40, 'Low: x.')
    assert 'unavailable: the task text is encrypted' in thread['prompt'] and 'gAAAAA' not in thread['launch']
    assert (session['kind'], session['input'], session['prompt'], session['answer']) == ('session', 30, 'Review the diff.', 'No findings.')
    records.reduce(tmp_path)
    assert not list((tmp_path / 'cell/trace').iterdir())
    assert records.usage(tmp_path, dict(engine='codex')) == found


def test_codex_usage_missing_owner_or_untraced_rollout_is_a_gap(tmp_path):
    codex_cell(tmp_path, owner='X')
    trace_bundle(tmp_path, 'R', [('O', 100, 10, 1), ('X', 1, 1, 2)])  # C has a rollout and no trace
    found = records.usage(tmp_path, dict(engine='codex'))
    assert found['input_tokens'] is None and found['gaps'] == ['codex thread C has a rollout but no trace']


def test_unread_bundles_and_unfinished_inferences_are_gaps_and_unread_bundles_stay(tmp_path):
    codex_cell(tmp_path)
    trace_bundle(tmp_path, 'R', [('O', 100, 10, 1), ('C', 5, 1, 1), ('O', 90, None, 2)])  # the last never completed
    for name, manifest, log in (('trace-x-S', {'schema_version': 9}, 'x'), ('trace-x-T', {'schema_version': 3, 'raw_event_log': 't'}, '')):
        (tmp_path / 'cell/trace' / name).mkdir()
        (tmp_path / 'cell/trace' / name / 'manifest.json').write_text(json.dumps(manifest))
        (tmp_path / 'cell/trace' / name / 't').write_text(log)
    found = records.usage(tmp_path, dict(engine='codex'))
    assert found['input_tokens'] is None and len(found['gaps']) == 3
    assert 'has no completed usage record' in found['gaps'][0] and "ValueError('no events')" in found['gaps'][2]
    records.reduce(tmp_path)
    assert sorted(p.name for p in (tmp_path / 'cell/trace').iterdir()) == ['trace-x-S', 'trace-x-T']
    assert records.usage(tmp_path, dict(engine='codex')) == found


def test_claude_without_a_transcript_is_a_gap_and_a_launch_without_a_session_is_nothing(tmp_path):
    codex_cell(tmp_path)
    trace_bundle(tmp_path, 'R', [('O', 100, 10, 1), ('C', 5, 1, 1)], events=[
        ('tool_call_runtime_started', {}, {'command': ['/bin/sh', '-lc', 'codex exec -s read-only review']}),
        ('tool_call_runtime_started', {}, {'command': ['/bin/sh', '-lc', "git diff | claude -p --tools '' x"]})])
    plan = dict(engine='codex')
    assert records.usage(tmp_path, plan)['gaps'] == [] and records.candidates(tmp_path, plan)[1:] == []
    trace_bundle(tmp_path, 'Q', [('Q', 1, 1, 2)], events=[('tool_call_runtime_started', {}, {'command': [
        '/bin/sh', '-lc', "git diff | claude --tools '' --no-session-persistence -p x"]})])
    jsonl(tmp_path / 'home/.claude/projects/p/T.jsonl', [{'type': 'assistant', 'sessionId': 'T', 'timestamp': STAMP(3), 'message': {
        'id': 'm', 'model': 'claude-opus-5-5', 'usage': {'input_tokens': 5}, 'stop_reason': 'end_turn', 'content': [
            {'type': 'tool_use', 'id': 'b', 'name': 'Bash', 'input': {'command': "subprocess.run(['claude', '--no-session-persistence', '-p'])"}}]}}])
    gaps = records.usage(tmp_path, plan)['gaps']
    assert len(gaps) == 2 and all(g.startswith('claude started without a transcript') for g in gaps)


@pytest.mark.parametrize('text,invisible', [
    ("claude --no-session-persistence -p 'x'", True), ("claude -p --tools '' --no-session-persistence --bare", True),
    ("['claude', '-p', '--no-session-persistence']", True), ("claude -p 'x'", False),
    ("claude -p x; echo --no-session-persistence", False), ('codex exec --ephemeral review', False)])
def test_invisible_claude_pattern(text, invisible):
    assert bool(records.INVISIBLE.search(text)) is invisible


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
    assert decide.differences(table, 'D', 'A')['outcomes_tested'] == 0  # computed tests only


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
    assert decide.bounds(lambda n: n >= 22, [True] * 22 + [None, False]) is True
    assert decide.bounds(lambda n: n >= 22, [True] * 21 + [None, False]) == decide.NOT
    assert decide.bounds(lambda n: n >= 22, [True] * 20 + [None, False, False, False]) is False


def test_p6_checks_decide_when_every_completion_agrees():
    hl, h = [True] * 15 + [None], [True] * 16
    assert decide.bounds(lambda a, b: a >= b - 1, hl, h) is True
    assert decide.bounds(lambda a, b: a >= b - 1, [True] * 14 + [None, None], h) == decide.NOT


def test_stage_input_is_the_reviewers_own_and_after_edit_by_request_time(grade, tmp_path):
    codex_cell(tmp_path)
    trace_bundle(tmp_path, 'R', [('O', 100, 10, 1), ('C', 40, 4, 5), ('O', 150, 20, 7)])
    (tmp_path / 'copies/0').mkdir(parents=True)
    (tmp_path / 'copies/1').mkdir()
    (tmp_path / 'copies/0/manifest.json').write_text(json.dumps(manifest(0)))
    (tmp_path / 'copies/1/manifest.json').write_text(json.dumps(manifest(9, [('a', records.when(STAMP(6)))])))
    found = grade.cost(tmp_path, dict(usage=dict(input_tokens=290)), [dict(input=40)])
    assert (found['stage_input'], found['after_edit_input']) == (40, 150)
    assert grade.cost(tmp_path, dict(usage=dict(input_tokens=290)), [dict(input=40), dict(input=None)])['stage_input'] is None


def test_candidate_fields_are_bounded_each_on_its_own(tmp_path):
    jsonl(tmp_path / 'run/stdout', [{'type': 'system', 'subtype': 'init', 'session_id': 'S'}])
    said = lambda s, mid, content, agent=None: {'type': 'assistant', 'sessionId': 'S', 'agentId': agent, 'timestamp': STAMP(s),
                                                'message': {'id': mid, 'model': 'claude-opus-5-5', 'stop_reason': 'end_turn',
                                                            'content': content, 'usage': {'input_tokens': 50}}}
    jsonl(tmp_path / 'home/.claude/projects/p/S.jsonl', [
        said(1, 'm1', [{'type': 'tool_use', 'id': 'T', 'name': 'Agent', 'input': {'description': 'review', 'prompt': 'P' * 5000}}]),
        {'type': 'user', 'sessionId': 'S', 'timestamp': STAMP(2), 'toolUseResult': {'agentId': 'a1'}, 'message': {
            'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'T', 'content': 'Async agent launched'}]}}])
    jsonl(tmp_path / 'home/.claude/projects/p/S/subagents/agent-a1.jsonl', [said(3, 'm9', [{'type': 'text', 'text': 'A' * 5000 + 'END'}], 'a1')])
    [review] = records.candidates(tmp_path, dict(engine='claude'))
    assert (review['kind'], review['input'], review['launch']) == ('agent', 50, '{"description": "review"}')
    assert review['prompt'].startswith('P' * 1500) and review['answer'].endswith('END') and len(review['answer']) < 3100


def fault_cell(tmp_path, result=None, owner=True, watcher=True):
    """A cell folder as an attempt left it: result.json, the owner in the stream, watcher.json."""
    out = tmp_path / 'output' / 'c1'
    (out / 'run').mkdir(parents=True)
    (out / 'plan.json').write_text(json.dumps(dict(engine='codex')))
    jsonl(out / 'run/stdout', [{'type': 'thread.started', 'thread_id': 'O'}] if owner else [])
    if result is not None:
        (out / 'run/result.json').write_text(json.dumps(result))
    if watcher:
        (out / 'watcher.json').write_text('{}')
    return out


@pytest.mark.parametrize('message,why', [
    ('You\u2019ve hit your usage limit. Visit https://chatgpt.com/settings/usage', True),
    ('unexpected status 503 Service Unavailable', False)])
def test_an_ephemeral_reviewer_error_is_a_fault(tmp_path, message, why):
    out = fault_cell(tmp_path, dict(owner_status='EXITED_0', teardown='CLEAN'))
    trace_bundle(out, 'E', [('E', 5, 1, 1)], events=[('protocol_event_observed', {'event_type': 'error'},
                                                     {'type': 'error', 'message': message})])
    assert run.fault(out)[1] is why and run.fault(out)[0].startswith('account' if why else 'API outage')


@pytest.mark.parametrize('result,owner,watcher', [
    (dict(owner_status='EXITED_0', teardown='FAILED'), True, True), (dict(owner_status=None, teardown='CLEAN'), True, True),
    (dict(owner_status='EXITED_1', teardown='CLEAN'), False, True), (None, True, False)])
def test_not_a_finished_run_with_a_clean_teardown_is_a_fault(tmp_path, result, owner, watcher):
    why = run.fault(fault_cell(tmp_path, result, owner, watcher))
    assert why[0].startswith('not a finished owner run with a clean teardown') and why[1] is False
    assert run.fault(fault_cell(tmp_path / 'y', dict(owner_status='HANG_TIMEOUT', teardown='CLEAN'))) is None


def test_a_failed_account_request_is_an_account_fault_and_its_copy_goes(tmp_path, monkeypatch):
    (tmp_path / 'output').mkdir()
    monkeypatch.setattr(run, 'prepare_cell', lambda *args: (tmp_path / 'output/c1', {}))
    monkeypatch.setattr(run.prior, 'snapshot_auth', lambda runtime: (_ for _ in ()).throw(TimeoutError('read timed out')))
    with pytest.raises(run.Login, match='TimeoutError: read timed out'):
        run.attempt(dict(output=str(tmp_path / 'output'), scratch=str(tmp_path)), 'c1', 'D4', 'A', 'codex')
    assert not list(tmp_path.glob('auth-*'))


def fault_runtime(tmp_path, monkeypatch, steps):
    """attempt() replaced: each step raises its exception, or leaves a finished owner run with a clean teardown."""
    (tmp_path / 'output').mkdir(exist_ok=True)
    script = iter(steps)

    def attempt(runtime, name, task, arm, engine):
        out = fault_cell(tmp_path, dict(owner_status='EXITED_0', teardown='CLEAN'))
        step = next(script)
        if step:
            raise step
    monkeypatch.setattr(run, 'attempt', attempt)
    monkeypatch.setattr(run, 'grade', lambda out, plan, runtime: dict(status='GRADED'))
    monkeypatch.setattr(run.prior, 'prune', lambda out: None)
    return dict(output=str(tmp_path / 'output'))


def test_a_fault_stops_the_run_and_the_next_start_continues(tmp_path, monkeypatch):
    runtime = fault_runtime(tmp_path, monkeypatch, [run.Login('Codex login (codex_auth) last renewed 7.7 days ago'),
                                                    OSError('docker create failed'), None])
    line = run.run_cell(runtime, 'c1', 'D4', 'H', 'codex')
    assert 'archived as an account fault' in line and 'Renew that login' in line
    assert 'archived as an other fault' in run.run_cell(runtime, 'c1', 'D4', 'H', 'codex')
    assert run.run_cell(runtime, 'c1', 'D4', 'H', 'codex') is None
    verdict = json.loads((tmp_path / 'output/c1/verdict.json').read_text())
    assert verdict['status'] == 'GRADED' and [f['account'] for f in verdict['faults']] == [True, False]
    assert verdict['faults'][0]['usage']['input_tokens'] is None  # the owner never ran: nothing to count


def test_two_faults_not_caused_by_an_account_make_the_cell_missing(tmp_path, monkeypatch):
    runtime = fault_runtime(tmp_path, monkeypatch, [OSError('a'), run.Login('b'), RuntimeError('c')])
    for _ in range(3):
        assert run.run_cell(runtime, 'c1', 'D4', 'A', 'codex')
    assert run.run_cell(runtime, 'c1', 'D4', 'A', 'codex') is None
    verdict = json.loads((tmp_path / 'output/c1/verdict.json').read_text())
    assert verdict['status'] == 'MISSING' and [f['account'] for f in verdict['faults']] == [False, True, False]


def test_worker_stops_every_worker_after_a_fault_and_an_empty_queue_never_waits_for_disk(tmp_path, monkeypatch):
    monkeypatch.setattr(run.shutil, 'disk_usage', lambda path: pytest.fail('looked at the disk'))
    run.worker(dict(output=str(tmp_path)), [], threading.Lock(), threading.Event(), [])
    monkeypatch.setattr(run.shutil, 'disk_usage', lambda path: types.SimpleNamespace(free=5 * 2**30))
    monkeypatch.setattr(run, 'run_cell', lambda runtime, *row: f'{row[0]}: limit')
    queue, stop, stopped = [['c1', 'D4', 'A', 'codex'], ['c2', 'D4', 'A', 'codex']], threading.Event(), []
    run.worker(dict(output=str(tmp_path)), queue, threading.Lock(), stop, stopped)
    assert stopped == ['c1: limit'] and stop.is_set() and queue == [['c2', 'D4', 'A', 'codex']]


def test_start_refuses_with_a_container_then_cleans_and_archives(tmp_path, monkeypatch):
    runtime = dict(output=str(tmp_path / 'output'), scratch=str(tmp_path / 'scratch'))
    unfinished, finished = fault_cell(tmp_path, None), fault_cell(tmp_path / 'f', dict(owner_status='EXITED_0', teardown='CLEAN'))
    finished.rename(tmp_path / 'output/c2')
    (tmp_path / 'scratch/auth-c1-1').mkdir(parents=True)
    (tmp_path / 'scratch/auth-c1-1/codex.json').write_text('{}')
    mounts = [f'/devlyn-0231-x {tmp_path}/output/c1/cell /var/lib/docker/volumes/v']
    monkeypatch.setattr(run.subprocess, 'run', lambda argv, **k: subprocess.CompletedProcess(
        argv, 0, 'id1\n' if argv[1] == 'ps' else '\n'.join(mounts) + '\n', ''))
    assert '/devlyn-0231-x' in run.start(runtime) and unfinished.exists() and (tmp_path / 'scratch/auth-c1-1').exists()
    mounts = ['/e1-pg /var/lib/docker/volumes/pg']
    assert run.start(runtime) is None and not (tmp_path / 'scratch/auth-c1-1').exists()
    assert sorted(p.name for p in (tmp_path / 'output').iterdir()) == ['c1.fault-1', 'c2']  # c2 is graded at its turn


def test_one_run_per_runtime_root(tmp_path, monkeypatch):
    monkeypatch.setattr(run, 'start', lambda runtime: None)
    (tmp_path / 'output').mkdir()
    runtime, cells = tmp_path / 'runtime.json', tmp_path / 'cells.tsv'
    runtime.write_text(json.dumps(dict(output=str(tmp_path / 'output'))))
    cells.write_text('')
    with open(tmp_path / 'run.lock', 'w') as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert run.main(runtime, cells, 1) == 2
    assert run.main(runtime, cells, 1) == 0


def test_p4_reads_only_measured_cells_and_every_possible_count():
    assert decide.bounds(lambda n: 2 <= n <= 6, [None] * 12) == decide.NOT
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
    table = [cell(f'd{i}', 'D4', 'D', grade={'cost': {'stage_share': 0.15}}) for i in range(11)]
    runs = {c['name']: {'labels': [decide.NOT] if i == 10 else []} for i, c in enumerate(table)}
    found = decide.stage_cost(table, 'D', runs)
    assert (found['label'], found['readable'], found['incomplete']) == ('Cost confirmed, repair not seen in 10 runs', 10, ['d10'])
    runs['d10'] = {'labels': [decide.NOT, 'Stage did useful work']}
    assert decide.stage_cost(table, 'D', runs)['repairs'] == ['d10']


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
        name='c1', faults=[dict(reason='limit: claude limit result', account=True, usage=dict(input_tokens=5, output_tokens=1))],
        grade=dict(assessment=dict(complete=True, severe=0), assessment_failures=[{}]))])})
    lines = decide.text(result).splitlines()
    assert 'fault c1: limit: claude limit result account=True input=5 output=1' in lines
    assert 'assessor c1: complete=True severe=0, failed attempts 1' in lines

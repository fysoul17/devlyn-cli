"""Pure-logic tests of 0268: python3 -m pytest test_0268.py. No Docker, no model."""
import importlib.util
import json
import os
from pathlib import Path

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

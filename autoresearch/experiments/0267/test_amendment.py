"""Amendment 1 on reduced 2.1.332 records from c021. The driver exercises its real clear, reread and grading path."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('amend1_driver0267', HERE / 'driver.py')
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)
runner = driver.cell
cell = runner.cell_run
SONNET, OPUS = 'claude-sonnet-5-5', 'claude-opus-5-5'
PLAN = dict(config='claude', engine='claude', arm='B', model=OPUS, task='B5')
SESSION = 'a8a59637-77f7-4a02-a11d-54d9667514f7'
AGENT = 'aed15186dabfe77d4'
CALL = 'toolu_01NUDDN264CoMS9DcRJe8ubR'


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))


@pytest.fixture
def records():
    return json.loads((HERE / 'fixtures/cell/c021-agent.json').read_text())


def transcripts(out, records):
    project = out / 'home/.claude/projects/-cell-work'
    write_rows(out / 'run/stdout', records['stdout'])
    write_rows(project / f'{SESSION}.jsonl', records['owner'])
    sidechain = project / SESSION / 'subagents' / f'agent-{AGENT}.jsonl'
    write_rows(sidechain, records['sidechain'])
    return sidechain


@pytest.mark.parametrize('arm', ['A', 'B'])
def test_bound_agent_is_listed_once_in_either_arm(tmp_path, records, arm):
    transcripts(tmp_path, records)
    result = cell.identity(tmp_path, dict(PLAN, arm=arm))
    assert (result['status'], result['violations']) == ('MATCH', [])
    assert result['owner_chosen_subagents'] == [dict(agent_id=AGENT, requested_model='sonnet', tool_use_id=CALL,
                                                     models=[SONNET], input_tokens=26436, output_tokens=551)]


@pytest.mark.parametrize('case', ['no argument', 'wrong family', 'mixed family', 'unbound result', 'missing agent id',
                                  'wrong filename', 'child made the call', 'resume', 'ambiguous result', 'torn transcript'])
def test_unbound_or_wrong_family_is_not_excused(tmp_path, records, case):
    owner, result = records['owner']
    call = owner['message']['content'][0]
    if case == 'no argument':
        del call['input']['model']
    elif case == 'wrong family':
        for row in records['sidechain']:
            row['message']['model'] = 'claude-other-5-5'
        records['stdout'][2]['message']['model'] = 'claude-other-5-5'
    elif case == 'mixed family':
        records['sidechain'][0]['message']['model'] = OPUS
    elif case == 'unbound result':
        result['message']['content'][0]['tool_use_id'] = 'another-call'
    elif case == 'missing agent id':
        del result['toolUseResult']['agentId']
    elif case == 'child made the call':
        owner['isSidechain'] = True
    elif case == 'resume':
        call['input']['resume'] = AGENT
    elif case == 'ambiguous result':
        records['owner'].append(dict(result, toolUseResult=dict(agentId='another-agent')))
    path = transcripts(tmp_path, records)
    if case == 'wrong filename':
        path.rename(path.with_name('agent-someone-else.jsonl'))
    elif case == 'torn transcript':
        with path.open('a') as stream:
            stream.write('{"type":"assistant"')
    result = cell.identity(tmp_path, PLAN)
    observed = 'claude-other-5-5' if case == 'wrong family' else SONNET
    assert result['status'] == 'MISMATCH'
    assert not result['owner_chosen_subagents']
    assert f'claude session {SESSION} ran {observed}' in result['violations']
    assert f'claude owner ran {SONNET}' in result['violations']


@pytest.mark.parametrize('source', ['main transcript', 'main stream', 'unbound sibling', 'excess usage'])
def test_a_bound_agent_cannot_cover_other_sonnet_calls(tmp_path, records, source):
    if source == 'main transcript':
        records['owner'].append(dict(records['owner'][0], message=dict(id='other-message', model=SONNET)))
    elif source == 'main stream':
        records['stdout'][1]['message']['model'] = SONNET
    elif source == 'excess usage':
        records['stdout'][-1]['modelUsage'][SONNET]['outputTokens'] += 1
    path = transcripts(tmp_path, records)
    if source == 'unbound sibling':
        write_rows(path.with_name('agent-second.jsonl'), [dict(records['sidechain'][0], agentId='second')])
    result = cell.identity(tmp_path, PLAN)
    assert (result['status'], len(result['owner_chosen_subagents'])) == ('MISMATCH', 1)
    assert f'claude owner ran {SONNET}' in result['violations']
    assert (f'claude session {SESSION} ran {SONNET}' in result['violations']) == (
        source != 'main stream')


@pytest.mark.parametrize(('missing', 'envelope_output', 'readable_output'), [
    ('input_tokens', 552, 551), ('stop_reason', 999999, None), ('non-int input', 999999, 551),
    ('output_tokens', 551, None), ('conflicting terminal blocks', 551, None)])
def test_incomplete_child_cannot_exempt_either_violation(tmp_path, records, missing, envelope_output, readable_output):
    message = records['sidechain'][0]['message']
    if missing == 'stop_reason':
        del message['stop_reason']
    elif missing == 'non-int input':
        message['usage']['input_tokens'] = '2'
    elif missing == 'conflicting terminal blocks':
        records['sidechain'][1]['message']['usage']['output_tokens'] = 421
    else:
        del message['usage'][missing]
    records['stdout'][-1]['modelUsage'][SONNET]['outputTokens'] = envelope_output
    transcripts(tmp_path, records)
    result = cell.identity(tmp_path, PLAN)
    assert result['status'] == 'MISMATCH'
    assert set(result['violations']) == {f'claude owner ran {SONNET}', f'claude session {SESSION} ran {SONNET}'}
    assert result['owner_chosen_subagents'][0]['output_tokens'] == readable_output


@pytest.mark.parametrize('case', ['missing cache counter', 'boolean output', 'missing model', 'invalid alias'])
def test_incomplete_envelope_cannot_exempt_session(tmp_path, records, case):
    usage = records['stdout'][-1]['modelUsage']
    if case == 'missing cache counter':
        usage[SONNET]['inputTokens'] = 999999
        del usage[SONNET]['cacheCreationInputTokens']
    elif case == 'boolean output':
        usage[SONNET]['outputTokens'] = True
    elif case == 'missing model':
        del usage[SONNET]
    else:
        usage[SONNET + '[1m]'] = None
    transcripts(tmp_path, records)
    result = cell.identity(tmp_path, PLAN)
    assert result['status'] == 'MISMATCH'
    assert f'claude session {SESSION} ran {SONNET}' in result['violations']
    if case != 'missing model':
        assert f'claude owner ran {SONNET}' in result['violations']


@pytest.mark.parametrize(('output', 'alias_output', 'alias_input', 'status'), [
    (400, 400, 0, 'MISMATCH'), (551, 1, 0, 'MISMATCH'), (400, 151, 1, 'MISMATCH'), (400, 151, 0, 'MATCH')])
def test_normalized_envelope_sums(tmp_path, records, output, alias_output, alias_input, status):
    usage = records['stdout'][-1]['modelUsage']
    usage[SONNET]['outputTokens'] = output
    usage[SONNET + '[1m]'] = dict(inputTokens=alias_input, outputTokens=alias_output,
                                  cacheReadInputTokens=0, cacheCreationInputTokens=0)
    transcripts(tmp_path, records)
    result = cell.identity(tmp_path, PLAN)
    assert result['status'] == status
    assert set(result['violations']) == ({f'claude owner ran {SONNET}', f'claude session {SESSION} ran {SONNET}'}
                                         if status == 'MISMATCH' else set())


@pytest.mark.parametrize('shared_id', [False, True])
def test_two_bound_children_must_account_for_distinct_messages(tmp_path, records, shared_id):
    owner, result = records['owner']
    call = owner['message']['content'][0]
    records['owner'] += [
        dict(owner, message=dict(owner['message'], content=[dict(call, id='call-2')])),
        dict(result, message=dict(content=[dict(type='tool_result', tool_use_id='call-2')]),
             toolUseResult=dict(status='completed', agentId='second'))]
    first = records['sidechain'][0]
    message = dict(first['message'])
    if not shared_id:
        message['id'] = 'distinct-message'
    records['stdout'][-1]['modelUsage'][SONNET]['outputTokens'] += message['usage']['output_tokens']
    path = transcripts(tmp_path, records)
    write_rows(path.with_name('agent-second.jsonl'), [dict(first, agentId='second', message=message)])
    identity = cell.identity(tmp_path, PLAN)
    assert len(identity['owner_chosen_subagents']) == 2
    assert identity['status'] == ('MISMATCH' if shared_id else 'MATCH')
    assert set(identity['violations']) == ({f'claude owner ran {SONNET}', f'claude session {SESSION} ran {SONNET}'}
                                           if shared_id else set())
    assert [c['output_tokens'] for c in identity['owner_chosen_subagents']] == (
        [None, None] if shared_id else [551, 129])


@pytest.mark.parametrize('in_envelope', [True, False])
def test_stream_only_model_on_bound_call_is_not_exempt(tmp_path, records, in_envelope):
    model = 'claude-sonnet-4-6'
    records['stdout'][2]['message']['model'] = model
    if in_envelope:
        usage = records['stdout'][-1]['modelUsage']
        usage[model] = dict(usage[SONNET])
    transcripts(tmp_path, records)
    result = cell.identity(tmp_path, PLAN)
    assert (result['status'], result['violations']) == ('MISMATCH', [f'claude owner ran {model}'])


@pytest.mark.parametrize('model', [OPUS, 'claude-haiku-5-5'])
@pytest.mark.parametrize('unbound', [False, True])
def test_registered_and_internal_children_follow_existing_rule(tmp_path, records, model, unbound):
    if unbound:
        records['owner'].pop()  # no tool result binding
        records['owner'][0]['message']['content'][0]['input']['model'] = model.split('-')[1]
    for row in [*records['sidechain'], records['stdout'][2]]:
        row['message']['model'] = model
    usage = records['stdout'][-1]['modelUsage']
    usage[model] = usage.pop(SONNET)
    transcripts(tmp_path, records)
    result = cell.identity(tmp_path, PLAN)
    assert (result['status'], result['violations'], result['owner_chosen_subagents']) == ('MATCH', [], [])


@pytest.mark.parametrize('case', ['match', 'mismatch', 'assertion fails', 'raw evidence changed', 'snapshot changed',
                                  'caller changed', 'prompt changed', 'caller changed during hold',
                                  'snapshot changed during hold', 'checks changed during hold', 'unchanged during hold',
                                  'git changed during hold', 'seal changed during hold', 'extra snapshot entry during hold',
                                  'snapshot mode changed during hold', 'image changed during hold',
                                  'checks changed after assessor failure', 'legacy hold without digests'])
def test_cleared_identity_stop_gets_one_outcome(tmp_path, records, monkeypatch, case):
    root = tmp_path
    name = 'c001-B5-claude-A-r1'
    out = root / 'output' / name
    plan = dict(PLAN, arm='A', name=name)
    if case == 'mismatch':
        del records['owner'][0]['message']['content'][0]['input']['model']
    records['stdout'][0].update(plugins=[], mcp_servers=[])
    transcripts(out, records)
    (out / 'run/stderr').write_text('devlyn: unexpected\n' if case == 'assertion fails' else '')
    old_identity = cell.legacy.identity(out, plan)
    assert old_identity['status'] == 'MISMATCH'
    original_result = json.dumps(dict(identity=old_identity))
    (out / 'run/result.json').write_text(original_result)
    work = out / 'cell/work'
    work.mkdir(parents=True)
    subprocess.run(['git', 'init', '-q', str(work)], check=True)
    (work / 'source').write_text('submitted')
    (out / 'plan.json').write_text(json.dumps(plan))
    caller = out / 'harness/caller.json'
    caller.parent.mkdir()
    caller.write_text(json.dumps(dict(requirements=['original'])))
    (out / 'baseline.json').write_text(json.dumps(dict(caller_sha256=runner.digest(caller))))
    (out / 'prompt.txt').write_text('original prompt')
    selected = dict(kind='anchor', path='cell/work')
    runner.locate.materialize(out, selected)
    (out / 'snapshot').chmod(0o755)
    (out / 'checks.json').write_text(json.dumps(dict(changed=['source'], scope_violations=[])))
    instructions = root / 'instructions.seal.json'
    instructions.write_text(json.dumps(dict(qualification=dict(status='PASS'), forms=dict(claude={'arm': 'B'}),
                                            launch=dict(claude=dict(B5={'arm': 'B'})))))
    (out / 'seal.json').write_text(json.dumps(dict(
        cell={f: runner.digest(out / f) for f in ('plan.json', 'baseline.json', 'prompt.txt')}, venue=dict(account=['original']),
        instructions_seal_sha256=runner.digest(instructions))))
    sealed, failures = runner.seal_after_teardown(out)
    assert not failures
    record = dict(cell=name, task='B5', arm='A', config='claude', owner_ran=True, owner_status='EXITED_0',
                  teardown='CLEAN', snapshot=selected, scope_violations=[], usage='COMPLETE', input_tokens=136732,
                  output_tokens=2472, identity=old_identity, evidence_manifest_sha256=sealed,
                  status='STOP', reason='model identity mismatch')
    verdict = out.parent / f'verdict-{name}.json'
    runner.write_verdict(verdict, record)
    original_sha = runner.digest(verdict)
    runtime = root / 'runtime.json'
    runtime.write_text(json.dumps(dict(output=str(out.parent), image='sha256:original', lane='claude',
                                       renewal_lock=str(root / 'renewal.lock'),
                                       check_lock=str(root / 'check.lock'), caps=dict(seven_day=95, five_hour=95))))
    slots = [[name, 'B5', 'A', 'claude']]
    lane = driver.Driver(runtime, slots)
    monkeypatch.setattr(runner, 'run', Mock(side_effect=AssertionError('owner redispatched')))
    monkeypatch.setattr(lane, 'ready', Mock(side_effect=AssertionError('wait before latch')))
    amendment = HERE / 'amendment-1.md'
    for invalid in (dict(cell='other', amendment=str(amendment), verdict_sha256=original_sha),
                    dict(cell=name, amendment=str(amendment), verdict_sha256='old'),
                    dict(cell=name, verdict_sha256=original_sha)):
        lane.state.setdefault('cleared_latches', []).append(invalid)
        assert lane.identity_amendment(name, record) is None
    # Use the authentic pre-clear state for the two-lane stop and restart.
    del lane.state['cleared_latches']
    with pytest.raises(driver.Stopped, match='harm latch'):
        lane.run()
    assert runner.digest(verdict) == original_sha
    lane.clear_latch(amendment)
    assert runner.digest(verdict) == original_sha
    lane.lock.close()
    lane = driver.Driver(runtime, slots)
    monkeypatch.setattr(lane, 'ready', Mock(return_value=True))
    lane.approved_account = ['current']
    lane.approved_codex = b'checked for identity recovery'
    monkeypatch.setattr(runner, 'assessment_snapshot', Mock(return_value=(dict(account=['current']), None)))
    checks = dict(product_check_pass=not case.startswith('checks changed'), adjudication_needed=False,
                  scope_violations=[], oracle=['full deterministic checks'])
    def evaluate(out, _runtime):
        (out / 'checks.json').write_text(json.dumps(checks))
        return checks
    monkeypatch.setattr(runner.check, 'check', Mock(side_effect=evaluate))
    assessments = [dict(complete=True, severe=0, exit_code=0)] * 2
    monkeypatch.setattr(runner.assess, 'assess', Mock(return_value=assessments))
    retry = 'during hold' in case or case in ('checks changed after assessor failure', 'legacy hold without digests')
    if retry:
        if case == 'checks changed after assessor failure':
            runner.assess.assess.side_effect = RuntimeError('fixture fault')
            reason = 'assessment failed: fixture fault'
        else:
            runner.assessment_snapshot.return_value = (None, 'token expiry')
            reason = 'assessment held: token expiry'
        mask = os.umask(0o077)  # the restart rebuilds directories under a different umask
        try:
            assert not lane.dispatch(slots[0])
        finally:
            os.umask(mask)
        assert json.loads(verdict.read_text())['reason'] == reason
        runner.check.check.assert_called_once()
        runner.check.check.reset_mock()
        assert runner.assess.assess.call_count == int(case == 'checks changed after assessor failure')
        runner.assess.assess.reset_mock(side_effect=True)
        runner.assessment_snapshot.return_value = (dict(account=['current']), None)
        held_sha = runner.digest(verdict)
    if case == 'raw evidence changed':
        (out / 'run/stdout').write_text('')
    elif case in ('snapshot changed', 'snapshot changed during hold'):
        (out / 'snapshot/source').write_text('different')
    elif case == 'snapshot mode changed during hold':
        (out / 'snapshot').chmod(0o700)
    elif case == 'extra snapshot entry during hold':
        (out / 'snapshot/.devlyn/checks-final').mkdir(parents=True)
        (out / 'snapshot/.devlyn/checks-final/result').write_text('different assessor packet')
    elif case.startswith('checks changed'):
        (out / 'checks.json').write_text(json.dumps(dict(checks, product_check_pass=True)))
    elif case == 'git changed during hold':
        with (work / '.git/config').open('a') as stream:
            stream.write('# changed\n')
    elif case == 'seal changed during hold':
        path = out / 'seal.json'
        path.write_text(json.dumps(dict(json.loads(path.read_text()), venue=dict(account=['other']))))
    elif case == 'image changed during hold':
        runtime.write_text(json.dumps(dict(json.loads(runtime.read_text()), image='sha256:different')))
    elif case == 'legacy hold without digests':
        held = json.loads(verdict.read_text())
        held.pop('amendment_grading_sha256', None)
        runner.write_verdict(verdict, held)
    elif case == 'prompt changed':
        (out / 'prompt.txt').write_text('different prompt')
    elif case in ('caller changed', 'caller changed during hold'):
        caller.write_text(json.dumps(dict(requirements=['different'])))
    success = case in ('match', 'unchanged during hold')
    if success:
        lane.run()
        lane.run()  # a restart skips the finished slot
        assert runner.check.check.call_count == int(not retry)
        runner.assess.assess.assert_called_once()
        runner.assessment_snapshot.assert_called()
        assert all(call.args[1] == lane.approved_codex for call in runner.assessment_snapshot.call_args_list)
        lane.ready.assert_called_once_with(1500, None, None)
    else:
        with pytest.raises(driver.Stopped):
            lane.run()
        assert lane.state['harm_latch']['verdict_sha256'] == runner.digest(verdict) != original_sha
        if retry:
            assert held_sha != runner.digest(verdict)
        runner.check.check.assert_not_called()
        runner.assess.assess.assert_not_called()
    final = json.loads(verdict.read_text())
    assert final['amendment'] == dict(cell=name, amendment=str(amendment), verdict_sha256=original_sha)
    assert (final['usage'], final['input_tokens'], final['output_tokens']) == ('COMPLETE', 136732, 2472)
    assert (out / 'run/result.json').read_text() == original_result
    assert runner.digest(out / 'evidence.manifest.json') == sealed
    archives = list(out.parent.glob('*.stop-*'))
    assert len(archives) == int(success and retry)
    if archives:
        assert runner.digest(archives[0]) == held_sha
    if success:
        assert (final['status'], final['identity']['status'], final['assessments']) == ('COMPLETE', 'MATCH', assessments)
        assert final['oracle'] == checks['oracle']
        assert 'reason' not in final
    else:
        assert final['status'] == 'STOP'
        assert {'mismatch': 'model identity mismatch', 'assertion fails': 'instruction assertion:',
                'raw evidence changed': 'amendment evidence:', 'snapshot changed': 'amendment evidence:',
                'caller changed': 'harness/caller.json differs from its sealed baseline',
                'caller changed during hold': 'harness/caller.json differs from its sealed baseline',
                'prompt changed': 'prompt.txt differs from its seal'}.get(case, 'amendment evidence:') in final['reason']
    runner.run.assert_not_called()
    lane.lock.close()

"""0.169.1 SMOKE evidence, projected by field allowlist. Omitted events are removed and seq renumbered.
Retain every completed inference, both configured seats, native ancestry and final per-thread counters. The
first request keeps only model and reasoning. Neither fixture contains prompts, tool results or account data.
"""
import json
from pathlib import Path

import pytest

import instructions
import reviews
import run_cell

FIX = Path(__file__).parent / 'fixtures/usage'
TOTALS = {'A': (118073, 89728, 0, 761, 27), 'B': (205706, 170496, 0, 1071, 72)}
COUNTERS = ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens', 'output_tokens', 'reasoning_output_tokens')


def jsonl(path, rows):
    path.write_text(''.join(json.dumps(r) + '\n' for r in rows))


@pytest.fixture(params=['A', 'B'])
def smoke(tmp_path, request):
    arm = request.param
    data = json.loads((FIX / f'smoke-codex-{arm}-v2.json').read_text())
    manifest = data['manifest']
    out = tmp_path / f'smoke-codex-{arm}'
    trace = out / 'cell/trace' / f'trace-{manifest["trace_id"]}-{manifest["rollout_id"]}'
    (trace / 'payloads').mkdir(parents=True)
    (trace / 'manifest.json').write_text(json.dumps(manifest))
    jsonl(trace / 'trace.jsonl', data['events'])
    for path, body in data['payloads'].items():
        (trace / path).write_text(json.dumps(body))
    sessions = out / 'home/.codex/sessions'
    sessions.mkdir(parents=True)
    for name, rows in data['sessions'].items():
        jsonl(sessions / name, rows)
    (out / 'run').mkdir()
    jsonl(out / 'run/stdout', data['stdout'])
    plan = dict(engine='codex', config='codex', model='gpt-6.2-astra', arm=arm)
    (out / 'plan.json').write_text(json.dumps(plan))
    return out, plan, trace, data


def test_smoke_readers(smoke):
    out, plan, _, data = smoke
    used = run_cell.usage.record(out)
    totals = dict(zip(COUNTERS, TOTALS[plan['arm']]))
    assert used == dict(completeness='COMPLETE', input_tokens=totals['input_tokens'],
                        output_tokens=totals['output_tokens'], gaps=[], codex={'gpt-6.2-astra': totals}, claude={})
    owner = data['manifest']['root_thread_id']
    child, = (s[0]['payload']['id'] for s in data['sessions'].values() if s[0]['payload'].get('parent_thread_id') == owner)
    identity = run_cell.cell_run.identity(out, plan)
    assert identity['status'] == identity['owner'] == 'MATCH'
    assert identity['gaps'] == identity['violations'] == identity['owner_launched_sessions'] == []
    assert identity['codex_seats'] == {owner: ['owner', 'gpt-6.2-astra', 'xhigh'], child: ['child', 'gpt-6.2-astra', 'xhigh']}
    assert instructions.first_owner_request(out) == data['payloads']['payloads/4.json']
    census = reviews.census(out, 'codex', {})
    assert census['complete_transcript'] and set(census['calls']) == {child}
    assert census['calls'][child]['started'] and census['reviewed'] is None
    assert reviews.census(out, 'codex', {child: True})['starts'] == 1


@pytest.mark.parametrize('seat', ['owner', 'child'])
@pytest.mark.parametrize('field,wrong', [('model', 'gpt-6-sol'), ('reasoning_effort', 'high'), ('inference', 'gpt-6-sol')])
def test_tampered_seat_or_inference_fails_identity(smoke, seat, field, wrong):
    out, plan, trace, data = smoke
    owner = data['manifest']['root_thread_id']
    for row in data['events']:
        p = row['payload']
        if field == 'inference' and p['type'] == 'inference_started' and (p['thread_id'] == owner) == (seat == 'owner'):
            p['model'] = wrong
            jsonl(trace / 'trace.jsonl', data['events'])
            break
        if field != 'inference' and p.get('event_type') == 'session_configured':
            ref = p['event_payload']['path']
            body = data['payloads'][ref]
            if (body['thread_id'] == owner) == (seat == 'owner'):
                (trace / ref).write_text(json.dumps({**body, field: wrong}))
                break
    else:
        pytest.fail(f'missing real {seat} evidence for {field}')
    identity = run_cell.cell_run.identity(out, plan)
    assert identity['status'] == 'MISMATCH'
    assert any(wrong in reason for reason in identity['violations'])


@pytest.mark.parametrize('carrier', ['manifest', 'event'])
def test_unknown_schema_is_a_gap(smoke, carrier):
    out, plan, trace, data = smoke
    if carrier == 'manifest':
        (trace / 'manifest.json').write_text(json.dumps({**data['manifest'], 'schema_version': 3}))
    else:
        data['events'][0]['schema_version'] = 3
        jsonl(trace / 'trace.jsonl', data['events'])
    used = run_cell.usage.record(out)
    assert used['completeness'] == 'PARTIAL' and used['codex'] == {}
    assert any('schema 3' in gap for gap in used['gaps'])
    assert run_cell.cell_run.identity(out, plan)['status'] == 'UNVERIFIED'
    with pytest.raises(ValueError, match='schema 3'):
        instructions.first_owner_request(out)


def test_unclosed_schema_two_counts_only_a_lower_bound(smoke):
    out, _, trace, data = smoke
    assert data['events'][-1]['payload']['type'] == 'recording_completed'
    jsonl(trace / 'trace.jsonl', data['events'][:-1])
    used = run_cell.usage.record(out)
    assert used['completeness'] == 'PARTIAL' and used['input_tokens'] > 0
    assert any('recording did not complete' in gap for gap in used['gaps'])


def test_unknown_bundle_alongside_known_usage(smoke):
    out, plan, trace, _ = smoke
    foreign = trace.parent / 'trace-future'
    foreign.mkdir()
    (foreign / 'manifest.json').write_text('{"schema_version":3}')
    used = run_cell.usage.record(out)
    assert used['completeness'] == 'PARTIAL'
    assert (used['input_tokens'], used['output_tokens']) == (TOTALS[plan['arm']][0], TOTALS[plan['arm']][3])
    assert len(used['gaps']) == 1 and 'trace-future: trace schema 3' in used['gaps'][0]


def test_missing_response_preserves_other_inferences(smoke):
    out, plan, trace, data = smoke
    first = next(r['payload'] for r in data['events'] if r['payload']['type'] == 'inference_completed')
    ref = first['response_payload']['path']
    (trace / ref).unlink()
    used = run_cell.usage.record(out)
    assert used['completeness'] == 'PARTIAL'
    assert used['input_tokens'] == TOTALS[plan['arm']][0] - data['payloads'][ref]['token_usage']['input_tokens']
    assert any(first['inference_call_id'] in gap for gap in used['gaps'])

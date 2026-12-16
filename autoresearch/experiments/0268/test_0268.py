"""Pure-logic tests of 0268: python3 -m pytest test_0268.py. No Docker, no model."""
from compression import zstd
import fcntl
import importlib
import json
import os
from pathlib import Path
import struct
import subprocess
import threading
import types

import pytest

import decide
import generate_cells
import records
import run

HERE = Path(__file__).resolve().parent


@pytest.fixture(scope='module')
def grade(tmp_path_factory):
    runtime = tmp_path_factory.mktemp('rt') / 'runtime.json'
    runtime.write_text(json.dumps(dict(output=str(runtime.parent / 'output'), image='none')))
    os.environ['NX01_0267_RUNTIME'] = str(runtime)  # 0267's judge reads it at import
    return importlib.import_module('grade')


def jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(r) + '\n' for r in rows))


class Trace:
    """One schema 3 bundle as Codex 0.177.3 writes it: events in trace.jsonl, payloads in one zstd shard."""

    def __init__(self, cell, rollout):
        self.folder, self.rows, self.shard, self.responses = cell / 'cell/trace' / f'trace-x-{rollout}', [], [], 0

    def ref(self, data):
        key, blob = f'raw_payload:{len(self.shard)}', json.dumps(data).encode()
        self.shard.append(struct.pack('<HQ', len(key), len(blob)) + key.encode() + blob)
        return {'raw_payload_id': key, 'kind': {'type': 'x'}, 'shard': 1}

    def event(self, thread=None, **payload):
        self.rows.append(dict(schema_version=3, seq=len(self.rows) + 1, wall_time_unix_ms=0, thread_id=thread, payload=payload))
        return self

    def thread(self, tid, parent=None, task=None):
        source = {'subagent': {'thread_spawn': {'parent_thread_id': parent}}} if parent else 'exec'
        self.event(None, type='thread_started', thread_id=tid, metadata_payload=self.ref(dict(task_name=task, session_source=source)))
        return self.event(tid, type='codex_turn_started', codex_turn_id=f'turn-{tid}', thread_id=tid)

    def call(self, thread, spent, items=(), issued=(), previous=None, failed=None, model='gpt-6.3-astra', effort='xhigh'):
        """One inference: spent None leaves it unfinished; failed records inference_failed. Returns its response id."""
        cid, self.responses = f'inf-{len(self.rows)}', self.responses + 1
        self.event(thread, type='inference_started', inference_call_id=cid, thread_id=thread, model=model,
                   request_payload=self.ref(dict(previous_response_id=previous, reasoning={'effort': effort}, input=list(items))))
        if failed:
            self.event(thread, type='inference_failed', inference_call_id=cid, error=failed, partial_response_payload=None)
        elif spent is not None:
            self.event(thread, type='inference_completed', inference_call_id=cid, response_id=f'r{self.responses}',
                       response_payload=self.ref(dict(token_usage=dict(input_tokens=spent, output_tokens=1),
                                                      output_items=[dict(type='function_call', call_id=k) for k in issued])))
        return f'r{self.responses}'

    def tool(self, thread, call_id, said, name='exec_command'):
        return self.event(thread, type='tool_call_started', tool_call_id='t' + call_id, model_visible_call_id=call_id,
                          requester={'type': 'model'}, invocation_payload=self.ref(dict(
                              tool_name=name, payload={'type': 'function', 'arguments': said})))

    def code_cell(self, thread, call_id, source, *nested):
        """A code cell (exec): its source, then the tool calls it makes, linked to it by its runtime cell id."""
        self.tool(thread, call_id, source, name='exec').event(thread, type='code_cell_started', runtime_cell_id='cell' + call_id,
                                                               model_visible_call_id=call_id)
        for command in nested:
            self.event(thread, type='tool_call_started', tool_call_id='t' + command, requester={
                'type': 'code_cell', 'runtime_cell_id': 'cell' + call_id}, invocation_payload=self.ref(dict(
                    tool_name='exec_command', payload={'type': 'function', 'arguments': command})))
        return self

    def protocol(self, kind, data):
        return self.event(None, type='protocol_event_observed', event_type=kind, event_payload=self.ref(data))

    def write(self):
        (self.folder / 'payloads').mkdir(parents=True)
        (self.folder / 'manifest.json').write_text(json.dumps(dict(schema_version=3, raw_event_log='trace.jsonl', payloads_dir='payloads')))
        jsonl(self.folder / 'trace.jsonl', self.rows)
        (self.folder / 'payloads/000001.zst').write_bytes(zstd.compress(b''.join(self.shard)))


def said(role, words, kind='message'):
    return dict(type=kind, role=role, content=[dict(type='input_text', text=words)])


def output(call_id, chars):
    return dict(type='custom_tool_call_output', call_id=call_id, output=[dict(type='input_text', text='x' * chars)])


def owner_stream(out, owner='O', stderr=''):
    jsonl(out / 'run/stdout', [{'type': 'thread.started', 'thread_id': owner}])
    (out / 'run/stderr').write_text(stderr)


def cell_with_sessions(tmp_path):
    """Owner O spawns child C (encrypted task), and an ephemeral codex exec E runs in a bundle of its own."""
    owner_stream(tmp_path)
    trace = Trace(tmp_path, 'R').thread('O').thread('C', parent='O', task='tests')
    trace.call('O', 100, [said('user', '<environment_context>x'), said('user', 'Fix the bug.')], issued=['k1'])
    trace.tool('O', 'k1', json.dumps(dict(task_name='tests', message='gAAAAABsecret')), name='spawn_agent')
    trace.call('C', 40, [dict(type='agent_message', content=[dict(type='input_text', text='NEW_TASK\n'),
                                                             dict(type='encrypted_content', encrypted_content='gAAAA')])])
    trace.call('O', 150, [output('k1', 20)], previous='r1')
    trace.protocol('turn_complete', dict(turn_id='turn-C', last_agent_message='Tests written.')).write()
    ephemeral = Trace(tmp_path, 'E').thread('E')
    ephemeral.call('E', 30, [said('user', 'Review the diff.')])
    ephemeral.write()


def test_usage_counts_every_traced_session_once(tmp_path):
    cell_with_sessions(tmp_path)
    trace = records.read(tmp_path)
    assert records.usage(trace, 'O') == dict(input_tokens=320, output_tokens=4, calls=4, complete=True, gaps=[])
    child, ephemeral = trace['threads']['C'], trace['threads']['E']
    assert (child['parent'], child['task'], child['prompt'], child['answer']) == ('O', 'tests', 'NEW_TASK\n<encrypted>', 'Tests written.')
    assert (ephemeral['prompt'], trace['threads']['O']['prompt']) == ('Review the diff.', 'Fix the bug.')


def test_gaps_leave_a_lower_bound(tmp_path):
    owner_stream(tmp_path)
    trace = Trace(tmp_path, 'R').thread('O')
    trace.call('O', 100)
    trace.call('O', None)  # the watchdog cut it: neither completed nor failed
    trace.write()
    for name, manifest, log in (('trace-x-S', {'schema_version': 2, 'raw_event_log': 't'}, 'x'),
                                ('trace-x-T', {'schema_version': 3, 'raw_event_log': 't'}, '')):
        (tmp_path / 'cell/trace' / name).mkdir()
        (tmp_path / 'cell/trace' / name / 'manifest.json').write_text(json.dumps(manifest))
        (tmp_path / 'cell/trace' / name / 't').write_text(log)
    (tmp_path / 'home/.codex/sessions').mkdir(parents=True)
    (tmp_path / 'home/.codex/sessions/rollout-2026-12-16T05-22-54-01a27d4d-b1ca-7e92-a44c-3d05fd42594b.jsonl').write_text('')
    found = records.read(tmp_path)
    usage = records.usage(found, 'O')
    assert (usage['input_tokens'], usage['complete'], len(usage['gaps'])) == (100, False, 4)
    assert "ValueError('schema 2')" in usage['gaps'][0] and "ValueError('no events')" in usage['gaps'][1]
    assert usage['gaps'][2:] == ['thread 01a27d4d-b1ca-7e92-a44c-3d05fd42594b has a rollout but no trace', 'a call of O has no usage record']
    assert records.usage(found, 'X')['gaps'][-2] == 'owner X not in the trace'


def test_a_bundle_the_watchdog_cut_keeps_what_it_holds(tmp_path):
    owner_stream(tmp_path)
    trace = Trace(tmp_path, 'R').thread('O')
    trace.call('O', 100, [said('user', 'Fix it.')], previous=trace.call('O', 50, [said('user', 'Fix it.')]))
    trace.call('O', 200)
    trace.write()
    packer, step = zstd.ZstdCompressor(), zstd.ZstdCompressor.FLUSH_BLOCK  # Codex streams its shard block by block
    kept, lost = b''.join(packer.compress(r, step) for r in trace.shard[:-2]), packer.compress(b''.join(trace.shard[-2:]), step)
    (trace.folder / 'payloads/000001.zst').write_bytes(kept + lost[:len(lost) // 2])
    with (trace.folder / 'trace.jsonl').open('ab') as log:  # the watchdog cut inside a character
        log.write('{"schema_version": 3, "seq": 99, "payload": "it’'.encode()[:-1])
    found = records.read(tmp_path)
    assert records.usage(found, 'O') == dict(input_tokens=150, output_tokens=2, calls=3, complete=False, gaps=[
        'trace trace-x-R cut: its event log and 2 payloads lost', 'a call of O has no usage record'])
    plan = dict(arm='A', model='gpt-6.3-astra', effort='xhigh', skill=None)
    assert records.treatment(tmp_path, plan, found)['proved'] and not records.failures(tmp_path, found)


def fault_cell(tmp_path, result=dict(owner_status='EXITED_0', teardown='CLEAN', seconds=61.4), owner='O'):
    out = tmp_path / 'output' / 'c1'
    (out / 'run').mkdir(parents=True)
    (out / 'plan.json').write_text(json.dumps(dict(engine='codex')))
    jsonl(out / 'run/stdout', [{'type': 'thread.started', 'thread_id': owner}] if owner else [])
    if result is not None:
        (out / 'run/result.json').write_text(json.dumps(result))
    return out


STREAM_DISCONNECTED = ('stream disconnected before completion: IO error: peer closed connection without sending TLS '
                       'close_notify')  # c121 and c126 in the 0267 archive


@pytest.mark.parametrize('kind,account', [('failed', False), ('limit', True), ('outage', False), ('stream', True)])
def test_any_failed_model_call_in_any_session_is_a_fault_even_when_the_owner_finished(tmp_path, kind, account):
    out = fault_cell(tmp_path)
    trace = Trace(out, 'R').thread('O')
    if kind == 'failed':
        trace.call('O', None, failed=STREAM_DISCONNECTED)
    trace.call('O', 100)  # the owner went on and finished
    trace.write()
    if kind in ('limit', 'outage'):  # an ephemeral reviewer's session
        Trace(out, 'E').thread('E').protocol('error', dict(type='error', message='You’ve hit your usage limit. Visit x'
                                                           if kind == 'limit' else 'unexpected status 503 Service Unavailable')).write()
    if kind == 'stream':
        jsonl(out / 'run/stdout', [{'type': 'thread.started', 'thread_id': 'O'}, {'type': 'turn.failed', 'error': {
            'message': 'Your access token could not be refreshed: refresh_token_reused'}}])
    why = run.fault(out, records.read(out))
    assert why[1] is account and why[0].startswith('account' if account else 'failed model call')
    assert kind != 'failed' or 'stream disconnected' in why[0]


@pytest.mark.parametrize('result,owner,reason', [
    (dict(owner_status='EXITED_0', teardown='FAILED', teardown_error='container survived kill'), 'O', 'teardown FAILED'),
    (dict(owner_status='EXITED_NONZERO', teardown='CLEAN'), None, 'the owner did not start'),
    (None, 'O', 'teardown None')])
def test_an_owner_that_did_not_start_or_an_unproved_teardown_is_a_fault(tmp_path, result, owner, reason):
    out = fault_cell(tmp_path, result, owner)
    why, account = run.fault(out, records.read(out))
    assert why.startswith(reason) and account is False


def test_a_login_error_only_on_stderr_makes_the_fault_an_accounts(tmp_path):
    out = fault_cell(tmp_path, dict(owner_status='EXITED_NONZERO', teardown='CLEAN'), None)
    (out / 'run/stderr').write_text('ERROR: Your access token could not be refreshed: refresh_token_reused\n')
    assert run.fault(out, records.read(out)) == ('account: codex authentication (stderr)', True)
    finished = fault_cell(tmp_path / 'ok')  # stderr chooses the kind of a fault, never makes one
    (finished / 'run/stderr').write_text('ERROR: 401 Unauthorized from a plugin catalogue\n')
    assert run.fault(finished, records.read(finished)) is None


def test_a_call_the_watchdog_cut_is_no_fault_and_a_lower_bound(tmp_path):
    out = fault_cell(tmp_path, dict(owner_status='HANG_TIMEOUT', teardown='CLEAN'))
    trace = Trace(out, 'R').thread('O')
    trace.call('O', 100)
    trace.call('O', None)
    trace.write()
    found = records.read(out)
    assert run.fault(out, found) is None and records.usage(found, 'O')['complete'] is False


def h_owner(tmp_path):
    """An H owner: the injected full-resolve skill, calls the lead classes full-resolve, resume, run records, mixed and
    delivery, a compaction and a delivery whose output outgrows the next call's input; a child; one unfinished call."""
    owner_stream(tmp_path)
    trace = Trace(tmp_path, 'R').thread('O').thread('C', parent='O', task='t')
    skill = '<skill>\n<name>hehehe:full-resolve</name>\n' + 'B' * 359  # 400 characters
    r1 = trace.call('O', 1000, [said('user', 'Do it.'), said('user', skill)], issued=['k1'])
    trace.tool('O', 'k1', 'cat "$SKILLS/full-resolve/SKILL.md" /harness/caller.json')
    r2 = trace.call('O', 1200, [output('k1', 800)], issued=['k2'], previous=r1)
    trace.code_cell('O', 'k2', "store('s', '/h/hehehe/0.4.0/skills/resume/scripts')", 'node /s/run-state.mjs init')
    r3 = trace.call('O', 1500, [output('k2', 400)], issued=['k3'], previous=r2)
    trace.tool('O', 'k3', "cat > .hehehe/runs/x/done.md <<'EOF'")
    trace.call('O', 1600, [output('k3', 40)], issued=['k4'], previous=r3)
    trace.tool('O', 'k4', 'ls -la /h/hehehe/0.4.0')
    r5 = trace.call('O', 500, [said('user', 'summary of the work so far')], issued=['k5'])  # a compaction: no previous
    trace.tool('O', 'k5', 'git commit -am x')
    r6 = trace.call('O', 1000, [output('k5', 8000)], previous=r5)
    trace.call('O', None, previous=r6)
    trace.call('C', 300)
    trace.write()
    return records.read(tmp_path)


def test_breakdown_counts_each_input_token_once_by_the_leads_class(tmp_path):
    trace, labels = h_owner(tmp_path), {'1': 'full-resolve', '2': 'resume', '3': 'run records', '4': 'mixed', '5': 'delivery'}
    found = records.breakdown(trace, 'O', 'H', labels)
    assert found['classes'] == {'full-resolve': 1000 + 300 + 300 + 300, 'resume': 900 + 100 + 100, 'run records': 1100 + 10,
                                'mixed': 1190, 'delivery': 500 + 1000, 'other sessions': 300}
    assert found['input'] == 7100 == sum(found['classes'].values())
    assert records.breakdown(trace, 'O', 'H', dict(labels, **{'4': None})) is None  # calls 6 and 7 called no tool


def test_injected_text_keeps_its_class_and_a_needs_no_labels(tmp_path):
    owner_stream(tmp_path)
    trace = Trace(tmp_path, 'R').thread('O')
    message = dict(type='message', role='developer', content=[  # devlyn's part only, not the catalog beside it
        dict(type='input_text', text='The following Devlyn instructions are defaults' + 'x' * 354),
        dict(type='input_text', text='<skills_instructions>' + 'y' * 579)])
    r1 = trace.call('O', 1000, [message], issued=['k1'])
    plugin = 'exec_command: cat /home/p/.codex/plugins/cache/devlyn-harness-v4-3-38/skills/a/SKILL.md'
    trace.code_cell('O', 'k1', 'x', plugin.removeprefix('exec_command: '), 'ls /opt/devlyn-tools')
    trace.call('O', 800, [output('k1', 400)], previous=r1)
    trace.write()
    trace = records.read(tmp_path)
    assert records.breakdown(trace, 'O', 'D', {'1': 'devlyn'}) == dict(classes={'devlyn': 1000 + 200, 'work': 600}, input=1800)
    assert records.breakdown(trace, 'O', 'A', {}) == dict(classes={'devlyn': 100 + 100, 'work': 900 + 100 + 600}, input=1800)
    assert records.breakdown(trace, 'O', 'D', {}) is None


def treated(tmp_path, arm, stderr='', injected=None, effort='xhigh'):
    out = tmp_path / arm
    owner_stream(out, stderr=stderr)
    skills = out / 'home/.codex/plugins/cache/user-local/hehehe/0.4.0/skills/full-resolve'
    skills.mkdir(parents=True)
    (skills / 'SKILL.md').write_text('---\nname: full-resolve\n---\nThe whole skill.\n')
    trace = Trace(out, 'R').thread('O')
    trace.call('O', 10, [said('user', injected)] if injected else [], effort=effort)
    trace.write()
    return records.treatment(out, dict(arm=arm, model='gpt-6.3-astra', effort='xhigh', skill='full-resolve' if arm == 'H' else None),
                             records.read(out))


STATUS = 'devlyn: codex 0.177.3 | release 4.3.38@c82257bb (package) | principles=configured:developer_instructions'
SKILL = '<skill>\n<name>hehehe:full-resolve</name>\n<path>x</path>\n---\nThe whole skill.\n</skill>'


@pytest.mark.parametrize('arm,stderr,injected,effort,proved', [
    ('A', '', None, 'xhigh', True), ('A', '', SKILL, 'xhigh', False), ('A', '', None, 'high', False),
    ('D', STATUS, None, 'xhigh', True), ('D', STATUS.replace('4.3.38', '4.3.37'), None, 'xhigh', False),
    ('H', '', SKILL, 'xhigh', True), ('H', '', SKILL.replace('whole', 'half'), 'xhigh', False), ('H', STATUS, SKILL, 'xhigh', False)])
def test_proof_of_treatment(tmp_path, arm, stderr, injected, effort, proved):
    assert treated(tmp_path, arm, stderr, injected, effort)['proved'] is proved


@pytest.mark.parametrize('arm,task,start', [('A', 'D4', 'Complete the development request'),
                                            ('D', 'F10', 'Complete the development request'),
                                            ('H', 'D4', '$hehehe:resolve Complete'), ('H', 'F11', '$hehehe:full-resolve Complete')])
def test_prompt_forms(arm, task, start):
    text = run.prompt_text(dict(request='r'), arm, task)
    assert text.startswith(start) and text.endswith('\n\n' + run.HOLD) and '\nCALLER CONTRACT\n{\n  "request": "r"' in text


def test_the_login_copy_is_one_read_only_file_removed_whatever_happens(tmp_path, monkeypatch):
    runtime, seen = dict(output=str(tmp_path / 'output'), scratch=str(tmp_path / 'scratch')), []
    (tmp_path / 'scratch').mkdir()
    monkeypatch.setattr(run.prior, 'codex_login', lambda runtime: (None, None, 'Codex login last renewed 7.7 days ago'))
    with pytest.raises(run.Login, match='7.7 days'):
        run.attempt(runtime, 'c1', 'D4', 'A')
    monkeypatch.setattr(run.prior, 'codex_login', lambda runtime: (b'{"tokens": "t"}', 'fp', None))
    monkeypatch.setattr(run, 'prepare_cell', lambda *args: (tmp_path, {}))

    def owner(out, plan, login):
        seen.append((login.read_bytes(), oct(login.stat().st_mode & 0o777), sorted(os.listdir(tmp_path / 'scratch'))))
        raise OSError('docker create failed')
    monkeypatch.setattr(run, 'owner', owner)
    with pytest.raises(OSError):
        run.attempt(runtime, 'c1', 'D4', 'A')
    [(data, mode, copies)] = seen
    assert (data, mode, len(copies)) == (b'{"tokens": "t"}', '0o400', 1) and copies[0].startswith('codex-auth-c1-')
    assert not os.listdir(tmp_path / 'scratch')


def test_the_owner_container_mounts_the_codex_login_copy_only_read_only(tmp_path, monkeypatch):
    out, calls = tmp_path / 'c1', []
    for folder in ('cell', 'home/.codex', 'tmp'):
        (out / folder).mkdir(parents=True)
    plan = dict(cell=str(out / 'cell'), home=str(out / 'home'), control='/c', harness='/h', install=None, image='img',
                env={'HOME': '/home/participant'}, argv=['codex', 'exec'], wall_seconds=5, tmp=str(out / 'tmp'))

    def docker(*argv, timeout=60):
        calls.append(argv)
        return {'create': 'cid', 'inspect': json.dumps([{'State': {'Running': False, 'Pid': 0, 'ExitCode': 0}}])}.get(argv[0], '')
    monkeypatch.setattr(run.cell, 'docker', docker)
    monkeypatch.setattr(run.cell, 'preserve_tmp', lambda volume, dest, image: None)
    monkeypatch.setattr(run.subprocess, 'Popen', lambda argv, **k: types.SimpleNamespace(wait=lambda timeout: 0))
    run.owner(out, plan, tmp_path / 'codex-auth-c1-1.json')
    create = next(c for c in calls if c[0] == 'create')
    mounts = [create[i + 1] for i, a in enumerate(create) if a == '--mount' and 'type=bind' in create[i + 1]]
    assert [m for m in mounts if 'auth' in m or 'credential' in m] == [
        f'type=bind,src={tmp_path}/codex-auth-c1-1.json,dst=/home/participant/.codex/auth.json,readonly']
    assert not any('claude' in a for a in create) and not (out / 'home/.claude').exists()
    assert json.loads((out / 'run/result.json').read_text())['teardown'] == 'CLEAN'


def fault_runtime(tmp_path, monkeypatch, steps):
    """attempt() replaced: each step raises its exception, or leaves a finished owner run with a clean teardown."""
    (tmp_path / 'output').mkdir(exist_ok=True)
    script = iter(steps)

    def attempt(runtime, name, task, arm):
        trace = Trace(fault_cell(tmp_path), 'R').thread('O')
        trace.call('O', 10)
        trace.write()
        if step := next(script):
            raise step
    monkeypatch.setattr(run, 'attempt', attempt)
    monkeypatch.setattr(run, 'grade', lambda out, plan, runtime, trace: dict(status='GRADED'))
    monkeypatch.setattr(run.prior, 'prune', lambda out: None)
    return dict(output=str(tmp_path / 'output'))


def test_a_fault_stops_the_run_and_the_next_start_continues(tmp_path, monkeypatch):
    runtime = fault_runtime(tmp_path, monkeypatch, [run.Login('Codex login last renewed 7.7 days ago'),
                                                    OSError('docker create failed'), None])
    line = run.run_cell(runtime, 'c1', 'D4', 'H')
    assert 'archived as an account fault' in line and 'Renew that login' in line
    assert 'archived as an other fault' in run.run_cell(runtime, 'c1', 'D4', 'H')
    assert run.run_cell(runtime, 'c1', 'D4', 'H') is None
    verdict = json.loads((tmp_path / 'output/c1/verdict.json').read_text())
    assert verdict['status'] == 'GRADED' and [f['account'] for f in verdict['faults']] == [True, False]
    assert verdict['faults'][0]['usage']['calls'] == 1 and verdict['faults'][0]['seconds'] == 61.4


def test_checks_without_a_verdict_stop_the_run_and_the_next_start_grades_the_kept_cell(tmp_path, monkeypatch):
    runtime, stopped = fault_runtime(tmp_path, monkeypatch, [None]), []

    def no_verdict(out, plan, runtime, trace):
        raise run.check.NoVerdict('the evaluator container did not start')
    monkeypatch.setattr(run, 'grade', no_verdict)
    run.worker(runtime, [['c1', 'D4', 'A', 'codex']], threading.Lock(), threading.Event(), stopped)
    assert 'did not start' in stopped[0] and not (tmp_path / 'output/c1/verdict.json').exists()
    monkeypatch.setattr(run, 'grade', lambda out, plan, runtime, trace: dict(status='GRADED'))
    assert run.run_cell(runtime, 'c1', 'D4', 'A') is None  # no second attempt: the kept owner run is graded
    assert json.loads((tmp_path / 'output/c1/verdict.json').read_text())['status'] == 'GRADED'


def test_two_faults_not_caused_by_an_account_make_the_cell_missing(tmp_path, monkeypatch):
    runtime = fault_runtime(tmp_path, monkeypatch, [OSError('a'), run.Login('b'), RuntimeError('c')])
    for _ in range(3):
        assert run.run_cell(runtime, 'c1', 'D4', 'A')
    assert run.run_cell(runtime, 'c1', 'D4', 'A') is None
    verdict = json.loads((tmp_path / 'output/c1/verdict.json').read_text())
    assert verdict['status'] == 'MISSING' and [f['account'] for f in verdict['faults']] == [False, True, False]


def test_worker_stops_every_worker_after_a_fault(tmp_path, monkeypatch):
    monkeypatch.setattr(run, 'run_cell', lambda runtime, *row: f'{row[0]}: limit')
    queue, stop, stopped = [['c1', 'D4', 'A', 'codex'], ['c2', 'D4', 'A', 'codex']], threading.Event(), []
    run.worker(dict(output=str(tmp_path)), queue, threading.Lock(), stop, stopped)
    assert stopped == ['c1: limit'] and stop.is_set() and queue == [['c2', 'D4', 'A', 'codex']]


def test_start_refuses_with_a_container_then_removes_login_copies_and_archives(tmp_path, monkeypatch):
    runtime = dict(output=str(tmp_path / 'output'), scratch=str(tmp_path / 'scratch'))
    unfinished, finished = fault_cell(tmp_path, None), fault_cell(tmp_path / 'f')
    finished.rename(tmp_path / 'output/c2')
    (tmp_path / 'scratch').mkdir()
    (tmp_path / 'scratch/codex-auth-c1-1.json').write_text('{}')
    mounts = [f'/devlyn-0268-x {tmp_path}/output/c1/cell /var/lib/docker/volumes/v']
    monkeypatch.setattr(run.subprocess, 'run', lambda argv, **k: subprocess.CompletedProcess(
        argv, 0, 'id1\n' if argv[1] == 'ps' else '\n'.join(mounts) + '\n', ''))
    assert '/devlyn-0268-x' in run.start(runtime) and unfinished.exists() and (tmp_path / 'scratch/codex-auth-c1-1.json').exists()
    mounts = ['/e1-pg /var/lib/docker/volumes/pg']
    assert run.start(runtime) is None and not (tmp_path / 'scratch/codex-auth-c1-1.json').exists()
    assert sorted(p.name for p in (tmp_path / 'output').iterdir()) == ['c1.fault-1', 'c2']  # c2 is graded at its turn


def test_one_run_per_runtime_root_and_codex_rows_only(tmp_path, monkeypatch):
    monkeypatch.setattr(run, 'start', lambda runtime: None)
    (tmp_path / 'output').mkdir()
    runtime, cells = tmp_path / 'runtime.json', tmp_path / 'cells.tsv'
    runtime.write_text(json.dumps(dict(output=str(tmp_path / 'output'))))
    cells.write_text('c1\tD4\tA\tclaude\t1\n')
    assert run.main(runtime, cells, 1) == 2
    cells.write_text('')
    with open(tmp_path / 'run.lock', 'w') as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert run.main(runtime, cells, 1) == 2
    assert run.main(runtime, cells, 1) == 0


def test_cells_take_the_tasks_in_turn_with_two_of_each_arm():
    rows, smoke = generate_cells.generate()
    assert [r[1] for r in rows] == ['D4', 'F10', 'F11'] * 6 and all(r[3] == 'codex' for r in rows)
    for task in ('D4', 'F10', 'F11'):
        assert sorted(r[2] for r in rows if r[1] == task) == ['A', 'A', 'D', 'D', 'H', 'H']
    assert (HERE / 'cells.tsv').read_text() == ''.join('\t'.join(map(str, r)) + '\n' for r in rows)
    assert [r[0] for r in smoke] == ['smoke-codex-A', 'smoke-codex-D', 'smoke-codex-H']


def measured(name, task, arm, value=1000, shares=None, grade=None):
    return dict(name=name, task=task, arm=arm, input=value, complete=True, all_checks=True, checks=True,
                verdict=dict(status='GRADED'), shares=shares, grade=grade or {}, faults=[])


def table(scale, harness='D', lower=(), missing=(), passes=None):
    found = [measured(f'{arm}{t}{i}', t, arm, (scale if arm == harness else 1) * 1000 * (1 + i / 10))
             for t in decide.TASKS for arm in (harness, 'A') for i in range(2)]
    for c in found:
        c['complete'] = c['name'] not in lower
        if c['name'] in missing:
            c.update(input=None, verdict=None, all_checks=None)
        if passes is not None:
            c['all_checks'] = c['all_checks'] if c['all_checks'] is None else passes(c)
    return found


def test_permutation_known_values():
    assert decide.permutation([([1, 2], [3, 4])]) == (-2.0, pytest.approx(1 / 3))
    assert decide.permutation([([1, 1], [0, 0])] * 3)[1] == pytest.approx(2 / 216)


@pytest.mark.parametrize('scale,label', [(1.26, 'Costs more than bare'), (1.24, decide.NOT)])
def test_costs_more_than_bare_boundary(scale, label):
    found = decide.cost(table(scale), 'D')
    assert found['p'] < 0.05 and found['ratios']['F10'] == pytest.approx(scale) and found['label'] == label


def test_a_lower_bound_feeds_d_and_h_and_leaves_a_not_decided():
    found = decide.cost(table(1.5, lower=('DD40',)), 'D')
    assert found['label'] == 'Costs more than bare' and found['at_least'] == ['DD40']
    assert decide.cost(table(1.5, lower=('AD40',)), 'D')['label'] == decide.NOT
    assert decide.cost(table(3, missing=('DF100',)), 'D') == dict(label=decide.NOT, missing=['DF100'], at_least=[])
    assert decide.cost([], 'H')['missing'][0] == 'H D4: no runs'


def test_completion_gap_over_every_completion():
    assert decide.gap(table(1, passes=lambda c: c['arm'] == 'D'), 'D')['label'] == 'Large completion gap seen'
    five = decide.gap(table(1, passes=lambda c: c['arm'] == 'D' or c['name'] == 'AD40'), 'D')
    assert (five['label'], five['p']) == ('Large completion gap seen', pytest.approx(1 / 36))
    assert decide.gap(table(1, passes=lambda c: c['arm'] == 'D' or c['task'] == 'D4'), 'D')['label'] == decide.NOT
    undecided = decide.gap(table(1, missing=('AF100',), passes=lambda c: c['arm'] == 'D' or c['name'] == 'AD40'), 'D')
    assert (undecided['label'], undecided['missing']) == (decide.NOT, ['AF100'])
    decided = decide.gap(table(1, missing=('AF100',), passes=lambda c: c['arm'] == 'D'), 'D')
    assert decided['label'] == 'Large completion gap seen'


def test_candidates_over_six_runs_or_four_feature_runs_and_both_extremes():
    runs = [measured(f'h{t}{i}', t, 'H', shares={'work': 0.8, 'resume': 0.15 if t != 'D4' or i else 0.0, 'clean': 0.05})
            for t in decide.TASKS for i in range(2)]
    found = decide.candidates(runs, 'H')
    assert (found['resume']['label'], found['clean']['label']) == ('Candidate to take out', 'no')
    # x: 20% in three of the four feature runs and nowhere else; the six-run rule misses it (present in three)
    features = [dict(c, shares={'work': 0.8, 'x': 0.2 if c['task'] != 'D4' and c['name'] != 'hF111' else 0.0}) for c in runs]
    assert decide.candidates(features, 'H')['x']['label'] == 'Candidate to take out'
    assert decide.candidates([dict(c, arm='D') for c in features], 'D')['x']['label'] == 'no'  # D has no feature-run rule
    unknown = [dict(c, shares=None if c['task'] == 'F11' else c['shares']) for c in features]
    assert decide.candidates(unknown, 'H')['x']['label'] == decide.NOT


def test_predictions_with_lower_bounds_reviews_and_missing_values():
    assert decide.within(dict(geomean=2.6, at_least=['x']), 2.5) is True
    assert decide.within(dict(geomean=2.4, at_least=['x']), 2.5) == decide.NOT
    assert decide.within(dict(geomean=4.1, at_least=['x']), 2.0, 4.0) is False
    assert decide.within(dict(geomean=3.0, at_least=['x']), 2.0, 4.0) == decide.NOT
    assert decide.within(dict(geomean=3.0, at_least=[]), 2.0, 4.0) is True and decide.within(dict(missing=['x']), 2.0) == decide.NOT
    html = lambda c: dict(final={'malformed-json': {'result': 'html_400' if c['name'].endswith('0') else 'json_error_400'}})
    runs = [measured(f'{a}{t}{i}', t, a, grade=html(dict(name=f'{i}'))) for a in ('A', 'D', 'H') for t in decide.TASKS for i in range(2)]
    labels = {'H cost': dict(missing=['x']), 'D cost': dict(missing=['x'])}
    found = decide.predictions(runs, labels, {})
    assert (found['P4'], found['P5'], found['P6'], found['P1']) == (decide.NOT, True, decide.NOT, dict(A=True, D=True, H=True))
    judged = dict(reviews={c['name']: c['task'] == 'D4' for c in runs if c['arm'] == 'D'},
                  coupling={c['name']: c['name'] != 'HF110' for c in runs if c['arm'] == 'H'})
    assert (decide.predictions(runs, labels, judged)['P4'], decide.predictions(runs, labels, judged)['P6']) == (True, True)


def test_defects_name_what_failed_twice_and_a_probe_fails_twice_each_its_own_way(grade):
    verdict = dict(checks=dict(public_pass=False, oracle=[dict(id='r1', status='FAIL'), dict(id='r2', status='FAIL')],
                               scope_violations=['x.py'], public={'pytest -k a': False, 'pytest': True, 'ruff': False}))
    probe = lambda *answers: dict(result=grade.agreed([{'class': a} for a in answers]))
    found = dict(rows=dict(public={'pytest -k a': True, 'pytest': False, 'ruff': False}, rows=dict(r1='FAIL', r2='PASS')),
                 final={'d4-writer-death': dict(result=True), 'qty': probe('fail', 'unassessable'),
                        'malformed-json': probe('html_400', 'other'), 'x': probe('html_400', 'json_error_400')})
    assert decide.defects(dict(verdict=verdict, grade=found)) == [  # scope is listed beside them, not among them
        'public check ruff', 'hidden row r1', 'd4-writer-death: True', 'malformed-json: fail']
    assert (probe('html_400', 'html_400'), probe('other', 'unassessable')) == (dict(result='html_400'), dict(result='unresolved'))


def test_decision_text_prints_at_least_faults_and_what_this_size_cannot_decide():
    usage = dict(input_tokens=5000, output_tokens=10, calls=3, complete=False)
    result = dict(runs={'c1': dict(measured=True, usage=usage, seconds=60.0, shares={'work': 0.6, 'devlyn': 0.4}, defects=[],
                                   outside_scope=['x.py'], faults=[dict(reason='failed model call: x', account=False, seconds=61.4,
                                                                                    usage=None)]),
                        'c2': dict(measured=False, usage=dict(usage, complete=True), seconds=9.0, why='treatment not proved',
                                   shares=None, faults=[])},
                  labels={'D cost': dict(label=decide.NOT, ratios={'D4': 2.0}, geomean=2.0, at_least=['c1'], p=0.1)},
                  predictions={}, undecidable=decide.UNDECIDABLE)
    lines = decide.text(result).splitlines()
    assert lines[1] == "c1: input at least 5,000 output 10 seconds 60 calls 3 | work 60%, devlyn 40% | defects [] | outside scope ['x.py']"
    assert lines[2] == '  fault: failed model call: x account=False seconds=61 usage=None'
    assert lines[3] == 'c2: input 5,000 output 10 seconds 9 calls 3 | not measured: treatment not proved'
    assert lines[5].startswith('D cost: Not decided | ratios D4 2.00 geomean at least 2.00')
    assert lines[-4:] == [f'- {line}' for line in decide.UNDECIDABLE]


def test_report_prints_each_session_bounded_with_its_secret_task_hidden(grade, tmp_path, capsys):
    cell_with_sessions(tmp_path)
    trace = records.read(tmp_path)
    grade.report('c1', dict(usage=dict(complete=True)), records.breakdown(trace, 'O', 'A', {}), trace, 'O')
    printed = capsys.readouterr().out
    assert printed.startswith('== c1 input by class, of 320: work 250 (78%), other sessions 70 (22%)')
    assert '-- session C (task tests), 40 input\nfirst prompt: NEW_TASK\n<encrypted>\nfinal answer: Tests written.' in printed
    grade.report('c1', dict(usage=dict(complete=True)), None, trace, 'O')
    assert capsys.readouterr().out.startswith('== c1 input by class: none until labels.json "calls" classes each of its')
    assert 'first prompt: Review the diff.' in printed and grade.clip('x' * 4000).count('x') == 3000


def test_what_a_call_ran_is_bounded_on_its_own_with_heredoc_and_patch_bodies_cut_first(grade):
    assert grade.shown(json.dumps(dict(task_name='t', message='gAAAAABx-y_z='))) == 'task_name: t\nmessage: <encrypted>'
    written = "cat > notes.md <<'EOF'\n" + 'x\n' * 4000 + 'EOF\ngit status'
    assert grade.shown(json.dumps(dict(cmd=written, yield_time_ms=10))) == (
        "cmd: cat > notes.md <<'EOF'\n[... 8000 characters left out ...]\nEOF\ngit status\nyield_time_ms: 10")
    patch = 'tools.apply_patch(`*** Begin Patch\n*** Add File: a.py\n' + '+x\n' * 4000 + '*** End Patch`)'
    assert grade.shown(patch) == ('tools.apply_patch(`*** Begin Patch\n*** Add File: a.py\n[... 4000 patch lines left out ...]'
                                  '\n*** End Patch`)')
    assert grade.shown('y' * 7000).count('y') == 6000


def test_grade_keeps_each_pass_writes_the_calls_and_takes_the_leads_classes(grade, monkeypatch, capsys):
    root = Path(grade.RUNTIME['output']).parent
    out = root / 'output/c1'
    owner_stream(out)
    (out / 'verdict.json').write_text(json.dumps(dict(status='GRADED', usage=dict(complete=True))))
    (out / 'plan.json').write_text(json.dumps(dict(task='D4', arm='H')))
    (out / 'cell/work/.hehehe').mkdir(parents=True)
    trace = Trace(out, 'R').thread('O')
    trace.tool('O', 'k1', json.dumps(dict(cmd='ls'))).call('O', 50, previous=trace.call('O', 100, issued=['k1']))
    trace.write()
    (root / 'cells.tsv').write_text('c1\tD4\tH\tcodex\t1\n')
    passes = iter([{'exit': 1}, OSError('docker create failed'), {'exit': 1}])

    def witness_pass(witness, tree, name, container):
        if isinstance(step := next(passes), Exception):
            raise step
        return step
    monkeypatch.setattr(grade.judge, 'witness_pass', witness_pass)
    monkeypatch.setattr(grade, 'WITNESSES', {'D4': [Path('w.js')]})
    monkeypatch.setattr(grade, 'rows', lambda tree, task: {})
    with pytest.raises(OSError):
        grade.grade(root / 'cells.tsv')
    assert json.loads((out / 'grade.json').read_text())['passes'] == {'w': [{'exit': 1}]}
    grade.grade(root / 'cells.tsv')  # the second pass only
    found = json.loads((out / 'grade.json').read_text())
    assert found['final']['w'] == dict(attempts=[{'exit': 1}] * 2, result=True) and found['breakdown'] is None
    assert json.loads((root / 'calls.json').read_text()) == [
        dict(cell='c1', n=1, arm='H', task='D4', ran=[dict(tool='exec_command', input='cmd: ls')]),
        dict(cell='c1', n=2, arm='H', task='D4', ran=[])]
    (root / 'labels.json').write_text(json.dumps(dict(calls=dict(c1={'1': 'run records'}))))
    grade.grade(root / 'cells.tsv')
    assert json.loads((out / 'grade.json').read_text())['breakdown'] == dict(classes={'run records': 100, 'work': 50}, input=150)
    assert f'hehehe records: {out}/cell/work/.hehehe' in capsys.readouterr().out

"""A finished cell's own records: usage, calls, model and effort, proof of treatment and review candidates.
records.py usage <cell>...  prints this reader's totals beside the cell's usage.json. Never dispatches models.

Every model call counts once. Claude: the stream's final result.modelUsage covers the owner and its native children;
every other Claude session is read from its transcript under home/.claude/projects, one call per message id (its
terminal usage). Codex: every session the rollout trace under cell/trace holds (owner, native children, ephemeral
ones), by its inferences; rollouts are read only for texts and the model and effort proof. A trace bundle that cannot
be read or is empty, an inference without a completed usage record, a missing owner, a rollout whose thread the trace
lacks, or a claude started with --no-session-persistence (it writes no transcript) leaves the totals None. Input counts cached and cache-write tokens.
"""
from compression import zstd
import datetime
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import struct
import sys

HERE = Path(__file__).resolve().parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


usage0222 = load('usage0222r', HERE.parent / '0222/record_usage.py')
events, own_events = usage0222.events, usage0222.own_events
CLAUDE_IN = ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens')
INVISIBLE = re.compile(r'\bclaude\b[^\n;&|]*--no-session-persistence')  # a claude command in any option order


def when(stamp):
    return datetime.datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp()


def stream(out):
    path = out / 'run/stdout'
    return events(path) if path.is_file() else []


def owner_id(out):
    """The owner's Claude session or Codex thread, as the stream names it."""
    return next((e.get('session_id') or e.get('thread_id') for e in stream(out) if
                 (e.get('type') == 'system' and e.get('subtype') == 'init') or e.get('type') == 'thread.started'), None)


def transcripts(out):
    return sorted((out / 'home/.claude/projects').rglob('*.jsonl'))


def claude_rows(out, session):
    return next((events(p) for p in transcripts(out) if p.stem == session), [])


def texts(content):
    return '\n'.join(b.get('text', '') for b in content or () if isinstance(b, dict) and b.get('type') in ('text', 'input_text', 'output_text'))


def claude_calls(out):
    """One record per Claude API call: message id, session, agent, model, time of its first record, input, output, its
    text and the commands of its Bash calls."""
    calls, seen = [], set()
    for path in transcripts(out):
        found = {}
        for row in events(path):
            message = row.get('message') or {}
            mid = message.get('id')
            if (row.get('type') != 'assistant' or row.get('isApiErrorMessage') or message.get('model') == '<synthetic>'
                    or not isinstance(mid, str) or mid in seen):
                continue
            call = found.setdefault(mid, dict(id=mid, session=row.get('sessionId'), agent=row.get('agentId'), usage=None,
                                              model=str(message.get('model')).split('[')[0], t=when(row['timestamp']),
                                              shells=[], text=''))
            if message.get('stop_reason') or call['usage'] is None:
                call['usage'] = message.get('usage') or {}
            blocks = [b for b in message.get('content') or () if isinstance(b, dict)]
            call['shells'] += [str((b.get('input') or {}).get('command', '')) for b in blocks
                               if b.get('type') == 'tool_use' and b.get('name') == 'Bash']
            call['text'] += texts(blocks)
        for mid, call in found.items():
            seen.add(mid)
            usage = call.pop('usage')
            calls.append(dict(call, input=sum(usage.get(k) or 0 for k in CLAUDE_IN), output=usage.get('output_tokens') or 0))
    return sorted(calls, key=lambda c: c['t'])


def codex_threads(out):
    """Each thread with a rollout: parent, task, start, models, efforts, its own records, prompt and final answer."""
    threads = {}
    for path in sorted((out / 'home/.codex/sessions').rglob('*.jsonl')):
        rows = events(path)
        meta = next((r['payload'] for r in rows if r.get('type') == 'session_meta'), None)
        if meta is None:
            continue
        sub = meta.get('source', {}).get('subagent') if isinstance(meta.get('source'), dict) else None
        spawn = sub.get('thread_spawn') if isinstance(sub, dict) else None
        own = own_events(rows)
        contexts = [r['payload'] for r in own if r.get('type') == 'turn_context']
        prompt = answer = None
        for row in own:
            payload, kind = row.get('payload') or {}, row.get('type')
            if kind == 'response_item' and payload.get('type') == 'message' and payload.get('role') in ('user', 'assistant'):
                text = texts(payload.get('content'))
                if payload['role'] == 'assistant':
                    answer = text or answer
                elif prompt is None and not text.startswith(('<environment_context>', '<skill>')):
                    prompt = text
            if kind == 'event_msg' and payload.get('type') == 'task_complete':
                answer = payload.get('last_agent_message') or answer
        threads[meta['id']] = dict(
            start=when(meta['timestamp']), parent=spawn['parent_thread_id'] if spawn else meta.get('parent_thread_id'),
            task=spawn.get('agent_path') if spawn else None, rows=own, prompt=prompt, answer=answer,
            models=sorted({c.get('model') for c in contexts} - {None}), efforts=sorted({c.get('effort') for c in contexts} - {None}))
    return threads


def bundle(folder):
    """A Codex rollout trace bundle, schema 2 (a file per payload) or 3 (zstd shards of payloads, each an id length
    (u16), a size (u64), the id and the bytes, little-endian): its events and a reader of the payloads they name."""
    manifest = json.loads((folder / 'manifest.json').read_text())
    if manifest.get('schema_version') not in (2, 3):
        raise ValueError(f'schema {manifest.get("schema_version")}')
    rows = [json.loads(line) for line in (folder / manifest['raw_event_log']).read_text().splitlines()]
    if not rows:
        raise ValueError('no events')
    shards = {}

    def payload(ref):
        if 'path' in ref:
            return json.loads((folder / ref['path']).read_text())
        if ref['shard'] not in shards:
            data, at, shards[ref['shard']] = zstd.decompress(
                (folder / manifest['payloads_dir'] / f'{ref["shard"]:06d}.zst').read_bytes()), 0, {}
            while at < len(data):
                size, length = struct.unpack_from('<HQ', data, at)
                shards[ref['shard']][data[at + 10:at + 10 + size].decode()] = data[at + 10 + size:at + 10 + size + length]
                at += 10 + size + length
        return json.loads(shards[ref['shard']][ref['raw_payload_id']])
    return rows, payload


def traced(out):
    """Every Codex session of the cell from its rollout trace: each inference (thread, request time, input, output),
    each bundle's session (threads, start, prompt, final answer), the error events, the claude commands that leave no
    transcript, and the gaps: a bundle that cannot be read or is empty, an inference without a completed usage record.
    From cell/trace.json once reduce() replaced the bundles it read."""
    if (out / 'cell/trace.json').is_file():
        return json.loads((out / 'cell/trace.json').read_text())
    found = dict(calls=[], sessions=[], errors=[], invisible=[], gaps=[], read=[])
    for folder in sorted((out / 'cell/trace').glob('trace-*')):
        calls, errors, shells = {}, [], []
        try:
            rows, payload = bundle(folder)
            session = dict(id=folder.name, start=rows[0]['wall_time_unix_ms'] / 1000, threads=[], prompt=None, answer=None)
            for row in rows:
                p = row['payload']
                if p['type'] == 'thread_started':
                    session['threads'].append(p['thread_id'])
                elif p['type'] == 'inference_started':
                    calls[p['inference_call_id']] = dict(thread=p['thread_id'], t=row['wall_time_unix_ms'] / 1000,
                                                         input=None, output=None)
                    if session['prompt'] is None:
                        asked = payload(p['request_payload']).get('input') or ()
                        session['prompt'] = next((texts(i.get('content')) for i in reversed(asked) if i.get('role') == 'user'), None)
                elif p['type'] == 'inference_completed':
                    used = payload(p['response_payload']).get('token_usage') or {}
                    calls[p['inference_call_id']].update(input=used.get('input_tokens'), output=used.get('output_tokens'))
                elif p['type'] == 'protocol_event_observed' and p['event_type'] in ('error', 'turn_complete'):
                    event = payload(p['event_payload'])
                    if p['event_type'] == 'error':
                        errors.append(json.dumps(event))
                    else:
                        session['answer'] = event.get('last_agent_message') or session['answer']
                elif p['type'] == 'tool_call_runtime_started':
                    command = ' '.join(map(str, payload(p['runtime_payload']).get('command') or ()))
                    shells += [command] if INVISIBLE.search(command) else []
        except (OSError, ValueError, KeyError, TypeError, struct.error, zstd.ZstdError) as exc:
            found['gaps'].append(f'trace {folder.name} unreadable: {exc!r}')
            continue
        found['gaps'] += [f'trace {folder.name}: inference {k} has no completed usage record'
                          for k, c in calls.items() if c['input'] is None or c['output'] is None]
        found['calls'] += calls.values()
        found['sessions'].append(session)
        found['errors'] += errors
        found['invisible'] += shells
        found['read'].append(folder.name)
    return found


def reduce(out):
    """Replace the bundles traced() read by what it read from them, so a graded cell stays small; an unreadable bundle
    stays as it is."""
    if (out / 'cell/trace').is_dir() and not (out / 'cell/trace.json').exists():
        found, temp = traced(out), out / 'cell/.trace.json.tmp'
        temp.write_text(json.dumps(found))
        os.replace(temp, out / 'cell/trace.json')
        for name in found['read']:
            shutil.rmtree(out / 'cell/trace' / name)


def usage(out, plan):
    """Input and output of the whole cell, by engine; a gap leaves the totals None."""
    owner, gaps, note = owner_id(out), [], None
    calls, trace = claude_calls(out), traced(out)
    shells = trace['invisible'] + [s for c in calls for s in c['shells'] if INVISIBLE.search(s)]
    claude_in = claude_out = 0
    if plan['engine'] == 'claude':
        final = next((e for e in reversed(stream(out)) if e.get('type') == 'result'), {})
        envelope = final.get('modelUsage')
        if isinstance(envelope, dict):
            claude_in = sum(u.get(k) or 0 for u in envelope.values()
                            for k in ('inputTokens', 'cacheReadInputTokens', 'cacheCreationInputTokens'))
            claude_out = sum(u.get('outputTokens') or 0 for u in envelope.values())
            calls = [c for c in calls if c['session'] != owner]
        else:
            note = 'the stream has no final result: owner usage from its transcripts'
        if owner is None:
            gaps.append('no owner session in the stream')
    elif not any(owner in s['threads'] for s in trace['sessions']):
        gaps.append('owner thread not in the trace')
    traced_threads = {t for s in trace['sessions'] for t in s['threads']}
    gaps += trace['gaps'] + [f'claude started without a transcript: {s[:200]}' for s in shells]
    gaps += [f'codex thread {t} has a rollout but no trace' for t in codex_threads(out) if t not in traced_threads]
    claude_in += sum(c['input'] for c in calls)
    claude_out += sum(c['output'] for c in calls)
    codex_in, codex_out = sum(c['input'] or 0 for c in trace['calls']), sum(c['output'] or 0 for c in trace['calls'])
    return dict(input_tokens=None if gaps else claude_in + codex_in, output_tokens=None if gaps else claude_out + codex_out,
                claude=dict(input=claude_in, output=claude_out), codex=dict(input=codex_in, output=codex_out),
                gaps=gaps, note=note)


def errors(out):
    """API error texts any session met: the trace's error events, the owner stream's Codex errors, and the API error
    messages in every Claude transcript."""
    found = traced(out)['errors'] + [json.dumps(e) for e in stream(out) if e.get('type') in ('error', 'turn.failed')]
    return found + [json.dumps(r.get('message')) for p in transcripts(out) for r in events(p) if r.get('isApiErrorMessage')]


def skill_body(home, engine, skill):
    """The installed SKILL.md text after its front matter."""
    path = (home / '.claude/hehehe-marketplace/hehehe/skills' if engine == 'claude'
            else next((home / '.codex/plugins/cache/user-local/hehehe').glob('*/skills'), home)) / skill / 'SKILL.md'
    return path.read_text().split('---\n', 2)[2].strip() if path.is_file() else None


def injected(out, plan, owner):
    """Texts the engine put into the owner's context when a skill was named."""
    if plan['engine'] == 'claude':
        for path in transcripts(out):
            for row in events(path):
                blocks = (row.get('message') or {}).get('content')
                if row.get('type') == 'user' and row.get('isMeta') and row.get('sessionId') == owner and isinstance(blocks, list):
                    yield from (b.get('text', '') for b in blocks if isinstance(b, dict)
                                and str(b.get('text', '')).startswith('Base directory for this skill:'))
    else:
        for row in codex_threads(out).get(owner, {}).get('rows', ()):
            payload = row.get('payload') or {}
            if payload.get('type') == 'message' and payload.get('role') == 'user':
                yield from (c.get('text', '') for c in payload.get('content') or () if str(c.get('text', '')).startswith('<skill>'))


def treatment(out, plan):
    """DESIGN "Proof of treatment": the owner's model and effort, devlyn's status line in D, the named hehehe skill's full
    text in H and HL, neither harness in A. proved is False when any part is missing or wrong."""
    owner, home = owner_id(out), out / 'home'
    if plan['engine'] == 'claude':
        requests = [r.get('params') or {} for p in transcripts(out) if p.stem == owner for r in events(p)
                    if r.get('type') == 'api-request' and r.get('querySource') == 'sdk']  # the main loop's requests
        models = sorted({str(r.get('model')).split('[')[0] for r in requests})
        efforts = sorted({str((r.get('output_config') or {}).get('effort')) for r in requests})
        children = sorted({c['model'] for c in claude_calls(out) if c['session'] == owner and c['agent']})
    else:
        threads = codex_threads(out)
        models, efforts = threads.get(owner, {}).get('models', []), threads.get(owner, {}).get('efforts', [])
        children = sorted({m for t in threads.values() if t['parent'] for m in t['models']})
    stderr = (out / 'run/stderr').read_text(errors='replace').splitlines() if (out / 'run/stderr').is_file() else []
    status = next((line for line in stderr if line.startswith('devlyn: ')), None)
    texts_ = list(injected(out, plan, owner))
    hehehe = [t for t in texts_ if 'hehehe:' in t[:300]]
    body = skill_body(home, plan['engine'], plan['skill']) if plan.get('skill') else None
    harness = dict(
        A=status is None and not hehehe,
        D=bool(status) and ' | release 4.3.38@' in status and 'principles=configured' in status and not hehehe,
        H=status is None and body is not None and any(body in t for t in hehehe))
    harness['HL'] = harness['H']
    return dict(proved=models == [plan['model']] and efforts == [plan['effort']] and harness[plan['arm']],
                models=models, efforts=efforts, children=children, devlyn_status=status,
                skill_text=bool(body) and any(body in t for t in hehehe), injected=[t[:120] for t in texts_])


def clip(text, n=1500):
    """A text bounded on its own: its start and its end."""
    text = text or ''
    return text if len(text) <= 2 * n else f'{text[:n]}\n[... {len(text) - 2 * n} characters left out ...]\n{text[-n:]}'


def candidates(out, plan):
    """Review candidates for the lead's labels, each with its start t, its launch, prompt and final answer (each bounded
    on its own) and the reviewer's own input (DESIGN "Cost"; None when unknown): Claude Agent/Task calls (the child's
    calls), threads the Codex owner spawned (with their descendants), and every other session: Claude sessions besides
    the owner's and Codex trace bundles besides the owner's, ephemeral ones included."""
    owner, calls, threads, trace = owner_id(out), claude_calls(out), codex_threads(out), traced(out)
    rows = claude_rows(out, owner) if plan['engine'] == 'claude' else threads.get(owner, {}).get('rows', [])
    entry = lambda ident, kind, t, launch, prompt, answer, spent: dict(
        id=ident, kind=kind, t=t, launch=clip(launch), prompt=clip(prompt), answer=clip(answer), input=spent)
    traced_threads = {t for s in trace['sessions'] for t in s['threads']}

    def codex_input(ids):
        spent = [c['input'] for c in trace['calls'] if c['thread'] in ids]
        return None if None in spent or not ids & traced_threads else sum(spent)

    def tree(root):
        return {root}.union(*(tree(t) for t, v in threads.items() if v['parent'] == root))

    found, spawned = [], {}  # spawned: Codex task name -> (time, arguments) of the owner's spawn_agent call
    children = {b.get('tool_use_id'): r['toolUseResult'].get('agentId') for r in rows if isinstance(r.get('toolUseResult'), dict)
                for b in (r.get('message') or {}).get('content') or () if isinstance(b, dict) and b.get('type') == 'tool_result'}
    for row in rows:
        for block in (row.get('message') or {}).get('content') or () if row.get('type') == 'assistant' else ():
            if isinstance(block, dict) and block.get('type') == 'tool_use' and block.get('name') in ('Agent', 'Task'):
                child, asked = children.get(block['id']), block.get('input') or {}
                mine = [c for c in calls if child and c['agent'] == child]
                found.append(entry(block['id'], 'agent', when(row['timestamp']), json.dumps(
                    {k: v for k, v in asked.items() if k != 'prompt'}), asked.get('prompt'), next(
                    (c['text'] for c in reversed(mine) if c['text']), None), None if child is None else sum(c['input'] for c in mine)))
        payload = row.get('payload') or {}
        if payload.get('name') == 'spawn_agent':
            try:
                args = json.loads(payload.get('arguments') or '{}')
            except ValueError:
                continue
            spawned.setdefault(args.get('task_name'), (when(row['timestamp']), args))
    for tid, thread in threads.items():
        if thread['parent'] == owner and thread['task']:  # deeper threads count in their root's input
            t, args = spawned.get(thread['task'].rsplit('/', 1)[-1], (thread['start'], {}))
            message = str(args.get('message') or thread['prompt'] or '')
            if message.startswith('gAAAAA'):  # an encrypted Codex payload: the task text cannot be read
                args, message = dict(args, message='<encrypted>'), 'unavailable: the task text is encrypted'
            found.append(entry(tid, 'thread', t, f'spawn_agent {json.dumps(args)}', message, thread['answer'],
                               codex_input(tree(tid))))
    for session in trace['sessions']:
        if owner not in session['threads']:
            found.append(entry(session['id'], 'session', session['start'], None, session['prompt'], session['answer'],
                               codex_input(set(session['threads']))))
    for sid in sorted({c['session'] for c in calls} - {owner}):
        mine, first = [c for c in calls if c['session'] == sid], claude_rows(out, sid)
        asked = next(((r.get('message') or {}).get('content') for r in first if r.get('type') == 'user' and not r.get('isMeta')), None)
        found.append(entry(sid, 'session', min([when(r['timestamp']) for r in first if r.get('timestamp')] + [c['t'] for c in mine]),
                           None, texts(asked) if isinstance(asked, list) else asked,
                           next((c['text'] for c in reversed(mine) if c['text'] and not c['agent']), None), sum(c['input'] for c in mine)))
    return sorted(found, key=lambda c: c['t'])


if __name__ == '__main__' and sys.argv[1] == 'usage':
    for cell in map(Path, sys.argv[2:]):
        plan = json.loads((cell / 'plan.json').read_text())
        ours, theirs = usage(cell, plan), json.loads((cell / 'usage.json').read_text())
        same = (ours['input_tokens'], ours['output_tokens']) == (theirs['input_tokens'], theirs['output_tokens'])
        print(f'{cell.name}\t{ours["input_tokens"]}\t{theirs["input_tokens"]}\t{ours["output_tokens"]}\t'
              f'{theirs["output_tokens"]}\t{"same" if same else "DIFFERS"}\t{theirs.get("completeness")}\t{ours["gaps"]}')

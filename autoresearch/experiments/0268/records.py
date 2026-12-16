"""A finished cell's own records: usage, calls, model and effort, proof of treatment and review candidates.
records.py usage <cell>...  prints this reader's totals beside the cell's usage.json. Never dispatches models.

Every model call counts once. Claude: the stream's final result.modelUsage covers the owner and its native children;
every other Claude session is read from its transcript under home/.claude/projects, one call per message id (its
terminal usage). Codex: every thread with a rollout under home/.codex/sessions, children included, by its last
total_token_usage over its own events (0222 own_events: a forked child's copy of its parent's history is skipped), and
every thread the rollout trace under cell/trace holds without a rollout (an ephemeral session), by its inferences. An
unreadable trace, a gap in a traced session without a rollout, or an owner's shell launch of an engine CLI that no
session in either source answers leaves the totals None. Input counts cached and cache-write tokens.
"""
import datetime
import importlib.util
import json
from pathlib import Path
import re
import shutil
import sys

HERE = Path(__file__).resolve().parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


usage0222, codex_trace = load('usage0222r', HERE.parent / '0222/record_usage.py'), load('trace0268', HERE.parent / '0267/codex_trace.py')
events, own_events = usage0222.events, usage0222.own_events
CLAUDE_IN = ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens')
# An owner's shell call that starts an engine session, in shell or as a Python or JS argument list: codex exec|review,
# claude -p|--print, devlyn's codex-monitored.sh with an option. A help or version call starts none.
LAUNCH = re.compile(r"""(\bcodex['"),\s]+(exec|review)|\bclaude['"),\s]+(-p|--print)|codex-monitored\.sh['"),\s]+-)\b"""
                    r"""(?!['"),\s]*-?-(help|version|h)\b)""")
OWN = ('reasoning', 'function_call', 'custom_tool_call', 'local_shell_call', 'web_search_call')  # a Codex call's output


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
    """One record per Claude API call: message id, session, agent, model, time and position of its first record in
    its file, input, output, tool calls and text."""
    calls, seen = [], set()
    for path in transcripts(out):
        found = {}
        for at, row in enumerate(events(path)):
            message = row.get('message') or {}
            mid = message.get('id')
            if (row.get('type') != 'assistant' or row.get('isApiErrorMessage') or message.get('model') == '<synthetic>'
                    or not isinstance(mid, str) or mid in seen):
                continue
            call = found.setdefault(mid, dict(id=mid, session=row.get('sessionId'), agent=row.get('agentId'), at=at,
                                              model=str(message.get('model')).split('[')[0], t=when(row['timestamp']),
                                              usage=None, tools=[], text=''))
            if message.get('stop_reason') or call['usage'] is None:
                call['usage'] = message.get('usage') or {}
            call['tools'] += [b['id'] for b in message.get('content') or () if isinstance(b, dict)
                              and b.get('type') == 'tool_use' and isinstance(b.get('id'), str)]
            call['text'] += texts(message.get('content') if isinstance(message.get('content'), list) else ())
        for mid, call in found.items():
            seen.add(mid)
            usage = call.pop('usage')
            calls.append(dict(call, input=sum(usage.get(k) or 0 for k in CLAUDE_IN), output=usage.get('output_tokens') or 0))
    return sorted(calls, key=lambda c: c['t'])


def codex_threads(out):
    """Each thread: parent, source, models, efforts, its own calls (deltas of total_token_usage, each timed by its
    first own response item after the previous count, with that item's and the count's positions in the thread's own
    records), its prompt, its final answer and totals."""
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
        calls, last, first, prompt, answer = [], (0, 0), None, None, None
        for at, row in enumerate(own):
            payload, kind = row.get('payload') or {}, row.get('type')
            mine = kind == 'response_item' and (payload.get('type') in OWN or payload.get('role') == 'assistant')
            first = at if first is None and mine else first
            if kind == 'response_item' and payload.get('type') == 'message' and payload.get('role') in ('user', 'assistant'):
                text = texts(payload.get('content'))
                if payload['role'] == 'assistant':
                    answer = text or answer
                elif prompt is None and not text.startswith(('<environment_context>', '<skill>')):
                    prompt = text
            if kind == 'event_msg' and payload.get('type') == 'task_complete':
                answer = payload.get('last_agent_message') or answer
            info = payload.get('info') if kind == 'event_msg' and payload.get('type') == 'token_count' else None
            if info:
                total = info['total_token_usage']
                now = (total['input_tokens'], total['output_tokens'])
                if now != last:
                    calls.append(dict(t=None if first is None else when(own[first]['timestamp']), at=first, end=at,
                                      input=now[0] - last[0], output=now[1] - last[1]))
                    last, first = now, None
        threads[meta['id']] = dict(
            path=str(path.relative_to(out)), start=when(meta['timestamp']), source=meta.get('source'),
            parent=spawn['parent_thread_id'] if spawn else meta.get('parent_thread_id'),
            task=spawn.get('agent_path') if spawn else None, end=when(rows[-1]['timestamp']), rows=own,
            models=sorted({c.get('model') for c in contexts} - {None}),
            efforts=sorted({c.get('effort') for c in contexts} - {None}), calls=calls, input=last[0], output=last[1],
            prompt=prompt, answer=answer)
    return threads


def traced(out):
    """The Codex rollout trace as the readers use it: per traced session its threads, calls (thread, request time,
    input, output), start, end, gaps, prompt and final answer, and every bundle that could not be read. From
    cell/trace.json once reduce() replaced the bundles: the same answer from the same record."""
    if (out / 'cell/trace.json').is_file():
        return json.loads((out / 'cell/trace.json').read_text())
    loaded = codex_trace.load(out / 'cell/trace')
    found = dict(sessions=[], unreadable=list(loaded.bundle_gaps))
    for bundle in loaded:
        folder = out / 'cell/trace' / bundle['trace']
        try:
            started, prompt, answer, times = {}, None, None, []
            for row in codex_trace.events(folder, codex_trace.manifest(folder), []):
                payload = row['payload']
                times.append(row['wall_time_unix_ms'] / 1000)
                if payload['type'] == 'inference_started':
                    started[payload['inference_call_id']] = times[-1]
                    if prompt is None:
                        asked = codex_trace.payload(folder, payload['request_payload']).get('input') or ()
                        prompt = next((texts(i.get('content')) for i in reversed(asked) if i.get('role') == 'user'), '')
                elif payload['type'] == 'protocol_event_observed' and payload['event_type'] in ('task_complete', 'turn_complete'):
                    answer = codex_trace.payload(folder, payload['event_payload']).get('last_agent_message') or answer
        except (OSError, ValueError, KeyError, TypeError) as exc:
            found['unreadable'].append(f'{bundle["trace"]}: {exc!r}')
            continue
        found['sessions'].append(dict(
            id=bundle['rollout_id'], start=min(times), end=max(times), threads=sorted(bundle['threads']),
            gaps=bundle['gaps'], prompt=prompt, answer=answer,
            calls=[dict(thread=c['thread'], t=started.get(k), input=c['usage'] and c['usage']['input_tokens'],
                        output=c['usage'] and c['usage']['output_tokens']) for k, c in bundle['inferences'].items()]))
    return found


def reduce(out):
    """Replace the trace bundles by what traced() reads from them, so a graded cell stays small."""
    if (out / 'cell/trace').is_dir():
        (out / 'cell/trace.json').write_text(json.dumps(traced(out)))
        shutil.rmtree(out / 'cell/trace')


def launches(out, plan, owner, threads):
    """The owner's shell calls that start an engine CLI (LAUNCH): time, position in the owner's records, id and text."""
    found = []
    if plan['engine'] == 'claude':
        for at, row in enumerate(claude_rows(out, owner)):
            for block in (row.get('message') or {}).get('content') or () if row.get('type') == 'assistant' else ():
                if not (isinstance(block, dict) and block.get('type') == 'tool_use' and block.get('name') == 'Bash'):
                    continue
                command = str((block.get('input') or {}).get('command', ''))
                if LAUNCH.search(command):
                    found.append(dict(t=when(row['timestamp']), at=at, tool=block.get('id'), text=command))
    else:
        rows = threads.get(owner, {}).get('rows', [])
        for at, row in enumerate(rows):
            payload = row.get('payload') or {}
            text = str(payload.get('arguments') or payload.get('input') or '')
            if payload.get('type') in ('function_call', 'custom_tool_call') and LAUNCH.search(text):
                result = next((strings(r['payload']) for r in rows[at + 1:] if (r.get('payload') or {}).get('call_id')
                               == payload.get('call_id') and str(r['payload'].get('type')).endswith('_output')), '')
                if 'exec_command failed: CreateProcess' not in result or 'Rejected(' not in result:  # else nothing ran
                    found.append(dict(t=when(row['timestamp']), at=at, tool=payload.get('call_id'), text=text))
    return found


def sessions(out, plan):
    """Every session no owner tool call or spawn started, each tied to the latest owner launch at or before its start
    (id -> (start, launch or None)), and the launches no session answers."""
    owner, calls, threads, trace = owner_id(out), claude_calls(out), codex_threads(out), traced(out)
    started = {tid: t['start'] for tid, t in threads.items() if t['parent'] is None and tid != owner}
    started.update({s['id']: s['start'] for s in trace['sessions'] if s['id'] not in threads})
    for call in calls:
        if call['session'] != owner:
            started[call['session']] = min(call['t'], started.get(call['session'], call['t']))
    launched = launches(out, plan, owner, threads)
    tied = {sid: next((launch for launch in reversed(launched) if launch['t'] <= start), None)
            for sid, start in started.items()}
    return {sid: (started[sid], launch) for sid, launch in tied.items()}, [
        launch for launch in launched if not any(launch is other for other in tied.values())]


def usage(out, plan):
    """Input and output of the whole cell, by engine; a gap leaves the totals None."""
    owner, gaps, note = owner_id(out), [], None
    calls, threads, trace = claude_calls(out), codex_threads(out), traced(out)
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
    elif owner not in threads:
        gaps.append('owner thread missing')
    claude_in += sum(c['input'] for c in calls)
    claude_out += sum(c['output'] for c in calls)
    ephemeral = [s for s in trace['sessions'] if set(s['threads']) - set(threads)]
    gaps += [f'unreadable trace {u}' for u in trace['unreadable']]
    gaps += [f'traced session {s["id"]}: {gap}' for s in ephemeral for gap in s['gaps']]
    gaps += [f'launch at {launch["t"]:.3f} has no session in rollouts, traces or transcripts: {launch["text"][:200]}'
             for launch in sessions(out, plan)[1]]
    extra = [c for s in ephemeral for c in s['calls'] if c['thread'] not in threads and c['input'] is not None]
    codex_in = sum(t['input'] for t in threads.values()) + sum(c['input'] for c in extra)
    codex_out = sum(t['output'] for t in threads.values()) + sum(c['output'] for c in extra)
    return dict(input_tokens=None if gaps else claude_in + codex_in, output_tokens=None if gaps else claude_out + codex_out,
                claude=dict(input=claude_in, output=claude_out), codex=dict(input=codex_in, output=codex_out),
                gaps=gaps, note=note)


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


def strings(value):
    """Every text in a record, with JSON-encoded texts opened."""
    if isinstance(value, dict):
        return '\n'.join(map(strings, value.values()))
    if isinstance(value, list):
        return '\n'.join(map(strings, value))
    if isinstance(value, str) and value[:1] in ('{', '['):
        try:
            return strings(json.loads(value))
        except ValueError:
            pass
    return value if isinstance(value, str) else ''


def delivered(rows, after, answer, claude):
    """Position of the first owner input record after position `after` that holds the answer's first and last lines:
    where the review reached the owner. None when there is no answer or no such record."""
    lines = [line.strip() for line in (answer or '').splitlines() if line.strip()]
    for at in range(after + 1, len(rows)) if lines and after is not None else ():
        row, payload = rows[at], rows[at].get('payload') or {}
        if (row.get('type') == 'user' if claude else row.get('type') == 'response_item'
                and payload.get('type') not in OWN and payload.get('role') != 'assistant'):
            text = strings(row.get('message') if claude else payload)
            if lines[0] in text and lines[-1] in text:
                return at
    return None


def candidates(out, plan):
    """Review candidates for the lead's labels: Claude Agent/Task calls, threads the Codex owner spawned, every
    separate session (tied to its launch, see sessions()), and every launch no session answers (input unknown). Each
    has its launch time t, the text to label, the reviewer's input (a Codex thread with its descendants), and the
    owner calls (time and input) that launched it and first read its result: the launching call holds the tool call
    (Claude) or wrote the launching record (Codex); the reading call is the owner's first call after the record that
    delivered the reviewer's final answer (delivered())."""
    owner, calls, threads, trace = owner_id(out), claude_calls(out), codex_threads(out), traced(out)
    claude = plan['engine'] == 'claude'
    rows = claude_rows(out, owner) if claude else threads.get(owner, {}).get('rows', [])
    mine = [c for c in calls if c['session'] == owner and not c['agent']] if claude else threads.get(owner, {}).get('calls', [])

    def entry(ident, kind, t, at, tool, text, spent, answer):
        launch = (next((c for c in mine if tool in c['tools']), None) if claude else
                  next((c for c in mine if at is not None and c['at'] is not None and c['at'] <= at <= c['end']), None))
        place = delivered(rows, at, answer, claude)
        read = None if place is None else next((c for c in mine if c['at'] is not None and c['at'] > place), None)
        return dict(id=ident, kind=kind, t=t, text=f'{text}\n--- final answer\n{answer}'[-4000:], input=spent,
                    launch_call=launch and launch['t'], launch_input=launch and launch['input'],
                    read_call=read and read['t'], read_input=read and read['input'])

    def tree_input(root):
        return threads[root]['input'] + sum(tree_input(t) for t, v in threads.items() if v['parent'] == root)

    found, results = [], {}
    for row in rows if claude else ():
        for block in (row.get('message') or {}).get('content') or ():
            if isinstance(block, dict) and block.get('type') == 'tool_result' and isinstance(row.get('toolUseResult'), dict):
                results[block.get('tool_use_id')] = row['toolUseResult'].get('agentId')
    spawned = {}  # Codex task name -> (time, position, arguments) of the owner's spawn_agent call
    for at, row in enumerate(rows):
        for block in (row.get('message') or {}).get('content') or () if claude and row.get('type') == 'assistant' else ():
            if isinstance(block, dict) and block.get('type') == 'tool_use' and block.get('name') in ('Agent', 'Task'):
                child = results.get(block.get('id'))
                mine_child = [c for c in calls if child and c['agent'] == child]
                found.append(entry(block['id'], 'agent', when(row['timestamp']), at, block['id'],
                                   'prompt:\n' + str((block.get('input') or {}).get('prompt', '')),
                                   sum(c['input'] for c in mine_child), next((c['text'] for c in reversed(mine_child)
                                                                              if c['text']), None)))
        payload = row.get('payload') or {}
        if not claude and payload.get('name') == 'spawn_agent':
            try:
                args = json.loads(payload.get('arguments') or '{}')
            except ValueError:
                continue
            spawned.setdefault(args.get('task_name'), (when(row['timestamp']), at, args))
    for tid, thread in threads.items():
        if thread['parent'] == owner and thread['task']:  # deeper threads count in their root's input
            t, at, args = spawned.get(thread['task'].rsplit('/', 1)[-1], (thread['start'], None, {}))
            message = str(args.get('message') or thread['prompt'] or '')
            if message.startswith('gAAAAA'):  # an encrypted Codex payload: the task text cannot be read
                args, message = dict(args, message='<encrypted>'), 'unavailable: the task text is encrypted'
            found.append(entry(tid, 'thread', t, at, None, f'spawn_agent {json.dumps(args)}\nprompt: {message}',
                               tree_input(tid), thread['answer']))
    separate, unanswered = sessions(out, plan)
    ephemeral = {s['id']: s for s in trace['sessions']}
    for sid, (start, launch) in separate.items():
        launch = launch or dict(t=start, at=None, tool=None, text='(no owner launch before it)')
        if sid in threads:
            prompt, answer, spent = threads[sid]['prompt'], threads[sid]['answer'], tree_input(sid)
        elif sid in ephemeral:
            session = ephemeral[sid]
            prompt, answer = session['prompt'], session['answer']
            spent = None if session['gaps'] or any(c['input'] is None for c in session['calls']) else sum(
                c['input'] for c in session['calls'])
        else:
            mine_calls = [c for c in calls if c['session'] == sid]
            first = next((r for r in claude_rows(out, sid) if r.get('type') == 'user' and not r.get('isMeta')), {})
            prompt, answer = strings((first.get('message') or {}).get('content')), next(
                (c['text'] for c in reversed(mine_calls) if c['text'] and not c['agent']), None)
            spent = sum(c['input'] for c in mine_calls)
        found.append(entry(sid, 'session', launch['t'], launch['at'], launch['tool'],
                           f'launch:\n{launch["text"][:1500]}\nprompt:\n{(prompt or "")[:1500]}', spent, answer))
    for launch in unanswered:
        found.append(entry(f'launch-{launch["t"]:.3f}', 'launch', launch['t'], launch['at'], launch['tool'],
                           f'launch:\n{launch["text"][:1500]}\nno session in rollouts, traces or transcripts', None, None))
    return sorted(found, key=lambda c: c['t'])


if __name__ == '__main__' and sys.argv[1] == 'usage':
    for cell in map(Path, sys.argv[2:]):
        plan = json.loads((cell / 'plan.json').read_text())
        ours, theirs = usage(cell, plan), json.loads((cell / 'usage.json').read_text())
        same = (ours['input_tokens'], ours['output_tokens']) == (theirs['input_tokens'], theirs['output_tokens'])
        print(f'{cell.name}\t{ours["input_tokens"]}\t{theirs["input_tokens"]}\t{ours["output_tokens"]}\t'
              f'{theirs["output_tokens"]}\t{"same" if same else "DIFFERS"}\t{theirs.get("completeness")}\t{ours["gaps"]}')

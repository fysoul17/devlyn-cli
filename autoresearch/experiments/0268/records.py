"""A finished cell's own records: usage, calls, model and effort, proof of treatment and review candidates.
records.py usage <cell>...  prints this reader's totals beside the cell's usage.json. Never dispatches models.

Claude: the stream's final result.modelUsage covers the owner and its native children; every other Claude session is read
from its transcript under home/.claude/projects, one call per message id (its terminal usage). Codex: every thread under
home/.codex/sessions, children included, by its last total_token_usage over its own events only (0222 own_events: a
forked child's copy of its parent's history is skipped). Input counts cached and cache-write tokens.
"""
import datetime
import importlib.util
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location('usage0222r', HERE.parent / '0222/record_usage.py')
usage0222 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(usage0222)
events, own_events = usage0222.events, usage0222.own_events
CLAUDE_IN = ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens')
LAUNCH = re.compile(r'\b(codex(-monitored\.sh|\s+(exec|review)\b)|claude\s+(-p|--print)\b)')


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


def claude_calls(out):
    """One record per Claude API call: message id, session, agent, model, time, input, output and tool calls."""
    calls, seen = [], set()
    for path in transcripts(out):
        found = {}
        for row in events(path):
            message = row.get('message') or {}
            mid = message.get('id')
            if (row.get('type') != 'assistant' or row.get('isApiErrorMessage') or message.get('model') == '<synthetic>'
                    or not isinstance(mid, str) or mid in seen):
                continue
            call = found.setdefault(mid, dict(id=mid, session=row.get('sessionId'), agent=row.get('agentId'),
                                              model=str(message.get('model')).split('[')[0], t=when(row['timestamp']),
                                              usage=None, tools=[]))
            if message.get('stop_reason') or call['usage'] is None:
                call['usage'] = message.get('usage') or {}
            call['tools'] += [b['id'] for b in message.get('content') or () if isinstance(b, dict)
                              and b.get('type') == 'tool_use' and isinstance(b.get('id'), str)]
        for mid, call in found.items():
            seen.add(mid)
            usage = call.pop('usage')
            calls.append(dict(call, input=sum(usage.get(k) or 0 for k in CLAUDE_IN), output=usage.get('output_tokens') or 0))
    return sorted(calls, key=lambda c: c['t'])


def codex_threads(out):
    """Each thread: parent, source, models, efforts, its own calls (deltas of total_token_usage) and totals."""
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
        calls, last = [], (0, 0)
        for row in own:
            info = (row.get('payload') or {}).get('info') if row.get('type') == 'event_msg' else None
            if (row.get('payload') or {}).get('type') == 'token_count' and info:
                total = info['total_token_usage']
                now = (total['input_tokens'], total['output_tokens'])
                if now != last:
                    calls.append(dict(t=when(row['timestamp']), input=now[0] - last[0], output=now[1] - last[1]))
                    last = now
        threads[meta['id']] = dict(
            path=str(path.relative_to(out)), start=when(meta['timestamp']), source=meta.get('source'),
            parent=spawn['parent_thread_id'] if spawn else meta.get('parent_thread_id'),
            task=spawn.get('agent_path') if spawn else None, end=when(rows[-1]['timestamp']), rows=own,
            models=sorted({c.get('model') for c in contexts} - {None}),
            efforts=sorted({c.get('effort') for c in contexts} - {None}), calls=calls, input=last[0], output=last[1])
    return threads


def usage(out, plan):
    """Input and output of the whole cell, by engine; a gap leaves the totals None."""
    owner, gaps, note = owner_id(out), [], None
    calls, threads = claude_calls(out), codex_threads(out)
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
    codex_in, codex_out = sum(t['input'] for t in threads.values()), sum(t['output'] for t in threads.values())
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
    texts = list(injected(out, plan, owner))
    hehehe = [t for t in texts if 'hehehe:' in t[:300]]
    body = skill_body(home, plan['engine'], plan['skill']) if plan.get('skill') else None
    harness = dict(
        A=status is None and not hehehe,
        D=bool(status) and ' | release 4.3.38@' in status and 'principles=configured' in status and not hehehe,
        H=status is None and body is not None and any(body in t for t in hehehe))
    harness['HL'] = harness['H']
    return dict(proved=models == [plan['model']] and efforts == [plan['effort']] and harness[plan['arm']],
                models=models, efforts=efforts, children=children, devlyn_status=status,
                skill_text=bool(body) and any(body in t for t in hehehe), injected=[t[:120] for t in texts])


def candidates(out, plan):
    """Review candidates for the lead's labels: Claude Agent/Task calls, threads the Codex owner spawned, and separate
    sessions, each tied to the latest owner shell call before it that starts an engine CLI (LAUNCH). Each has its launch
    time t, the text to label, the reviewer's input (a Codex thread with its descendants), and the owner calls (time and
    input) that launched it and first read its result: the launching call holds the tool call (Claude) or is the owner's
    first call at or after the launch (Codex calls carry no tool ids); the reading call is the owner's first call after
    the reviewer's result or last record."""
    owner, calls, threads = owner_id(out), claude_calls(out), codex_threads(out)
    tool, results = {}, {}  # Claude tool call id -> (time, name, input, session, agent); tool_result id -> (time, agent)
    for path in transcripts(out):
        for row in events(path):
            if not isinstance(row.get('timestamp'), str):
                continue
            for block in (row.get('message') or {}).get('content') or ():
                if not isinstance(block, dict):
                    continue
                if block.get('type') == 'tool_use':
                    tool[block.get('id')] = (when(row['timestamp']), block.get('name'), block.get('input') or {},
                                             row.get('sessionId'), row.get('agentId'))
                elif block.get('type') == 'tool_result':
                    detail = row.get('toolUseResult') if isinstance(row.get('toolUseResult'), dict) else {}
                    results[block.get('tool_use_id')] = (when(row['timestamp']), detail.get('agentId'))
    spawned = {}  # Codex task name -> time of the owner's spawn_agent call
    if plan['engine'] == 'claude':
        mine = [c for c in calls if c['session'] == owner and not c['agent']]
        shell = [(t, i) for i, (t, name, args, s, a) in tool.items()
                 if name == 'Bash' and s == owner and not a and LAUNCH.search(str(args.get('command', '')))]
    else:
        mine, shell = threads.get(owner, {}).get('calls', []), []
        for row in threads.get(owner, {}).get('rows', ()):
            payload = row.get('payload') or {}
            if payload.get('name') == 'spawn_agent':
                try:
                    spawned.setdefault(json.loads(payload.get('arguments') or '{}').get('task_name'), when(row['timestamp']))
                except ValueError:
                    pass
            elif payload.get('type') in ('function_call', 'custom_tool_call') and LAUNCH.search(
                    str(payload.get('arguments') or payload.get('input') or '')):
                shell.append((when(row['timestamp']), payload.get('call_id')))
    shell.sort()

    def entry(ident, kind, launched, returned, tool_id, text, spent):
        launch = next((c for c in mine if tool_id in c.get('tools', ())), None) or next(
            (c for c in mine if c['t'] >= launched), None)
        read = next((c for c in mine if c['t'] > returned), None)
        return dict(id=ident, kind=kind, t=launched, text=text, input=spent, launch_call=launch and launch['t'],
                    launch_input=launch and launch['input'], read_call=read and read['t'], read_input=read and read['input'])

    def launcher(start):
        return next(((t, i) for t, i in reversed(shell) if t <= start), (start, None))

    def tree_input(root):
        return threads[root]['input'] + sum(tree_input(t) for t, v in threads.items() if v['parent'] == root)

    found = []
    for i, (t, name, args, session, agent) in tool.items():
        if name in ('Agent', 'Task') and session == owner and not agent:
            returned, child = results.get(i, (float('inf'), None))
            found.append(entry(i, 'agent', t, returned, i, str(args.get('prompt', '')),
                               sum(c['input'] for c in calls if child and c['agent'] == child)))
    for tid, thread in threads.items():
        if thread['parent'] is None and tid != owner:
            kind, (launched, tool_id) = 'session', launcher(thread['start'])
        elif thread['parent'] == owner and thread['task']:  # deeper threads count in their root's input
            kind, tool_id = 'thread', None
            launched = spawned.get(thread['task'].rsplit('/', 1)[-1], thread['start'])
        else:
            continue
        texts = [c.get('text', '') for r in thread['rows'] if (r.get('payload') or {}).get('type') == 'message'
                 and r['payload'].get('role') in ('user', 'assistant') for c in r['payload'].get('content') or ()]
        text = f'{thread["task"] or ""}\n' + '\n---\n'.join(
            t for t in texts if t and not t.startswith(('<environment_context>', '<skill>')))
        found.append(entry(tid, kind, launched, thread['end'], tool_id, text[-4000:], tree_input(tid)))
    for session in sorted({c['session'] for c in calls} - {owner}):
        mine_calls = [c for c in calls if c['session'] == session]
        launched, tool_id = launcher(mine_calls[0]['t'])
        first = next((r for p in transcripts(out) if p.stem == session for r in events(p)
                      if r.get('type') == 'user' and not r.get('isMeta')), {})
        found.append(entry(session, 'session', launched, mine_calls[-1]['t'], tool_id,
                           json.dumps((first.get('message') or {}).get('content'))[:4000],
                           sum(c['input'] for c in mine_calls)))
    return sorted(found, key=lambda c: c['t'])


if __name__ == '__main__' and sys.argv[1] == 'usage':
    for cell in map(Path, sys.argv[2:]):
        plan = json.loads((cell / 'plan.json').read_text())
        ours, theirs = usage(cell, plan), json.loads((cell / 'usage.json').read_text())
        same = (ours['input_tokens'], ours['output_tokens']) == (theirs['input_tokens'], theirs['output_tokens'])
        print(f'{cell.name}\t{ours["input_tokens"]}\t{theirs["input_tokens"]}\t{ours["output_tokens"]}\t'
              f'{theirs["output_tokens"]}\t{"same" if same else "DIFFERS"}\t{theirs.get("completeness")}')

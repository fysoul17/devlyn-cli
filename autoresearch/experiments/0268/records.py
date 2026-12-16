"""A Codex cell's records from the rollout trace every Codex process of the cell writes under cell/trace (Codex 0.177.3,
schema 3): calls, usage, failures, the owner's input by class and proof of treatment. Never dispatches models.
"""
from collections import Counter
from compression import zstd
import json
import re
import struct

# DESIGN "Where the input went": an owner call takes the class of the first row, of its arm, that matches what it ran
# (each tool call's invocation: a command, a patch, spawn arguments). '{skill}' is the hehehe skill named; a write
# to .hehehe/ belongs to the skill an earlier call named last (the injected one at first). An injected message is
# loaded text of its class from the first call on.
CLASSES = (
    ('D', 'devlyn', re.compile(r'\.devlyn/|DEVLYN_')),
    ('H', '{skill}', re.compile(r'\bskills/(?P<skill>[\w-]+)/')),
    ('H', '{skill}', re.compile(r'\.hehehe/')),
    ('ADH', 'delivery', re.compile(r'\bgit\s+(commit|push|merge|rebase|worktree|switch\s+-c|checkout\s+-b)\b|\bgh\s+pr\b')),
)
INJECTED = (('devlyn', re.compile(r'The following Devlyn instructions')),
            ('{skill}', re.compile(r'<skill>\s*<name>hehehe:(?P<skill>[\w-]+)</name>')))
NAMED = re.compile(r'devlyn|hehehe', re.I)
UNREADABLE = (OSError, ValueError, KeyError, TypeError, AttributeError, struct.error, zstd.ZstdError)


def stream(out):
    """The owner's JSON events (codex exec --json); other lines are skipped."""
    found = []
    for line in (out / 'run/stdout').read_text(errors='replace').splitlines() if (out / 'run/stdout').is_file() else ():
        try:
            found.append(json.loads(line))
        except ValueError:
            continue
    return [e for e in found if isinstance(e, dict)]


def owner_id(out):
    return next((e.get('thread_id') for e in stream(out) if e.get('type') == 'thread.started'), None)


def size(output):
    """Characters of a tool output: a string, or the text of its content items."""
    if isinstance(output, list):
        return sum(len(c.get('text') or '') if isinstance(c, dict) else size(c) for c in output)
    return len(output) if isinstance(output, str) else 0


def text(item):
    """A request item's message text; encrypted parts read <encrypted>."""
    return ''.join(c.get('text', '') if c.get('type') != 'encrypted_content' else '<encrypted>'
                   for c in item.get('content') or () if isinstance(c, dict))


def bundle(folder):
    """A schema 3 bundle's events and a reader of the payloads they name: zstd shards of records, each an id length
    (u16), a size (u64), the id and the bytes, little-endian."""
    manifest = json.loads((folder / 'manifest.json').read_text())
    if manifest.get('schema_version') != 3:
        raise ValueError(f'schema {manifest.get("schema_version")}')
    rows = [json.loads(line) for line in (folder / manifest['raw_event_log']).read_text().splitlines()]
    if not rows:
        raise ValueError('no events')
    shards = {}

    def payload(ref):
        if ref['shard'] not in shards:
            data, at, shards[ref['shard']] = zstd.decompress(
                (folder / manifest['payloads_dir'] / f'{ref["shard"]:06d}.zst').read_bytes()), 0, {}
            while at < len(data):
                size, length = struct.unpack_from('<HQ', data, at)
                shards[ref['shard']][data[at + 10:at + 10 + size].decode()] = data[at + 10 + size:at + 10 + size + length]
                at += 10 + size + length
        return json.loads(shards[ref['shard']][ref['raw_payload_id']])
    return rows, payload


def session(folder):
    """One bundle's threads, calls and error events (see read())."""
    rows, payload = bundle(folder)
    threads, calls, errors, turns, cells, ran, spawns = {}, {}, [], {}, {}, {}, {}
    for row in rows:
        p, kind = row['payload'], row['payload']['type']
        if kind == 'thread_started':
            meta = payload(p['metadata_payload'])
            source = meta.get('session_source') if isinstance(meta.get('session_source'), dict) else {}
            spawn = (source.get('subagent') or {}).get('thread_spawn') or {}
            threads[p['thread_id']] = dict(bundle=folder.name, parent=spawn.get('parent_thread_id'), task=meta.get('task_name'),
                                           prompt=None, answer=None, spawn=None, injected={})
        elif kind == 'codex_turn_started':
            turns[p['codex_turn_id']] = p['thread_id']
        elif kind == 'inference_started':
            request, thread = payload(p['request_payload']), threads[p['thread_id']]
            call = calls[p['inference_call_id']] = dict(
                thread=p['thread_id'], model=p.get('model'), effort=(request.get('reasoning') or {}).get('effort'),
                previous=request.get('previous_response_id'), response=None, input=None, output=None, error=None,
                issued=[], ran=[], carried=[])
            asked = []
            for item in request.get('input') or ():
                if item.get('type') in ('custom_tool_call_output', 'function_call_output'):
                    call['carried'].append([item['call_id'], size(item.get('output'))])
                    continue
                said = text(item)
                for name, pattern in INJECTED if item.get('type') == 'message' else ():
                    if match := pattern.match(said):
                        name = match.groupdict().get('skill') or name
                        call['carried'].append(['=' + name, len(said)])
                        thread['injected'].setdefault(name, said)
                if item.get('role') == 'user' or item.get('type') == 'agent_message':
                    asked += [said] if not said.startswith(('<environment_context>', '<skill>')) else []
            if thread['prompt'] is None:
                thread['prompt'] = asked[-1] if asked else ''
        elif kind == 'inference_completed':
            response = payload(p['response_payload'])
            used = response.get('token_usage') or {}
            calls[p['inference_call_id']].update(response=p['response_id'], input=used.get('input_tokens'),
                                                 output=used.get('output_tokens'), issued=[
                                                     i['call_id'] for i in response.get('output_items') or () if i.get('call_id')])
        elif kind == 'inference_failed':
            calls[p['inference_call_id']]['error'] = str(p.get('error') or 'inference failed')
        elif kind == 'protocol_event_observed' and p['event_type'] in ('error', 'turn_complete'):
            event = payload(p['event_payload'])
            if p['event_type'] == 'error':
                errors.append(json.dumps(event))
            elif turns.get(event.get('turn_id')) in threads:
                threads[turns[event['turn_id']]]['answer'] = event.get('last_agent_message')
        elif kind == 'code_cell_started':
            cells[(row.get('thread_id'), p['runtime_cell_id'])] = p['model_visible_call_id']
        elif kind == 'tool_call_started':
            invocation = payload(p['invocation_payload'])  # a code cell (exec): its source, then each tool call it makes
            body = invocation.get('payload') or {}
            said = str(body.get('input') or body.get('arguments') or '')
            parent = p.get('model_visible_call_id') or cells.get((row.get('thread_id'), (p.get('requester') or {}).get('runtime_cell_id')))
            ran.setdefault(parent, []).append(f'{invocation.get("tool_name")}: {said}')
            if invocation.get('tool_name') == 'spawn_agent':
                try:
                    arguments = json.loads(said)
                except ValueError:
                    arguments = dict(unparsed=said)
                spawns.setdefault(arguments.get('task_name'), []).append(arguments)
    for call in calls.values():
        call['ran'] = [said for cid in call['issued'] for said in ran.get(cid, ())]
    for thread in threads.values():
        thread['spawn'] = (spawns.get(thread['task']) or [None]).pop(0)
    return threads, list(calls.values()), errors


def read(out):
    """Every bundle under cell/trace. threads: bundle, parent, task, first prompt, final answer, spawn arguments,
    injected texts by class. calls, in request order: thread, model, effort, response and previous response ids,
    input, output, failure, the call ids it issued, what they ran, and the tool outputs and injected texts its request
    carried, with their characters. gaps: what leaves the usage a lower bound."""
    found = dict(threads={}, calls=[], errors=[], gaps=[])
    for folder in sorted((out / 'cell/trace').glob('trace-*')):
        try:
            threads, calls, errors = session(folder)
        except UNREADABLE as exc:
            found['gaps'].append(f'trace {folder.name} unreadable: {exc!r}')
            continue
        found['threads'].update(threads)
        found['calls'] += calls
        found['errors'] += errors
    found['gaps'] += [f'thread {p.stem[-36:]} has a rollout but no trace' for p in sorted(
        (out / 'home/.codex/sessions').rglob('rollout-*.jsonl')) if p.stem[-36:] not in found['threads']]
    return found


def usage(trace, owner):
    """DESIGN "Outcomes", cost per run: input (cached included), output and model calls of every traced session, each
    inference once. Any gap (an unreadable bundle, an untraced owner or rollout, a call the watchdog cut) leaves the
    counts a lower bound."""
    gaps = trace['gaps'] + ([] if owner in trace['threads'] else [f'owner {owner} not in the trace'])
    gaps += [f'a call of {c["thread"]} has no usage record' + (f': {c["error"]}' if c['error'] else '')
             for c in trace['calls'] if c['input'] is None]
    return dict(input_tokens=sum(c['input'] or 0 for c in trace['calls']), calls=len(trace['calls']),
                output_tokens=sum(c['output'] or 0 for c in trace['calls']), complete=not gaps, gaps=gaps)


def failures(out, trace):
    """Every failure any session met: error events, failed inferences, and errors in the owner's stream."""
    return trace['errors'] + [c['error'] for c in trace['calls'] if c['error']] + [
        json.dumps(e) for e in stream(out) if e.get('type') in ('error', 'turn.failed')]


def breakdown(trace, owner, arm):
    """DESIGN "Where the input went". In each owner call, the tool outputs and injected texts its request chain carries
    (a compaction starts a new chain) belong to their class at four characters a token, scaled down together where
    they exceed the call's input; the rest goes to the call's own class. unmatched: what an owner call ran that names
    devlyn or hehehe without matching a row of CLASSES."""
    mine = [c for c in trace['calls'] if c['thread'] == owner]
    last = next((k for k in trace['threads'].get(owner, {}).get('injected', {}) if k != 'devlyn'), None)
    classes, unmatched = [], []
    for call in mine:
        hit = next(((name, match) for arms, name, pattern in CLASSES if arm in arms
                    for said in call['ran'] if (match := pattern.search(said))), None)
        if hit is None:
            unmatched += [said for said in call['ran'] if NAMED.search(said)]
        elif hit[1].groupdict().get('skill'):
            last = hit[1]['skill']
        classes.append('work' if hit is None else hit[1].groupdict().get('skill') or (
            (last or 'work') if hit[0] == '{skill}' else hit[0]))
    issuer = {cid: kind for call, kind in zip(mine, classes) for cid in call['issued']}
    context, found = {}, Counter()
    for call, kind in zip(mine, classes):
        carried = context.get(call['previous'], []) + call['carried']
        if call['response']:
            context[call['response']] = carried
        if call['input'] is None:
            continue
        chars = Counter()
        for key, n in carried:
            if (loader := key[1:] if key.startswith('=') else issuer.get(key)) is not None:
                chars[loader] += n
        tokens = {k: v // 4 for k, v in chars.items()}
        if (total := sum(tokens.values())) > call['input']:
            tokens = {k: v * call['input'] // total for k, v in tokens.items()}
        found.update(tokens)
        found[kind] += call['input'] - sum(tokens.values())
    found['other sessions'] += sum(c['input'] or 0 for c in trace['calls'] if c['thread'] != owner)
    counted = sum(c['input'] or 0 for c in trace['calls'])
    assert sum(found.values()) == counted, (dict(found), counted)
    return dict(classes={k: v for k, v in found.items() if v}, input=counted, unmatched=unmatched)


def skill_body(home, skill):
    """The installed hehehe SKILL.md text after its front matter."""
    path = next((home / '.codex/plugins/cache/user-local/hehehe').glob('*/skills'), home) / skill / 'SKILL.md'
    return path.read_text().split('---\n', 2)[2].strip() if path.is_file() else None


def treatment(out, plan, trace):
    """DESIGN "Proof of treatment": the owner's model and effort in every request, devlyn's status line in D, the named
    hehehe skill's full text injected in H, neither harness in A."""
    owner = owner_id(out)
    mine, injected = [c for c in trace['calls'] if c['thread'] == owner], trace['threads'].get(owner, {}).get('injected', {})
    stderr = (out / 'run/stderr').read_text(errors='replace').splitlines() if (out / 'run/stderr').is_file() else []
    status = next((line for line in stderr if line.startswith('devlyn: ')), None)
    body = skill_body(out / 'home', plan['skill']) if plan['skill'] else None
    harness = dict(A=status is None and not injected,
                   D=bool(status) and ' | release 4.3.38@' in status and 'principles=configured' in status
                   and set(injected) <= {'devlyn'},
                   H=status is None and body is not None and body in injected.get(plan['skill'], ''))
    models, efforts = sorted({c['model'] for c in mine}, key=str), sorted({c['effort'] for c in mine}, key=str)
    return dict(proved=models == [plan['model']] and efforts == [plan['effort']] and harness[plan['arm']],
                models=models, efforts=efforts, devlyn_status=status, injected=sorted(injected))

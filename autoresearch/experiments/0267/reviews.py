"""Q5/Q6. Count review starts from final owner transcripts. Q9 uses the first confirmed review call.
Output contains call identifiers and 1-based lines, never the contents of a prompt or tool result.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shlex

from cell import native_rollouts
from replay_shell import Undetermined, exit_status

HERE = Path(__file__).resolve().parent
# A mention in a compound command is a candidate only. Its exit status may belong to another command.
ENGINE = re.compile(r'(?<![\w.-])(claude|codex|grok)(?=[\s\'";&|<>)]|$)|codex-monitored\.sh')


def shell_launch(command):
    matches = {m[1] or 'codex' for m in ENGINE.finditer(command)}
    if not matches:
        # A wrapper or variable may hide the engine name even when no native session ID survived.
        if re.search(r'(?i)(?:\$\{?(?:engine|reviewer)\b|(?:dispatch|review)[\w./-]*\.sh\b|\s--prompt-file\b)', command):
            return {'shell'}, None
        return matches, None
    # One simple foreground invocation. Quoted prompt punctuation is data, while compound
    # shell syntax, substitution and pipelines can mask a failed launch.
    masked = command.replace('"$DEVLYN_SHARED_DIR/codex-monitored.sh"', 'adapter')
    masked = re.sub(r''''[^']*'|"[^"$`\\]*"''', 'quoted', masked)
    if not re.fullmatch(r'[\w ./=@,:+~-]+(?:>[ \t]*[\w./-]+)?[ \t]*', masked):
        return matches, None
    words = shlex.split(command)
    while words and re.fullmatch(r'[A-Za-z_]\w*=.*', words[0]):
        words.pop(0)
    if not words or set(words) & {'--help', '-h', '-v', '--version', 'resume', '--resume', '--continue'}:
        return matches, None
    engine = Path(words[0]).name
    if engine == 'bash' and len(words) > 2 and Path(words[1]).name == 'codex-monitored.sh':
        return matches, 'codex'
    if engine == 'claude' and any(a in ('-c', '-r') or a.startswith('--resume=') for a in words[1:]):
        return matches, None
    if engine == 'codex' and words[1:2] in (['exec'], ['review']):
        return matches, engine
    if engine in ('grok', 'claude') and set(words[1:]) & {'-p', '--print', '--prompt', '--prompt-file'}:
        return matches, engine
    return matches, None


def transcript(path):
    data = path.read_bytes()
    rows = [(line, json.loads(raw)) for line, raw in enumerate(data.split(b'\n'), 1) if raw.strip()]
    return rows, hashlib.sha256(data).hexdigest()


def claude_tools(rows):
    calls, results, parents = {}, {}, set()
    for line, event in rows:
        parent = event.get('parent_tool_use_id')
        if parent:
            parents.add(parent)
        if event.get('subtype') == 'task_started' and event.get('task_type') == 'local_agent':
            parents.add(event['tool_use_id'])
        message = event.get('message')
        if event.get('type') == 'assistant' and not (isinstance(message, dict) and isinstance(message.get('content'), list)):
            raise ValueError(f'malformed Claude assistant message at line {line}')
        if not isinstance(message, dict):
            continue
        for block in message.get('content') or []:
            if not isinstance(block, dict):
                continue
            if event['type'] == 'assistant' and block['type'] == 'tool_use':
                if not isinstance(block['input'], dict) or not isinstance(block['name'], str) or not block['id']:
                    raise ValueError(f'malformed Claude call at line {line}')
                call = dict(id=block['id'], line=line, parent=parent, name=block['name'], input=block['input'])
                previous = calls.setdefault(block['id'], call)
                if {**previous, 'line': line} != call:
                    raise ValueError(f'conflicting Claude call at line {line}')
            elif event['type'] == 'user' and block['type'] == 'tool_result':
                results[block['tool_use_id']] = (block, event.get('tool_use_result'), line)
    return calls, results, parents


def claude_starts(rows, inventory):
    calls, results, parents = claude_tools(rows)
    if not isinstance(inventory, (list, tuple)):
        raise ValueError('missing owner session inventory')
    sessions = {(s['engine'], s['session']) for s in inventory}
    if any(not e or not isinstance(sid, str) or not sid for e, sid in sessions):
        raise ValueError('invalid owner session inventory')
    # Bind a native ID only to a returned session envelope. Mere mentions in commands are not an identity.
    matched = set()
    for key, call in calls.items():
        if not call['parent'] and call['name'] == 'Bash':
            engines, direct = shell_launch(call['input']['command'])
            if not engines:
                continue
            result, detail, _ = results.get(key, ({}, None, None))
            output = detail.get('stdout', '') if isinstance(detail, dict) else result.get('content', '')
            ids = set()
            for raw in output.splitlines() if isinstance(output, str) else []:
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get('type') in ('result', 'thread.started'):
                    ids.add(event.get('session_id') or event.get('thread_id'))
            bound = {(e, sid) for e, sid in sessions if e == direct and sid in ids and len(ids) == 1}
            if bound:
                for engine, sid in sorted(bound - matched):
                    yield 'session:' + sid, call['line'], True, False, engine
                matched.update(bound)
            else:
                try:
                    completed = bool(direct and result and not call['input'].get('run_in_background')
                                     and exit_status(result, detail) == 0)
                except Undetermined:
                    completed = False
                yield key, call['line'], completed, False, direct or 'shell'
            continue
        if call['parent'] or call['name'] not in ('Agent', 'Task'):
            continue
        result, detail, _ = results.get(key, ({}, None, None))
        if isinstance(detail, dict) and detail.get('status') == 'subagent_resumed':
            continue
        if call['input'].get('resume'):
            continue
        started = key in parents or (isinstance(detail, dict) and
                                     (detail.get('agentId') or detail.get('status') in ('completed', 'async_launched')))
        if not started and result.get('is_error') and 'InputValidationError' in str(result.get('content', '')):
            continue  # rejected before dispatch; other failures can occur after a session started
        yield key, call['line'], bool(started), False, 'Agent/Task'
    for engine, sid in sorted(sessions - matched):
        yield 'session:' + sid, None, True, False, engine


def codex_starts(rows, native, owner):
    # The pinned exec JSON translator emits completed collab_tool_call items with receiver_thread_ids.
    # Reconcile against native child ancestry too, including children below an owner-spawned thread.
    children = {thread: info['parent'] for thread, info in native.items() if info['parent']}
    items = {}
    for line, row in rows:
        item = row.get('item') or {}
        if (row['type'] == 'item.completed' and item.get('type') == 'collab_tool_call'
                and item.get('tool') == 'spawn_agent' and item.get('status') == 'completed'):
            for thread in item['receiver_thread_ids']:
                children[thread] = item['sender_thread_id']
                items[thread] = line
    for child in children:
        parent, seen = child, set()
        while parent in children and parent not in seen:
            seen.add(parent)
            parent = children[parent]
        if parent == owner:
            line = items.get(child)
            yield child, line, True, bool(native.get(child, {}).get('review')), 'native'


def census(cell, engine, labels, inventory=()):
    path = cell / 'run/stdout'
    rows, digest = transcript(path)
    if engine == 'claude':
        if not any(e.get('type') == 'system' and e.get('subtype') == 'init' for _, e in rows):
            raise ValueError('missing Claude init')
        ended = any(e.get('type') == 'result' and not e.get('parent_tool_use_id') for _, e in rows)
        candidates = claude_starts(rows, inventory)
    else:
        owners = {r['thread_id'] for _, r in rows if r['type'] == 'thread.started'}
        if len(owners) != 1:
            raise ValueError('expected one announced owner thread')
        owner = owners.pop()
        native = native_rollouts(cell)
        ended = owner in native and rows[-1][1]['type'] == 'turn.completed'
        candidates = codex_starts(rows, native, owner)
    calls = {}
    for key, line, started, dedicated, source in candidates:
        review = labels.get(key, True if dedicated else None)
        if review is not None and type(review) is not bool:
            raise ValueError('review label must be a boolean')
        calls[key] = dict(line=line, started=started, review=review, operator=key in labels, source=source)
    if labels.keys() - calls.keys():
        raise ValueError('review label refers to an unknown launch')
    starts = [v for v in calls.values() if v['started'] and v['review'] is True]
    known = ended and all(v['review'] is False or (v['started'] and v['review'] is True) for v in calls.values())
    # An unbound inventory session and a shell call might be two observations of one launch.
    # Presence is still identifiable, but never add both to an exact count.
    confirmed = len(starts)
    if engine == 'claude':
        for cli in ('claude', 'codex', 'grok'):
            unbound = sum(c['line'] is None and c['source'] == cli for c in starts)
            direct = sum(c['source'] == cli and not k.startswith('session:') and c['started'] and c['review'] is True
                         for k, c in calls.items())
            if unbound and direct:
                confirmed -= min(unbound, direct)
                known = False
    return dict(calls=calls, complete_transcript=ended, stdout_sha256=digest,
                starts=confirmed if known else None, confirmed=confirmed,
                reviewed=True if starts else False if known else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runtime', type=Path)
    parser.add_argument('--labels', type=Path, help='JSON object by cell and call ID, true for a review and false otherwise')
    args = parser.parse_args()
    out = Path(json.loads(args.runtime.read_text())['output'])
    labels = json.loads(args.labels.read_text()) if args.labels else {}
    cells = {}
    for line in (HERE / 'cells.tsv').read_text().splitlines():
        name, _, _, engine, _ = line.split()
        verdict = out / f'verdict-{name}.json'
        try:
            record = json.loads(verdict.read_text())
            if record['status'] not in ('COMPLETE', 'PRODUCT_INCOMPLETE'):
                cells[name] = dict(reviewed=None, reason='no final verdict')
                continue
            inventory = record['identity']['owner_launched_sessions'] if engine == 'claude' else []
            cells[name] = census(out / name, engine, labels.get(name, {}), inventory)
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
            cells[name] = dict(reviewed=None, reason=f'cell evidence unreadable ({type(exc).__name__})')
    if labels.keys() - cells.keys():
        raise ValueError('labels refer to a cell outside the measured schedule')
    (out / 'review-starts.json').write_text(json.dumps(cells, indent=2) + '\n')
    print('review-starts.json written,', sum(c.get('starts') is None for c in cells.values()),
          'cells with an unresolved start count')


if __name__ == '__main__':
    main()

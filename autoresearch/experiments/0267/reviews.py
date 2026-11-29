"""Q5/Q6. Count review starts from final owner transcripts. Q9 uses the first confirmed review call.
Output contains call identifiers and 1-based lines, never the contents of a prompt or tool result.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re

from cell import native_rollouts

HERE = Path(__file__).resolve().parent
# Explicit review assignments. The operator reads other assignments at the recorded line.
REVIEW = re.compile(r'^\s*(?:(?:please|independently|independent|blind|final|read.only|code|quality)\s+)*'
                    r'(?:re-review|review(?:er)?|audit)\b', re.I)


def events(path):
    with path.open() as stream:
        for line, raw in enumerate(stream, 1):
            if raw.strip():
                yield line, json.loads(raw)


def claude_tools(rows):
    calls, results, parents = {}, {}, set()
    for line, event in rows:
        parent = event.get('parent_tool_use_id')
        if parent:
            parents.add(parent)
        message = event.get('message')
        if not isinstance(message, dict):
            continue
        for block in message.get('content') or []:
            if not isinstance(block, dict):
                continue
            if event['type'] == 'assistant' and block['type'] == 'tool_use':
                calls.setdefault(block['id'], dict(id=block['id'], line=line, parent=parent,
                                                   name=block['name'], input=block['input']))
            elif event['type'] == 'user' and block['type'] == 'tool_result':
                results[block['tool_use_id']] = (block, event.get('tool_use_result'), line)
    return calls, results, parents


def claude_starts(rows):
    calls, results, parents = claude_tools(rows)
    for key, call in calls.items():
        if call['parent'] or call['name'] not in ('Agent', 'Task'):
            continue
        result, detail, _ = results.get(key, ({}, None, None))
        if isinstance(detail, dict) and detail.get('status') == 'subagent_resumed':
            continue
        if call['input'].get('resume'):
            continue
        started = key in parents or (isinstance(detail, dict) and
                                     (detail.get('agentId') or detail.get('status') in ('completed', 'async_launched')))
        if not started and result.get('is_error'):
            continue
        inp = call['input']
        yield key, call['line'], bool(started), (inp.get('subagent_type'), inp.get('description'), inp.get('prompt'))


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
                items[thread] = (line, item.get('prompt'))
    for child in children:
        parent, seen = child, set()
        while parent in children and parent not in seen:
            seen.add(parent)
            parent = children[parent]
        if parent == owner:
            line, prompt = items.get(child, (None, None))
            yield child, line, True, ('review' if native.get(child, {}).get('review') else prompt,)


def census(cell, engine, labels):
    path = cell / 'run/stdout'
    rows = list(events(path))
    if engine == 'claude':
        if not any(e.get('type') == 'system' and e.get('subtype') == 'init' for _, e in rows):
            raise ValueError('missing Claude init')
        ended = any(e.get('type') == 'result' and not e.get('parent_tool_use_id') for _, e in rows)
        candidates = claude_starts(rows)
    else:
        owners = {r['thread_id'] for _, r in rows if r['type'] == 'thread.started'}
        if len(owners) != 1:
            raise ValueError('expected one announced owner thread')
        owner = owners.pop()
        native = native_rollouts(cell)
        ended = owner in native and rows[-1][1]['type'] == 'turn.completed'
        candidates = codex_starts(rows, native, owner)
    calls = {}
    for key, line, started, descriptions in candidates:
        explicit = any(REVIEW.match(text) for text in descriptions if isinstance(text, str))
        review = labels.get(key, True if explicit else None)
        if review is not None and type(review) is not bool:
            raise ValueError('review label must be a boolean')
        calls[key] = dict(line=line, started=started, review=review, operator=key in labels)
    if labels.keys() - calls.keys():
        raise ValueError('review label refers to an unknown launch')
    starts = [v for v in calls.values() if v['started'] and v['review'] is True]
    known = ended and all(v['review'] is False or (v['started'] and v['review'] is True) for v in calls.values())
    return dict(calls=calls, stdout_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                starts=len(starts) if known else None, confirmed=len(starts),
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
        if not verdict.exists() or json.loads(verdict.read_text())['status'] == 'STOP':
            cells[name] = dict(reviewed=None, reason='no final verdict')
            continue
        try:
            cells[name] = census(out / name, engine, labels.get(name, {}))
        except (FileNotFoundError, ValueError, KeyError) as exc:
            cells[name] = dict(reviewed=None, reason=f'transcript or labels unreadable ({type(exc).__name__})')
    if labels.keys() - cells.keys():
        raise ValueError('labels refer to a cell outside the measured schedule')
    (out / 'review-starts.json').write_text(json.dumps(cells, indent=2) + '\n')
    print('review-starts.json written,', sum(c.get('starts') is None for c in cells.values()),
          'cells with an unresolved start count')


if __name__ == '__main__':
    main()

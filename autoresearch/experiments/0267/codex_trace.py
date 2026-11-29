"""Private Codex rollout bundles used by 0267. Schemas 1 and 2 share the seat, request and usage payloads.
In schema 2 the writer closes the log with a newline-terminated recording_completed after rollout_ended.
"""
import json
from pathlib import Path

COUNTERS = ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens', 'output_tokens', 'reasoning_output_tokens')


class UnreadableBundle(ValueError):
    """Trace evidence could not be bound to a known event layout and rollout."""


class SeatConflict(ValueError):
    """Two native records disagree about one thread's seat."""


def manifest(trace):
    data = json.loads((trace / 'manifest.json').read_text())
    version = data.get('schema_version') if isinstance(data, dict) else None
    if type(version) is not int or version not in (1, 2):
        raise UnreadableBundle(f'trace schema {version}, expected 1 or 2')
    return data


def events(trace, data, gaps):
    """Yield version-checked events. Preserve usable counters on a torn or unclosed recording."""
    version = data['schema_version']
    closed = False
    with (trace / data['raw_event_log']).open() as log:
        for number, line in enumerate(log, 1):
            try:
                row = json.loads(line)
            except ValueError:
                gaps.append(f'torn line {number}')
                continue
            observed = row.get('schema_version') if isinstance(row, dict) else None
            if type(observed) is not int or observed != version:
                raise UnreadableBundle(f'event schema {observed} at line {number}, expected {version}')
            if version == 2:
                if closed or row['rollout_id'] != data['rollout_id']:
                    raise ValueError(f'event after closure or from another rollout at line {number}')
                if row['seq'] != number:
                    gaps.append(f'expected event {number}, found {row["seq"]}')
                closed = row['payload']['type'] == 'recording_completed' and line.endswith('\n')
            yield row
    if version == 2 and not closed:
        gaps.append('recording did not complete')


def payload(trace, reference):
    data = json.loads((trace / reference['path']).read_text())
    if not isinstance(data, dict):
        raise ValueError(f'expected an object in {reference["path"]}')
    return data


def decode(trace, data, result):
    threads, calls, gaps = result['threads'], result['inferences'], result['gaps']
    compactions = set()
    for row in events(trace, data, gaps):
        try:
            p = row['payload']
            kind = p['type']
            if kind == 'thread_started':
                seat = threads.setdefault(p['thread_id'], {})
                seat['agent_path'] = p.get('agent_path')
                if p.get('metadata_payload'):
                    seat['model'] = payload(trace, p['metadata_payload']).get('model')
            elif kind == 'protocol_event_observed' and p['event_type'] == 'session_configured':
                meta = payload(trace, p['event_payload'])
                thread = meta['thread_id']
                seat = threads.setdefault(thread, {})
                for field, value in (('model', meta.get('model')), ('effort', meta.get('reasoning_effort'))):
                    if seat.get(field) is not None and seat[field] != value:
                        reason = f'{thread}: configured {field} {value} disagrees with {seat[field]}'
                        result['seat_conflicts'].append((thread, reason))
                    seat[field] = value
            elif kind == 'inference_started':
                calls[p['inference_call_id']] = dict(thread=p['thread_id'], model=p['model'], usage=None)
            elif kind == 'inference_completed':
                call = calls.setdefault(p['inference_call_id'], dict(thread=None, model=None, usage=None))
                usage = payload(trace, p['response_payload']).get('token_usage')
                if isinstance(usage, dict) and all(type(usage.get(k)) is int and usage[k] >= 0 for k in COUNTERS):
                    call['usage'] = {k: usage[k] for k in COUNTERS}
            elif kind in ('compaction_request_started', 'compaction_request_completed'):
                # The pinned compact endpoint returns replacement items without per-request token counters.
                compactions.add(p['compaction_request_id'])
            elif kind == 'thread_ended':
                threads.setdefault(p['thread_id'], {})['status'] = p['status']
            elif kind == 'rollout_ended':
                result['status'] = p['status']
        except (OSError, ValueError, KeyError, TypeError) as exc:
            gaps.append(f'unreadable event {row.get("seq")}: {exc}')
    gaps.extend(f'inference {call} without completed usage' for call, item in calls.items() if item['usage'] is None)
    gaps.extend(f'compaction request {request} has no native usage' for request in sorted(compactions))
    if result.get('status') is None:
        gaps.append('rollout did not end')



class Rollouts(list):
    """0233 iterates identified rollouts. Keep errors from unidentifiable bundles outside its session census."""

    def __init__(self):
        super().__init__()
        self.bundle_gaps = []


def load(root):
    rollouts = Rollouts()
    for trace in sorted(Path(root).glob('trace-*')):
        try:
            data = manifest(trace)
            result = dict(trace=trace.name, rollout_id=data['rollout_id'], threads={}, inferences={}, gaps=[],
                          seat_conflicts=[])
            decode(trace, data, result)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            # Includes an unknown schema on any row. Never count a partially decoded unsupported bundle.
            rollouts.bundle_gaps.append(f'{trace.name}: {exc}')
        else:
            rollouts.append(result)
    return rollouts

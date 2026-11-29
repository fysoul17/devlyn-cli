"""Host-only observer of docker start -a's existing output file. The owner never writes to our pipe."""
from concurrent.futures import ThreadPoolExecutor
import datetime
import hashlib
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time

from cut_copy import Changed, MIB, directory, regular

HERE = Path(__file__).resolve().parent
ARCHIVES = 4 * MIB
MAX_CUTS = 64


def triggers(engine, event):
    if engine == 'claude':
        if event.get('type') == 'assistant':
            for b in event['message']['content']:
                if b['type'] == 'tool_use' and b['name'] in ('Agent', 'Task'):
                    yield b['id']
        return
    item = event.get('item') or event.get('payload') or event
    source = item.get('source')
    review = isinstance(source, dict) and source.get('subagent') == 'review'
    if (item.get('type') == 'collab_tool_call' and item.get('tool') == 'spawn_agent'
            or item.get('type') in ('entered_review_mode', 'review_thread_started')
            or review and event.get('type') in ('session_meta', 'thread.started')):
        yield item.get('id') or event.get('thread_id') or event.get('uuid')


def copy(trigger_ns):
    argv = [sys.executable, '-IB', str(HERE / 'cut_copy.py'), str(ARCHIVES), str(trigger_ns)]
    proc = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8)
    if proc.returncode == 3:
        raise Changed('concurrent product change')
    if proc.returncode or not 0 < len(proc.stdout) <= ARCHIVES:
        raise ValueError(f'copy exit {proc.returncode}, or size limit')
    return proc.stdout


def stamp(event, raw, line, offset):
    key = event.get('uuid') or (event.get('item') or {}).get('id') or event.get('thread_id')
    return dict(line=line, offset=offset, event_id=str(key)[:128] if key else None, sha256=hashlib.sha256(raw).hexdigest(),
                type=str(event['type'])[:64], seen_ns=time.time_ns())


def write(path, value):
    temp = path.with_suffix('.tmp')
    body = json.dumps(value, separators=(',', ':')) + '\n'
    if len(body) > 8192:
        raise ValueError('event metadata limit')
    temp.write_text(body)
    temp.replace(path)


def take(trigger_ns, fd, owner_fd, copier):
    start = time.time_ns()
    data, reason, raced = b'', None, False
    try:
        data = copier(trigger_ns)
    except Changed:
        raced = True
        reason = 'product changed or missing at the review boundary'
    except Exception as exc:
        reason = f'snapshot unavailable ({type(exc).__name__})'
    # Sample high-water marks AFTER the copy, even if the tailer hasn't read those bytes yet.
    end = time.time_ns()
    size = os.fstat(fd).st_size
    owner_size = size if fd == owner_fd else os.fstat(owner_fd).st_size
    return data, dict(start_ns=start, end_ns=end, stream_bytes=size, stdout_bytes=owner_size,
                      host_passes=2 if data else 0, missing=reason, raced=raced)


def review_rollouts(visited):
    """Only a new dedicated thread's first native session_meta. The pinned exec translator omits it."""
    try:
        with directory('home/.codex/sessions') as sessions:
            for base, dirs, names, fd in os.fwalk('.', dir_fd=sessions, follow_symlinks=False):
                dirs[:] = [n for n in dirs if n.isdigit()]
                for name in names:
                    path = str(Path(base) / name)
                    if path in visited or not (name.startswith('rollout-') and name.endswith('.jsonl')):
                        continue
                    with regular(fd, name) as src:
                        raw = src.readline(1 << 20)
                        if not raw.endswith(b'\n'):
                            continue
                        event = json.loads(raw)
                        visited.add(path)
                        if event.get('type') == 'session_meta' and list(triggers('codex', event)):
                            yield path, os.fdopen(os.dup(src.fileno()), 'rb')
    except FileNotFoundError:
        return


def follow(engine, stopped, copier=copy):
    dest = Path('review-cuts')
    dest.mkdir(mode=0o700)
    records, active, wait_next, seen, visited = [], {}, {}, set(), set()
    used = 0
    overflow = False
    hashes, buffer = {}, {}
    streams = {'stdout': open('run/stdout', 'rb')}
    next_scan = 0
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            while True:
                done = stopped()
                dirty = set()
                if engine == 'codex' and time.monotonic() >= next_scan:
                    for key, stream in review_rollouts(visited):
                        stream.seek(0)
                        streams[key] = stream
                    next_scan = time.monotonic() + .1
                for source, stream in streams.items():
                    line, offset, partial = buffer.get(source, (0, 0, b''))
                    # Process in bounded batches so another stream or a completed copy gets serviced.
                    for _ in range(256):
                        raw = partial + stream.readline()
                        if not raw.endswith(b'\n'):
                            partial = raw
                            break
                        partial = b''
                        prefix = hashes.setdefault(source, hashlib.sha256())
                        prefix.update(raw)
                        line += 1
                        pos, offset = offset, offset + len(raw)
                        if not raw.strip():
                            continue
                        event = json.loads(raw)
                        ref = stamp(event, raw, line, pos)
                        ref['prefix_sha256'] = prefix.hexdigest()
                        for i in wait_next.pop(source, []):
                            records[i]['next'] = ref
                            dirty.add(i)
                        if source == 'stdout':
                            for i, rec in enumerate(records):
                                if ('next_stdout' in rec and rec['next_stdout'] is None
                                        and offset > rec['stdout_bytes_at_seen']):
                                    rec['next_stdout'] = ref
                                    dirty.add(i)
                        for key in triggers(engine, event):
                            key = key or f'line-{line}'
                            identity = source, key
                            if identity in seen:
                                continue
                            if len(records) >= MAX_CUTS:
                                if not overflow:
                                    write(dest / 'limit.json', dict(first_missing=ref, reason='cut limit'))
                                    overflow = True
                                continue
                            seen.add(identity)
                            i = len(records)
                            rec = dict(source=source, id=str(key)[:256], trigger=ref, next=None,
                                       missing='copy unfinished')
                            records.append(rec)
                            wait_next.setdefault(source, []).append(i)
                            if source != 'stdout':
                                rec['stdout_bytes_at_seen'] = os.fstat(streams['stdout'].fileno()).st_size
                                rec['next_stdout'] = None
                            if used >= ARCHIVES or done:
                                rec['missing'] = 'archive limit or owner ended'
                            else:
                                trigger_ns = ref['seen_ns']
                                if event.get('timestamp'):
                                    timestamp = datetime.datetime.fromisoformat(event['timestamp'])
                                    trigger_ns = min(trigger_ns, int(timestamp.timestamp() * 1e9))
                                active[i] = pool.submit(take, trigger_ns, stream.fileno(), streams['stdout'].fileno(), copier)
                            dirty.add(i)
                    buffer[source] = line, offset, partial
                for i, future in list(active.items()):
                    if future.done():
                        data, timing = future.result()
                        rec = records[i]
                        rec.update(timing)
                        if data and len(data) <= ARCHIVES - used:
                            (dest / f'{i}.tar.gz').write_bytes(data)
                            used += len(data)
                            rec['archive_sha256'] = hashlib.sha256(data).hexdigest()
                        elif data:
                            rec['missing'] = 'cell archive limit'
                        del active[i]
                        dirty.add(i)
                drained = done and all(s.tell() >= os.fstat(s.fileno()).st_size for s in streams.values())
                for i in dirty:
                    write(dest / f'{i}.json', records[i])
                if drained and not active:
                    break
                time.sleep(.01)
        finally:
            for stream in streams.values():
                stream.close()


if __name__ == '__main__':
    try:
        follow(*sys.argv[1:], lambda: bool(select.select([sys.stdin], [], [], 0)[0]))
    except Exception as exc:
        # No product data, command, environment or tool output belongs in the error record.
        write(Path('review-cuts/error.json'), dict(missing=f'watcher failed ({type(exc).__name__})'))

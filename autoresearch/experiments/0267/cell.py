"""0267 owner: 0237's v1 lifecycle (0233's with explicit Docker init), plus four things.

A B cell's plan names the frozen package folder (plan['install']), mounted read-only at /install so `devlyn run` can
start the engine; A has no such mount. run/result.json records how the owner container ended (Docker's OOMKilled
flag and exit code), so run_cell.py can tell a memory kill from an owner outcome. identity() holds a Codex session
that started before the owner to no model (DESIGN Q7). And the credential copy, volume and container are acquired
inside the lifecycle that removes them (run). mounts() and create_argv() are the container a cell runs in;
instructions.py's launch probe (DESIGN Q2) runs its probes in the same container, without credentials.
"""
from collections import Counter, defaultdict
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import time
import uuid

HERE = Path(__file__).resolve().parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


legacy = load('cell0233_0267', HERE.parent / '0233/cell.py')
codex_trace = load('codex_trace0267', HERE / 'codex_trace.py')
base = legacy.base
evidence = legacy.evidence
evidence.traces.load = codex_trace.load
# 0233's seat reader uses the same parent defaults as codex_toml.
evidence.TASKS['routes']['codex']['owner'] = json.loads((HERE / 'codex-owner.json').read_text())
lines, docker = legacy.lines, legacy.docker
preserve_tmp = legacy.preserve_tmp


def native_rollouts(out):
    """0233's turn-context reader with 0.169.1 SessionMeta.parent_thread_id for dedicated review threads."""
    found = {}
    for path in (out / 'home/.codex/sessions').rglob('*.jsonl'):
        rows = lines(path)
        meta = next((r['payload'] for r in rows if r.get('type') == 'session_meta'), None)
        if meta is None:
            continue
        source = meta.get('source')
        sub = source.get('subagent') if isinstance(source, dict) else None
        parent = meta.get('parent_thread_id')
        if isinstance(sub, dict) and 'thread_spawn' in sub:
            spawn_parent = sub['thread_spawn']['parent_thread_id']
            if parent is not None and parent != spawn_parent:
                raise ValueError('native child parent differs from thread_spawn')
            parent = spawn_parent
        contexts = [r['payload'] for r in evidence.usage0222.own_events(rows) if r.get('type') == 'turn_context']
        found[meta['id']] = dict(models={r.get('model') for r in contexts} - {None},
                                 efforts={r.get('effort') for r in contexts} - {None},
                                 parent=parent, review=sub == 'review')
    return found


evidence.native_rollouts = native_rollouts
_inventory = evidence.inventory


def identity_inventory(out, plan):
    inventory = _inventory(out, plan)
    rollouts = inventory['rollouts']
    if rollouts.bundle_gaps:
        raise codex_trace.UnreadableBundle('; '.join(rollouts.bundle_gaps))
    conflicts = [reason for rollout in rollouts for thread, reason in rollout['seat_conflicts']
                 if inventory['seated'][thread]['seat'] in ('owner', 'child')]
    if conflicts:
        raise codex_trace.SeatConflict('; '.join(conflicts))
    return inventory


evidence.inventory = identity_inventory


def agent_launches(rows, session):
    """2.1.332 puts the tool_use_id in the user result block and agentId on its enclosing event."""
    calls, results = defaultdict(set), defaultdict(set)
    for row in rows:
        if row.get('sessionId') != session or row.get('isSidechain') is not False or row.get('agentId'):
            continue
        blocks = (row.get('message') or {}).get('content')
        if not isinstance(blocks, list):
            continue
        if row.get('type') == 'assistant' and not row.get('isApiErrorMessage') and row['message'].get('model') != '<synthetic>':
            for block in blocks:
                if isinstance(block, dict) and block.get('type') == 'tool_use' and isinstance(block.get('id'), str):
                    args = block.get('input') or {}
                    launch = block.get('name') == 'Agent' and isinstance(args, dict) and not args.get('resume')
                    model = args.get('model') if launch else None
                    calls[block['id']].add(model if isinstance(model, str) else None)
        elif row.get('type') == 'user' and isinstance(detail := row.get('toolUseResult'), dict):
            returned = [b for b in blocks if isinstance(b, dict) and b.get('type') == 'tool_result']
            agent = detail.get('agentId')
            if isinstance(agent, str) and agent and detail.get('status') != 'subagent_resumed':
                call = returned[0] if len(returned) == 1 else {}
                key = call.get('tool_use_id')
                results[agent].add(key if isinstance(key, str) and not call.get('is_error') else None)
    counts = Counter(call for ids in results.values() for call in ids)
    launches = {}
    for agent, ids in results.items():
        if len(ids) == 1:
            call, = ids
            if call and counts[call] == 1 and len(calls[call]) == 1 and (model := next(iter(calls[call]))):
                launches[agent] = (call, model)
    return launches


def inferences(rows):
    """The same assistant records and model spelling as 0233 evidence.transcripts, before grouping by session."""
    for row in rows:
        message = row.get('message') or {}
        if row.get('type') == 'assistant' and not row.get('isApiErrorMessage') and message.get('model') != '<synthetic>':
            yield row, str(message.get('model')).split('[')[0]


def binding_rows(path):
    """Only complete, regular transcripts can prove an exception. 0233 still checks the readable records."""
    if path.is_symlink():
        return None
    try:
        rows = [json.loads(line) for line in path.read_bytes().splitlines() if line.strip()]
    except ValueError:
        return None
    return rows if all(isinstance(row, dict) for row in rows) else None


def counter_sum(values):
    return sum(values) if values and all(type(n) is int and n >= 0 for n in values) else None


def usage_pair(usage, input_keys, output_key):
    if not isinstance(usage, dict):
        return None, None
    return counter_sum([usage.get(k) for k in input_keys]), counter_sum([usage.get(output_key)])


def sum_pairs(pairs):
    return counter_sum([i for i, _ in pairs]), counter_sum([o for _, o in pairs])


def child_usage(messages, child_counts):
    """Count each API message once. Its child must be unique and its terminal blocks must agree on usage."""
    terminal = defaultdict(set)
    for row, _ in messages:
        message = row['message']
        mid = message.get('id')
        if not isinstance(mid, str) or not mid or child_counts[mid] != 1:
            return None, None
        pairs = terminal[mid]
        if message.get('stop_reason'):
            pairs.add(usage_pair(message.get('usage'), ('input_tokens', 'cache_creation_input_tokens',
                                                        'cache_read_input_tokens'), 'output_tokens'))
    if any(len(pairs) != 1 for pairs in terminal.values()):
        return None, None
    return sum_pairs([pair for pairs in terminal.values() for pair in pairs])


def claude_identity(out, plan, result):
    """Amendment 1. The owner and its Agent transcripts share a sessionId and a modelUsage envelope."""
    listed = result['owner_chosen_subagents'] = []
    stream = lines(out / 'run/stdout')
    session = next((r.get('session_id') for r in stream if r.get('type') == 'system' and r.get('subtype') == 'init'), None)
    paths = sorted((out / 'home/.claude/projects').rglob('*.jsonl'))
    owners = [p for p in paths if p.stem == session and p.parent.parent == out / 'home/.claude/projects']
    launches = agent_launches(binding_rows(owners[0]) or (), session) if len(owners) == 1 else {}
    child_dir = owners[0].with_suffix('') / 'subagents' if launches else None
    stream_models = defaultdict(set)
    for row, model in inferences(stream):
        stream_models[row.get('parent_tool_use_id')].add(model)
    retained = set()
    separate = {s['session'] for s in result['owner_launched_sessions'] if s['engine'] == 'claude'}
    bound, child_counts = [], Counter()
    for path in (paths if launches else ()):
        agent = path.stem.removeprefix('agent-')
        launch = launches.get(agent) if path == child_dir / f'agent-{agent}.jsonl' else None
        rows = binding_rows(path) if launch else None
        messages = list(inferences(lines(path) if rows is None else rows))
        transcript_models = {m for _, m in messages}
        models = sorted(transcript_models | stream_models[launch[0]]) if launch else []
        if (rows is None or not messages or not all(m.startswith(f'claude-{launch[1]}-') for m in models)
                or any(row.get('sessionId') != session or row.get('agentId') != agent
                       or row.get('isSidechain') is not True for row, _ in messages)):
            retained.update((row.get('sessionId'), m) for row, m in messages if row.get('sessionId') not in separate)
            continue
        stream_models[launch[0]].difference_update(transcript_models)
        bound.append((agent, launch, models, messages))
        child_counts.update({mid for row, _ in messages if isinstance(mid := row['message'].get('id'), str)})
    child_totals = defaultdict(list)
    for agent, (call, requested), models, messages in bound:
        totals = []
        for model in models:
            pair = child_usage([(row, m) for row, m in messages if m == model], child_counts)
            child_totals[model].append(pair)
            totals.append(pair)
        inp, output = sum_pairs(totals)
        listed.append(dict(agent_id=agent, tool_use_id=call, requested_model=requested,
                           models=models, input_tokens=inp, output_tokens=output))

    # Do not excuse the same model on the main thread, or on another, unbound child (including stream-only evidence).
    owner_models = set().union(*stream_models.values())
    violations = result['violations']
    for model in sorted(owner_models - {plan['model']}):
        entry = f'claude owner ran {model}'
        if not legacy.INTERNAL.match(model) and entry not in violations:
            violations.append(entry)
    # Both violations require positive attribution across every envelope alias and every bound child of the model.
    final = next((r for r in reversed(stream) if r.get('type') == 'result'), {})
    envelope = defaultdict(list)
    if isinstance(final.get('modelUsage'), dict):
        for raw, usage in final['modelUsage'].items():
            envelope[raw.split('[')[0]].append(usage_pair(usage, ('inputTokens', 'cacheCreationInputTokens',
                                                                 'cacheReadInputTokens'), 'outputTokens'))
    exempt = set()
    retained_models = {m for _, m in retained}
    for model, totals in child_totals.items():
        child_in, child_out = sum_pairs(totals)
        env_in, env_out = sum_pairs(envelope[model])
        if None in (child_in, child_out, env_in, env_out) or env_in > child_in or env_out > child_out:
            continue
        if (session, model) not in retained:
            exempt.add(f'claude session {session} ran {model}')
        if model not in owner_models and model not in retained_models:
            exempt.add(f'claude owner ran {model}')
    result['violations'] = [v for v in violations if v not in exempt]
    if result['violations'] or result['owner'] == 'MISMATCH':
        result['status'] = 'MISMATCH'
    elif result['status'] == 'MISMATCH':
        result['status'] = 'UNVERIFIED' if result['gaps'] and result['owner'] == 'MATCH' else result['owner']
    return result


def identity(out, plan):
    """0233's identity with Amendment 1 for Claude and DESIGN Q7 for Codex. `devlyn run codex` reads its config through `codex app-server`
    before it starts the owner, so in a Codex cell a traced session whose trace did not start at or after the owner's
    first trace was not launched by the owner: holding a model seat or running an inference there is a violation. A
    session the owner launches stays listed only, as 0233 lists it."""
    try:
        result = legacy.identity(out, plan)
    except codex_trace.UnreadableBundle as exc:
        return dict(status='UNVERIFIED', owner='UNVERIFIED', gaps=[str(exc)], violations=[],
                    owner_launched_sessions=None, codex_seats={})
    except codex_trace.SeatConflict as exc:
        return dict(status='MISMATCH', owner='UNVERIFIED', gaps=[], violations=[str(exc)],
                    owner_launched_sessions=None, codex_seats={})
    if plan['engine'] == 'claude':
        return claude_identity(out, plan, result)
    started = {}
    for manifest in (out / 'cell/trace').glob('trace-*/manifest.json'):
        try:
            record = codex_trace.manifest(manifest.parent)
        except (OSError, ValueError):
            continue  # the trace reader already records an unreadable manifest as a gap
        if isinstance(record, dict) and isinstance(record.get('started_at_unix_ms'), int):
            started[record.get('rollout_id')] = record['started_at_unix_ms']
    owner = min((started[thread] for thread, (seat, _, _) in result['codex_seats'].items()
                 if seat == 'owner' and thread in started), default=None)
    early = [s for s in result['owner_launched_sessions'] if s['engine'] == 'codex' and s['model']
             and not (owner is not None and started.get(s['session'], owner - 1) >= owner)]
    result['violations'] += [f'codex session {s["session"]} did not start after the owner and ran {s["model"]}'
                             for s in early]
    if early:
        result['status'] = 'MISMATCH'
    return result


def mounts(plan, credentials=()):
    """The owner container's bind mounts: the cell's folders, the given credential files and, for B, the package."""
    found = [(Path(plan['cell']), '/cell', False), (Path(plan['home']), '/home/participant', False),
             (Path(plan['control']), '/control', True), (Path(plan['harness']), '/harness', True), *credentials]
    if plan.get('install'):
        found.append((Path(plan['install']), '/install', True))
    return found


def create_argv(plan, name, volume, binds, env, command):
    """`docker create` arguments for a cell's container: its limits, its /tmp volume, mounts, environment and command."""
    argv = ['create', '--init', '--name', name, '--label', 'devlyn.task=0233', '--network', 'bridge', '--cap-drop', 'ALL',
            '--security-opt', 'no-new-privileges', '--security-opt', 'seccomp=unconfined', '--read-only',
            '--restart=no', '--pids-limit', '256', '--memory', '4g', '--cpus', '2',
            # Codex keeps per-process helper links under CODEX_HOME/tmp/arg0; on the host bind mount a second codex
            # process's janitor cannot see the live lock and deletes them (0224 Amendment 1).
            '--tmpfs', '/home/participant/.codex/tmp:rw,nosuid,exec,uid=501,gid=501', '-w', '/cell/work',
            '--mount', f'type=volume,src={volume},dst=/tmp']
    for src, dst, readonly in binds:
        argv += ['--mount', f'type=bind,src={src},dst={dst}' + (',readonly' if readonly else '')]
    for key, value in env.items():
        argv += ['--env', f'{key}={value}']
    return argv + [plan['image'], *command]


def run(out, runtime):
    """The owner's container from the cell's first credential copy to its teardown. Everything acquired (the per-cell
    credential copy, the /tmp volume, the container) is acquired inside the lifecycle whose finally ends it, so an
    exception anywhere after the copy is made leaves no copy in scratch and no volume or container behind."""
    plan = json.loads((out / 'plan.json').read_text())
    record_dir = out / 'run'
    record_dir.mkdir(exist_ok=False)
    auth = Path(runtime['auth'])
    secret = Path(runtime['scratch']) / 'credentials' / plan['name']
    name = 'devlyn-0231-' + uuid.uuid4().hex
    # /tmp is a per-cell Docker volume, copied to plan['tmp'] after teardown: Codex's Linux sandbox refuses to run any
    # command when /tmp is a host bind mount (0232 SMOKE), which would disable sandboxed Codex children.
    volume = 'devlyn-0233-tmp-' + uuid.uuid4().hex
    record = dict(source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    cid, start, status = None, time.monotonic(), None
    try:
        secret.mkdir(parents=True, exist_ok=False)  # a copy a killed run left is an error, and the finally removes it
        shutil.copyfile(auth / 'claude.json', secret / 'claude.json')
        (secret / 'claude.json').chmod(0o600)
        home = Path(plan['home'])
        (home / '.claude/.credentials.json').touch()
        (home / '.codex/auth.json').touch()
        credentials = [(auth / 'codex.json', '/home/participant/.codex/auth.json', True),
                       (secret / 'claude.json', '/home/participant/.claude/.credentials.json', False)]
        record['tmp_volume'] = volume  # from here on the volume may exist
        docker('volume', 'create', '--label', 'devlyn.task=0233', volume)
        argv = create_argv(plan, name, volume, mounts(plan, credentials), plan['env'], plan['argv'])
        record.update(create_argv=argv, started_at=time.time())
        (record_dir / 'started.json').write_text(json.dumps(record, indent=2))
        cid = docker(*argv)
        start = time.monotonic()
        with (record_dir / 'stdout').open('xb') as stdout, (record_dir / 'stderr').open('xb') as stderr:
            process = subprocess.Popen(['docker', 'start', '-a', cid], stdout=stdout, stderr=stderr)
            try:
                code = process.wait(timeout=plan['wall_seconds'])
                status = 'EXITED_0' if code == 0 else 'EXITED_NONZERO'
            except subprocess.TimeoutExpired:
                status = 'HANG_TIMEOUT'
    finally:
        try:  # the credential copy is removed whatever the teardown and the record's write do, an interrupt included
            record.update(owner_status=status, seconds=time.monotonic() - start)
            try:
                if cid is None and (record_dir / 'started.json').is_file():  # `docker create` gave no answer, yet
                    cid = docker('ps', '-aq', '--no-trunc', '--filter', f'name=^/{name}$') or None  # may have made it
                if cid is not None:
                    if json.loads(docker('inspect', cid))[0]['State']['Running']:
                        docker('kill', cid)
                    state = json.loads(docker('inspect', cid))[0]['State']
                    record['container'] = dict(oom_killed=state.get('OOMKilled'), exit_code=state.get('ExitCode'))
                    if state['Running'] or state['Pid'] != 0:
                        raise RuntimeError('container survived kill')
                    docker('rm', cid)
                if 'tmp_volume' in record:
                    preserve_tmp(volume, Path(plan['tmp']), plan['image'])
                record['teardown'] = 'CLEAN'
            except (OSError, RuntimeError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as exc:
                stderr = getattr(exc, 'stderr', None)  # bytes on a timeout, even when the call asked for text
                stderr = stderr.decode(errors='replace') if isinstance(stderr, bytes) else stderr
                record.update(teardown='FAILED', teardown_error=' '.join(filter(None, (str(exc), stderr))))
            (record_dir / 'result.json').write_text(json.dumps(record, indent=2))  # before the removal: never lost to it
        finally:
            try:
                if secret.exists():
                    shutil.rmtree(secret)
            except OSError as exc:
                record.update(teardown='FAILED', teardown_error=' '.join(filter(None, (
                    record.get('teardown_error'), f'credential copy not removed: {exc}'))))
                (record_dir / 'result.json').write_text(json.dumps(record, indent=2))
    try:
        record['identity'] = identity(out, plan)
    except (OSError, ValueError, KeyError, TypeError) as exc:  # an apparatus defect: stop, but with a record
        record['identity'] = dict(status='UNVERIFIED', violations=[f'identity check failed: {exc}'])
    (record_dir / 'result.json').write_text(json.dumps(record, indent=2))
    (out / 'final.txt').write_text(base.final_message(lines(record_dir / 'stdout'), plan['engine']))
    return record

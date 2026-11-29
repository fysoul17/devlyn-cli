"""Verify a live cut against the sealed owner transcript before letting Q9 grade its product."""
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tarfile

import locate
import reviews
from replay_shell import Undetermined


INSPECTIONS = {'Read', 'Glob', 'Grep', 'TodoWrite', 'TaskList', 'TaskGet', 'TaskOutput',
               'ToolSearch', 'WebFetch', 'WebSearch'}


def product_calls(rows, line, cut_id, end_line, end_ns):
    calls, results, _ = reviews.claude_tools(rows)
    finished = {e['task_id'] for n, e in rows if n < line and e.get('task_id') and e.get('type') == 'system'
                and e.get('subtype') == 'task_notification' and e.get('status') in ('completed', 'failed', 'stopped')}
    # Every non-inspection tool can change the product. Include child and parallel blocks, calls still
    # outstanding at the trigger, and a delayed write timestamped inside the interval by the engine.
    stamps = {n: e.get('timestamp') for n, e in rows}
    for key, call in calls.items():
        if key == cut_id or call['name'] in INSPECTIONS:
            continue
        n = call['line']
        result = results.get(key)
        if n < line:
            if not result or result[2] >= line:
                raise Undetermined(f'outstanding tool overlaps snapshot at line {n}')
            detail = result[1] if isinstance(result[1], dict) else {}
            background = detail.get('backgroundTaskId') or detail.get('taskId')
            asynchronous = (call['input'].get('run_in_background') or background or detail.get('status') == 'async_launched'
                            or call['name'] == 'Bash' and (any(detail.get(k) for k in (
                                'interrupted', 'timedOutAfterMs', 'backgroundedByAssistant', 'backgroundedByUser'))
                                or re.search(r'moved to (?:the )?background', str(result[0].get('content', '')), re.I)))
            if asynchronous and background not in finished:
                raise Undetermined(f'background tool overlaps snapshot at line {n}')
        elif n <= end_line or (stamps[n] and datetime.datetime.fromisoformat(stamps[n]).timestamp() * 1e9 <= end_ns):
            raise Undetermined(f'product-changing tool inside snapshot interval at line {n}')
    # A completed trigger inside the copy interval can hide work in the just-launched CLI or native child.
    trigger_result = results.get(cut_id)
    if trigger_result and trigger_result[2] <= end_line:
        raise Undetermined('review returned before the snapshot ended')
    for key, (_, _, n) in results.items():
        if line <= n <= end_line and key not in calls:
            raise Undetermined('unbound tool result inside snapshot interval')
    for n, event in rows:
        if not line < n <= end_line:
            continue
        kind, subtype = event.get('type'), event.get('subtype')
        if kind in ('assistant', 'user', 'rate_limit_event'):
            continue
        if kind == 'system' and subtype in ('init', 'task_started', 'thinking_tokens'):
            continue
        if (kind == 'tool_progress' and event.get('tool_name') in INSPECTIONS
                or kind == 'system' and subtype == 'task_progress' and event.get('last_tool_name') in INSPECTIONS):
            continue
        raise Undetermined(f'unverified activity inside snapshot interval at line {n}')
    return calls, results


def boundary(cell, rows, rec, line, key):
    data = (cell / 'run/stdout').read_bytes()
    fence = rec['stream_bytes']
    if not (rec['trigger']['seen_ns'] <= rec['start_ns'] <= rec['end_ns']
            and fence == rec['stdout_bytes'] and 0 <= fence <= len(data)):
        raise Undetermined('invalid snapshot timing or transcript boundary')
    offset = end_line = 0
    refs = []
    prefix = hashlib.sha256()
    for n, raw in enumerate(data.splitlines(keepends=True), 1):
        prefix.update(raw)
        if raw.strip():
            if offset < fence:
                end_line = n
            if n >= line and len(refs) < 2:
                refs.append((n, offset, hashlib.sha256(raw).hexdigest(), prefix.hexdigest()))
                if n == line and fence < offset + len(raw):
                    raise Undetermined('snapshot ended before its trigger')
        offset += len(raw)
    expected = [rec['trigger'], *([rec['next']] if rec['next'] else [])]
    if refs != [(ref['line'], ref['offset'], ref['sha256'], ref['prefix_sha256']) for ref in expected]:
        raise Undetermined('snapshot trigger or first subsequent event differs from transcript')
    return product_calls(rows, line, key, end_line, rec['end_ns'])


def cross_check(trees, calls, results, line):
    latest = {}
    for key, call in calls.items():
        if call['line'] >= line or call['name'] not in ('Edit', 'Write'):
            continue
        inp = call['input']
        path = Path(inp['file_path'])
        if not path.is_absolute() or '..' in path.parts:
            raise Undetermined('unbound native file path')
        roots = [root for root in trees if Path(root) in path.parents]
        if not roots:
            raise Undetermined('native file operation outside captured product roots')
        root = max(roots, key=len)
        rel = path.relative_to(root)
        if rel.parts[0] in ('.git', '.devlyn'):
            continue
        block, detail, _ = results[key]
        if (block.get('is_error') or not isinstance(detail, dict) or detail.get('userModified')
                or detail.get('filePath') != str(path)):
            raise Undetermined(f'unproved native file operation at line {call["line"]}')
        prior = latest.get((root, str(rel)))
        original = detail.get('originalFile')
        if prior and (not isinstance(original, str) or hashlib.sha256(original.encode()).hexdigest() != prior):
            raise Undetermined('successive native file postimage and preimage differ')
        if call['name'] == 'Write':
            post = inp['content']
            if detail.get('content') != post:
                raise Undetermined('Write result differs from its request')
        else:
            old, new = inp['old_string'], inp['new_string']
            all_matches = inp.get('replace_all', False)
            pre = detail.get('originalFile')
            if (not isinstance(pre, str) or not old or old not in pre or not all_matches and pre.count(old) != 1
                    or detail.get('oldString') != old or detail.get('newString') != new
                    or detail.get('replaceAll', False) != all_matches):
                raise Undetermined('Edit result differs from its request')
            post = pre.replace(old, new, -1 if all_matches else 1)
        latest[root, str(rel)] = hashlib.sha256(post.encode()).hexdigest()
    for (root, name), sha in latest.items():
        if trees[root].get(name, '').partition(':')[0] != sha:
            raise Undetermined(f'native Edit/Write postimage differs from snapshot at {name}')


def gradeable_links(files):
    """Verify link chains against manifest names without opening their targets on the host."""
    for name, entry in files.items():
        if not entry.startswith('link:'):
            continue
        remaining = list(reversed(Path(name).parts))
        parts, hops = [], 0
        while remaining:
            part = remaining.pop()
            if part == '..':
                if not parts:
                    raise Undetermined('link outside pre-review product')
                parts.pop()
                continue
            target = files.get('/'.join([*parts, part]), '')
            if target.startswith('link:'):
                path = Path(target[5:])
                hops += 1
                if path.is_absolute() or hops > 40:
                    raise Undetermined('absolute or looping link in pre-review product')
                remaining.extend(reversed(path.parts))
            else:
                parts.append(part)


def archive_product(cell, root, data, calls, results, line, timing):
    baseline = json.loads((cell / 'baseline.json').read_text())
    if not (cell / 'snapshot').is_dir():
        raise Undetermined('final grading snapshot unavailable')
    final = locate.packet.tree(cell / 'snapshot')
    pre = root / 'pre/snapshot'
    pre.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as tar:
        manifest = json.load(tar.extractfile('manifest.json'))
        # A bind mount may use host timestamps and /tmp uses the guest clock. The guest timestamp was
        # sampled before host end. Use the earlier possible trigger in either clock domain.
        earliest = timing['trigger']['seen_ns'] + min(0, manifest['clock_ns'] - timing['end_ns'])
        if manifest['latest_change_ns'] >= earliest:
            raise Undetermined('product or directory changed within snapshot timing uncertainty')
        trees = manifest['trees']
        for entries in trees.values():
            for name, value in entries.items():
                if isinstance(value, dict):
                    target = value['target']
                    if value != dict(mode='120000', target=target, sha256=hashlib.sha256(os.fsencode(target)).hexdigest()):
                        raise Undetermined('invalid symlink manifest')
                    # locate.copy_tree and packet.tree both use Path.readlink() (e.g. D3's ./pm becomes pm).
                    entries[name] = 'link:' + str(Path(target))
        cross_check(trees, calls, results, line)
        bound = []
        for receipt in manifest['receipts']:
            acceptance = receipt['acceptance']
            sha = acceptance.get('source_sha')
            if (receipt.get('allocation') == 'owned' and receipt.get('baseline') == baseline['allocation_sha']
                    and receipt['anchor'] == '/cell/work' and acceptance.get('task') == receipt.get('task')
                    and sha and sha == receipt.get('source_sha') and acceptance.get('kind') in ('direct', 'loop')
                    and (acceptance['kind'] == 'direct' or acceptance.get('verdict') == 'ACCEPTED')):
                if not re.fullmatch('[0-9a-f]{40}', sha) or not locate.accepted(
                        cell, cell / 'cell/work', receipt, baseline['allocation_sha']):
                    raise Undetermined('accepted object unavailable or unverified')
                bound.append(sha)
        if len(bound) > 1:
            raise Undetermined('multiple accepted receipts at cut')
        if bound:
            locate.raw_tree(['git', *locate.SAFE, '-C', str(cell / 'cell/work')], bound[0], pre)
            gradeable_links(locate.packet.tree(pre))
            return 'accepted ' + bound[0]
        changed = [r for r in trees if trees[r] != baseline['files']]
        if len({locate.same_result(trees[r]) for r in changed}) > 1:
            raise Undetermined('multiple different changed products at cut')
        choice = changed[0] if changed else manifest['anchor']
        files = trees[choice]
        gradeable_links(files)
        for name, value in files.items():
            path = Path(name)
            if (str(path) != name or not path.parts or path.is_absolute() or set(path.parts) & {'.git', '..'}
                    or any(str(parent) in files for parent in path.parents)):
                raise Undetermined('invalid manifest path or file parent')
            dest = pre / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            if value.startswith('link:'):
                dest.symlink_to(value[5:])
                continue
            sha, mode = value.split(':')
            if not re.fullmatch('[a-f0-9]{64}', sha) or not re.fullmatch('[0-7]{1,3}', mode):
                raise Undetermined('invalid product manifest entry')
            if 'node_modules' in path.parts:
                if final.get(name, '').partition(':')[0] == sha:
                    content = (cell / 'snapshot' / path).read_bytes()
                elif baseline['files'].get(name, '').partition(':')[0] == sha:
                    blob = baseline['allocation_sha'] + ':' + name
                    content = subprocess.check_output(['git', *locate.SAFE, '--git-dir', str(cell / 'harness/mirror.git'),
                                                       'cat-file', 'blob', blob], env=locate.ENV)
                else:
                    raise Undetermined('cut dependency unavailable in final or allocation product')
            else:
                content = tar.extractfile('files/' + sha).read()
            if hashlib.sha256(content).hexdigest() != sha:
                raise Undetermined('product bytes differ from snapshot manifest')
            dest.write_bytes(content)
            dest.chmod(int(mode, 8))
        if locate.packet.tree(pre) != files:
            raise Undetermined('materialized snapshot differs from manifest')
        return choice


def observed(cell, root, rows, line, cut, source):
    """None + reason permits the repair-1 fallback. Contradictory evidence always raises."""
    folder = cell / 'review-cuts'
    calls, _, _ = reviews.claude_tools(rows)
    ids = [k for k, c in calls.items() if c['line'] == line and (
        k == cut or cut.startswith('session:') and c['name'] == 'Bash' and reviews.shell_launch(c['input']['command'])[0])]
    if len(ids) != 1:
        raise Undetermined('review start lacks a unique transcript trigger')
    key = ids[0]
    for path in sorted(folder.glob('*.json')):
        if not path.stem.isdigit():
            continue
        rec = json.loads(path.read_text())
        if rec['source'] != 'stdout' or rec['trigger']['line'] != line or rec['id'] != key:
            continue
        if 'end_ns' in rec:
            calls, results = boundary(cell, rows, rec, line, key)
        if rec.get('raced'):
            raise Undetermined('product changed during snapshot copy')
        if rec.get('missing'):
            return None, rec['missing']
        if 'end_ns' not in rec:
            raise Undetermined('snapshot timing missing')
        if source != 'Agent/Task':
            command = calls[key]['input']['command']
            words = shlex.shlex(command, posix=True, punctuation_chars='<>')
            if not reviews.shell_launch(command)[1] or any(set(w) <= {'<', '>'} for w in words):
                raise Undetermined('compound or redirected shell launch has no exact review boundary')
        archive = path.with_suffix('.tar.gz')
        if archive.stat().st_size > 4 << 20:
            raise Undetermined('oversize snapshot archive')
        data = archive.read_bytes()
        if hashlib.sha256(data).hexdigest() != rec['archive_sha256']:
            raise Undetermined('snapshot archive digest mismatch')
        choice = archive_product(cell, root, data, calls, results, line, rec)
        return dict(evidence='live snapshot', record='review-cuts/' + path.name,
                    archive_sha256=rec['archive_sha256'], product=choice,
                    record_sha256=hashlib.sha256(path.read_bytes()).hexdigest()), None
    for path, field in [(folder / 'error.json', 'missing'), (folder / 'limit.json', 'reason'),
                        (cell / 'run/result.json', 'review_watcher_error')]:
        if path.is_file() and (why := json.loads(path.read_text()).get(field)):
            return None, why
    return None, 'no snapshot for first confirmed review'

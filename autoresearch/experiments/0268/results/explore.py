"""Post hoc, not part of 0268's frozen reading: explore.py RUNTIME. Never dispatches models.

Per cell: the owner's calls and mean input per call; the harness text the owner's requests carried (lines of at least
20 characters that appear word for word in the harness's own files, found in tool outputs and injected texts, at four
characters a token, once for every request that carried them); the product diff; and the size of hehehe's run records.
"""
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import records  # noqa: E402

runtime = json.loads(Path(sys.argv[1]).read_text())
out, packages = Path(runtime['output']), Path(runtime['control']) / 'packages'
FILES = {'D': [p for p in (packages / 'D/package').rglob('*') if p.is_file() and 'node_modules' not in p.parts
               and p.suffix in ('.md', '.py', '.sh', '.json')],
         'H': [p for p in (packages / 'H/package/plugins').rglob('*') if p.suffix in ('.md', '.mjs', '.yaml', '.json')]}
LINES = {arm: {line.strip() for p in files for line in p.read_text(errors='replace').splitlines() if len(line.strip()) >= 20}
         for arm, files in FILES.items()}


def strings(value):
    """Every text in a value; a text that is itself JSON (a code cell prints tool results that way) is read inside."""
    if isinstance(value, str):
        try:
            inner = json.loads(value)
        except ValueError:
            inner = value
        if isinstance(inner, (dict, list)):
            yield from strings(inner)
        else:
            yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)


def harness_chars(item, lines):
    return sum(len(line) for text in strings(item.get('output') or item.get('content') or []) for line in text.splitlines()
               if line.strip() in lines)


def carried(cell, owner, lines):
    """Harness characters in every owner request, following its chain of previous responses."""
    context, total, loaded = {}, 0, 0
    for folder in sorted((cell / 'cell/trace').glob('trace-*')):
        rows, payload, _, _ = records.bundle(folder)
        chain = {}
        for row in rows:
            p = row['payload']
            if p['type'] == 'inference_started' and p['thread_id'] == owner:
                request = payload(p['request_payload'])
                new = sum(harness_chars(i, lines) for i in request.get('input') or () if i.get('type') != 'reasoning')
                chain[p['inference_call_id']] = context.get(request.get('previous_response_id'), 0) + new
                total, loaded = total + chain[p['inference_call_id']], loaded + new
            elif p['type'] == 'inference_completed' and p['inference_call_id'] in chain:
                context[p['response_id']] = chain[p['inference_call_id']]
    return loaded // 4, total // 4


print('cell\tcalls\tmean input per call\tharness text loaded\tcarried over all calls\tshare of input\tsource +/-\ttest +/-\trecords chars')
for line in (HERE.parent / 'cells.tsv').read_text().splitlines():
    name, task, arm = line.split('\t')[:3]
    cell, verdict = out / name, json.loads((out / name / 'verdict.json').read_text())
    trace, owner = records.read(cell), records.owner_id(cell)
    mine = [c for c in trace['calls'] if c['thread'] == owner]
    loaded, total = carried(cell, owner, LINES[arm]) if arm in LINES else (0, 0)
    work = cell / 'cell/work'
    subprocess.run(['git', '-C', str(work), 'add', '-N', '.'], check=True, capture_output=True)
    sums = {True: [0, 0], False: [0, 0]}
    for row in subprocess.run(['git', '-C', str(work), 'diff', '--numstat', 'HEAD'], check=True, capture_output=True, text=True).stdout.splitlines():
        added, removed, path = row.split('\t')
        sums[path.startswith('tests/')][0] += int(added)
        sums[path.startswith('tests/')][1] += int(removed)
    subprocess.run(['git', '-C', str(work), 'reset', '-q'], check=True, capture_output=True)
    notes = sum(len(p.read_text(errors='replace')) for p in (work / '.hehehe').rglob('*') if p.is_file())
    print(f'{name}\t{len(mine)}\t{sum(c["input"] for c in mine) // len(mine):,}\t{loaded:,}\t{total:,}\t{total / verdict["usage"]["input_tokens"]:.0%}'
          f'\t+{sums[False][0]}/-{sums[False][1]}\t+{sums[True][0]}/-{sums[True][1]}\t{notes:,}')

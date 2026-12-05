"""Record a finished 0267 cell with 0256's cross-checks and 0267's versioned Codex evidence."""
import importlib.util
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent

_spec = importlib.util.spec_from_file_location('usage0256', HERE.parent / '0256/record_usage.py')
legacy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(legacy)
cell = legacy.load('cell0267u', HERE / 'cell.py')
evidence = legacy.evidence
evidence.traces.load = cell.codex_trace.load
evidence.native_rollouts = cell.native_rollouts


def measure(out):
    plan = json.loads((out / 'plan.json').read_text())
    inv = evidence.inventory(out, plan)
    codex, codex_gaps = legacy.codex(out, inv)
    codex_gaps.extend(inv['rollouts'].bundle_gaps)
    claude, claude_gaps = legacy.claude(out, inv, plan)
    if plan['engine'] == 'codex' and not inv['owner_threads']:
        codex_gaps.append('owner thread missing')
    input_tokens = sum(r['input_tokens'] for r in codex.values()) + sum(
        r['input'] + r['cache_read'] + r['cache_write'] for r in claude.values())
    output_tokens = sum(r['output_tokens'] for r in codex.values()) + sum(r['output'] for r in claude.values())
    status = 'COMPLETE'
    if claude_gaps:
        status = 'UNKNOWN'
    elif codex_gaps:
        partial = input_tokens or output_tokens or inv['rollouts'].bundle_gaps
        status = 'PARTIAL' if partial else 'UNKNOWN'
    return dict(completeness=status, input_tokens=input_tokens, output_tokens=output_tokens,
                gaps=codex_gaps + claude_gaps, codex=codex, claude=claude)


def record(out):
    usage = measure(out)
    (out / 'usage.json').write_text(json.dumps(usage, indent=2))
    return usage


if __name__ == '__main__':
    print(json.dumps(record(Path(sys.argv[1]).resolve())))

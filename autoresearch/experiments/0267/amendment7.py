"""0267 Amendment 7: the archived first attempt of c072-D4-claude-B-r7 gets its graded tree and scope result.

  amendment7.py <runtime.json> c072-D4-claude-B-r7.stop-1

A host step (no Docker, no model) the lead runs once, after the last cell and before README step 19. Under Amendment
6's rule, locate.select chooses the attempt's tree once. The step writes snapshot/ and snapshot.json from that selection
as locate.locate writes them. It then hands the selection to run_cell.stop_evidence through record['snapshot'], the path
that takes a STOP's evidence once its teardown is proved; check.scope's result goes to checks.json. The archived verdict
keeps its bytes. Its SHA-256 is the driver's receipt that c072 has spent its one amended redispatch
(driver.amended_retry_archived).

The step refuses, writing nothing, unless all of these hold: no driver process holds its lane's lock (smoke, claude
or codex), and every measured slot has a final verdict; the attempt is this one; its verdict is the pinned STOP with a
CLEAN teardown; none of its evidence exists; its folder is as the STOP left it (ARCHIVE); and the selection is the
pinned receipt with its one duplicate. The locks stay held until the step ends. The evidence counts as taken only when
what the step wrote equals its rehearsal on a copy of the archive (OUTPUTS), and decide.py takes the scope result only
with that checks.json. Exit 0: evidence taken; 1: refused; 2: not taken (the reason is printed, a graded tree is moved
to snapshot.partial as stop_evidence moves one it does not take, and a second run refuses until the lead has looked).
"""
from contextlib import ExitStack
import fcntl
import importlib.util
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location('amendment7_' + name, HERE / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


driver, decide = load('driver'), load('decide')
cell = driver.cell  # run_cell.py, as the lanes load it
ATTEMPT = driver.AMENDED_LOCATOR_SLOT + '.stop-1'
# Amendment 6's reading of the attempt: its folder as the STOP left it (repair 1's pin, run_cell.tree_sha256: every
# entry's name, type, mode, and bytes or link target), the receipt the amended locator selects, then its one duplicate.
ARCHIVE = '1e6177a159095769254643d0eed9105579c28f5d947199cc06e8ca9f6aaeb6a5'
SELECTED, DUPLICATE = (f'cell/work/.git/devlyn-completion/{receipt}/receipt.json'
                       for receipt in ('6cac994e034d2ce19382526a', '47a22de29709c24a9b7088f1'))
# What the step writes, from its rehearsal on a fresh copy of the archive (2026-12-05): the graded tree
# (run_cell.tree_sha256 without directory modes, which follow the umask), and the SHA-256 of snapshot.json and of
# checks.json (decide.py's pin).
OUTPUTS = {'snapshot': '322c2b6ddaa30851703059d5190e2aa96e55fbb835b9fda9935db499ca6214c0',
           'snapshot.json': 'a52fbf51a5ccfa345a02385347a10351dc3a031c04279b6e2b4b6cffd90b27d0',
           'checks.json': decide.AMENDED_SCOPE[2]}
EVIDENCE = ('snapshot', 'snapshot.json', 'checks.json', 'snapshot.partial')  # stop_evidence's outputs and unchosen's
LANES = ('smoke', 'claude', 'codex')  # each driver process holds driver-<lane>.lock while it runs
FINAL = ('COMPLETE', 'PRODUCT_INCOMPLETE')


class Refused(Exception):
    """The step refuses. Every check runs before the first write."""


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def lanes_done(output, locks):
    """No driver process holds its lane's lock, and every measured slot of both lanes (cells.tsv) has a final verdict,
    of which only the status is read. The locks are taken without creating a file and are held in `locks` until the
    step ends."""
    for lane in LANES:
        lock = output / f'driver-{lane}.lock'
        require(lock.is_file(), f'lane {lane} has no lock file')
        handle = locks.enter_context(lock.open('rb'))
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused(f'lane {lane} is running') from None
    for name, *_ in driver.rows([str(HERE / 'cells.tsv')]):
        status = json.loads((output / f'verdict-{name}.json').read_text()).get('status')
        require(status in FINAL, f'{name} has no final verdict')


def absent(path):
    """Only lstat's FileNotFoundError makes a path absent; any other error refuses."""
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def verified(output, name):
    """The archived attempt, its STOP verdict and its one selection, after every check; refuses on any mismatch."""
    require(name == ATTEMPT, f'this step takes {ATTEMPT} only')
    out, path = output / name, output / f'verdict-{name}.json'
    require(path.is_file() and driver.digest(path) == driver.AMENDED_LOCATOR_STOP,
            f'{path.name} is not the pinned STOP')
    record = json.loads(path.read_text())
    require(record.get('teardown') == 'CLEAN', f'{name}: teardown not recorded as CLEAN')
    present = [entry for entry in EVIDENCE if not absent(out / entry)]
    require(not present, f'{name}: evidence already present: {", ".join(present)}')
    require(cell.tree_sha256(out) == ARCHIVE, f'{name}: the folder is not as the STOP left it')
    selection = cell.locate.select(out, json.loads((out / 'baseline.json').read_text()))
    require(selection.get('receipt') == SELECTED and selection.get('duplicates') == [DUPLICATE],
            f'{name}: the amended locator does not select the pinned receipt with its one duplicate')
    return out, record, selection


def outputs(out):
    """What the step wrote, read as OUTPUTS pins it."""
    return {'snapshot': cell.tree_sha256(out / 'snapshot', directory_modes=False),
            'snapshot.json': driver.digest(out / 'snapshot.json'), 'checks.json': driver.digest(out / 'checks.json')}


def main(runtime_path, name):
    output = Path(json.loads(Path(runtime_path).read_text())['output'])
    with ExitStack() as locks:
        try:
            lanes_done(output, locks)
            out, record, selection = verified(output, name)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, cell.locate.LocatorError) as exc:
            raise Refused(f'{type(exc).__name__}: {exc}') from None
        try:  # past the first write: whatever happens is reported, never retried
            cell.locate.materialize(out, selection)
            (out / 'snapshot.json').write_text(json.dumps(selection, indent=2))  # as locate.locate writes it
            taken = cell.stop_evidence(out, dict(record, snapshot=selection))  # it selects nothing more
            if 'scope_error' in taken:
                raise RuntimeError(taken['scope_error'])
            wrote = outputs(out)
            if wrote != OUTPUTS:
                raise RuntimeError('differs from its rehearsal: '
                                   + ', '.join(key for key in OUTPUTS if wrote[key] != OUTPUTS[key]))
        except Exception as exc:
            reason = f'{type(exc).__name__}: {exc}'
            try:  # out of the graders' way, where run_cell.unchosen moves a tree stop_evidence does not take
                (out / 'snapshot').rename(out / 'snapshot.partial')
            except FileNotFoundError:  # none was written, or unchosen moved it
                pass
            except OSError as move:
                reason += f'; snapshot not moved aside: {move}'
            print(f'NOT TAKEN: {name}: {reason}', file=sys.stderr)
            return 2
    print(f'{name}: graded tree and scope result taken (receipt {SELECTED.split("/")[-2]}, one duplicate)')
    return 0


if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    try:
        sys.exit(main(*sys.argv[1:]))
    except Refused as exc:
        print(f'REFUSED: {exc}', file=sys.stderr)
        sys.exit(1)

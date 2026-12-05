"""0267 Amendment 7: the archived first attempt of c072-D4-claude-B-r7 gets its graded tree and scope result.

  amendment7.py <runtime.json> c072-D4-claude-B-r7.stop-1

A host step (no Docker, no model) the lead runs once, after the last cell and before README step 19. It takes the
attempt's evidence with run_cell.stop_evidence, the function that takes it for every STOP whose owner ran once its
teardown is proved: locate.locate, under Amendment 6's rule, writes snapshot/ and snapshot.json, and check.scope's
result goes to checks.json. The archived verdict keeps its bytes. Its SHA-256 is the driver's receipt that c072 has
spent its one amended redispatch (driver.amended_retry_archived), and decide.py reads this attempt's scope result from
its checks.json. The step refuses, writing nothing, unless all of these hold: the attempt is this one; its verdict is
the pinned STOP with a CLEAN teardown; none of its evidence exists; the amended locator selects the pinned receipt with
its one duplicate; and both lanes have completed every measured slot. It takes both lanes' locks, so it also refuses
while a lane runs, and it holds them until it ends. Exit 0: evidence taken; 1: refused; 2: the evidence was not taken
(the reason is printed, and a second run refuses until the lead has looked).
"""
from contextlib import ExitStack
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location('amendment7_' + name, HERE / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


driver = load('driver')
cell = driver.cell  # run_cell.py, as the lanes load it
ATTEMPT = driver.AMENDED_LOCATOR_SLOT + '.stop-1'
# Amendment 6's reading of the attempt: the receipt the amended locator selects, then its one duplicate.
SELECTED, DUPLICATE = (f'cell/work/.git/devlyn-completion/{receipt}/receipt.json'
                       for receipt in ('6cac994e034d2ce19382526a', '47a22de29709c24a9b7088f1'))
EVIDENCE = ('snapshot', 'snapshot.json', 'checks.json', 'snapshot.partial')  # stop_evidence's outputs and unchosen's
LANES = ('claude', 'codex')


class Refused(Exception):
    """The step refuses. Every check runs before the first write."""


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def lanes_complete(output, locks):
    """Each lane's last event is `complete` over all its measured slots, and no lane process holds its lock. The locks
    are taken without creating a file and are held in `locks` until the step ends."""
    slots = driver.rows([str(HERE / 'cells.tsv')])
    for lane in LANES:
        lock = output / f'driver-{lane}.lock'
        require(lock.is_file(), f'lane {lane} has no lock file')
        handle = locks.enter_context(lock.open('rb'))
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused(f'lane {lane} is running') from None
        current = json.loads((output / f'driver-status-{lane}.json').read_text()).get('current') or {}
        require(current.get('event') == 'complete' and current.get('cells') == sum(row[3] == lane for row in slots),
                f'lane {lane} is not complete')


def verified(output, name):
    """The archived attempt and its STOP verdict, after every check; refuses on any mismatch."""
    require(name == ATTEMPT, f'this step takes {ATTEMPT} only')
    out, path = output / name, output / f'verdict-{name}.json'
    require(out.is_dir() and not out.is_symlink(), f'{name}: no archived attempt folder')
    require(path.is_file() and driver.digest(path) == driver.AMENDED_LOCATOR_STOP,
            f'{path.name} is not the pinned STOP')
    record = json.loads(path.read_text())
    require(record.get('teardown') == 'CLEAN', f'{name}: teardown not recorded as CLEAN')
    present = [entry for entry in EVIDENCE if os.path.lexists(out / entry)]
    require(not present, f'{name}: evidence already present: {", ".join(present)}')
    selection = cell.locate.select(out, json.loads((out / 'baseline.json').read_text()))
    require(selection.get('receipt') == SELECTED and selection.get('duplicates') == [DUPLICATE],
            f'{name}: the amended locator does not select the pinned receipt with its one duplicate')
    return out, record, selection


def main(runtime_path, name):
    output = Path(json.loads(Path(runtime_path).read_text())['output'])
    with ExitStack() as locks:
        try:
            lanes_complete(output, locks)
            out, record, selection = verified(output, name)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, cell.locate.LocatorError) as exc:
            raise Refused(f'{type(exc).__name__}: {exc}') from None
        try:
            taken = cell.stop_evidence(out, record)
        except Exception as exc:  # past the first write: reported, never retried
            taken = dict(scope_error=f'{type(exc).__name__}: {exc}')
        if taken.get('snapshot') != selection:  # stop_evidence returns a selection only with its scope result
            print(f'NOT TAKEN: {name}: {taken.get("scope_error", "the graded tree differs from the selection")}',
                  file=sys.stderr)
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

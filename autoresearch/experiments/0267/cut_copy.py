"""The read-only payload of one docker exec. Stdout is one bounded compressed product tar."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import resource
import stat
import subprocess
import sys
import tarfile
import time

MIB = 1 << 20
DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
PRIVATE = {'.codex', '.claude', '.ssh', '.aws', '.gnupg', '.credentials.json', 'auth.json', '.git-credentials'}


class Changed(Exception):
    """A concurrent change invalidates this cut, including the transcript fallback."""


@contextlib.contextmanager
def directory(path, parent=None):
    """Pin every component. Neither a Git registration nor a concurrent rename can redirect a read."""
    path = Path(path)
    if '..' in path.parts:
        raise ValueError('parent traversal')
    fd = os.open('/' if path.is_absolute() else '.', DIR, dir_fd=parent)
    try:
        for part in path.parts[1:] if path.is_absolute() else path.parts:
            child = os.open(part, DIR, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextlib.contextmanager
def regular(folder, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(fd, 'rb') as src:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('unsupported file type or hard link')
        yield src


def metadata(folder, name):
    with regular(folder, name) as src:
        raw = src.read(65537)
        if len(raw) > 65536:
            raise ValueError('oversize Git metadata')
        return raw.decode()


def subdirs(folder, sub):
    try:
        with directory(sub, folder) as fd:
            return sorted(os.listdir(fd))
    except FileNotFoundError:
        return []


def registrations(git, anchor, areas):
    roots = {str(anchor): '.'}
    for key in subdirs(git, 'worktrees'):
        admin = 'worktrees/' + key
        with directory(admin, git) as fd:
            pointer = Path(metadata(fd, 'gitdir').strip())
        root = pointer.parent
        if (pointer.name != '.git' or not any(area in root.parents for area in areas)
                or set(root.parts) & (PRIVATE | {'.git', '..'}) or str(root) in roots):
            raise ValueError('unsafe worktree registration')
        with directory(root) as fd:
            if metadata(fd, '.git').strip() != 'gitdir: ' + str(anchor / '.git' / admin):
                raise ValueError('unbound worktree')
        roots[str(root)] = admin
    return roots


def acceptances(git):
    found = []
    for task in subdirs(git, 'devlyn-completion'):
        with directory('devlyn-completion/' + task, git) as receipt:
            try:
                row = json.loads(metadata(receipt, 'receipt.json'))
            except FileNotFoundError:
                continue
        if row.get('acceptance'):
            found.append({k: row.get(k) for k in ('allocation', 'baseline', 'anchor', 'task', 'source_sha')} |
                         {'acceptance': {k: row['acceptance'].get(k) for k in ('task', 'source_sha', 'kind', 'verdict')}})
    return found


def listing(work, admin, exclude, mirror, git_options):
    # Use only the sealed, read-only Git directory's config. A product .git/config include,
    # fsmonitor, gitfile or excludesFile must never direct Git to a login or execute a program.
    with regular(admin, 'index') as index:
        exclude.seek(0)
        fds = (index.fileno(), exclude.fileno())
        args = ['/usr/bin/git', '--git-dir=' + str(mirror), '--work-tree=.', *git_options,
                '-c', 'core.fsmonitor=false', '-c', 'core.untrackedCache=false', '-c', 'core.hooksPath=/dev/null',
                '-c', 'core.excludesFile=/dev/fd/' + str(fds[1]), 'ls-files',
                '--cached', '--others', '--exclude-standard', '-z']
        env = dict(PATH='/usr/bin:/bin', HOME='/nonexistent', GIT_CONFIG_NOSYSTEM='1',
                   GIT_CONFIG_GLOBAL='/dev/null', GIT_OPTIONAL_LOCKS='0', GIT_NO_LAZY_FETCH='1',
                   GIT_INDEX_FILE='/dev/fd/' + str(fds[0]))
        # work is a pinned directory, never a path looked up again by Git.
        saved = os.open('.', DIR)
        try:
            os.fchdir(work)
            raw = subprocess.check_output(args, pass_fds=fds, env=env, stderr=subprocess.DEVNULL)
        finally:
            os.fchdir(saved)
            os.close(saved)
    names = set(filter(None, os.fsdecode(raw).split('\0')))
    if len(names) > 8192:
        raise ValueError('too many product paths')
    product = sorted(n for n in names if Path(n).parts[0] != '.devlyn')
    for name in product:
        path = Path(name)
        if name != str(path) or path.is_absolute() or set(path.parts) & (PRIVATE | {'..', '.git'}):
            raise ValueError('unsafe or nested product entry')
    return product


def options(git):
    # Read literal local values, with includes disabled, to reproduce filename matching.
    with regular(git, 'config') as config:
        raw = subprocess.check_output(['/usr/bin/git', 'config', '--no-includes', '--file',
                                       '/dev/fd/' + str(config.fileno()), '--null', '--list'],
                                      pass_fds=(config.fileno(),), stderr=subprocess.DEVNULL,
                                      env=dict(PATH='/usr/bin:/bin', HOME='/nonexistent', GIT_CONFIG_NOSYSTEM='1',
                                               GIT_CONFIG_GLOBAL='/dev/null'))
    args = []
    for item in filter(None, raw.decode().split('\0')):
        key, _, value = item.partition('\n')
        if key in ('core.ignorecase', 'core.precomposeunicode'):
            args += ['-c', key + '=' + value]
        if key.startswith(('include.', 'includeif.', 'extensions.')) or key in (
                'core.excludesfile', 'core.worktree', 'core.sparsecheckout'):
            raise ValueError('nonstandard Git product selection')
    return args


def signature(work, name):
    try:
        with directory(Path(name).parent, work) as folder:
            st = os.stat(Path(name).name, dir_fd=folder, follow_symlinks=False)
            return st.st_dev, st.st_ino, st.st_ctime_ns
    except FileNotFoundError:
        return None


def capture(anchor, mirror, areas, limit):
    blobs, trees, inventories = {}, {}, {}
    read = latest_change_ns = 0
    with directory(anchor / '.git') as git, directory('info', git) as info, regular(info, 'exclude') as exclude:
        roots = registrations(git, anchor, areas)
        receipts = acceptances(git)
        args = options(git)
        for root, slot in roots.items():
            files, stamps = {}, {}
            with directory(root) as work, directory(slot, git) as admin:
                names = listing(work, admin, exclude, mirror, args)
                # Directory times also cover removals. Check product directories only, including the checkout root.
                parents = {parent for name in names for parent in Path(name).parents}
                for parent in parents | {Path('.')}:
                    try:
                        with directory(parent, work) as folder:
                            latest_change_ns = max(latest_change_ns, os.fstat(folder).st_ctime_ns)
                    except FileNotFoundError:
                        continue
                for name in names:
                    path = Path(name)
                    try:
                        with directory(path.parent, work) as folder:
                            st = os.stat(path.name, dir_fd=folder, follow_symlinks=False)
                            latest_change_ns = max(latest_change_ns, st.st_ctime_ns)
                            stamps[name] = st.st_dev, st.st_ino, st.st_ctime_ns
                            if stat.S_ISLNK(st.st_mode):
                                target = os.readlink(path.name, dir_fd=folder)
                                files[name] = dict(mode='120000', target=target,
                                                   sha256=hashlib.sha256(os.fsencode(target)).hexdigest())
                                continue
                            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                                raise ValueError('non-regular product')
                            with regular(folder, path.name) as src:
                                length = st.st_size
                                read += length
                                if read > 32 * MIB:
                                    raise ValueError('product read limit')
                                data = src.read(length + 1)
                                after = os.fstat(src.fileno())
                            if (st.st_ino, st.st_ctime_ns, length) != (after.st_ino, after.st_ctime_ns, len(data)):
                                raise Changed('product changed while read')
                    except FileNotFoundError:
                        continue  # deleted tracked file
                    sha = hashlib.sha256(data).hexdigest()
                    files[name] = sha + ':' + format(stat.S_IMODE(st.st_mode) & 0o777, 'o')
                    if 'node_modules' not in path.parts:
                        blobs[sha] = data
            trees[root] = files
            inventories[root] = names, stamps
        for root, slot in roots.items():
            names, stamps = inventories[root]
            with directory(root) as work, directory(slot, git) as admin:
                if (names != listing(work, admin, exclude, mirror, args)
                        or any(signature(work, name) != stamps.get(name) for name in names)):
                    raise Changed('product inventory or file changed while read')
        if roots != registrations(git, anchor, areas) or receipts != acceptances(git):
            raise Changed('worktree selection changed while read')
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w:gz', compresslevel=1) as tar:
        manifest = json.dumps(dict(anchor=str(anchor), trees=trees, receipts=receipts,
                                   latest_change_ns=latest_change_ns, clock_ns=time.time_ns()), separators=(',', ':')).encode()
        for name, data in [('manifest.json', manifest), *(('files/' + sha, data) for sha, data in blobs.items())]:
            header = tarfile.TarInfo(name)
            header.size = len(data)
            tar.addfile(header, io.BytesIO(data))
    if out.tell() > limit:
        raise ValueError('compressed archive limit')
    return out.getvalue()


if __name__ == '__main__':
    # Bound both Python and Git, including listing output from an unexpectedly large checkout.
    resource.setrlimit(resource.RLIMIT_AS, (160 * MIB, 160 * MIB))
    try:
        # The normal locator uses this optional global ignore. Abstain before accessing a redirected file.
        with directory('/home/participant/.config/git') as folder:
            if 'ignore' in os.listdir(folder):
                sys.exit(2)
    except FileNotFoundError:
        pass
    try:
        sys.stdout.buffer.write(capture(Path('/cell/work'), Path('/harness/mirror.git'),
                                        [Path('/cell'), Path('/tmp'), Path('/home/participant')], int(sys.argv[1])))
    except Changed:
        sys.exit(3)

"""Read both passes from the host bind, in a separate process with its cwd at the cell output."""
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

MIB = 1 << 20
ANCHOR = Path('/cell/work')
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


def stamp(st):
    return st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_ctime_ns


def read_stamped(src, stamps, key, limit):
    st = os.fstat(src.fileno())
    before = stamp(st)
    if st.st_size > limit:
        raise ValueError('file read limit')
    data = src.read(st.st_size + 1)
    if len(data) != st.st_size or before != stamp(os.fstat(src.fileno())):
        raise Changed('file changed while read')
    digest = hashlib.sha256(data).hexdigest()
    if stamps.setdefault(key, (before, digest)) != (before, digest):
        raise Changed('file changed within one pass')
    return data, digest


def metadata(folder, name, stamps, key):
    with regular(folder, name) as src:
        return read_stamped(src, stamps, key, 65536)[0].decode()


def subdirs(git, sub, stamps):
    try:
        with directory(sub, git) as fd:
            stamps[ANCHOR / '.git' / sub] = stamp(os.fstat(fd)), None
            return sorted(os.listdir(fd))
    except FileNotFoundError:
        return []


def registrations(git, stamps):
    roots = {ANCHOR: '.'}
    for key in subdirs(git, 'worktrees', stamps):
        admin = 'worktrees/' + key
        with directory(admin, git) as fd:
            pointer = Path(metadata(fd, 'gitdir', stamps, ANCHOR / '.git' / admin / 'gitdir').strip())
        root = pointer.parent
        if (pointer.name != '.git' or Path('/cell') not in root.parents
                or set(root.parts) & (PRIVATE | {'.git', '..'}) or root in roots):
            raise ValueError('worktree unavailable through cell bind')
        with directory(root.relative_to('/')) as fd:
            if metadata(fd, '.git', stamps, pointer).strip() != 'gitdir: ' + str(ANCHOR / '.git' / admin):
                raise ValueError('unbound worktree')
        roots[root] = admin
    return roots


def acceptances(git, stamps):
    found = []
    for task in subdirs(git, 'devlyn-completion', stamps):
        path = Path('devlyn-completion') / task
        with directory(path, git) as receipt:
            key = ANCHOR / '.git' / path
            stamps[key] = stamp(os.fstat(receipt)), None
            try:
                row = json.loads(metadata(receipt, 'receipt.json', stamps, key / 'receipt.json'))
            except FileNotFoundError:
                continue
        if row.get('acceptance'):
            found.append({k: row.get(k) for k in ('allocation', 'baseline', 'anchor', 'task', 'source_sha')} |
                         {'acceptance': {k: row['acceptance'].get(k) for k in ('task', 'source_sha', 'kind', 'verdict')}})
    return found


def listing(work, admin, exclude, mirror, git_options, stamps, index_path):
    # The child reads the sealed mirror's config and the pinned worktree's index and exclude.
    with regular(admin, 'index') as index:
        read_stamped(index, stamps, index_path, 32 * MIB)
        index.seek(0)
        exclude.seek(0)
        fds = (index.fileno(), exclude.fileno())
        args = ['/usr/bin/git', '--git-dir=' + str(mirror), '--work-tree=.', *git_options,
                '-c', 'core.fsmonitor=false', '-c', 'core.untrackedCache=false', '-c', 'core.hooksPath=/dev/null',
                '-c', 'core.excludesFile=/dev/fd/' + str(fds[1]), 'ls-files',
                '--cached', '--others', '--exclude-standard', '-z']
        env = dict(PATH='/usr/bin:/bin', HOME='/nonexistent', GIT_CONFIG_NOSYSTEM='1',
                   GIT_CONFIG_GLOBAL='/dev/null', GIT_OPTIONAL_LOCKS='0', GIT_NO_LAZY_FETCH='1',
                   GIT_INDEX_FILE='/dev/fd/' + str(fds[0]))
        saved = os.open('.', DIR)
        try:
            os.fchdir(work)
            with subprocess.Popen(args, pass_fds=fds, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
                raw = proc.stdout.read(4 * MIB + 1)
                if len(raw) > 4 * MIB:
                    proc.kill()
                    raise ValueError('oversize Git listing')
                if proc.wait():
                    raise ValueError('Git listing failed')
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


def options(git, stamps):
    # Read literal local values, with includes disabled, to reproduce filename matching.
    with regular(git, 'config') as config:
        read_stamped(config, stamps, ANCHOR / '.git/config', 65536)
        config.seek(0)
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


def topology(work, root, stamps):
    def fail(exc):
        raise exc

    for base, dirs, names, fd in os.fwalk('.', dir_fd=work, follow_symlinks=False, onerror=fail):
        if base == '.':
            dirs[:] = [d for d in dirs if d not in ('.git', '.devlyn')]
        if set(dirs) & (PRIVATE | {'.git'}):
            raise ValueError('private or nested repository directory')
        parent = root / base
        stamps[parent] = stamp(os.fstat(fd)), None
        if len(stamps) > 16384:
            raise ValueError('too many product paths')
        if '.gitignore' in names or '.gitignore' in dirs:
            with regular(fd, '.gitignore') as ignore:
                read_stamped(ignore, stamps, parent / '.gitignore', 32 * MIB)


def scan(blobs):
    stamps, trees = {}, {}
    read = 0
    # Bind the absence of the locator's optional global ignore to its nearest existing parent.
    for parent, name in [('home', '.config'), ('home/.config', 'git'), ('home/.config/git', 'ignore')]:
        with directory(parent) as folder:
            identity = stamp(os.fstat(folder))
            try:
                os.stat(name, dir_fd=folder, follow_symlinks=False)
            except FileNotFoundError:
                stamps[Path(parent)] = identity, None
                break
    else:
        raise ValueError('cell uses global Git ignore')
    mirror = Path('harness/mirror.git').absolute()
    git_path = ANCHOR / '.git'
    with directory(git_path.relative_to('/')) as git, directory('info', git) as info, regular(info, 'exclude') as exclude:
        stamps[git_path] = stamp(os.fstat(git)), None
        read_stamped(exclude, stamps, git_path / 'info/exclude', 32 * MIB)
        args = options(git, stamps)
        receipts = acceptances(git, stamps)
        for root, slot in registrations(git, stamps).items():
            files = {}
            with directory(root.relative_to('/')) as work, directory(slot, git) as admin:
                topology(work, root, stamps)
                for name in listing(work, admin, exclude, mirror, args, stamps, git_path / slot / 'index'):
                    path = Path(name)
                    with directory(path.parent, work) as folder:
                        st = os.stat(path.name, dir_fd=folder, follow_symlinks=False)
                        key = root / path
                        if stat.S_ISLNK(st.st_mode):
                            target = os.readlink(path.name, dir_fd=folder)
                            files[name] = dict(mode='120000', target=target,
                                               sha256=hashlib.sha256(os.fsencode(target)).hexdigest())
                            stamps[key] = stamp(st), None
                        else:
                            with regular(folder, path.name) as src:
                                data, sha = read_stamped(src, stamps, key, 32 * MIB - read)
                            if stamps[key][0] != stamp(st):
                                raise Changed('product replaced while read')
                            read += len(data)
                            files[name] = sha + ':' + format(stat.S_IMODE(st.st_mode) & 0o777, 'o')
                            if blobs is not None and 'node_modules' not in path.parts:
                                blobs[sha] = data
            trees[str(root)] = files
    return trees, receipts, stamps


def capture(limit, trigger_ns):
    blobs = {}
    try:
        trees, receipts, stamps = scan(blobs)
        if (trees, receipts, stamps) != scan(None):
            raise Changed('product or selection changed between passes')
    except FileNotFoundError as exc:
        raise Changed('missing product or selection stamp') from exc
    latest = max(identity[-1] for identity, _ in stamps.values())
    if latest >= trigger_ns:
        raise Changed('product or selection changed within the trigger interval')
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w:gz', compresslevel=1) as tar:
        manifest = json.dumps(dict(anchor=str(ANCHOR), trees=trees, receipts=receipts,
                                   latest_change_ns=latest), separators=(',', ':')).encode()
        for name, data in [('manifest.json', manifest), *(('files/' + sha, data) for sha, data in blobs.items())]:
            header = tarfile.TarInfo(name)
            header.size = len(data)
            tar.addfile(header, io.BytesIO(data))
    if out.tell() > limit:
        raise ValueError('compressed archive limit')
    return out.getvalue()


if __name__ == '__main__':
    resource.setrlimit(resource.RLIMIT_CPU, (6, 6))
    if sys.platform.startswith('linux'):
        resource.setrlimit(resource.RLIMIT_AS, (160 * MIB, 160 * MIB))
    try:
        sys.stdout.buffer.write(capture(int(sys.argv[1]), int(sys.argv[2])))
    except Changed:
        sys.exit(3)

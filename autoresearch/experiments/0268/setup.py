"""Bring the 0268 runtime root to ready: setup.py --root DIR --codex-auth FILE. Never dispatches models.

Idempotent; refuses what differs from its pin. The sources, the D4 issue snapshot, prettier and ruff are copied from the
0267 archive and checked against their pins; control/ holds 0267's public tools and oracle and packages D (devlyn-cli
4.3.38), H (harness-hehehe 0.4.0) and HL (lean.py of H). --codex-auth is checked by its metadata only, never read.
"""
import argparse
import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import urllib.request

HERE = Path(__file__).resolve().parent
ARCHIVE = Path.home() / '.local/share/nx01/archive/reports-0267/inputs'
IMAGE, VERSIONS = 'devlyn-0268', ['2.1.348 (Claude Code)', 'codex-cli 0.177.3']
PACKAGES = {  # arm: (npm tarball, integrity)
    'D': ('https://registry.npmjs.org/devlyn-cli/-/devlyn-cli-4.3.38.tgz',
          'sha512-NcdGIItKli62ypogcagUk+9kIU4lLOGgKLnrvs9flb5G2W1CnG0xsd3PxosGZ0n9YiUsNbDPp5M7PRPVjKQfsw=='),
    'H': ('https://registry.npmjs.org/harness-hehehe/-/harness-hehehe-0.4.0.tgz',
          'sha512-Nmi/nDpUN3hEBPWxMfgspkBdvD4sYZnaYTQhdkQxhJRSnLy4WHZrm6khLrtTWmlMAiUiNwYr9Ry6EQDEzjPmVQ==')}


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


prior = load('setup0267', HERE.parent / '0267/setup_runtime.py')
prior.FOLDERS = {'sources': None, 'cache': None, 'scratch': 0o700, 'output': 0o700}
lean = load('lean0268', HERE / 'lean.py')
Refused, say, sh, sha256, control = prior.Refused, prior.say, prior.sh, prior.sha256, prior.control


def sources(root):
    copies = [(f'sources/{name}', f'sources/{name}') for name in [*prior.SOURCES, 'D4-issue.json']]
    for source, target in copies + [('cache/prettier.tgz',) * 2, ('cache/ruff.whl',) * 2]:  # 0222 pins both caches
        if (ARCHIVE / source).is_dir() and not (root / target).exists():
            shutil.copytree(ARCHIVE / source, root / target, symlinks=True)
        elif not (root / target).exists():
            shutil.copyfile(ARCHIVE / source, root / target)
    prior.clones(root)  # HEAD, tree and a clean status of each clone
    expected = json.loads(prior.OVERRIDE.read_text())['D4']['issue_snapshot_sha256']
    if sha256((root / 'sources/D4-issue.json').read_bytes()) != expected:
        raise Refused(f'D4-issue.json: sha256 differs from {prior.OVERRIDE.name}')
    say('sources', f'D4-issue.json sha256 {expected}')


def tarball(root, arm):
    url, integrity = PACKAGES[arm]
    path = root / 'cache' / f'{arm}.tgz'
    if not path.exists():
        with urllib.request.urlopen(url, timeout=60) as response:
            path.write_bytes(response.read())
    if hashlib.sha512(path.read_bytes()).digest() != base64.b64decode(integrity.removeprefix('sha512-')):
        raise Refused(f'{path}: npm integrity mismatch')
    return path


def control_tree(root):
    out, record_path = root / 'control', root / 'control.manifest.json'
    pins = {arm: dict(url=url, integrity=integrity, sha256=sha256(tarball(root, arm).read_bytes()))
            for arm, (url, integrity) in PACKAGES.items()} | {'HL': dict(lean_py=sha256((HERE / 'lean.py').read_bytes()))}
    if not out.exists():
        control.ARMS = ()  # 0267's public tools and oracle; no package B
        try:
            control.build(root / 'sources', root / 'cache', out)
            for arm in PACKAGES:
                with tarfile.open(tarball(root, arm)) as archive:
                    archive.extractall(out / 'packages' / arm, filter='data')
            lean.lean(out / 'packages/H/package', out / 'packages/HL/package')
        except BaseException:
            shutil.rmtree(out, ignore_errors=True)
            raise
        record_path.write_text(json.dumps(dict(packages=pins, manifests={
            name: control.manifest(out / name) for name in ('public', 'oracle', 'packages')}), indent=1, sort_keys=True))
    record = json.loads(record_path.read_text())
    if record['packages'] != pins or any(control.manifest(out / n) != m for n, m in record['manifests'].items()):
        raise Refused(f'{out} or its packages differ from {record_path.name}')
    say('control', f'public, oracle and packages D H HL match {record_path.name} ({sha256(record_path.read_bytes())})')


def image(root):
    found = lambda: subprocess.run(['docker', 'image', 'inspect', IMAGE, '--format', '{{.Id}}'],
                                   capture_output=True, text=True).stdout.strip() or None
    if found() is None:
        sh('bash', str(HERE / 'build.sh'), str(root / 'cache/image'), str(root / 'sources'), stream=True)
    identity = found()
    versions = sh('docker', 'run', '--rm', '--network', 'none', str(identity), 'sh', '-c', 'claude --version; codex --version')
    if versions.splitlines() != VERSIONS:
        raise Refused(f'{IMAGE} {identity} reports {versions.splitlines()}, expected {VERSIONS}')
    say('image', f'{identity}: {", ".join(VERSIONS)}')
    return identity


def setup(root, codex_auth):
    root = Path(root).expanduser().resolve()
    codex_auth = prior.codex_auth_path(codex_auth)
    prior.folders(root)
    sources(root)
    control_tree(root)
    record = dict(output=str(root / 'output'), control=str(root / 'control'), sources=str(root / 'sources'),
                  scratch=str(root / 'scratch'), image=image(root), codex_auth=codex_auth,
                  tasks_override=str(prior.OVERRIDE.resolve()), check_lock=str(root / 'check.lock'))
    path = root / 'runtime.json'
    if path.exists() and json.loads(path.read_text()) != record:
        raise Refused(f'{path} differs from the expected runtime')
    path.write_text(json.dumps(record, indent=2, sort_keys=True) + '\n')
    say('runtime', str(path))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--root', required=True)
    parser.add_argument('--codex-auth', required=True, help="absolute path to the Codex login's auth.json the run uses")
    args = parser.parse_args()
    try:
        setup(args.root, args.codex_auth)
    except Refused as exc:
        sys.exit(f'REFUSED: {exc}')

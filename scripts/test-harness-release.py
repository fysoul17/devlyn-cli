#!/usr/bin/env python3
"""Model-free release/inspection fixtures, including real npm pack → extract → verify.

Use TMPDIR for fixture output. --package-root exercises an already extracted package.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import runpy
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = None
NODE = shutil.which('node')
PREFIX = ('The following Devlyn instructions are defaults for this session. Explicit user and native owner/project '
          'instructions take precedence, except a Devlyn managed block (devlyn:instructions markers), which these '
          'defaults replace. They change no other engine instructions or permissions.\n\n')
# Every activation carries this preamble: it stays within the 4.3.23 sentence's 40 words / 297 bytes.
assert len(PREFIX.split()) <= 40 and len(PREFIX.rstrip().encode()) <= 297, 'session defaults preamble grew'


def environment():
    env = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'DEVLYN_'))}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', PYTHONDONTWRITEBYTECODE='1',
               # A commit's detached automatic maintenance would still write into .git while a test reads the tree.
               GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='maintenance.auto', GIT_CONFIG_VALUE_0='false')
    return env


def run(argv, *, cwd=None, env=None, code=0):
    result = subprocess.run([str(arg) for arg in argv], cwd=cwd, env=env or environment(),
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    if code is not None:
        assert result.returncode == code, (argv, result.returncode, result.stdout, result.stderr)
    return result


def snapshot(root):
    result = {}
    for file in sorted(root.rglob('*')):
        info = file.lstat()
        value = (info.st_mode, info.st_size, info.st_mtime_ns)
        if file.is_symlink():
            value += (os.readlink(file),)
        elif file.is_file():
            value += (hashlib.sha256(file.read_bytes()).hexdigest(),)
        result[str(file.relative_to(root))] = value
    return result


def resign(root):
    file = root / 'release.json'
    manifest = json.loads(file.read_bytes())
    manifest.pop('digest')
    digest = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()
    manifest['digest'] = {'algorithm': 'sha256', 'value': digest}
    file.write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    return manifest


class ReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='devlyn-harness-')
        cls.work = Path(cls.temp.name).resolve()
        if PACKAGE_ROOT:
            cls.package = PACKAGE_ROOT
        else:
            npm = Path(shutil.which('npm')).resolve()
            command = [npm] if os.name != 'nt' else [shutil.which('node'), npm.parent / 'node_modules/npm/bin/npm-cli.js']
            packed = run([*command, 'pack', ROOT, '--json', '--pack-destination', cls.work,
                          '--cache', os.environ.get('npm_config_cache', str(cls.work / 'npm-cache'))])
            tarball = cls.work / json.loads(packed.stdout)[0]['filename']
            # postpack leaves the source checkout as it was: no release.json makes its skills read as a release.
            for generated in ('release.json', 'harness', 'native'):
                assert not (Path(ROOT) / generated).exists(), generated
            with tarfile.open(tarball) as archive:
                for member in archive.getmembers():
                    assert member.name.startswith('package/') and '..' not in Path(member.name).parts
                    assert member.isfile() or member.isdir(), member.name
                archive.extractall(cls.work, filter='data')
            cls.package = cls.work / 'package'
        checked = run(['node', cls.package / 'bin/devlyn.js', 'release', '--verify', '--root', cls.package, '--json'])
        cls.release = json.loads(checked.stdout)['data']['release']
        print(f"extracted release verified: {cls.release['version']} {cls.release['digest']}", flush=True)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.case = Path(tempfile.mkdtemp(prefix='case-', dir=self.work))

    def cli(self, *args, code=0, package=None, env=None):
        result = run([NODE, (package or self.package) / 'bin/devlyn.js', *args, '--json'], env=env, code=code)
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 1, result.stdout)
        envelope = json.loads(lines[0])
        self.assertEqual(envelope['schemaVersion'], 1)
        self.assertEqual(envelope['ok'], result.returncode == 0)
        if result.returncode:
            self.assertTrue(result.stderr)
            self.assertIsInstance(envelope['error']['params'], dict)
        return envelope.get('data', envelope.get('error'))

    def copy(self):
        target = self.case / 'copy'
        shutil.copytree(self.package, target)
        return target

    def change_manifest(self, root, change):
        file = root / 'release.json'
        manifest = json.loads(file.read_bytes())
        change(manifest)
        file.write_text(json.dumps(manifest), encoding='utf-8')
        resign(root)

    def init_repo(self, root):
        root.mkdir()
        run(['git', 'init', '-q', root])
        run(['git', '-C', root, 'config', 'user.name', 'Fixture'])
        run(['git', '-C', root, 'config', 'user.email', 'fixture@example.invalid'])
        return root

    def commit(self, root):
        run(['git', '-C', root, 'add', '.'])
        run(['git', '-C', root, 'commit', '-qm', 'fixture'])

    def test_fixture_git_leaves_no_maintenance_writing_into_the_repository(self):
        # Prediction: a commit under this suite's environment starts no automatic maintenance, whose detached child
        # would still write into .git (objects/maintenance.lock) while a snapshot reads the case.
        repo = self.init_repo(self.case / 'repo')
        trace = self.case / 'trace.json'
        run(['git', '-C', repo, 'commit', '-q', '--allow-empty', '-m', 'fixture'],
            env={**environment(), 'GIT_TRACE2_EVENT': str(trace)})
        children = [json.loads(line)['argv'] for line in trace.read_text(encoding='utf-8').splitlines()
                    if '"event":"child_start"' in line]
        self.assertEqual(children, [])

    def test_release_verify_is_read_only_for_valid_and_failing_release(self):
        root = self.copy()
        home, temporary = self.case / 'home', self.case / 'tmp'
        home.mkdir()
        temporary.mkdir()
        (home / 'owner-data').write_bytes(b'keep home')
        (temporary / 'owner-data').write_bytes(b'keep temporary data')
        env = {**environment(), 'HOME': str(home), 'USERPROFILE': str(home), 'TMPDIR': str(temporary),
               'TMP': str(temporary), 'TEMP': str(temporary)}
        for failing in (False, True):
            with self.subTest(failing=failing):
                if failing:
                    with (root / 'config/storage-client-contract.json').open('ab') as file:
                        file.write(b'\n')
                roots = (root, home, temporary)
                def observe(directory):
                    info = directory.lstat()
                    return info.st_mode, info.st_size, snapshot(directory)
                before = [observe(directory) for directory in roots]
                result = run([NODE, root / 'bin/devlyn.js', 'release', '--verify', '--root', root, '--json'],
                             cwd=home, env=env, code=1 if failing else 0)
                self.assertEqual(json.loads(result.stdout)['ok'], not failing)
                self.assertEqual([observe(directory) for directory in roots], before)

    def test_managed_node_verifies_release_without_path_node(self):
        # Prediction: DEVLYN_NODE runs the real verifier with no Node on PATH, including paths with spaces.
        node = self.case / "managed node" / Path(NODE).name
        node.parent.mkdir()
        shutil.copy2(NODE, node)
        script = "import runpy,sys; print(runpy.run_path(sys.argv[1])['verify_release'](sys.argv[2])['release']['digest'])"
        env = {**environment(), "PATH": str(self.case), "DEVLYN_NODE": str(node)}
        result = run([sys.executable, '-c', script, self.package / 'config/skills/_shared/harness-store.py', self.package], env=env)
        self.assertEqual(result.stdout.decode().strip(), self.release['digest'])

    def test_invalid_managed_node_is_explicit_and_never_falls_back(self):
        # Prediction: relative, empty, missing, directory and non-executable overrides are visible errors,
        # even when PATH contains a working Node.
        file = self.case / 'not-executable'
        file.write_text('not a program')
        values = ['', 'node', str(self.case / 'missing'), str(self.case)]
        if os.name != 'nt':
            values.append(str(file))
        script = "import runpy,sys; runpy.run_path(sys.argv[1])['verify_release'](sys.argv[2])"
        for value in values:
            with self.subTest(value=value):
                result = run([sys.executable, '-c', script, self.package / 'config/skills/_shared/harness-store.py', self.package],
                             env={**environment(), 'DEVLYN_NODE': value}, code=None)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b'DEVLYN_NODE must be an absolute path to an executable file', result.stderr)

    def test_project_and_engine_commands_keep_the_sessions_node(self):
        # Prediction: DEVLYN_NODE runs devlyn-cli's own scripts only; a project's node command and an npm .cmd shim
        # resolve Node as the platform does, so the app's choice never changes what a project check runs on.
        platform = runpy.run_path(str(self.package / 'config/skills/_shared/platform-support.py'))
        resolve = platform['native_argv']
        env = {**environment(), 'DEVLYN_NODE': NODE}
        with mock.patch.dict(os.environ, env, clear=True):
            if os.name != 'nt':  # Windows resolves the PATH executable itself.
                self.assertEqual(resolve(['node', '-v']), ['node', '-v'])
            shim = self.case / 'npm.cmd'
            shim.write_text('SET "NODE_EXE=%~dp0\\node.exe"\n'
                            'SET "NPM_CLI_JS=%~dp0\\npm-cli.js"\n'
                            '"%NODE_EXE%" "%NPM_CLI_JS%" %*\n')
            (self.case / 'npm-cli.js').write_text('// npm fixture')
            (self.case / 'node.exe').write_text('adjacent Node')
            simulated = SimpleNamespace(name='nt', environ=os.environ)
            with mock.patch.dict(resolve.__globals__, os=simulated, sys=SimpleNamespace(platform='win32')), \
                    mock.patch('shutil.which', return_value=str(shim)):
                self.assertEqual(resolve(['npm', 'test']),
                                 [str(self.case / 'node.exe'), str(self.case / 'npm-cli.js'), 'test'])

    def test_derivation_and_native_manifests(self):
        template = (self.package / 'CLAUDE.md').read_text(encoding='utf-8')
        self.assertEqual(template, (self.package / 'AGENTS.md').read_text(encoding='utf-8'))
        self.assertNotIn('<!-- devlyn:instructions:begin', template)
        body = 'Project-specific instructions outside this managed block take precedence over these defaults.\n\n' + template.rstrip('\n') + '\n'
        digest = hashlib.sha256(body.encode()).hexdigest()
        self.assertEqual((self.package / 'config/skills/_shared/runtime-principles.md').read_bytes(), (PREFIX + template).encode())
        memory = f'<!-- devlyn:instructions:begin sha256={digest} -->\n{body}<!-- devlyn:instructions:end -->\n'
        for name in ['CLAUDE.md', 'AGENTS.md']:
            self.assertEqual((self.package / 'harness' / name).read_bytes(), memory.encode())
        for native in ['native/claude', 'native/codex/plugins/devlyn']:
            for file in (self.package / 'config/skills').rglob('*'):
                if file.is_file():
                    mirror = self.package / native / 'skills' / file.relative_to(self.package / 'config/skills')
                    self.assertEqual(file.read_bytes(), mirror.read_bytes())
                    self.assertEqual(bool(file.stat().st_mode & 0o111), bool(mirror.stat().st_mode & 0o111))
        for file in ['native/claude/.claude-plugin/plugin.json', 'native/codex/plugins/devlyn/.codex-plugin/plugin.json']:
            plugin = json.loads((self.package / file).read_bytes())
            self.assertEqual((plugin['name'], plugin['version']), ('devlyn', self.release['version']))
        market = json.loads((self.package / 'native/codex/.agents/plugins/marketplace.json').read_bytes())
        self.assertEqual(market['name'], 'devlyn-harness-v' + self.release['version'].replace('.', '-'))

    def test_digest_covers_every_file_and_mode(self):
        manifest = json.loads((self.package / 'release.json').read_bytes())
        files = {f['path']: f for f in manifest['files']}
        self.assertIn('config/storage-client-contract.json', files)
        contract = json.loads((self.package / 'config/storage-client-contract.json').read_bytes())
        self.assertEqual(contract, {'schema': 1, 'storage_protocol': 1, 'checkout_adapter': 1,
            'managed_receipt_states': ['managed_pending', 'managed_owned'], 'recovery_removal': 1})
        self.assertTrue(any(p.startswith('node_modules/') for p in files))
        self.assertEqual(set(files), {str(f.relative_to(self.package)).replace(os.sep, '/') for f in self.package.rglob('*') if f.is_file()} - {'release.json'})
        for name, entry in files.items():
            self.assertEqual(entry['sha256'], hashlib.sha256((self.package / name).read_bytes()).hexdigest())
        root = self.copy()
        self.assertEqual(resign(root)['digest'], manifest['digest'])
        self.cli('release', '--verify', '--root', root)

    def test_invalid_arguments_and_schema(self):
        for args in [('release',), ('release', '--verify'), ('release', '--build', '--verify'),
                     ('release', '--build', '--root', str(self.case)), ('release', '--verify', '--root', 'relative'),
                     ('status',), ('status', '--project', str(self.case), '--engine', 'made-up')]:
            with self.subTest(args=args):
                self.assertEqual(self.cli(*args, code=2)['code'], 'invalid-arguments')
        root = self.copy()
        self.change_manifest(root, lambda m: m.update(schemaVersion=2))
        self.assertEqual(self.cli('release', '--verify', '--root', root, code=3)['code'], 'release-schema')

    def test_corruption_missing_extra_and_modes(self):
        root = self.copy()
        file = root / 'bin/instructions.js'
        original = file.read_bytes()
        file.write_bytes(original + b'\n')
        self.assertEqual(self.cli('release', '--verify', '--root', root, code=1)['code'], 'release-file-digest-mismatch')
        file.unlink()
        self.assertEqual(self.cli('release', '--verify', '--root', root, code=1)['code'], 'release-file-list-mismatch')
        file.write_bytes(original)
        file.chmod((self.package / 'bin/instructions.js').stat().st_mode)
        extra = root / 'unexpected'
        extra.write_bytes(b'extra')
        self.assertEqual(self.cli('release', '--verify', '--root', root, code=1)['code'], 'release-file-list-mismatch')
        extra.unlink()
        if os.name != 'nt':
            file.chmod(file.stat().st_mode ^ 0o111)
            self.assertEqual(self.cli('release', '--verify', '--root', root, code=1)['code'], 'release-mode-mismatch')

    def test_unsafe_paths_duplicates_and_case_collisions(self):
        root = self.copy()
        original = (root / 'release.json').read_bytes()
        for unsafe in ['../escape', '/absolute', 'C:/escape', 'C:escape', '\\\\host\\share', '//host/share',
                       'bin\\escape', 'bin/../escape', 'bin//escape', 'bin/./escape', 'bin/name.',
                       'bin/name ', 'bin/CON', 'bin/nul.txt', 'bin/a:stream', 'bin/a\x00b']:
            with self.subTest(path=unsafe):
                (root / 'release.json').write_bytes(original)
                self.change_manifest(root, lambda m: m['files'][0].update(path=unsafe))
                self.assertEqual(self.cli('release', '--verify', '--root', root, code=1)['code'], 'release-unsafe-path')
        for added, expected in [('AGENTS.md', 'release-duplicate-path'), ('agents.md', 'release-case-collision'),
                                ('BIN/extra', 'release-case-collision'), ('bin/devlyn.js/extra', 'release-path-conflict')]:
            (root / 'release.json').write_bytes(original)
            self.change_manifest(root, lambda m: m['files'].append(dict(m['files'][0], path=added)))
            self.assertEqual(self.cli('release', '--verify', '--root', root, code=1)['code'], expected)
        for first, second in [('bin/Straße', 'bin/STRASSE'), ('bin/café', 'bin/cafe\u0301')]:
            (root / 'release.json').write_bytes(original)
            self.change_manifest(root, lambda m: m['files'].extend([dict(m['files'][0], path=p) for p in [first, second]]))
            self.assertEqual(self.cli('release', '--verify', '--root', root, code=1)['code'], 'release-case-collision')

    def test_build_rejects_divergent_templates_and_links_before_generation(self):
        root = self.copy()
        before = snapshot(root / 'native')
        agents = root / 'AGENTS.md'
        original = agents.read_bytes()
        agents.write_bytes(original + b'changed\n')
        self.assertEqual(self.cli('release', '--build', package=root, code=1)['code'], 'release-template-mismatch')
        self.assertEqual(snapshot(root / 'native'), before)
        agents.write_bytes(original)
        if os.name != 'nt':
            link = root / 'bin/hidden-by-npm.js'
            link.symlink_to(root / 'bin/devlyn.js')
            self.assertEqual(self.cli('release', '--build', package=root, code=1)['code'], 'release-unsafe-entry')
            self.assertEqual(snapshot(root / 'native'), before)

    def test_resigned_mirror_tampering_still_fails_derivation(self):
        root = self.copy()
        name = 'native/claude/skills/_shared/runtime-principles.md'
        file = root / name
        file.write_bytes(file.read_bytes().replace(b'## Quick Start', b'## Removed Quick Start'))
        def alter(m):
            next(f for f in m['files'] if f['path'] == name)['sha256'] = hashlib.sha256(file.read_bytes()).hexdigest()
        self.change_manifest(root, alter)
        self.assertEqual(self.cli('release', '--verify', '--root', root, code=1)['code'], 'release-generated-mismatch')

    @unittest.skipIf(os.name == 'nt', 'POSIX links/FIFO; native Windows qualification is separate')
    def test_links_hardlinks_special_files_and_linked_roots(self):
        root = self.copy()
        file = root / 'bin/instructions.js'
        original = file.read_bytes()
        outside = self.case / 'outside'
        outside.write_bytes(original)
        before = snapshot(self.case)
        file.unlink()
        file.symlink_to(outside)
        self.assertEqual(self.cli('release', '--verify', '--root', root, code=1)['code'], 'release-unsafe-entry')
        file.unlink()
        os.link(outside, file)
        self.assertEqual(self.cli('release', '--verify', '--root', root, code=1)['code'], 'release-unsafe-entry')
        file.unlink()
        os.mkfifo(file)
        self.assertEqual(self.cli('release', '--verify', '--root', root, code=1)['code'], 'release-unsafe-entry')
        file.unlink()
        file.write_bytes(original)
        linked = self.case / 'linked'
        linked.symlink_to(root, target_is_directory=True)
        self.assertEqual(self.cli('release', '--verify', '--root', linked, code=1)['code'], 'release-unsafe-entry')
        store_link = self.case / 'store-link'
        store_link.symlink_to(root, target_is_directory=True)
        self.assertEqual(self.cli('release', '--materialize', '--source', self.package, '--store', store_link / 'child', code=1)['code'], 'release-unsafe-entry')
        self.assertEqual(snapshot(self.case)['outside'], before['outside'])

    def test_materialize_idempotent_and_same_version_conflict(self):
        store = self.case / 'store'
        first = self.cli('release', '--materialize', '--source', self.package, '--store', store)
        self.assertTrue(first['created'])
        self.assertEqual(Path(first['release']['root']), store / 'devlyn-cli' / self.release['version'])
        before = snapshot(store)
        second = self.cli('release', '--materialize', '--source', self.package, '--store', store)
        self.assertFalse(second['created'])
        self.assertEqual(snapshot(store), before)
        root = self.copy()
        changed = root / 'bin/devlyn.js'
        changed.write_bytes(changed.read_bytes() + b'\n// different payload\n')
        def alter(m):
            next(f for f in m['files'] if f['path'] == 'bin/devlyn.js')['sha256'] = hashlib.sha256(changed.read_bytes()).hexdigest()
        self.change_manifest(root, alter)
        self.cli('release', '--verify', '--root', root)
        self.assertEqual(self.cli('release', '--materialize', '--source', root, '--store', store, code=3)['code'], 'release-version-conflict')
        self.assertEqual(snapshot(store), before)

    def test_npm_installed_source_captures_only_release_payload(self):
        tarball = self.case / 'installed-source.tgz'
        with tarfile.open(tarball, 'w:gz') as archive:
            archive.add(self.package, arcname='package')
        npm = Path(shutil.which('npm')).resolve()
        command = [npm] if os.name != 'nt' else [NODE, npm.parent / 'node_modules/npm/bin/npm-cli.js']
        run([*command, 'install', '--prefix', self.case / 'install', '--offline', '--ignore-scripts', '--no-audit', '--no-fund',
             '--cache', os.environ.get('npm_config_cache', str(self.case / 'cache')), tarball])
        source = self.case / 'install/node_modules/devlyn-cli'
        self.assertTrue((source / 'node_modules/.bin/marked').exists())
        before = snapshot(source)
        result = self.cli('release', '--materialize', '--source', source, '--store', self.case / 'store')
        captured = Path(result['release']['root'])
        self.assertFalse((captured / 'node_modules/.bin').exists())
        self.cli('release', '--verify', '--root', captured)
        self.assertEqual(result['release']['digest'], self.release['digest'])
        self.cli('status', '--project', self.case, package=source)
        self.assertEqual(snapshot(source), before)
        (source / 'node_modules/.bin/unlisted').write_text('not npm scaffolding', encoding='utf-8')
        self.assertEqual(self.cli('release', '--materialize', '--source', source, '--store', self.case / 'other', code=1)['code'], 'release-file-list-mismatch')

    def test_materialize_failures_never_publish_partial_release(self):
        # Inject real IO failures at copying and rename; assertions observe the public destination.
        script = self.case / 'failure.cjs'
        script.write_text("""const assert = require('assert/strict'), fs = require('fs'), path = require('path');
const [pkg, store, phase] = process.argv.slice(2);
const release = require(path.join(pkg, 'bin/release.js'));
const mkdir = fs.mkdtempSync, write = fs.writeFileSync;
let staging;
fs.mkdtempSync = (...args) => { staging = mkdir(...args); return staging; };
fs.writeFileSync = (file, ...args) => {
  if (phase === 'copy' && staging && file.startsWith(staging)) throw Object.assign(new Error('injected write failure'), {code:'EIO'});
  return write(file, ...args);
};
fs.renameSync = (...args) => { assert.equal(fs.existsSync(args[1]), false); throw Object.assign(new Error('injected rename failure'), {code:'EIO'}); };
assert.throws(() => release.materializeRelease(pkg, store), /injected/);
assert.deepEqual(fs.readdirSync(path.join(store, 'devlyn-cli')), []);
""", encoding='utf-8')
        for phase in ['copy', 'rename']:
            run(['node', script, self.package, self.case / phase, phase])

    def test_concurrent_materialize(self):
        argv = ['node', str(self.package / 'bin/devlyn.js'), 'release', '--materialize', '--source', str(self.package),
                '--store', str(self.case / 'store'), '--json']
        workers = [subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment()) for _ in range(3)]
        results = []
        for worker in workers:
            stdout, stderr = worker.communicate(timeout=60)
            self.assertEqual(worker.returncode, 0, (stdout, stderr))
            results.append(json.loads(stdout)['data'])
        self.assertEqual(sum(r['created'] for r in results), 1)
        self.assertEqual(len({r['release']['digest'] for r in results}), 1)
        self.assertEqual(os.listdir(self.case / 'store/devlyn-cli'), [self.release['version']])

    def test_status_is_pure_including_home_release_queue_and_git(self):
        repo = self.init_repo(self.case / 'repo')
        (repo / 'AGENTS.md').write_bytes((self.package / 'harness/AGENTS.md').read_bytes())
        (repo / 'CLAUDE.md').write_text('@AGENTS.md\n', encoding='utf-8')
        self.commit(repo)
        queue = repo / '.git/devlyn-loops'
        queue.mkdir()
        (queue / 'queue.md').write_text('legacy unfinished queue\n', encoding='utf-8')
        (queue / 'harness.json').write_text('{invalid', encoding='utf-8')
        home = self.case / 'home'
        home.mkdir()
        env = environment()
        env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / '.codex'), CLAUDE_CONFIG_DIR=str(home / '.claude'))
        before = snapshot(self.case), snapshot(self.package)
        data = self.cli('status', '--project', repo, '--engine', 'codex', env=env)
        self.assertEqual((snapshot(self.case), snapshot(self.package)), before)
        self.assertEqual(data['repository']['root'], str(repo))
        self.assertFalse(data['repository']['sourceRepository'])
        agents = next(i for i in data['instructions'] if i['path'].endswith('AGENTS.md'))
        self.assertEqual((agents['ownership'], agents['committed'], agents['applicability']), ('current', True, 'unknown'))
        self.assertEqual(agents['applicableEngines'], [])
        self.assertNotIn('queue', data)
        self.assertNotIn('engines', data)
        self.assertEqual({r['name'] for r in data['requirements']}, {'node', 'python', 'git', 'git-bash', 'gh'})

    @unittest.skipIf(os.name == 'nt', 'the product starts gh.exe without a shell; the purity tests above are the native proof')
    def test_status_asks_gh_its_version_without_its_telemetry_state(self):
        # Prediction: gh 2.91 and later creates a device id in its state folder at the start of every command unless
        # GH_TELEMETRY is falsy; status asks gh with it off, so the home stays as it was and gh's version is read.
        stubs = self.case / 'stubs'
        stubs.mkdir()
        gh = stubs / 'gh'
        gh.write_text("#!/bin/sh\ncase \"${GH_TELEMETRY-unset}\" in\n  ''|0|false|no|disabled|off) ;;\n"
                      "  *) mkdir -p \"$HOME/.local/state/gh\" && : > \"$HOME/.local/state/gh/device-id\" ;;\nesac\n"
                      "echo 'gh version 2.103.3 (2026-11-01)'\n", encoding='utf-8')
        gh.chmod(0o755)
        # The variable reaches gh's child only: a python3 stub records what it got and runs the real one.
        record, python = self.case / 'python3.record', stubs / 'python3'
        python.write_text(f"#!/bin/sh\necho \"GH_TELEMETRY=${{GH_TELEMETRY-unset}}\" >> '{record}'\n"
                          f"exec '{shutil.which('python3')}' \"$@\"\n", encoding='utf-8')
        python.chmod(0o755)
        home = self.case / 'home'
        home.mkdir()
        env = {**environment(), 'HOME': str(home), 'PATH': os.pathsep.join((str(stubs), os.environ['PATH']))}
        env.pop('GH_TELEMETRY', None)
        before = snapshot(home)
        data = self.cli('status', '--project', self.case, env=env)
        self.assertEqual(snapshot(home), before)
        self.assertEqual(set(record.read_text(encoding='utf-8').splitlines()), {'GH_TELEMETRY=unset'})
        self.assertEqual(next(r for r in data['requirements'] if r['name'] == 'gh'),
                         {'name': 'gh', 'required': False, 'available': True, 'version': '2.103.3', 'reasons': []})

    @unittest.skipIf(os.name == 'nt', "the stubs are POSIX scripts; the gate's native status check is the Windows proof")
    def test_git_bash_is_the_bash_whose_pwd_w_prints_a_windows_path(self):
        # Prediction: Git for Windows' bash is told from Cygwin's, WSL's and any other bash by its builtin `pwd -W`,
        # whatever its version label (2.54 and later print x86_64-pc-cygwin); the version is its $BASH_VERSION line,
        # and no startup file of the user's runs. macOS and Linux bashes refuse -W, so there the row (never required)
        # is unavailable.
        clean = {key: value for key, value in environment().items() if key not in ('BASH_ENV', 'ENV')}

        def row(available, version, required=True):
            return {'name': 'git-bash', 'required': required, 'available': available, 'version': version,
                    'reasons': [] if available else [{'code': 'requirement-unavailable', 'params': {'name': 'git-bash'}}]}

        def probe(folder, platform='win32', **variables):
            script = ("if (process.argv[2]) Object.defineProperty(process, 'platform', {value: process.argv[2]});"
                      "const rows = require(process.argv[1]).requirements();"
                      "process.stdout.write(JSON.stringify(rows.find((r) => r.name === 'git-bash')));")
            env = {**clean, 'PATH': str(folder), **variables}
            result = run([NODE, '-e', script, self.package / 'bin/harness-status.js', platform],
                         env={key: value for key, value in env.items() if value is not None})
            return json.loads(result.stdout)

        def stub(name, body=None):
            folder = self.case / name
            folder.mkdir()
            if body is not None:
                (folder / 'bash').write_text('#!/bin/sh\n' + body, encoding='utf-8')
                (folder / 'bash').chmod(0o755)
            return folder

        real = shutil.which('bash')
        version = run([real, '-c', 'echo "$BASH_VERSION"'], env=clean).stdout.decode().split('(')[0]
        msys = "printf '5.3.15(2)-release\\n%s\\n' '{}'\n"
        cases = [('msys', stub('msys', msys.format('C:/Program Files/Git/')), row(True, '5.3.15')),
                 ('unc', stub('unc', msys.format('//server/share/Git/')), row(True, '5.3.15')),
                 ('digits in the path', stub('digits', "echo 'PortableGit 2.56.0 ready'\n" + msys.format('C:/Tools/Git 2.53/')),
                  row(True, '5.3.15')),
                 ('a POSIX path last', stub('posix', msys.format('/')), row(False, '5.3.15')),
                 ('a Windows path, exit 1', stub('exit', msys.format('C:/x/') + 'exit 1\n'), row(False, '5.3.15')),
                 ('cygwin refuses -W', stub('cygwin', "echo '5.3.15(2)-release'\n"
                                            "echo 'bash: line 1: pwd: -W: invalid option' >&2\nexit 1\n"), row(False, '5.3.15')),
                 ('wsl without a distribution', stub('wsl', "echo 'Windows Subsystem for Linux has no installed "
                                                     "distributions.'\nexit 1\n"), row(False, None)),
                 ('no bash', stub('none'), row(False, None)),
                 ('the real bash', Path(real).parent, row(False, version))]
        for name, folder, expected in cases:
            with self.subTest(name):
                self.assertEqual(probe(folder), expected)
        with self.subTest('the real bash on this platform'):
            self.assertEqual(probe(Path(real).parent, ''), row(False, version, required=False))
        with self.subTest('a startup file'):
            log, startup = self.case / 'startup.log', self.case / 'startup.sh'
            startup.write_text(f"echo sourced >> '{log}'\ntrap 'echo from the startup file' EXIT\n", encoding='utf-8')
            # The control: a bash started without -p runs that file, and its trap prints after the script's output.
            control = run([real, '-c', 'echo script'], env={**clean, 'BASH_ENV': str(startup)}).stdout.decode()
            self.assertEqual((control, log.read_text(encoding='utf-8')), ('script\nfrom the startup file\n', 'sourced\n'))
            log.unlink()
            # A real bash, through the product's own arguments, whose `pwd -W` answers as Git for Windows' does.
            wrapper = stub('wrapper', f"for arg do\n  shift\n  case $arg in *'pwd -W'*) arg=$(printf '%s\\n' \"$arg\" | "
                                      f"'{shutil.which('sed')}' 's#pwd -W#echo \"C:/Program Files/Git/\"#') ;; esac\n"
                                      f"  set -- \"$@\" \"$arg\"\ndone\nexec '{real}' \"$@\"\n")
            self.assertEqual(probe(wrapper), row(True, version))
            self.assertEqual(probe(wrapper, BASH_ENV=str(startup)), row(True, version))
            self.assertFalse(log.exists())
        # A bash at shell level 1 that thinks sshd started it (SSH_CLIENT set, or stdin a socket, as Node's pipes are)
        # reads ~/.bashrc even under -p: macOS /bin/bash 3.2.57 and Ubuntu's bash 5.2.21 do. The real bash itself, as a
        # /bin/sh wrapper would raise SHLVL and hide the case. Its `pwd` function would make the row read as Git Bash.
        home, marker = self.case / 'bashrc home', self.case / 'bashrc.marker'
        home.mkdir()
        (home / '.bashrc').write_text(f"echo sourced >> '{marker}'\npwd() {{ echo 'C:/from the bashrc/'; }}\n", encoding='utf-8')
        for level in ('0', None):
            with self.subTest('a ~/.bashrc', SHLVL=level):
                self.assertEqual(probe(Path(real).parent, HOME=str(home), SSH_CLIENT='192.0.2.1 50000 22', SHLVL=level),
                                 row(False, version))
                self.assertFalse(marker.exists())

    def test_status_source_repository_and_linked_worktree_identity(self):
        repo = self.init_repo(self.case / 'repo')
        (repo / 'package.json').write_text('{"name":"devlyn-cli"}', encoding='utf-8')
        (repo / 'bin').mkdir()
        (repo / 'bin/devlyn.js').write_text('// source', encoding='utf-8')
        self.commit(repo)
        worktree = self.case / 'worktree'
        run(['git', '-C', repo, 'worktree', 'add', '-qb', 'fixture', worktree])
        (worktree / 'package.json').unlink()
        first = self.cli('status', '--project', repo)
        second = self.cli('status', '--project', worktree)
        self.assertTrue(first['repository']['sourceRepository'])
        self.assertTrue(second['repository']['sourceRepository'])
        self.assertEqual(first['repository']['commonGitDir'], second['repository']['commonGitDir'])

    def test_instruction_ownership_and_uncommitted_edits(self):
        repo = self.init_repo(self.case / 'repo')
        agents = repo / 'AGENTS.md'
        original = (self.package / 'harness/AGENTS.md').read_bytes()
        # Prediction: the suite passes 27 of 27; if a rewording removes this text from the managed block, the mutation
        # changes nothing and the test fails with this message alone, before any status is compared.
        edited = original.replace(b'1. **No workaround**', b'1. **A workaround**', 1)
        if edited == original:
            self.fail("the 'modified' case no longer edits the managed block: pick text it holds")
        agents.write_bytes(b'\xef\xbb\xbf' + original.replace(b'\n', b'\r\n'))
        self.commit(repo)
        data = self.cli('status', '--project', repo)['instructions'][0]
        self.assertEqual((data['ownership'], data['committed']), ('current', True))
        for content, expected in [(original + b'local edit\n', 'current'), (edited, 'modified'),
                                  (original + original, 'modified'), (b'# Owner rules\n', 'unowned'),
                                  (b'```md\n' + original + b'```\n', 'unowned')]:
            agents.write_bytes(content)
            data = self.cli('status', '--project', repo)['instructions'][0]
            self.assertEqual((data['ownership'], data['committed']), (expected, False))

    def test_previous_managed_instructions_are_outdated_and_cleanup_preserves_owner_bytes(self):
        # Prediction: intact blocks from 4.2.0-4.3.20, 4.3.21, 4.3.36, 4.3.37-4.3.38, 4.3.39, 4.3.40 and 4.3.41 are outdated.
        # Cleanup removes only their managed bytes.
        for commit, digest in (('c903a9c8', '4823ba898cdf99ce24366a3d1983af63cdb14d2e1b95b5bdafea49097f457ff5'),
                               ('f8597c46', '7d559f330bb426022b8166e0a0cbb77d25ca8d204d3ca6c1f4fbcb18c3963626'),
                               ('6d4831fb', '5e6fdd9e66242296b9a1e069a37798a19277adad4a788c08b6b94941973f33be'),
                               ('66e3a2ae', '73a8ee805636c2e6a4655dc150afa57a775c843bec7f607559e1e27135a08d15'),
                               ('d6d71f76', 'd4908880266a7043bd9735b834c9747ecd40fe467378196e6bfa57d7eed8511f'),
                               ('b454126a', '7807f44b25e05c759459ec4420c557688eefa2d8f9863ee83952544d14cd637a'),
                               ('74f7875c', '6d99d8d6b6f9b9cd416620695fbd9dc07c23649971f919955f616b78838ed3d1')):
            with self.subTest(commit=commit):
                self.assert_previous_block_upgrades(self.case / commit, commit, digest)

    def assert_previous_block_upgrades(self, case, commit, digest):
        case.mkdir()
        repo = self.init_repo(case / 'repo')
        prefix = '\ufeff# Owner rules\r\n\r\nKeep 한글 and spacing.  \r\n\r\n'.encode()
        suffix = b'\n# Local footer\nKeep this exact tail.  '
        for name in ('AGENTS.md', 'CLAUDE.md'):
            # The checkout is the caller's repository: read it with the caller's Git trust (CI trusts it by env).
            template = run(['git', 'show', f'{commit}:{name}'], cwd=ROOT, env=os.environ).stdout.replace(b'\r\n', b'\n')
            self.assertEqual(hashlib.sha256(template).hexdigest(), digest)
            body = (b'Project-specific instructions outside this managed block take precedence over these defaults.\n\n'
                    + template.rstrip(b'\n') + b'\n')
            block = (b'<!-- devlyn:instructions:begin sha256=' + hashlib.sha256(body).hexdigest().encode()
                     + b' -->\n' + body + b'<!-- devlyn:instructions:end -->\n')
            (repo / name).write_bytes(prefix + block.replace(b'\n', b'\r\n') + suffix)
        self.assertEqual(self.cleanup_outdated_instructions(repo), ['unowned', 'unowned'])
        for name in ('AGENTS.md', 'CLAUDE.md'):
            self.assertEqual((repo / name).read_bytes(), prefix + suffix)

    def test_bare_earlier_instructions_are_outdated_and_removed(self):
        manifest = json.loads((self.package / 'bin/instruction-templates.json').read_bytes())
        for version in ('4.3.36', '4.3.38', '4.3.39', '4.3.40', '4.3.41'):
            with self.subTest(version=version):
                (self.case / version).mkdir()
                repo = self.init_repo(self.case / version / 'repo')
                for name in ('AGENTS.md', 'CLAUDE.md'):
                    template = run(['git', 'show', f'v{version}:{name}'], cwd=ROOT, env=os.environ).stdout
                    (repo / name).write_bytes(template)
                    record, = (entry for entry in manifest[name] if version in entry['versions'])
                    # Cleanup stops at EOF even for an oversized length. Check the stored UTF-16 length too.
                    self.assertEqual(record['length'], len(template.decode('utf-8').encode('utf-16-le')) // 2, name)
                    self.assertEqual(record['sha256'], hashlib.sha256(template).hexdigest(), name)
                self.assertEqual(self.cleanup_outdated_instructions(repo), [])
                for name in ('AGENTS.md', 'CLAUDE.md'):
                    self.assertFalse((repo / name).exists(), name)

    def cleanup_outdated_instructions(self, repo):
        home = repo.parent / 'home'
        home.mkdir()
        env = {**environment(), 'HOME': str(home), 'USERPROFILE': str(home),
               'CODEX_HOME': str(home / '.codex')}
        before = self.cli('status', '--project', repo, env=env)['instructions']
        self.assertEqual([item['ownership'] for item in before], ['outdated', 'outdated'])
        plan = self.cli('cleanup', '--plan', '--project', repo, env=env)
        items = plan['scopes'][0]['items']
        self.assertEqual(sorted((item['relative'], item['action']) for item in items),
                         [('AGENTS.md', 'remove'), ('CLAUDE.md', 'remove')])
        plan_file = repo.parent / 'plan.json'
        plan_file.write_text(json.dumps(plan), encoding='utf-8')
        result = self.cli('cleanup', '--apply', '--plan-file', plan_file, '--digest', plan['digest'], env=env)
        self.assertEqual(result['state'], 'succeeded')
        after = self.cli('status', '--project', repo, env=env)['instructions']
        return [item['ownership'] for item in after]

    def test_committed_compares_raw_instruction_bytes(self):
        repo = self.init_repo(self.case / 'repo')
        agents = repo / 'AGENTS.md'
        for content in [b'# Owner rules\n\xff\x80\n', b'\xef\xbb\xbf# Owner rules\r\n']:
            with self.subTest(content=content):
                agents.write_bytes(content)
                self.commit(repo)
                data = self.cli('status', '--project', repo)
                self.assertTrue(data['instructions'][0]['committed'])
                if b'\xff' in content:
                    self.assertEqual(data['ownership'][0]['reasons'][0]['code'], 'instruction-encoding')
                agents.write_bytes(content + b'\x81')
                self.assertFalse(self.cli('status', '--project', repo)['instructions'][0]['committed'])

    def test_status_engine_ids_use_app_inventory(self):
        repo = self.init_repo(self.case / 'repo')
        self.cli('status', '--project', repo, '--engine', 'antigravity')
        self.assertEqual(self.cli('status', '--project', repo, '--engine', 'agy', code=2)['code'], 'invalid-arguments')

    def test_missing_requirements_are_visible_without_git(self):
        env = environment()
        empty = self.case / 'empty-path'
        empty.mkdir()
        env['PATH'] = str(empty)
        before = snapshot(self.case)
        result = self.cli('status', '--project', self.case, env=env)
        self.assertIsNone(result['repository'])
        for requirement in result['requirements']:
            if requirement['name'] != 'node':
                self.assertFalse(requirement['available'])
                self.assertTrue(requirement['reasons'])
        self.assertEqual(snapshot(self.case), before)

    def test_skill_ownership_summary_and_links(self):
        repo = self.init_repo(self.case / 'repo')
        skill = repo / '.agents/skills/devlyn-ideate'
        shutil.copytree(self.package / 'config/skills/devlyn-ideate', skill)
        data = self.cli('status', '--project', repo)
        self.assertEqual(data['ownership'][0]['proof'], 'current')
        (skill / 'owner-content').write_text('mine', encoding='utf-8')
        data = self.cli('status', '--project', repo)
        self.assertEqual(data['ownership'][0]['proof'], 'none')
        if os.name != 'nt':
            shutil.rmtree(repo / '.agents')
            (repo / '.agents').symlink_to(self.package, target_is_directory=True)
            before = snapshot(self.package)
            data = self.cli('status', '--project', repo)
            self.assertEqual(data['ownership'][0]['proof'], 'none')
            self.assertTrue(data['ownership'][0]['reasons'])
            self.assertEqual(snapshot(self.package), before)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--package-root', type=Path)
    args, remaining = parser.parse_known_args()
    if args.package_root:
        PACKAGE_ROOT = args.package_root.resolve()
    unittest.main(argv=[__file__, *remaining])

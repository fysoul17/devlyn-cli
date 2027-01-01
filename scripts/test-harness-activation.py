#!/usr/bin/env python3
"""Model-free activation, projection and native argv fixtures.

--codex-probe additionally runs only `codex debug prompt-input`, in an isolated
HOME/CODEX_HOME below TMPDIR. No model session, login, or persistent registration.
--package-root exercises an extracted release; otherwise pack this checkout.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPERS = runpy.run_path(str(ROOT / 'scripts/test-harness-release.py'))
run, snapshot, environment = (HELPERS[key] for key in ('run', 'snapshot', 'environment'))
PACKAGE_ROOT = None
CODEX = None
VERSIONS = dict(claude='2.1.307', codex='0.163.0', grok='1.0.62', omp='16.5.0',
                antigravity='1.4.4', cursor='2025.09.12-4852336', opencode='1.19.2',
                kimi='2.3.0', copilot='1.0.98', qwen='0.26.0', pi='1.4.0')
# The version a run-folder channel was examined on, where it is later than the engine's floor.
CHANNEL_VERSIONS = dict(antigravity='1.5.4', cursor='2026.11.05-86047df')
# Stands in for Windows in plan_in_node.
WINDOWS = "Object.defineProperty(process, 'platform', {value: 'win32'});"


class ActivationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='devlyn-activation-')
        cls.work = Path(cls.temp.name).resolve()
        if PACKAGE_ROOT:
            cls.package = PACKAGE_ROOT
        else:
            npm = Path(shutil.which('npm')).resolve()
            command = [npm] if os.name != 'nt' else [shutil.which('node'), npm.parent / 'node_modules/npm/bin/npm-cli.js']
            packed = run([*command, 'pack', ROOT, '--json', '--pack-destination', cls.work,
                          '--cache', cls.work / 'npm-cache'])
            with tarfile.open(cls.work / json.loads(packed.stdout)[0]['filename']) as archive:
                archive.extractall(cls.work, filter='data')
            cls.package = cls.work / 'package'
        cls.cli = cls.package / 'bin/devlyn.js'
        result = run(['node', cls.cli, 'release', '--verify', '--root', cls.package, '--json'])
        # A release may add fields to this answer; the app records these four and sends only them back.
        release = json.loads(result.stdout)['data']['release']
        cls.release = {key: release[key] for key in ('package', 'version', 'digest', 'root')}
        cls.release_before = snapshot(cls.package)

    @classmethod
    def tearDownClass(cls):
        try:
            assert snapshot(cls.package) == cls.release_before, 'activation mutated the release'
        finally:
            cls.temp.cleanup()

    def setUp(self):
        self.case = self.work / self.id().rsplit('.', 1)[-1]
        self.case.mkdir()
        self.home = self.case / 'home'
        self.account = self.case / 'account with spaces 한글'
        self.project = self.case / 'project'
        self.run_dir = self.case / 'run 한글'
        for directory in (self.home, self.account, self.project, self.run_dir):
            directory.mkdir()
        self.env = environment()
        for key in list(self.env):
            if key.startswith(('CODEX_', 'CLAUDE_', 'COPILOT_', 'GROK_', 'QWEN_', 'KIMI_', 'OPENCODE_', 'PI_', 'XDG_')):
                del self.env[key]
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home), CODEX_HOME=str(self.account),
                        XDG_CONFIG_HOME=str(self.home / '.config'), XDG_CACHE_HOME=str(self.home / '.cache'),
                        XDG_DATA_HOME=str(self.home / '.local/share'), XDG_STATE_HOME=str(self.home / '.local/state'))
        run(['git', 'init', '-q', self.project], env=self.env)

    def context(self, engine='codex', **changes):
        return dict(schemaVersion=1, engine=engine, version=VERSIONS[engine], launchMode='fresh',
                    cwd=str(self.project), runDir=str(self.run_dir), projectChoice='devlyn',
                    committedBlockApplies=False, initialPrompt=None, accountRef='fixture',
                    effectiveConfig={'ownerAgent': False} if engine == 'kimi' else {}, **changes)

    def plan(self, context, code=0, file=False, release_root=None):
        raw = json.dumps(context, ensure_ascii=False).encode()
        target = '-'
        if file:
            target = self.case / 'context.json'
            target.write_bytes(raw)
        before = snapshot(self.case)
        result = subprocess.run(['node', str(self.cli), 'activation', '--plan', '--release-root', str(release_root or self.package),
                                 '--context-file', str(target), '--json'], input=raw if target == '-' else None,
                                capture_output=True, env=self.env, timeout=30)
        self.assertEqual(result.returncode, code, result.stderr.decode())
        self.assertEqual(snapshot(self.case), before, 'plan wrote files')
        value = json.loads(result.stdout)
        self.assertEqual(value['ok'], code == 0)
        return self.as_read(value['data']) if code == 0 else value['error']

    def as_read(self, answer):
        # A release named in an answer or a marker, read as the app reads it: the four fields it records, whatever a
        # release adds beside them.
        if answer['release']:
            answer['release'] = {key: answer['release'][key] for key in self.release}
        return answer

    def sync(self, code=0, account=None):
        result = run(['node', self.cli, 'machine', 'sync', '--release-root', self.package,
                      '--engine', 'codex', '--account-home', account or self.account, '--json'], env=self.env, code=code)
        value = json.loads(result.stdout)
        return value['data' if code == 0 else 'error']

    def overrides(self, plan):
        args = plan['engineArgs']
        return {key: value for index, arg in enumerate(args) if arg == '-c'
                for key, value in tomllib.loads(args[index + 1]).items()}

    def test_per_engine_fresh_fixture(self):
        # Prediction: Copilot configures both session channels; other engine defaults stay unchanged. At their
        # floors Cursor and Antigravity have no first task to carry the principles, so nothing is delivered.
        # Every engine bin/engines.js names is tested here and has its own plan, never a silent 'disabled'.
        flags = dict(claude='--plugin-dir', codex='-c', grok='--rules', omp='--config',
                     kimi='--agent-file', qwen='--append-system-prompt', pi='--skill')
        self.assertEqual(list(VERSIONS), json.loads(run(['node', '-p', 'JSON.stringify(require(process.argv[1]).ENGINE_IDS)',
                                                         self.package / 'bin/engines.js']).stdout))
        for engine in VERSIONS:
            with self.subTest(engine=engine):
                plan = self.plan(self.context(engine), file=True)
                self.assertEqual(plan['release'], self.release)
                self.assertEqual(plan['channels']['engine'], engine)
                self.assertNotEqual(plan['channels']['overall'], 'disabled')
                self.assertEqual(plan['channels']['executor']['supported'], engine in ('claude', 'codex', 'grok', 'antigravity'))
                if engine in flags:
                    self.assertIn(flags[engine], plan['engineArgs'])
                if engine in ('cursor', 'antigravity'):
                    self.assertEqual(plan['engineArgs'], [])
                    self.assertEqual(plan['channels']['overall'], 'unavailable')
                if engine == 'copilot':
                    self.assertEqual(plan['channels']['overall'], 'configured')
                for file in plan['files']:
                    self.assertEqual(file['sha256'], hashlib.sha256(file['utf8'].encode()).hexdigest())
                    self.assertFalse(Path(file['relativePath']).is_absolute())

    def test_per_engine_none_preserves_owner_configuration(self):
        for engine in VERSIONS:
            with self.subTest(engine=engine):
                ctx = self.context(engine)
                ctx['projectChoice'] = 'none'
                plan = self.plan(ctx)
                for key, empty in [('engineArgs', []), ('envPatch', {}), ('files', []), ('machineSync', None), ('release', None), ('prompt', None)]:
                    self.assertEqual(plan[key], empty)
                for name in ('principles', 'skills', 'hide'):
                    self.assertEqual(plan['channels'][name]['state'], 'disabled')
                self.assertEqual(plan['channels']['overall'], 'disabled')

    def test_per_engine_below_floor_and_unreadable_versions_are_refused_with_their_own_reason(self):
        # Prediction: below the examined floor names the floor; an unreadable version says so; neither plans delivery.
        older = dict(cursor='2025.01.01-abcdef1')
        for engine in VERSIONS:
            cases = [(older.get(engine, '0.0.0'), 'engine-version-unsupported', {'minimum': VERSIONS[engine]})]
            major, minor, patch = (VERSIONS[engine].split('.') + ['0', '0'])[:3] if engine != 'cursor' else ('', '', '')
            if engine != 'cursor' and int(patch) > 0:
                # The adjacent patch below the floor is refused too.
                cases.append((f'{major}.{minor}.{int(patch) - 1}', 'engine-version-unsupported', {'minimum': VERSIONS[engine]}))
            cases += [(version, 'engine-version-unreadable', {}) for version in (None, 'abc', '1.2')]
            for version, code, params in cases:
                with self.subTest(engine=engine, version=version):
                    ctx = self.context(engine)
                    ctx['version'] = version
                    plan = self.plan(ctx)
                    self.assertEqual(plan['channels']['overall'], 'unavailable')
                    self.assertEqual(plan['engineArgs'], [])
                    for name in ('principles', 'skills'):
                        self.assertEqual(plan['channels'][name]['reasons'], [{'code': code, 'params': params}])

    def test_newer_releases_including_new_majors_are_taken(self):
        # Prediction: a newer patch, minor or major (and a newer Cursor build) plans exactly like the examined
        # version: a version number is not evidence that a channel broke (omp 18 kept both flags devlyn uses). An
        # engine whose channel was examined on a later version than its floor is compared with that version.
        newer = dict(claude=('2.1.308', '2.3.0', '3.0.0'), codex=('0.163.1', '0.171.2', '1.0.0'), grok=('1.4.0', '2.0.0'),
                     omp=('16.9.1', '18.14.2'), antigravity=('1.5.5', '1.6.0', '2.0.0'),
                     cursor=('2026.11.06-abcdef1', '2027.01.05-abcdef1'), opencode=('1.25.0', '2.0.0'), kimi=('2.9.0', '3.0.0'),
                     copilot=('1.2.0', '2.0.0'), qwen=('0.31.0', '1.0.0'), pi=('1.4.1', '2.0.0'))
        for engine in VERSIONS:
            ctx = self.context(engine)
            ctx.update(version=CHANNEL_VERSIONS.get(engine, VERSIONS[engine]), initialPrompt={'text': 'owner task', 'transport': 'argv'})
            examined = self.plan(ctx)
            for version in newer[engine]:
                with self.subTest(engine=engine, version=version):
                    ctx['version'] = version
                    plan = self.plan(ctx)
                    self.assertNotEqual(plan['channels']['overall'], 'unavailable')
                    for key in ('engineArgs', 'envPatch', 'prompt', 'files'):
                        self.assertEqual(plan[key], examined[key])

    def test_per_engine_committed_block_still_receives_release_defaults(self):
        # Prediction: a committed project block (possibly an older release's) never suppresses the selected release text.
        for engine in VERSIONS:
            for prompt in (None, {'text': 'owner task', 'transport': 'argv'}):
                with self.subTest(engine=engine, prompt=prompt):
                    ctx = self.context(engine)
                    ctx.update(initialPrompt=prompt)
                    expected = self.plan(ctx)
                    ctx['committedBlockApplies'] = True
                    self.assertEqual(self.plan(ctx), expected)
                    if prompt:
                        self.assertIn('The following Devlyn instructions are defaults', json.dumps(expected))

    def test_per_engine_resume_fork_uses_recorded_binding_even_when_none(self):
        for engine in VERSIONS:
            for mode in ('resume', 'fork'):
                with self.subTest(engine=engine, mode=mode):
                    ctx = self.context(engine)
                    ctx.update(launchMode=mode, recordedRelease=self.release, projectChoice='none')
                    plan = self.plan(ctx)
                    self.assertEqual(plan['release'], self.release)
                    if engine == 'kimi':
                        self.assertEqual(plan['engineArgs'], [])
                        self.assertEqual(plan['channels']['overall'], 'partial')
                    elif engine in ('claude', 'codex'):
                        self.assertEqual(plan['channels']['overall'], 'configured')
                    ctx['recordedRelease'] = None
                    disabled = self.plan(ctx)
                    self.assertEqual(disabled['channels']['overall'], 'disabled')
                    self.assertIsNone(disabled['release'])

    def test_per_engine_legacy_resume_fork_adopts_selected_release(self):
        # Prediction: unbound continuations select like fresh launches, while Kimi still skips continuation delivery.
        for engine in VERSIONS:
            for mode in ('resume', 'fork'):
                with self.subTest(engine=engine, mode=mode):
                    ctx = self.context(engine)
                    ctx['launchMode'] = mode
                    plan = self.plan(ctx)
                    self.assertEqual(plan['release'], self.release)
                    if engine in ('claude', 'codex'):
                        self.assertEqual(plan['channels']['overall'], 'configured')
                    elif engine == 'kimi':
                        self.assertEqual(plan['channels']['overall'], 'partial')
                        self.assertEqual(plan['engineArgs'], [])
                        recorded = self.plan({**ctx, 'recordedRelease': self.release})
                        for name in ('principles', 'skills'):
                            self.assertEqual(plan['channels'][name]['reasons'], [
                                {'code': f'{name}-unavailable', 'params': {'launchMode': mode, 'ownerAgent': False}}])
                            self.assertEqual(plan['channels'][name], recorded['channels'][name])
                    ctx['projectChoice'] = 'none'
                    disabled = self.plan(ctx)
                    self.assertEqual(disabled['channels']['overall'], 'disabled')
                    self.assertIsNone(disabled['release'])

    def test_resume_ignores_current_default_root(self):
        ctx = self.context()
        ctx.update(launchMode='resume', recordedRelease=self.release)
        # The current default may even have disappeared; only the recording is read.
        plan = self.plan(ctx, release_root=self.case / 'removed-current-default')
        self.assertEqual(plan['release'], self.release)

    def test_per_engine_malformed_effective_config(self):
        for engine in VERSIONS:
            for config in (None, [], {'unexpected': 'owner'}):
                with self.subTest(engine=engine, config=config):
                    ctx = self.context(engine)
                    ctx['effectiveConfig'] = config
                    plan = self.plan(ctx)
                    self.assertEqual(plan['engineArgs'], [])
                    self.assertEqual(plan['envPatch'], {})
                    self.assertEqual(plan['channels']['skills']['reasons'][0]['code'], 'config-unreadable')

    def test_context_rejects_full_environment_and_bad_inputs(self):
        self.assertEqual(self.plan(self.context(), release_root='relative', code=2)['code'], 'invalid-arguments')
        for patch in ({'env': {'SECRET': 'no'}}, {'cwd': 'relative'}, {'initialPrompt': 'string'},
                      {'engine': 'agy'}, {'schemaVersion': 2}, {'recordedRelease': {'root': '/bad'}}):
            with self.subTest(patch=patch):
                ctx = self.context()
                ctx.update(patch)
                self.assertEqual(self.plan(ctx, code=2)['code'], 'invalid-arguments')
        ctx = self.context()
        ctx.update(launchMode='resume', recordedRelease={**self.release, 'digest': '0' * 64})
        self.assertEqual(self.plan(ctx, code=3)['code'], 'release-version-conflict')

    def test_codex_merges_effective_values_and_toml_round_trip(self):
        ctx = self.context()
        developer = 'Owner "quoted" \\ values\n한글\t\x7f'
        entries = [{'path': str(self.case / 'owner SKILL.md'), 'enabled': False}]
        ctx['effectiveConfig'] = {'developer_instructions': developer, 'skills': {'config': entries},
                                  'marketplaces': {'owner': {'source_type': 'local', 'source': str(self.case)}},
                                  'plugins': {'owner@owner': {'enabled': True}}}
        values = self.overrides(self.plan(ctx))
        self.assertTrue(values['developer_instructions'].startswith(developer + '\n\n'))
        self.assertEqual(values['marketplaces']['owner'], ctx['effectiveConfig']['marketplaces']['owner'])
        self.assertEqual(values['plugins']['owner@owner'], {'enabled': True})
        self.assertNotIn('skills', values)  # no replacement unless hide is needed
        self.assertIn(str(self.package / 'config/skills/_shared'), values['developer_instructions'])

    def test_codex_none_hides_only_fingerprint_proven_skills(self):
        root = self.home / '.agents/skills'
        shutil.copytree(self.package / 'config/skills/devlyn-ideate', root / 'devlyn-ideate')
        shutil.copytree(self.package / 'config/skills/devlyn-engines', root / 'devlyn-engines')
        (root / 'devlyn-engines/owner-content').write_text('keep mine')
        ctx = self.context()
        ctx['projectChoice'] = 'none'
        ctx['effectiveConfig'] = {'skills': {'config': [{'path': str(root / 'owner/SKILL.md'), 'enabled': True}]}}
        plan = self.plan(ctx)
        entries = self.overrides(plan)['skills']['config']
        self.assertEqual(entries, [*ctx['effectiveConfig']['skills']['config'],
                                  {'path': str(root / 'devlyn-ideate/SKILL.md'), 'enabled': False}])
        self.assertEqual(plan['channels']['hide']['state'], 'configured')
        self.assertEqual(plan['channels']['principles']['state'], 'disabled')
        self.assertEqual(plan['envPatch'], {})

    def test_collision_preserves_owner_skills_per_engine(self):
        root = self.case / 'owner-skills'
        skill = root / 'devlyn-ideate'
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text('---\nname: devlyn-ideate\ndescription: owner\n---\nOwner')
        for engine in VERSIONS:
            with self.subTest(engine=engine):
                ctx = self.context(engine)
                ctx['skillRoots'] = [str(root)]
                plan = self.plan(ctx)
                self.assertEqual(plan['channels']['inheritedDevlyn'], [])
                if engine in ('omp', 'copilot', 'pi'):
                    self.assertEqual(plan['channels']['skills']['state'], 'partial')
                    self.assertEqual(plan['channels']['skills']['reasons'][0]['code'], 'name-collision')
                if engine in ('claude', 'codex'):
                    self.assertEqual(plan['channels']['skills']['state'], 'configured')  # different namespace
                ctx['projectChoice'] = 'none'
                self.assertEqual(self.plan(ctx)['engineArgs'], [])

    def test_codex_market_collision_falls_back_without_overwrite(self):
        ctx = self.context()
        market = 'devlyn-harness-v' + self.release['version'].replace('.', '-')
        ctx['effectiveConfig'] = {'marketplaces': {market: {'source_type': 'local', 'source': '/owner'}}}
        plan = self.plan(ctx)
        self.assertIsNone(plan['machineSync'])
        self.assertEqual(set(self.overrides(plan)), {'developer_instructions'})
        self.assertEqual(plan['channels']['invocation']['kind'], 'read-file')

    def test_claude_plugin_namespace_collision_uses_absolute_invocation(self):
        owner = self.case / 'owner-plugin/.claude-plugin'
        owner.mkdir(parents=True)
        (owner / 'plugin.json').write_text('{"name":"devlyn"}')
        ctx = self.context('claude')
        ctx['effectiveConfig']['pluginDirs'] = [str(owner.parent)]
        plan = self.plan(ctx)
        self.assertNotIn('--plugin-dir', plan['engineArgs'])
        self.assertEqual(plan['channels']['invocation']['kind'], 'read-file')
        self.assertEqual(plan['channels']['skills']['reasons'][0]['code'], 'name-collision')
        ctx['effectiveConfig']['pluginDirs'] = [str(self.package / 'native/claude')]
        plan = self.plan(ctx)
        self.assertNotIn('--plugin-dir', plan['engineArgs'])
        self.assertEqual(plan['channels']['skills']['state'], 'configured')

    def test_append_and_overlay_merges(self):
        for engine, key in [('claude', 'appendSystemPrompt'), ('grok', 'rules'), ('qwen', 'appendSystemPrompt'), ('omp', 'appendSystemPrompt'),
                            ('pi', 'appendSystemPrompt')]:
            with self.subTest(engine=engine):
                ctx = self.context(engine)
                ctx['effectiveConfig'][key] = 'Owner text\n"한글"'
                if engine == 'omp':
                    ctx['effectiveConfig']['skills'] = {'customDirectories': ['/owner one', '/owner two'],
                                                       'ignoredSkills': ['owner-hidden'], 'enableSkillCommands': False}
                plan = self.plan(ctx)
                self.assertIn('Owner text\\n\\"한글\\"', json.dumps(plan, ensure_ascii=False))
                if engine == 'omp':
                    overlay = json.loads(plan['files'][0]['utf8'])
                    self.assertEqual(overlay['skills']['customDirectories'], ['/owner one', '/owner two', str(self.package / 'config/skills')])
                    self.assertEqual(overlay['skills']['ignoredSkills'], ['owner-hidden'])
                    self.assertFalse(overlay['skills']['enableSkillCommands'])

    def test_opencode_preserves_inline_and_rejects_malformed(self):
        ctx = self.context('opencode')
        owner = {'instructions': ['owner.md'], 'skills': {'paths': ['/owner']}, 'permission': {'bash': 'ask'}, 'model': 'owner/model'}
        ctx['effectiveConfig'] = {'inlineConfig': json.dumps(owner)}
        plan = self.plan(ctx)
        merged = json.loads(plan['envPatch']['OPENCODE_CONFIG_CONTENT'])
        self.assertEqual(merged['instructions'][0], 'owner.md')
        self.assertEqual({k: v for k, v in merged.items() if k != 'instructions'}, {k: v for k, v in owner.items() if k != 'instructions'})
        for invalid in ('{', '[]', '{"instructions":null}', '{"instructions":"owner.md"}'):
            ctx['effectiveConfig']['inlineConfig'] = invalid
            plan = self.plan(ctx)
            self.assertEqual(plan['envPatch'], {})
            self.assertEqual(plan['files'], [])

    def test_copilot_instructions_file(self):
        # Prediction: Copilot plans an apply-to-all file with the same defaults/catalog and a verified hash.
        plan = self.plan(self.context('copilot'))
        instructions = self.plan(self.context('opencode'))['files'][0]['utf8']
        content = '---\napplyTo: "**"\n---\n' + instructions
        self.assertEqual(plan['files'], [{'relativePath': 'copilot/devlyn.instructions.md', 'utf8': content,
                                          'sha256': hashlib.sha256(content.encode()).hexdigest()}])
        self.assertEqual(plan['envPatch']['COPILOT_CUSTOM_INSTRUCTIONS_DIRS'], str(self.run_dir / 'copilot'))
        self.assertEqual(plan['channels']['principles'], {
            'state': 'configured', 'mechanism': 'COPILOT_CUSTOM_INSTRUCTIONS_DIRS', 'reasons': []})
        self.assertEqual(plan['channels']['overall'], 'configured')

    def test_copilot_instructions_merge_and_dedupe(self):
        # Prediction: effective instructionsDirs wins over env; null/absent uses env; an existing run dir is unchanged.
        directory = str(self.run_dir / 'copilot')
        self.env['COPILOT_CUSTOM_INSTRUCTIONS_DIRS'] = '/env one,/env two'
        for config, expected in [({}, '/env one,/env two,' + directory),
                                 ({'instructionsDirs': None}, '/env one,/env two,' + directory),
                                 ({'instructionsDirs': ''}, directory),
                                 ({'instructionsDirs': '/owner one,/owner two'}, '/owner one,/owner two,' + directory),
                                 ({'instructionsDirs': '/owner,' + directory + ',/last'}, '/owner,' + directory + ',/last')]:
            with self.subTest(config=config):
                ctx = self.context('copilot')
                ctx['effectiveConfig'] = config
                self.assertEqual(self.plan(ctx)['envPatch']['COPILOT_CUSTOM_INSTRUCTIONS_DIRS'], expected)
        self.env['COPILOT_CUSTOM_INSTRUCTIONS_DIRS'] = '/env,' + directory
        self.assertEqual(self.plan(self.context('copilot'))['envPatch']['COPILOT_CUSTOM_INSTRUCTIONS_DIRS'], '/env,' + directory)

    def test_copilot_instructions_comma_fallback(self):
        # Prediction: a comma in the run path leaves principles unavailable without an instruction file/env patch.
        ctx = self.context('copilot')
        ctx['runDir'] = str(self.case / 'run,comma')
        plan = self.plan(ctx)
        self.assertEqual(plan['files'], [])
        self.assertNotIn('COPILOT_CUSTOM_INSTRUCTIONS_DIRS', plan['envPatch'])
        self.assertEqual(plan['channels']['principles'], {'state': 'unavailable', 'mechanism': None,
            'reasons': [{'code': 'principles-unavailable', 'params': {'detail': 'comma-in-path'}}]})
        self.assertEqual(plan['channels']['skills']['state'], 'configured')

    def test_copilot_committed_block_does_not_bypass_release_instructions(self):
        # Prediction: Copilot injects the release text with or without a committed project block.
        ctx = self.context('copilot')
        ctx['effectiveConfig'] = {'instructionsDirs': '/owner'}
        ctx['committedBlockApplies'] = True
        plan = self.plan(ctx)
        self.assertEqual([f['relativePath'] for f in plan['files']], ['copilot/devlyn.instructions.md'])
        self.assertEqual(plan['envPatch']['COPILOT_CUSTOM_INSTRUCTIONS_DIRS'], '/owner,' + str(self.run_dir / 'copilot'))
        self.assertEqual(plan['channels']['principles'], {
            'state': 'configured', 'mechanism': 'COPILOT_CUSTOM_INSTRUCTIONS_DIRS', 'reasons': []})
        ctx['runDir'] = str(self.case / 'run,comma')
        plan = self.plan(ctx)
        self.assertEqual(plan['files'], [])
        self.assertEqual(plan['channels']['principles']['reasons'],
                         [{'code': 'principles-unavailable', 'params': {'detail': 'comma-in-path'}}])

    def test_opencode_native_skills_merge(self):
        # Prediction: effective paths survive unchanged, duplicates collapse, inline urls remain, and invocation stays read-file.
        ctx = self.context('opencode')
        owner = {'instructions': ['owner.md'], 'skills': {'paths': ['/stale-inline'], 'urls': ['https://example.com/skills']},
                 'permission': {'bash': 'ask'}}
        for paths in ([], ['relative/skills', '/owner skills', 'relative/skills']):
            with self.subTest(paths=paths):
                ctx['effectiveConfig'] = {'inlineConfig': json.dumps(owner), 'skillsPaths': paths}
                plan = self.plan(ctx)
                merged = json.loads(plan['envPatch']['OPENCODE_CONFIG_CONTENT'])
                self.assertEqual(merged['skills'], {'paths': list(dict.fromkeys([*paths, str(self.package / 'config/skills')])),
                                                   'urls': owner['skills']['urls']})
                self.assertEqual(merged['instructions'], ['owner.md', str(self.run_dir / 'devlyn-instructions.md')])
                self.assertEqual(merged['permission'], owner['permission'])
                self.assertEqual(plan['channels']['skills'], {'state': 'configured', 'mechanism': 'skills.paths', 'reasons': []})
                self.assertEqual(plan['channels']['overall'], 'configured')
                self.assertEqual(plan['channels']['invocation'], {
                    'kind': 'read-file', 'text': 'Read ' + str(self.package / 'config/skills/devlyn-ideate/SKILL.md')})
                self.assertNotIn('OPENCODE_CONFIG_DIR', plan['envPatch'])

    def test_opencode_native_skills_release_path_once(self):
        # Prediction: an already-selected release root is deduplicated, not treated as a competing skill source.
        ctx = self.context('opencode')
        root = str(self.package / 'config/skills')
        ctx['effectiveConfig'] = {'skillsPaths': [root, root]}
        plan = self.plan(ctx)
        self.assertEqual(json.loads(plan['envPatch']['OPENCODE_CONFIG_CONTENT'])['skills']['paths'], [root])
        self.assertEqual(plan['channels']['overall'], 'configured')

    def test_opencode_native_skills_unknown_paths_keep_catalog(self):
        # Prediction: absent/null effective paths preserve inline skills and the original partial catalog behavior.
        ctx = self.context('opencode')
        owner = {'skills': {'paths': ['relative/skills'], 'urls': ['https://example.com/skills']}}
        for extra in ({}, {'skillsPaths': None}):
            with self.subTest(extra=extra):
                ctx['effectiveConfig'] = {'inlineConfig': json.dumps(owner), **extra}
                plan = self.plan(ctx)
                self.assertEqual(json.loads(plan['envPatch']['OPENCODE_CONFIG_CONTENT'])['skills'], owner['skills'])
                self.assertEqual(plan['channels']['skills'], {'state': 'partial', 'mechanism': 'absolute-catalog',
                    'reasons': [{'code': 'skills-catalog', 'params': {}}]})
                self.assertEqual(plan['channels']['invocation']['kind'], 'read-file')
                self.assertEqual(plan['channels']['principles']['state'], 'configured')

    def test_opencode_known_selection_none_reports_inherited(self):
        # Prediction: disabling activation still reports effective release skills that cannot be selectively hidden.
        ctx = self.context('opencode')
        root = self.package / 'config/skills'
        ctx['effectiveConfig'] = {'skillsPaths': [str(root)]}
        for changes in ({'projectChoice': 'none'}, {'launchMode': 'resume', 'recordedRelease': None}):
            with self.subTest(changes=changes):
                plan = self.plan({**ctx, **changes})
                self.assertEqual(plan['channels']['inheritedDevlyn'],
                                 [str(root / name / 'SKILL.md') for name in ('devlyn-ideate', 'devlyn-engines')])
                self.assertEqual(plan['channels']['hide']['state'], 'partial')
                self.assertEqual(plan['envPatch'], {})
                self.assertEqual(plan['files'], [])

    def test_opencode_malformed_inline_skills(self):
        # Prediction: malformed inline skills fail closed before an effective-path overlay could mask them.
        ctx = self.context('opencode')
        for skills in (None, [], 'owner', True):
            with self.subTest(skills=skills):
                ctx['effectiveConfig'] = {'skillsPaths': [], 'inlineConfig': json.dumps({'skills': skills})}
                plan = self.plan(ctx)
                self.assertEqual(plan['envPatch'], {})
                self.assertEqual(plan['files'], [])
                for channel in ('principles', 'skills'):
                    self.assertEqual(plan['channels'][channel], {'state': 'partial', 'mechanism': None,
                        'reasons': [{'code': 'config-unreadable', 'params': {'field': 'inlineConfig.skills'}}]})

    def test_opencode_native_skills_collision_keeps_catalog(self):
        # Prediction: collisions in effective paths (relative to cwd) or supplied roots prevent the native overlay.
        root = self.project / 'owner-skills'
        skill = root / 'devlyn-ideate'
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text('---\nname: devlyn-ideate\ndescription: owner\n---\nOwner')
        for effective_path in (str(root), 'owner-skills', None):
            with self.subTest(effective_path=effective_path):
                ctx = self.context('opencode')
                owner = {'skills': {'paths': ['/inline-owner'], 'urls': ['https://example.com/skills']}}
                ctx['effectiveConfig'] = {'inlineConfig': json.dumps(owner),
                                          'skillsPaths': [effective_path] if effective_path else []}
                if effective_path is None:
                    ctx['skillRoots'] = [str(root)]
                plan = self.plan(ctx)
                self.assertEqual(json.loads(plan['envPatch']['OPENCODE_CONFIG_CONTENT'])['skills'], owner['skills'])
                self.assertEqual(plan['channels']['skills'], {'state': 'partial', 'mechanism': 'absolute-catalog',
                    'reasons': [{'code': 'name-collision', 'params': {'name': 'devlyn-ideate', 'path': str(skill / 'SKILL.md')}},
                                {'code': 'skills-catalog', 'params': {}}]})
                self.assertEqual(plan['channels']['invocation']['kind'], 'read-file')

    @unittest.skipIf(os.name == 'nt', 'symlink fixture needs POSIX privileges')
    def test_opencode_native_skills_inspection_error_keeps_catalog(self):
        # Prediction: an uninspectable effective skill source reports its error and prevents the native overlay.
        root = self.project / 'owner-skills'
        root.mkdir()
        (root / 'devlyn-ideate').symlink_to(self.case / 'missing', target_is_directory=True)
        ctx = self.context('opencode')
        ctx['effectiveConfig'] = {'skillsPaths': ['owner-skills']}
        plan = self.plan(ctx)
        self.assertNotIn('skills', json.loads(plan['envPatch']['OPENCODE_CONFIG_CONTENT']))
        self.assertEqual(plan['channels']['skills']['state'], 'partial')
        self.assertEqual([r['code'] for r in plan['channels']['skills']['reasons']],
                         ['name-collision', 'config-unreadable', 'skills-catalog'])

    def test_session_channel_effective_config_validation(self):
        # Prediction: invalid types/NULs fail closed instead of injecting either session channel.
        for engine, key, values in [('copilot', 'instructionsDirs', [[], {}, 1, 'bad\0path']),
                                    ('opencode', 'skillsPaths', ['', {}, 1, [None], ['bad\0path']])]:
            for value in values:
                with self.subTest(engine=engine, value=value):
                    ctx = self.context(engine)
                    ctx['effectiveConfig'] = {key: value}
                    plan = self.plan(ctx)
                    self.assertEqual(plan['envPatch'], {})
                    self.assertEqual(plan['files'], [])
                    self.assertEqual(plan['channels']['skills']['reasons'],
                                     [{'code': 'config-unreadable', 'params': {'field': 'effectiveConfig'}}])

    def test_kimi_native_skills_order(self):
        # Prediction: project roots precede user roots, with the release last and read-file invocation retained.
        roots = [self.project / '.kimi-code/skills', self.project / '.agents/skills',
                 self.home / '.kimi-code/skills', self.home / '.agents/skills']
        for root in roots:
            skill = root / 'owner-skill'
            skill.mkdir(parents=True)
            (skill / 'SKILL.md').write_text('---\nname: owner-skill\ndescription: owner\n---\n' + str(root))
        plan = self.plan(self.context('kimi'))
        self.assertEqual(plan['engineArgs'], ['--agent-file', str(self.run_dir / 'devlyn-kimi.md'),
            *[arg for root in [*roots, self.package / 'config/skills'] for arg in ('--skills-dir', str(root))]])
        self.assertEqual(plan['channels']['skills'], {'state': 'configured', 'mechanism': '--skills-dir', 'reasons': []})
        self.assertEqual(plan['channels']['overall'], 'configured')
        self.assertEqual(plan['channels']['invocation'], {'kind': 'read-file',
            'text': 'Read ' + str(self.package / 'config/skills/devlyn-ideate/SKILL.md')})
        self.assertTrue(plan['files'][0]['utf8'].startswith('${base_prompt}\n\n'))
        self.assertEqual(plan['channels']['principles']['mechanism'], 'agent-file')

    def test_kimi_native_skills_missing_roots(self):
        # Prediction: absent roots and non-directory roots are skipped, leaving only the release skills.
        # Observed: shared collision inspection reports ENOTDIR for a file root, requiring catalog fallback.
        # Prediction (revised): absent roots are skipped; file roots keep that explicit error fallback.
        # Observed (native Windows, run 43664276936): there a file root plans as the absent root, since a lookup through
        # a file finds no entry; only POSIX reported ENOTDIR, and a file cannot hold a skill on either.
        # Prediction (revised): on every platform a file root plans as the absent root.
        plan = self.plan(self.context('kimi'))
        self.assertEqual(plan['engineArgs'], ['--agent-file', str(self.run_dir / 'devlyn-kimi.md'),
                                             '--skills-dir', str(self.package / 'config/skills')])
        self.assertEqual(plan['channels']['skills']['state'], 'configured')
        (self.project / '.kimi-code').mkdir()
        (self.project / '.kimi-code/skills').write_text('not a directory')
        self.assertEqual(self.plan(self.context('kimi')), plan)

    def test_kimi_skill_root_replaced_by_a_file_after_its_lookup_still_collides(self):
        # Prediction: only the lookup's ENOTDIR means absent. A skill folder that existed when it was looked up, whose
        # root then becomes a file, meets ENOTDIR in the fingerprint read (Windows: no entry): the name still collides,
        # with the error.
        root = self.project / '.kimi-code/skills'
        skill = root / 'devlyn-ideate'
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text('---\nname: devlyn-ideate\ndescription: owner\n---\nOwner')
        race = f'''const fs = require('fs'), lstat = fs.lstatSync;
let raced = false;
fs.lstatSync = function (file, options) {{
  const entry = lstat.call(fs, file, options);
  if (!raced && file === {json.dumps(str(skill))} && entry?.isDirectory() && new Error().stack.includes('inspectSkills')) {{
    raced = true;
    fs.rmSync({json.dumps(str(root))}, {{recursive: true}});
    fs.writeFileSync({json.dumps(str(root))}, 'replaced by a file');
  }}
  return entry;
}};'''
        plan = self.plan_in_node(self.context('kimi'), race)
        self.assertTrue(root.is_file())
        self.assertEqual(plan['engineArgs'], ['--agent-file', str(self.run_dir / 'devlyn-kimi.md')])
        reasons = plan['channels']['skills']['reasons']
        self.assertEqual([r['code'] for r in reasons], ['name-collision', 'config-unreadable', 'skills-catalog'])
        self.assertEqual(reasons[0]['params'], {'name': 'devlyn-ideate', 'path': str(skill / 'SKILL.md')})
        self.assertEqual(reasons[1]['params']['path'], str(skill))
        if os.name != 'nt':
            self.assertIn('ENOTDIR', reasons[1]['params']['detail'])

    def test_kimi_native_skills_custom_home(self):
        # Prediction: KIMI_CODE_HOME replaces the default Kimi home, while OS-home .agents skills still load.
        custom = self.case / 'custom kimi home'
        roots = [custom / 'skills', self.home / '.agents/skills']
        for root in [*roots, self.home / '.kimi-code/skills']:
            root.mkdir(parents=True)
        self.env['KIMI_CODE_HOME'] = str(custom)
        plan = self.plan(self.context('kimi'))
        self.assertEqual(plan['engineArgs'][2:],
            [arg for root in [*roots, self.package / 'config/skills'] for arg in ('--skills-dir', str(root))])

    def test_kimi_native_skills_project_from_git_file(self):
        # Prediction: a nested cwd finds the nearest .git file and excludes intermediate and outer roots.
        shutil.rmtree(self.project / '.git')
        (self.project / '.git').write_text('gitdir: /fixture/worktree')
        nested = self.project / 'sub/deep'
        nested.mkdir(parents=True)
        roots = [self.project / '.kimi-code/skills', self.project / '.agents/skills']
        for root in [*roots, nested / '.kimi-code/skills', self.project / 'sub/.agents/skills',
                     self.case / '.agents/skills']:
            root.mkdir(parents=True)
        ctx = self.context('kimi')
        ctx['cwd'] = str(nested)
        plan = self.plan(ctx)
        self.assertEqual(plan['engineArgs'][2:],
            [arg for root in [*roots, self.package / 'config/skills'] for arg in ('--skills-dir', str(root))])

    def test_kimi_native_skills_no_git_uses_cwd(self):
        # Prediction: without any .git ancestor only cwd's project roots load, never a parent's roots.
        shutil.rmtree(self.project / '.git')
        roots = [self.project / '.kimi-code/skills', self.project / '.agents/skills']
        for root in [*roots, self.case / '.kimi-code/skills', self.case / '.agents/skills']:
            root.mkdir(parents=True)
        plan = self.plan(self.context('kimi'))
        self.assertEqual(plan['engineArgs'][2:],
            [arg for root in [*roots, self.package / 'config/skills'] for arg in ('--skills-dir', str(root))])

    @unittest.skipIf(os.name == 'nt', 'symlink fixture needs POSIX privileges')
    def test_kimi_native_skills_realpath_dedupe(self):
        # Prediction: aliases resolve to physical roots and duplicate roots retain only their first position.
        physical = self.case / 'physical-skills'
        physical.mkdir()
        for root in [self.project / '.kimi-code/skills', self.home / '.agents/skills']:
            root.parent.mkdir(parents=True)
            root.symlink_to(physical, target_is_directory=True)
        second = self.project / '.agents/skills'
        second.mkdir(parents=True)
        plan = self.plan(self.context('kimi'))
        self.assertEqual(plan['engineArgs'][2:],
            [arg for root in [physical, second, self.package / 'config/skills'] for arg in ('--skills-dir', str(root))])

    def test_kimi_native_skills_collision_keeps_catalog(self):
        # Prediction: an owner devlyn-ideate prevents all skills-dir flags and preserves the catalog with a collision reason.
        skill = self.project / '.kimi-code/skills/devlyn-ideate'
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text('---\nname: devlyn-ideate\ndescription: owner\n---\nOwner')
        plan = self.plan(self.context('kimi'))
        self.assertEqual(plan['engineArgs'], ['--agent-file', str(self.run_dir / 'devlyn-kimi.md')])
        self.assertEqual(plan['channels']['skills'], {'state': 'partial', 'mechanism': 'absolute-catalog',
            'reasons': [{'code': 'name-collision', 'params': {'name': 'devlyn-ideate', 'path': str(skill / 'SKILL.md')}},
                        {'code': 'skills-catalog', 'params': {}}]})
        self.assertEqual(plan['channels']['invocation']['kind'], 'read-file')

    @unittest.skipIf(os.name == 'nt', 'symlink fixture needs POSIX privileges')
    def test_kimi_native_skills_inspection_error_keeps_catalog(self):
        # Prediction: an uninspectable skill prevents native registration and exposes the collision and inspection error.
        root = self.project / '.kimi-code/skills'
        root.mkdir(parents=True)
        (root / 'devlyn-ideate').symlink_to(self.case / 'missing', target_is_directory=True)
        plan = self.plan(self.context('kimi'))
        self.assertEqual(plan['engineArgs'], ['--agent-file', str(self.run_dir / 'devlyn-kimi.md')])
        self.assertEqual(plan['channels']['skills']['mechanism'], 'absolute-catalog')
        self.assertEqual([r['code'] for r in plan['channels']['skills']['reasons']],
                         ['name-collision', 'config-unreadable', 'skills-catalog'])

    def test_kimi_owner_agent_and_continuation_unchanged(self):
        # Prediction: owner agents and recorded resume/fork sessions still receive no files, argv, or invocation.
        for mode, owner in [('fresh', True), ('resume', False), ('fork', False)]:
            with self.subTest(mode=mode, owner=owner):
                ctx = self.context('kimi')
                ctx['launchMode'] = mode
                ctx['effectiveConfig']['ownerAgent'] = owner
                if mode != 'fresh':
                    ctx['recordedRelease'] = self.release
                plan = self.plan(ctx)
                self.assertEqual(plan['engineArgs'], [])
                self.assertEqual(plan['files'], [])
                self.assertEqual(plan['envPatch'], {})
                self.assertIsNone(plan['channels']['invocation'])
                for name in ('principles', 'skills'):
                    self.assertEqual(plan['channels'][name], {'state': 'partial', 'mechanism': None,
                        'reasons': [{'code': name + '-unavailable', 'params': {'launchMode': mode, 'ownerAgent': owner}}]})

    def test_copilot_append_and_kimi_wrapper(self):
        ctx = self.context('copilot')
        ctx['effectiveConfig'] = {'skillsDirs': '/owner one,/owner two'}
        plan = self.plan(ctx)
        self.assertEqual(plan['envPatch']['COPILOT_SKILLS_DIRS'], '/owner one,/owner two,' + str(self.package / 'config/skills'))
        ctx = self.context('kimi')
        plan = self.plan(ctx)
        self.assertTrue(plan['files'][0]['utf8'].startswith('${base_prompt}\n\n'))
        ctx['effectiveConfig']['ownerAgent'] = True
        plan = self.plan(ctx)
        self.assertEqual(plan['files'], [])
        self.assertEqual(plan['engineArgs'], [])

    def instructions(self):
        # The release defaults, then the skill catalog: the text every engine's principles carry.
        if not hasattr(self, '_instructions'):
            defaults = (self.package / 'config/skills/_shared/runtime-principles.md').read_bytes().decode()
            text = self.plan(self.context('opencode'))['files'][0]['utf8']
            self.assertTrue(text.startswith(defaults + '\n\n'))
            self.assertTrue(text[len(defaults) + 2:].startswith('Devlyn session skill catalog'))
            self._instructions = text
        return self._instructions

    def pi_skills(self):
        return [arg for name in ('devlyn-ideate', 'devlyn-engines') for arg in ('--skill', str(self.package / 'config/skills' / name))]

    def assert_pi_configured(self, plan, owner):
        content = '\n\n'.join(part for part in (owner, self.instructions()) if part)
        self.assertEqual(plan['engineArgs'], ['--append-system-prompt', str(self.run_dir / 'devlyn-instructions.md'), *self.pi_skills()])
        self.assertEqual(plan['files'], [{'relativePath': 'devlyn-instructions.md', 'utf8': content,
                                          'sha256': hashlib.sha256(content.encode()).hexdigest()}])
        self.assertEqual(plan['envPatch'], {'DEVLYN_HARNESS_ROOT': str(self.package)})
        self.assertEqual(plan['channels']['principles'], {'state': 'configured', 'mechanism': 'append-system-prompt', 'reasons': []})
        self.assertEqual(plan['channels']['skills'], {'state': 'configured', 'mechanism': '--skill', 'reasons': []})
        self.assertEqual(plan['channels']['invocation'], {'kind': 'slash', 'text': '/skill:devlyn-ideate'})
        self.assertEqual(plan['channels']['overall'], 'configured')

    def write(self, file, text):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding='utf-8', newline='\n')
        return file

    def test_pi_configured_plan(self):
        # Prediction: with no owner text anywhere, pi gets one per-run file (defaults, then catalog) by
        # --append-system-prompt and both skills by --skill; both channels configured, no executor.
        plan = self.plan(self.context('pi'))
        self.assert_pi_configured(plan, None)
        self.assertEqual((plan['prompt'], plan['machineSync']), (None, None))
        self.assertEqual(plan['channels']['executor'],
                         {'supported': False, 'reasons': [{'code': 'executor-unqualified', 'params': {'engine': 'pi'}}]})

    def test_pi_supplied_append_text_wins_and_no_file_is_read(self):
        # Prediction: supplied text, an empty string included, leads the file as is; neither APPEND_SYSTEM.md nor
        # the trust record is read (a malformed record would make principles partial).
        agent = self.home / '.pi/agent'
        self.write(agent / 'APPEND_SYSTEM.md', 'AGENT FILE')
        self.write(agent / 'trust.json', 'not json')
        self.write(self.project / '.pi/APPEND_SYSTEM.md', 'PROJECT FILE')
        for text in ('Supplied text\n"한글"', ''):
            with self.subTest(text=text):
                ctx = self.context('pi')
                ctx['effectiveConfig'] = {'appendSystemPrompt': text}
                self.assert_pi_configured(self.plan(ctx), text)

    def test_pi_agent_dir_append_file(self):
        # Prediction: with no project file, pi's agent dir supplies the owner text when none is supplied (key
        # absent or null): PI_CODING_AGENT_DIR, whose leading ~ is the home folder, else ~/.pi/agent.
        cases = [(None, self.home / '.pi/agent'), (str(self.case / 'custom agent'), self.case / 'custom agent'),
                 ('~/tilde agent', self.home / 'tilde agent')]
        for _, directory in cases:
            self.write(directory / 'APPEND_SYSTEM.md', f'OWNER {directory.name}\n한글')
        for variable, directory in cases:
            for config in ({}, {'appendSystemPrompt': None}):
                with self.subTest(variable=variable, config=config):
                    self.env.pop('PI_CODING_AGENT_DIR', None)
                    if variable:
                        self.env['PI_CODING_AGENT_DIR'] = variable
                    ctx = self.context('pi')
                    ctx['effectiveConfig'] = config
                    self.assert_pi_configured(self.plan(ctx), f'OWNER {directory.name}\n한글')

    def test_pi_project_append_file_follows_saved_trust(self):
        # Prediction: the project's .pi/APPEND_SYSTEM.md is read only when pi's saved trust for the folder, or for
        # its nearest decided parent, is true; a saved false reads the agent dir's file instead.
        agent = self.home / '.pi/agent'
        self.write(agent / 'APPEND_SYSTEM.md', 'AGENT FILE')
        self.write(self.project / '.pi/APPEND_SYSTEM.md', 'PROJECT FILE')
        project, parent = os.path.realpath(self.project), os.path.realpath(self.case)
        for saved, owner in [({project: True}, 'PROJECT FILE'), ({project: False}, 'AGENT FILE'),
                             ({parent: True, project: None}, 'PROJECT FILE'), ({parent: True, project: False}, 'AGENT FILE')]:
            with self.subTest(saved=saved):
                self.write(agent / 'trust.json', '\ufeff' + json.dumps(saved))
                self.assert_pi_configured(self.plan(self.context('pi')), owner)

    def test_pi_undecided_or_unreadable_trust_leaves_the_flag_off(self):
        # Prediction: with a project file and no saved decision, or a trust record pi cannot read, no
        # --append-system-prompt is passed (pi's own lookup stays intact): principles partial with the reason,
        # skills still native.
        project_file = self.write(self.project / '.pi/APPEND_SYSTEM.md', 'PROJECT FILE')
        trust = self.home / '.pi/agent/trust.json'
        undecided = [{'code': 'principles-unavailable', 'params': {'detail': 'project-trust-undecided', 'path': str(project_file)}}]
        for record in (None, '{}', json.dumps({os.path.realpath(self.project): None}), json.dumps({'/elsewhere': True}),
                       'not json', '[]', '{"x": "yes"}'):
            with self.subTest(record=record):
                if record is None:
                    trust.unlink(missing_ok=True)
                else:
                    self.write(trust, record)
                plan = self.plan(self.context('pi'))
                self.assertEqual(plan['engineArgs'], self.pi_skills())
                self.assertEqual(plan['files'], [])
                self.assertEqual(plan['envPatch'], {'DEVLYN_HARNESS_ROOT': str(self.package)})
                principles = plan['channels']['principles']
                self.assertEqual((principles['state'], principles['mechanism']), ('partial', None))
                if record in ('not json', '[]', '{"x": "yes"}'):
                    self.assertEqual([(r['code'], r['params']['path']) for r in principles['reasons']], [('config-unreadable', str(trust))])
                else:
                    self.assertEqual(principles['reasons'], undecided)
                self.assertEqual(plan['channels']['skills'], {'state': 'configured', 'mechanism': '--skill', 'reasons': []})
                self.assertEqual(plan['channels']['overall'], 'partial')

    def test_pi_extension_loaded_before_trust_leaves_the_flag_off(self):
        # Prediction: pi asks the extensions it loads before trust first, so while one can exist (the agent dir's
        # extensions folder, extensions or packages named by the user settings, or those settings unreadable) a
        # saved decision, trusted or not, settles nothing: no --append-system-prompt, principles undecided. Dot
        # entries and node_modules in that folder hold none, and the saved decision applies as before.
        agent = self.home / '.pi/agent'
        self.write(agent / 'APPEND_SYSTEM.md', 'AGENT FILE')
        project_file = self.write(self.project / '.pi/APPEND_SYSTEM.md', 'PROJECT FILE')
        undecided = {'state': 'partial', 'mechanism': None, 'reasons': [
            {'code': 'principles-unavailable', 'params': {'detail': 'project-trust-undecided', 'path': str(project_file)}}]}
        extensions, settings = agent / 'extensions', agent / 'settings.json'
        sources = [(extensions / 'owner.ts', ''), (extensions / 'owner/index.ts', ''), (settings, '{"extensions": ["~/owner.ts"]}'),
                   (settings, '{"packages": ["npm:owner"]}'), (settings, 'not json')]
        inert = [(extensions / '.owner.ts', ''), (extensions / 'node_modules/owner/index.ts', ''),
                 (settings, '{"extensions": [], "packages": []}')]
        for saved, owner in [(True, 'PROJECT FILE'), (False, 'AGENT FILE')]:
            self.write(agent / 'trust.json', json.dumps({os.path.realpath(self.project): saved}))
            for file, text in [*sources, *inert]:
                with self.subTest(saved=saved, file=file, text=text):
                    shutil.rmtree(extensions, ignore_errors=True)
                    settings.unlink(missing_ok=True)
                    self.write(file, text)
                    plan = self.plan(self.context('pi'))
                    if (file, text) in inert:
                        self.assert_pi_configured(plan, owner)
                    else:
                        self.assertNotIn('--append-system-prompt', plan['engineArgs'])
                        self.assertEqual(plan['files'], [])
                        self.assertEqual(plan['channels']['principles'], undecided)

    @unittest.skipIf(os.name == 'nt', 'symlink fixture needs POSIX privileges')
    def test_pi_without_principles_a_collision_has_no_catalog(self):
        # Prediction: an unreadable owner file also leaves the flag off; then a same-named skill leaves only the
        # absolute invocation, since the catalog travels in the principles file.
        owner = self.home / '.pi/agent/APPEND_SYSTEM.md'
        owner.parent.mkdir(parents=True)
        owner.symlink_to(owner.name)  # a link to itself cannot be read
        skill = self.write(self.home / '.agents/skills/devlyn-ideate/SKILL.md', '---\nname: devlyn-ideate\ndescription: owner\n---\n')
        plan = self.plan(self.context('pi'))
        self.assertEqual((plan['engineArgs'], plan['files'], plan['envPatch']), ([], [], {}))
        self.assertEqual(plan['channels']['principles'], {'state': 'partial', 'mechanism': None,
            'reasons': [{'code': 'config-unreadable', 'params': {'path': str(owner), 'detail': 'ELOOP'}}]})
        self.assertEqual(plan['channels']['skills'], {'state': 'partial', 'mechanism': None,
            'reasons': [{'code': 'name-collision', 'params': {'name': 'devlyn-ideate', 'path': str(skill)}}]})
        self.assertEqual(plan['channels']['invocation'],
                         {'kind': 'read-file', 'text': 'Read ' + str(self.package / 'config/skills/devlyn-ideate/SKILL.md')})

    def test_pi_same_named_skill_in_each_root_keeps_catalog(self):
        # Prediction: a devlyn-ideate in any root pi discovers drops --skill for the catalog; roots pi never reads
        # (.claude/skills, a parent's .pi/skills, .agents/skills above the Git root) leave skills native.
        nested = self.project / 'sub'
        nested.mkdir()
        custom = self.case / 'custom agent'
        found = [(self.home / '.pi/agent/skills', None), (custom / 'skills', str(custom)), (self.home / '.agents/skills', None),
                 (nested / '.pi/skills', None), (nested / '.agents/skills', None), (self.project / '.agents/skills', None)]
        ignored = [self.home / '.claude/skills', self.project / '.pi/skills', self.case / '.agents/skills']
        for root, variable in [*found, *[(root, None) for root in ignored]]:
            with self.subTest(root=root):
                skill = self.write(root / 'devlyn-ideate/SKILL.md', '---\nname: devlyn-ideate\ndescription: owner\n---\nOwner')
                self.env.pop('PI_CODING_AGENT_DIR', None)
                if variable:
                    self.env['PI_CODING_AGENT_DIR'] = variable
                ctx = self.context('pi')
                ctx['cwd'] = str(nested)
                plan = self.plan(ctx)
                if (root, variable) in found:
                    self.assertEqual(plan['engineArgs'], ['--append-system-prompt', str(self.run_dir / 'devlyn-instructions.md')])
                    self.assertEqual(plan['channels']['principles']['state'], 'configured')
                    self.assertEqual(plan['channels']['skills'], {'state': 'partial', 'mechanism': 'absolute-catalog',
                        'reasons': [{'code': 'name-collision', 'params': {'name': 'devlyn-ideate', 'path': str(skill)}},
                                    {'code': 'skills-catalog', 'params': {}}]})
                    self.assertEqual(plan['channels']['invocation']['kind'], 'read-file')
                else:
                    self.assert_pi_configured(plan, None)
                shutil.rmtree(skill.parent)

    def test_pi_skill_named_by_frontmatter_anywhere_below_a_root_keeps_catalog(self):
        # Prediction: pi searches each root down to a SKILL.md, and past one an ignore file hides, takes .md files
        # as skills, and names a skill by its frontmatter, else (also for an empty name) by its folder. The planner
        # reads no ignore files, so a devlyn name on any .md file below a root, or a name that is not one simple
        # line, drops --skill for the catalog; other names, plain documents, dot folders and node_modules leave
        # skills native.
        pi_root, agents = self.home / '.pi/agent/skills', self.project / '.agents/skills'

        def skill(name_line):
            return f'---\n{name_line}\ndescription: owner\n---\nOwner'

        colliding = [(pi_root / 'owner/SKILL.md', skill('name: devlyn-ideate'), 'devlyn-ideate'),
                     (agents / 'pack/deep/SKILL.md', skill('name: "devlyn-engines"  # quoted'), 'devlyn-engines'),
                     (pi_root / 'owner.md', skill("name: 'devlyn-ideate'"), 'devlyn-ideate'),
                     (agents / 'pack/devlyn-engines/SKILL.md', '---\ndescription: owner\n---\n', 'devlyn-engines'),
                     (agents / 'pack/devlyn-ideate/SKILL.md', skill('name: null'), 'devlyn-ideate'),
                     (agents / 'pack/devlyn-ideate/SKILL.md', skill("name: ''"), 'devlyn-ideate'),
                     (agents / 'pack/devlyn-engines/SKILL.md', skill('name: ""'), 'devlyn-engines'),
                     (pi_root / 'owner/SKILL.md', skill('name: >-\n  devlyn-ideate'), None),
                     (pi_root / 'owner/SKILL.md', skill('name: &owner devlyn-ideate'), None),
                     (pi_root / 'owner/SKILL.md', skill('"name": devlyn-ideate'), None),
                     (pi_root / 'owner/SKILL.md', skill('name: owner\nname: devlyn-ideate'), None),
                     (pi_root / 'owner/SKILL.md', '---\n  name: devlyn-ideate\n  description: owner\n---\n', None)]
        native = [[(pi_root / 'owner/SKILL.md', skill('name: owner-skill'))], [(pi_root / 'README.md', 'devlyn-ideate')],
                  [(pi_root / 'other/SKILL.md', skill('name: null'))], [(pi_root / '.owner/SKILL.md', skill('name: devlyn-ideate'))],
                  [(agents / 'node_modules/owner/SKILL.md', skill('name: devlyn-ideate'))],
                  [(pi_root / 'owner/SKILL.md', skill('name: owner')), (pi_root / 'owner/references/notes.md', 'devlyn-ideate')]]

        def planned(files):
            for root in (pi_root, agents):
                shutil.rmtree(root, ignore_errors=True)
            for file, text in files:
                self.write(file, text)
            return self.plan(self.context('pi'))

        for file, text, name in colliding:
            with self.subTest(file=file, text=text):
                plan = planned([(file, text)])
                self.assertEqual(plan['engineArgs'], ['--append-system-prompt', str(self.run_dir / 'devlyn-instructions.md')])
                self.assertEqual(plan['channels']['skills'], {'state': 'partial', 'mechanism': 'absolute-catalog', 'reasons': [
                    {'code': 'name-collision', 'params': {**({'name': name} if name else {}), 'path': str(file)}},
                    {'code': 'skills-catalog', 'params': {}}]})
                self.assertEqual(plan['channels']['invocation']['kind'], 'read-file')
        # An ignore file can hide a folder's SKILL.md from pi, which then searches below it.
        below = pi_root / 'owner/sub/SKILL.md'
        plan = planned([(pi_root / 'owner/SKILL.md', skill('name: owner')), (below, skill('name: devlyn-ideate'))])
        self.assertEqual(plan['channels']['skills']['reasons'][0],
                         {'code': 'name-collision', 'params': {'name': 'devlyn-ideate', 'path': str(below)}})
        self.assertNotIn('--skill', plan['engineArgs'])
        for files in native:
            with self.subTest(files=files):
                self.assert_pi_configured(planned(files), None)
        if os.name != 'nt':
            shutil.rmtree(pi_root)
            pi_root.mkdir()
            (pi_root / 'loop').symlink_to(pi_root)  # a folder that leads back to its root is searched once
            self.assert_pi_configured(self.plan(self.context('pi')), None)

    def test_pi_home_folders_per_platform(self):
        # Prediction: pi's agent dir, and the ~ it expands in PI_CODING_AGENT_DIR, follow os.homedir(): USERPROFILE on
        # Windows, HOME elsewhere. Its user .agents/skills takes HOME first on both.
        windows = {'HOME': 'C:\\msys64\\home\\me', 'USERPROFILE': 'C:\\Users\\me'}
        posix = {'HOME': '/home/me', 'USERPROFILE': '/mnt/c/Users/me'}
        cases = [('C:\\work', windows, 'win32', 'C:\\Users\\me\\.pi\\agent', 'C:\\msys64\\home\\me'),
                 ('C:\\work', {**windows, 'PI_CODING_AGENT_DIR': '~\\pi'}, 'win32', 'C:\\Users\\me\\pi', 'C:\\msys64\\home\\me'),
                 ('C:\\work', {**windows, 'PI_CODING_AGENT_DIR': '~/pi'}, 'win32', 'C:\\Users\\me\\pi', 'C:\\msys64\\home\\me'),
                 ('C:\\work', {'USERPROFILE': 'C:\\Users\\me'}, 'win32', 'C:\\Users\\me\\.pi\\agent', 'C:\\Users\\me'),
                 ('/work', posix, 'linux', '/home/me/.pi/agent', '/home/me'),
                 ('/work', {**posix, 'PI_CODING_AGENT_DIR': '~/pi'}, 'darwin', '/home/me/pi', '/home/me'),
                 ('/work', {**posix, 'PI_CODING_AGENT_DIR': '~\\pi'}, 'linux', '/work/~\\pi', '/home/me')]
        script = '''const {piFolders} = require(process.argv[1]);
process.stdout.write(JSON.stringify(JSON.parse(process.argv[2]).map(([cwd, env, platform]) => piFolders(cwd, env, platform))));'''
        result = run(['node', '-e', script, self.package / 'bin/harness-activation.js', json.dumps(cases)], env=self.env)
        self.assertEqual(json.loads(result.stdout), [{'agentDir': agent, 'agentsHome': home} for *_, agent, home in cases])

    def test_pi_settings_naming_skills_or_packages_keep_catalog(self):
        # Prediction: a skill or package named in pi's user or project settings may shadow --skill, so the catalog
        # is kept; an unreadable settings file says so; empty lists and other settings leave skills native.
        user, project = self.home / '.pi/agent/settings.json', self.project / '.pi/settings.json'
        for file, text, reasons in [(user, '{"skills": ["../owner-skills"]}', []), (user, '{"packages": ["npm:owner"]}', []),
                                    (project, '{"skills": {"customDirectories": ["/owner"]}}', []),
                                    (user, 'not json', ['config-unreadable']),
                                    (user, '{"skills": [], "packages": [], "theme": "dark"}', None), (project, '', None)]:
            with self.subTest(file=file, text=text):
                self.write(file, text)
                plan = self.plan(self.context('pi'))
                if reasons is None:
                    self.assert_pi_configured(plan, None)
                else:
                    self.assertEqual(plan['engineArgs'], ['--append-system-prompt', str(self.run_dir / 'devlyn-instructions.md')])
                    self.assertEqual(plan['channels']['skills']['mechanism'], 'absolute-catalog')
                    self.assertEqual([r['code'] for r in plan['channels']['skills']['reasons']], [*reasons, 'skills-catalog'])
                    self.assertTrue(all(r['params']['path'] == str(file) for r in plan['channels']['skills']['reasons'][:-1]))
                file.unlink()

    def test_pi_version_floor_and_launch_modes(self):
        # Prediction: a version below 1.4.0 or an unreadable one plans nothing. Resume and fork plan exactly as a
        # fresh launch: pi rebuilds its system prompt from each launch's arguments, resumed sessions included.
        for version, code, params in [('1.3.9', 'engine-version-unsupported', {'minimum': '1.4.0'}),
                                      (None, 'engine-version-unreadable', {}), ('1.4', 'engine-version-unreadable', {})]:
            with self.subTest(version=version):
                ctx = self.context('pi')
                ctx['version'] = version
                plan = self.plan(ctx)
                self.assertEqual((plan['engineArgs'], plan['files'], plan['envPatch']), ([], [], {}))
                for name in ('principles', 'skills'):
                    self.assertEqual(plan['channels'][name], {'state': 'unavailable', 'mechanism': None,
                                                              'reasons': [{'code': code, 'params': params}]})
        self.write(self.home / '.pi/agent/APPEND_SYSTEM.md', 'AGENT FILE')
        fresh = self.plan(self.context('pi'))
        self.assert_pi_configured(fresh, 'AGENT FILE')
        for mode in ('resume', 'fork'):
            for recorded in ({}, {'recordedRelease': self.release}):
                with self.subTest(mode=mode, recorded=recorded):
                    ctx = {**self.context('pi'), 'launchMode': mode, **recorded}
                    self.assertEqual(self.plan(ctx), fresh)

    def test_omp_reads_owner_append_file_only_when_none_is_supplied(self):
        # Prediction: with no supplied text the planner reads the working directory's .omp/APPEND_SYSTEM.md, else
        # ~/.omp/agent/APPEND_SYSTEM.md, as `devlyn run` does (PI_CODING_AGENT_DIR does not move it). Supplied
        # text, an empty string included, wins and nothing is read; an unreadable file leaves the flag off.
        instructions = self.instructions()
        project = self.write(self.project / '.omp/APPEND_SYSTEM.md', 'OMP PROJECT')
        user = self.write(self.home / '.omp/agent/APPEND_SYSTEM.md', 'OMP USER')
        moved = self.case / 'moved agent'
        self.write(moved / 'APPEND_SYSTEM.md', 'MOVED AGENT')
        self.env['PI_CODING_AGENT_DIR'] = str(moved)
        overlay = str(self.run_dir / 'devlyn-omp.json')

        def plan(config):
            ctx = self.context('omp')
            ctx['effectiveConfig'] = config
            return self.plan(ctx)

        for config, text in [({}, 'OMP PROJECT\n\n' + instructions), ({'appendSystemPrompt': None}, 'OMP PROJECT\n\n' + instructions),
                             ({'appendSystemPrompt': 'Supplied'}, 'Supplied\n\n' + instructions),
                             ({'appendSystemPrompt': ''}, instructions)]:
            with self.subTest(config=config):
                result = plan(config)
                self.assertEqual(result['engineArgs'], ['--config', overlay, '--append-system-prompt', text])
                self.assertEqual(result['channels']['principles'], {'state': 'configured', 'mechanism': 'append-system-prompt', 'reasons': []})
        project.unlink()
        self.assertEqual(plan({})['engineArgs'], ['--config', overlay, '--append-system-prompt', 'OMP USER\n\n' + instructions])
        project.mkdir()  # a folder is no file, as `devlyn run` reads it
        self.assertEqual(plan({})['engineArgs'], ['--config', overlay, '--append-system-prompt', 'OMP USER\n\n' + instructions])
        project.rmdir()
        user.unlink()
        self.assertEqual(plan({})['engineArgs'], ['--config', overlay, '--append-system-prompt', instructions])
        if os.name == 'nt':
            return
        project.symlink_to(project.name)  # a link to itself cannot be read
        self.assertEqual(plan({'appendSystemPrompt': 'Supplied'})['channels']['principles']['state'], 'configured')
        unreadable = plan({})
        self.assertEqual(unreadable['engineArgs'], ['--config', overlay])
        self.assertEqual(unreadable['channels']['principles'], {'state': 'partial', 'mechanism': None,
            'reasons': [{'code': 'config-unreadable', 'params': {'path': str(project), 'detail': 'ELOOP'}}]})
        self.assertEqual(unreadable['channels']['skills']['mechanism'], 'skills.customDirectories')

    def first_task_plan(self, ctx, params, code=None):
        # The whole plan 4.3.29 made for Cursor and Antigravity: a first task carries the principles and the catalog
        # ahead of the owner's text; without one nothing is injected, both channels are unavailable with `params`
        # (and `code`, by default each channel's own), and the release is still named.
        prompt = ctx['initialPrompt']
        channels = {'engine': ctx['engine'], 'version': ctx['version'], 'accountRef': 'fixture',
                    'hide': {'state': 'disabled', 'mechanism': None, 'reasons': []},
                    'executor': {'supported': True, 'reasons': []} if ctx['engine'] == 'antigravity' else
                                {'supported': False, 'reasons': [{'code': 'executor-unqualified', 'params': {'engine': ctx['engine']}}]},
                    'inheritedDevlyn': []}
        if prompt:
            channels.update(overall='partial', invocation={'kind': 'read-file', 'text': 'Read ' + str(self.package / 'config/skills/devlyn-ideate/SKILL.md')},
                            principles={'state': 'partial', 'mechanism': 'initial-task', 'reasons': [{'code': 'principles-task-only', 'params': {}}]},
                            skills={'state': 'partial', 'mechanism': 'absolute-catalog', 'reasons': [{'code': 'skills-catalog', 'params': {}}]})
        else:
            channels.update(overall='unavailable', invocation=None, **{name: {'state': 'unavailable', 'mechanism': None,
                'reasons': [{'code': code or f'{name}-unavailable', 'params': params}]} for name in ('principles', 'skills')})
        return {'schemaVersion': 1, 'release': self.release, 'engineArgs': [],
                'envPatch': {'DEVLYN_HARNESS_ROOT': str(self.package)} if prompt else {},
                'prompt': {**prompt, 'text': self.instructions() + '\n\n' + prompt['text']} if prompt else None,
                'files': [], 'machineSync': None, 'channels': channels}

    def test_initial_task_is_preserved_and_never_synthesized(self):
        # Prediction: below the version its channel was examined on, Cursor (2025.09.12 and 2026.11.04) and Antigravity
        # (1.4.4 and 1.5.3) get the plan 4.3.29 made, whole, in every launch mode: only a first task carries the
        # principles and the catalog. Without one both channels name that version as the minimum, since updating the
        # engine is all it takes.
        # Observed (native Windows, run 43664276936): the 12 cases without a first task name platform-unexamined, as
        # the planner does on Windows whatever the version; the 24 with one pass.
        # Prediction (revised): so off Windows; on Windows, without a first task, both channels are unavailable with
        # platform-unexamined, since updating the engine would not help there.
        for engine, version in [('cursor', VERSIONS['cursor']), ('cursor', '2026.11.04-abcdef1'), ('antigravity', '1.4.4'),
                                ('antigravity', '1.5.3')]:
            gate = (({'detail': 'platform-unexamined'}, None) if os.name == 'nt'
                    else ({'minimum': CHANNEL_VERSIONS[engine]}, 'engine-version-unsupported'))
            for mode in ('fresh', 'resume', 'fork'):
                for prompt in (None, *({'text': 'Task "quotes" \\ 한국어\n끝', 'transport': transport} for transport in ('argv', 'stdin'))):
                    with self.subTest(engine=engine, version=version, mode=mode, prompt=prompt):
                        ctx = {**self.context(engine), 'version': version, 'launchMode': mode, 'initialPrompt': prompt}
                        self.assertEqual(self.plan(ctx), self.first_task_plan(ctx, *gate))

    def private_run_dir(self):
        # The run-folder channels are planned only off Windows, and only where every directory from the run directory
        # up is the user's or root's and no one else can write it.
        if os.name == 'nt':
            self.skipTest('the run-folder channels are not planned on Windows')
        if any(folder.stat().st_uid not in (os.getuid(), 0) or folder.stat().st_mode & 0o022
               for folder in (self.run_dir, *self.run_dir.parents)):
            self.skipTest("the temp folder is under a folder that is neither yours nor root's, or one others can write; "
                          'set TMPDIR to a private one')

    def agy(self, **changes):
        # An Antigravity context on the version its run folder was examined on, in a private temp folder.
        self.private_run_dir()
        return {**self.context('antigravity'), 'version': CHANNEL_VERSIONS['antigravity'], **changes}

    def plan_in_node(self, ctx, patch):
        # planActivation in a node process after `patch`, which stands in for a system this machine is not.
        script = patch + '''
const {planActivation} = require(process.argv[1]);
process.stdout.write(JSON.stringify(planActivation(process.argv[2], JSON.parse(process.argv[3]))));'''
        return self.as_read(json.loads(run(['node', '-e', script, self.package / 'bin/harness-activation.js', self.package,
                                            json.dumps(ctx)], env=self.env).stdout))

    def test_run_folder_channels_are_not_planned_on_windows(self):
        # Prediction: on win32, where both channels are unexamined and a folder's owner cannot be read, Antigravity and
        # Cursor at their floors and on their examined versions get the plan 4.3.29 made, whole, with
        # platform-unexamined when nothing is delivered: updating the engine would not help there.
        for engine in CHANNEL_VERSIONS:
            for version in (VERSIONS[engine], CHANNEL_VERSIONS[engine]):
                for prompt in (None, {'text': 'owner task', 'transport': 'argv'}):
                    with self.subTest(engine=engine, version=version, prompt=prompt):
                        ctx = {**self.context(engine), 'version': version, 'initialPrompt': prompt}
                        plan = self.plan_in_node(ctx, WINDOWS)
                        self.assertEqual(plan, self.first_task_plan(ctx, {'detail': 'platform-unexamined'}))

    def test_antigravity_run_folder_only_where_it_is_safe(self):
        # Prediction: Antigravity 1.5.4 loads a Git root's own agents and hooks above an added folder with no trust
        # check, and another user could put a .git or a folder of their own in a directory its group or everyone can
        # write. So a run directory with a .git entry of any kind at its folder or above it (a folder, a linked
        # worktree's file, a dangling link) or with a directory from it up that its group or everyone can write gets
        # the 4.3.29 plan, with run-dir-unsafe and the failing directory when nothing is delivered. The resolved path
        # decides: a link into a repository is refused, and a safe run directory, also one that does not exist yet or
        # whose folder is already a directory of the user's, is planned with its resolved path. The folder itself is
        # checked as it is, not through a link: as a link into a repository, or open to its group, it is refused.
        self.assertEqual(self.plan(self.agy())['engineArgs'], ['--add-dir', str(self.run_dir / 'antigravity')])
        real, mine = self.case / 'real', self.case / 'mine'
        real.mkdir()
        (mine / 'antigravity').mkdir(parents=True)
        (self.case / 'link').symlink_to(real, target_is_directory=True)
        for given, resolved in [(self.case / 'absent/run', self.case / 'absent/run'), (self.case / 'link/run', real / 'run'),
                                (mine, mine)]:
            with self.subTest(run_dir=given):
                self.assertEqual(self.plan(self.agy(runDir=str(given)))['engineArgs'], ['--add-dir', str(resolved / 'antigravity')])
        linked, dangling, group, shared, aliased, opened = (self.case / name for name in (
            'linked', 'dangling', 'group', 'shared', 'aliased', 'opened'))
        for folder in (linked, dangling, group, shared, aliased, opened / 'antigravity'):
            folder.mkdir(parents=True)
        (linked / '.git').write_text('gitdir: /elsewhere/.git/worktrees/linked\n')
        (dangling / '.git').symlink_to(self.case / 'missing')
        (self.case / 'alias').symlink_to(self.project / 'sub', target_is_directory=True)
        (aliased / 'antigravity').symlink_to(self.project / 'sub', target_is_directory=True)
        (self.project / 'sub').mkdir()
        group.chmod(0o775)
        shared.chmod(0o777)
        (opened / 'antigravity').chmod(0o775)
        (self.run_dir / '.git').mkdir()
        cases = [(self.project / '.devlyn/runs/r1', self.project), (linked / 'run', linked), (self.run_dir, self.run_dir),
                 (dangling / 'run', dangling), (self.case / 'alias/run', self.project), (group / 'run', group),
                 (shared / 'run', shared), (aliased, aliased / 'antigravity'), (opened, opened / 'antigravity')]
        for run_dir, unsafe in cases:
            for prompt in (None, {'text': 'owner task', 'transport': 'argv'}):
                with self.subTest(run_dir=run_dir, prompt=prompt):
                    ctx = self.agy(runDir=str(run_dir), initialPrompt=prompt)
                    self.assertEqual(self.plan(ctx), self.first_task_plan(ctx, {'detail': 'run-dir-unsafe', 'path': str(unsafe)}))

    def antigravity_skill(self, root, name):
        # A skill entry of Antigravity's run folder: the release skill's own name and description lines, then the
        # absolute SKILL.md to follow and its folder.
        folder = root / 'config/skills' / name
        head = (folder / 'SKILL.md').read_text(encoding='utf-8').split('---\n')[1].splitlines()
        lines = [next(line for line in head if line.startswith(key + ':')) for key in ('name', 'description')]
        return ('---\n' + '\n'.join(lines) + '\n---\n'
                + f"Read {folder / 'SKILL.md'} and follow it as this skill. Its folder, {folder}, is the skill's folder "
                  '(DEVLYN_SKILL_DIR), not the folder of this file.\n')

    def antigravity_files(self, root, instructions):
        files = [('antigravity/AGENTS.md', instructions)] if instructions else []
        files += [(f'antigravity/.agents/skills/{name}/SKILL.md', self.antigravity_skill(root, name))
                  for name in ('devlyn-ideate', 'devlyn-engines')]
        return [{'relativePath': relative, 'utf8': text, 'sha256': hashlib.sha256(text.encode()).hexdigest()}
                for relative, text in files]

    def rebuilt_release(self, name, edit):
        # A copy of the release with `edit` applied to its sources, rebuilt as a verified release.
        root = self.case / name
        shutil.copytree(self.package, root)
        edit(root)
        run(['node', root / 'bin/devlyn.js', 'release', '--build', '--json'], env=self.env)
        return root

    def test_antigravity_run_folder_by_add_dir_in_every_launch_mode(self):
        # Prediction: on 1.5.4 in a safe run folder, every launch mode, with or without a first task, plans one run
        # folder passed by --add-dir (a conversation keeps its added folders and reads them again on every launch, so a
        # resumed one is handed the same folder): AGENTS.md holding the instructions other engines get,
        # with no frontmatter, and one entry per skill carrying the release skill's own name and description and its
        # absolute SKILL.md. A first task is left untouched; both channels are configured, invoked as /devlyn-ideate.
        ctx = self.agy()
        expected = self.antigravity_files(self.package, self.instructions())
        self.assertTrue(expected[0]['utf8'].startswith('The following Devlyn instructions are defaults'))
        for name, file in zip(('devlyn-ideate', 'devlyn-engines'), expected[1:]):
            self.assertTrue(file['utf8'].startswith(f'---\nname: {name}\ndescription: '))
            self.assertIn(f"Read {self.package / 'config/skills' / name / 'SKILL.md'} and follow it", file['utf8'])
        cases = [('fresh', {}), ('resume', {}), ('resume', {'recordedRelease': self.release}),
                 ('fork', {}), ('fork', {'recordedRelease': self.release})]
        for mode, recorded in cases:
            for prompt in (None, {'text': 'owner task', 'transport': 'stdin'}):
                with self.subTest(mode=mode, recorded=bool(recorded), prompt=prompt):
                    plan = self.plan({**ctx, 'launchMode': mode, 'initialPrompt': prompt, **recorded})
                    self.assertEqual(plan['release'], self.release)
                    self.assertEqual(plan['engineArgs'], ['--add-dir', str(self.run_dir / 'antigravity')])
                    self.assertEqual(plan['files'], expected)
                    self.assertEqual(plan['envPatch'], {'DEVLYN_HARNESS_ROOT': str(self.package)})
                    self.assertEqual((plan['prompt'], plan['machineSync']), (None, None))
                    for channel in ('principles', 'skills'):
                        self.assertEqual(plan['channels'][channel], {'state': 'configured', 'mechanism': 'add-dir', 'reasons': []})
                    self.assertEqual(plan['channels']['invocation'], {'kind': 'slash', 'text': '/devlyn-ideate'})
                    self.assertEqual(plan['channels']['overall'], 'configured')

    def test_antigravity_refuses_a_rule_file_it_would_truncate(self):
        # Prediction: Antigravity truncates a rule file over 24,000 bytes. Instructions of exactly 24,000 bytes are
        # planned as AGENTS.md; three bytes more (the same release one character deeper, named three times in the
        # catalog) plan no AGENTS.md and principles are unavailable with the size, while the skill entries and
        # --add-dir remain.
        ctx = self.agy()
        defaults = (self.package / 'config/skills/_shared/runtime-principles.md').read_bytes()
        root = self.case / 'release'
        catalog = run(['node', '-e', 'process.stdout.write(require(process.argv[1]).skillCatalog({root: process.argv[2]}))',
                       self.package / 'bin/harness-activation.js', root]).stdout
        pad = 24000 - len(defaults) - len(b'\n\n') - len(catalog)

        def grow(release):
            for name in ('CLAUDE.md', 'AGENTS.md'):
                (release / name).write_bytes((release / name).read_bytes() + b'x' * pad)

        self.rebuilt_release('release', grow)
        fits = self.plan(ctx, release_root=root)
        self.assertEqual(len(fits['files'][0]['utf8'].encode()), 24000)
        self.assertEqual(fits['files'][0]['relativePath'], 'antigravity/AGENTS.md')
        self.assertEqual(fits['channels']['principles']['state'], 'configured')
        deeper = root.rename(self.case / 'release1')
        plan = self.plan(ctx, release_root=deeper)
        self.assertEqual(plan['engineArgs'], ['--add-dir', str(self.run_dir / 'antigravity')])
        self.assertEqual(plan['files'], self.antigravity_files(deeper, None))
        self.assertEqual(plan['channels']['principles'], {'state': 'unavailable', 'mechanism': None, 'reasons': [
            {'code': 'principles-unavailable', 'params': {'detail': 'too-large', 'bytes': 24003, 'maximum': 24000}}]})
        self.assertEqual(plan['channels']['skills'], {'state': 'configured', 'mechanism': 'add-dir', 'reasons': []})
        self.assertEqual(plan['channels']['overall'], 'partial')

    def test_antigravity_skill_header_that_cannot_be_read_fails_the_plan(self):
        # Prediction: a release skill whose name or description is not one complete frontmatter line fails the plan
        # with the file and the field; nothing is planned from a guess.
        ctx = self.agy()

        def fold(release):
            file = release / 'config/skills/devlyn-engines/SKILL.md'
            text = file.read_text(encoding='utf-8')
            file.write_text(text.replace('\ndescription: ', '\ndescription: >-\n  ', 1), encoding='utf-8')

        root = self.rebuilt_release('release', fold)
        error = self.plan(ctx, code=1, release_root=root)
        self.assertEqual(error, {'code': 'config-unreadable', 'params': {
            'path': str(root / 'config/skills/devlyn-engines/SKILL.md'), 'field': 'description'}})

    def test_antigravity_same_named_skill_in_a_root_it_reads_keeps_the_catalog(self):
        # Prediction: a devlyn-named skill in a root Antigravity reads (~/.gemini/antigravity-cli/skills,
        # ~/.gemini/skills, ~/.gemini/config/skills, and .agents, .agent, _agents or _agent skills from the working
        # directory up to the Git root) drops the skill entries for the catalog with a name collision; AGENTS.md and
        # --add-dir remain. Roots Antigravity never reads (~/.agents/skills, .claude/skills, above the Git root, and
        # above a working directory outside any repository) leave skills native.
        nested = self.project / 'sub'
        nested.mkdir()
        ctx = self.agy(cwd=str(nested))
        principles_only = self.antigravity_files(self.package, self.instructions())[:1]
        found = [self.home / '.gemini/antigravity-cli/skills', self.home / '.gemini/skills', self.home / '.gemini/config/skills',
                 nested / '.agents/skills', nested / '_agent/skills', self.project / '.agent/skills', self.project / '_agents/skills']
        ignored = [self.home / '.agents/skills', self.project / '.claude/skills', self.case / '.agents/skills']
        for root in [*found, *ignored]:
            with self.subTest(root=root):
                skill = self.write(root / 'devlyn-ideate/SKILL.md', '---\nname: devlyn-ideate\ndescription: owner\n---\nOwner')
                plan = self.plan(ctx)
                shutil.rmtree(skill.parent)
                self.assertEqual(plan['engineArgs'], ['--add-dir', str(self.run_dir / 'antigravity')])
                self.assertEqual(plan['channels']['principles'], {'state': 'configured', 'mechanism': 'add-dir', 'reasons': []})
                if root in found:
                    self.assertEqual(plan['files'], principles_only)
                    self.assertEqual(plan['channels']['skills'], {'state': 'partial', 'mechanism': 'absolute-catalog', 'reasons': [
                        {'code': 'name-collision', 'params': {'name': 'devlyn-ideate', 'path': str(skill)}},
                        {'code': 'skills-catalog', 'params': {}}]})
                    self.assertEqual(plan['channels']['invocation']['kind'], 'read-file')
                else:
                    self.assertEqual(plan['files'], self.antigravity_files(self.package, self.instructions()))
                    self.assertEqual(plan['channels']['overall'], 'configured')
        # Outside any repository Antigravity reads the working directory alone.
        shutil.rmtree(self.project / '.git')
        for root, collides in [(nested / '.agents/skills', True), (self.project / '.agents/skills', False)]:
            with self.subTest(root=root, repository=False):
                skill = self.write(root / 'devlyn-ideate/SKILL.md', '---\nname: devlyn-ideate\ndescription: owner\n---\nOwner')
                plan = self.plan(ctx)
                shutil.rmtree(skill.parent)
                self.assertEqual(plan['channels']['skills']['state'], 'partial' if collides else 'configured')
        # A copy of the release's own skill collides too and is reported as inherited.
        copy = self.project / '.agents/skills/devlyn-ideate'
        shutil.copytree(self.package / 'config/skills/devlyn-ideate', copy)
        plan = self.plan({**ctx, 'cwd': str(self.project)})
        self.assertEqual(plan['channels']['inheritedDevlyn'], [str(copy / 'SKILL.md')])
        self.assertEqual(plan['files'], principles_only)
        self.assertEqual(plan['channels']['skills']['reasons'][0],
                         {'code': 'name-collision', 'params': {'name': 'devlyn-ideate', 'path': str(copy / 'SKILL.md')}})

    def test_antigravity_without_its_run_folder_searches_the_skill_folders_4_3_29_searched(self):
        # Prediction: the planner searches the skill folders Antigravity 1.5.4 reads only where Antigravity can get its
        # run folder. Below 1.5.4 and on Windows it searches what 4.3.29 searched, and the plan is 4.3.29's whole: a copy
        # of the release's own skill in ~/.agents/skills is inherited, one in ~/.gemini/skills is not. From 1.5.4 on, off
        # Windows, the reverse.
        agents, gemini = self.home / '.agents/skills/devlyn-ideate', self.home / '.gemini/skills/devlyn-ideate'
        for copy in (agents, gemini):
            shutil.copytree(self.package / 'config/skills/devlyn-ideate', copy)
        hide = {'state': 'partial', 'mechanism': None, 'reasons': [{'code': 'skills-unavailable', 'params': {'channel': 'selective-hide'}}]}
        older = {**self.context('antigravity'), 'version': '1.5.3', 'initialPrompt': {'text': 'owner task', 'transport': 'argv'}}
        examined = {**older, 'version': CHANNEL_VERSIONS['antigravity']}
        for label, ctx, plan in [('1.5.3', older, self.plan(older)), ('win32', examined, self.plan_in_node(examined, WINDOWS))]:
            with self.subTest(label):
                expected = self.first_task_plan(ctx, {})
                expected['channels'].update(inheritedDevlyn=[str(agents / 'SKILL.md')], hide=hide)
                self.assertEqual(plan, expected)
        if os.name == 'nt':
            return
        channels = self.plan(examined)['channels']
        self.assertEqual((channels['inheritedDevlyn'], channels['hide']), ([str(gemini / 'SKILL.md')], hide))

    def cursor(self, **changes):
        # A Cursor context on the build its plugin folder was examined on, in a private temp folder.
        self.private_run_dir()
        return {**self.context('cursor'), 'version': CHANNEL_VERSIONS['cursor'], **changes}

    def cursor_files(self, instructions, run_dir=None):
        # The plugin folder's session-start hook, which prints the JSON beside it by its absolute path quoted for the
        # shell, and that JSON, every non-ASCII character escaped.
        context = str((run_dir or self.run_dir) / 'cursor/context.json').replace("'", "'\\''")
        hooks = {'version': 1, 'hooks': {'sessionStart': [{'command': f"/bin/cat '{context}'"}]}}
        files = [('cursor/hooks/hooks.json', json.dumps(hooks, separators=(',', ':'), ensure_ascii=False) + '\n'),
                 ('cursor/context.json', json.dumps({'additional_context': instructions}, separators=(',', ':')) + '\n')]
        return [{'relativePath': relative, 'utf8': text, 'sha256': hashlib.sha256(text.encode()).hexdigest()}
                for relative, text in files]

    def test_cursor_plugin_folder_hook_and_release_skills(self):
        # Prediction: on 2026.11.05-86047df a fresh pane, with or without a first task, gets a run plugin folder whose
        # sessionStart hook, /bin/cat with the resolved absolute path quoted for the shell, prints {"additional_context":
        # <the instructions other engines get>} as pure ASCII from any working folder, even with a quote in the path;
        # it is passed by --plugin-dir before the release's config folder, and a run directory reached through a link
        # plans exactly as its resolved path. The first task is left untouched. Principles configured by
        # session-start-hook, skills by plugin-dir, invoked as /devlyn-ideate.
        ctx = self.cursor()
        expected = self.cursor_files(self.instructions())
        context = expected[1]['utf8']
        self.assertTrue(context.isascii())
        self.assertIn('\\u00e9', context)  # the defaults' é, escaped
        self.assertEqual(json.loads(context), {'additional_context': self.instructions()})
        for prompt in (None, {'text': 'owner task', 'transport': 'argv'}):
            with self.subTest(prompt=prompt):
                plan = self.plan({**ctx, 'initialPrompt': prompt})
                self.assertEqual(plan['release'], self.release)
                self.assertEqual(plan['files'], expected)
                self.assertEqual(plan['engineArgs'], ['--plugin-dir', str(self.run_dir / 'cursor'),
                                                      '--plugin-dir', str(self.package / 'config')])
                self.assertEqual(plan['envPatch'], {'DEVLYN_HARNESS_ROOT': str(self.package)})
                self.assertEqual((plan['prompt'], plan['machineSync']), (None, None))
                self.assertEqual(plan['channels']['principles'], {'state': 'configured', 'mechanism': 'session-start-hook', 'reasons': []})
                self.assertEqual(plan['channels']['skills'], {'state': 'configured', 'mechanism': 'plugin-dir', 'reasons': []})
                self.assertEqual(plan['channels']['invocation'], {'kind': 'slash', 'text': '/devlyn-ideate'})
                self.assertEqual(plan['channels']['overall'], 'configured')
        (self.case / 'link').symlink_to(self.run_dir, target_is_directory=True)
        self.assertEqual(self.plan({**ctx, 'runDir': str(self.case / 'link')}), self.plan(ctx))
        quoted = self.case / "owner's run"
        plan = self.plan({**ctx, 'runDir': str(quoted)})
        self.assertEqual(plan['files'], self.cursor_files(self.instructions(), quoted))
        for file in plan['files']:
            self.write(quoted / file['relativePath'], file['utf8'])
        command = json.loads(plan['files'][0]['utf8'])['hooks']['sessionStart'][0]['command']
        printed = subprocess.run(['/bin/sh', '-c', command], cwd=self.case, capture_output=True, check=True).stdout
        self.assertEqual(json.loads(printed), {'additional_context': self.instructions()})

    def test_cursor_hook_only_in_a_safe_run_directory(self):
        # Prediction: the hook is a command Cursor runs, so with a directory from the run directory up that its group or
        # everyone can write, or with no /bin/cat, no hook is planned and the principles reach Cursor exactly as on an
        # older build (ahead of a first task with principles-task-only, or unavailable with run-dir-unsafe and the
        # failing directory, or platform-unexamined); the skills still come natively from the release. The plugin folder
        # is checked as it is: as a link, wherever it leads, it is refused, and as a directory of the user's it is
        # planned. A run directory inside a repository keeps the hook: Cursor does not walk up to a Git root.
        examined = self.cursor()
        group, shared, aliased, elsewhere, mine = (self.case / name for name in ('group', 'shared', 'aliased', 'elsewhere', 'mine'))
        for folder, mode in ((group, 0o775), (shared, 0o777)):
            folder.mkdir()
            folder.chmod(mode)
        for folder in (aliased, elsewhere, mine / 'cursor'):
            folder.mkdir(parents=True)
        (aliased / 'cursor').symlink_to(elsewhere, target_is_directory=True)
        no_cat = "const fs = require('fs'), stat = fs.statSync;\n" \
                 "fs.statSync = (file, ...rest) => (file === '/bin/cat' ? undefined : stat(file, ...rest));"
        cases = [(group / 'run', {'detail': 'run-dir-unsafe', 'path': str(group)}, None),
                 (shared / 'run', {'detail': 'run-dir-unsafe', 'path': str(shared)}, None),
                 (aliased, {'detail': 'run-dir-unsafe', 'path': str(aliased / 'cursor')}, None),
                 (self.run_dir, {'detail': 'platform-unexamined'}, no_cat)]
        for run_dir, params, patch in cases:
            for prompt in (None, {'text': 'owner task', 'transport': 'argv'}):
                with self.subTest(run_dir=run_dir, patch=bool(patch), prompt=prompt):
                    ctx = {**examined, 'runDir': str(run_dir), 'initialPrompt': prompt}
                    plan = self.plan_in_node(ctx, patch) if patch else self.plan(ctx)
                    older = self.first_task_plan(ctx, params)
                    self.assertEqual((plan['prompt'], plan['files'], plan['channels']['principles']),
                                     (older['prompt'], [], older['channels']['principles']))
                    self.assertEqual(plan['engineArgs'], ['--plugin-dir', str(self.package / 'config')])
                    self.assertEqual(plan['channels']['skills'], {'state': 'configured', 'mechanism': 'plugin-dir', 'reasons': []})
                    self.assertEqual(plan['channels']['invocation'], {'kind': 'slash', 'text': '/devlyn-ideate'})
        for run_dir in (mine, self.project / '.devlyn/runs/r1'):
            with self.subTest(run_dir=run_dir):
                plan = self.plan({**examined, 'runDir': str(run_dir)})
                self.assertEqual(plan['files'], self.cursor_files(self.instructions(), run_dir))
                self.assertEqual(plan['channels']['principles'], {'state': 'configured', 'mechanism': 'session-start-hook', 'reasons': []})

    def test_cursor_resumed_or_forked_chat_keeps_what_it_began_with(self):
        # Prediction: resume and fork get the same files and arguments as a fresh pane, but a resumed chat runs no hook
        # and keeps the text its first launch had, so principles are partial with principles-session-start-only; a fork,
        # whose delivery is not established, is reported the same way.
        fresh = self.plan(self.cursor())
        for mode, recorded in [('resume', {}), ('resume', {'recordedRelease': self.release}), ('fork', {}),
                               ('fork', {'recordedRelease': self.release})]:
            with self.subTest(mode=mode, recorded=bool(recorded)):
                plan = self.plan(self.cursor(launchMode=mode, **recorded))
                for key in ('release', 'files', 'engineArgs', 'envPatch', 'prompt'):
                    self.assertEqual(plan[key], fresh[key])
                self.assertEqual(plan['channels']['principles'], {'state': 'partial', 'mechanism': 'session-start-hook',
                    'reasons': [{'code': 'principles-session-start-only', 'params': {}}]})
                self.assertEqual(plan['channels']['skills'], fresh['channels']['skills'])
                self.assertEqual(plan['channels']['overall'], 'partial')

    def test_cursor_same_named_skill_in_a_folder_it_reads_keeps_the_catalog(self):
        # Prediction: on the examined build, a devlyn-named skill in a folder Cursor reads (.cursor, .agents, .claude,
        # .codex or .grok skills in the home folder and from the working directory up to its Git root, and
        # ~/.cursor/skills-cursor) drops the release's --plugin-dir for the catalog with a name collision; the hook
        # stays. Above the Git root nothing collides. An older build is given what it was: a copy of the release's own
        # skill in one of these folders is not reported there.
        nested = self.project / 'sub'
        nested.mkdir()
        ctx = self.cursor(cwd=str(nested))
        hook = self.cursor_files(self.instructions())
        folders = ['.cursor/skills', '.agents/skills', '.claude/skills', '.codex/skills', '.grok/skills']
        found = [*(self.home / folder for folder in folders), self.home / '.cursor/skills-cursor',
                 *(nested / folder for folder in folders), self.project / '.cursor/skills']
        for root in [*found, self.case / '.cursor/skills']:
            with self.subTest(root=root):
                skill = self.write(root / 'devlyn-ideate/SKILL.md', '---\nname: devlyn-ideate\ndescription: owner\n---\nOwner')
                plan = self.plan(ctx)
                shutil.rmtree(skill.parent)
                self.assertEqual(plan['files'], hook)
                self.assertEqual(plan['channels']['principles']['state'], 'configured')
                if root in found:
                    self.assertEqual(plan['engineArgs'], ['--plugin-dir', str(self.run_dir / 'cursor')])
                    self.assertEqual(plan['channels']['skills'], {'state': 'partial', 'mechanism': 'absolute-catalog', 'reasons': [
                        {'code': 'name-collision', 'params': {'name': 'devlyn-ideate', 'path': str(skill)}},
                        {'code': 'skills-catalog', 'params': {}}]})
                    self.assertEqual(plan['channels']['invocation']['kind'], 'read-file')
                else:
                    self.assertEqual(plan['channels']['overall'], 'configured')
        copy = self.home / '.cursor/skills/devlyn-ideate'
        shutil.copytree(self.package / 'config/skills/devlyn-ideate', copy)
        self.assertEqual(self.plan({**ctx, 'cwd': str(self.project)})['channels']['inheritedDevlyn'], [str(copy / 'SKILL.md')])
        self.assertEqual(self.plan(self.context('cursor'))['channels']['inheritedDevlyn'], [])

    def test_projection_regular_idempotent_and_marker(self):
        original = self.account / 'config.toml'
        original.write_text('# owner\n[features]\nowner = true\n')
        first = self.sync()
        before = snapshot(self.account)
        second = self.sync()
        self.assertTrue(first['created'])
        self.assertFalse(second['created'])
        self.assertEqual(snapshot(self.account), before)
        root = Path(first['projectionRoot'])
        self.assertFalse(root.is_symlink())
        self.assertFalse(any(p.is_symlink() for p in root.rglob('*')))
        marker = root / '.devlyn-harness-projection.json'
        self.assertEqual(self.as_read(json.loads(marker.read_bytes())), {'schemaVersion': 1, 'release': self.release, 'source': 'native/codex/plugins/devlyn'})
        self.assertEqual(first['markerSha256'], hashlib.sha256(marker.read_bytes()).hexdigest())

    def test_runtime_paths_cannot_write_inside_release(self):
        ctx = self.context('claude')
        ctx['runDir'] = str(self.package / 'new-run')
        self.assertEqual(self.plan(ctx, code=2)['code'], 'invalid-arguments')
        self.assertEqual(self.sync(code=2, account=self.package)['code'], 'invalid-arguments')

    def test_projection_conflict_preserves_bytes_and_plan_falls_back(self):
        root = Path(self.sync()['projectionRoot'])
        (root / 'skills/devlyn-ideate/SKILL.md').write_text('owner change')
        before = snapshot(self.account)
        self.assertEqual(self.sync(code=3)['code'], 'name-collision')
        self.assertEqual(snapshot(self.account), before)
        plan = self.plan(self.context())
        self.assertIsNone(plan['machineSync'])
        self.assertEqual(plan['channels']['skills']['state'], 'partial')

    def test_projection_extra_file_empty_directory_and_marker_conflict(self):
        root = Path(self.sync()['projectionRoot'])
        for name, is_dir in [('owner.txt', False), ('empty-owner-dir', True), ('.devlyn-harness-projection.json', False)]:
            with self.subTest(name=name):
                file = root / name
                previous = file.read_bytes() if file.exists() else None
                file.mkdir() if is_dir else file.write_text('owner content')
                before = snapshot(self.account)
                self.assertEqual(self.sync(code=3)['code'], 'name-collision')
                self.assertEqual(snapshot(self.account), before)
                if previous is not None:
                    file.write_bytes(previous)
                elif is_dir:
                    file.rmdir()
                else:
                    file.unlink()

    @unittest.skipIf(os.name == 'nt', 'symlink fixture needs POSIX privileges; Windows argv is separate')
    def test_projection_rejects_link_and_hardlink(self):
        root = Path(self.sync()['projectionRoot'])
        moved = self.case / 'projection'
        root.rename(moved)
        root.symlink_to(moved, target_is_directory=True)
        self.assertEqual(self.sync(code=3)['code'], 'name-collision')
        root.unlink()
        moved.rename(root)
        marker = root / '.devlyn-harness-projection.json'
        os.link(marker, self.case / 'hardlink')
        self.assertEqual(self.sync(code=3)['code'], 'name-collision')

    def test_account_home_matches_finalized_environment(self):
        ctx = self.context()
        ctx['accountHome'] = str(self.home)
        self.assertEqual(self.plan(ctx, code=2)['code'], 'config-unreadable')
        ctx['accountHome'] = str(self.account)
        self.assertEqual(self.plan(ctx)['machineSync']['accountHome'], str(self.account))
        if os.name != 'nt':
            alias = self.case / 'account-parent-alias'
            alias.symlink_to(self.case, target_is_directory=True)
            ctx['accountHome'] = str(alias / self.account.name)
            self.assertEqual(self.plan(ctx)['machineSync']['accountHome'], ctx['accountHome'])

    def test_none_hides_only_verified_registered_plugin(self):
        self.sync()
        market = 'devlyn-harness-v' + self.release['version'].replace('.', '-')
        key = 'devlyn@' + market
        ctx = self.context()
        ctx['projectChoice'] = 'none'
        ctx['effectiveConfig'] = {'marketplaces': {market: {'source_type': 'local', 'source': str(self.package / 'native/codex')}},
                                  'plugins': {key: {'enabled': True}, 'owner@elsewhere': {'enabled': True}}}
        plan = self.plan(ctx)
        self.assertEqual(self.overrides(plan)['plugins'], {key: {'enabled': False}, 'owner@elsewhere': {'enabled': True}})
        self.assertIn(key, plan['channels']['inheritedDevlyn'])
        ctx['projectChoice'] = 'devlyn'
        self.assertTrue(self.overrides(self.plan(ctx))['plugins'][key]['enabled'])
        ctx['projectChoice'] = 'none'
        root = Path(self.sync()['projectionRoot'])
        (root / '.devlyn-harness-projection.json').unlink()
        self.assertEqual(self.plan(ctx)['engineArgs'], [], 'name alone must never authorize suppression')

    def test_projection_occupied_publication_lock_is_visible(self):
        market = 'devlyn-harness-v' + self.release['version'].replace('.', '-')
        parent = self.account / 'plugins/cache' / market / 'devlyn'
        parent.mkdir(parents=True)
        lock = parent / ('.' + self.release['version'] + '.lock')
        lock.write_text('owner or interrupted publisher')
        before = snapshot(self.account)
        self.assertEqual(self.sync(code=3)['code'], 'name-collision')
        self.assertEqual(snapshot(self.account), before)

    def test_discovery_stops_at_repository_boundary(self):
        root = self.case / '.agents/skills'
        shutil.copytree(self.package / 'config/skills/devlyn-ideate', root / 'devlyn-ideate')
        ctx = self.context()
        ctx['projectChoice'] = 'none'
        self.assertEqual(self.plan(ctx)['engineArgs'], [])
        ctx['skillRoots'] = [str(root)]
        self.assertIn('skills', self.overrides(self.plan(ctx)))

    def test_status_uses_same_engine_status_without_writes(self):
        ctx = self.context()
        expected = self.plan(ctx)['channels']
        file = self.case / 'status-context.json'
        file.write_text(json.dumps(ctx))
        before = snapshot(self.case)
        result = run(['node', self.cli, 'status', '--project', self.project, '--engine', 'codex', '--context-file', file, '--json'], env=self.env)
        self.assertEqual(json.loads(result.stdout)['data']['engines'], [expected])
        self.assertEqual(snapshot(self.case), before)
        result = run(['node', self.cli, 'status', '--project', self.project, '--engine', 'claude', '--context-file', file, '--json'], env=self.env, code=2)
        self.assertEqual(json.loads(result.stdout)['error']['code'], 'invalid-arguments')

    def test_windows_argv_and_toml_fixture(self):
        values = ['C:\\Users\\한 글\\release', '\\\\server\\share name\\run', 'quotes " and apostrophe \'',
                  'trailing\\', 'line\n두', '$HOME `not executed` $(not executed)']
        script = '''const path = require('path');
const {toml, skillCatalog} = require(process.argv[1]);
const {projectionPath} = require(process.argv[2]);
const values = JSON.parse(process.argv[3]);
process.stdout.write(JSON.stringify({values, toml: toml(values),
 catalog: skillCatalog({root:values[0]}, path.win32),
 projection: projectionPath({version:'4.2.25'},values[1],path.win32)}));'''
        result = run(['node', '-e', script, self.package / 'bin/harness-activation.js', self.package / 'bin/codex-projection.js', json.dumps(values)], env=self.env)
        data = json.loads(result.stdout)
        self.assertEqual(data['values'], values)
        self.assertEqual(tomllib.loads('value=' + data['toml'])['value'], values)
        self.assertIn(values[0] + '\\config\\skills\\_shared', data['catalog'])
        self.assertTrue(data['projection'].startswith(values[1] + '\\plugins\\cache\\'))

    def test_omp_adapter_is_explicitly_ineligible(self):
        adapter = (self.package / 'config/skills/_shared/adapters/omp.adapter.md').read_text()
        self.assertIn('\nexecutor: no\n', adapter)

    def test_codex_native_inactive_selected_inactive(self):
        if not CODEX:
            self.skipTest('opt in with --codex-probe; no model calls')
        version = run([CODEX, '--version'], env=self.env).stdout.decode().strip()
        self.assertEqual(version, 'codex-cli 0.163.0', 'native probe is qualified for the examined generation')
        # Same structure as astra-lab/engine-native/probe-codex-final.py.
        market = self.case / 'owner-market'
        (market / '.agents/plugins').mkdir(parents=True)
        (market / '.agents/plugins/marketplace.json').write_text(json.dumps({'name': 'owner', 'plugins': [
            {'name': 'unrelated', 'source': {'source': 'local', 'path': './plugins/unrelated'}}]}))
        plugin = market / 'plugins/unrelated'
        (plugin / '.codex-plugin').mkdir(parents=True)
        (plugin / '.codex-plugin/plugin.json').write_text(json.dumps({'name': 'unrelated', 'version': '0.0.1', 'skills': './skills/'}))
        skill = plugin / 'skills/owner-skill'
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text('---\nname: owner-skill\ndescription: OWNER_PLUGIN_MARKER\n---\nOwner\n')
        shutil.copytree(plugin, self.account / 'plugins/cache/owner/unrelated/0.0.1')
        config = self.account / 'config.toml'
        config.write_text('developer_instructions="OWNER_DEVELOPER_MARKER"\n[marketplaces.owner]\nsource_type="local"\nsource='
                          + json.dumps(str(market)) + '\n[plugins."unrelated@owner"]\nenabled=true\n')
        original = config.read_bytes()
        self.sync()
        ctx = self.context()
        ctx['effectiveConfig'] = {'developer_instructions': 'OWNER_DEVELOPER_MARKER',
                                  'marketplaces': {'owner': {'source_type': 'local', 'source': str(market)}},
                                  'plugins': {'unrelated@owner': {'enabled': True}}}
        selected = self.plan(ctx)
        ctx['projectChoice'] = 'none'
        inactive = self.plan(ctx)
        for label, plan, expected in [('inactive-before', inactive, False), ('selected', selected, True), ('inactive-after', inactive, False)]:
            env = {**self.env, **plan['envPatch']}
            result = run([CODEX, 'debug', 'prompt-input', *plan['engineArgs'], 'model-free inspection'], cwd=self.project, env=env)
            rendered = result.stdout.decode()
            (self.case / (label + '.json')).write_bytes(result.stdout)
            self.assertIn('OWNER_PLUGIN_MARKER', rendered)
            self.assertIn('OWNER_DEVELOPER_MARKER', rendered)
            self.assertEqual('devlyn:devlyn-ideate' in rendered, expected)
            self.assertEqual('The following Devlyn instructions are defaults' in rendered, expected)
            self.assertEqual(config.read_bytes(), original)
            print(f'Codex {label}: managed={expected}, owner plugin=true, owner developer=true, config unchanged=true', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--package-root', type=Path)
    parser.add_argument('--codex-probe', action='store_true')
    args, remaining = parser.parse_known_args()
    if args.package_root:
        PACKAGE_ROOT = args.package_root.resolve()
    if args.codex_probe:
        CODEX = shutil.which('codex')
        if not CODEX:
            parser.error('--codex-probe requires codex on PATH')
    unittest.main(argv=[__file__, *remaining])

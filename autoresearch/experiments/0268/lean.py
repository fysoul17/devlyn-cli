"""HL of DESIGN "HL": lean.py <hehehe package dir> <out dir> [--diff FILE]. Never dispatches models.

Copies the published package and removes the skills `resume`, `backend-architecture`, `architecture-metrics` and
`observability` with their catalog entries, full-resolve's steps 1 and 4, and every other mention of the four. Where a
sentence only pointed at one of them, the sentence goes; full-resolve's records go to `.hehehe/`. Every edit replaces one
exact anchor that must occur exactly once, so a changed package fails instead of yielding something else. A numbered
list that lost an item is renumbered. The files the installers neither run nor install (docs, release scripts) are left
out. check() refuses a result in which a skill file still names a removed skill, or any file a path inside one.
"""
from pathlib import Path
import re
import shutil
import subprocess
import sys

REMOVED = ('resume', 'backend-architecture', 'architecture-metrics', 'observability')
LEFT_OUT = ('README.md', 'README.en.md', 'USAGE.md', 'CHANGELOG.md', 'scripts')
S = 'plugins/hehehe/skills/'
EDITS = [  # (file, exact anchor, replacement)
    ('package.json', '    "verification:ci": "node plugins/hehehe/skills/resume/scripts/ci-verification.mjs .",\n', ''),
    ('bin/hehehe.mjs',
     'import { runProfileCli } from "../plugins/hehehe/skills/architecture-metrics/scripts/project-profile.mjs";\n', ''),
    ('bin/hehehe.mjs', '  if (args[0] === "profile") {\n    return { command: "profile", profileArgs: args.slice(1) };\n  }\n',
     ''),
    ('bin/hehehe.mjs', '  if (parsed.command === "profile") {\n    await runProfileCli(parsed.profileArgs);\n    return;\n  }\n', ''),
    ('plugins/hehehe/skill-catalog.json', '    "architecture-metrics",\n    "backend-architecture",\n', ''),
    ('plugins/hehehe/skill-catalog.json', '    "observability",\n', ''),
    ('plugins/hehehe/skill-catalog.json', '    "resume",\n', ''),
    ('plugins/hehehe/.codex-plugin/plugin.json',
     '      "Use $hehehe:backend-architecture to design or review backend boundaries and data access.",\n'
     '      "Use $hehehe:observability to verify local runtime evidence and structured backend errors.",\n', ''),
    ('plugins/hehehe/.codex-plugin/plugin.json',
     ' setup.",\n      "Use $hehehe:resume to continue the active workflow run."\n', ' setup."\n'),
    (S + 'full-resolve/SKILL.md', 'workspace/run setup, architecture and build gates, browser and observability validation,',
     'build gates, browser validation,'),
    (S + 'full-resolve/SKILL.md', 'say so in `checks.md` rather', 'say so in `.hehehe/checks.md` rather'),
    (S + 'full-resolve/SKILL.md', '1. **Workspace and run**: use `hehehe:resume` in automatic mode before editing. It selects or '
     'reuses the task branch and worktree, assigns the runtime identity, and resumes or initializes the matching run. Never '
     'move dirty source changes to prepare isolation.\n', ''),
    (S + 'full-resolve/SKILL.md', 'Write `done-criteria.md` in the run directory:', 'Write `done-criteria.md` in `.hehehe/`:'),
    (S + 'full-resolve/SKILL.md', ' If resume returned `memory_context`, treat it as unverified history and check it against '
     'current sources with `hehehe:experience-memory`.', ''),
    (S + 'full-resolve/SKILL.md', '4. **Architecture gate**: for non-trivial backend work use `hehehe:backend-architecture`; for '
     'non-trivial frontend work use `hehehe:frontend-architecture`; use both for cross-stack work. Use '
     '`hehehe:architecture-metrics` to select the project profile and record its thresholds and the chosen boundaries in '
     '`done-criteria.md` or the implementation spec. Skip for documentation-only, configuration-only, generated-code-only, '
     'or obvious one-line changes.\n', ''),
    (S + 'full-resolve/SKILL.md', ' For affected backend or API boundaries, apply `hehehe:observability` in automatic mode '
     'instead of returning raw exceptions or adding ad hoc logging.', ''),
    (S + 'full-resolve/SKILL.md', 'Record outcomes in `checks.md`.', 'Record outcomes in `.hehehe/checks.md`.'),
    (S + 'full-resolve/SKILL.md', ' plus `hehehe:architecture-metrics`', ''),
    (S + 'full-resolve/SKILL.md', 'reasons in `checks.md`, then verify and complete the run through `hehehe:resume`. Write the '
     'final report.', 'reasons in `.hehehe/checks.md`. Write the final report in `.hehehe/final-report.md`.'),
    (S + 'full-resolve/SKILL.md', '- **Integrated local delivery and release**: when the user requests it or the repository has '
     'it configured, follow `hehehe:resume`. It owns the candidate, approval, and main-update rules and the release '
     'handoff.\n', ''),
    (S + 'full-resolve/SKILL.md', 'Completion authority, the gated and ungated completion modes, and what blocks completion are '
     'defined in `hehehe:resume`. ', ''),
    (S + 'full-resolve/agents/openai.yaml', 'with workspace setup, gates,', 'with gates,'),
    (S + 'resolve/SKILL.md', '1. Use `hehehe:resume` in automatic mode. It selects or reuses the matching task workspace, '
     'assigns runtime identity, and initializes or resumes the matching run before edits.\n', ''),
    (S + 'resolve/SKILL.md', '`hehehe:backend-architecture` or ', ''),
    (S + 'resolve/SKILL.md', ' Use `hehehe:architecture-metrics` to select the project profile, then apply its thresholds to '
     'the final diff.', ''),
    (S + 'resolve/SKILL.md', ' Preserve the same `hehehe:resume` workspace and run when switching.', ''),
    (S + 'resolve/SKILL.md', 'Use `hehehe:observability` when the failure crosses a browser, API, backend, database, or '
     'external-service boundary. ', ''),
    (S + 'hehehe/SKILL.md', '| Runtime evidence, structured errors, and request correlation | `hehehe:observability` |\n', ''),
    (S + 'hehehe/SKILL.md', '| Preparing, inspecting, continuing, completing, or retiring a task workspace and run | '
     '`hehehe:resume` |\n', ''),
    (S + 'hehehe/SKILL.md', '`hehehe:resume` is the single owner of the task lifecycle. Use it before new non-trivial code '
     'work. It defines the task branch and worktree decision, run state under `.hehehe/runs/<run-id>/`, the verification '
     'policy that gates completion, integrated local delivery, and release handoff. Other skills refer to it instead of '
     'repeating those rules; when they conflict with a summary elsewhere, `hehehe:resume` wins.\n\n', ''),
    # The records' one folder: run directories belonged to resume, and the legacy-singleton rule forbids that folder.
    (S + 'hehehe/SKILL.md', ' belong to the active run directory.', ' belong in `.hehehe/`.'),
    (S + 'hehehe/SKILL.md', ' Preserve legacy singleton `.hehehe/*.md` files as history and do not append new runs to them.',
     ''),
    (S + 'browser-validate/SKILL.md', 'Apply the zero-install default from `hehehe:observability`; browser tooling is sufficient '
     'unless full logs, metrics, and traces were explicitly requested.\n\n', ''),
    (S + 'clean/SKILL.md', ' Use the explicit retirement gate in `hehehe:resume` only when the user requests it.', ''),
    (S + 'experience-memory/SKILL.md', '`resume` init and status return `memory_context` for the run goal. ', ''),
    (S + 'experience-memory/scripts/experience.mjs', ' Kept under\n// its earlier name because resume calls it after a run '
     'completes.\n', '\n'),
    (S + 'feature-spec/SKILL.md', 'Initialize a run with the run-state script bundled with `hehehe:resume`, or reuse the active '
     'run only when its goal matches. ', ''),
    (S + 'feature-spec/SKILL.md', 'inside that run directory with:', 'in `.hehehe/` with:'),
    (S + 'frontend-architecture/SKILL.md', 'Use `hehehe:architecture-metrics` for non-trivial frontend work. ', ''),
    (S + 'frontend-architecture/SKILL.md', '2. Run `hehehe:architecture-metrics` and record its report in `checks.md`.\n', ''),
    (S + 'implement-ui/SKILL.md', 'Use `hehehe:resume` in automatic mode before non-trivial implementation and run the app with '
     'the selected task workspace and runtime identity.\n', ''),
    (S + 'maintain-codebase/SKILL.md', '1. Use `hehehe:resume` to select or continue one maintenance workspace and run.\n', ''),
    (S + 'pr-loop/SKILL.md', '1. Use `hehehe:resume` to select the PR branch/worktree and matching run. Never repair a PR from '
     'a different or detached head accidentally.\n', ''),
    (S + 'pr-loop/SKILL.md', 'Use the trusted completion verifier from `hehehe:resume` locally and the protected CI',
     'Use the protected CI'),
    (S + 'pr-loop/SKILL.md', ' Preserve the worktree and branch until a separate `hehehe:resume retire` request.', ''),
    (S + 'pr-loop/references/pr-policy.md', ' and must follow `hehehe:resume retire`', ''),
    (S + 'preflight/SKILL.md', 'Use `hehehe:resume` in `status` mode. ', ''),
    (S + 'preflight/SKILL.md', 'For non-trivial backend work, use `hehehe:backend-architecture`; for frontend work,',
     'For frontend work,'),
    (S + 'preflight/SKILL.md', ', then record the `hehehe:architecture-metrics` profile and coupling reports', ''),
    (S + 'preflight/SKILL.md', '- Use `hehehe:observability` in `check` and, when executable, `verify` mode for affected '
     'workflows. Confirm runtime errors are explained, client error responses are safe and stable, structured backend '
     'evidence is correlatable, and full-stack tooling was not made a default dependency.\n', ''),
    (S + 'preflight/SKILL.md', 'Verify the operator-pinned policy through `hehehe:resume` before completion. ', ''),
    (S + 'review/SKILL.md', 'For a non-trivial frontend or backend diff, use `hehehe:architecture-metrics` and include:\n\n'
     '- the project profile score, selected Lite/Standard/Strict profile, and selection source\n'
     "- the selected profile's pass, improve, and fail ranges\n"
     '- automated or raw dependency evidence available from the repository\n- structural hard failures\n'
     '- the highest 0-10 coupling score across changed architectural units\n- evidence for every non-zero dimension\n\n'
     'For backend work, also use `hehehe:backend-architecture` and include:\n\n'
     '- responsibility-boundary or dependency-direction violations as findings\n- unsafe or misplaced ORM/raw-SQL usage\n'
     '- `hehehe:observability` contract violations on affected paths: unstable or missing error codes, raw internal '
     'failures exposed to clients, duplicate or unstructured error logging, missing request correlation, or sensitive '
     'data in logs\n- hotspot-trigger observations only when they represent multiple responsibilities or measurable '
     'test/change-locality risk\n\n', ''),
    (S + 'subagent-resolve/SKILL.md', 'For integrated delivery, the lead owns the handoff and follows `hehehe:resume`, which '
     'defines the candidate, approval, and main-update rules. ', ''),
    (S + 'subagent-resolve/SKILL.md', '4. Use `hehehe:resume` to select one task branch and worktree for the lead and all '
     'sub-agents, then initialize or continue the matching run inside it. Do not create one worktree per sub-agent by '
     'default.\n', ''),
    (S + 'subagent-resolve/SKILL.md', '6. For non-trivial application work, use `hehehe:architecture-metrics` before task '
     'partitioning and lock the project profile plus its coupling thresholds.\n7. For non-trivial backend work, use '
     '`hehehe:backend-architecture` before task partitioning and lock responsibility boundaries and data-access choices.\n',
     ''),
    (S + 'subagent-resolve/SKILL.md', ' and `hehehe:architecture-metrics` on the integrated diff', ' on the integrated diff'),
    (S + 'doctor/scripts/doctor.mjs', '  const resumeTemplate = path.join(\n    options.projectSkillsRoot,\n    "hehehe-resume",\n'
     '    "templates",\n    "done-criteria.md",\n  );\n  let resumeTemplateValid = false;\n  try {\n'
     '    const templateDetails = fs.lstatSync(resumeTemplate);\n'
     '    resumeTemplateValid = !templateDetails.isSymbolicLink() && templateDetails.isFile();\n  } catch {\n'
     '    resumeTemplateValid = false;\n  }\n  if (!resumeTemplateValid) {\n'
     '    invalidSkills.push("hehehe-resume (done-criteria template missing)");\n  }\n', ''),
]
NAMED = re.compile(r'\b(?:%s)\b' % '|'.join(map(re.escape, REMOVED)))  # case-sensitive: "## Observability" is a topic
INSIDE = re.compile(r'skills/(?:%s)\b' % '|'.join(map(re.escape, REMOVED)))


def renumber(text):
    """Number each ordered list 1, 2, 3...: a list runs until a line that is neither an item, indented nor blank."""
    lines, count = [], 0
    for line in text.split('\n'):
        item = re.match(r'(\d+)\. ', line)
        if item:
            count += 1
            line = f'{count}. ' + line[item.end():]
        elif line and not line.startswith(' '):
            count = 0
        lines.append(line)
    return '\n'.join(lines)


def edit(root):
    touched = {}
    for name, old, new in EDITS:
        path = root / name
        text = touched.get(name, path.read_text())
        if text.count(old) != 1:
            raise ValueError(f'{name}: anchor found {text.count(old)} times: {old[:70]!r}')
        touched[name] = text.replace(old, new)
    for name, text in touched.items():
        removed_item = any(n == name and re.match(r'\d+\. ', o) and not w for n, o, w in EDITS)
        (root / name).write_text(renumber(text) if removed_item else text)


def check(root):
    """Every file naming a removed skill (a skill file by its name, any file by a path inside one)."""
    found = []
    for path in sorted(p for p in root.rglob('*') if p.is_file()):
        text = path.read_text(errors='replace')
        rule = NAMED if path.relative_to(root).parts[:2] == ('plugins', 'hehehe') else INSIDE
        found += [f'{path.relative_to(root)}: {m.group(0)}' for m in rule.finditer(text)]
    return found


def lean(package, out):
    if out.exists():
        raise ValueError(f'{out} exists')
    shutil.copytree(package, out, symlinks=True, ignore=lambda d, names: LEFT_OUT if Path(d) == package else ())
    for name in REMOVED:
        shutil.rmtree(out / S / name)
    edit(out)
    found = check(out)
    if found:
        raise ValueError('lean result still names a removed skill: ' + '; '.join(found))
    return out


if __name__ == '__main__':
    package, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    lean(package, out)
    if sys.argv[3:4] == ['--diff']:
        done = subprocess.run(['diff', '-ru', str(package), str(out)], capture_output=True, text=True)
        text = done.stdout.replace(str(package), 'a').replace(str(out), 'b')
        Path(sys.argv[4]).write_text(re.sub(r'^((?:---|\+\+\+) [ab]/\S+)\t.*$', r'\1', text, flags=re.M))  # no times

# Engine activation contract (CLI-3)

`activation --plan --release-root <absolute release> --context-file <absolute file|-> --json`
is read-only. `-` reads UTF-8 JSON from stdin. APP-2 invokes this after finalizing
the account environment and reading effective owner configuration, before saving
launch provenance. Arguments are native argv elements, never shell fragments.
The app retains its permission flags, PTY/monitor wrapper and prompt transport.

The result envelope is `{schemaVersion:1,ok:true,data:ActivationPlan}`; failure is
`{schemaVersion:1,ok:false,error:Reason}` with diagnostics on stderr. Exit codes:
0 success, 1 operational failure, 2 invalid context/arguments, 3 conflict.
Partial/unavailable channel coverage is a successful plan, not a launch claim.

```ts
type EngineId = "claude" | "codex" | "grok" | "omp" | "antigravity" | "cursor"
  | "opencode" | "kimi" | "copilot" | "qwen" | "pi";
type Coverage = "configured" | "partial" | "unavailable" | "disabled";
type ReleaseRef = {
  package: "devlyn-cli"; version: string; digest: string; root: string;
};
type Reason = { code: string; params: Record<string, string | number | boolean> };
type ChannelStatus = { state: Coverage; mechanism: string | null; reasons: Reason[] };
type EngineStatus = {
  engine: EngineId; version: string | null; accountRef: string | null;
  overall: Coverage;
  principles: ChannelStatus; skills: ChannelStatus; hide: ChannelStatus;
  invocation: { kind: "slash" | "dollar" | "read-file"; text: string } | null;
  executor: { supported: boolean; reasons: Reason[] };
  inheritedDevlyn: string[];
};
type ActivationContext = {
  schemaVersion: 1;
  engine: EngineId;
  version: string | null;              // normalized CLI version, no product prefix
  launchMode: "fresh" | "resume" | "fork";
  cwd: string;                        // absolute
  runDir: string;                     // absolute, app-owned per-run directory
  projectChoice: "default" | "devlyn" | "none";
  committedBlockApplies: boolean;     // accepted for compatibility; never suppresses the release
  initialPrompt: { text: string; transport: "argv" | "stdin" } | null;
  accountRef?: string | null;          // opaque account ID; never credentials
  accountHome?: string;               // Codex: existing absolute CODEX_HOME
  skillRoots?: string[];              // extra effective discovery roots, absolute
  effectiveConfig: EffectiveConfig | null;
  recordedRelease?: ReleaseRef | null;
};
type ActivationPlan = {
  schemaVersion: 1;
  release: ReleaseRef | null;
  engineArgs: string[];
  envPatch: Record<string, string | null>;
  prompt: { text: string; transport: "argv" | "stdin" } | null;
  files: Array<{ relativePath: string; utf8: string; sha256: string }>;
  machineSync: { engine: "codex"; accountHome: string } | null;
  channels: EngineStatus;
};
```

`effectiveConfig` is the following engine-specific object. Missing optional
values mean unset; `null` for the whole object means the config read failed.
Unknown top-level context/config keys are refused, so callers cannot accidentally
serialize the entire environment or a complete app-server response. The caller
must exclude credentials from nested effective values too.

```ts
type EffectiveConfig =
  // claude, omp, qwen and pi: read append files into text before planning. For omp and pi an absent
  // or null value means none was supplied: the planner reads the file the engine itself would read.
  | { appendSystemPrompt?: string | null; pluginDirs?: string[] } // claude: effective enabled/launch plugin roots, absolute
  | { appendSystemPrompt?: string | null } // qwen, pi
  | { // codex: values from config/read using final cwd, profile and owner overrides
      developer_instructions?: string | null;
      skills?: { config?: Array<{ path: string; enabled: boolean }> } | null;
      marketplaces?: Record<string, { source_type: string; source: string }> | null;
      plugins?: Record<string, { enabled: boolean }> | null;
    }
  | { rules?: string | null } // grok
  | { // omp: effective skills subtree, including other owner skill settings
      appendSystemPrompt?: string | null;
      skills?: {
        customDirectories?: string[]; ignoredSkills?: string[];
        enableSkillCommands?: boolean; [key: string]: unknown;
      } | null;
    }
  | { // opencode: OPENCODE_CONFIG_CONTENT JSON text; effective skills.paths from debug config
      inlineConfig?: string | null; skillsPaths?: string[] | null;
    }
  | { ownerAgent: boolean } // kimi: explicit owner-selected agent/profile?
  | { // copilot: effective COPILOT_SKILLS_DIRS and COPILOT_CUSTOM_INSTRUCTIONS_DIRS
      skillsDirs?: string | null; instructionsDirs?: string | null;
    }
  | Record<string, never>; // antigravity, cursor
```

The returned segment replaces the recipe's existing append/config segment in
the launch command. Supply effective append text (not a filename or the already
activated harness text). Preserve all other argv. For example, OMP receives one
merged append argument and a skills overlay; the app retains other owner config
flags. Codex table overrides preserve owner plugins/marketplaces; they do not
write config.toml. `prompt:null` leaves the original task untouched. A non-null
prompt replaces the already requested task and retains its transport.

The app writes each `files` entry exclusively under `runDir`, checks its SHA-256,
and retains these bytes/hashes with session provenance. It performs `machineSync`
before launch, then splices `engineArgs` inside the monitored inner command and
applies `envPatch` to that process. A sync conflict is not successful activation.
No new task/model turn is created for an empty terminal.

A folder Antigravity or Cursor loads is planned in `runDir` only where it is safe. The
planner resolves `runDir` (the real path of its deepest existing part, any missing rest
appended), checks the engine's folder in that path (`antigravity/` or `cursor/`) and gives
the engine that path. Every existing level from that folder up to the filesystem root, the
folder included, must be a real directory (a link is not one) owned by the current user or
root that grants no write to group or others, or another user could put a `.git` or a folder
of their own there later; a level that does not exist yet is skipped, a level that cannot be
read (`lstat` fails) refuses the folder, and access-control lists are not evaluated. For
Antigravity no directory from its folder up to the root may hold a `.git` entry of any kind
either: it loads the agents and hooks of a Git root above an added folder with no trust
check, so a caller wanting that channel passes a `runDir` outside the project. A refusal
names the directory that failed (`run-dir-unsafe`). On Windows neither engine gets anything
new (`platform-unexamined`): both channels were examined on macOS, and Windows cannot show
who owns a folder.

Fresh selection uses the supplied release root. On resume/fork, a `recordedRelease`
reference selects and verifies that exact release (even if the project choice is
now None) and explicit null preserves a disabled session. Omission means the
conversation has no recorded binding: it is planned from the supplied release
root and project choice, as a fresh launch is. The app records the result only
when the plan names a release, so a null or failed plan leaves the binding absent
for the next turn to retry. Whenever activation
injects, it injects the selected release's principles: a committed project
block, possibly from an older release, never replaces them, and the session
defaults state that they supersede such a block. This contract
does not claim behavioral resume/child propagation qualification.

None emits no managed activation. Codex can still return targeted hide overrides
for fingerprint-proven ordinary skills or marker-and-content-proven registered
plugins. Owner skills/plugins are preserved. `inheritedDevlyn` contains proven
skill file paths and proven `devlyn@marketplace` registration keys. Other engines
report inherited content and partial hide without broad disable flags.

`status --project <absolute> --engine <id> --context-file <absolute> --json`
returns the same `EngineStatus` in `data.engines[0]`; context engine/CWD must match
the request. Status without context retains CLI-1's pure inspection surface.

## Codex projection

```text
machine sync --release-root <absolute> --engine codex --account-home <absolute> --json
```

```ts
type MachineSyncResult = {
  release: ReleaseRef; projectionRoot: string; created: boolean; markerSha256: string;
};
// <account-home>/plugins/cache/devlyn-harness-v<VERSION-WITH-DASHES>/devlyn/<version>/
// .devlyn-harness-projection.json — exact CLI-2 resolver contract:
type ProjectionMarker = {
  schemaVersion: 1;
  release: ReleaseRef;
  source: "native/codex/plugins/devlyn";
};
```

Sync verifies the release, publishes a regular copy of its native Codex plugin,
and verifies every file/mode plus the marker on retries. Modified/unmarked cache
entries, extra files/directories, links and hardlinks are conflicts. Account-home
aliases resolve physically; cache descendants cannot be links. A temporary
exclusive publication lock prevents simultaneous writers; an interrupted lock is
an explicit conflict requiring inspection. No persistent registration or owner
config is written. The marker plus `DEVLYN_HARNESS_ROOT` resolve execution back
to the verified release, never to a cache-local queue implementation.

## Qualification and reasons

Capability floors live beside CLI-1's single engine list in `bin/engines.js`.
Floors are the examined versions, not historical introduction claims. Any newer
release, a new major included (a newer Cursor build), is taken as compatible: a
version number is not evidence that a channel broke. A version below the floor is
refused with `engine-version-unsupported` `{minimum}`; a missing or malformed
version with `engine-version-unreadable`. The version a run-folder channel was examined on
(Antigravity, Cursor, below) refuses nothing: between the floor and that version an engine
keeps the plan it had before the channel. Configured means prepared delivery,
not a model obeyed instructions. The executor adapters of Claude, Codex, Grok and Antigravity
are supported. OMP explicitly declares `executor: no`.

Channel reason codes: `principles-task-only`, `principles-session-start-only`, `principles-unavailable`,
`skills-catalog`, `skills-unavailable`, `engine-version-unsupported`, `engine-version-unreadable`,
`name-collision`, `config-unreadable`. New code: **`executor-unqualified`** with
`{engine}`; none of the channel codes describes an unqualified executor.
Existing CLI-1 release/argument/operational error codes remain unchanged.
Within major 4, every context key and value Devlyn app builds 0.5.29 and later send stays accepted and answers only
add keys; `scripts/test-harness-app-contract.py` holds what the app sends and reads for the release check, activation
plans, Codex machine sync, project status, cleanup plans, cleanup apply and queue inspect.

The catalog names the verified release's `config/skills/_shared` absolutely. Claude's single per-run
append file contains existing append text, immutable defaults, and this catalog. OMP/Qwen/Grok merge owner append
text; OpenCode preserves inline keys/instruction entries.
pi gets the same three parts in that order in a per-run file passed by `--append-system-prompt`.
Given append text, omp and pi skip their own `APPEND_SYSTEM.md`, so when the caller supplies no
append text (an empty string is text) the planner reads the file the engine would: for omp the
working directory's `.omp/APPEND_SYSTEM.md`, then `~/.omp/agent/APPEND_SYSTEM.md`, as `devlyn run`
does; for pi the agent dir's (`PI_CODING_AGENT_DIR`, else `~/.pi/agent`, where `~` is
`USERPROFILE` on Windows and `HOME` elsewhere), or the project's `.pi/APPEND_SYSTEM.md` when pi's saved
trust (`trust.json`) trusts the project. pi asks the extensions it loads before trust first, so a saved
decision counts only while none can exist: nothing in the agent dir's `extensions` folder and no
extensions or packages named in its readable user settings. With a project file and no decision that
counts, or an unreadable trust record or owner file, the flag is left off so the engine's own lookup
stays intact, and principles are partial. The planner never writes trust. The plan is the same for
every launch mode: pi rebuilds the prompt from each launch's arguments, resumed sessions included.
pi loads both skills by `--skill` (`/skill:devlyn-ideate`). It names a skill by its frontmatter `name`,
else its folder, wherever it sits below a root it discovers (its agent dir's `skills`,
`~/.agents/skills` with `HOME` first on every platform, `<cwd>/.pi/skills`, `.agents/skills` up to the
Git root). A devlyn name found that way on any `.md` file there (the planner reads no ignore files), a
name that is not one simple line, any skill or package named in pi's settings, or a root that cannot be
inspected keeps the catalog.
OpenCode merges known effective `skillsPaths` into inline `skills.paths`; absent/null keeps catalog fallback.
Copilot appends a per-run apply-to-all instructions directory via `COPILOT_CUSTOM_INSTRUCTIONS_DIRS`.
Kimi uses `--skills-dir` with project roots before user roots and release skills last; owner agents and resumed profiles remain unchanged.
Cursor builds before 2026.11.05, Antigravity below 1.5.4, both on Windows, and Antigravity with an unsafe
run directory (above) get the principles and the catalog only in a first task, ahead of its text (principles
partial with `principles-task-only`, skills through the catalog). Without one nothing is delivered: on Windows,
whatever the version, both channels are unavailable (`platform-unexamined`); elsewhere, below the version its
channel was examined on, both report `engine-version-unsupported` with that version as `{minimum}`, since
updating the engine is all it takes, and with an unsafe run directory both are unavailable (`run-dir-unsafe`).
From 2026.11.05-86047df, the build this was examined on, Cursor gets a per-run plugin folder, `cursor/`, by
`--plugin-dir` in every launch mode, where the run directory is safe (above, the `.git` rule aside) and
`/bin/cat` exists. Its `hooks/hooks.json` holds one `sessionStart` command hook,
`/bin/cat '<resolved runDir>/cursor/context.json'` (quoted for the shell, so neither `PATH` nor the working
folder is used), which Cursor runs when a session is created; it puts the printed `additional_context` (the
defaults and the catalog, every non-ASCII character escaped) before the model as instructions and keeps it
with the conversation. A text of 10,200 characters was delivered whole. A first task is left untouched. A
resumed chat runs no hook and keeps what its first launch had (measured), so there principles are partial
(`principles-session-start-only`); a fork is treated the same way, because what it gets is not established.
Otherwise Cursor gets the principles as an older build does (`run-dir-unsafe`, or `platform-unexamined`
without `/bin/cat`). Skills come natively from
`--plugin-dir <release>/config` (`/devlyn-ideate`) whatever the run directory; a devlyn name in a folder Cursor
reads (`.cursor`, `.agents`, `.claude`, `.codex` or `.grok` `skills` from the working directory up to its Git
root and in the home folder, and `~/.cursor/skills-cursor`) keeps the catalog. Cursor also finds skills in
folders nested below the working directory, which the planner does not search: a full tree scan on every
launch is not worth it.
Antigravity reads `AGENTS.md` and `.agents/skills` in every workspace folder, a folder added by `--add-dir`
included. From 1.5.4, the version this was examined on (in print mode and in the interactive screen), it gets
a per-run folder, `antigravity/`, that way in every launch mode where the run directory is safe: a
conversation keeps its added folders and reads them from disk again on every launch, so a caller hands a
resumed conversation the same `runDir` (with another, both folders apply while the old one exists); a folder
removed later only stops applying. A resumed conversation reads whatever folder it remembers, so the caller
removes the folder when the session is over. Its `AGENTS.md` holds the defaults and the catalog, with
no frontmatter; over 24,000 bytes, where Antigravity truncates a rule file, it is not planned and principles
are unavailable (`too-large`). Each skill gets `.agents/skills/<name>/SKILL.md`: the release skill's own `name` and
`description` lines, then the release `SKILL.md` to follow with its folder as the skill's folder
(`/devlyn-ideate`); a header that is not one complete line each fails the plan. A first task is left
untouched. A devlyn name in a root Antigravity reads (`~/.gemini/antigravity-cli/skills`, `~/.gemini/skills`,
`~/.gemini/config/skills`, and `.agents`, `.agent`, `_agents` or `_agent` `skills` from the working
directory up to its Git root, or in the working directory alone outside a repository, whether or not the
project is trusted yet) keeps the catalog.

Tests: `python3 scripts/test-harness-activation.py --codex-probe` packs/extracts
and tests the actual release. Set `TMPDIR` to the supplied scratch directory, a private one: under a folder
neither yours nor root's, or one others can write, the run-folder tests skip.
The optional native probe uses only `codex debug prompt-input` under isolated
HOME/CODEX_HOME. Windows path/TOML/argv fixtures also run on macOS; those results
do not establish native Windows runtime qualification.

The app sets `DEVLYN_NODE` to the absolute executable path of the Node runtime it
selected, both for CLI calls and in every harness session's environment. Python
release verification runs devlyn-cli on that runtime; project and engine commands
keep the session's own Node lookup. An unset variable uses the normal Node lookup;
an empty, relative, missing, non-file or non-executable override fails explicitly
instead of falling back to PATH.

# Grok adapter

Engine `grok`, the Grok CLI.

## Invocation

A Grok executor starts in the task worktree, its current directory, as
`python3 "$DEVLYN_SHARED_DIR/unattended-tools.py" grok -p "<prompt>" --always-approve --no-memory`,
plus `-m <model>` and `--reasoning-effort <effort>` when the pin names them; `<prompt>` is one literal argument right after `-p`. Never start `grok` itself to implement. Its prompt says it was started to implement and gives the builder brief of `_shared/review-loop.md` (a drain's packet is its brief): such a run is the executor and never hands the implementation on.

That one door, the same for a direct implementation, a drain, a goal's part and a review, applies the policy and then becomes Grok. The servers of Claude's and Cursor's settings, of the account and of a plugin without hooks (also one installed for Claude; an empty one of its name takes its place with `--plugin-dir`) are not started, because a second one can take the place of the one a live session uses. A plugin that has hooks stays as the user trusted it, so its server starts and its tools are refused (`--deny`), as are those of a server `~/.devlyn/unattended-tools.json` denies under `grok`; the other servers of the user's own Grok settings stay. Grok has no browser or desktop tools of its own. The user's own hooks, rules and settings files are unchanged and apply. `--plugin-dir` and `--agent` are refused, and so is a `grok` given to `env` or an interpreter.

**Availability probe**: `command -v grok >/dev/null 2>&1`; record `grok --version` as evidence. It is necessary, not sufficient: a run needs the network and a signed-in Grok.

## Review

A fresh read-only run in the checkout that holds the change (a headless session works only in its current directory), given the review prompt of `_shared/review-loop.md`, never the working conversation:
`python3 "$DEVLYN_SHARED_DIR/unattended-tools.py" grok -p "<prompt>" --tools "read_file,grep,list_dir" --disallowed-tools "Agent,run_terminal_cmd,search_replace,web_search,web_fetch"`,
plus `-m <model>` and `--reasoning-effort <effort>` when pinned; a long prompt goes as `--prompt-file <file>` in place of `-p "<prompt>"`. `<prompt>` is passed as one literal argument: the shell must not evaluate anything in it. The user's own configuration (hooks, his own Grok servers) still applies.

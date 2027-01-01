# Antigravity adapter

command: agy

Engine `antigravity`, the Antigravity CLI (`agy`), which runs Google's Gemini models. The Gemini CLI (`gemini`) is another program and no engine here.

## Invocation

An Antigravity executor starts in the task worktree, its current directory, as
`python3 "$DEVLYN_SHARED_DIR/unattended-tools.py" agy -p "<prompt>" --dangerously-skip-permissions --add-dir "<common git dir>"`,
where `<common git dir>` is `git rev-parse --path-format=absolute --git-common-dir`: a linked task worktree commits there; plus `--model <model>` and `--effort <effort>` when the pin names them. `<prompt>` is one literal argument. Never start `agy` itself to implement. Its prompt says it was started to implement and gives the builder brief of `_shared/review-loop.md` (a drain's packet is its brief): such a run is the executor and never hands the implementation on.

That one door, the same for a direct implementation, a drain and a goal's part, applies the policy and then becomes Antigravity: `--no-server`, so that the work ends with the run, and `--settings` with the rules `mcp(*)`, `execute_url(*)` and `download_url(*)` denied beside the user's own rules, which holds also under `--dangerously-skip-permissions`. None of Antigravity's settings leaves a server out of one run, so every connected server starts and all their tools are refused, the user's own servers included; the browser is refused too. The rules in force are read back with `agy -p /permissions`, which asks no model; a missing one, or an unreadable answer, refuses the launch. Settings files are unchanged. `--settings`, `--server`, `--remote-agent` and `--remote-control` are refused, and so is an `agy` given to `env` or an interpreter.

**Availability probe**: `command -v agy >/dev/null 2>&1`; record `agy --version` as evidence. It is necessary, not sufficient: a run needs the network and a signed-in Antigravity.

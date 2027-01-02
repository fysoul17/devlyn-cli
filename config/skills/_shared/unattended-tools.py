#!/usr/bin/env python3
"""Launch-only tool restrictions for the engines a drain or a goal starts unattended, and for delegated Codex."""
from __future__ import annotations

import contextlib
import itertools
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile


PLATFORM = runpy.run_path(str(Path(__file__).with_name("platform-support.py")))
LOADS = runpy.run_path(str(Path(__file__).with_name("expected-contract.py")))["loads_strict_json"]
CODEX_FEATURES = ("apps", "plugins", "remote_plugin", "computer_use", "browser_use",
                  "browser_use_external", "in_app_browser")


# Antigravity's own rules for a server's tool and for opening or saving a page in its browser. A denied one stays denied
# under --dangerously-skip-permissions. None of its settings leaves a server out of one run, so all their tools are refused.
ANTIGRAVITY_DENIED = ("mcp(*)", "execute_url(*)", "download_url(*)")
# How the door ends when the engine was never started, apart from any end of the engine itself.
UNSTARTED = 125


class PolicyError(ValueError):
    pass


def deny_names(engine):
    path = Path.home() / ".devlyn/unattended-tools.json"
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeError) as exc:
        raise PolicyError(f"unattended tools: cannot read {path}: {exc}") from exc
    try:
        value = LOADS(raw)
        if not isinstance(value, dict) or set(value) - {"codex", "claude", "grok", "antigravity"}:
            raise ValueError("expected an object with codex/claude/grok/antigravity server-name arrays")
        for names in value.values():
            if not isinstance(names, list) or any(not isinstance(n, str) or not n.strip() for n in names):
                raise ValueError("each must be an array of nonempty server names")
        return value.get(engine, [])
    except ValueError as exc:
        raise PolicyError(f"unattended tools: invalid {path}: {exc}") from exc


def probe(command, cwd, label, env=None):
    try:
        result = subprocess.run(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, encoding="utf-8", timeout=30)
    except (OSError, UnicodeError, subprocess.TimeoutExpired) as exc:
        raise PolicyError(f"unattended tools: {label} failed: {exc}") from exc
    if result.returncode:
        raise PolicyError(f"unattended tools: {label} exited {result.returncode}: {result.stderr.strip()}")
    return result.stdout


def listed(command, cwd, label, key, env=None):
    raw = probe(command, cwd, label, env)
    try:
        value = LOADS(raw)
        if not isinstance(value, list) or any(
            not isinstance(item, dict) or not isinstance(item.get(key), str) or not item[key].strip()
            or not isinstance(item.get("enabled"), bool) for item in value
        ):
            raise ValueError(f"expected an array of objects with {key} and boolean enabled")
        return value
    except ValueError as exc:
        raise PolicyError(f"unattended tools: malformed {label} output: {exc}") from exc


def codex_launch(binary, argv):
    denied = {"node_repl", "computer-use", *deny_names("codex")}
    resolved = shutil.which(binary)
    if resolved is None:
        raise PolicyError(f"unattended tools: Codex executable unavailable: {binary}")
    native = PLATFORM["native_argv"]([str(Path(resolved).absolute())])
    cwd, config, profile = Path.cwd(), [], []
    # Only configuration inputs belong in discovery; prompt/model/output arguments do not.
    values = {"-c", "--config", "-p", "--profile", "--enable", "--disable", "-C", "--cd",
              "-m", "--model", "-s", "--sandbox", "-o", "--output-last-message", "--output-schema",
              "--color", "--add-dir", "-i", "--image", "--local-provider", "--thread-source",
              "--cyber-access-program"}
    index = 0
    while index < len(argv) and argv[index] != "--":
        token = argv[index]
        if token[:2] in {"-c", "-C", "-p"} and len(token) > 2:
            key, equal, value = token[:2], "=", token[2:]
            if value.startswith("="):
                value = value[1:]
        else:
            key, equal, value = token.partition("=")
        if key in values:
            if not equal:
                index += 1
                if index == len(argv):
                    raise PolicyError(f"unattended tools: {key} requires a value")
                value = argv[index]
            if key in {"-C", "--cd"}:
                cwd = Path(value).absolute()
            elif key in {"-p", "--profile"}:
                profile.extend([key, value])
            elif key in {"-c", "--config", "--enable", "--disable"}:
                config.extend([key, value])
        elif token in {"--ignore-user-config", "--strict-config"}:
            config.append(token)
        index += 1
    shutdown = [part for feature in CODEX_FEATURES for part in ("--disable", feature)]
    try:
        # Codex 0.164 accepts profiles on mcp, but not on features list.
        raw = probe([*native, "features", "list", *shutdown, *config], cwd, "Codex feature preflight")
        states = {}
        for row in raw.splitlines():
            fields = row.split()
            if fields and fields[0] in CODEX_FEATURES:
                if len(fields) < 3 or fields[-1] not in {"true", "false"} or fields[0] in states:
                    raise PolicyError(f"unattended tools: malformed Codex feature row: {row}")
                states[fields[0]] = fields[-1]
        unsafe = [name for name in CODEX_FEATURES if states.get(name) != "false"]
        if unsafe:
            raise PolicyError(f"unattended tools: Codex features not disabled: {', '.join(unsafe)}")
    except PolicyError as exc:
        version = probe([*native, "--version"], cwd, "Codex version").strip()
        raise PolicyError(f"{exc} (Codex version: {version})") from exc
    command = [*native, *profile, "mcp", "list", "--json"]
    servers = listed([*command, *shutdown, *config], cwd, "Codex mcp list --json", "name")
    targeted = {s["name"] for s in servers} & denied
    overrides = []
    for name in sorted(targeted):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise PolicyError(f"unattended tools: cannot safely override Codex server: {name!r}")
        overrides.extend(["-c", f"mcp_servers.{name}.enabled=false"])
    # Match launch order: caller overrides come after the policy. Refuse a conflict.
    verification = listed([*command, *shutdown, *overrides, *config], cwd,
                          "Codex mcp list --json verification", "name")
    disabled = {s["name"] for s in verification if not s["enabled"]}
    unsafe = (targeted - disabled) | {s["name"] for s in verification if s["enabled"] and s["name"] in denied}
    if unsafe:
        raise PolicyError(f"unattended tools: Codex MCP overrides did not disable: {', '.join(sorted(unsafe))}")
    return [*shutdown, *overrides, *argv]


def claude_namespace(name):
    # Claude Code's MCP tool-name normalization preserves ASCII letters, digits, '_' and '-'.
    normalized = re.sub(r"[^a-zA-Z0-9_-]", "_", name)
    if name.startswith("claude.ai "):
        normalized = re.sub(r"_+", "_", normalized).strip("_")
    return normalized


@contextlib.contextmanager
def claude_launch(argv, cwd, base=None):
    denied = deny_names("claude")
    native = PLATFORM["native_argv"]([argv[0]], cwd=cwd)
    # Refuse configuration inputs we cannot verify. Do not consume or rewrite prompt values.
    for index, token in enumerate(argv[1:], 1):
        key, equal, value = token.partition("=")
        if key in {"--settings", "--setting-sources", "--plugin-dir", "--plugin-url", "--chrome"}:
            raise PolicyError(f"unattended tools: Claude {key} is not supported for drain executors")
        if key != "--add-dir":
            continue
        directories = [value] if equal else []
        for directory in argv[index + 1:]:
            if directory.startswith("-"):
                break
            directories.append(directory)
        if not directories:
            raise PolicyError("unattended tools: Claude --add-dir requires a directory")
        for directory in directories:
            for filename in ("settings.json", "settings.local.json"):
                path = Path(cwd) / Path(directory).expanduser() / ".claude" / filename
                try:
                    raw = path.read_text(encoding="utf-8")
                except FileNotFoundError:
                    continue
                except (OSError, UnicodeError) as exc:
                    raise PolicyError(f"unattended tools: cannot read Claude --add-dir settings {path}: {exc}") from exc
                try:
                    settings = LOADS(raw)
                    if not isinstance(settings, dict):
                        raise ValueError("expected a settings object")
                    if "enabledPlugins" in settings:
                        raise ValueError("enabledPlugins cannot be verified for --add-dir")
                except ValueError as exc:
                    raise PolicyError(f"unattended tools: Claude --add-dir settings {path}: {exc}") from exc
    env = {**(base or os.environ), "ENABLE_CLAUDEAI_MCP_SERVERS": "false"}
    plugins = listed([*native, "--no-chrome", "plugin", "list", "--json"], cwd, "Claude plugin list --json", "id", env)
    targeted = {p["id"] for p in plugins if p["enabled"]}
    # Claude 2.1.314 recognizes disableClaudeAiConnectors; also override settings.env.
    settings = {"syncClaudeAiPlugins": False, "disableClaudeAiConnectors": True,
                "env": {"ENABLE_CLAUDEAI_MCP_SERVERS": "false"},
                "enabledPlugins": dict.fromkeys(sorted(targeted), False)}
    with tempfile.TemporaryDirectory(prefix="devlyn-unattended-") as temporary:
        path = Path(temporary) / "settings.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(settings, stream, ensure_ascii=False)
        options = ["--settings", str(path)]
        if denied:
            options.append("--disallowedTools=" + ",".join("mcp__" + claude_namespace(n) for n in denied))
        options.append("--no-chrome")
        verification = listed([*native, *options, "plugin", "list", "--json"], cwd,
                              "Claude plugin list --json verification", "id", env)
        enabled = sorted({p["id"] for p in verification if p["enabled"]})
        if enabled:
            raise PolicyError(f"unattended tools: Claude plugin overrides did not disable: {', '.join(enabled)}; check managed settings")
        yield [argv[0], *options, *argv[1:]], env


def refuse_tokens(argv, tokens, engine):
    """What a caller may not set, because the policy sets it or could not verify it."""
    for token in argv[1:]:
        if token.partition("=")[0] in tokens:
            raise PolicyError(f"unattended tools: {engine} {token.partition('=')[0]} is not supported for unattended executors")


def empty_plugin(name):
    """A plugin of this name with nothing in it, the same folder for every run: a run it was given to goes on reading it."""
    manifest = Path.home() / ".devlyn/cache/empty-plugins" / name / ".claude-plugin/plugin.json"
    if not manifest.exists():
        manifest.parent.mkdir(parents=True, exist_ok=True)
        fd, draft = tempfile.mkstemp(dir=manifest.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"name": name, "version": "0.0.0"}, stream)
        os.replace(draft, manifest)
    return manifest.parents[1]


@contextlib.contextmanager
def grok_launch(argv, cwd, base=None):
    """What Claude's and Cursor's settings and the account connect is not started, and a server the owner denies has no tool; the
    servers of his own Grok settings stay. One started a second time can take the place of the one a live session uses (Telegram's
    does). No switch for one run leaves a plugin's server out, but of two plugins with one name the one given for the run wins, so
    one with servers is replaced by an empty one. Not one that also has hooks, which may forbid something: it stays as the owner
    trusted it, its server starts and has no tool. A plugin that is off or not trusted loads nothing."""
    refuse_tokens(argv, {"--plugin-dir", "--agent"}, "Grok")
    denied = deny_names("grok")
    env = {**(base or os.environ), **dict.fromkeys(
        ("GROK_CLAUDE_MCPS_ENABLED", "GROK_CURSOR_MCPS_ENABLED", "GROK_MANAGED_MCPS_ENABLED"), "false")}
    native = PLATFORM["native_argv"]([argv[0]], cwd=cwd)
    raw = probe([*native, "inspect", "--json"], cwd, "Grok inspect --json", env)
    try:
        found = LOADS(raw)
        plugins = [plugin for plugin in found["plugins"] if False not in (plugin["enabled"], plugin["trusted"]) and plugin["provides"]["mcpServers"]]
        emptied = [plugin["name"] for plugin in plugins if not plugin["provides"]["hooks"]]
        kept = [plugin["path"] for plugin in plugins if plugin["provides"]["hooks"]]
        # Grok names a tool after its server, never after the plugin.
        denied += [server["name"] for server in found["mcpServers"] if server["source"]["type"] == "plugin" and server["source"]["path"] in kept]
        taken = [server["name"] for server in found["mcpServers"] if server.get("vendor") and server.get("compatibilityStatus") != "disabled"]
        unsafe = [name for name in [*denied, *emptied] if not re.fullmatch(r"[A-Za-z0-9_-]+", name)]
    except (ValueError, LookupError, TypeError) as exc:
        raise PolicyError(f"unattended tools: malformed Grok inspect --json output: {exc}") from exc
    if taken:
        raise PolicyError(f"unattended tools: Grok still starts servers of other programs: {', '.join(taken)}")
    if unsafe:
        raise PolicyError(f"unattended tools: cannot safely leave out of a Grok run: {unsafe[0]!r}")
    yield [argv[0], *(part for name in denied for part in ("--deny", f"MCPTool({name}__*)")),
           *(part for name in emptied for part in ("--plugin-dir", str(empty_plugin(name)))), *argv[1:]], env


@contextlib.contextmanager
def antigravity_launch(argv, cwd, base=None):
    """Rules refuse every connected server's tools and the browser, beside the user's own rules, and the run keeps its work in its own
    process: a shared server would go on with it after its end."""
    refuse_tokens(argv, {"--settings", "--server", "--remote-agent", "--remote-control"}, "Antigravity")
    env, path = {**(base or os.environ)}, Path.home() / ".gemini/antigravity-cli/settings.json"
    try:
        rules = dict(LOADS(path.read_text(encoding="utf-8")).get("permissions") or {}) if path.exists() else {}
        rules["deny"] = [*(rules.get("deny") or []), *ANTIGRAVITY_DENIED]
    except (OSError, UnicodeError, ValueError, AttributeError, TypeError) as exc:
        raise PolicyError(f"unattended tools: cannot read the permissions in {path}: {exc}") from exc
    options = ["--no-server", "--settings", json.dumps({"permissions": rules}, ensure_ascii=False)]
    native = PLATFORM["native_argv"]([argv[0]], cwd=cwd)
    # Answered by the program itself, without a model.
    raw = probe([*native, *options, "-p", "/permissions", "--output-format", "json"], cwd, "Antigravity /permissions", env)
    try:
        scopes = LOADS(raw)["command"]["data"]["permissions"]
        lost = [rule for kind in ("deny", "ask") for rule in rules.get(kind) or []
                if not any(rule in (scope.get(kind) or []) for scope in scopes)]
    except (ValueError, LookupError, TypeError, AttributeError) as exc:
        raise PolicyError(f"unattended tools: malformed Antigravity /permissions output: {exc}") from exc
    if lost:
        raise PolicyError(f"unattended tools: Antigravity does not hold these rules: {', '.join(lost)}")
    yield [argv[0], *options, *argv[1:]], env


# By the program that is started. Codex's wrapper applies its policy itself.
LAUNCHES = {"claude": claude_launch, "grok": grok_launch, "agy": antigravity_launch}


def program(path):
    """The guarded engine program a path names, else None."""
    name = plain(path)
    return name if name in LAUNCHES else None


def plain(path):
    return re.sub(r"\.(exe|cmd|bat)$", "", re.split(r"[\\/]", path)[-1].lower())


def wrapped(argv):
    """The guarded program that is the first word given to an interpreter, or to `env` after the variables it sets, else None.
    Nothing behind an option is looked at: it may be a value."""
    first, rest = plain(argv[0]), argv[1:]
    if first == "env":
        rest = [*itertools.dropwhile(lambda word: "=" in word, rest)]
    elif not re.fullmatch(r"node|bun|bash|sh|zsh|python[0-9.]*", first):
        return None
    return program(rest[0]) if rest and not rest[0].startswith("-") else None


def launch(argv, cwd, base=None):
    """The command and the environment an unattended run starts with, as a context that lasts as long as the run."""
    known = program(argv[0])
    return LAUNCHES[known](argv, cwd, base) if known else contextlib.nullcontext((argv, base))


def main(argv):
    """The one door for an unattended Grok or Antigravity, as their adapters say: the policy, then the engine in place of this
    process. Whoever waits for it or ends it has the engine itself, and none goes on behind a door that died."""
    if not argv or program(argv[0]) not in {"grok", "agy"}:
        print("usage: unattended-tools.py grok|agy [arguments...]", file=sys.stderr)
        return 2
    try:
        with launch(argv, Path.cwd()) as (command, env):
            command = PLATFORM["native_argv"](command)
            if os.name == "nt":  # No process becomes another there; the job ends the engine with this one.
                return PLATFORM["run_process"](command, subprocess.DEVNULL, 0, env=env)
            os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
            for name in ("SIGPIPE", "SIGXFSZ"):  # Python ignores them, and so would the engine.
                signal.signal(getattr(signal, name), signal.SIG_DFL)
            os.execvpe(command[0], command, env)
    except (OSError, PolicyError) as exc:
        print(exc, file=sys.stderr)
        return UNSTARTED


if __name__ == "__main__":
    PLATFORM["configure_utf8"]()
    sys.exit(main(sys.argv[1:]))

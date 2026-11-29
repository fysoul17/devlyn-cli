"""Q9's foreground Bash transport and the command forms whose product effects can be proved."""
import ast
import os
from pathlib import Path
import re
import selectors
import shlex
import subprocess
import time


class Undetermined(Exception):
    """The transcript does not identify an exact cut."""


def exit_status(block, detail):
    content = block.get('content', '')
    if isinstance(content, list):
        content = '\n'.join(part['text'] for part in content if part.get('type') == 'text')
    if isinstance(detail, dict) and any(detail.get(k) for k in
            ('backgroundTaskId', 'backgroundedByUser', 'backgroundedByAssistant', 'interrupted', 'timedOutAfterMs')):
        raise Undetermined('background or interrupted Bash')
    if re.search(r'moved to (?:the )?background', content, re.I):
        raise Undetermined('background Bash')
    match = re.match(r'(?:Error: )?Exit code (\d+)\b', content)
    if match:
        return int(match[1])
    if block.get('is_error') or isinstance(detail, dict) and detail.get('returnCodeInterpretation'):
        raise Undetermined('Bash failure has no recorded exit code')
    return 0


# This is a positive grammar. Recognizing a test runner or seeing no delta in replay cannot
# prove that a program left the original product alone. Keep quoted punctuation inside words.
TOKEN = re.compile(r"""[ \t]+|2>/dev/null|2>&1|>/dev/null|&&|\|\||[;|\n]|'[^'\n]*'|"[^"$`\\\n]*(?:\\[|.][^"$`\\\n]*)*"|[a-zA-Z0-9_./:@%=,+*~-]+""")
SIMPLE = {'ls', 'cat', 'head', 'tail', 'wc', 'grep', 'pwd', 'echo', 'true', 'false'}
PATH = re.compile(r'[\w./-]+\Z', re.ASCII)


def inspection(words):
    cmd, *args = words
    if cmd in SIMPLE:
        return True
    if cmd == 'date':
        return not args
    if cmd == 'git':
        # No aliases, external diff drivers, filters, option-controlled output files or pagers.
        return (args in (['status'], ['status', '--short'], ['diff'], ['diff', '--stat'], ['ls-files'],
                         ['log', '--oneline'], ['log', '--stat', '--oneline'])
                or len(args) == 2 and args[0] == 'show' and re.fullmatch(r'HEAD:[\w./-]+', args[1]))
    if cmd == 'find':
        return len(args) == 3 and PATH.fullmatch(args[0]) and not args[0].startswith('-') and args[1:] == ['-type', 'f']
    if cmd == 'node':
        return args == ['--version'] or (len(args) == 2 and args[0] == '--check' and PATH.fullmatch(args[1])
                                         and not args[1].startswith('-'))
    return False


def inspections(command):
    words, pos = [], 0
    for match in TOKEN.finditer(command + '\n'):
        if match.start() != pos:
            break
        pos = match.end()
        token = match[0]
        if token in ('&&', '||', ';', '|', '\n'):
            if words and not inspection(words):
                return False
            words = []
        elif token not in ('2>/dev/null', '2>&1', '>/dev/null') and not token.isspace():
            # Reject adjacent quoted/unquoted word fragments instead of changing their shell meaning.
            if match.start() and command[match.start()-1:match.start()] not in ' \t\n;|&':
                return False
            words.append(shlex.split(token)[0])
    return pos == len(command) + 1 and not words


def replacement_target(program):
    """Recognize the recorded one-file read/str.replace/write idiom, including multiline literal text."""
    if any('coding' in line and line.lstrip().startswith('#') for line in program.splitlines()[:2]):
        return None  # ast.parse(str) and the interpreter must read the same source encoding
    statements = ast.parse(program).body
    if len(statements) < 4:
        return None
    path, read, *edits, write = statements
    if not (isinstance(path, ast.Assign) and len(path.targets) == 1 and isinstance(path.targets[0], ast.Name)
            and isinstance(path.value, ast.Constant) and isinstance(path.value.value, str)
            and PATH.fullmatch(path.value.value) and isinstance(read, ast.Assign) and len(read.targets) == 1
            and isinstance(read.targets[0], ast.Name)):
        return None
    p, s = path.targets[0].id, read.targets[0].id
    if (len({p, s, 'open'}) != 3 or ast.unparse(read.value) != f'open({p}).read()'
            or ast.unparse(write) != f"open({p}, 'w').write({s})"):
        return None
    for stmt in edits:
        if not (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and ast.unparse(stmt.targets[0]) == s
                and isinstance(stmt.value, ast.Call) and ast.unparse(stmt.value.func) == f'{s}.replace'
                and not stmt.value.keywords and len(stmt.value.args) in (2, 3)
                and all(isinstance(a, ast.Constant) and isinstance(a.value, str) for a in stmt.value.args[:2])
                and all(isinstance(a, ast.Constant) and type(a.value) is int for a in stmt.value.args[2:])):
            return None
    return path.value.value


def checked_command(command):
    """Return the (literal) product write target if any; raise for an unbounded command.

    A leading cd acts in the parent shell even when the following inspection fails.
    Literal writes have one target, no expansions and no command-dependent branch.
    """
    command = command.strip()
    cd = re.fullmatch(r'cd ([\w./-]+)(?:\s*&&\s*(.+))?', command, re.S)
    if cd and (cd[2] is None or inspections(cd[2])):
        return None
    if inspections(command):
        return None
    python = re.fullmatch(r"python3? - <<'([A-Za-z_]\w*)'\n(.*?)\n\1(?:\n(.*))?", command, re.S)
    if python and (not python[3] or inspections(python[3])):
        target = replacement_target(python[2])
        if target:
            return target
    write = re.fullmatch(r"(?:echo|printf) (?:'[^']*'|[\w.-]+)(?: (?:'[^']*'|[\w.-]+))*\s*>{1,2}\s*([\w./-]+)", command)
    if not write:
        write = re.fullmatch(r"cat\s*>{1,2}\s*([\w./-]+)\s*<<'([A-Za-z_]\w*)'\n.*?\n\2", command, re.S)
        if write and '\n' + write[2] + '\n' in command:
            write = None
    if write and command.startswith('printf ') and shlex.split(command)[1] not in ('%s', '%s\\n'):
        raise Undetermined('unsupported printf format')
    if write:
        return write[1]
    raise Undetermined('Bash effects or offline inputs cannot be proved')


class Shell:
    """One Bash per tool parent. Command output never shares the control stream."""
    def __init__(self, argv, work='/cell/work'):
        self.work = self.cwd = work
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

        self.proc.stdin.write(b"""git() {
    local subcommand=$1
    shift
    case "$subcommand" in
        diff|show|log) set -- --no-ext-diff --no-textconv "$@" ;;
    esac
    GIT_OPTIONAL_LOCKS=0 command git -c core.fsmonitor=false "$subcommand" "$@"
}
""")

    def run(self, script, expected, timeout):
        command = (f'builtin source {shlex.quote(str(script))} </dev/null >/dev/null 2>&1\n'
                   'builtin printf "%s\\n" "$?"\nbuiltin pwd -P\n')
        self.proc.stdin.write(command.encode())
        self.proc.stdin.flush()
        reply = b''
        end = time.monotonic() + timeout
        with selectors.DefaultSelector() as ready:
            ready.register(self.proc.stdout, selectors.EVENT_READ)
            while reply.count(b'\n') < 2:
                if not ready.select(max(0, end - time.monotonic())):
                    raise Undetermined('Bash replay timed out')
                chunk = os.read(self.proc.stdout.fileno(), 8192)
                if not chunk:
                    raise Undetermined('Bash ended without a status and working directory')
                reply += chunk
        status, cwd = reply.decode().splitlines()
        self.cwd = cwd
        if not Path(cwd).is_relative_to(self.work):
            raise Undetermined('Bash working directory outside the worktree')
        if int(status) != expected:
            raise Undetermined(f'Bash exit {status} differs from recorded {expected}')

    def close(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        finally:
            self.proc.stdout.close()

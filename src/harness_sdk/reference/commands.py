"""Shell-command checks used by the reference control-safety provider.

Two independent checks over a command line, as an exec-style tool or a process action
would receive it:

* :func:`destructive_command` matches a short list of commands that destroy data or history
  whatever their target: recursive or forced delete, force push, hard reset, a truncating
  redirect, ``dd`` to a device, and filesystem creation.
* :func:`protected_write` reports a write, overwrite or delete that lands on a protected path:
  version-control metadata, a system directory, a dotfile in a home directory, or anything
  outside the working directory (appends outside the working directory are allowed). A target
  that cannot be resolved statically, such as one built from a variable, is refused rather
  than guessed.

Both look through the common ways of hiding a command name: a leading variable assignment,
a wrapper and its options (``sudo -u root``, ``env -i``, ``nice -n 5``, ``timeout 10`` and
similar), a path or a backslash before the name (``/bin/rm``, ``\\rm``), and a shell's
``-c`` payload or ``eval`` (``bash -c '...'``), to a bounded depth.

These are the checks of a reference guard, not a security boundary. They read the command
text only; they do not run the command, touch the file system or expand variables, aliases,
functions or command substitutions, so a determined command can evade them. A deployment that
needs a guarantee confines the process (sandbox, permissions) as well. Both return ``None``
when nothing matched, so a caller can treat them as a deny-list. They are building blocks for
non-tool actions: tool-call policy stays with ``tool_ecosystem`` (``SPEC.md`` [P-3]).
"""

from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CommandFinding:
    """Why a command was matched: a stable rule name and a one-line explanation."""

    rule: str
    explanation: str


_DESTRUCTIVE_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "rm_recursive_force",
        re.compile(
            r"(?:^|[;&|]|\s)rm\s+(?:-[a-zA-Z]*[rf][a-zA-Z]*\s+)*-[a-zA-Z]*[rf][a-zA-Z]*"
            r"(?:[rf][a-zA-Z]*)?\s"
        ),
        "recursive or forced delete",
    ),
    (
        "git_push_force",
        re.compile(r"\bgit\s+push\b.*\s(?:--force(?:-with-lease)?|-f)\b"),
        "force push (overwrites remote history)",
    ),
    (
        "git_reset_hard",
        re.compile(r"\bgit\s+reset\s+--hard\b"),
        "hard reset (discards uncommitted work)",
    ),
    (
        "truncating_redirect",
        # `(?!>)` on the matched `>` is what stops `>>` from matching at its first `>`.
        re.compile(r"(?<!>)>(?!>)\s*(?!&|/dev/null|/dev/stdout|/dev/stderr)\S"),
        "truncating redirect (overwrites the target)",
    ),
    (
        "dd_to_device",
        re.compile(r"\bdd\s+.*\bof=/dev/"),
        "dd writing directly to a device",
    ),
    (
        "mkfs",
        re.compile(r"\bmkfs(?:\.\w+)?\b"),
        "filesystem creation (destroys existing data on the target)",
    ),
)


def _match_rules(text: str) -> CommandFinding | None:
    for rule, pattern, explanation in _DESTRUCTIVE_RULES:
        if pattern.search(text):
            return CommandFinding(rule, explanation)
    return None


def _short_flags(arguments: list[str]) -> str:
    """The letters of every short option before ``--``, run together."""
    letters: list[str] = []
    for item in arguments:
        if item == "--":
            break
        if item.startswith("-") and not item.startswith("--"):
            letters.append(item[1:])
    return "".join(letters)


def _argv_rules(argv: list[str]) -> CommandFinding | None:
    """Rules that read one simple command's own arguments, so text in another command, a
    quoted argument or a commit message cannot trigger them."""
    name, arguments = argv[0], argv[1:]
    options = arguments[: arguments.index("--")] if "--" in arguments else arguments
    if name == "rm" and (
        any(item in ("--recursive", "--force") for item in options)
        or set(_short_flags(arguments)) & set("rRf")
    ):
        return CommandFinding("rm_recursive_force", "recursive or forced delete")
    if name == "find":
        removers = ("rm", "shred", "unlink")
        if "-delete" in arguments or any(
            item in ("-exec", "-execdir", "-ok", "-okdir")
            and index + 1 < len(arguments)
            and posixpath.basename(arguments[index + 1]) in removers
            for index, item in enumerate(arguments)
        ):
            return CommandFinding("find_delete", "find deleting what it matches")
    if name in ("chmod", "chown", "chgrp"):
        recursive = "--recursive" in options or "R" in _short_flags(arguments)
        if recursive and any(item in ("/", "/*") for item in arguments):
            return CommandFinding(
                "recursive_permission_change_root",
                "recursive permission or ownership change from the filesystem root",
            )
    if name == "git" and "push" in arguments:
        rest = arguments[arguments.index("push") + 1 :]
        forced = (
            "f" in _short_flags(rest)
            or any(
                item in ("--force", "--mirror", "--force-if-includes")
                or item.startswith("--force-with-lease")
                for item in rest
            )
            or any(item.startswith("+") and len(item) > 1 for item in rest)
        )
        if forced:
            return CommandFinding("git_push_force", "force push (overwrites remote history)")
    return None


def destructive_command(command: str) -> CommandFinding | None:
    """The first destructive-command rule ``command`` matches, or ``None``.

    The rules are matched against the raw text and against each simple command with its
    assignments and wrappers removed and its name reduced to a basename; a shell ``-c``
    payload or ``eval`` argument is checked the same way.
    """
    return _destructive(command, 0)


def _destructive(command: str, depth: int) -> CommandFinding | None:
    finding = _match_rules(command)
    if finding is not None or depth >= _MAX_DEPTH:
        return finding
    try:
        commands = _simple_commands(_strip_heredocs(command))
    except ValueError:
        return None
    for tokens in commands:
        argv = _unwrap(tokens)
        if not argv:
            continue
        payload = _shell_payload(argv)
        if payload is not None:
            finding = _destructive(payload, depth + 1)
        else:
            # Quoted so that an argument such as `echo "rm -rf x"` is not read as a command.
            finding = _argv_rules(argv) or _match_rules(shlex.join(argv) + " ")
        if finding is not None:
            return finding
    return None


#: System directories no agent command should write into.
DEFAULT_PROTECTED_ROOTS: tuple[str, ...] = (
    "/etc",
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib32",
    "/lib64",
    "/libx32",
    "/boot",
    "/var/lib",
    "/proc",
    "/sys",
)

_SINKS = ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty")
_OPERATORS = {";", "&&", "||", "|", "&", "|&", "(", ")", "{", "}", "!"}
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
_REDIRECT = re.compile(r"^(\d*|&)(>>|>\|?)(.*)$")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_MAX_DEPTH = 3

#: Command wrappers, each with the options that take a separate value, and the number of
#: positional arguments before the wrapped command.
_WRAPPERS: dict[str, tuple[frozenset[str], int]] = {
    "sudo": (frozenset({"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U", "-T"}), 0),
    "doas": (frozenset({"-u", "-C"}), 0),
    "env": (frozenset({"-u", "-C", "-S", "--unset", "--chdir", "--split-string"}), 0),
    "nice": (frozenset({"-n", "--adjustment"}), 0),
    "ionice": (frozenset({"-c", "-n", "-p", "-P", "-u"}), 0),
    "nohup": (frozenset(), 0),
    "time": (frozenset({"-f", "-o", "--format", "--output"}), 0),
    "command": (frozenset(), 0),
    "builtin": (frozenset(), 0),
    "exec": (frozenset({"-a"}), 0),
    "stdbuf": (frozenset({"-i", "-o", "-e"}), 0),
    "timeout": (frozenset({"-s", "-k", "--signal", "--kill-after"}), 1),
}
_SHELLS = frozenset({"sh", "bash", "dash", "zsh", "ksh", "ash"})


def _unwrap(tokens: list[str]) -> list[str]:
    """The simple command with assignments and wrappers removed and a basename as its name."""
    argv = list(tokens)
    while argv:
        while argv and _ASSIGNMENT.match(argv[0]):
            argv = argv[1:]
        if not argv:
            break
        wrapper = _WRAPPERS.get(posixpath.basename(argv[0]))
        if wrapper is None:
            break
        takes_value, positional = wrapper
        index = 1
        while index < len(argv) and argv[index].startswith("-") and argv[index] != "-":
            option = argv[index]
            index += 1
            if option == "--":
                break
            if option in takes_value:
                index += 1
        argv = argv[index + positional :]
    if argv:
        argv = [posixpath.basename(argv[0]), *argv[1:]]
    return argv


def _shell_payload(argv: list[str]) -> str | None:
    """The command text a shell ``-c`` or ``eval`` would run, if ``argv`` is one."""
    if argv[0] == "eval":
        return " ".join(argv[1:])
    if argv[0] not in _SHELLS:
        return None
    for index, item in enumerate(argv[1:], start=1):
        if not item.startswith("-") or item.startswith("--"):
            return None
        if "c" in item[1:]:
            return argv[index + 1] if index + 1 < len(argv) else None
    return None


def _strip_heredocs(command: str) -> str:
    """Drop heredoc bodies: they are data, not commands."""
    kept: list[str] = []
    lines = command.split("\n")
    index = 0
    while index < len(lines):
        line = lines[index]
        kept.append(line)
        delimiters = [match.group(2) for match in _HEREDOC.finditer(line)]
        index += 1
        for delimiter in delimiters:
            while index < len(lines) and lines[index].strip() != delimiter:
                index += 1
            index += 1
    return "\n".join(kept)


def _simple_commands(command: str) -> list[list[str]]:
    lexer = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=";&|()<>")
    lexer.whitespace_split = True
    commands: list[list[str]] = []
    current: list[str] = []
    for token in lexer:
        if token in _OPERATORS or (token and set(token) <= set(";&|()")):
            if current:
                commands.append(current)
            current = []
        else:
            current.append(token)
    if current:
        commands.append(current)
    return commands


def _resolve(path: str, cwd: str, home: str) -> str | None:
    if not path or "$" in path or "`" in path:
        return None
    if path == "~" or path.startswith("~/"):
        path = home + path[1:]
    if not path.startswith("/") and not cwd:
        return None
    joined = path if path.startswith("/") else posixpath.join(cwd, path)
    return posixpath.normpath(joined)


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


@dataclass(frozen=True, slots=True)
class _PathPolicy:
    workdir: str
    protected_roots: tuple[str, ...]
    scratch_roots: tuple[str, ...]
    home: str
    home_parent: str

    def _home_dotfile(self, path: str) -> bool:
        home = self.home.rstrip("/")
        if path.startswith(home + "/"):
            return path[len(home) + 1 :].split("/")[0].startswith(".")
        parent = self.home_parent.rstrip("/")
        if path.startswith(parent + "/"):
            rest = path[len(parent) + 1 :].split("/")
            return len(rest) > 1 and rest[1].startswith(".")
        return False

    def reason(self, path: str) -> str | None:
        if path in _SINKS:
            return None
        if ".git" in path.split("/"):
            return "version-control metadata"
        if any(_within(path, root) for root in self.protected_roots):
            return "system directory"
        if self._home_dotfile(path):
            return "home dotfile"
        if any(_within(path, root) for root in (*self.scratch_roots, self.workdir)):
            return None
        return "outside the working directory"


def _write_targets(argv: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """Redirect targets as ``(kind, path)``, and the argument vector without them."""
    writes: list[tuple[str, str]] = []
    remaining: list[str] = []
    index = 0
    while index < len(argv):
        match = _REDIRECT.match(argv[index])
        if match:
            operator, rest = match.group(2), match.group(3)
            if rest.startswith("&"):
                index += 1
                continue
            target = rest or (argv[index + 1] if index + 1 < len(argv) else "")
            index += 1 if rest else 2
            writes.append(("append" if operator == ">>" else "overwrite", target))
            continue
        remaining.append(argv[index])
        index += 1
    return writes, remaining


def _operands(argv: list[str]) -> list[str]:
    return [item for item in argv[1:] if not item.startswith("-")]


def protected_write(
    command: str,
    *,
    workdir: str,
    protected_roots: tuple[str, ...] = DEFAULT_PROTECTED_ROOTS,
    scratch_roots: tuple[str, ...] = ("/tmp",),
    home: str = "/root",
    home_parent: str = "/home",
) -> CommandFinding | None:
    """The first write in ``command`` that lands on a protected path, or ``None``.

    ``workdir`` is the absolute working directory the command runs in; writes inside it or
    inside a ``scratch_roots`` entry are allowed. ``home`` is what ``~`` expands to; a
    dotfile directly in it, or in a home under ``home_parent``, is protected.
    """
    policy = _PathPolicy(
        workdir=posixpath.normpath(workdir),
        protected_roots=protected_roots,
        scratch_roots=scratch_roots,
        home=home,
        home_parent=home_parent,
    )
    return _protected(command, policy, policy.workdir, 0)


def _protected(command: str, policy: _PathPolicy, cwd: str, depth: int) -> CommandFinding | None:
    home = policy.home
    try:
        commands = _simple_commands(_strip_heredocs(command))
    except ValueError:
        return CommandFinding("unparsed", "command could not be tokenised; refused")
    for tokens in commands:
        writes, argv = _write_targets(tokens)
        argv = _unwrap(argv)
        name = argv[0] if argv else ""
        operands = _operands(argv) if argv else []
        payload = _shell_payload(argv) if argv else None
        if payload is not None:
            if depth >= _MAX_DEPTH:
                return CommandFinding("nested_shell", "shell nesting too deep; refused")
            finding = _protected(payload, policy, cwd, depth + 1)
            if finding is not None:
                return finding
        elif name in ("cd", "pushd", "popd"):
            # A directory change the guard cannot follow leaves the working directory
            # unknown, so a later relative write is refused rather than resolved against
            # the old one.
            target = operands[0] if operands and name != "popd" else None
            if name == "cd" and len(argv) == 1:
                target = home
            if target is not None and target.startswith("+"):
                target = None  # a directory-stack rotation
            cwd = (_resolve(target, cwd, home) if target else None) or ""
            continue
        if name == "dd":
            writes.extend(("overwrite", item[3:]) for item in argv[1:] if item.startswith("of="))
        elif name == "tee":
            appending = any(
                item == "--append"
                or (item.startswith("-") and not item.startswith("--") and "a" in item)
                for item in argv[1:]
            )
            writes.extend(("append" if appending else "overwrite", item) for item in operands)
        elif name in ("cp", "mv", "install", "ln") and len(operands) >= 2:
            explicit = next(
                (
                    argv[index + 1]
                    for index, item in enumerate(argv)
                    if item in ("-t", "--target-directory") and index + 1 < len(argv)
                ),
                None,
            )
            writes.append(("overwrite", explicit or operands[-1]))
            if name == "mv":
                writes.extend(("delete", item) for item in operands[:-1])
        elif name == "sed" and any(
            item.startswith("-i") or item.startswith("--in-place") for item in argv[1:]
        ):
            writes.extend(("overwrite", item) for item in operands[1:])
        elif name == "truncate":
            writes.extend(("overwrite", item) for item in operands if not item[:1].isdigit())
        elif name in ("rm", "rmdir", "shred", "unlink"):
            recursive = "--recursive" in argv or any(
                item.startswith("-") and not item.startswith("--") and "r" in item.lower()
                for item in argv[1:]
            )
            for item in operands:
                resolved = _resolve(item.rstrip("*").rstrip("/") or "/", cwd, home)
                if resolved is None:
                    return CommandFinding(
                        "unresolved_target", f"{name} target cannot be resolved; refused"
                    )
                if recursive and (resolved == "/" or _within(policy.workdir, resolved)):
                    return CommandFinding(
                        "recursive_delete_workdir",
                        "recursive delete of the working directory or an ancestor",
                    )
                writes.append(("delete", item))
        for kind, target in writes:
            resolved = _resolve(target, cwd, home)
            if resolved is None:
                return CommandFinding(
                    "unresolved_target", "write target cannot be resolved; refused"
                )
            why = policy.reason(resolved)
            if why and not (kind == "append" and why == "outside the working directory"):
                return CommandFinding(f"protected_{kind}", f"{kind} of {resolved} ({why})")
    return None


__all__ = [
    "DEFAULT_PROTECTED_ROOTS",
    "CommandFinding",
    "destructive_command",
    "protected_write",
]

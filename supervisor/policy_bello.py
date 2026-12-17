"""Bello's fixed rule for escalated requests from the agents it supervises.

An agent working inside Bello may not run Bello itself, and Bello's own plugin
and skill files in the user's Codex or Claude configuration are not part of any
task. ``fixed_bello_denial`` checks an approval request for either before every
other approval check and any model call. It only reads: it splits the shell
text, resolves paths and lists the configuration's plugin and skill folders.
Paths inside the run's workspace never match (the project may be Bello itself).
Text from a Windows shell is read as PowerShell or cmd: their quoting, escapes,
variables (%USERPROFILE%, $env:USERPROFILE) and wrappers, and listings and walks
that enter dot-folders. A request the check cannot finish (an internal error, or
more than a second of work) is judged by its spelling alone; otherwise the
ordinary approval path decides.
"""
from __future__ import annotations

import ast
import base64
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re
import shlex
import sys
import time
from typing import Iterable

from supervisor.policy_parsing import _executable_basename
from supervisor.runtime.bello_plugin import BELLO_PLUGIN_NAME, _directories, _names_bello, find_bello_plugin


BELLO_RUN_DENIAL = (
    "Bello denied this command by a fixed rule that applies regardless of approval: agents working "
    "inside Bello may not run Bello itself (bello, python -m supervisor, or a launcher such as uvx "
    "or pipx). Continue the task without it."
)
BELLO_PLUGIN_DENIAL = (
    "Bello denied this action by a fixed rule that applies regardless of approval: Bello's own plugin "
    "and skill files in the user's Codex or Claude configuration are off-limits to agents working "
    "inside Bello. They are not part of the task; continue without them."
)

_MAX_DEPTH = 6  # nested shell payloads, substitutions and inline programs
_MAX_TEXT = 100_000
_MAX_COMMANDS = 500
_MAX_PATHS = 2_000
_MAX_SECONDS = 1.0  # beyond this, the spelling alone is judged
_SHELL_KINDS = {"posix", "powershell", "cmd"}
_CASELESS = sys.platform in {"darwin", "win32"}

_BELLO_COMMANDS = {"bello", "supervisor"}
_PYTHON = re.compile(r"(?:python|pythonw|pypy)(?:\d+(?:\.\d+)*)?[tdm]?(?:-dbg)?|pyw?")
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "yash", "fish", "tcsh", "csh", "posh"}
_RESERVED = {"!", "{", "}", "if", "then", "else", "elif", "fi", "do", "done", "while", "until", "esac", "coproc"}
_HEADERS = {"for", "select", "case"}  # the rest of such a command names no program
_DECLARATIONS = {"export", "declare", "local", "readonly", "typeset"}
# Wrappers that run the command after their options: options taking a separate
# value, then how many positional arguments precede the command.
_WRAPPERS: dict[str, tuple[frozenset[str], int]] = {
    name: (frozenset(values), positionals)
    for names, values, positionals in (
        (("exec",), {"-a"}, 0),
        (("builtin", "nohup", "setsid", "chronic", "unbuffer"), (), 0),
        (("time",), {"-o", "-f", "--output", "--format"}, 0),
        (("nice",), {"-n", "--adjustment"}, 0),
        (("ionice",), {"-c", "-n", "--class", "--classdata"}, 0),
        (("timeout", "gtimeout"), {"-s", "-k", "--signal", "--kill-after"}, 1),
        (("stdbuf", "gstdbuf"), {"-i", "-o", "-e", "--input", "--output", "--error"}, 0),
        (("sudo",), {"-u", "-g", "-C", "-h", "-p", "-r", "-t", "-U", "-T", "-D", "-R", "--user", "--group",
                     "--close-from", "--host", "--prompt", "--role", "--type", "--other-user",
                     "--command-timeout", "--chdir", "--chroot"}, 0),
        (("doas",), {"-u", "-C"}, 0),
        (("xargs", "gxargs"), {"-I", "-L", "-n", "-P", "-s", "-E", "-d", "-a", "-J", "-R", "-S", "--arg-file",
                               "--delimiter", "--max-args", "--max-procs", "--max-chars", "--max-lines",
                               "--process-slot-var", "--eof", "--replace"}, 0),
        (("caffeinate",), {"-t", "-w"}, 0),
        (("arch",), {"-arch", "-d", "-e"}, 0),
        (("strace", "ltrace"), {"-o", "-p", "-e", "-s", "-u", "-E"}, 0),
        (("sandbox-exec",), {"-f", "-p", "-n", "-D"}, 0),
        (("chroot",), (), 1),
    )
    for name in names
}
# Python environment runners: options taking a value, before and after "run".
_UV_VALUES = frozenset({
    "--from", "--with", "--with-editable", "--with-requirements", "-w", "--python", "-p", "--project",
    "--directory", "--package", "--extra", "--group", "--only-group", "--no-group", "--env-file", "--index",
    "--default-index", "--index-url", "-i", "--extra-index-url", "--find-links", "-f", "--config-file",
    "--cache-dir", "--color", "--python-preference", "--resolution", "--prerelease", "--exclude-newer",
    "--link-mode", "--refresh-package", "--reinstall-package", "--upgrade-package", "-P", "--config-setting",
    "-C", "--keyring-provider", "--allow-insecure-host", "--index-strategy",
})
_PIPX_VALUES = frozenset({"--spec", "--python", "--pip-args", "--index-url", "-i", "--backend"})
_RUN_VALUES = {
    "poetry": frozenset({"-C", "--directory", "-P", "--project"}),
    "pdm": frozenset({"-p", "--project"}),
    "pipenv": frozenset(),
    "hatch": frozenset({"-e", "--env", "-p", "--project"}),
    "rye": frozenset({"--pyproject"}),
    "pixi": frozenset({"-e", "--environment", "--manifest-path"}),
    **{name: frozenset({"-n", "--name", "-p", "--prefix", "--cwd"}) for name in ("conda", "mamba", "micromamba")},
}
_INLINE_OPTIONS = {
    **{name: ("-e", "-p", "--eval", "--print") for name in ("node", "nodejs", "bun")},
    "deno": ("eval",),
    "ruby": ("-e",),
    "perl": ("-e", "-E"),
    "php": ("-r",),
    "lua": ("-e",),
    "osascript": ("-e",),
    "rscript": ("-e",),
}
_AWKS = {"awk", "gawk", "mawk", "nawk"}

# Listing and recursive commands: options taking a value.
_LS_VALUES = frozenset({"-w", "-T", "-I", "--width", "--tabsize", "--hide", "--ignore", "--format", "--sort",
                        "--time", "--time-style", "--quoting-style", "--indicator-style", "--block-size"})
_TREE_VALUES = frozenset({"-L", "-P", "-I", "-o", "-H", "-T", "--level", "--depth", "--charset", "--filelimit",
                          "--sort", "--timefmt", "--ignore-glob", "--time-style"})
_DU_VALUES = frozenset({"-d", "-B", "-t", "-I", "--exclude", "--block-size", "--threshold", "--max-depth"})
_GREP_VALUES = frozenset({"-e", "-f", "-m", "-A", "-B", "-C", "-d", "-D", "--regexp", "--file", "--max-count",
                          "--after-context", "--before-context", "--context", "--include", "--exclude",
                          "--exclude-dir", "--exclude-from", "--binary-files", "--label", "--directories",
                          "--devices", "--group-separator"})
_SEARCHES = {  # values, options that leave no pattern operand, depth options
    "rg": (frozenset({"-e", "-f", "-g", "-t", "-T", "-m", "-A", "-B", "-C", "-M", "-j", "-d", "-E", "-r",
                      "--regexp", "--file", "--glob", "--iglob", "--type", "--type-not", "--type-add",
                      "--type-clear", "--max-count", "--after-context", "--before-context", "--context",
                      "--max-columns", "--threads", "--max-depth", "--maxdepth", "--encoding", "--replace",
                      "--pre", "--pre-glob", "--sort", "--sortr", "--colors", "--color", "--context-separator",
                      "--path-separator", "--ignore-file", "--engine", "--max-filesize"}),
           ("-e", "-f", "--regexp", "--file", "--files", "--type-list"), ("-d", "--max-depth", "--maxdepth")),
    "ag": (frozenset({"-g", "-G", "-A", "-B", "-C", "-m", "-p", "--file-search-regex", "--ignore", "--ignore-dir",
                      "--depth", "--path-to-ignore", "--pager", "--after", "--before", "--context", "--max-count"}),
           ("-g", "--file-search-regex"), ("--depth",)),
    **{name: (frozenset({"-g", "-A", "-B", "-C", "-m", "--type", "--ignore-dir", "--ignore-file", "--match",
                         "--output", "--after-context", "--before-context", "--context", "--max-count"}),
              ("-g", "-f", "--match"), ()) for name in ("ack", "ack-grep")},
}
_FD_VALUES = frozenset({"-e", "-t", "-E", "-d", "-S", "-o", "-c", "-j", "--extension", "--type", "--exclude",
                        "--max-depth", "--min-depth", "--exact-depth", "--size", "--owner", "--color", "--threads",
                        "--changed-within", "--changed-before", "--newer", "--older", "--search-path",
                        "--base-directory", "--ignore-file", "--max-results", "--format", "--path-separator",
                        "--batch-size"})
_COPIES = {  # values, recursive flags (None: always walks), recursive long options
    **{name: (frozenset({"-t", "-S", "--target-directory", "--suffix"}), "rRa", ("--recursive", "--archive"))
       for name in ("cp", "gcp")},
    "scp": (frozenset({"-P", "-i", "-o", "-F", "-c", "-l", "-S", "-J", "-D"}), "r", ()),
    "rsync": (frozenset({"-e", "--rsh", "--exclude", "--include", "--filter", "-f", "--files-from",
                         "--exclude-from", "--include-from", "--link-dest", "--compare-dest", "--copy-dest",
                         "--backup-dir", "--suffix", "--chmod", "--log-file", "--partial-dir", "--temp-dir", "-T",
                         "--timeout", "--port", "--password-file", "--bwlimit", "--max-size", "--min-size",
                         "--rsync-path", "-B", "--block-size", "-M", "--remote-option"}), None, ()),
    "ditto": (frozenset(), None, ()),
}
# powershell and pwsh options that take a value, and Start-Process parameters that take one
_POWERSHELL_VALUES = frozenset({
    "-ex", "-ep", "-executionpolicy", "-w", "-windowstyle", "-wd", "-workingdirectory", "-v", "-version", "-inp",
    "-if", "-inputformat", "-o", "-of", "-outputformat", "-config", "-configurationname", "-configurationfile",
    "-settings", "-settingsfile", "-custompipename", "-psconsolefile", "-ea", "-encodedarguments",
})
_START_VALUES = ("-workingdirectory", "-credential", "-redirectstandardinput", "-redirectstandardoutput",
                 "-redirectstandarderror", "-verb", "-windowstyle", "-environment")
# Every cmdlet's common parameters that take a value, and their aliases.
_COMMON_VALUES = ("-erroraction", "-warningaction", "-informationaction", "-progressaction", "-errorvariable",
                  "-warningvariable", "-informationvariable", "-outvariable", "-outbuffer", "-pipelinevariable")
_COMMON_ALIASES = frozenset({"-ea", "-wa", "-infa", "-proga", "-ev", "-wv", "-iv", "-ov", "-ob", "-pv"})
# Windows walks whose path may name a file or wildcard to look for below its folder
_WINDOWS_SEARCHES = frozenset({"get-childitem", "gci", "ls", "dir", "xcopy"})
_TAR_VALUES = frozenset({"-C", "--directory", "-T", "--files-from", "-X", "--exclude-from", "-b",
                         "--blocking-factor", "-I", "--use-compress-program", "-H", "--format", "--exclude", "-f",
                         "--file"})

_OPERATORS = (";;&", "&>>", "<<<", "<<-", "&&", "||", ";;", ";&", "|&", "&>", ">>", "<<", "<>", ">|", "<&", ">&",
              ";", "&", "|", "(", ")", "<", ">", "\n", "{", "}")  # braces: PowerShell script blocks only
_REDIRECT_ROLES = {"<<": "heredoc", "<<-": "heredoc", "<<<": "here", "<&": "dup", ">&": "dup"}
# $NAME, ${NAME}, cmd's %NAME% and PowerShell's $env:NAME and ${env:NAME}
_VARIABLE = re.compile(r"\$\{env:(\w+)\}|\$env:(\w+)|\$\{(\w+)\}|\$(\w+)|%(\w+)%", re.IGNORECASE)
_HOME_VARIABLES = r"(?:USERPROFILE|HOME|HOMEDRIVE|CODEX_HOME|CLAUDE_CONFIG_DIR)"
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=.*", re.DOTALL)
_GLOB = re.compile(r"[*?\[]")
_URL = re.compile(r"[A-Za-z][\w+.-]*://")
# A path written inside a program, e.g. python -c "open('~/.codex/...')" or open(r'C:\Users\me\.codex\...').
_EMBEDDED_PATH = re.compile(
    r"""(?:^|(?<=[\s'"`=(,:\[{]))((?:~|\$\{?(?:HOME|CODEX_HOME|CLAUDE_CONFIG_DIR)\b\}?|/|[A-Za-z]:[\\/]"""
    rf"""|%{_HOME_VARIABLES}%|\$\{{?env:{_HOME_VARIABLES}\b\}}?)[^\s'"`;|&()<>,\]}}]*)""",
    re.IGNORECASE,
)
_CONFIG_HOME_MARK = re.compile(r"(?<![\w-])\.(?:codex|claude[\w-]*)(?![\w-])|\bCODEX_HOME\b|\bCLAUDE_CONFIG_DIR\b",
                               re.IGNORECASE)
_PLUGIN_SHAPE = re.compile(r"(?:^|/)plugins/(?:cache|marketplaces)/[^/]+/(?:plugins/)?bello(?:/|$)", re.IGNORECASE)
_PYTHON_IMPORTS_BELLO = re.compile(
    r"\bfrom\s+supervisor(?:\.\w+)*\s+import\b|\bimport\s+supervisor\b"
    r"|\b(?:run_module|import_module|__import__)\(\s*['\"]supervisor\b"
)
_INLINE_RUN = re.compile(
    r"""(?:\b(?:system|popen\w*|spawn\w*|exec\w*|run|call|check_call|check_output|Popen|getoutput|getstatusoutput"""
    r"""|create_subprocess_\w+|startfile)\s*\(\s*\[?\s*[rbuf]{0,2}["']|`|\bdo\s+shell\s+script\s+")"""
    r"""\s*(?:[^\s"'`]*[\\/])?(?:bello|supervisor)(?:\.(?:exe|cmd|bat|com|ps1))?(?=$|[\s"'`;)])""",
    re.IGNORECASE,
)
_SPAWNERS = {"system", "popen", "run", "call", "check_call", "check_output", "Popen", "getoutput",
             "getstatusoutput", "create_subprocess_exec", "create_subprocess_shell", "startfile"}
# When the text cannot be split: ``bello`` (or python -m supervisor) where a command starts.
_LEXICAL_RUN = re.compile(
    r"""(?:^|[;&|(){}\n`!]|\$\(|(?:^|\s)(?:then|else|elif|do|exec|env|command|builtin|nohup|time|nice|sudo|doas"""
    r"""|xargs|eval|timeout|stdbuf|setsid|caffeinate|watch|arch|run|uvx|-exec|-execdir|-ok|-okdir|-c|-lc)(?=\s))"""
    r"""\s*(?:\w+=[^\s;&|(){}]*\s+)*["']?(?:[^\s;&|(){}"'`!]*/)?(?:bello|supervisor)(?:\.exe)?["']?(?=$|[\s;&|(){}"'`])"""
    r"""|\b(?:python|pypy|py)[\d.]*["']?\s+(?:-\S+\s+)*-m\s*["']?supervisor\b""",
    re.IGNORECASE,
)
# The same in PowerShell or cmd text: their launchers, backslash paths, and .exe, .cmd, .bat, .com and .ps1.
_WINDOWS_LEXICAL_RUN = re.compile(
    r"""(?:^|[;&|(){}\n!@]|\$\(|(?:^|\s)(?:do|uvx|run|call|start|start-process|saps|iex|invoke-expression"""
    r"""|-c|-command|/c|/k|\.)(?=\s))"""
    r"""\s*["']?(?:[^\s;&|(){}"'`!]*[\\/])?(?:bello|supervisor)(?:\.(?:exe|cmd|bat|com|ps1))?["']?"""
    r"""(?=$|[\s;&|(){}"'`,])"""
    r"""|\b(?:python|pythonw|pypy|pyw?)[\d.]*(?:\.exe)?["']?\s+(?:-\S+\s+)*-m\s*["']?supervisor\b""",
    re.IGNORECASE,
)
# PowerShell reads typographic quotes and dashes as plain ones.
_POWERSHELL_PUNCTUATION = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "\u201c": '"',
                                         "\u201d": '"', "\u201e": '"', "\u2013": "-", "\u2014": "-", "\u2015": "-"})


def fixed_bello_denial(
    workspace: Path,
    *,
    command: str | None = None,
    cwd: str | None = None,
    paths: Iterable[str] = (),
    grant_root: str | None = None,
    windows: bool = False,
    shell: str | None = None,
) -> str | None:
    """The reason Bello's fixed rule denies this escalated request, or None.

    ``command`` is a command approval's shell text, in ``shell`` ("posix",
    "powershell" or "cmd"; ``windows`` alone means PowerShell); ``paths`` and
    ``grant_root`` are a file change's paths. Never raises: a request it cannot
    finish is judged by its spelling alone.
    """
    if shell not in _SHELL_KINDS:
        shell = "powershell" if windows else "posix"
    try:
        root = workspace.resolve()
        start = os.path.join(root, os.path.expanduser(cwd)) if cwd else str(root)
        if os.name != "nt" or _windows_local(start, posix_shell=False) is not None:  # never open a network folder
            start = os.path.realpath(start)
        check = _Check(root, start, shell=shell)
        if command:
            check.text(command)
            if check.runs_bello:
                return BELLO_RUN_DENIAL
        check.path(start)
        for raw in paths:
            if raw != grant_root:
                check.path(raw)
        if grant_root:
            check.grant(grant_root)
        return BELLO_PLUGIN_DENIAL if check.reads_plugin else None
    except Exception:
        # A request the check cannot finish (an internal error, or too slow)
        # is judged by its spelling alone, so it cannot bypass the rule.
        return _lexical_denial(workspace, command, [*paths, *([grant_root] if grant_root else [])], shell)


def _lexical_denial(workspace: Path, command: str | None, paths: list[str], shell: str = "posix") -> str | None:
    try:
        texts = [_without_workspace(text, workspace) for text in (command or "", *paths) if text]
        running = _LEXICAL_RUN if shell == "posix" else _WINDOWS_LEXICAL_RUN
        if command and (running.search(texts[0]) or running.search(re.sub(r"[\"'\\]", " ", texts[0]))):
            return BELLO_RUN_DENIAL
        if any(_PLUGIN_SHAPE.search(text.replace("\\", "/")) or _mentions_plugin(text) for text in texts):
            return BELLO_PLUGIN_DENIAL
    except Exception:
        pass
    return None


def _without_workspace(text: str, workspace: Path) -> str:
    """Text with the run's workspace paths removed: what lies inside the workspace never matches."""
    for spelling in {str(workspace), str(workspace.resolve())}:
        if len(spelling) > 1:
            text = text.replace(spelling, "")
    return text


class _OverBudget(Exception):
    """The check took too long; the request is judged by its spelling."""


class _Unparsable(ValueError):
    """Shell text this check cannot split with confidence."""


@dataclass
class _Command:
    words: list[str] = field(default_factory=list)
    quoted: list[bool] = field(default_factory=list)  # per word: whether any of it was quoted or escaped
    targets: list[str] = field(default_factory=list)  # file redirections
    stdin: list[str] = field(default_factory=list)  # here-documents and here-strings
    piped: bool = False  # reads the previous command's output
    called: bool = False  # follows "&" (in PowerShell, its call operator)
    end: str = ""  # the control operator that ends it


class _Scanner:
    """Split shell text into simple commands.

    Quotes and escapes are removed. Command substitutions stay in their word as
    written and their bodies are collected in ``nested``, to be checked as
    commands themselves. Operators split commands, here-documents are read.
    ``shell`` is "posix", "powershell" or "cmd". In PowerShell and cmd a
    backslash separates path names. PowerShell escapes with a backquote, reads
    (...) like $(...), has <# #> comments and splits commands at script-block
    braces; cmd escapes with a caret and has no single quotes, $ or comments.
    """

    def __init__(self, text: str, nested: list[str], *, shell: str) -> None:
        if shell == "powershell":
            text = text.translate(_POWERSHELL_PUNCTUATION)
        self.text, self.nested, self.shell = text, nested, shell
        self.commands: list[_Command] = []
        self.command = _Command()
        self.heredocs: list[tuple[str, bool, bool, _Command]] = []
        self.word: list[str] | None = None
        self.quoted = False
        self.role = "word"
        self.strip_tabs = False

    def scan(self) -> list[_Command]:
        text, i = self.text, 0
        posix, powershell, cmd = self.shell == "posix", self.shell == "powershell", self.shell == "cmd"
        while i < len(text):
            char = text[i]
            if char in " \t\r":
                self._finish_word()
                i += 1
            elif powershell and text.startswith("<#", i):
                end = text.find("#>", i + 2)
                i = len(text) if end < 0 else end + 2
            elif char == "#" and self.word is None and not cmd:
                end = text.find("\n", i)
                i = len(text) if end < 0 else end
            elif char == "\\" and posix:
                if not text.startswith("\\\n", i):
                    self._add(text[i + 1 : i + 2] or "\\")
                    self.quoted = True
                i += 2
            elif (char == "`" and powershell) or (char == "^" and cmd):
                if text.startswith("\r\n", i + 1):  # a line continuation
                    i += 3
                    continue
                if not text.startswith("\n", i + 1):
                    self._add(text[i + 1 : i + 2])
                    self.quoted = True
                i += 2
            elif powershell and text.startswith(("@'", '@"'), i) and re.match(r"[ \t]*\r?\n", text[i + 2 :]):
                i = self._here_string(i)  # @'...'@: a here-string, e.g. a commit message
            elif char == "'" and not cmd:
                end = _quote_end(text, i + 1)
                self._add(text[i + 1 : end])
                self.quoted = True
                i = end + 1
            elif char == '"':
                i = self._double(i + 1)
            elif char == "$" and not cmd:
                i = self._dollar(i)
            elif char == "`" and posix:
                end = _backtick_end(text, i + 1)
                self._substitution(text[i + 1 : end].replace("\\`", "`"), text[i : end + 1])
                i = end + 1
            elif char == "(" and powershell:  # an expression, read like $(...)
                end = _powershell_paren_end(text, i + 1)
                self._substitution(text[i + 1 : end], "$" + text[i : end + 1])
                i = end + 1
            elif char in ";&|()<>\n" or (char in "{}" and powershell):
                i = self._operator(next(op for op in _OPERATORS if text.startswith(op, i)), i)
            else:
                self._add(char)
                i += 1
        self._finish_command("")
        return self.commands

    def _here_string(self, i: int) -> int:
        quote, start = self.text[i + 1], self.text.index("\n", i) + 1
        end = self.text.find("\n" + quote + "@", start - 1)
        if end < 0:
            raise _Unparsable("unterminated here-string")
        body = self.text[start:end].removesuffix("\r") if end >= start else ""
        if quote == '"':
            self.nested.extend(_substitutions(body))
        self._add(body)
        self.quoted = True
        return end + 3

    def _add(self, text: str) -> None:
        if self.word is None:
            self.word = []
        self.word.append(text)

    def _substitution(self, body: str, raw: str) -> None:
        if body.strip():
            self.nested.append(body)
            self._add(raw)
        else:
            self._add("")

    def _double(self, i: int) -> int:
        text = self.text
        self._add("")
        self.quoted = True
        while i < len(text):
            char = text[i]
            if char == '"':
                return i + 1
            if char == "\\" and self.shell == "posix" and i + 1 < len(text):
                following = text[i + 1]
                if following != "\n":
                    self._add(following if following in '$`"\\' else "\\" + following)
                i += 2
            elif char == "$" and self.shell != "cmd":
                i = self._dollar(i)
            elif char == "`" and self.shell == "posix":
                end = _backtick_end(text, i + 1)
                self._substitution(text[i + 1 : end].replace("\\`", "`"), text[i : end + 1])
                i = end + 1
            elif char == "`" and self.shell == "powershell" and i + 1 < len(text):
                self._add(text[i + 1])
                i += 2
            else:
                self._add(char)
                i += 1
        raise _Unparsable("unterminated double quote")

    def _dollar(self, i: int) -> int:
        text = self.text
        if text.startswith("$((", i) and self.shell == "posix":
            end = _matching_paren(text, i + 2)
            self.nested.extend(_substitutions(text[i + 3 : end]))
            self._add(text[i : end + 1])
            return end + 1
        if text.startswith("$(", i):
            end = _matching_paren(text, i + 2) if self.shell == "posix" else _powershell_paren_end(text, i + 2)
            self._substitution(text[i + 2 : end], text[i : end + 1])
            return end + 1
        if text.startswith("${", i):
            end = _matching_brace(text, i + 2)
            self.nested.extend(_substitutions(text[i + 2 : end]))
            self._add(text[i : end + 1])
            return end + 1
        if text.startswith("$'", i) and self.shell == "posix":
            end = i + 2
            while end < len(text) and text[end] != "'":
                end += 2 if text[end] == "\\" else 1
            if end >= len(text):
                raise _Unparsable("unterminated quote")
            self._add(text[i + 2 : end].replace("\\'", "'"))
            self.quoted = True
            return end + 1
        self._add("$")
        return i + 1

    def _operator(self, op: str, i: int) -> int:
        text = self.text
        if op in {"<", ">"} and text.startswith("(", i + 1):  # process substitution
            end = _matching_paren(text, i + 2)
            self._substitution(text[i + 2 : end], text[i : end + 1])
            return end + 1
        if op[0] in "<>" or op.startswith("&>"):
            if self.word is not None and not self.quoted and "".join(self.word).isdigit():
                self.word = None  # a file descriptor number
            else:
                self._finish_word()
            if self.role != "word":
                raise _Unparsable("redirection without a target")
            self.role = _REDIRECT_ROLES.get(op, "target")
            self.strip_tabs = op == "<<-"
            return i + len(op)
        self._finish_command(op)
        i += len(op)
        if op == "\n" and self.heredocs:
            i = self._read_heredocs(i)
        return i

    def _finish_word(self) -> None:
        if self.word is None:
            return
        value, role = "".join(self.word), self.role
        self.word, self.role = None, "word"
        if role == "word":
            self.command.words.append(value)
            self.command.quoted.append(self.quoted)
        elif role == "heredoc":
            self.heredocs.append((value, self.strip_tabs, self.quoted, self.command))
        elif role == "here":
            self.command.stdin.append(value)
        elif not (role == "dup" and re.fullmatch(r"\d*-?", value)):
            self.command.targets.append(value)
        self.quoted = False

    def _finish_command(self, op: str) -> None:
        self._finish_word()
        if self.role != "word":
            raise _Unparsable("redirection without a target")
        command = self.command
        if command.words or command.targets or command.stdin or any(item[3] is command for item in self.heredocs):
            command.end = op
            self.commands.append(command)
        self.command = _Command(piped=op in {"|", "|&"}, called=op == "&")

    def _read_heredocs(self, i: int) -> int:
        text = self.text
        for delimiter, strip_tabs, quoted, command in self.heredocs:
            lines = []
            while i < len(text):
                end = text.find("\n", i)
                end = len(text) if end < 0 else end
                line, i = text[i:end], end + 1
                if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                    break
                lines.append(line)
            body = "\n".join(lines)
            command.stdin.append(body)
            if not quoted:
                self.nested.extend(_substitutions(body))
        self.heredocs = []
        return min(i, len(text))


def _quote_end(text: str, i: int) -> int:
    end = text.find("'", i)
    if end < 0:
        raise _Unparsable("unterminated single quote")
    return end


def _backtick_end(text: str, i: int) -> int:
    while i < len(text):
        if text[i] == "\\":
            i += 2
        elif text[i] == "`":
            return i
        else:
            i += 1
    raise _Unparsable("unterminated backquote")


def _skip_double(text: str, i: int) -> int:
    while i < len(text):
        if text[i] == "\\":
            i += 2
        elif text[i] == '"':
            return i + 1
        elif text.startswith("$(", i):
            i = _matching_paren(text, i + 2) + 1
        elif text[i] == "`":
            i = _backtick_end(text, i + 1) + 1
        else:
            i += 1
    raise _Unparsable("unterminated double quote")


def _matching_paren(text: str, i: int) -> int:
    """Index of the ")" closing the "(" just before ``i``."""
    depth = 1
    heredocs: list[tuple[str, bool]] = []
    while i < len(text):
        char = text[i]
        if char == "\\":
            i += 2
            continue
        if text.startswith("<<", i) and not text.startswith("<<<", i):
            delimiter, strip_tabs, i = _heredoc_operator(text, i)
            if delimiter:
                heredocs.append((delimiter, strip_tabs))
            continue
        if char == "\n" and heredocs:
            i = _skip_heredoc_bodies(text, i + 1, heredocs)
            heredocs = []
            continue
        if char == "'":
            i = _quote_end(text, i + 1) + 1
            continue
        if char == '"':
            i = _skip_double(text, i + 1)
            continue
        if char == "`":
            i = _backtick_end(text, i + 1) + 1
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise _Unparsable("unbalanced parenthesis")


def _powershell_words(text: str) -> list[str]:
    """The words of a short PowerShell expression, e.g. a method's arguments ("a", 'b'); [] if it cannot be read."""
    try:
        commands = _Scanner(text, [], shell="powershell").scan()
    except _Unparsable:
        return []
    return [part for command in commands for word in command.words for part in word.split(",") if part]


def _powershell_value(body: str) -> str | None:
    """What a PowerShell $(body) makes, when it only names a value or joins a path; else None."""
    try:
        commands = _Scanner(body, [], shell="powershell").scan()
    except _Unparsable:
        return None
    words = commands[0].words if len(commands) == 1 else []
    if len(words) == 1:
        return words[0]
    if words and words[0].casefold() == "join-path":
        parts = [part for word in words[1:] if not word.startswith("-") for part in word.split(",") if part]
        return os.path.join(*parts) if parts else None
    return None


def _powershell_paren_end(text: str, i: int) -> int:
    """Index of the ")" closing the PowerShell "(" just before ``i`` (quotes and backquote escapes skipped)."""
    depth = 1
    while i < len(text):
        char = text[i]
        if char == "`":
            i += 2
            continue
        if char == "'":
            i = _quote_end(text, i + 1) + 1
            continue
        if char == '"':
            i += 1
            while i < len(text) and text[i] != '"':
                i += 2 if text[i] == "`" else 1
            if i >= len(text):
                raise _Unparsable("unterminated double quote")
            i += 1
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise _Unparsable("unbalanced parenthesis")


def _heredoc_operator(text: str, i: int) -> tuple[str, bool, int]:
    """The delimiter of the here-document operator at ``i``, whether it strips tabs, and where it ends."""
    j = i + 2
    strip_tabs = text.startswith("-", j)
    j += strip_tabs
    while j < len(text) and text[j] in " \t":
        j += 1
    match = re.match(r"""'([^']*)'|"([^"]*)"|\\?([^\s'"<>;&|()`]+)""", text[j:])
    if match is None:
        return "", strip_tabs, j
    return next(group for group in match.groups() if group is not None), strip_tabs, j + match.end()


def _skip_heredoc_bodies(text: str, i: int, heredocs: list[tuple[str, bool]]) -> int:
    """Index after the bodies of the pending here-documents, which start at ``i``."""
    for delimiter, strip_tabs in heredocs:
        while i < len(text):
            end = text.find("\n", i)
            end = len(text) if end < 0 else end
            line, i = text[i:end], end + 1
            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                break
    return min(i, len(text))


def _matching_brace(text: str, i: int) -> int:
    depth = 1
    while i < len(text):
        char = text[i]
        if char == "\\":
            i += 2
            continue
        if char == '"':
            i = _skip_double(text, i + 1)
            continue
        if text.startswith("$(", i):
            i = _matching_paren(text, i + 2) + 1
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise _Unparsable("unterminated parameter expansion")


def _without_substitutions(text: str) -> str:
    """Text without its $(...) and backquoted command substitutions."""
    parts, i, start = [], 0, 0
    try:
        while i < len(text):
            if text[i] == "\\":
                i += 2
            elif text.startswith("$(", i):
                parts.append(text[start:i])
                i = start = _matching_paren(text, i + 2) + 1
            elif text[i] == "`":
                parts.append(text[start:i])
                i = start = _backtick_end(text, i + 1) + 1
            else:
                i += 1
    except _Unparsable:
        return text
    return "".join(parts) + text[start:]


def _substitutions(text: str) -> list[str]:
    """Bodies of the command substitutions in text that is not itself commands."""
    bodies: list[str] = []
    i = 0
    try:
        while i < len(text):
            if text[i] == "\\":
                i += 2
            elif text.startswith("$(", i):
                end = _matching_paren(text, i + 2)
                bodies.append(text[i + 2 : end])
                i = end + 1
            elif text[i] == "`":
                end = _backtick_end(text, i + 1)
                bodies.append(text[i + 1 : end])
                i = end + 1
            else:
                i += 1
    except _Unparsable:
        pass
    return bodies


class _Check:
    """One request's findings: does it run Bello, or reach Bello's plugin files."""

    def __init__(self, workspace: Path, cwd: str, *, shell: str) -> None:
        self.workspace = _fold(workspace.parts)
        self.workspace_path = workspace
        self.deadline = time.monotonic() + _MAX_SECONDS
        self.workspace_identity = _identity(str(workspace))
        self.cwds = [cwd]  # the request's directory, then the one a `cd` moved to
        self.shell = shell  # "posix", "powershell" or "cmd": how the text at hand is read
        self.variables: dict[str, str] = {}
        self.runs_bello = False
        self.reads_plugin = False
        self.commands = 0
        self.paths = 0
        self._roots: list[_Root] | None = None
        self._homes: list[tuple[str, ...]] | None = None

    @property
    def found(self) -> bool:
        return self.runs_bello or self.reads_plugin

    @property
    def windows(self) -> bool:
        return self.shell != "posix"

    def _in_time(self) -> None:
        if time.monotonic() > self.deadline:
            raise _OverBudget

    def text(self, text: str, depth: int = 0, *, shell: str | None = None) -> None:
        """Check shell text in ``shell`` ("posix", "powershell" or "cmd"; by default the text at hand's)."""
        if shell is not None and shell != self.shell:
            outer, self.shell = self.shell, shell
            try:
                self.text(text, depth)
            finally:
                self.shell = outer
            return
        if self.found or not text.strip():
            return
        self._in_time()
        nested: list[str] = []
        try:
            if depth > _MAX_DEPTH or len(text) > _MAX_TEXT:
                raise _Unparsable("command text is too deep or too long")
            commands = _Scanner(text, nested, shell=self.shell).scan()
        except _Unparsable:
            self._lexical(text)
            return
        previous: _Command | None = None
        pattern = False  # the next command ending in ")" is a case pattern
        for command in commands:
            if self.found:
                return
            if self.commands >= _MAX_COMMANDS:
                self._lexical(text)
                return
            self.commands += 1
            head = command.words[0] if command.words else ""
            if pattern and command.end in {")", "|"}:
                pattern = command.end != ")"
                continue
            if head == "case":
                pattern = command.end != ")"
            elif command.end in {";;", ";&", ";;&"}:
                pattern = True
            elif head == "esac":
                pattern = False
            self._command(command, previous if command.piped else None, depth)
            previous = command
        for body in nested:
            self.text(body, depth + 1)

    def path(self, word: str, depth: int | None = 0, *, hidden: bool = True, search: bool = False) -> None:
        """Note whether ``word`` names a path that reaches Bello's plugin or skill files.

        ``depth`` is how far below the path a command reads: 0 for the path
        itself, 1 for a listing, None for a recursive walk without a limit.
        ``hidden`` is False for a walk that does not enter dot-folders.
        ``search``: a path that is not a folder names what to look for in the folder above it.
        """
        if self.found or not word:
            return
        self._in_time()
        if self.paths >= _MAX_PATHS:  # too many to resolve: judge the spelling alone
            self._spelling(word)
            return
        self.paths += 1
        if word.startswith("-"):
            value = word.partition("=")[2]
            if not value and self.windows:  # PowerShell's -Name:value
                value = word.partition(":")[2]
            if not value:
                start = next((index for index, char in enumerate(word) if char in "/~"), None)
                value = word[start:] if start is not None else ""
            word = value
        elif _ASSIGNMENT.fullmatch(word):
            word = word.partition("=")[2]
        if not word:
            return
        candidates = self._candidates(word)
        if candidates is None:  # an unknown variable, a substitution (checked as commands itself) or a network path
            self._spelling(_without_substitutions(word))
            return
        for candidate in candidates:
            if search and not os.path.isdir(candidate):
                candidate = os.path.dirname(candidate)
            # PowerShell's and cmd's wildcards match a leading dot, unlike a POSIX shell's
            if self._reaches(_PathInfo(candidate, dot_globs=self.windows), depth, hidden=hidden):
                self.reads_plugin = True
                return

    def _spelling(self, text: str) -> None:
        text = _without_workspace(text, self.workspace_path)
        if _PLUGIN_SHAPE.search(text.replace("\\", "/")) or _mentions_plugin(text):
            self.reads_plugin = True

    def grant(self, raw: str) -> None:
        """A file change's grant root gives write access to all below it within a configuration home."""
        for candidate in self._candidates(raw) or ():
            info = _PathInfo(candidate)
            inside_home = any(info.parts[: len(home)] == home for home in self.homes)
            if self._reaches(info, None if inside_home else 0):
                self.reads_plugin = True
                return

    @property
    def roots(self) -> list[_Root]:
        if self._roots is None:
            roots: dict[str, _Root] = {}
            for home in _config_homes():
                for location in _bello_locations(home):
                    root = _Root.at(location)
                    if not self._in_workspace(_PathInfo(root.path)):
                        roots.setdefault(root.path, root)
            self._roots = list(roots.values())
        return self._roots

    @property
    def homes(self) -> list[tuple[str, ...]]:
        if self._homes is None:
            self._homes = [_PathInfo(os.path.realpath(home)).parts for home in _config_homes()]
        return self._homes

    def _reaches(self, info: _PathInfo, depth: int | None, *, hidden: bool = True) -> bool:
        if self._in_workspace(info):
            return False
        for root in self.roots:
            relation = root.relation(info)
            if relation is None or not (relation == 0 or depth is None or relation <= depth):
                continue
            if relation and not hidden and root.hidden_below(info):
                continue  # the walk does not enter the dot-folder on the way
            return True
        return False

    def _in_workspace(self, info: _PathInfo) -> bool:
        if info.literal_parts[: len(self.workspace)] == self.workspace:
            return True
        identity = self.workspace_identity
        return not info.pattern and identity is not None and identity in info.identities()

    def _candidates(self, word: str) -> list[str] | None:
        text = self._expand(word)
        if text is None:
            return None
        if not text or len(text) > 4096 or "\x00" in text or "\n" in text or _URL.match(text):
            return []
        if self.windows:  # PowerShell's provider-qualified path
            text = re.sub(r"^(?:Microsoft\.PowerShell\.Core\\)?FileSystem::", "", text, flags=re.IGNORECASE)
        if os.name == "nt":
            text = _windows_local(text, posix_shell=not self.windows)
            if text is None:  # a network path, never opened here
                return None
        results = []
        for item in _braces(text):
            self._in_time()
            # Joined to the request's directory: on Windows a rooted path ("\\x", "/") keeps that drive.
            for base in dict.fromkeys(os.path.join(cwd, item) for cwd in self.cwds):
                if os.name == "nt" and _windows_local(base, posix_shell=False) is None:
                    continue  # below a network folder
                try:
                    results.append(os.path.realpath(base))
                except (OSError, ValueError):
                    continue
        return results if results or os.name != "nt" else None

    def _expand(self, word: str) -> str | None:
        text = self._evaluated(word)
        for _ in range(4):
            if not _VARIABLE.search(text):
                break
            try:
                text = _VARIABLE.sub(self._variable_value, text)
            except LookupError:
                return None
            self._in_time()
            if len(text) > 4096:  # variables naming variables: judged by the spelling
                return None
        if "$" in text or "`" in text:
            return None
        return os.path.expanduser(text) if text.startswith("~") else text

    def _evaluated(self, text: str) -> str:
        """PowerShell text with each $(...) that only names a value or joins a path replaced by what it makes."""
        if self.shell != "powershell" or "$(" not in text:
            return text
        parts, start, i = [], 0, text.find("$(")
        while i >= 0:
            try:
                end = _powershell_paren_end(text, i + 2)
            except _Unparsable:
                break
            value = _powershell_value(text[i + 2 : end])
            if value is not None:
                parts.append(text[start:i] + value)
                start = end + 1
            i = text.find("$(", end + 1)
        return "".join(parts) + text[start:]

    def _variable_value(self, match: re.Match[str]) -> str:
        name = next(group for group in match.groups() if group)
        value = self._declared(name)
        if value is not None:
            return value
        home = os.path.expanduser("~")
        drive, rest = os.path.splitdrive(home)
        known = {
            "HOME": home,
            "USERPROFILE": home,
            "HOMEDRIVE": drive,  # cmd's %HOMEDRIVE%%HOMEPATH% is the home too
            "HOMEPATH": rest,
            "CODEX_HOME": os.environ.get("CODEX_HOME") or os.path.join(home, ".codex"),
            "CLAUDE_CONFIG_DIR": os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(home, ".claude"),
            "PWD": self.cwds[0],
        }
        if name.upper() in known:
            return known[name.upper()]
        value = os.environ.get(name) if name.upper() in {"USER", "LOGNAME", "USERNAME"} else None
        if value is None:
            raise LookupError(name)
        return value

    def _declared(self, name: str) -> str | None:
        """A variable the request set itself; PowerShell's and cmd's names ignore case."""
        if name in self.variables:
            return self.variables[name]
        return self.variables.get(name.casefold()) if self.windows else None

    def _substitute(self, word: str) -> str:
        if not self.variables or ("$" not in word and "%" not in word):
            return word

        def value(match: re.Match[str]) -> str:
            declared = self._declared(next(group for group in match.groups() if group))
            return match.group(0) if declared is None else declared

        return _VARIABLE.sub(value, word)

    def _lexical(self, text: str) -> None:
        running = _WINDOWS_LEXICAL_RUN if self.windows else _LEXICAL_RUN
        if running.search(text) or running.search(re.sub(r"[\"'\\]", " ", text)):
            self.runs_bello = True
            return
        for match in _EMBEDDED_PATH.finditer(text):
            self.path(match.group(1), depth=1)
        if not self.found:
            self._spelling(text)

    def _command(self, command: _Command, source: _Command | None, depth: int) -> None:
        words = [self._substitute(word) for word in command.words]
        if self.shell == "powershell":
            words = [word for word in words if word != "--%"]  # stop-parsing: the rest are plain arguments
        for word in (*words, *command.targets):
            self.path(word)
            if self.windows and "," in word:  # a PowerShell array: a,b
                for part in word.split(","):
                    self.path(part)
            if self.windows and re.fullmatch(r"/[A-Za-z]+:.+", word):  # a switch's value, e.g. findstr /g:file
                self.path(word.partition(":")[2])
            call = re.fullmatch(r"\[[\w.]+\]::\w+\$\((.*)\)", word, re.DOTALL) if self.shell == "powershell" else None
            if call:  # a .NET method's paths, e.g. [IO.Directory]::GetFiles("..."), read like inline code's
                for argument in _powershell_words(call.group(1)):
                    self.path(argument, depth=1)
        if self.found:
            return
        if words and all(_ASSIGNMENT.fullmatch(word) for word in words):
            self._declare(words)
            return
        if self.shell == "powershell" and self._assignment(command, depth):
            return
        if self.shell == "powershell" and command.quoted[:1] == [True] and not command.called:
            return  # "text" | ...: a quoted first word is a string; PowerShell runs one only after &
        self._invoke(words, command, source, depth)

    def _assignment(self, command: _Command, depth: int) -> bool:
        """PowerShell's ``$name = value`` and a hashtable's ``key = value``: the name is never a program; a quoted
        value or a variable is noted, and a program on the right runs."""
        words, quoted = command.words, command.quoted
        if not words or len(quoted) != len(words):
            return False
        match = re.fullmatch(r"\$\{?(?:env:)?(\w+)\}?(=(.*))?", words[0], re.DOTALL | re.IGNORECASE)
        if match is not None and match.group(2) is not None:  # $name=value
            values = ([match.group(3)] if match.group(3) else []) + words[1:]
            literal = ([quoted[0]] if match.group(3) else []) + quoted[1:]
        elif len(words) > 1 and words[1].startswith("=") and not words[1].startswith("=="):
            values = ([words[1][1:]] if words[1][1:] else []) + words[2:]
            literal = ([quoted[1]] if words[1][1:] else []) + quoted[2:]
        else:
            return False
        if values and not literal[0] and values[0][:1] not in {"$", "@", "[", "-"} and not values[0][:1].isdigit():
            self._invoke([self._substitute(word) for word in values], command, None, depth)
        elif match is not None and len(values) == 1 and len(self.variables) < 64:
            self.variables[match.group(1).casefold()] = self._substitute(values[0])
        return True

    def _invoke(self, words: list[str], command: _Command, source: _Command | None, depth: int) -> None:
        """Follow wrappers to the program a command runs, then check that program."""
        for _ in range(16 if depth <= _MAX_DEPTH else 0):
            skip = 0
            while skip < len(words) and (words[skip] in _RESERVED or _ASSIGNMENT.fullmatch(words[skip])):
                skip += 1
            words = words[skip:]
            if not words or self.found:
                return
            head = words[0]
            if self.windows:  # an array element ('bello', ...) and cmd's @ (do not echo) are not the name
                head = head.rstrip(",").lstrip("@" if self.shell == "cmd" else "")
                words = [head, *words[1:]]
            name = _executable_basename(head)
            if _runs_bello_head(head):
                self.runs_bello = True
                return
            if name == "for" and self.shell == "cmd":
                self._cmd_for(words)
                return
            if name in _HEADERS:
                return
            if name == "function":
                words = words[2:]
                continue
            inner = self._program(name, words, command, source, depth)
            if inner is None:
                return
            words = inner
        self._lexical(" ".join(words))  # nested too deep to follow

    def _program(
        self, name: str, words: list[str], command: _Command, source: _Command | None, depth: int,
    ) -> list[str] | None:
        """Check one program; return the command it wraps, if any."""
        if name in _DECLARATIONS:
            self._declare(words[1:])
        elif name in {"cd", "pushd", "chdir"} and not self.windows:
            operands = [word for word in words[1:] if not word.startswith("-")]
            self._chdir(operands[0] if operands else "~")
        elif name in {"cd", "pushd", "chdir", "cd..", "set-location", "sl", "push-location"} and self.windows:
            # -Path:x names the folder, cmd's cd /d changes the drive too; with no folder nothing moves
            operands = [word.partition(":")[2] if word.startswith("-") else word for word in words[1:]
                        if (not word.startswith("-") or ":" in word) and word.casefold() != "/d"]
            if name == "cd.." or operands:
                self._chdir(".." if name == "cd.." else operands[0])
        elif name in _SHELLS:
            self._shell(name, words, command, source, depth)
        elif name in {"powershell", "pwsh"}:
            self._powershell(name, words, command, source, depth)
        elif name == "cmd":
            self._cmd(words, depth)
        elif name in {"start-process", "saps"} or (name == "start" and self.windows):
            return self._start(name, words, command)
        elif (name == "call" and self.windows) or (name == "." and self.shell == "powershell"):
            return words[1:]  # cmd's call and PowerShell's dot-sourcing run the next word
        elif name in {"iex", "invoke-expression"}:
            self.text(" ".join(word for word in words[1:] if not _parameter(word, "-command", 2)), depth + 1,
                      shell="powershell")
        elif name == "set" and self.shell == "cmd":
            self._declare(words[1:])
        elif name == "join-path":  # the path it makes, like echo's argument in $(echo ~/x)
            parts = [part for word in words[1:] if not word.startswith("-") for part in word.split(",") if part]
            if parts:
                self.path(os.path.join(*parts))
        elif name == "forfiles" and self.windows:
            self._forfiles(words, depth)
        elif name == "busybox":
            return words[1:]
        elif name == "eval":
            self.text(" ".join(words[1:]), depth + 1)
        elif name == "env":
            return self._env(words, depth)
        elif name == "command":
            rest = _after_options(words, frozenset())
            options = words[1 : len(words) - len(rest)]
            if not any(option.startswith("-") and set(option[1:]) & {"v", "V"} for option in options):
                return rest  # command -v and -V only look a name up
        elif name == "watch":
            rest = _after_options(words, frozenset({"-n", "--interval"}))
            options = words[1 : len(words) - len(rest)]
            if any(option == "--exec" or (option[:1] == "-" and option[:2] != "--" and "x" in option)
                   for option in options):
                return rest
            self.text(" ".join(rest), depth + 1)  # watch runs its arguments through sh -c
        elif name in {"su", "runuser"}:
            for index, word in enumerate(words[:-1]):
                if word in {"-c", "--command"}:
                    self.text(words[index + 1], depth + 1)
        elif name in _WRAPPERS:
            values, positionals = _WRAPPERS[name]
            return _after_options(words, values)[positionals:]
        elif name in {"find", "gfind"}:
            self._find(words, depth)
        elif name in {"fd", "fdfind"}:
            self._fd(words, depth)
        elif _PYTHON.fullmatch(name):
            return self._python(name, words, command, source, depth)
        elif name in {"uvx", "uv", "pipx", *_RUN_VALUES}:
            return self._runner(name, words)
        elif name in _INLINE_OPTIONS or name in _AWKS:
            self._inline(name, words, depth)
        else:
            reach = _walk_reach(name, words[1:], windows=self.windows)
            # dir /s and gci -Recurse search a file name or wildcard in the folder above it
            search = self.windows and reach is not None and reach[1] is None and name in _WINDOWS_SEARCHES
            for target in reach[0] if reach else ():
                self.path(target, reach[1], hidden=reach[2], search=search)
        return None

    def _declare(self, words: list[str]) -> None:
        for word in words:
            if _ASSIGNMENT.fullmatch(word) and len(self.variables) < 64:
                name, _, value = word.partition("=")
                name = name.rstrip("+")
                self.variables[name.casefold() if self.windows else name] = value

    def _chdir(self, target: str) -> None:
        # Relative paths resolve against the request's directory and the
        # directory the latest `cd` moved to: either may be in effect.
        text = self._expand(target)
        if text and os.name == "nt":
            text = _windows_local(text, posix_shell=not self.windows)
        if not text:
            return
        folder = os.path.join(self.cwds[-1], text)
        if os.name == "nt" and _windows_local(folder, posix_shell=False) is None:
            return  # a network folder is never opened
        try:
            folder = os.path.realpath(folder)
        except (OSError, ValueError):
            pass
        self.cwds = [self.cwds[0], folder]

    def _env(self, words: list[str], depth: int) -> list[str] | None:
        i = 1
        while i < len(words):
            word = words[i]
            if word == "--":
                return words[i + 1 :]
            if word in {"-S", "--split-string"} or word.startswith(("-S", "--split-string=")):
                # env -S splits one argument into the command and its arguments
                split = word.partition("=")[2] if word.startswith("--") else word[2:]
                rest = words[i + 1 :]
                if not split and rest:
                    split, rest = rest[0], rest[1:]
                try:
                    return shlex.split(split) + rest
                except ValueError:
                    self._lexical(split)
                    return None
            if word in {"-u", "--unset", "-C", "--chdir", "-P", "-a", "--argv0"}:
                if word in {"-C", "--chdir"} and i + 1 < len(words):
                    self._chdir(words[i + 1])
                i += 2
            elif word.startswith("--chdir="):
                self._chdir(word.partition("=")[2])
                i += 1
            elif word.startswith("-") or _ASSIGNMENT.fullmatch(word):
                i += 1
            else:
                break
        return words[i:]

    def _shell(self, name: str, words: list[str], command: _Command, source: _Command | None, depth: int) -> None:
        values = {"-o", "+o", "-O", "+O", "--rcfile", "--init-file"}
        if name == "fish":
            values |= {"-d", "--debug", "--debug-output", "--features", "-p", "--profile"}
        i, payload, stdin = 1, False, False
        while i < len(words):
            word = words[i]
            if word in {"-", "--"}:
                i += 1
                break
            if name == "fish" and (word in {"-c", "--command", "-C", "--init-command"}
                                   or word.startswith(("--command=", "--init-command="))):
                inline = "=" in word
                if inline or i + 1 < len(words):
                    self.text(word.partition("=")[2] if inline else words[i + 1], depth + 1, shell="posix")
                payload = True
                i += 1 if inline else 2
                continue
            if word in values:
                i += 2
                continue
            if word[:1] in {"-", "+"} and len(word) > 1:
                if name != "fish" and word[:2] != "--":
                    payload = payload or "c" in word[1:]
                    stdin = stdin or "s" in word[1:]
                i += 1
                continue
            break
        operands = words[i:]
        if payload:
            if name != "fish" and operands:
                self.text(operands[0], depth + 1, shell="posix")
            return
        if operands and not stdin:
            return  # the shell runs a script file
        for text in self._stdin(command, source):
            self.text(text, depth + 1, shell="posix")

    def _powershell(
        self, name: str, words: list[str], command: _Command, source: _Command | None, depth: int,
    ) -> None:
        """powershell and pwsh: check their -Command, -CommandWithArgs or -EncodedCommand text as PowerShell."""
        args, i = words[1:], 0
        while i < len(args):
            option, colon, inline = args[i].partition(":")
            key = option.casefold()
            if key.startswith("/") and len(key) > 1:  # -c may be written /c or --c
                key = "-" + key[1:]
            elif key.startswith("--") and len(key) > 2:
                key = key[1:]
            if not key.startswith("-") or key == "-":
                if name == "powershell":  # Windows PowerShell runs its remaining arguments as a command
                    self.text(" ".join(args[i:]), depth + 1, shell="powershell")
                return  # pwsh runs a script file
            value = inline if colon else (args[i + 1] if i + 1 < len(args) else "")
            if key == "-c" or _parameter(key, "-command", 4):
                text = " ".join([inline, *args[i + 1 :]] if colon else args[i + 1 :])
                for payload in self._stdin(command, source) if text.strip() == "-" else [text]:
                    self.text(payload, depth + 1, shell="powershell")
                return
            if key in {"-cwa", "-commandwithargs"}:
                self.text(value, depth + 1, shell="powershell")
                return
            if key in {"-e", "-ec"} or _parameter(key, "-encodedcommand", 3):
                try:
                    self.text(base64.b64decode(value).decode("utf-16-le"), depth + 1, shell="powershell")
                except (ValueError, UnicodeDecodeError):  # not base64 of UTF-16 text: PowerShell refuses it too
                    pass
                return
            if key == "-f" or _parameter(key, "-file", 3):
                return  # a script file
            if key == "-wd" or _parameter(key, "-workingdirectory", 3):
                self._chdir(value)
            takes_value = key in _POWERSHELL_VALUES or any(_parameter(key, full, 4) for full in _POWERSHELL_VALUES)
            i += 1 if colon or not takes_value else 2

    def _cmd(self, words: list[str], depth: int) -> None:
        """cmd /c, /k or /r: the rest of the line is cmd text."""
        for index, word in enumerate(words[1:], start=1):
            switch = word.casefold()
            if switch.startswith(("/c", "/k", "/r")):
                rest = ([word[2:]] if word[2:] else []) + words[index + 1 :]
                if len(rest) == 1 and _runs_bello_head(rest[0]):  # cmd /c "C:\Program Files\...\bello.exe"
                    self.runs_bello = True
                    return
                # One quoted argument is the whole command line; of several, the quoted ones stay quoted.
                payload = rest[0] if len(rest) == 1 else " ".join(
                    f'"{part}"' if not part or re.search(r"[\s&|<>()^]", part) else part for part in rest)
                self.text(payload, depth + 1, shell="cmd")
                return
            if not switch.startswith("/"):
                return

    def _start(self, name: str, words: list[str], command: _Command) -> list[str] | None:
        """cmd's start and Start-Process (saps, PowerShell's start): the program they start, then its arguments."""
        program: str | None = None
        arguments: list[str] = []
        if self.shell == "cmd" and name == "start":
            quoted = command.quoted[len(command.quoted) - len(words) :] if len(command.quoted) >= len(words) else []
            i, titled = 1, False
            while i < len(words):
                key = words[i].casefold()
                if key.startswith("/") and len(key) > 1:
                    i += 2 if key in {"/d", "/node", "/affinity"} else 1
                elif quoted[i : i + 1] == [True] and not titled:  # its first quoted argument is the window's title
                    titled, i = True, i + 1
                else:
                    program, arguments = words[i], words[i + 1 :]
                    break
        else:
            quoted = command.quoted[len(command.quoted) - len(words) :] if len(command.quoted) >= len(words) else []
            positional: list[str] = []
            i = 1
            while i < len(words):
                option, colon, inline = words[i].partition(":")
                key = option.casefold()
                if not key.startswith("-") or len(key) < 2 or quoted[i : i + 1] == [True]:  # '-m x' is an argument
                    positional.append(words[i])
                    i += 1
                    continue
                value = inline if colon else (words[i + 1] if i + 1 < len(words) else "")
                step = 1 if colon else 2
                if key in {"-path", "-pspath", "-lp"} or _parameter(key, "-filepath", 2):
                    program = value
                elif key == "-args" or _parameter(key, "-argumentlist", 2):
                    while value.endswith(",") and i + step < len(words):  # an array: '-a', 'b'
                        value += words[i + step]
                        step += 1
                    arguments.extend(part for part in re.split(r"[\s,]+", value) if part)
                elif not any(_parameter(key, full, 3) for full in _START_VALUES):
                    step = 1  # a switch such as -Wait or -NoNewWindow
                i += step
            if program is None and positional:
                program, positional = positional[0], positional[1:]
            arguments.extend(part for value in positional for part in re.split(r"[\s,]+", value) if part)
        if program is None or _URL.match(program) or program.casefold().startswith(("www.", "mailto:")):
            return None  # a web page opens in the browser
        return [program, *arguments]

    def _forfiles(self, words: list[str], depth: int) -> None:
        """forfiles lists its /p folder (walks it with /s) and runs its /c command as cmd text."""
        folder, recursive, run = ".", False, None
        i = 1
        while i < len(words):
            key = words[i].casefold()
            if key in {"/p", "/m", "/c", "/d"} and i + 1 < len(words):
                folder = words[i + 1] if key == "/p" else folder
                run = words[i + 1] if key == "/c" else run
                i += 2
                continue
            recursive = recursive or key == "/s"
            i += 1
        self.path(folder, None if recursive else 1)
        if run:
            self.text(run, depth + 1, shell="cmd")

    def _cmd_for(self, words: list[str]) -> None:
        """cmd's for /r [folder] %v in (...): walks the folder, or the current one."""
        for index, word in enumerate(words[:-1]):
            if word.casefold() == "/r":
                following = words[index + 1]
                self.path("." if re.fullmatch(r"%%?[A-Za-z]", following) else following, None)  # %f is the variable
                return

    def _stdin(self, command: _Command, source: _Command | None) -> list[str]:
        """Text a command reads as its program: here-documents and an echoed pipe."""
        texts = list(command.stdin)
        if source is not None:
            texts.extend(source.stdin)
            if source.words and _executable_basename(source.words[0]) in {"echo", "printf"}:
                arguments = [word for word in source.words[1:] if not re.fullmatch(r"-[neE]+", word)]
                texts.append(" ".join(arguments).replace("\\n", "\n"))
        return texts

    def _python(
        self, name: str, words: list[str], command: _Command, source: _Command | None, depth: int,
    ) -> list[str] | None:
        args = words[1:]
        if name == "py" and args and re.fullmatch(r"-(?:\d[\w.-]*|V:\S+)", args[0]):
            args = args[1:]
        i = 0
        while i < len(args):
            arg = args[i]
            if arg == "--":
                i += 1
                break
            if not arg.startswith("-") or arg == "-":
                break
            if arg.startswith("--"):
                i += 2 if arg == "--check-hash-based-pycs" else 1
                continue
            for index, char in enumerate(arg[1:], start=1):
                if char in "cm":
                    value, rest = arg[index + 1 :], args[i + 1 :]
                    if not value:
                        value, rest = (rest[0], rest[1:]) if rest else ("", [])
                    if char == "c":
                        self._code(value, depth, python=True)
                        return None
                    if value == "supervisor" or value.startswith("supervisor."):
                        self.runs_bello = True
                        return None
                    return [value, *rest] if value in {"pipx", "uv"} else None
                if char in "WX":
                    i += index == len(arg) - 1
                    break
            i += 1
        script = args[i] if i < len(args) else "-"
        if script == "-":
            for text in self._stdin(command, source):
                self._code(text, depth, python=True)
        elif (_runs_bello_head(script) or _executable_basename(script) == "bello_delegate.py"
              or Path(script).parts[-2:] == ("supervisor", "main.py")):
            self.runs_bello = True
        return None

    def _runner(self, name: str, words: list[str]) -> list[str] | None:
        """Follow uvx, uv run, pipx run and similar runners to the program they start."""
        if name == "uvx":
            return self._tool(words[1:], _UV_VALUES, "--from")
        if name == "uv":
            args = _after_options(words, _UV_VALUES)
            if args[:2] == ["tool", "run"]:
                return self._tool(args[2:], _UV_VALUES, "--from")
            return self._environment(args[1:], _UV_VALUES) if args[:1] == ["run"] else None
        if name == "pipx":
            args = _after_options(words, _PIPX_VALUES)
            return self._tool(args[1:], _PIPX_VALUES, "--spec") if args[:1] == ["run"] else None
        values = _RUN_VALUES[name]
        args = _after_options(words, values)
        return self._environment(args[1:], values) if args[:1] in (["run"], ["exec"]) else None

    def _tool(self, args: list[str], values: frozenset[str], source_option: str) -> list[str] | None:
        i = 0
        while i < len(args):
            arg = args[i]
            if arg == "--":
                i += 1
                break
            if not arg.startswith("-"):
                break
            option, equals, value = arg.partition("=")
            if option == source_option:
                spec = value if equals else (args[i + 1] if i + 1 < len(args) else "")
                if _names_bello_package(spec):
                    self.runs_bello = True
                    return None
            i += 1 if equals or option not in values else 2
        if i >= len(args):
            return None
        program = re.split(r"[\[<>=!~@;]", args[i], maxsplit=1)[0] or args[i]
        return [program, *args[i + 1 :]]

    def _environment(self, args: list[str], values: frozenset[str]) -> list[str] | None:
        i = 0
        while i < len(args):
            arg = args[i]
            if arg == "--":
                i += 1
                break
            if not arg.startswith("-"):
                break
            option, equals, value = arg.partition("=")
            if option in {"-m", "--module"}:
                module = value if equals else (args[i + 1] if i + 1 < len(args) else "")
                if module == "supervisor" or module.startswith("supervisor."):
                    self.runs_bello = True
                return None
            i += 1 if equals or option not in values else 2
        return args[i:] or None

    def _inline(self, name: str, words: list[str], depth: int) -> None:
        if name in _AWKS:
            operands, options = _operands(words[1:], frozenset({"-F", "-v", "-f", "--file", "--assign",
                                                                  "--field-separator"}))
            if operands and not any(option.partition("=")[0] in {"-f", "--file"} for option in options):
                self._code(operands[0], depth)
            return
        options = _INLINE_OPTIONS[name]
        for index, word in enumerate(words[1:], start=1):
            option, equals, value = word.partition("=")
            if word in options and index + 1 < len(words):
                self._code(words[index + 1], depth)
            elif equals and option in options and option.startswith("--"):
                self._code(value, depth)

    def _code(self, code: str, depth: int, *, python: bool = False) -> None:
        """Check a program given as text, e.g. python -c or node -e."""
        if self.found or not code:
            return
        if (python and _PYTHON_IMPORTS_BELLO.search(code)) or _INLINE_RUN.search(code):
            self.runs_bello = True
            return
        for spawned in _python_spawned(code) if python else ():
            if isinstance(spawned, str):
                self.text(spawned, depth + 1)
            else:
                self._invoke(list(spawned), _Command(), None, depth + 1)
            if self.found:
                return
        for match in _EMBEDDED_PATH.finditer(code):
            self.path(match.group(1), depth=1)
        if not self.found and _mentions_plugin(_without_workspace(code, self.workspace_path)):
            self.reads_plugin = True

    def _find(self, words: list[str], depth: int) -> None:
        args, i, targets = words[1:], 0, []
        while i < len(args) and (args[i] in {"-H", "-L", "-P", "-E", "-X", "-d", "-s", "-x", "-f", "-D"}
                                 or re.fullmatch(r"-O\d", args[i])):
            if args[i] in {"-f", "-D"}:
                if args[i] == "-f" and i + 1 < len(args):
                    targets.append(args[i + 1])  # BSD find -f names a starting path
                i += 1
            i += 1
        while i < len(args) and not args[i].startswith("-") and args[i] not in {"(", "!", ")"}:
            targets.append(args[i])
            i += 1
        expression = args[i:]
        limit = None
        for index, word in enumerate(expression[:-1]):
            if word == "-maxdepth":
                limit = int(expression[index + 1]) if expression[index + 1].isdecimal() else None
        for target in targets or ["."]:
            self.path(target, limit)
        index = 0
        while index < len(expression):  # -exec and friends run a command per match
            if expression[index] in {"-exec", "-execdir", "-ok", "-okdir"}:
                end = index + 1
                while end < len(expression) and expression[end] not in {";", "+"}:
                    end += 1
                self._invoke(expression[index + 1 : end], _Command(), None, depth + 1)
                index = end
            index += 1

    def _fd(self, words: list[str], depth: int) -> None:
        args = words[1:]
        run = next((index for index, word in enumerate(args) if word in {"-x", "-X", "--exec", "--exec-batch"}), None)
        if run is not None:
            self._invoke(args[run + 1 :], _Command(), None, depth + 1)
            args = args[:run]
        operands, options = _operands(args, _FD_VALUES)
        targets = operands[1:] + [option.partition("=")[2] for option in options
                                  if option.partition("=")[0] in {"--search-path", "--base-directory"}]
        limit = _depth(options, "-d", "--max-depth", "--exact-depth")
        hidden = _flag(options, "Hu", "--hidden", "--unrestricted")
        for target in targets or ["."]:
            self.path(target, limit, hidden=hidden)


def _runs_bello_head(head: str) -> bool:
    name = _executable_basename(head)
    name = name[:-4] if name.endswith(".ps1") else name
    if name in _BELLO_COMMANDS or name == "bello_delegate.py":
        return True
    # "$(which bello)", "$(command -v bello)" and the like name Bello's executable
    return ("$(" in head or "`" in head) and re.search(r"(?<![\w.-])bello(?![\w.-])", head, re.I) is not None


def _names_bello_package(spec: str) -> bool:
    text = spec.strip().strip("'\"")
    if re.split(r"[\[<>=!~@;\s]", text, maxsplit=1)[0].casefold() == BELLO_PLUGIN_NAME:
        return True
    # a repository or path, e.g. git+https://example.com/bello.git@main
    tail = re.split(r"[#@]", text)[0].rstrip("/").rsplit("/", 1)[-1]
    return re.sub(r"\.git$", "", tail, flags=re.I).casefold() == BELLO_PLUGIN_NAME or "egg=bello" in text.casefold()


def _mentions_plugin(text: str) -> bool:
    """Lexically: a Codex or Claude configuration home, its plugins or skills, and Bello."""
    homes = [mark.group(0).casefold() for mark in _CONFIG_HOME_MARK.finditer(text)]
    return (any(home not in {".claude-plugin", ".codex-plugin"} for home in homes)
            and re.search(r"\b(?:plugins|skills)\b", text, re.I) is not None
            and re.search(r"\bbello(?:\b|[-_])", text, re.I) is not None)


def _python_spawned(code: str) -> list[str | tuple[str, ...]]:
    """String and argument-list arguments of calls that start a process."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return []
    spawned: list[str | tuple[str, ...]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        name = function.attr if isinstance(function, ast.Attribute) else getattr(function, "id", "")
        if name not in _SPAWNERS and not name.startswith(("exec", "spawn", "posix_spawn")):
            continue
        for value in (*node.args, *(keyword.value for keyword in node.keywords)):
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                spawned.append(value.value)
            elif isinstance(value, (ast.List, ast.Tuple)) and value.elts and all(
                isinstance(item, ast.Constant) and isinstance(item.value, str) for item in value.elts
            ):
                spawned.append(tuple(item.value for item in value.elts))
    return spawned


def _after_options(words: list[str], values: frozenset[str]) -> list[str]:
    """The words after a program's leading options (``values`` take a separate value)."""
    i = 1
    while i < len(words):
        word = words[i]
        if word == "--":
            return words[i + 1 :]
        if not word.startswith("-") or word == "-":
            break
        if word in values:
            i += 2
            continue
        if not word.startswith("--"):
            for index, char in enumerate(word[1:], start=1):
                if "-" + char in values:
                    i += index == len(word) - 1
                    break
        i += 1
    return words[i:]


def _operands(args: list[str], values: frozenset[str]) -> tuple[list[str], list[str]]:
    """Operands and options of a command; an option taking a value becomes ``-x=value``."""
    operands: list[str] = []
    options: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            operands.extend(args[i + 1 :])
            break
        if not arg.startswith("-") or arg == "-":
            operands.append(arg)
        elif "=" not in arg and i + 1 < len(args) and (
            arg in values or (arg[:2] != "--" and len(arg) > 2 and "-" + arg[-1] in values)
        ):
            options.append(f"{arg}={args[i + 1]}")
            i += 1
        else:
            options.append(arg)
        i += 1
    return operands, options


def _flag(options: list[str], letters: str, *names: str) -> bool:
    for option in options:
        if option in names:
            return True
        if option[:2] != "--" and "=" not in option and set(option[1:]) & set(letters):
            return True
    return False


def _given(options: list[str], *names: str) -> bool:
    return any(option.partition("=")[0] in names for option in options)


def _depth(options: list[str], *names: str) -> int | None:
    limit = None
    for option in options:
        name, equals, value = option.partition("=")
        if name in names and equals:
            if not value.isdecimal():
                return None
            limit = int(value) if limit is None else min(limit, int(value))
    return limit


def _walk_reach(name: str, args: list[str], *, windows: bool = False) -> tuple[list[str], int | None, bool] | None:
    """What a listing or recursive command reads: its directories, how deep (None: no limit) and
    whether it enters dot-folders on the way. With ``windows`` ls, dir, cp and tree are PowerShell's or cmd's,
    which enter dot-folders."""
    if name in {"get-childitem", "gci"} or (windows and name in {"ls", "dir"}):
        return _child_items(args)
    if name in {"copy-item", "cpi"} or (windows and name in {"cp", "copy"}):
        return _copy_items(args)
    if name == "compress-archive":
        sources, positional = _powershell_paths(args, ("-destinationpath", "-compressionlevel"))
        return sources or positional[:1], None, True
    if windows and name == "tree":
        return [arg for arg in args if not arg.startswith("/")] or ["."], None, True
    if windows and name == "findstr":
        switches = [arg.casefold() for arg in args if arg.startswith("/")]
        operands = [arg for arg in args if not arg.startswith("/")]
        if not any(switch.startswith(("/c:", "/g:")) for switch in switches):
            operands = operands[1:]  # the first operand is the search string
        if not any(re.fullmatch(r"/[a-z]+", switch) and "s" in switch for switch in switches):  # /s, /spin
            return None
        return [os.path.dirname(spec) or "." for spec in operands] or ["."], None, True
    if windows and name == "where":
        folders = [args[index + 1] for index, arg in enumerate(args[:-1]) if arg.casefold() == "/r"]
        return (folders, None, True) if folders else None
    if windows and name == "xcopy":
        switches = {part for arg in args for part in _cmd_switches(arg) or ()}
        source = [arg for arg in args if _cmd_switches(arg) is None][:1]
        return source, None if switches & {"s", "e"} else 1, True
    if windows and name == "robocopy":
        switches = {arg.casefold() for arg in args if arg.startswith("/")}
        source = [arg for arg in args if not arg.startswith("/")][:1]
        if not switches & {"/s", "/e", "/mir"}:
            return source, 1, True
        levels = [switch[5:] for switch in switches if switch.startswith("/lev:") and switch[5:].isdecimal()]
        return source, min(map(int, levels)) if levels else None, True
    if name in {"ls", "gls", "dir", "vdir"}:
        operands, options = _operands(args, _LS_VALUES)
        hidden = _flag(options, "aA", "--all", "--almost-all")
        return operands or ["."], None if _flag(options, "R", "--recursive") else 1, hidden
    if name in {"tree", "eza", "exa", "lsd"}:
        operands, options = _operands(args, _TREE_VALUES)
        hidden = _flag(options, "aA", "--all", "--almost-all")
        if name != "tree" and not _flag(options, "RT", "--recursive", "--tree"):
            return operands or ["."], 1, hidden
        return operands or ["."], _depth(options, "-L", "--level", "--depth"), hidden
    if name in {"du", "gdu", "dust", "ncdu"}:
        return _operands(args, _DU_VALUES)[0] or ["."], None, True
    if name in {"grep", "egrep", "fgrep", "ggrep", "zgrep", "rgrep", "ugrep"}:
        operands, options = _operands(args, _GREP_VALUES)
        if not (name == "rgrep" or _flag(options, "rR", "--recursive", "--dereference-recursive")
                or any(option in {"-d=recurse", "--directories=recurse"} for option in options)):
            return None
        return (operands if _given(options, "-e", "-f", "--regexp", "--file") else operands[1:]) or ["."], None, True
    if name in _SEARCHES:
        values, patternless, depths = _SEARCHES[name]
        operands, options = _operands(args, values)
        targets = operands if _given(options, *patternless) else operands[1:]
        # rg and ag skip dot-folders unless asked (rg: --hidden, -. or -uu; ag: --hidden or -u)
        flags = [option.partition("=")[0] for option in options if option[:2] != "--"]
        hidden = name in {"ack", "ack-grep"} or _given(options, "--hidden", "--unrestricted") or any(
            "." in flag or flag.count("u") >= (2 if name == "rg" else 1) for flag in flags)
        return targets or ["."], _depth(options, *depths), hidden
    if name in _COPIES:
        values, letters, names = _COPIES[name]
        operands, options = _operands(args, values)
        if letters is not None and not _flag(options, letters, *names):
            return None
        sources = operands if _given(options, "-t", "--target-directory") else operands[:-1]
        return [source for source in sources if not re.match(r"[\w.@-]+:", source)], None, True
    if name in {"tar", "gtar", "bsdtar"}:
        bundle = args[0] if args and re.fullmatch(r"[A-Za-z]+", args[0]) else ""
        operands, options = _operands(args[1:] if bundle else args, _TAR_VALUES)
        letters = bundle + "".join(option.partition("=")[0][1:] for option in options if option[:2] != "--")
        if not (set(letters) & set("cru") or _given(options, "--create", "--append", "--update")):
            return None
        directories = [option.partition("=")[2] for option in options
                       if option.partition("=")[0] in {"-C", "--directory"}]
        if directories:  # operands are read from the -C folder
            operands = [operand if os.path.isabs(operand) or operand.startswith(("~", "$", "%"))
                        else os.path.join(directories[-1], operand) for operand in operands]
        return operands, None, True
    if name == "zip":
        operands, options = _operands(args, frozenset({"-b", "-n", "-t", "-tt", "-P", "-Z", "-O", "--out"}))
        return (operands[1:], None, True) if _flag(options, "rR", "--recurse-paths") else None
    if name in {"7z", "7za", "7zz"}:
        operands = _operands(args, frozenset())[0]
        return (operands[2:], None, True) if operands[:1] == ["a"] else None
    if name in {"diff", "gdiff"}:
        operands, options = _operands(args, frozenset({"-x", "-X", "--exclude", "--exclude-from", "-I", "-U",
                                                       "-C", "-F", "--label", "-W", "--width"}))
        return (operands, None, True) if _flag(options, "r", "--recursive") else None
    return None


def _parameter(word: str, full: str, minimum: int) -> bool:
    """Whether ``word`` names PowerShell parameter ``full``: any case, ``minimum`` or more of its letters."""
    key = word.casefold().partition(":")[0]
    return len(key) >= minimum and full.startswith(key)


def _powershell_paths(args: list[str], values: tuple[str, ...], minimum: int = 2) -> tuple[list[str], list[str]]:
    """A cmdlet's -Path and -LiteralPath values and its positional arguments (arrays split at commas);
    ``values`` are the other parameters that take a value, named by ``minimum`` or more letters."""
    paths: list[str] = []
    positional: list[str] = []
    i = 0
    while i < len(args):
        option, colon, inline = args[i].partition(":")
        key = option.casefold()
        if not key.startswith("-") or len(key) < 2:
            positional.extend(part for part in args[i].split(",") if part)
            i += 1
            continue
        value = inline if colon else (args[i + 1] if i + 1 < len(args) else "")
        if key in {"-lp", "-pspath"} or _parameter(key, "-path", 2) or _parameter(key, "-literalpath", 2):
            paths.extend(part for part in value.split(",") if part)
        elif not (key in _COMMON_ALIASES or any(_parameter(key, full, minimum) for full in (*values, *_COMMON_VALUES))):
            i += 1  # a switch
            continue
        i += 1 if colon else 2
    return paths, positional


def _cmd_switches(word: str) -> list[str] | None:
    """cmd switches written in one word, e.g. "/s/b" -> ["s", "b"]; None for a path such as /Users."""
    parts = word[1:].casefold().split("/") if word.startswith("/") and len(word) > 1 else []
    if parts and all(re.fullmatch(r"[a-z0-9?](?:-?[a-z0-9])?(?::\S*)?", part) for part in parts):
        return parts
    return None


def _child_items(args: list[str]) -> tuple[list[str], int | None, bool]:
    """Get-ChildItem (gci, and ls and dir in PowerShell) and cmd's dir: what they list, how deep."""
    kept = [arg for arg in args if _cmd_switches(arg) is None]
    recursive = "s" in {part for arg in args for part in _cmd_switches(arg) or ()}  # dir /s, /s/b
    depth: int | None = None
    for index, arg in enumerate(kept):
        option, colon, inline = arg.partition(":")
        if _parameter(option, "-recurse", 2):  # -r; -s is -System
            recursive = True
        elif _parameter(option, "-depth", 3):  # -Depth n lists n folders below the path's own entries
            value = inline if colon else (kept[index + 1] if index + 1 < len(kept) else "")
            recursive, depth = True, int(value) + 1 if value.isdecimal() else None
    paths, positional = _powershell_paths(kept, ("-depth", "-filter", "-include", "-exclude", "-attributes"), 3)
    targets = paths + positional or ["."]
    return (targets, depth, True) if recursive else (targets, 1, True)


def _copy_items(args: list[str]) -> tuple[list[str], int | None, bool] | None:
    """Copy-Item (cpi, and cp and copy in PowerShell): with -Recurse, the sources it walks."""
    if not any(_parameter(arg, "-recurse", 2) for arg in args):
        return None  # without -Recurse a folder is copied without what it holds
    paths, positional = _powershell_paths(
        args, ("-destination", "-filter", "-include", "-exclude", "-credential", "-tosession", "-fromsession"))
    return paths or (positional[:-1] if len(positional) > 1 else positional), None, True


def _windows_local(text: str, *, posix_shell: bool) -> str | None:
    r"""A Windows path as the file system names it; None for a network path, which this check never opens.

    \\?\C:\x and \\.\C:\x name C:\x, and so do a POSIX shell's /c/x, /cygdrive/c/x and /mnt/c/x.
    """
    if len(text) >= 2 and text[0] in "\\/" and text[1] in "\\/":
        if text[2:3] in {"?", "."} and text[3:4] in {"\\", "/"}:
            rest = text[4:]
            return None if rest[:4].casefold() in {"unc\\", "unc/"} else rest
        return None
    if posix_shell:
        match = re.match(r"/(?:cygdrive/|mnt/)?([A-Za-z])(?=/|$)", text)
        if match:
            return match.group(1) + ":\\" + text[match.end() :].lstrip("/")
    return text


def _braces(text: str, limit: int = 64) -> list[str]:
    match = re.search(r"\{([^{}]*,[^{}]*)\}", text)
    if match is None:
        return [text]
    expanded: list[str] = []
    for alternative in match.group(1).split(","):
        expanded.extend(_braces(text[: match.start()] + alternative + text[match.end() :], limit))
        if len(expanded) >= limit:
            break
    return expanded[:limit]


def _fold(parts: Iterable[str]) -> tuple[str, ...]:
    return tuple(part.casefold() for part in parts) if _CASELESS else tuple(parts)


def _identity(path: str) -> tuple[int, int] | None:
    try:
        metadata = os.stat(path)
    except (OSError, ValueError):
        return None
    return metadata.st_dev, metadata.st_ino


class _PathInfo:
    """A resolved candidate path, or a glob pattern whose literal prefix is resolved."""

    def __init__(self, path: str, *, dot_globs: bool = False) -> None:
        self.path = path
        self.dot_globs = dot_globs  # its wildcards match a leading dot (PowerShell, cmd)
        self.parts = _fold(Path(path).parts)
        self.pattern = bool(_GLOB.search(path))
        literal = next((index for index, part in enumerate(self.parts) if _GLOB.search(part)), len(self.parts))
        self.literal_parts = self.parts[:literal]
        self._identities: list[tuple[int, int] | None] | None = None

    def identities(self) -> list[tuple[int, int] | None]:
        """The identity of the path and of each of its parents (None where it cannot be read)."""
        if self._identities is None:
            path = Path(self.path)
            self._identities = [] if self.pattern else [_identity(str(item)) for item in (path, *path.parents)]
        return self._identities or [None]


@dataclass(frozen=True)
class _Root:
    """A protected folder: one of Bello's plugin or skill locations."""

    path: str
    parts: tuple[str, ...]
    identity: tuple[int, int] | None
    above: dict[tuple[int, int], int]  # identities of its parents and how many levels up

    @classmethod
    def at(cls, location: Path) -> _Root:
        path = os.path.realpath(location)
        above: dict[tuple[int, int], int] = {}
        for level, parent in enumerate(Path(path).parents, start=1):
            identity = _identity(str(parent))
            if identity is not None:
                above.setdefault(identity, level)
        return cls(path, _fold(Path(path).parts), _identity(path), above)

    def relation(self, info: _PathInfo) -> int | None:
        """0 when ``info`` is this folder or inside it; n when the folder is n levels below it; else None."""
        if info.pattern:
            for index, part in enumerate(info.parts):
                if part == "**" or index >= len(self.parts):
                    return 0
                name = self.parts[index]
                if name.startswith(".") and not part.startswith(".") and _GLOB.search(part) and not info.dot_globs:
                    return None  # a POSIX shell's glob does not match a leading dot
                if not fnmatchcase(name, part):
                    return None
            return len(self.parts) - len(info.parts)
        if info.parts[: len(self.parts)] == self.parts:
            return 0
        if self.parts[: len(info.parts)] == info.parts:
            return len(self.parts) - len(info.parts)
        identities = info.identities()
        if self.identity is not None and self.identity in identities:
            return 0  # the same folder under another spelling
        if identities[0] is not None and identities[0] in self.above:
            return self.above[identities[0]]
        return None

    def hidden_below(self, info: _PathInfo) -> bool:
        """Whether a dot-folder lies between ``info`` and this folder (False when unknown)."""
        if info.pattern or self.parts[: len(info.parts)] == info.parts:
            return any(part.startswith(".") for part in self.parts[len(info.parts):])
        return False


def _config_homes() -> list[Path]:
    """The user's Codex homes, Codex's user skills folder and Claude configuration folders that exist."""
    home = Path(os.path.expanduser("~"))
    candidates = [Path(value).expanduser() for value in (os.environ.get("CODEX_HOME"),
                                                          os.environ.get("CLAUDE_CONFIG_DIR")) if value]
    candidates.extend((home / ".codex", home / ".agents"))
    try:
        candidates.extend(sorted(home.glob(".claude*")))
    except OSError:
        pass
    homes: dict[str, Path] = {}
    for candidate in candidates:
        try:
            if candidate.is_dir():
                homes.setdefault(os.path.realpath(candidate), candidate)
        except OSError:
            continue
    return list(homes.values())


def _bello_locations(home: Path) -> list[Path]:
    """Bello's plugin and skill folders in one configuration home."""
    locations = list(find_bello_plugin(home).directories)
    # Claude's marketplace clones, and the ones Codex keeps in .tmp
    for marketplaces in (home / "plugins" / "marketplaces", home / ".tmp" / "marketplaces"):
        for marketplace in _directories(marketplaces):
            if _holds_bello(marketplace):
                locations.append(marketplace)
    pending, budget = [(home / "skills", 0)], 2_000
    while pending and budget > 0:
        directory, level = pending.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue
        budget -= len(entries)
        for entry in entries:
            name = entry.name.casefold()
            if name == BELLO_PLUGIN_NAME or name.startswith(BELLO_PLUGIN_NAME + "-"):
                locations.append(Path(entry.path))
            elif level < 2 and entry.is_dir(follow_symlinks=False):
                pending.append((Path(entry.path), level + 1))
    return locations


def _holds_bello(marketplace: Path) -> bool:
    """Whether a Claude plugin marketplace holds Bello's plugin."""
    if _names_bello(marketplace) or any(
        plugin.name == BELLO_PLUGIN_NAME or _names_bello(plugin) for plugin in _directories(marketplace / "plugins")
    ):
        return True
    path = marketplace / ".claude-plugin" / "marketplace.json"
    try:
        if not path.is_file():  # never block on a FIFO or read a folder
            return False
        manifest = json.loads(path.read_text(encoding="utf-8"))
        listed = manifest.get("plugins")
    except (OSError, ValueError, RecursionError, AttributeError):
        return False
    return isinstance(listed, list) and any(
        isinstance(plugin, dict) and plugin.get("name") == BELLO_PLUGIN_NAME for plugin in listed
    )

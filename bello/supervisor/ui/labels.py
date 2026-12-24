"""Every plain-words title on the run map comes from this module.

Titles are written from recorded data by fixed rules; nothing here calls a
model. Each function returns a :class:`Label` that records which rule produced
the title (``source``), so an optional rewriting step can later replace titles
from one source without touching the map builder.

Sources:

* ``template:<rule>``: a fixed sentence filled with recorded values;
* ``message``: the agent's own words (its message, shortened);
* ``task``: the first heading of the task file;
* ``command``: the shortened command line.
"""
from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass
from urllib.parse import urlparse

TITLE_LIMIT = 96


@dataclass(frozen=True)
class Label:
    title: str
    source: str

    def as_dict(self) -> dict[str, str]:
        return {"title": self.title, "source": self.source}


_MARKDOWN = re.compile(r"(\*\*|__|`)")
# *word* and _word_ emphasis; intraword underscores (snake_case_names) stay.
_EMPHASIS = re.compile(r"(?<![\w*])[*_](?=\S)([^*_\n]*?\S)[*_](?![\w*])")


def plain(text: str) -> str:
    """Drop inline Markdown markers (backticks, bold, italic) so titles read as plain words."""
    return _EMPHASIS.sub(r"\1", _MARKDOWN.sub("", str(text or "")))


def _clip(text: str, limit: int = TITLE_LIMIT) -> str:
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rstrip()
    space = cut.rfind(" ")
    if space > limit * 0.6:
        cut = cut[:space]
    return cut.rstrip(" ,;:.-") + "…"


def plural(count: int, one: str, many: str | None = None) -> str:
    return f"{count} {one if count == 1 else (many or one + 's')}"


def _join_names(names: list[str], total: int | None = None) -> str:
    total = len(names) if total is None else total
    if total <= 0 or not names:
        return ""
    if total == 1:
        return names[0]
    if total == 2 and len(names) >= 2:
        return f"{names[0]} and {names[1]}"
    # DESIGN.md: "Write index.html, styles.css and 1 more"; the panel lists every file.
    shown = names[:2]
    return f"{', '.join(shown)} and {total - len(shown)} more"


def short_path(path: str, project_root: str | None = None) -> str:
    text = str(path or "").replace("\\", "/")
    if project_root:
        root = project_root.replace("\\", "/").rstrip("/") + "/"
        if text.startswith(root):
            text = text[len(root):]
    marker = "/workspace/"
    if text.startswith("/") and marker in text:
        # Snapshot workspaces live in a temporary directory; show the project-relative part.
        text = text.split(marker, 1)[1]
    text = text.removeprefix("./")
    if len(text) <= 40:
        return text
    parts = [part for part in text.split("/") if part]
    if len(parts) >= 2 and len(parts[-2]) + len(parts[-1]) < 38:
        return f"{parts[-2]}/{parts[-1]}"
    return parts[-1] if parts else text


# A path outside the working folder as any platform's shells write it: /..., ~..., C:\... (or C:/...), \\server\...
# and \... . The map reads commands recorded on any platform, so this is no question for os.path: Windows' Python
# takes /tmp/x for a relative path since 3.13, and POSIX's takes C:\x for one.
_ROOTED = re.compile(r"[/\\~]|[A-Za-z]:[/\\]")


def _outside_name(path: str) -> str | None:
    """The file name of a path outside the working folder, or None for a path inside it."""
    if not _ROOTED.match(path):
        return None
    return re.split(r"[/\\]", path.rstrip("/\\"))[-1] or path


# --- task -----------------------------------------------------------------

def task_title(task_text: str | None, fallback: str | None = None) -> Label:
    for line in (task_text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        heading = stripped.lstrip("#").strip()
        if heading.lower() in {"task", "the task", "goal"}:
            continue
        return Label(f"Task: {_lower_first(_clip(plain(heading), 88))}", "task")
    if fallback:
        return Label(f"Task: {fallback}", "template:task-file")
    return Label("Task", "template:task")


def task_heading(task_text: str | None) -> str:
    for line in (task_text or "").splitlines():
        stripped = line.strip().lstrip("#").strip()
        if stripped and stripped.lower() not in {"task", "the task", "goal"}:
            return _clip(plain(stripped), 120)
    return ""


def _lower_first(text: str) -> str:
    if len(text) > 1 and text[0].isupper() and not text[1].isupper():
        return text[0].lower() + text[1:]
    return text


# --- commands -------------------------------------------------------------

_SHELL_WRAPPERS = {"bash", "sh", "zsh", "dash", "fish", "pwsh", "powershell", "cmd", "cmd.exe"}
_READ_PROGRAMS = {"cat", "head", "tail", "less", "more", "nl", "bat", "type", "Get-Content"}
_SEARCH_PROGRAMS = {"rg", "grep", "egrep", "fgrep", "ag", "ack", "git-grep", "Select-String", "findstr"}
_LIST_PROGRAMS = {"ls", "find", "tree", "fd", "dir", "Get-ChildItem", "du"}
_FETCH_PROGRAMS = {"curl", "wget", "Invoke-WebRequest", "iwr"}
_RUNNERS = {"npm", "npx", "pnpm", "yarn", "bun", "deno", "cargo", "go", "make", "gradle", "mvn", "dotnet",
            "pytest", "tox", "uv", "poetry", "pip", "pip3", "git", "docker", "node", "python", "python3", "ruby",
            "bundle", "rake", "java", "swift", "xcodebuild", "cmake", "ctest", "jest", "vitest", "mocha", "tsc",
            "eslint", "ruff", "mypy", "black", "prettier", "bash", "sh", "zsh"}


@dataclass(frozen=True)
class CommandShape:
    kind: str  # run | read | search | list | fetch
    program: str
    short: str
    targets: tuple[str, ...] = ()


def unwrap_shell(command: str) -> str:
    """Strip ``/bin/zsh -lc '...'``-style wrappers so the real command shows."""

    text = str(command or "").strip()
    for _ in range(3):
        try:
            parts = shlex.split(text, posix=True)
        except ValueError:
            return text
        if len(parts) >= 3 and os.path.basename(parts[0]) in _SHELL_WRAPPERS and parts[1] in {"-c", "-lc", "-ic", "/c", "-Command", "-command"}:
            text = parts[2].strip()
            continue
        break
    return text


def split_top_level(text: str, *, pipes: bool = False) -> list[str]:
    """Split a shell line on ``&&``, ``||``, ``;`` and newlines (or on ``|``) outside quotes."""

    parts: list[str] = []
    current: list[str] = []
    quote = ""
    index = 0
    while index < len(text):
        char = text[index]
        if quote:
            current.append(char)
            if char == "\\" and quote == '"' and index + 1 < len(text):
                current.append(text[index + 1])
                index += 2
                continue
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in {"'", '"'}:
            quote = char
            current.append(char)
            index += 1
            continue
        if char == "\\" and index + 1 < len(text):
            current.append(text[index:index + 2])
            index += 2
            continue
        two = text[index:index + 2]
        if pipes:
            if char == "|" and two != "||":
                parts.append("".join(current))
                current = []
                index += 1
                continue
        elif two in {"&&", "||"}:
            parts.append("".join(current))
            current = []
            index += 2
            continue
        elif char in {";", "\n"}:
            parts.append("".join(current))
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    parts.append("".join(current))
    return [part.strip() for part in parts if part.strip()]


_TRIVIAL = re.compile(r"^(cd|pushd|popd|set|export|source|\.|pwd|true|clear|echo|printf|sleep|wait)\b")


def _segments(text: str) -> list[str]:
    segments = split_top_level(text)
    meaningful = [segment for segment in segments if not _TRIVIAL.match(segment) or _redirect_target(segment)]
    return meaningful or segments


def _redirect_target(segment: str) -> str | None:
    match = re.search(r"(?<![0-9&])>>?\s*([^\s|;&<>]+)", segment)
    if not match:
        return None
    target = match.group(1).strip("'\"")
    if target in {"/dev/null", "&1", "&2"} or target.startswith("&"):
        return None
    return target


def _tokens(segment: str) -> list[str]:
    segment = re.split(r"<<-?\s*['\"]?\w+['\"]?", segment, maxsplit=1)[0]
    try:
        tokens = shlex.split(segment, posix=True)
    except ValueError:
        tokens = segment.split()
    # Drop leading environment assignments such as OPENSSL_CONF=... and sudo/time.
    while tokens and (re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]) or tokens[0] in {"sudo", "time", "env", "exec", "nohup"}):
        tokens = tokens[1:]
    # Redirections (2>/dev/null, > out.txt, 2>&1, < in) are not arguments.
    cleaned: list[str] = []
    skip_next = False
    for token in tokens:
        if skip_next:
            skip_next = False
            continue
        if re.fullmatch(r"\d*(>>?|<)&?\d*", token) or token in {"&>", "&>>"}:
            skip_next = not token.endswith(("&1", "&2"))
            continue
        attached = re.match(r"^\d*(>>?|<|&>)(.+)$", token)
        if attached and not re.search(r"[\[\]*()|<>{}^$]", attached.group(2)):
            continue  # a redirection with its target attached, such as 2>/dev/null
        cleaned.append(token)
    return cleaned


def _read_targets(segment: str) -> tuple[str, ...] | None:
    tokens = _tokens(split_top_level(segment, pipes=True)[0] if segment else segment)
    if not tokens:
        return None
    program = os.path.basename(tokens[0])
    args = tokens[1:]
    plain = [arg for arg in args if not arg.startswith("-")]
    if program == "sed" and "-n" in args:
        return tuple(arg for arg in plain if not re.match(r"^[0-9,$]+[pl]?$", arg) and ("/" in arg or "." in arg))
    if program in _READ_PROGRAMS and not _redirect_target(segment):
        return tuple(arg for arg in plain if not arg.isdigit())
    return None


def command_shape(command: str) -> CommandShape:
    text = unwrap_shell(command)
    segments = _segments(text)
    segment = segments[0] if segments else text
    pipeline = split_top_level(segment, pipes=True)
    tokens = _tokens(pipeline[0] if pipeline else segment)
    if not tokens:
        return CommandShape("run", "", _clip(text, 60))
    program = os.path.basename(tokens[0])
    if program in {"command", "which", "type", "where"} and len(tokens) > 1 and tokens[1] in {"-v", "-V"}:
        tokens = [program] + tokens[2:]
    args = tokens[1:]
    plain_args = [arg for arg in args if not arg.startswith("-")]
    target = _redirect_target(segment)
    if program in {"for", "while", "until", "if", "case", "do", "{", "("}:
        return CommandShape("run", program, "a shell loop" if program in {"for", "while", "until"} else "a shell script", ())
    if target and program in {"cat", "echo", "printf", "tee"}:
        return CommandShape("write", program, program, (target,))
    if program == "tee" and plain_args:
        return CommandShape("write", program, program, tuple(plain_args[:3]))
    reads = _read_targets(segment)
    if reads is not None:
        # Collect files from every following read in the same chain.
        files = list(reads)
        for other in segments[1:]:
            more = _read_targets(other)
            if more is None:
                break
            files.extend(more)
        return CommandShape("read", program, program, tuple(dict.fromkeys(files))[:8])
    if program in _SEARCH_PROGRAMS or (program == "git" and plain_args[:1] == ["grep"]):
        if program == "rg" and "--files" in args:
            return CommandShape("list", program, program, ())
        pattern = next((arg for arg in plain_args if arg != "grep"), "")
        return CommandShape("search", program, program, (pattern,) if pattern else ())
    if program in _LIST_PROGRAMS:
        return CommandShape("list", program, program, tuple(plain_args[:2]))
    if program in _FETCH_PROGRAMS:
        urls = [arg for arg in args if re.match(r"^https?://", arg)]
        return CommandShape("fetch", program, program, tuple(urls[:3]))
    if program in {"command", "which", "type", "where"} and plain_args:
        return CommandShape("run", program, f"a check for {plain_args[0]}", ())
    if program in {"python", "python3", "py", "node", "ruby", "perl", "deno", "bun"} and args[:1] in (["-c"], ["-e"], ["--eval"]):
        return CommandShape("run", program, f"a {program} snippet", ())
    if program in {"python", "python3", "py"} and len(args) >= 2 and args[0] == "-m":
        return CommandShape("run", program, f"{program} -m {args[1]}", ())
    short = program
    if args:
        first = args[0]
        if first.startswith("-"):
            following = next((arg for arg in args[1:] if not arg.startswith("-")), None)
            short = f"{program} {first}" + (f" {short_path(following)}" if following else "")
        else:
            short = f"{program} {_arg_word(first)}"
            if first in _RUNNER_SUBCOMMANDS:
                # `npm run lint` and `npm run build` are different commands, not a rerun.
                following = next((arg for arg in args[1:] if not arg.startswith("-")), None)
                if following:
                    short += f" {_arg_word(following)}"
    return CommandShape("run", program, _clip(short, 56))


# Subcommands that only say "run the next word": keep that word in the title.
_RUNNER_SUBCOMMANDS = {"run", "run-script", "exec", "compose", "task", "x", "dlx"}


def _arg_word(arg: str) -> str:
    return short_path(arg) if ("/" in arg or "." in arg) else arg


def command_title(command: str | None, *, rerun: bool = False) -> Label:
    if not command:
        return Label("Run a command", "template:command-unknown")
    shape = command_shape(command)
    if shape.kind == "write":
        names = [short_path(target) for target in shape.targets if target]
        return Label(f"Write {_join_names(names)}" if names else "Write a file", "template:write-command")
    if shape.kind == "read":
        names = [_outside_name(target) or short_path(target) for target in shape.targets if target]
        names = list(dict.fromkeys(names))
        return Label(f"Read {_join_names(names)}" if names else "Read a file", "template:read-command")
    if shape.kind == "search":
        pattern = shape.targets[0] if shape.targets else ""
        return Label(f"Search for {_clip(pattern, 48)}" if pattern else "Search the code", "template:search-command")
    if shape.kind == "list":
        return Label("List files", "template:list-command")
    if shape.kind == "fetch":
        hosts = [urlparse(url).netloc for url in shape.targets if urlparse(url).netloc]
        hosts = list(dict.fromkeys(hosts))
        return Label(f"Fetch {_join_names(hosts)}" if hosts else "Fetch a web page", "template:fetch-command")
    verb = "Rerun" if rerun else "Run"
    return Label(f"{verb} {shape.short}", "command")


# Test runners, as Bello itself counts behavioral validation
# (``_posix_tokens_are_behavioral_validation`` in the controller), plus bun and deno.
_TEST_RUNNERS = {"pytest", "py.test", "mocha", "jest", "ava", "tap", "vitest", "playwright", "cypress", "tox", "rspec",
                 "nox", "phpunit", "ctest"}
_TEST_SUBCOMMAND = {"go", "cargo", "mvn", "mvnw", "gradle", "gradlew", "swift", "dotnet", "make", "bun", "deno"}
_TEST_MODULES = {"pytest", "unittest", "tox", "nose", "nose2"}
_TEST_SCRIPT = re.compile(r"(^|[._-])tests?([._-]|$)")
_SCRIPT_OPERAND = re.compile(r"[\w./ -]+\.(?:py|js|mjs|cjs|ts|rb|sh)", re.IGNORECASE)


_HEREDOC = re.compile(r"<<-?\s*['\"]?([A-Za-z_][\w-]*)['\"]?")


def _without_heredocs(text: str) -> str:
    """Drop here-document bodies: their lines are input for a command, not commands."""

    if "<<" not in text:
        return text
    out: list[str] = []
    ending: str | None = None
    for line in text.split("\n"):
        if ending is not None:
            if line.strip() == ending:
                ending = None
            continue
        out.append(line)
        match = _HEREDOC.search(line)
        if match:
            ending = match.group(1)
    return "\n".join(out)


def _segment_runs_tests(tokens: list[str]) -> bool:
    if not tokens:
        return False
    program = os.path.basename(tokens[0]).lower()
    args = tokens[1:]
    if program == "npx":
        while args and args[0] in {"--yes", "-y", "--no-install"}:
            args = args[1:]
        return bool(args) and not args[0].startswith("-") and _segment_runs_tests(args)
    if program in _TEST_RUNNERS:
        return not (program == "pytest" and {"--collect-only", "--co", "--version", "-h", "--help"} & set(args))
    if program in {"npm", "pnpm", "yarn"}:
        args = args[1:] if args[:1] in (["run"], ["run-script"]) else args
        return bool(args) and (args[0] in {"test", "t"} or args[0].startswith("test:"))
    if program in {"node", "nodejs"} and args[:1] == ["--test"]:
        return True
    if program in _TEST_SUBCOMMAND:
        return args[:1] == ["test"]
    if re.fullmatch(r"python(?:3(?:\.\d+)?)?|py", program):
        index = 0
        while index < len(args) and args[index].startswith("-"):
            if args[index] == "-c":
                return False
            if args[index] == "-m":
                module = args[index + 1] if index + 1 < len(args) else ""
                return module in _TEST_MODULES and not (module == "pytest" and {"--collect-only", "--co"} & set(args))
            index += 2 if args[index] in {"-W", "-X"} else 1
        script = args[index] if index < len(args) else ""
        if os.path.basename(script) == "manage.py":
            return args[index + 1:index + 2] == ["test"]
        return bool(script) and _script_is_test(script)
    if program in {"node", "nodejs", "ruby", "bash", "sh", "zsh", "deno", "bun", "ts-node", "tsx"}:
        script = next((arg for arg in args if not arg.startswith("-")), "")
        return bool(script) and not {"-c", "-e", "--eval", "--check", "-n"} & set(args[:1]) and _script_is_test(script)
    return _script_is_test(tokens[0])


def _script_is_test(script: str) -> bool:
    if not _SCRIPT_OPERAND.fullmatch(script):
        return False
    stem = script.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
    return bool(_TEST_SCRIPT.search(stem))


def is_test_command(command: str | None) -> bool:
    """Whether a command line runs tests, by the rules Bello uses for behavioral validation.

    Each top-level part of the (unwrapped) shell line is checked on its own, so a
    test file named in ``cat``, ``grep`` or ``echo`` arguments does not count.
    """

    if not command:
        return False
    for segment in split_top_level(_without_heredocs(unwrap_shell(command))):
        for part in split_top_level(segment, pipes=True)[:1]:
            if _segment_runs_tests(_tokens(part)):
                return True
    return False


# --- files ----------------------------------------------------------------

def write_title(paths: list[str], *, kinds: list[str] | None = None, total: int | None = None,
                project_root: str | None = None) -> Label:
    names = list(dict.fromkeys(short_path(path, project_root) for path in paths if path))
    count = total if total is not None else len(names)
    if not names and count:
        return Label(f"Write {plural(count, 'file')}", "template:write-count")
    if not names:
        return Label("Edit files", "template:write-unknown")
    kinds = kinds or []
    verb = "Delete" if kinds and all(kind == "delete" for kind in kinds) else "Write"
    return Label(f"{verb} {_join_names(names, count)}", "template:write")


def read_title(paths: list[str], project_root: str | None = None) -> Label:
    names = list(dict.fromkeys(short_path(path, project_root) for path in paths if path))
    if not names:
        return Label("Read a file", "template:read")
    return Label(f"Read {_join_names(names)}", "template:read")


# --- tools and web ----------------------------------------------------------

def web_title(query: str | None = None, url: str | None = None) -> Label:
    if url:
        host = urlparse(url).netloc or url
        return Label(f"Open {_clip(host, 60)}", "template:web-open")
    if query:
        return Label(f"Search the web for {_clip(query, 60)}", "template:web-search")
    return Label("Search the web", "template:web-search")


def tool_title(tool: str | None, server: str | None = None) -> Label:
    name = str(tool or "").strip() or "a tool"
    if server:
        return Label(f"Use {server}: {_clip(name, 48)}", "template:mcp-tool")
    return Label(f"Use {_clip(name, 56)}", "template:tool")


def plan_title(steps: list[dict[str, str]] | None) -> Label:
    steps = steps or []
    done = sum(1 for step in steps if str(step.get("status", "")).lower() in {"completed", "complete", "done"})
    if steps:
        return Label(f"Update the plan: {done} of {len(steps)} steps done", "template:plan")
    return Label("Update the plan", "template:plan")


# --- messages ----------------------------------------------------------------

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(`])")


_GENERIC_TITLES = {"result", "results", "summary", "done", "findings", "report", "answer", "update", "status",
                   "notes", "overview", "response", "output"}
_JSON_START = re.compile(r'^[\[{]\s*(?:"|\{|\[|$)')


def message_title(text: str | None, *, limit: int = 90) -> Label:
    """The agent's own short statement, or its first sentence."""

    original = str(text or "").strip()
    if not plain(original).strip():
        return Label("Message", "template:message-empty")
    # A JSON body, bare or in a code fence, is a structured answer (previews may be cut, so no parsing).
    body = re.sub(r"^```[\w-]*[ \t]*\n?", "", original) if original.startswith("```") else original
    if _JSON_START.match(body):
        return Label("Structured answer", "template:message-structured")
    # Skip Markdown headings, list markers and fences; take the first meaningful line.
    lines = [line.strip() for line in original.splitlines() if line.strip()]
    first = ""
    for index, line in enumerate(lines):
        if line.startswith("```"):
            continue
        candidate = re.sub(r"^(#+|[-*]|\d+[.)])\s*", "", plain(line).strip()).strip().strip("*_`").strip()
        if line.startswith("#") and candidate.lower().rstrip(":") in _GENERIC_TITLES and index + 1 < len(lines):
            continue  # "## Result" says nothing; the line under it does
        if candidate and not candidate.startswith("{"):
            first = candidate
            break
    if not first:
        return Label("Structured answer", "template:message-structured")
    if len(first) <= limit:
        sentence = first
    else:
        sentence = _SENTENCE_END.split(first, 1)[0]
    return Label(_clip(sentence.rstrip(":"), limit), "message")


# --- subagents -----------------------------------------------------------------

def spawn_title(count: int) -> Label:
    return Label(f"Spawn {plural(count, 'subagent')}", "template:spawn")


def subagent_start_title(name: str) -> Label:
    """The first step of a subagent's lane; the task excerpt is shown next to it (``task_excerpt``)."""

    return Label(f"{name} starts", "template:subagent-start")


def send_result_title(parent_name: str = "the coder") -> Label:
    return Label(f"Send the result to {parent_name}", "template:subagent-send")


def receive_result_title(sub_name: str) -> Label:
    return Label(f"Result from {sub_name}", "template:subagent-receive")


# Subagents are named by the order they started in: "Subagent 1", "Subagent 2", ...
def subagent_name(order: int) -> str:
    return f"Subagent {order}"


def subagent_tag(order: int) -> str:
    return f"SUB {order}"


def subagent_short(order: int) -> str:
    return f"Sub {order}"


# "In workspace /tmp/x/workspace: read ..." and similar openings name where the
# subagent works, not what it does.
_WHERE_PREFIX = re.compile(r"^\s*(?:in|inside|from|within|work(?:ing)? in|you are (?:working )?in)\s+"
                           r"(?:the\s+)?(?:(?:git\s+)?(?:workspace|repo(?:sitory)?|project|directory|folder|worktree|checkout)\s+)?"
                           r"(?:at\s+)?[`'\"]?[~./\\][^\s`'\"]*[`'\"]?\s*[:,.;-]*\s*", re.I)
_GENERIC_HEADINGS = {"task", "the task", "your task", "subtask", "goal", "context", "instructions", "assignment"}
_ABS_PATH = re.compile(r"(?<![\w.:/])(?:/|~/)(?:[\w.@+-]+/)+([\w.@+-]+)")  # not inside a URL


def task_excerpt(task: str | None, limit: int = 64) -> str:
    """The first words of a task, cleaned for a subtitle: no workspace prefix, no Markdown, short paths.

    "In workspace /tmp/x/workspace: read only tests/test_slug.py, implement slugify ..."
    becomes "Read only tests/test_slug.py, implement slugify ...".
    """

    lines = [line.strip() for line in str(task or "").splitlines()]
    text = ""
    for line in lines:
        candidate = re.sub(r"^(#+|[-*+]|\d+[.)]|>)\s*", "", plain(line)).strip().strip("*_`").strip()
        if not candidate or candidate.startswith(("```", "{", "[")):
            continue
        if line.startswith("#") and candidate.lower().rstrip(":") in _GENERIC_HEADINGS:
            continue
        text = candidate
        break
    for _ in range(2):
        text = _WHERE_PREFIX.sub("", text, count=1)
    text = _ABS_PATH.sub(lambda match: match.group(1), text)
    text = " ".join(text.split()).strip(" :;,-")
    if not text:
        return ""
    text = _clip(text, limit)
    return text[0].upper() + text[1:] if text[0].islower() else text


# --- supervision -----------------------------------------------------------------

TRIGGER_WORDS = {
    "nonzero_exit": "command failed",
    "timeout": "command timed out",
    "large_diff": "large diff",
    "suspicious_file_touched": "file change",
    "restart_budget": "no progress",
    "runtime_control_replacement": "runtime controls changed",
    "repeated_same_failing_validation": "repeated failure",
    "validation_regression": "tests regressed",
    "masked_validation": "masked test result",
    "failed_validation": "tests failed",
    "approval": "approval request",
    "human_message": "message from you",
    "goal_progress_review": "Goal progress check",
    "idle": "coder went quiet",
}
# Most telling first.
_TRIGGER_PRIORITY = ["repeated_same_failing_validation", "validation_regression", "masked_validation",
                     "restart_budget", "runtime_control_replacement", "timeout", "failed_validation",
                     "nonzero_exit", "large_diff", "suspicious_file_touched"]

TRIAGE_REASON_WORDS = {
    "routine_progress": "routine progress",
    "benign_diff": "benign diff",
    "expected_test_iteration": "expected test iteration",
    "needs_supervisor_judgment": "needs a closer look",
    "failed_validation": "tests failed",
    "drift_or_risk": "drift or risk",
    "uncertain": "uncertain",
}


def trigger_words(reasons: list[str] | None) -> str:
    reasons = [str(reason) for reason in (reasons or []) if reason]
    if not reasons:
        return "check"
    ranked = sorted(reasons, key=lambda reason: _TRIGGER_PRIORITY.index(reason) if reason in _TRIGGER_PRIORITY else 99)
    return TRIGGER_WORDS.get(ranked[0], ranked[0].replace("_", " "))


def triage_title(reasons: list[str] | None, decision: str | None, *, reason_code: str | None = None,
                 tests: bool = False) -> Label:
    what = trigger_words(reasons)
    if (reason_code == "failed_validation" or tests) and what in {"command failed", "check"}:
        what = "tests failed"
    if decision is None:
        return Label(f"Triage: {what}, checking", "template:triage-running")
    outcome = "wake the runtime" if decision == "escalate" else "no wake"
    return Label(f"Triage: {what}, {outcome}", "template:triage")


def runtime_title(decision: str | None, *, wake: int | None = None, command: str | None = None,
                  self_test: bool = False) -> Label:
    tail = f" (wake #{wake})" if wake is not None else ""
    if self_test:
        return Label("Runtime self-test" + (": ready" if decision else ""), "template:runtime-self-test")
    if decision is None:
        return Label(f"Runtime checks the coder{tail}", "template:runtime-running")
    if decision == "intervene":
        return Label(f"Runtime steps in{tail}", "template:runtime-intervene")
    if decision == "restart":
        return Label(f"Runtime asks to restart the coder{tail}", "template:runtime-restart")
    if decision == "pause":
        return Label(f"Runtime pauses the run{tail}", "template:runtime-pause")
    if decision == "approve":
        target = command_title(command).title if command else "a request"
        return Label(f"Runtime approves: {_lower_first(target)}", "template:runtime-approve")
    if decision == "deny":
        target = command_title(command).title if command else "a request"
        return Label(f"Runtime denies: {_lower_first(target)}", "template:runtime-deny")
    if decision == "complete":
        return Label(f"Runtime marks the task complete{tail}", "template:runtime-complete")
    return Label(f"Runtime: no action needed{tail}", "template:runtime-noop")


def policy_deny_title(command: str | None, reason: str | None = None) -> Label:
    """A request Bello denied by its own rules (approval ``by: policy``): no model decided it.

    Bello's fixed reasons name two cases worth a title of their own: the runtime gave no
    answer in time (or failed), and runtime supervision is off.
    """

    target = _lower_first(command_title(command).title) if command else "a request"
    text = str(reason or "")
    if text.startswith("supervisor approval fallback failed: TimeoutError"):
        return Label(f"Bello denies, the runtime did not answer in time: {target}", "template:policy-deny-timeout")
    if text.startswith("supervisor approval fallback failed"):
        return Label(f"Bello denies, the runtime's check failed: {target}", "template:policy-deny-error")
    if "runtime supervision is disabled" in text:
        return Label(f"Bello denies, runtime supervision is off: {target}", "template:policy-deny-runtime-off")
    return Label(f"Bello's policy denies: {target}", "template:policy-deny")


# A failed reviewer call (Bello's error kinds, controller_parts/evidence_rules.py), in plain words.
REVIEW_ERROR_WORDS = {"no_message": "no answer", "tool_timeout": "it timed out", "terminal_turn": "its turn failed",
                      "rate": "rate limited", "auth": "not signed in", "unknown": "an error"}


def review_failed_title(use_case: str, error: str | None, *, wake: int | None = None, attempt: int | None = None) -> Label:
    why = REVIEW_ERROR_WORDS.get(str(error or ""), "")
    if use_case == "runtime":
        tail = f" (wake #{wake})" if wake is not None else ""
        return Label(f"Runtime check failed{': ' + why if why else ''}{tail}", "template:runtime-error")
    tail = f", attempt {attempt}" if attempt else ""
    return Label(f"Completion review failed{': ' + why if why else ''}{tail}", "template:completion-error")


def transport_title(*, attempt: int | None, failed: int, outcome: str | None, thread: str | None) -> Label:
    """An engine outage (Bello restarts the engine up to 3 times), as far as its records go."""

    if outcome == "exhausted":
        return Label(f"Engine connection lost: gave up after {plural(max(failed, 3), 'attempt')}", "template:transport")
    if outcome == "recovered" or attempt:
        tail = {"new thread": ", new coder thread", "resume failed": ", coder thread not resumed"}.get(str(thread), ", coder resumed")
        return Label(f"Engine connection lost: restarted on attempt {attempt or '?'} of 3{tail}", "template:transport")
    if failed:
        return Label(f"Engine connection lost: {plural(failed, 'attempt')} failed so far", "template:transport")
    return Label("Engine connection lost: Bello restarts the engine", "template:transport")


def preserved_title(reason: str | None) -> Label:
    """``coder_workspace_preserved``: Bello kept the coder's copy so its work is not lost (shutdown.py)."""

    why = {"patch_failed": "Patch could not be applied: the coder's copy is kept for recovery",
           "runtime_integrity": "The coder's copy failed the runtime-controls check: it is kept for recovery",
           "task_integrity": "The coder's copy failed the task check: it is kept for recovery",
           "escalated": "Coder's copy kept for recovery (the run was escalated)",
           "stuck": "Coder's copy kept for recovery (the run is stuck)",
           "provider_failure": "Coder's copy kept for recovery (provider failure)",
           "exited": "Coder's copy kept for recovery (you stopped the run)",
           "unhandled_shutdown": "Coder's copy kept for recovery: Bello stopped unexpectedly"}.get(str(reason or ""))
    return Label(why or "Coder's copy kept for recovery", "template:preserved")


def completion_title(decision: str | None, attempt: int | None) -> Label:
    tail = f", attempt {attempt}" if attempt else ""
    if decision is None:
        return Label(f"Completion review{tail}", "template:completion-running")
    if decision == "return":
        return Label(f"Completion review: send back{tail}", "template:completion-return")
    return Label(f"Completion review: {decision}{tail}", "template:completion")


def adversary_title(findings: int | None, *, running: bool = False, run: int | None = None) -> Label:
    if running:
        return Label(f"Adversary attacks the build{f' (run {run})' if run else ''}", "template:adversary-running")
    if findings is None:
        return Label("Adversary report", "template:adversary")
    if findings == 0:
        return Label("Adversary: no findings", "template:adversary")
    return Label(f"Adversary: {plural(findings, 'finding')}", "template:adversary")


def adversary_report_title() -> Label:
    """The adversary wrote its raw report; whether anything in it holds is the checker's decision."""

    return Label("Adversary: report ready", "template:adversary-report")


def checker_title(forward: bool | None, counts: dict | None = None) -> Label:
    """The findings checker (Bello's adversary report controller), from what it sent the coder.

    ``forward`` None: still checking. ``counts`` come from the validated sections of the
    report it sent (see ``mapbuilder._report_counts``); without them the title says only
    which sections were sent.
    """

    if forward is None:
        return Label("Checking the adversary's report", "template:checker-running")
    if not forward:
        return Label("Findings checked: nothing for the coder", "template:checker")
    counts = counts or {}
    kept, observations, downgraded = counts.get("kept"), counts.get("observations"), counts.get("downgraded") or 0
    if kept is None or observations is None:
        if counts.get("findings_section"):
            return Label("Findings checked: findings sent to the coder", "template:checker")
        if counts.get("observations_section"):
            return Label("Findings checked: observations sent to the coder", "template:checker")
        return Label("Findings checked: a report sent to the coder", "template:checker")
    parts = [f"{plural(kept, 'finding')} kept" if kept else "no findings kept"]
    if observations:
        parts.append(f"{plural(observations, 'observation')} passed on")
    title = "Findings checked: " + " · ".join(parts)
    if downgraded:
        title += f" ({downgraded} downgraded)"
    return Label(title, "template:checker")


def checker_failed_title(*, final: bool = False) -> Label:
    """No decision from the checker: Bello never sends the raw report then, and the run ends."""

    return Label("Findings check failed: the run stops" if final else "Findings check failed", "template:checker-failed")


def approval_title(command: str | None, *, kind: str = "command", denied: bool = False) -> Label:
    what = command_title(command).title if command else ("a file change" if kind == "file" else "a request")
    if denied:
        return Label(f"Denied: {_lower_first(what)}", "template:approval-denied")
    return Label(f"Ask to {_lower_first(what)}", "template:approval-request")


def billing_switch_title(model: str | None) -> Label:
    """A role left its subscription route for its configured API fallback (never silent)."""
    if model:
        return Label(f"Switch to the API fallback {_clip(model, 60)}", "template:billing-switch")
    return Label("Switch to the API fallback", "template:billing-switch")


def compaction_title(before: int | None, after: int | None, *, failed: bool = False, own: bool = False,
                     engine: str | None = None) -> Label:
    if failed:
        return Label("Context compression skipped", "template:nnfc-failed")
    if own:
        # The engine's own compaction (NNFC off), not Bello's No Need For Context.
        if engine == "claude-code":
            return Label("Claude Code compacts its context", "template:claude-compaction")
        return Label("Codex compacts its context", "template:codex-compaction")
    return Label("Compress context with NNFC", "template:nnfc")


def batch_title(kinds: list[str]) -> Label:
    """Smart Execution: several tool calls of one turn ran side by side."""

    count = len(kinds)
    if kinds and all(kind == "exec" for kind in kinds):
        return Label(f"Run {count} commands at once", "template:batch")
    if kinds and all(kind == "read" for kind in kinds):
        return Label(f"Read {count} files at once", "template:batch")
    return Label(f"Run {count} tool calls at once", "template:batch")


def ready_title(again: bool = False) -> Label:
    return Label("Declare ready again" if again else "Declare ready", "template:ready")


def restart_title(generation: int | None, reason: str | None) -> Label:
    base = f"Restart: generation {generation}" if generation is not None else "Restart"
    if reason:
        return Label(f"{base}: {_lower_first(_clip(reason, 64))}", "template:restart")
    return Label(base, "template:restart")


def done_title(applied: bool | None, paths: int | None) -> Label:
    if applied:
        return Label("Patch applied to the workspace", "template:patch-applied")
    return Label("No patch to apply: the coder's copy has no changes", "template:patch-empty")


def finish_title(kind: str, reason: str | None = None) -> Label:
    """Bello finishes the run without a review (``completion/*_finalize``): its decision, not a reviewer's."""

    if kind == "review-off":
        return Label("Review is off: Bello finishes without a review", "template:finalize-review-off")
    if "nothing for the coder" in str(reason or ""):
        return Label("Bello ends the run: nothing left for the coder, review budget used up", "template:finalize-budget")
    return Label("Bello ends the run: review budget used up", "template:finalize-budget")


_PRESERVED_SUFFIX = re.compile(r";\s*(?:unaccepted coder )?workspace preserved at .*$", re.I | re.S)
_MISSING_MODELS = re.compile(r"execution engine:\s*(.+?)\.\s*Available", re.S)
_REVIEW_FAILURE_WORDS = {"no_message": "no answer", "tool_timeout": "it timed out", "terminal_turn": "its turn failed",
                         "rate": "rate limited", "auth": "not signed in", "unknown": "an error"}


def _cause(text: str, limit: int = 60) -> str:
    """An error text as a short cause: no Python object brackets, no source positions."""

    text = re.sub(r"<urlopen error (.*)>", r"\1", text)
    text = re.sub(r"\s*\(_ssl\.c:\d+\)", "", text)
    text = text.replace("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed", "SSL certificate verify failed")
    text = " ".join(text.split())
    if len(text) > limit:
        # "URLError: SSL certificate verify failed: unable to get ..." keeps its first clauses whole.
        cut = text.rfind(": ", 0, limit)
        if cut > limit * 0.4:
            return text[:cut]
    return _clip(text, limit)


def end_title(status: str | None, detail: str | None, *, finalize: str | None = None, unreviewed: bool = False,
              restarts: int | None = None, accepted: bool = False) -> Label:
    """The end vertex: how the run ended and why, from Bello's own result text.

    ``detail`` is the result Bello wrote (``run_checkpoint.json`` ``detail`` and the
    ``Result`` line of FINAL_REPORT.md). ``finalize`` is ``budget`` or ``review-off``
    when Bello finished without a review; ``unreviewed`` says the coder changed files
    after the last review.
    """

    words = status_words(status)
    text = _PRESERVED_SUFFIX.sub("", str(detail or "")).strip()
    tail = "; the last edits are left for you to check" if unreviewed else ""
    if status == "complete":
        if text.startswith("accepted by completion_review after adversary report normalization"):
            return Label("Done: accepted; the adversary's checked report had nothing for the coder" + tail, "template:end")
        if text.startswith("accepted by completion_review; adversary tester could not run"):
            return Label("Done: accepted by completion review; the adversary could not run" + tail, "template:end")
        if text.startswith("accepted by completion_review"):
            return Label("Done: accepted by completion review" + tail, "template:end")
        if text.startswith("coder declared readiness; completion review disabled") or finalize == "review-off":
            return Label("Done without review: completion review and the adversary are off", "template:end-review-off")
        if text.startswith("coder completed with adversary-only review"):
            found = "; the adversary found nothing to send back" if "contained no findings" in text else ""
            return Label("Done: adversary-only review" + found + tail, "template:end")
        if finalize == "budget" or text == "completed normally":
            return Label("Done: review budget used up" + tail, "template:end-budget")
        if not text and accepted:
            # Older runs keep no result text; the accept itself is recorded.
            return Label("Done: accepted by completion review" + tail, "template:end")
        return Label(("Done: " + _clip(text, 80) if text else "Done") + tail, "template:end")
    if status == "escalated":
        body = text.removeprefix("escalated:").strip()
        # Bello calls the copy it was about to apply "accepted" also after a finish without a review.
        if body.startswith("accepted snapshot could not be applied"):
            return Label("Escalated: the coder's changes could not be applied to the project", "template:end")
        if body.startswith("accepted snapshot failed runtime integrity"):
            return Label("Escalated: the coder's copy failed the runtime-controls check", "template:end")
        if "failed task integrity" in body:
            return Label("Escalated: the coder's copy failed the task check", "template:end")
        if body.startswith("coder workspace runtime integrity failure"):
            return Label("Escalated: the coder changed Bello's runtime controls", "template:end")
        if "grading/hidden path" in body:
            return Label("Escalated: the coder accessed a protected path", "template:end")
        return Label("Escalated: " + _cause(body, 80) if body else "Escalated", "template:end")
    if status == "stuck":
        if text.startswith("restart cap reached"):
            return Label("Stuck: the restart limit was reached" + (f" ({plural(restarts, 'restart')})" if restarts else ""),
                         "template:end")
        return Label("Stuck: " + _cause(text, 80) if text else "Stuck", "template:end")
    if status == "exited":
        if text.startswith("exited by user"):
            return Label("Stopped by you (/quit)", "template:end")
        return Label("Exited: " + _cause(text, 80) if text else "Exited", "template:end")
    if status == "provider_failure":
        rules = (
            ("model availability preflight failed", None),
            ("run infrastructure failed: ", "run infrastructure failed: {rest}"),
            ("app-server RPC failed", "the engine call failed: {rest}"),
            ("coder execution failed: ", "the coder's model call failed: {rest}"),
            ("Coder provider retry budget exceeded", "the coder made no progress after a provider error"),
            ("adv_report_controller failed: ", "the findings check failed ({rest})"),
            ("required adversary failed", "the required adversary could not run"),
            ("infra-invalid: supervisor no_message", "the completion reviewer gave no answer"),
            ("runtime decision application failed", "the runtime's decision could not be applied"),
            ("runtime supervisor returned a stale or mismatched decision", "the runtime's decision could not be applied"),
            ("app-server transport error", "the connection to the engine was lost"),
            ("controller idle guard", "nothing was left to wait for (idle guard)"),
            ("revision coder profile switch failed", "switching to the revision coder failed"),
            ("late coder turn", "a late coder turn could not be stopped"),
        )
        for prefix, template in rules:
            if not text.startswith(prefix):
                continue
            if template is None:
                missing = _MISSING_MODELS.search(text)
                return Label("Provider failure: a selected model is not available"
                             + (f" ({_clip(missing.group(1), 40)})" if missing else ""), "template:end")
            rest = text[len(prefix):].lstrip(": ").strip()
            return Label("Provider failure: " + template.format(rest=_cause(rest, 60)), "template:end")
        review = re.match(r"supervisor check failed \((\w+)\)", text)
        if review:
            return Label(f"Provider failure: a review call failed ({_REVIEW_FAILURE_WORDS.get(review.group(1), review.group(1))})",
                         "template:end")
        return Label("Provider failure: " + _cause(text, 76) if text else "Provider failure", "template:end")
    return Label(f"Run finished: {words}" + (f": {_cause(text, 70)}" if text else ""), "template:end")


def stopped_title() -> Label:
    """The controller is gone and the run never reached an end Bello recorded."""

    return Label("Bello stopped: the run did not finish", "template:end-stopped")


def status_words(status: str | None) -> str:
    return {
        "starting": "starting",
        "running": "running",
        "paused": "paused",
        "restarting": "restarting",
        "complete": "complete",
        "escalated": "escalated",
        "stuck": "stuck",
        "provider_failure": "provider failure",
        "exited": "exited",
    }.get(str(status or ""), str(status or "unknown").replace("_", " "))

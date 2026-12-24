"""A task given as text in the command (``bello "fix the login"``), kept in Bello's own state folder.

The text becomes an ordinary task file that nothing else in the project points to:
``.supervisor/controller/task/TASK-<first 12 hex digits of its sha256>.md``. The
``controller`` folder survives fresh runs, resumes and ``--clean``; the name follows the
content, so a file is never rewritten with other text and two runs never share one by
accident. From there the run uses it as it uses ``--task FILE``: its hash, restarts,
resume, the archive in ``previous_runs`` and the reports. The coder's workspace shows a
read-only copy at :data:`WORKSPACE_PATH`, since the coder cannot read Bello's state folder.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from supervisor.state import STATE_DIR_NAME

# The folder of task texts, relative to the project root.
TASK_TEXT_DIR = Path(STATE_DIR_NAME) / "controller" / "task"
# Where the coder's workspace shows the task text (a read-only copy that is never exported).
WORKSPACE_PATH = ".bello/TASK.md"
_NAME = re.compile(r"TASK-[0-9a-f]{12}\.md")


class TaskTextError(ValueError):
    pass


def task_text_bytes(text: str) -> bytes:
    """The task file's content: the text without surrounding blank space, ending in one newline."""

    stripped = text.strip()
    if not stripped:
        raise TaskTextError("the task text is empty")
    if "\x00" in stripped:
        raise TaskTextError("the task text contains a NUL character")
    return (stripped + "\n").encode("utf-8")


def task_text_path(project_root: Path, text: str) -> Path:
    digest = hashlib.sha256(task_text_bytes(text)).hexdigest()[:12]
    return Path(project_root) / TASK_TEXT_DIR / f"TASK-{digest}.md"


def write_task_text(project_root: Path, text: str) -> Path:
    """Keep the text as a task file in the state folder (once; the same text finds the same file)."""

    data = task_text_bytes(text)
    path = task_text_path(project_root, text)
    try:
        if not path.is_symlink() and path.is_file() and path.read_bytes() == data:
            return path
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def last_task_text(project_root: Path) -> Path | None:
    """The task text of the folder's last run, so that a plain ``bello`` resumes it.

    None when the last run had a task file (or there was none): then nothing changes.
    """

    try:
        record = json.loads((Path(project_root) / STATE_DIR_NAME / "controller" / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = record.get("task_path") if isinstance(record, dict) else None
    if not isinstance(value, str) or not is_task_text(project_root, value) or not Path(value).is_file():
        return None
    return Path(value)


def is_task_text_relative(relative: Path | str) -> bool:
    """Whether a project-relative path is a task text kept by :func:`write_task_text`."""

    parts = Path(relative).parts
    return (len(parts) == len(TASK_TEXT_DIR.parts) + 1 and Path(*parts[:-1]) == TASK_TEXT_DIR
            and _NAME.fullmatch(parts[-1]) is not None)


def is_task_text(project_root: Path | str | None, task_path: Path | str | None) -> bool:
    if project_root is None or task_path is None:
        return False
    try:
        return is_task_text_relative(Path(task_path).resolve().relative_to(Path(project_root).resolve()))
    except (OSError, ValueError):
        return False


def task_text_report(project_root: Path | str, task_path: Path | str, text: str) -> str:
    """How the final report names a task given as text: the text, and where Bello keeps it."""

    relative = Path(task_path).resolve().relative_to(Path(project_root).resolve()).as_posix()
    return f"{task_text_label(text, limit=200)} (given in the command; kept in {relative})"


def task_text_label(text: str, limit: int = 60) -> str:
    """The task text as one short quoted line, for settings lines and reports."""

    line = " ".join(text.split())
    if len(line) > limit:
        line = line[: limit - 1].rstrip() + "…"
    return '"' + line.replace('"', "'") + '"'

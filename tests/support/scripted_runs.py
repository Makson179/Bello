"""The scripted run folders the run-map tests build maps from.

All of them are written with Bello's own writers and invented content:
the activity-log story (``activity_story``), a coder fanning out to ten
subagents, five at a time (``fanout_run``), and three runs in the format of
Bello 0.8.1 and earlier, without an activity log (``legacy_codex``,
``legacy_goal``, ``legacy_pi``, on top of ``legacy_run``).
"""
from __future__ import annotations

import warnings
from collections.abc import Callable
from pathlib import Path

from tests.support import activity_story, fanout_run, legacy_codex, legacy_goal, legacy_pi

# name -> (writer, the run keeps its task files under project/ like a recorded run folder)
RUNS: dict[str, tuple[Callable[[Path], Path], bool]] = {
    "activity-story": (activity_story.write_run, False),
    "fanout": (fanout_run.write_run, False),
    "legacy-codex": (legacy_codex.write_run, True),
    "legacy-goal": (legacy_goal.write_run, True),
    "legacy-pi": (legacy_pi.write_run, True),
}
LEGACY = ("legacy-codex", "legacy-goal", "legacy-pi")


def write(name: str, tmp_path: Path) -> tuple[Path, bool]:
    """Write one scripted run under *tmp_path*; returns its project folder and whether it uses the project/ layout."""

    writer, sample_layout = RUNS[name]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # the writers emit a harmless pydantic serializer warning
        return writer(tmp_path / name), sample_layout

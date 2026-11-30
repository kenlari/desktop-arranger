"""Build, apply, and undo move plans.

The planner never touches the filesystem; apply_plan is the only function that
moves things, and it writes a journal before the first move so undo is possible
even if a run fails partway through.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .rules import MARKER_FILENAME, Rules

CONFLICT_MODES = ("skip", "rename")
SHORTCUT_SUFFIXES = {".lnk", ".url"}


@dataclass(frozen=True)
class Move:
    source: Path
    destination: Path
    category: str
    project: str | None = None
    is_directory: bool = False
    renamed: bool = False


@dataclass(frozen=True)
class Skipped:
    path: Path
    reason: str


@dataclass
class Plan:
    target: Path
    moves: list[Move] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)


@dataclass
class ApplyResult:
    journal_path: Path
    moved: list[dict[str, Any]]
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass
class UndoResult:
    journal_path: Path
    restored: list[str]
    problems: list[str]
    error: str | None = None


def build_plan(
    target: Path,
    rules: Rules,
    *,
    include_folders: bool = True,
    on_conflict: str = "skip",
    skip_shortcuts: bool = True,
) -> Plan:
    """Inspect the top level of *target* and return the moves that would happen.

    Shortcut files (``.lnk`` and ``.url``) are left alone by default; pass
    ``skip_shortcuts=False`` to include them in the plan.
    """
    if on_conflict not in CONFLICT_MODES:
        raise ValueError(f"on_conflict must be one of {CONFLICT_MODES}")
    target = Path(target)
    if not target.is_dir():
        raise ValueError(f"Target is not a directory: {target}")

    plan = Plan(target=target)
    for entry in sorted(target.iterdir(), key=lambda path: path.name.casefold()):
        try:
            is_dir = entry.is_dir()
        except OSError:
            plan.skipped.append(Skipped(entry, "unreadable"))
            continue

        if entry.is_symlink():
            plan.skipped.append(Skipped(entry, "link or junction"))
            continue
        if _is_hidden(entry):
            plan.skipped.append(Skipped(entry, "hidden"))
            continue
        if skip_shortcuts and _is_shortcut(entry.name):
            plan.skipped.append(Skipped(entry, "shortcut"))
            continue
        if rules.is_ignored(entry.name):
            plan.skipped.append(Skipped(entry, "ignored by rules"))
            continue
        if is_dir:
            if not include_folders:
                plan.skipped.append(Skipped(entry, "folder (--files-only)"))
                continue
            if _is_managed(entry, rules):
                plan.skipped.append(Skipped(entry, "already organized"))
                continue

        category = rules.category_for(entry.name, is_dir=is_dir)
        project = rules.project_for(entry.name)
        destination_dir = target / category
        if project:
            destination_dir /= project
        destination = destination_dir / entry.name

        renamed = False
        if destination.exists() or destination.is_symlink():
            if on_conflict == "skip":
                plan.skipped.append(Skipped(entry, "destination exists"))
                continue
            destination = _unique_destination(destination)
            renamed = True

        plan.moves.append(
            Move(
                source=entry,
                destination=destination,
                category=category,
                project=project,
                is_directory=is_dir,
                renamed=renamed,
            )
        )
    return plan


def apply_plan(
    plan: Plan,
    journal_path: Path,
    *,
    rules_source: str = "defaults",
    marker: str = MARKER_FILENAME,
    on_progress=None,
) -> ApplyResult:
    """Execute a plan, journaling each successful move as it happens.

    *on_progress*, when supplied, is called as ``(done, total, move)`` after
    each successful move. Callbacks should be fast and thread-safe; the GUI
    uses them only to push messages onto a queue.
    """
    journal_path = Path(journal_path)
    journal_path.parent.mkdir(parents=True, exist_ok=True)

    entries: list[dict[str, Any]] = [
        {
            "source": str(move.source),
            "destination": str(move.destination),
            "category": move.category,
            "project": move.project,
            "is_directory": move.is_directory,
            "status": "planned",
        }
        for move in plan.moves
    ]
    document: dict[str, Any] = {
        "version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "target": str(plan.target),
        "rules_source": rules_source,
        "marker": marker,
        "status": "in_progress",
        "moves": entries,
        "skipped": [{"path": str(item.path), "reason": item.reason} for item in plan.skipped],
    }
    _write_json(journal_path, document)

    created_roots: list[Path] = []
    total = len(plan.moves)
    for done, (move, entry) in enumerate(zip(plan.moves, entries), start=1):
        root = plan.target / move.category
        if not root.exists() and root not in created_roots:
            created_roots.append(root)
        try:
            move.destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(move.source), str(move.destination))
        except OSError as exc:
            document["status"] = "failed"
            document["error"] = str(exc)
            _write_json(journal_path, document)
            return ApplyResult(
                journal_path=journal_path,
                moved=[item for item in entries if item["status"] == "moved"],
                error=f"Could not move {move.source.name}: {exc}",
            )
        entry["status"] = "moved"
        _write_json(journal_path, document)
        if on_progress is not None:
            on_progress(done, total, move)

    for root in created_roots:
        try:
            (root / marker).write_text(
                json.dumps({"organized_by": "desktop-arranger", "root": root.name}, indent=2)
                + "\n",
                encoding="utf-8",
            )
        except OSError:
            # A missing marker is not fatal: root names are also skipped by name.
            pass

    document["status"] = "completed"
    _write_json(journal_path, document)
    return ApplyResult(
        journal_path=journal_path,
        moved=[item for item in entries if item["status"] == "moved"],
    )


def undo(journal_path: Path, *, target: Path | None = None, on_progress=None) -> UndoResult:
    """Reverse the moves recorded in a journal, newest first."""
    journal_path = Path(journal_path)
    try:
        document = json.loads(journal_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return UndoResult(journal_path, [], [], f"Journal not found: {journal_path}")
    except (OSError, json.JSONDecodeError) as exc:
        return UndoResult(journal_path, [], [], f"Could not read journal: {exc}")

    if not isinstance(document, dict) or not isinstance(document.get("moves"), list):
        return UndoResult(journal_path, [], [], "Journal has an invalid format")
    if document.get("status") == "undone":
        return UndoResult(journal_path, [], [], "This run has already been undone")

    root = (Path(target) if target is not None else Path(document.get("target", ""))).resolve()
    if not root.is_dir():
        return UndoResult(journal_path, [], [], f"Target no longer exists: {root}")

    restored: list[str] = []
    problems: list[str] = []
    for entry in reversed(document["moves"]):
        if not isinstance(entry, dict) or entry.get("status") != "moved":
            continue
        try:
            source = Path(entry["source"]).resolve()
            destination = Path(entry["destination"]).resolve()
        except (KeyError, TypeError):
            problems.append("journal entry has invalid paths")
            continue

        if not _inside(source, root) or not _inside(destination, root):
            problems.append(f"refused unsafe path: {destination}")
            continue
        if not destination.exists() and not destination.is_symlink():
            problems.append(f"missing item: {destination.name}")
            continue
        if source.exists() or source.is_symlink():
            problems.append(f"source already exists: {source.name}")
            continue
        try:
            source.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(destination), str(source))
        except OSError as exc:
            problems.append(f"could not restore {destination.name}: {exc}")
            continue
        restored.append(source.name)
        entry["status"] = "restored"
        if on_progress is not None:
            on_progress(len(restored), len(document["moves"]), source.name)

    # Remove now-empty category/project folders created by the run, including
    # the hidden marker files left behind in the category roots.
    marker_name = document.get("marker", MARKER_FILENAME)
    empty_candidates: set[Path] = set()
    for entry in document["moves"]:
        if not isinstance(entry, dict) or "destination" not in entry:
            continue
        if entry.get("status") not in {"moved", "restored"}:
            continue
        directory = Path(entry["destination"]).resolve().parent
        while not _same_path(directory, root) and _inside(directory, root):
            empty_candidates.add(directory)
            directory = directory.parent

    for directory in sorted(empty_candidates, key=lambda path: len(path.parts), reverse=True):
        _prune_empty_directory(directory, root, marker_name)

    document["status"] = "partially_undone" if problems else "undone"
    _write_json(journal_path, document)
    return UndoResult(journal_path, restored, problems)


def _is_hidden(path: Path) -> bool:
    if path.name.startswith("."):
        return True
    if os.name == "nt":
        try:
            attributes = getattr(path.stat(), "st_file_attributes", 0)
        except OSError:
            return True
        return bool(attributes & 0x2)  # FILE_ATTRIBUTE_HIDDEN
    return False


def _is_shortcut(name: str) -> bool:
    return Path(name).suffix.casefold() in SHORTCUT_SUFFIXES


def _is_managed(path: Path, rules: Rules) -> bool:
    if path.name in rules.root_names:
        return True
    try:
        return (path / rules.managed_marker).is_file()
    except OSError:
        return False


def _unique_destination(destination: Path) -> Path:
    stem = destination.stem
    suffix = destination.suffix
    counter = 2
    while True:
        candidate = destination.with_name(f"{stem} ({counter}){suffix}")
        if not candidate.exists() and not candidate.is_symlink():
            return candidate
        counter += 1


def _same_path(left: Path, right: Path) -> bool:
    try:
        return left.resolve() == right.resolve()
    except OSError:
        return False


def _prune_empty_directory(directory: Path, root: Path, marker: str) -> None:
    if _same_path(directory, root) or not _inside(directory, root):
        return
    try:
        entries = list(directory.iterdir())
    except OSError:
        return
    marker_path = directory / marker
    if len(entries) == 1 and entries[0] == marker_path:
        try:
            marker_path.unlink()
        except OSError:
            return
    elif entries:
        return
    try:
        directory.rmdir()
    except OSError:
        pass  # Not empty (or no longer there) — leave it alone.


def _inside(path: Path, root: Path) -> bool:
    try:
        resolved_path = path.resolve()
        resolved_root = root.resolve()
        return resolved_path == resolved_root or resolved_root in resolved_path.parents
    except OSError:
        return False


def _write_json(path: Path, document: dict[str, Any]) -> None:
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


__all__ = [
    "ApplyResult",
    "CONFLICT_MODES",
    "Move",
    "Plan",
    "Skipped",
    "UndoResult",
    "apply_plan",
    "build_plan",
    "undo",
]
